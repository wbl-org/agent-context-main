#!/usr/bin/env python3
"""Check an `implementation_tester_handoff` before the tester runs any case.

Applies the handoff contract of the `test-planner` guide and section 1 of the
`implementation-tester` guide to a handoff saved as JSON with the contract's
field names:

- every handoff field is present, and `planner_status` is `ready`, `partial`,
  or `blocked`;
- case IDs are unique, and each case has an `id`, a `priority` of `critical`,
  `high`, `normal`, or `low`, a `layer`, a `requirement_or_risk`,
  `preconditions`, `test_data`, `steps`, an `expected_result`, an
  `environment`, `source_evidence`, and `status: remaining`;
- `remaining_test_ids` lists each ID once, each names exactly one case, and
  each case is listed there;
- each interaction group and known failure names only known case IDs;
- each blocked case has an `id` and a `blocker`, and each already-verified
  case an `id` and its `evidence`; an already-verified case is not also
  scheduled, because each candidate belongs to one class;
- `freshness_requirements` names at least one identity to revalidate.

The object fields are those of the test-planner guide: a known failure is
`{"error", "case_ids"}` and an interaction group `{"case_ids"}` with at least
two IDs. Blocked cases count as known IDs.

A well-formed handoff whose `planner_status` is `blocked` is not executable,
and the tester returns `blocked`. `--current-identity` takes the current head
SHA or compared SHA range (`base..head` or `base...head`) with full 40- or
64-character SHAs, never an abbreviation or a branch or ref name, which can
point at another commit. A string `current_change_identity` that differs from
it, or an object whose `head` and `range` fields both differ from it, makes
the handoff stale: the tester stops and needs a new planner handoff. An
object's other fields, such as its base or branch, are not compared, and an
object must name a `head` or a `range`. Without `--current-identity`,
freshness is not checked, a note says so, and the handoff is not executable
(exit 1), though `valid` still reports its form. A handoff that schedules no
case is not executable, and a case cannot be both blocked and scheduled.

Usage:
  python scripts/validate_test_handoff.py handoff.json
  python scripts/validate_test_handoff.py handoff.json --current-identity <full head SHA or compared SHA range>

Exit status: 0 when the handoff is valid, executable, and checked current
against `--current-identity`; 1 when it is not; 2 when the file cannot be
read or does not hold a JSON object, or the current identity is not a full SHA
or a range of full SHAs.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

from script_helpers import has_text as _text

HANDOFF_FIELDS = (
    "run_id",
    "target",
    "current_change_identity",
    "planner_status",
    "remaining_test_ids",
    "cases",
    "environment_prerequisites",
    "data_prerequisites",
    "known_failures",
    "interaction_groups",
    "already_verified_summary",
    "blocked_cases",
    "freshness_requirements",
)
PLANNER_STATUSES = ("ready", "partial", "blocked")
PRIORITIES = ("critical", "high", "normal", "low")
CASE_TEXT_FIELDS = ("id", "priority", "layer", "requirement_or_risk", "expected_result", "status")
AUTOMATION_PATTERN = re.compile(r"existing: \S.*|missing: (?:unit|integration|e2e)|manual")
CASE_DESCRIBED_FIELDS = ("preconditions", "test_data", "environment", "source_evidence")
OBJECT_LISTS = ("cases", "known_failures", "interaction_groups", "already_verified_summary", "blocked_cases")
FULL_SHA = r"(?:[0-9a-f]{40}|[0-9a-f]{64})"
SHA_IDENTITY = re.compile(rf"{FULL_SHA}(?:\.{{2,3}}{FULL_SHA})?")
IDENTITY_FIELDS = ("head", "range")


class HandoffError(RuntimeError):
    """A handoff file that cannot be read as a JSON object."""


def _described(value: object) -> bool:
    """A string that is not blank, or a list or object (possibly empty, meaning none)."""
    return _text(value) or isinstance(value, (list, dict))


def _filled(value: object) -> bool:
    """A string that is not blank, or a list or object that is not empty."""
    return _text(value) or (isinstance(value, (list, dict)) and bool(value))


def _ids(value: object) -> list[str] | None:
    if isinstance(value, list) and all(_text(item) for item in value):
        return list(value)
    return None


def _objects(value: object) -> list[dict] | None:
    if isinstance(value, list) and all(isinstance(item, dict) for item in value):
        return value
    return None


def field_errors(handoff: dict) -> list[str]:
    errors = [f"missing field: {name}" for name in HANDOFF_FIELDS if name not in handoff]
    if "run_id" in handoff and not _text(handoff["run_id"]):
        errors.append("run_id must be a non-empty string")
    for name in ("target", "current_change_identity"):
        if name in handoff and not (_text(handoff[name]) or (isinstance(handoff[name], dict) and handoff[name])):
            errors.append(f"{name} must be a non-empty string or object")
    identity = handoff.get("current_change_identity")
    if isinstance(identity, dict) and identity and not any(_text(identity.get(name)) for name in IDENTITY_FIELDS):
        errors.append("current_change_identity as an object must name a head or a range")
    if "planner_status" in handoff and handoff["planner_status"] not in PLANNER_STATUSES:
        errors.append(f"planner_status must be one of {', '.join(PLANNER_STATUSES)}")
    if "remaining_test_ids" in handoff and _ids(handoff["remaining_test_ids"]) is None:
        errors.append("remaining_test_ids must be a list of case IDs")
    for name in OBJECT_LISTS:
        if name in handoff and _objects(handoff[name]) is None:
            errors.append(f"{name} must be a list of objects")
    for name in ("environment_prerequisites", "data_prerequisites"):
        if name in handoff and not _described(handoff[name]):
            errors.append(f"{name} must be a list, an object, or a non-empty string")
    if "freshness_requirements" in handoff and not (isinstance(handoff["freshness_requirements"], list) and handoff["freshness_requirements"]):
        errors.append("freshness_requirements must name at least one identity to revalidate")
    return errors


def case_errors(cases: list[dict]) -> list[str]:
    errors = []
    for position, case in enumerate(cases, start=1):
        label = f"case {case['id']}" if _text(case.get("id")) else f"case #{position}"
        for name in CASE_TEXT_FIELDS:
            if not _text(case.get(name)):
                errors.append(f"{label} has no {name}")
        for name in CASE_DESCRIBED_FIELDS:
            if not _described(case.get(name)):
                errors.append(f"{label} has no {name}")
        automation = case.get("automation")
        if not _text(automation):
            errors.append(f"{label} has no automation")
        elif not AUTOMATION_PATTERN.fullmatch(automation.strip()):
            errors.append(f"{label} automation {automation} is not existing: <test>, missing: unit|integration|e2e, or manual")
        if not _filled(case.get("steps")):
            errors.append(f"{label} has no steps")
        if _text(case.get("priority")) and case["priority"] not in PRIORITIES:
            errors.append(f"{label} priority {case['priority']} is not one of {', '.join(PRIORITIES)}")
        if _text(case.get("status")) and case["status"] != "remaining":
            errors.append(f"{label} status {case['status']} is not remaining")
    return errors


def identity_errors(handoff: dict) -> list[str]:
    cases = handoff["cases"]
    case_ids = [case["id"] for case in cases if _text(case.get("id"))]
    scheduled = handoff["remaining_test_ids"]
    blocked = [entry.get("id") for entry in handoff["blocked_cases"]]
    verified = [entry.get("id") for entry in handoff["already_verified_summary"]]
    errors = [f"case ID {item} is defined {count} times" for item, count in Counter(case_ids).items() if count > 1]
    errors += [f"remaining_test_ids lists {item} {count} times" for item, count in Counter(scheduled).items() if count > 1]
    errors += [f"remaining test {item} has no case definition" for item in dict.fromkeys(scheduled) if item not in case_ids]
    errors += [f"case {item} is not in remaining_test_ids" for item in dict.fromkeys(case_ids) if item not in scheduled]
    for label, entries, detail in (("blocked case", handoff["blocked_cases"], "blocker"), ("already-verified case", handoff["already_verified_summary"], "evidence")):
        for position, entry in enumerate(entries, start=1):
            name = f"{label} {entry['id']}" if _text(entry.get("id")) else f"{label} #{position}"
            if not _text(entry.get("id")):
                errors.append(f"{name} has no id")
            if not _filled(entry.get(detail)):
                errors.append(f"{name} has no {detail}")
    errors += [f"blocked case {item} is listed {count} times" for item, count in Counter(filter(_text, blocked)).items() if count > 1]
    errors += [f"case {item} is both scheduled and already verified" for item in dict.fromkeys(filter(_text, verified)) if item in scheduled]
    errors += [f"case {item} is both blocked and scheduled" for item in dict.fromkeys(filter(_text, blocked)) if item in scheduled]
    known = set(case_ids) | set(filter(_text, blocked))
    for label, entries, minimum in (("interaction group", handoff["interaction_groups"], 2), ("known failure", handoff["known_failures"], 1)):
        for position, entry in enumerate(entries, start=1):
            members = _ids(entry.get("case_ids"))
            if members is None or len(members) < minimum:
                errors.append(f"{label} #{position} must list at least {minimum} case ID{'s' if minimum > 1 else ''} in case_ids")
                continue
            errors += [f"{label} #{position} names unknown case {item}" for item in dict.fromkeys(members) if item not in known]
            if label == "known failure" and not _text(entry.get("error")):
                errors.append(f"{label} #{position} has no error code or message")
    return errors


def is_stale(identity: object, current: str) -> bool:
    """Whether the handoff was planned for another change than ``current``.

    A string identity is compared whole, an object through its ``head`` and
    ``range`` fields only, so neither its base nor its branch makes it current.
    """
    values = [identity.get(name) for name in IDENTITY_FIELDS] if isinstance(identity, dict) else [identity]
    return current not in values


def validate(handoff: object, current_identity: str | None = None) -> dict[str, object]:
    if current_identity is not None and not SHA_IDENTITY.fullmatch(current_identity):
        raise HandoffError(
            "the current change identity must be a full commit SHA or a range of two full SHAs "
            f"(base..head or base...head), not {current_identity!r}"
        )
    if not isinstance(handoff, dict):
        raise HandoffError("the handoff must be a JSON object")
    errors = field_errors(handoff)
    lists = {name: _objects(handoff.get(name)) for name in OBJECT_LISTS}
    if lists["cases"] is not None:
        errors += case_errors(lists["cases"])
    if _ids(handoff.get("remaining_test_ids")) is not None and None not in lists.values():
        errors += identity_errors(handoff)
    status = handoff.get("planner_status")
    stale = None
    if current_identity is not None and "current_change_identity" in handoff:
        stale = is_stale(handoff["current_change_identity"], current_identity)
    notes = []
    if status == "blocked":
        notes.append("the planner reported blocked: no case is executable; the tester returns blocked")
    if stale:
        notes.append("the handoff was planned for another change identity; the tester needs a new planner handoff")
    if current_identity is None:
        notes.append("freshness was not checked: no current head SHA or SHA range was given")
    if not handoff.get("remaining_test_ids"):
        notes.append("no case is scheduled: nothing is executable")
    return {
        "valid": not errors,
        "executable": not errors and status in ("ready", "partial") and stale is False and bool(handoff.get("remaining_test_ids")),
        "plannerStatus": status,
        "stale": stale,
        "executionOrder": _ids(handoff.get("remaining_test_ids")) or [],
        "counts": {
            name: len(handoff[key]) if isinstance(handoff.get(key), list) else 0
            for name, key in (
                ("scheduled", "remaining_test_ids"),
                ("blocked", "blocked_cases"),
                ("alreadyVerified", "already_verified_summary"),
                ("interactionGroups", "interaction_groups"),
                ("knownFailures", "known_failures"),
            )
        },
        "errors": errors,
        "notes": notes,
    }


def load(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise HandoffError(f"cannot read {path}: {error}") from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("handoff", help="JSON file holding the implementation_tester_handoff object")
    parser.add_argument("--current-identity", help="Current head SHA or compared SHA range (base..head or base...head), with full SHAs, the handoff must have been planned for")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = validate(load(Path(args.handoff)), args.current_identity)
    except HandoffError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps({"path": Path(args.handoff).as_posix(), **result}, indent=2))
    return 0 if result["executable"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
