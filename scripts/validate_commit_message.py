#!/usr/bin/env python3
"""Validate commit messages against the Agent Context commit convention.

The convention comes from `.agents/preferences.md`: a Conventional Commit
subject `<type>[optional scope]: <description>` with a lowercase type from the
listed set, and no Jira ticket key anywhere in the message. A body must follow
the subject after one blank line, as the Conventional Commits specification
requires. The Jira-key check matches the key shape, so a false positive such as
`PR-39` must be reworded (for example, "pull request 39"). A line that starts
with `Instruction-Migration:` must name a timestamped run ID, such as
`20261006T000000Z-move-rules`, because `instruction_rule_ledger.py` replays
every commit with such a line as an instruction migration: a placeholder such
as `none` would otherwise reach `main` and fail the coverage check of every
later push. With `--identity`,
the author and committer names of each inspected commit must also equal the
required Git identity. The message of a merge commit is reported as skipped,
because Git writes its default subject; its identity is still checked, except
for a merge that GitHub itself committed (committer `GitHub`, such as a pull
request branch update), whose identity is not the person's.

Usage:
  python scripts/validate_commit_message.py --message "fix(scripts): handle empty input"
  python scripts/validate_commit_message.py --message-file message.txt
  python scripts/validate_commit_message.py --commit HEAD --identity WBLD4A
  python scripts/validate_commit_message.py --range origin/main..HEAD --identity WBLD4A

A range that holds no commit is invalid, with an `errors` entry, unless
`--allow-empty` is given.

Exit status: 0 when every message is valid, 1 when one is not, 2 on invalid
arguments or a Git failure.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path

from project_development_state import RUN_ID_RE, run_id_time
from script_helpers import git_output, resolve_commit

COMMIT_TYPES = ("feat", "fix", "refactor", "test", "docs", "build", "ci", "perf", "style", "chore", "revert")
SUBJECT_PATTERN = re.compile(rf"({'|'.join(COMMIT_TYPES)})(\([a-z0-9][a-z0-9._/-]*\))?!?: \S.*")
# Standard identifiers such as UTF-8, SHA-256, AES-256, ISO-8601, RFC-9110, or
# GPT-5 share the Jira key shape and are not ticket keys.
# A key may touch `_`, a separator, or a lowercase letter after it, but not a letter or digit before it;
# no uppercase hex digit may follow, so the segments of an uppercase GUID are not keys.
JIRA_KEY_PATTERN = re.compile(r"(?<![A-Za-z0-9])(?!(?:AES|CVE|CWE|ECMA|GPT|IEC|ISO|RFC|SHA|SQL|UTF)-\d)[A-Z][A-Z0-9_]+-\d+(?![0-9A-F])")
# The lines `instruction_rule_ledger.py` reads as a migration trailer, anywhere in the message.
MIGRATION_TRAILER_LINE = re.compile(r"^Instruction-Migration:(.*)$", re.M)
# GitHub commits the merges it makes itself, such as the branch updates of update-pr-branches.yml.
SERVER_MERGE_COMMITTER = "GitHub"
RECORD_SEPARATOR = "\x1e"
FIELD_SEPARATOR = "\x00"
LOG_FORMAT = "%x1e%H%x00%P%x00%an%x00%cn%x00%B"


class CommitMessageError(RuntimeError):
    pass


def is_conventional_subject(subject: str) -> bool:
    return SUBJECT_PATTERN.fullmatch(subject) is not None


def jira_keys(text: str) -> list[str]:
    return sorted(set(JIRA_KEY_PATTERN.findall(text)))


def split_message(message: str) -> tuple[str, list[str]]:
    lines = message.strip().splitlines()
    return (lines[0].strip() if lines else ""), lines[1:]


def migration_trailer_errors(message: str) -> list[str]:
    errors = []
    for match in MIGRATION_TRAILER_LINE.finditer(message):
        value = match.group(1).strip()
        if not (RUN_ID_RE.fullmatch(value) and run_id_time(value)):
            errors.append(f"the Instruction-Migration trailer {value!r} is not a timestamped run ID")
    return errors


def message_errors(message: str) -> list[str]:
    subject, rest = split_message(message)
    errors = []
    if not subject:
        errors.append("the message is empty")
    elif not is_conventional_subject(subject):
        errors.append(
            "the subject is not '<type>[(scope)][!]: <description>' with a type from "
            + ", ".join(COMMIT_TYPES)
            + " and a lowercase scope"
        )
    if rest and rest[0].strip():
        errors.append("the subject must be followed by a blank line before the body")
    keys = jira_keys(message)
    if keys:
        errors.append("the message contains Jira keys: " + ", ".join(keys))
    errors.extend(migration_trailer_errors(message))
    return errors


def identity_errors(author: str, committer: str, expected: str) -> list[str]:
    errors = []
    if author != expected:
        errors.append(f"the author is {author!r}, expected {expected!r}")
    if committer != expected:
        errors.append(f"the committer is {committer!r}, expected {expected!r}")
    return errors


def _git(root: Path, *arguments: str) -> str:
    return git_output(root, *arguments, error=CommitMessageError)


def read_commits(root: Path, revisions: list[str], revision_range: str | None) -> list[dict[str, object]]:
    """Read commit identities and raw messages, oldest first for a range."""
    if revision_range is not None:
        arguments = ["log", "--no-show-signature", "--encoding=UTF-8", "--reverse", f"--format={LOG_FORMAT}", "--end-of-options", revision_range]
    else:
        # Each --commit names one commit; a range is refused instead of being checked at its tip only.
        shas = [resolve_commit(root, revision, error=CommitMessageError) for revision in revisions]
        arguments = ["log", "--no-show-signature", "--encoding=UTF-8", "--no-walk=unsorted", f"--format={LOG_FORMAT}", "--end-of-options", *shas]
    commits = []
    for record in _git(root, *arguments).split(RECORD_SEPARATOR)[1:]:
        sha, parents, author, committer, message = record.split(FIELD_SEPARATOR, 4)
        commits.append(
            {
                "sha": sha,
                "parents": parents.split(),
                "author": author,
                "committer": committer,
                "message": message,
            }
        )
    return commits


def inspect_commit(commit: dict[str, object], identity: str | None) -> dict[str, object]:
    subject, _ = split_message(str(commit["message"]))
    result: dict[str, object] = {"source": commit["sha"], "subject": subject}
    is_merge = len(commit["parents"]) > 1
    # Git writes a merge's default subject, so its message is not checked; its identity still is,
    # except for a merge GitHub made itself (SERVER_MERGE_COMMITTER).
    errors = [] if is_merge else message_errors(str(commit["message"]))
    server_side = is_merge and commit["committer"] == SERVER_MERGE_COMMITTER
    if identity is not None and not server_side:
        errors.extend(identity_errors(str(commit["author"]), str(commit["committer"]), identity))
    result.update({"valid": not errors, "errors": errors})
    if is_merge:
        result["skipped"] = "merge commit"
    return result


def message_findings(
    commits: list[dict[str, object]], requires_review: Callable[[str], bool]
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Split the message errors of `commits` as the `commit-messages` check and the pre-push gate both judge them.

    Each commit also carries its changed `paths`. A merge is skipped; an error is
    blocking when the commit changes a path `requires_review` accepts, else a warning.
    """
    errors, warnings = [], []
    for commit in commits:
        inspection = inspect_commit(commit, None)
        if inspection.get("skipped") or not inspection["errors"]:
            continue
        entry = {"commit": inspection["source"], "subject": inspection["subject"], "errors": inspection["errors"]}
        (errors if any(requires_review(path) for path in commit["paths"]) else warnings).append(entry)
    return errors, warnings


