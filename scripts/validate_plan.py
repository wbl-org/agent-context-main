#!/usr/bin/env python3
"""Check a run-scoped development plan against its template.

Applies `docs/development-mutation-protocol.md` section 3 and the templates in
`templates/development/` to `implementation-plan.md`, `review-plan.md`, and the
`delivery-plan.md` of `task-delivery-controller`:

- every `## ` heading of the matching template is present;
- every Plan identity field of the template is filled and no longer holds the
  template's own `<...>` placeholder, and `Created at` is an ISO-8601 time with
  a timezone;
- the Run ID matches the run-ID grammar and names the plan directory
  `plans/<run-id>/`;
- the status is `ready`, `partial`, or `blocked`;
- no full 40-character commit SHA appears, because volatile identities belong
  in the run record;
- an implementation plan names its classification and design checkpoint, never
  `not required`; it records the task-start questions asked to the user, needs a
  checkpoint that is `answered` or `decided` before the plan is `ready`, and a
  `decided` one records the design decisions;
- an `implementation-plan.md` titled `# Compact receipt:` is checked against
  `compact-receipt.md` instead and must pass `compact_receipt.py`, which refuses
  any path that needs the full review;
- a review plan names its review type, `review` or `re-review`;
- a delivery plan sits next to the implementation plan of its run, names its
  publication level, session status, and a positive correction cycle bound,
  uses no more correction cycles than that bound and no more review iterations
  than its cycles plus one, or plus two once an Agent Context delivery has
  opened its pull request after an approved pre-push review,
  numbers its ledger rows from 1 with known stages,
  and ends a terminal session with a `close` row;
- a plan created at or after `COMPLETE_SINCE`, 2026-11-02, replaces the
  template's text: its `# ` title and every section whose template body holds a
  `<...>` placeholder keep none of those placeholders and no table cell that is
  still the template's option list, and hold a line of their own. Earlier plans
  keep the earlier checks, because runs still in flight validate them again.

With `--check-anchors`, each affected-areas row of an implementation plan that
is not a new file must name files that exist under `--source-root`, line ranges
that fit those files, and backticked anchors that appear in them verbatim. Run
it before source edits, while the recorded anchors still describe the code.

Usage:
  python scripts/validate_plan.py logs/Development/<owner>__<repository>/<target>/plans/<run-id>/implementation-plan.md
  python scripts/validate_plan.py <plan> --check-anchors --source-root <target repository checkout>

Exit status: 0 when the plan is valid, 1 when it is not, 2 when a file cannot
be read or is not a plan.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from compact_receipt import TEMPLATE_NAME, is_compact, receipt_errors
from project_development_state import RUN_ID_RE

TEMPLATES = Path(__file__).resolve().parents[1] / "templates" / "development"
PLAN_KINDS = {"implementation-plan.md": "implementation", "review-plan.md": "review", "delivery-plan.md": "delivery"}
STATUSES = ("ready", "partial", "blocked")
CLASSIFICATIONS = ("new implementation", "existing-behavior change")
CHECKPOINTS = ("pending", "answered", "decided")
REVIEW_TYPES = ("review", "re-review")
SESSION_STATUSES = ("RUNNING", "SUCCESS", "FAILED", "NEEDS_HUMAN_DECISION", "CANCELLED")
PUBLICATION_LEVELS = ("ready", "draft", "none")
LEDGER_STAGES = (
    "intake",
    "plan",
    "implement",
    "regression",
    "test-plan",
    "test-author",
    "test",
    "publish",
    "review-plan",
    "review",
    "correct",
    "checks",
    "evidence",
    "ready",
    "recover",
    "close",
)
LEDGER_COLUMNS = 7
AGENT_CONTEXT_REPOSITORY = "wbl-org/agent-context"
AGENT_CONTEXT_PULL_URL = f"https://github.com/{AGENT_CONTEXT_REPOSITORY}/pull/"
COMPLETE_SINCE = datetime(2026, 11, 2, tzinfo=timezone.utc)
TITLE_PATTERN = re.compile(r"^# (.+?)[ \t]*$", re.M)
HEADING_PATTERN = re.compile(r"^## (.+?)[ \t]*$", re.M)
FIELD_PATTERN = re.compile(r"^- ([^:\n]+):[ \t]*(.*)$", re.M)
PLACEHOLDER_PATTERN = re.compile(r"<[^<>\n]+>")
SHA_PATTERN = re.compile(r"(?<![0-9A-Fa-f])[0-9a-f]{40}(?![0-9A-Fa-f])")
CODE_PATTERN = re.compile(r"`([^`]+)`")
OPTION_LIST_PATTERN = re.compile(r"`[^`]*`(?:,? (?:or )?`[^`]*`)+")
RANGE_PATTERN = re.compile(r"(\d+)(?:\s*[-–]\s*(\d+))?")
CELL_SEPARATOR = re.compile(r"(?<!\\)\|")
NEW_FILE_MARKER = "new file"


class PlanError(RuntimeError):
    pass


def sections(text: str) -> dict[str, str]:
    """Map each `## ` heading to its body, up to the next `## ` heading."""
    matches = list(HEADING_PATTERN.finditer(text))
    return {
        match.group(1): text[match.end() : matches[index + 1].start() if index + 1 < len(matches) else len(text)]
        for index, match in enumerate(matches)
    }


def fields(body: str) -> dict[str, str]:
    """Top-level `- Name: value` fields, each with the indented lines below it, such as a numbered list."""
    result: dict[str, list[str]] = {}
    name = None
    for line in body.splitlines():
        match = FIELD_PATTERN.fullmatch(line)
        if match:
            name = match.group(1).strip()
            result[name] = [match.group(2).strip()]
        elif line[:1] in (" ", "\t") and line.strip() and name is not None:
            result[name].append(line.strip())
        elif line.strip():
            name = None
    return {key: "\n".join(part for part in parts if part) for key, parts in result.items()}


def field_value(values: dict[str, str], name: str) -> str:
    """The value of `name`, also when the plan adds a qualifier such as a date after the name."""
    return next((value for key, value in values.items() if key == name or key.startswith(name + " ")), "")


def code_value(value: str) -> str:
    """The leading backticked value, which a note may follow, or the stripped value.

    A template's unfilled option list, such as `` `ready`, `partial`, or
    `blocked` ``, is returned whole so that it never passes as its first option.
    """
    text = value.strip()
    if OPTION_LIST_PATTERN.fullmatch(text):
        return text
    match = re.match(r"`([^`]*)`", text)
    return match.group(1) if match else text


def keeps_placeholder(value: str, template_value: str) -> bool:
    """Whether `value` still holds one of the `<...>` placeholders of the template's value."""
    return any(placeholder in value for placeholder in PLACEHOLDER_PATTERN.findall(template_value))


