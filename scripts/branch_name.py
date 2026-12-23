#!/usr/bin/env python3
"""Build or validate a development branch name under the Agent Context rule.

The rule comes from the Branch naming section of `.agents/publication-preferences.md`: the
name is exactly `<jira-ticket-number>-<jira-task-name>`, every space becomes
`-`, every run of hyphens collapses to one, and the final name must not contain
any of ``~¨`',^:?*[\\]``. Characters outside that normalization are never
removed or replaced: a Jira summary that still breaks the rule is reported so
the branch is not created. The name must also be a valid Git branch name that
Git for Windows can store as a ref file, so it cannot contain `"`, `<`, `>` or `|`.

Usage:
  python scripts/branch_name.py build --key PROJ-456 --summary "Add export button to report"
  python scripts/branch_name.py validate PROJ-456-Add-export-button-to-report
  python scripts/branch_name.py validate NAME --key PROJ-456 --summary "Add export button to report"

Exit status: 0 when the name is valid, 1 when it is not, 2 on invalid arguments.
"""

from __future__ import annotations

import argparse
import json
import re

JIRA_KEY_PATTERN = re.compile(r"[A-Z][A-Z0-9_]+-\d+")
BRANCH_PREFIX_PATTERN = re.compile(r"[A-Z][A-Z0-9_]+-\d+-\S")
# `$`, `;` and `&` (with the backtick) are the characters that can run a command when a name is interpolated into a
# shell; parentheses, braces and `!` cannot without them, and Jira summaries use them, so they stay allowed.
FORBIDDEN_CHARACTERS = "~¨`',^:?*[\\]$;&"
# Windows file names refuse these besides `:?*\`, which FORBIDDEN_CHARACTERS already holds.
WINDOWS_REF_CHARACTERS = '"<>|'
HYPHEN_RUN_PATTERN = re.compile(r"-{2,}")


def build(key: str, summary: str) -> str:
    """Apply the preference normalization to an authoritative Jira key and summary.

    Surrounding whitespace of each input is trimmed first, as Jira does for summaries.
    """
    name = f"{key.strip()}-{summary.strip()}".replace(" ", "-")
    return HYPHEN_RUN_PATTERN.sub("-", name)


def git_ref_errors(name: str) -> list[str]:
    """Report the `git check-ref-format --branch` and Windows ref-file rules that `name` breaks."""
    errors = []
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in name):
        errors.append("contains a control character")
    if " " in name:
        errors.append("contains a space")
    windows = sorted({character for character in name if character in WINDOWS_REF_CHARACTERS})
    if windows:
        errors.append("contains characters Windows cannot store in a ref: " + " ".join(windows))
    if ".." in name:
        errors.append("contains '..'")
    if "@{" in name:
        errors.append("contains '@{'")
    if name == "@":
        errors.append("is '@'")
    if name.startswith("-"):
        errors.append("starts with '-'")
    if name.startswith("/") or name.endswith("/") or "//" in name:
        errors.append("has an empty path component")
    if name.endswith("."):
        errors.append("ends with '.'")
    for component in name.split("/"):
        if component.startswith("."):
            errors.append(f"has a component starting with '.': {component!r}")
        if component.endswith(".lock"):
            errors.append(f"has a component ending with '.lock': {component!r}")
    return errors


def validate(name: str, key: str | None = None, summary: str | None = None) -> list[str]:
    errors = []
    if not name:
        return ["the branch name is empty"]
    found = sorted({character for character in name if character in FORBIDDEN_CHARACTERS})
    if found:
        errors.append("contains forbidden characters: " + " ".join(found))
    if "--" in name:
        errors.append("contains a run of hyphens")
    if not BRANCH_PREFIX_PATTERN.match(name):
        errors.append("does not start with '<JIRA-KEY>-' followed by the task name")
    errors.extend(git_ref_errors(name))
    if key is not None:
        if not JIRA_KEY_PATTERN.fullmatch(key.strip()):
            errors.append(f"the Jira key {key!r} is not an uppercase issue key")
        elif summary is None and not name.startswith(f"{key.strip()}-"):
            errors.append(f"does not start with the Jira key {key.strip()!r}")
    if key is not None and summary is not None:
        expected = build(key, summary)
        if name != expected:
            errors.append(f"differs from the name built from the Jira issue: {expected!r}")
    return errors


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    build_command = commands.add_parser("build", help="Build the branch name from a Jira key and summary")
    build_command.add_argument("--key", required=True, help="Authoritative Jira issue key")
    build_command.add_argument("--summary", required=True, help="Authoritative Jira issue summary")
    validate_command = commands.add_parser("validate", help="Validate an existing or proposed branch name")
    validate_command.add_argument("name", help="Branch name without refs/heads/")
    validate_command.add_argument("--key", help="Jira issue key the name must start with")
    validate_command.add_argument("--summary", help="Jira issue summary; requires --key")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "build":
        name = build(args.key, args.summary)
        errors = validate(name, args.key)
    else:
        if args.summary is not None and args.key is None:
            parser.error("--summary requires --key")
        name = args.name
        errors = validate(name, args.key, args.summary)
    print(json.dumps({"branch": name, "valid": not errors, "errors": errors}, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