def inspect_message(source: str, message: str) -> dict[str, object]:
    errors = message_errors(message)
    return {"source": source, "subject": split_message(message)[0], "valid": not errors, "errors": errors}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--message", help="Complete commit message to validate")
    source.add_argument("--message-file", help="UTF-8 file holding the complete commit message")
    source.add_argument("--commit", action="append", help="Commit whose message is validated; repeatable")
    source.add_argument("--range", dest="revision_range", help="Revision range such as origin/main..HEAD")
    parser.add_argument("--allow-empty", action="store_true", help="Accept a --range that holds no commit")
    parser.add_argument("--repository", default=".", help="Repository checkout for --commit and --range")
    parser.add_argument("--identity", help="Required author and committer name for --commit and --range")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.identity is not None and not (args.commit or args.revision_range):
        parser.error("--identity applies only to --commit and --range")
    try:
        if args.message is not None:
            results = [inspect_message("message", args.message)]
        elif args.message_file is not None:
            text = Path(args.message_file).read_text(encoding="utf-8-sig")
            results = [inspect_message(args.message_file, text)]
        else:
            commits = read_commits(Path(args.repository), args.commit or [], args.revision_range)
            results = [inspect_commit(commit, args.identity) for commit in commits]
    except (CommitMessageError, OSError, UnicodeDecodeError) as error:
        print(str(error), file=sys.stderr)
        return 2
    errors = [] if results or args.allow_empty else ["the revision range holds no commit"]
    valid = all(result["valid"] for result in results) and not errors
    report = {"valid": valid, "count": len(results), "results": results}
    if errors:
        report["errors"] = errors
    print(json.dumps(report, indent=2))
    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