def _created_at(value: str) -> datetime | None:
    """The `Created at` value as a time with a timezone, or None."""
    try:
        parsed = datetime.fromisoformat(code_value(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _identity_errors(template: dict[str, str], plan: dict[str, str], path: Path, kind: str) -> list[str]:
    identity = fields(plan.get("Plan identity", ""))
    errors = []
    for name, template_value in fields(template["Plan identity"]).items():
        value = identity.get(name)
        if not value:
            errors.append(f"Plan identity lacks {name}")
        elif keeps_placeholder(value, template_value):
            errors.append(f"Plan identity field {name} still holds a template placeholder")
    run_id = code_value(identity.get("Run ID", ""))
    if run_id and not RUN_ID_RE.fullmatch(run_id):
        errors.append(f"the Run ID {run_id!r} does not match the run-ID grammar")
    elif run_id and run_id != path.parent.name:
        errors.append(f"the Run ID {run_id!r} differs from the plan directory {path.parent.name!r}")
    created = code_value(identity.get("Created at", ""))
    if created and not keeps_placeholder(created, fields(template["Plan identity"]).get("Created at", "")):
        if _created_at(created) is None:
            errors.append("Created at must be an ISO-8601 time with a timezone")
    status = code_value(identity.get("Status", ""))
    if status and status not in STATUSES:
        errors.append(f"the status must be one of {', '.join(STATUSES)}")
    if kind == "review":
        review_type = code_value(identity.get("Review type", ""))
        if review_type and review_type not in REVIEW_TYPES:
            errors.append(f"the review type must be one of {', '.join(REVIEW_TYPES)}")
    if kind == "implementation":
        errors.extend(_checkpoint_errors(template, plan, status))
    return errors


def _checkpoint_errors(template: dict[str, str], plan: dict[str, str], status: str) -> list[str]:
    template_design = fields(template.get("Design classification and checkpoint", ""))
    design = fields(plan.get("Design classification and checkpoint", ""))
    classification = code_value(design.get("Classification", ""))
    checkpoint = code_value(design.get("Design checkpoint", ""))
    errors = []
    if classification not in CLASSIFICATIONS:
        errors.append(f"the classification must be one of {', '.join(CLASSIFICATIONS)}")
    if checkpoint not in CHECKPOINTS and checkpoint != "not required":
        errors.append(f"the design checkpoint must be one of {', '.join(CHECKPOINTS)}")
    if checkpoint == "decided":
        decisions = field_value(design, "Recorded answers / design decisions")
        if not decisions or keeps_placeholder(decisions, template_design.get("Recorded answers / design decisions", "")):
            errors.append("a decided design checkpoint must record the design decisions")
    if checkpoint == "not required":
        errors.append("an implementation plan requires the task-start understanding checkpoint")
    elif status == "ready" and checkpoint == "pending":
        errors.append("an implementation plan cannot be ready before its understanding checkpoint is answered")
    questions = field_value(design, "Questions asked to the user")
    if not questions or keeps_placeholder(questions, template_design.get("Questions asked to the user", "")):
        errors.append("an implementation plan must record the questions asked to the user")
    return errors


def _count(value: str) -> int | None:
    text = code_value(value)
    return int(text) if text.isdigit() else None


def _advisory_allowance(plan: dict[str, str], state: dict[str, str], rows: list[list[str]]) -> int:
    """1 when an Agent Context delivery opened its pull request after an approved pre-push review, else 0.

    The pre-push review counts as the initial iteration, so the first advisory
    review of the opened pull request needs one more. Every cell and field is
    compared whole: the repository and the pull request, as `#N` or its URL,
    each written once; the first `publish` row whose outcome starts with
    `opened `, which must be exactly `opened <that URL>`; and the last `review`
    row before it, whose outcome must be exactly `APPROVE`. Any other form,
    such as a historical receipt, grants nothing.
    """
    identity, session = plan.get("Plan identity", ""), plan.get("Session state", "")
    if any(
        sum(match.group(1).strip() == name for match in FIELD_PATTERN.finditer(body)) != 1
        for body, name in ((identity, "Repository"), (session, "Pull request"))
    ):
        return 0
    if fields(identity).get("Repository") != f"`{AGENT_CONTEXT_REPOSITORY}`":
        return 0
    pull_request = re.fullmatch(r"`(?:#|" + re.escape(AGENT_CONTEXT_PULL_URL) + r")([1-9][0-9]*)`", state.get("Pull request", ""))
    if pull_request is None or any(len(row) != LEDGER_COLUMNS for row in rows):
        return 0
    last_review = None
    for row in rows:
        stage, outcome = row[1].strip("`"), row[4]
        if stage == "review":
            last_review = outcome
        elif stage == "publish" and outcome.startswith("opened "):
            return int(outcome == f"opened {AGENT_CONTEXT_PULL_URL}{pull_request[1]}" and last_review == "APPROVE")
    return 0


def _delivery_errors(plan: dict[str, str], path: Path) -> list[str]:
    errors = []
    if not (path.parent / "implementation-plan.md").is_file():
        errors.append("a delivery plan needs the implementation plan of its run in the same directory")
    level = code_value(fields(plan.get("Authorizations", "")).get("Publication level", ""))
    if level not in PUBLICATION_LEVELS:
        errors.append(f"the publication level must be one of {', '.join(PUBLICATION_LEVELS)}")
    bound = _count(fields(plan.get("Bounds", "")).get("Correction cycle bound", ""))
    if bound is None or bound < 1:
        errors.append("the correction cycle bound must be a positive integer")
    state = fields(plan.get("Session state", ""))
    session = code_value(state.get("Session status", ""))
    if session not in SESSION_STATUSES:
        errors.append(f"the session status must be one of {', '.join(SESSION_STATUSES)}")
    used = _count(state.get("Correction cycles used", ""))
    iterations = _count(state.get("Review iterations started", ""))
    rows = table_rows(plan.get("Stage ledger", ""))
    if used is None or iterations is None:
        errors.append("Correction cycles used and Review iterations started must be non-negative integers")
    else:
        if bound is not None and used > bound:
            errors.append(f"{used} correction cycles exceed the bound of {bound}")
        if iterations > used + 1 + _advisory_allowance(plan, state, rows):
            errors.append("a review iteration starts only after publication or a correction cycle")
    for number, row in enumerate(rows, 1):
        if len(row) != LEDGER_COLUMNS or row[0] != str(number):
            errors.append(f"ledger row {number} must be numbered {number} and hold {LEDGER_COLUMNS} cells")
        elif row[1].strip("`") not in LEDGER_STAGES:
            errors.append(f"ledger row {number} names an unknown stage {row[1]!r}")
    if session in SESSION_STATUSES[1:] and (not rows or len(rows[-1]) < 2 or rows[-1][1].strip("`") != "close"):
        errors.append("a terminal session status needs a final close row in the ledger")
    return errors


def _table_cells(body: str) -> set[str]:
    return {
        cell.strip()
        for line in body.splitlines()
        if line.lstrip().startswith("|")
        for cell in CELL_SEPARATOR.split(line.strip().strip("|"))
    }


def _completeness_errors(template_text: str, text: str, template: dict[str, str], plan: dict[str, str]) -> list[str]:
    """The title and every fill-in section must replace the template's text.

    A fill-in section is one whose template body holds a `<...>` placeholder. It
    keeps none of them, no table cell that is still the template's option list,
    such as `` `covered`, `partial`, or `blocked` ``, and holds a line that is
    not a line of the template section.
    """
    errors = []
    template_title, title = TITLE_PATTERN.search(template_text), TITLE_PATTERN.search(text)
    if title is None:
        errors.append("the plan has no # title")
    elif template_title is not None:
        kept = [marker for marker in PLACEHOLDER_PATTERN.findall(template_title.group(1)) if marker in title.group(1)]
        if kept:
            errors.append(f"the title still holds the template text {kept[0]}")
    for heading, template_body in template.items():
        body = plan.get(heading)
        if heading == "Plan identity" or body is None or not PLACEHOLDER_PATTERN.search(template_body):
            continue
        options = sorted(cell for cell in _table_cells(template_body) if OPTION_LIST_PATTERN.fullmatch(cell))
        cells = _table_cells(body)
        kept = [marker for marker in PLACEHOLDER_PATTERN.findall(template_body) if marker in body]
        kept += [option for option in options if option in cells]
        template_lines = {line.strip() for line in template_body.splitlines()}
        if kept:
            errors.append(f"## {heading} still holds the template text {kept[0]}")
        elif not any(line.strip() and line.strip() not in template_lines for line in body.splitlines()):
            errors.append(f"## {heading} holds no content of its own")
    return errors


def table_rows(body: str) -> list[list[str]]:
    """Data rows of the first Markdown table in `body`, without header and separator."""
    rows = []
    for line in body.splitlines():
        if not line.lstrip().startswith("|"):
            if rows:
                break
            continue
        cells = [cell.strip() for cell in CELL_SEPARATOR.split(line.strip().strip("|"))]
        rows.append(cells)
    return [row for row in rows[1:] if not all(re.fullmatch(r":?-+:?", cell) for cell in row)]


def affected_area_errors(body: str) -> list[str]:
    """An affected-areas table needs a data row, each with three cells and a backticked path."""
    rows = table_rows(body)
    if not rows:
        return ["## Affected areas has no data row"]
    errors = []
    for position, row in enumerate(rows, start=1):
        if len(row) < 3:
            errors.append(f"affected-areas row {position} has {len(row)} cells, expected at least 3")
        elif not CODE_PATTERN.search(row[0]):
            errors.append(f"affected-areas row {position} names no backticked file path")
    return errors


def anchor_errors(body: str, source_root: Path) -> list[str]:
    errors = []
    for row in table_rows(body):
        if len(row) < 3 or NEW_FILE_MARKER in row[1]:
            continue
        paths = CODE_PATTERN.findall(row[0])
        texts = []
        for relative in paths:
            file = source_root / relative
            if not file.is_file():
                errors.append(f"affected file not found: {relative}")
                continue
            texts.append(file.read_text(encoding="utf-8", errors="replace"))
        if not texts or len(texts) != len(paths):
            continue
        longest = max(len(text.splitlines()) for text in texts)
        for start, end in RANGE_PATTERN.findall(row[1].replace("`", "")):
            first, last = int(start), int(end or start)
            if first < 1 or first > last or last > longest:
                errors.append(f"line range {start}{'-' + end if end else ''} does not fit {', '.join(paths)}")
        for anchor in CODE_PATTERN.findall(row[2]):
            if not any(anchor in text for text in texts):
                errors.append(f"anchor `{anchor}` not found in {', '.join(paths)}")
    return errors


def validate(path: Path, check_anchors: bool = False, source_root: Path = Path(".")) -> dict[str, object]:
    kind = PLAN_KINDS.get(path.name)
    if kind is None:
        raise PlanError(f"not a plan file: {path.name} (expected {' or '.join(PLAN_KINDS)})")
    text = path.read_text(encoding="utf-8-sig")
    compact = kind == "implementation" and is_compact(text)
    template_text = (TEMPLATES / (TEMPLATE_NAME if compact else path.name)).read_text(encoding="utf-8")
    template = sections(template_text)
    plan = sections(text)
    errors = [f"missing section: ## {heading}" for heading in template if heading not in plan]
    location = path.resolve()
    if location.parent.parent.name != "plans":
        errors.append("the plan must sit in plans/<run-id>/")
    errors.extend(_identity_errors(template, plan, location, "receipt" if compact else kind))
    if compact:
        errors.extend(receipt_errors(text))
    if SHA_PATTERN.search(text):
        errors.append("the plan contains a full commit SHA; volatile identities belong in the run record")
    if kind == "delivery":
        errors.extend(_delivery_errors(plan, location))
    created = _created_at(fields(plan.get("Plan identity", "")).get("Created at", ""))
    if created is None or created >= COMPLETE_SINCE:
        errors.extend(_completeness_errors(template_text, text, template, plan))
        if kind == "implementation" and not compact and "Affected areas" in plan:
            errors.extend(affected_area_errors(plan["Affected areas"]))
    if check_anchors and kind == "implementation" and not compact:
        errors.extend(anchor_errors(plan.get("Affected areas", ""), source_root))
    return {"path": path.as_posix(), "kind": kind, "valid": not errors, "errors": errors}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("plan", help="Run-scoped implementation-plan.md, review-plan.md, or delivery-plan.md")
    parser.add_argument("--check-anchors", action="store_true", help="Check the affected-areas files, lines, and anchors")
    parser.add_argument("--source-root", default=".", help="Checkout of the plan's target repository for --check-anchors")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = validate(Path(args.plan), args.check_anchors, Path(args.source_root))
    except (PlanError, OSError, UnicodeDecodeError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
