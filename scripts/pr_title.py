#!/usr/bin/env python3
"""Build or validate a pull-request title under the Agent Context rule.

The rule comes from the Pull-request titles section of `.agents/publication-preferences.md`:
in a Jira-controlled repository the title starts with the authoritative Jira
key, then one space and the description (`PROJ-3210 Add export button`).
Validation also accepts a colon after the key (`PROJ-3210: ...`). The key is an
uppercase issue key whose number does not start with `0`, so a placeholder such
as `PROJ-0000` never passes: without a real key, no pull request is created.

Usage:
  python scripts/pr_title.py build --key PROJ-3210 --description "Add export button"
  python scripts/pr_title.py build --branch PROJ-3210-Add-export-button --description "Add export button"
  python scripts/pr_title.py validate "PROJ-3210 Add export button" (--key PROJ-3210 | --branch <branch>)

Exit status: 0 when the title is valid, 1 when it is not, 2 on invalid arguments.
"""

from __future__ import annotations

import argparse
import json
import re

JIRA_KEY_PATTERN = re.compile(r"[A-Z][A-Z0-9_]+-[1-9]\d*")
TITLE_PATTERN = re.compile(r"(?P<key>[A-Z][A-Z0-9_]+-\d+)(?::)? +(?P<description>\S.*)", re.DOTALL)
LEADING_KEY_PATTERN = re.compile(r"(?P<key>[A-Z][A-Z0-9_]+-\d+)(?=$|[^0-9])")


def key_from_branch(branch: str) -> str | None:
    """Return the Jira key that starts a branch name, if any."""
    match = LEADING_KEY_PATTERN.match(branch.strip().removeprefix("refs/heads/"))
    return match.group("key") if match else None


def build(key: str, description: str) -> str:
    """Put the key first and drop a copy of it that already starts the description."""
    key = key.strip()
    text = description.strip()
    if text.startswith(key) and not text[len(key):len(key) + 1].isalnum():
        text = text[len(key):].lstrip(" :-").strip()
    return f"{key} {text}"


def validate(title: str, key: str | None = None) -> list[str]:
    errors = []
    if key is not None and not JIRA_KEY_PATTERN.fullmatch(key.strip()):
        errors.append(f"the Jira key {key!r} is not an uppercase issue key with a number not starting with 0")
    match = TITLE_PATTERN.fullmatch(title.strip())
    if not match:
        errors.append("does not start with '<JIRA-KEY> ' or '<JIRA-KEY>: ' followed by a description")
        return errors
    found = match.group("key")
    if not JIRA_KEY_PATTERN.fullmatch(found):
        errors.append(f"starts with {found!r}, a placeholder and not a Jira issue key")
    if key is not None and found != key.strip():
        errors.append(f"starts with {found!r}, not the Jira key {key.strip()!r}")
    return errors


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    build_command = commands.add_parser("build", help="Build the title from a Jira key and a description")
    build_command.add_argument("--description", required=True, help="Pull-request description text")
    validate_command = commands.add_parser("validate", help="Validate an existing or proposed title")
    validate_command.add_argument("title", help="Pull-request title")
    for command in (build_command, validate_command):
        source = command.add_mutually_exclusive_group(required=True)
        source.add_argument("--key", help="Authoritative Jira issue key")
        source.add_argument("--branch", help="Head branch whose leading Jira key the title must start with")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    key = args.key
    if args.branch is not None:
        key = key_from_branch(args.branch)
        if key is None:
            print(json.dumps({"title": None, "valid": False, "errors": [f"branch {args.branch!r} does not start with a Jira key"]}, indent=2))
            return 1
    title = build(key, args.description) if args.command == "build" else args.title
    errors = validate(title, key)
    print(json.dumps({"title": title, "valid": not errors, "errors": errors}, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
