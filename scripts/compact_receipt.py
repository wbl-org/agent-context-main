#!/usr/bin/env python3
"""Check the compact receipt that replaces the full plan of a low-risk Agent Context change.

A compact receipt is an `implementation-plan.md` written from
`templates/development/compact-receipt.md`; its title starts with
`# Compact receipt:`. It is allowed only while every changed path has the review
tier `none` or `light` of `review_approval.py`, the definition the pre-push gate
uses. The tier is computed from the paths, never declared:

- `validate_plan.py` refuses a receipt for another repository, without a path, or
  that lists a glob, a directory, or a path that needs the full review;
- `check` compares the receipt with what the run really changed. Run it before
  each commit and before the push;
- `dev_run.py publish`, `delivery_plan.py close` and `validate_local_handoff.py` repeat it on the record's
  `filesModified` and commits, and on the handoff's changed paths.

Every refusal has the same remedy: escalate to the full lifecycle, or, for an
unlisted low-risk path, add it to the receipt.

Usage:
  python scripts/compact_receipt.py check <implementation-plan.md> --base origin/main [--repository <checkout>]

Exit status: 0 when the plan is a full plan or the receipt covers the changes,
1 when it does not, 2 when the plan or the repository cannot be read.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Iterable

from classify_changed_paths import normalize_path, requires_review
from repository_identity import AGENT_CONTEXT_REPOSITORY, same_repository
from script_helpers import run_git

TEMPLATE_NAME = "compact-receipt.md"
TITLE_PATTERN = re.compile(r"^# Compact receipt:", re.M)
CHANGE_FIELDS = ("Objective", "Decisions", "Related logs")
ESCALATION = (
    "escalate to the full lifecycle: read the related logs (stage 5) and replace the receipt "
    "with a plan from templates/development/implementation-plan.md (stage 6)"
)


class ReceiptError(RuntimeError):
    pass


def is_compact(text: str) -> bool:
    """Whether the first title of an implementation plan declares a compact receipt."""
    title = re.search(r"^# .*$", text, re.M)
    return title is not None and TITLE_PATTERN.match(title.group(0)) is not None


def needs_full_review(path: str) -> bool:
    from review_approval import REVIEW_FULL, review_tier

    normalized = normalize_path(path)
    return normalized is None or review_tier([normalized]) == REVIEW_FULL


def receipt_paths(text: str) -> list[str]:
    """The backticked paths of the receipt's Affected areas table."""
    from validate_plan import CODE_PATTERN, sections, table_rows

    rows = table_rows(sections(text).get("Affected areas", ""))
    return [path for row in rows for path in CODE_PATTERN.findall(row[0])]


def receipt_errors(text: str) -> list[str]:
    """What makes the receipt itself invalid, beyond the template checks of `validate_plan.py`."""
    from validate_plan import CODE_PATTERN, code_value, fields, sections, table_rows

    plan = sections(text)
    errors = []
    repository = code_value(fields(plan.get("Plan identity", "")).get("Repository", ""))
    if not same_repository(repository, AGENT_CONTEXT_REPOSITORY):
        errors.append(f"a compact receipt covers only {AGENT_CONTEXT_REPOSITORY}; {ESCALATION}")
    change = fields(plan.get("Change", ""))
    errors += [f"## Change lacks {name}" for name in CHANGE_FIELDS if not change.get(name)]
    rows = table_rows(plan.get("Affected areas", ""))
    if not rows:
        errors.append("## Affected areas has no data row")
    for position, row in enumerate(rows, start=1):
        if len(row) < 2 or len(CODE_PATTERN.findall(row[0])) != 1:
            errors.append(f"affected-areas row {position} must hold one backticked path and its planned change")
    for path in receipt_paths(text):
        if normalize_path(path) != path or re.search(r"[*?\[\]<>]", path):
            errors.append(f"the receipt path {path} is not one exact repository-relative file")
        elif needs_full_review(path):
            errors.append(f"{path} needs the full review; {ESCALATION}")
    return errors


def change_errors(text: str, changed: Iterable[str]) -> list[str]:
    """Why the compact receipt `text` does not cover the `changed` paths; a full plan covers any."""
    if not is_compact(text):
        return []
    listed = set(receipt_paths(text))
    errors = []
    for path in sorted(set(changed)):
        if needs_full_review(path):
            errors.append(f"compact receipt: {path} needs the full review; {ESCALATION}")
        elif path not in listed and requires_review(path):
            errors.append(f"compact receipt: {path} changed but is not listed; add it to the receipt")
    return errors


def commit_changes(root: Path, commits: Iterable[str]) -> set[str]:
    """The paths the commits changed themselves: a merge counts only where it differs from every parent."""
    paths: set[str] = set()
    for commit in commits:
        output = run_git(
            root, "diff-tree", "--root", "-c", "--no-commit-id", "--no-renames", "--name-only", "-r", "-z", commit, "--",
            error=ReceiptError,
        ).stdout
        paths.update(path for path in output.split("\0") if path)
    return paths


def record_errors(record: dict, plan: Path, root: Path) -> list[str]:
    """Why a run record goes beyond its compact receipt, from its listed files and its commits in `root`."""
    text = plan.read_text(encoding="utf-8-sig")
    if not is_compact(text):
        return []
    files = [path for path in record.get("filesModified") or [] if isinstance(path, str)]
    commits = [entry.get("sha") if isinstance(entry, dict) else entry for entry in record.get("commitsCreated") or []]
    try:
        committed = commit_changes(root, commits)
    except ReceiptError as error:
        return [f"compact receipt: cannot read the run's commits, fetch them first: {error}"]
    return change_errors(text, committed.union(files))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="Compare the receipt with what the run changed since --base")
    check.add_argument("plan", help="Run-scoped implementation-plan.md")
    check.add_argument("--base", required=True, help="Commit or ref the run started from, such as origin/main")
    check.add_argument("--repository", default=".", help="Checkout that holds the changes")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from validate_local_handoff import HandoffError, changed_paths
    from validate_plan import PlanError, validate

    plan, root = Path(args.plan), Path(args.repository)
    try:
        text = plan.read_text(encoding="utf-8-sig")
        compact = is_compact(text)
        base = run_git(root, "merge-base", args.base, "HEAD", error=ReceiptError).stdout.strip()
        changed = changed_paths(root, base) if compact else set()
        errors = [*validate(plan)["errors"], *change_errors(text, changed)]
    except (HandoffError, OSError, PlanError, ReceiptError, UnicodeDecodeError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps({"plan": plan.as_posix(), "compact": compact, "changed": sorted(changed), "valid": not errors, "errors": errors}, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
