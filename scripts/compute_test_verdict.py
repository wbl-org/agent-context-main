#!/usr/bin/env python3
"""Compute the implementation-test verdict from the planner handoff and the test ledger.

Applies the verdict gate and the final freshness check of the
`implementation-tester` guide (sections 11 and 12) to an
`implementation_tester_handoff` and a test ledger saved as JSON. The handoff is
checked with `validate_test_handoff.py` first.

The ledger is a JSON object:

- `tested_change_identity`: the full head SHA or compared SHA range the cases
  exercised;
- `final_change_identity`: the full head SHA or SHA range resolved again
  immediately before the verdict;
- `cleanup_status`: `succeeded`, `not-required`, `failed`, or `incomplete`;
- `entries`: one object per executed or attempted case, with its `id`, an
  `outcome` of `passed`, `failed`, `blocked`, `not-executed`, or
  `insufficient`, and its `evidence`. `failed` means the implementation
  violated its expected behavior; a case stopped by the environment, a
  permission, or missing data that seeding cannot supply is `blocked`;
- `eslint`: the changed-file ESLint check, an object with a `status` of
  `passed`, `formatting-only` (the only errors on lines the task changed come
  from formatting rules, which the ESLint check itself names), `failed` (another
  ESLint error on a line the task changed), `error` (ESLint did not complete),
  `not-available`, `no-files`, or `already-verified` (a run that already passed
  against the tested change over those files), and its `evidence`, required
  for `passed`, `formatting-only`, and `already-verified`.

The gate, in order:

- `blocked` when the handoff is invalid, its `planner_status` is `blocked`, it
  was planned for another identity than the final one (or `--current-identity`),
  the final identity differs from the tested one, or `--current-identity`
  differs from the final one, since the evidence then belongs to another change;
- `failed` when a remaining case failed or the ESLint check failed, whatever
  else is missing;
- `blocked` when the handoff has remaining or planner-blocked cases but none
  of them ran: every remaining case is missing, `not-executed`, or `blocked`;
- `passed` only when the planner is `ready`, every remaining case passed with
  evidence (a non-blank string, or a list or object holding one), the
  handoff blocks no case, cleanup succeeded or was not required, and the
  ESLint check is recorded, completed, and, when it passed or found only
  formatting errors, has evidence;
- `partial` otherwise, when at least one case ran, with every reason a
  stronger verdict is not justified.

Formatting-only ESLint findings never change the verdict, because
formatting-only corrections are forbidden: the result lists them under
`nonBlocking`, to report as they are.

Usage:
  python scripts/compute_test_verdict.py --handoff handoff.json --ledger ledger.json
  python scripts/compute_test_verdict.py --handoff handoff.json --ledger ledger.json --current-identity <full head SHA>

Exit status: 0 for `passed`, 1 for `failed`, `partial`, or `blocked`, 2 when a
file cannot be read, the ledger is malformed, or `--current-identity` is not a
full SHA or a range of full SHAs.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from validate_test_handoff import SHA_IDENTITY, HandoffError, load, validate
from script_helpers import has_text as _text

OUTCOMES = ("passed", "failed", "blocked", "not-executed", "insufficient")
CLEANUP = ("succeeded", "not-required", "failed", "incomplete")
ESLINT = ("passed", "formatting-only", "failed", "error", "not-available", "no-files", "already-verified")
BUCKETS = {"passed": "passed", "failed": "failed", "blocked": "blocked", "not-executed": "notExecuted", "insufficient": "insufficient"}


class LedgerError(ValueError):
    """A ledger that does not follow the documented shape."""


def _has_evidence(value: object) -> bool:
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return any(_has_evidence(item) for item in value)
    return _text(value)


def check_ledger(ledger: object, scheduled: list[str] | None) -> dict[str, dict]:
    """Return the ledger entries by case ID, or raise `LedgerError` listing every problem.

    `scheduled` is `None` when the handoff is invalid; entries are then not
    matched against its cases.
    """
    if not isinstance(ledger, dict):
        raise LedgerError("the ledger must be a JSON object")
    errors = []
    for name in ("tested_change_identity", "final_change_identity"):
        if not _text(ledger.get(name)):
            errors.append(f"{name} must be a non-empty string")
        elif not SHA_IDENTITY.fullmatch(ledger[name]):
            errors.append(f"{name} must be a full commit SHA or a range of two full SHAs")
    if ledger.get("cleanup_status") not in CLEANUP:
        errors.append(f"cleanup_status must be one of {', '.join(CLEANUP)}")
    eslint = ledger.get("eslint")
    if eslint is not None and not (isinstance(eslint, dict) and eslint.get("status") in ESLINT):
        errors.append(f"eslint must be an object whose status is one of {', '.join(ESLINT)}")
    entries = ledger.get("entries")
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        errors.append("entries must be a list of objects")
        entries = []
    for position, entry in enumerate(entries, start=1):
        label = f"entry {entry['id']}" if _text(entry.get("id")) else f"entry #{position}"
        if not _text(entry.get("id")):
            errors.append(f"{label} has no id")
        elif scheduled is not None and entry["id"] not in scheduled:
            errors.append(f"{label} is not a remaining case of the handoff")
        if entry.get("outcome") not in OUTCOMES:
            errors.append(f"{label} outcome must be one of {', '.join(OUTCOMES)}")
    ids = [entry["id"] for entry in entries if _text(entry.get("id"))]
    errors += [f"entry {item} is recorded {count} times" for item, count in Counter(ids).items() if count > 1]
    if errors:
        raise LedgerError("; ".join(errors))
    return {entry["id"]: entry for entry in entries}


def compute(handoff: object, ledger: object, current_identity: str | None = None) -> dict[str, object]:
    identity = current_identity
    if identity is None:
        recorded = ledger.get("final_change_identity") if isinstance(ledger, dict) else None
        identity = recorded if isinstance(recorded, str) and SHA_IDENTITY.fullmatch(recorded) else None
    check = validate(handoff, identity)
    scheduled = check["executionOrder"]
    entries = check_ledger(ledger, scheduled if check["valid"] else None)
    cases: dict[str, list[str]] = {name: [] for name in (*BUCKETS.values(), "missing")}
    for case_id in scheduled:
        entry = entries.get(case_id)
        if entry is None:
            cases["missing"].append(case_id)
        elif entry["outcome"] == "passed" and not _has_evidence(entry.get("evidence")):
            cases["insufficient"].append(case_id)
        else:
            cases[BUCKETS[entry["outcome"]]].append(case_id)
    listed = handoff.get("blocked_cases") if isinstance(handoff, dict) else None
    blocked_by_planner = [entry.get("id") for entry in listed if isinstance(entry, dict)] if isinstance(listed, list) else []

    blocking = []
    if not check["valid"]:
        blocking.append("the handoff is invalid: " + "; ".join(check["errors"]))
    if check["plannerStatus"] == "blocked":
        blocking.append("the planner reported blocked")
    if check["stale"]:
        blocking.append("the handoff was planned for another change identity")
    if ledger["tested_change_identity"] != ledger["final_change_identity"]:
        blocking.append("the change identity moved after testing; a new planner handoff is needed")
    elif current_identity is not None and current_identity != ledger["final_change_identity"]:
        blocking.append("the current change identity is not the tested one; a new planner handoff is needed")

    partial = []
    if check["plannerStatus"] == "partial":
        partial.append("the planner status is partial")
    for bucket, message in (
        ("missing", "no ledger entry"),
        ("notExecuted", "not executed"),
        ("blocked", "blocked during testing"),
        ("insufficient", "insufficient evidence"),
    ):
        if cases[bucket]:
            partial.append(f"{message}: {', '.join(cases[bucket])}")
    if blocked_by_planner:
        partial.append(f"blocked by the planner: {', '.join(map(str, blocked_by_planner))}")
    if ledger["cleanup_status"] in ("failed", "incomplete"):
        partial.append(f"cleanup {ledger['cleanup_status']}")
    eslint = ledger.get("eslint")
    eslint_status = eslint["status"] if eslint else None
    if eslint is None:
        partial.append("the changed-file ESLint check is not recorded")
    elif eslint_status == "error":
        partial.append("the changed-file ESLint check did not complete")
    elif eslint_status in ("passed", "formatting-only", "already-verified") and not _has_evidence(eslint.get("evidence")):
        partial.append("the changed-file ESLint check has no evidence")
    lint_failed = ["ESLint reported errors on lines the task changed"] if eslint_status == "failed" else []
    non_blocking = ["ESLint reported only formatting errors on lines the task changed; report them, never fix them"] if eslint_status == "formatting-only" else []

    if blocking:
        verdict, reasons = "blocked", blocking
    elif cases["failed"] or lint_failed:
        failed = [f"failed: {', '.join(cases['failed'])}"] if cases["failed"] else []
        verdict, reasons = "failed", [*failed, *lint_failed, *partial]
    elif (scheduled or blocked_by_planner) and not (cases["passed"] or cases["insufficient"]):
        verdict, reasons = "blocked", ["no required case was executed", *partial]
    elif partial:
        verdict, reasons = "partial", partial
    else:
        verdict, reasons = "passed", []
    return {"verdict": verdict, "reasons": reasons, "plannerStatus": check["plannerStatus"], "cases": cases, "eslint": eslint_status, "nonBlocking": non_blocking}


def load_ledger(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise LedgerError(f"cannot read {path}: {error}") from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--handoff", required=True, help="JSON file holding the implementation_tester_handoff object")
    parser.add_argument("--ledger", required=True, help="JSON file holding the test ledger")
    parser.add_argument("--current-identity", help="Current full head SHA or compared SHA range, resolved again before the verdict; a value other than the ledger's final identity blocks the verdict")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = compute(load(Path(args.handoff)), load_ledger(Path(args.ledger)), args.current_identity)
    except (HandoffError, LedgerError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["verdict"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
