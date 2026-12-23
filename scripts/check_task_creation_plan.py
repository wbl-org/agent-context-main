#!/usr/bin/env python3
"""Check a Jira task-creation plan before it is handed off or used to create the issue.

Applies the artifact contract of `jira-task-planner` (`references/task-creation-plan.md`) and the plan gate
of `jira-task-creator` (`references/workflow.md`) to one `task-creation-plan.md`:

- it sits in `plans/<run-id>/` beside that run's `implementation-plan.md`, and its Run ID names the directory;
  whether that directory is the run's canonical Agent Context target stays a manual check;
- it follows the artifact's structure: the title, then each section once with its own fields once, and no
  other section, field, heading (indented up to three spaces or not), setext underline, rule, code fence,
  or text outside a field; an indented line or a line without a list marker under a field belongs to that
  field, unless it reads as a field line itself: one of the artifact's field names and a colon, after any
  blockquote, list, checkbox, HTML, emphasis, or code markup;
- the Jira project, issue type, summary, description, and at least one acceptance criterion are filled
  rather than left as `<...>` placeholders, and the Run ID, project, issue type, summary, status, and both
  approval fields hold a single value;
- the status is `draft`, `ready`, `partial`, or `blocked`, the two approval fields are `pending` or
  `approved` and agree, and a `ready` plan has no open question or blocker;
- the assignment is `Strategy: automatic` with `Manual assignee: not permitted`, and nothing resembling a
  Jira account ID appears;
- the creation owner is `jira-task-creator` and the Jira issue write is `not performed`;
- `scan_sensitive_content.py` finds no credential in any reading of the file, UTF-16 and UTF-32 included.

With `--for-creation`, the plan must also be `ready` with both approval fields `approved`: the gate
`jira-task-creator` applies before its single issue-create. The script never reads or writes Jira, and its
output repeats the Run ID only when it names the plan directory, a status or approval only when it is a
valid value, and otherwise names lines by number and repeats only the artifact's own section and field
names, so no text from the plan, and no credential, is ever printed.

Usage:
  python scripts/check_task_creation_plan.py <target-directory>/plans/<run-id>/task-creation-plan.md
  python scripts/check_task_creation_plan.py <plan> --for-creation

Exit status: 0 when the plan passes, 1 when it does not, 2 when it cannot be read or is neither
UTF-8 nor UTF-16 or UTF-32.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from project_development_state import RUN_ID_RE
from scan_sensitive_content import decode_views, decode_wide, numbered_lines, scan_lines, view_lines

FIELDS = {
    "Plan identity": ("Run ID", "Jira project", "Issue type", "Status", "Approval"),
    "Proposed task": ("Summary", "Description", "Acceptance criteria", "Priority", "Labels/components", "Parent/links"),
    "Assignment": ("Strategy", "Manual assignee"),
    "Source context": ("User request", "Repository/PR/issue context", "Jira metadata/examples used"),
    "Handoff": ("Creation owner", "Creation approval", "Jira issue write", "Open questions/blockers"),
}
SECTIONS = tuple(FIELDS)
TITLE = "# Jira task-creation plan:"
STATUSES = {"draft", "ready", "partial", "blocked"}
APPROVALS = {"pending", "approved"}
PROJECT_KEY = re.compile(r"^[A-Z][A-Z0-9_]+$")
FIELD = re.compile(r"^- ([^:]+):\s*(.*)$")
ITEM_MARKER = re.compile(r"^(?:[-*+]|\d+[.)])\s+")
MARKUP = r"(?:\s|[*_`~\\]|</?[A-Za-z][^<>]*>)*"
FIELD_LIKE = re.compile(
    r"^(?:\s|>|(?:[-*+]|\d+[.)])(?=\s)|\[[ xX]\]|[*_`~\\]|</?[A-Za-z][^<>]*>)*(?:"
    + "|".join(re.escape(name) for names in FIELDS.values() for name in names)
    + ")"
    + MARKUP
    + ":",
    re.IGNORECASE,
)
HEADING = re.compile(r"^(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
RULE = re.compile(r"^[-=*_][-=*_ \t]*$")
FENCE = re.compile(r"^(?:```|~~~)")
LINE_END = re.compile(r"\r\n|\r|\n")
PLACEHOLDER = re.compile(r"^<[^>]*>$")
ACCOUNT_ID = re.compile(r"\baccountId\b|\b\d{6}:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b|\b[0-9a-f]{24}\b")


def unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == "`":
        value = value[1:-1].strip()
    return value


def parse(text: str) -> tuple[dict[str, Any], list[str]]:
    """Return the sections as {section: {field: value or list of values}} and the structure findings.

    A field followed by other lines becomes a list holding its inline value, if any, and each line without its
    list marker. A heading counts as Markdown renders one, indented up to three spaces. Findings name a line by
    its number and repeat only the artifact's own names.
    """
    sections: dict[str, dict[str, Any]] = {}
    findings: list[str] = []
    titled = started = False
    section: str | None = None
    last_field: str | None = None
    for number, line in enumerate(LINE_END.split(text), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        expanded = line.expandtabs(4)
        indent = len(expanded) - len(expanded.lstrip())
        heading = HEADING.match(stripped)
        if heading and indent <= 3 and len(heading.group(1)) == 2:
            name = (heading.group(2) or "").strip()
            started, section, last_field = True, None, None
            if name not in FIELDS:
                findings.append(f"line {number} is a section the artifact does not have")
                continue
            if name in sections:
                findings.append(f"line {number} repeats section '## {name}'")
            section = name
            sections.setdefault(name, {})
        elif not started:
            if indent <= 3 and stripped.startswith(TITLE) and not titled:
                titled = True
            else:
                findings.append(f"line {number} is outside the artifact's sections")
        elif section is None:
            continue
        elif heading:
            findings.append(f"line {number} is a heading the artifact does not have")
            last_field = ""
        elif RULE.match(stripped):
            findings.append(f"line {number} is a heading underline or rule the artifact does not have")
            last_field = ""
        elif FENCE.match(stripped):
            findings.append(f"line {number} is a code fence the artifact does not have")
            last_field = ""
        elif indent == 0 and (match := FIELD.match(line)):
            name = match.group(1).strip()
            if name not in FIELDS[section]:
                findings.append(f"line {number} is not a field of '## {section}'")
                last_field = ""
                continue
            if name in sections[section]:
                findings.append(f"line {number} repeats '{name}'")
            value = unquote(match.group(2))
            sections[section][name] = value if value else []
            last_field = name
        elif indent == 0 and ITEM_MARKER.match(line):
            findings.append(f"line {number} is not a field of '## {section}'")
            last_field = ""
        elif FIELD_LIKE.match(stripped):
            findings.append(f"line {number} reads as a field but is not a field line of '## {section}'")
        elif last_field is None:
            findings.append(f"line {number} is outside a field of '## {section}'")
        elif last_field:
            items = sections[section][last_field]
            if isinstance(items, str):
                items = sections[section][last_field] = [items]
            items.append(unquote(ITEM_MARKER.sub("", stripped, count=1)))
    if not titled:
        findings.insert(0, "the title '# Jira task-creation plan: <summary>' is missing")
    return sections, findings


def filled(value: Any) -> bool:
    if isinstance(value, list):
        return any(filled(item) for item in value)
    return isinstance(value, str) and bool(value) and not PLACEHOLDER.fullmatch(value)


def check(path: Path, text: str, for_creation: bool, views: list[str] | None = None) -> dict[str, Any]:
    text = "\n".join(LINE_END.split(text))
    sections, findings = parse(text)
    for name in SECTIONS:
        if name not in sections:
            findings.append(f"section '## {name}' is missing")

    def field(section: str, name: str) -> Any:
        value = sections.get(section, {}).get(name)
        if value is None and section in sections:
            findings.append(f"{section}: '{name}' is missing")
        return value

    run_id = field("Plan identity", "Run ID")
    project = field("Plan identity", "Jira project")
    issue_type = field("Plan identity", "Issue type")
    status = field("Plan identity", "Status")
    approval = field("Plan identity", "Approval")
    creation_approval = field("Handoff", "Creation approval")
    summary = field("Proposed task", "Summary")
    single = (
        ("Run ID", run_id),
        ("Jira project", project),
        ("Issue type", issue_type),
        ("Summary", summary),
        ("Status", status),
        ("Approval", approval),
        ("Creation approval", creation_approval),
    )
    for label, value in single:
        if isinstance(value, list):
            findings.append(f"'{label}' must be a single value")

    if path.name != "task-creation-plan.md" or path.parent.parent.name != "plans":
        findings.append("the plan must be <target-directory>/plans/<run-id>/task-creation-plan.md")
    elif not (path.parent / "implementation-plan.md").is_file():
        findings.append("the run's implementation-plan.md is not beside the plan")
    if isinstance(run_id, str):
        if not RUN_ID_RE.fullmatch(run_id):
            findings.append("the Run ID does not match the run-ID grammar")
        elif run_id != path.parent.name:
            findings.append("the Run ID does not name the plan directory")
    if isinstance(project, str) and not PROJECT_KEY.fullmatch(project):
        findings.append("the Jira project must be a project key such as ABC")
    if isinstance(issue_type, (str, list)) and not filled(issue_type):
        findings.append("the issue type is not filled")
    if isinstance(status, str) and status not in STATUSES:
        findings.append("the status must be draft, ready, partial, or blocked")
    for label, value in (("Approval", approval), ("Creation approval", creation_approval)):
        if isinstance(value, str) and value not in APPROVALS:
            findings.append(f"{label} must be pending or approved")
    if isinstance(approval, str) and isinstance(creation_approval, str) and approval != creation_approval:
        findings.append("Approval and Creation approval disagree")

    for name, value in (("Summary", summary), ("Description", field("Proposed task", "Description"))):
        if value is not None and not filled(value):
            findings.append(f"the {name.lower()} is not filled")
    criteria = field("Proposed task", "Acceptance criteria")
    if criteria is not None and not filled(criteria):
        findings.append("no acceptance criterion is filled")
    for name in ("Priority", "Labels/components", "Parent/links"):
        field("Proposed task", name)
    field("Source context", "User request")

    if field("Assignment", "Strategy") not in (None, "automatic"):
        findings.append("the assignment strategy must be automatic")
    if field("Assignment", "Manual assignee") not in (None, "not permitted"):
        findings.append("the manual assignee must be not permitted")
    if field("Handoff", "Creation owner") not in (None, "jira-task-creator"):
        findings.append("the creation owner must be jira-task-creator")
    if field("Handoff", "Jira issue write") not in (None, "not performed"):
        findings.append("the Jira issue write must be not performed")
    blockers = field("Handoff", "Open questions/blockers")
    if status == "ready" and blockers is not None and (not isinstance(blockers, str) or blockers.lower() != "none"):
        findings.append("a ready plan must have no open question or blocker")

    for number, line in numbered_lines(text):
        if ACCOUNT_ID.search(line):
            findings.append(f"line {number} holds what looks like a Jira account ID; assignment stays automatic")
    readings = [text, *("\n".join(LINE_END.split(view)) for view in views or ())]
    for finding in scan_lines(str(path), view_lines(readings)):
        findings.append(f"line {finding['line']} holds a credential ({finding['rule']})")

    creation_ready = not findings and status == "ready" and approval == creation_approval == "approved"
    if for_creation and not findings and not creation_ready:
        findings.append("the plan is not ready and approved for creation: Status ready and both approval fields approved are required")
    return {
        "plan": str(path),
        "runId": run_id if isinstance(run_id, str) and RUN_ID_RE.fullmatch(run_id) and run_id == path.parent.name else None,
        "status": status if isinstance(status, str) and status in STATUSES else None,
        "approval": approval if isinstance(approval, str) and approval in APPROVALS else None,
        "creationReady": creation_ready,
        "findings": findings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("plan", type=Path, help="the run-scoped task-creation-plan.md")
    parser.add_argument("--for-creation", action="store_true", help="also require a ready plan with both approvals")
    args = parser.parse_args(argv)
    try:
        data = args.plan.read_bytes()
        wide = decode_wide(data)
        text = wide if wide is not None else data.decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        print(json.dumps({"plan": str(args.plan), "error": str(exc)}, indent=2))
        return 2
    result = check(args.plan, text, args.for_creation, decode_views(data))
    print(json.dumps(result, indent=2))
    return 1 if result["findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
