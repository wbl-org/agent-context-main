#!/usr/bin/env python3
"""Check that a change touches only the intended paths and carries no churn.

Before a commit, an agent confirms that only the intended files changed and
that no temporary file remains. This script compares:

- by default, the working tree and the index with `HEAD`, plus untracked files;
- with `--base REV`, the working tree with `REV`, plus untracked files;
- with `--base REV --head REV`, two commits.

It reports:

- `outOfScope`: a changed or untracked path that matches no `--allow` pattern;
- `leftovers`: a changed or untracked path that looks temporary, such as an
  editor backup (`*~`, `*.swp`, `*.bak`), a merge leftover (`*.orig`,
  `*.rej`), a `*.tmp` file, or a cache (`__pycache__/`, `.pytest_cache/`,
  `*.pyc`, `.coverage`), even inside the scope;
- `whitespaceOnly`: a file whose changes vanish when whitespace and blank lines
  are ignored;
- `lineEndingOnly`: a file whose changes vanish when a carriage return at the
  end of a line is ignored;
- `modeOnly`: a file whose only change is its mode, such as the executable bit.

`--allow` patterns use `fnmatch` on the repository-relative path, so `*` also
matches `/`: `scripts/tests/*` covers every file below that directory, and
`--allow '*'` checks only leftovers and churn. Files that Git ignores are not
listed.

Usage:
  python scripts/check_diff_scope.py --allow 'scripts/tests/*' --allow 'docs/testing.md'
  python scripts/check_diff_scope.py --repository ../app --base origin/main --head HEAD --allow 'src/*'

Exit status: 0 without findings, 1 with findings, 2 when Git fails or an
argument is invalid.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

from script_helpers import run_bounded

sys.dont_write_bytecode = True

TEMPORARY_NAMES = (
    "*~", "*.swp", "*.swo", "*.bak", "*.orig", "*.rej", "*.tmp", "*.temp", "*.pyc", "*.pyo", ".coverage", ".DS_Store", "Thumbs.db",
)
TEMPORARY_DIRECTORIES = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "htmlcov"})
UNCHANGED = ("0", "0")
BINARY = ("-", "-")
FINDINGS = ("outOfScope", "leftovers", "whitespaceOnly", "lineEndingOnly", "modeOnly")


class ScopeError(RuntimeError):
    """Git cannot answer."""


def git(root: Path, *arguments: str) -> str:
    try:
        completed = run_bounded(["git", "-C", str(root), "-c", "core.quotePath=false", *arguments], binary=True)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ScopeError(f"git {' '.join(arguments[:2])} unavailable: {error}") from error
    if completed.returncode != 0:
        raise ScopeError(f"git {' '.join(arguments[:2])} failed: {completed.stderr.decode('utf-8', 'replace').strip()}")
    return completed.stdout.decode("utf-8", "replace")


def numstat(root: Path, revisions: list[str], *options: str) -> dict[str, tuple[str, str]]:
    """Return the added and deleted line counts of each changed path, as Git prints them."""
    counts = {}
    for entry in git(root, "diff", "--numstat", "-z", "--no-renames", *options, "--end-of-options", *revisions, "--").split("\0"):
        if entry:
            added, deleted, path = entry.split("\t", 2)
            counts[path] = (added, deleted)
    return counts


def mode_changes(root: Path, revisions: list[str]) -> set[str]:
    """Return the paths whose mode changed, leaving out additions and deletions."""
    fields = git(root, "diff", "--raw", "-z", "--no-renames", "--end-of-options", *revisions, "--").split("\0")
    changed = set()
    for meta, path in zip(fields[0::2], fields[1::2]):
        modes = meta.lstrip(":").split()[:2]
        if len(modes) == 2 and modes[0] != modes[1] and "000000" not in modes:
            changed.add(path)
    return changed


def is_temporary(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return bool(TEMPORARY_DIRECTORIES.intersection(parts[:-1])) or any(fnmatchcase(parts[-1], pattern) for pattern in TEMPORARY_NAMES)


def check_scope(root: Path, allow: list[str], base: str | None = None, head: str | None = None) -> dict:
    revisions = [base or "HEAD", *([head] if head else [])]
    plain = numstat(root, revisions)
    without_whitespace = numstat(root, revisions, "--ignore-all-space", "--ignore-blank-lines")
    without_carriage_returns = numstat(root, revisions, "--ignore-cr-at-eol")
    untracked = [] if head else [path for path in git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0") if path]
    changed = sorted(set(plain) | set(untracked))
    content = {path: counts for path, counts in plain.items() if counts not in (UNCHANGED, BINARY)}
    line_endings = sorted(path for path in content if without_carriage_returns.get(path, UNCHANGED) == UNCHANGED)
    report = {
        "repository": str(root),
        "compared": {"base": revisions[0], "head": head or "working-tree"},
        "allow": allow,
        "changedPaths": len(changed),
        "untrackedPaths": len(untracked),
        "outOfScope": [path for path in changed if not any(fnmatchcase(path, pattern) for pattern in allow)],
        "leftovers": [path for path in changed if is_temporary(path)],
        "whitespaceOnly": sorted(
            path for path in content if path not in line_endings and without_whitespace.get(path, UNCHANGED) == UNCHANGED
        ),
        "lineEndingOnly": line_endings,
        "modeOnly": sorted(path for path in mode_changes(root, revisions) if plain.get(path) == UNCHANGED),
    }
    report["valid"] = not any(report[finding] for finding in FINDINGS)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--allow", action="append", required=True, help="fnmatch pattern of an intended path; repeat as needed")
    parser.add_argument("--repository", type=Path, default=Path("."), help="Checkout to inspect (default: current directory)")
    parser.add_argument("--base", help="Compare with this revision instead of HEAD")
    parser.add_argument("--head", help="Compare --base with this commit instead of the working tree")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.head and not args.base:
        parser.error("--head needs --base")
    try:
        root = Path(git(args.repository, "rev-parse", "--show-toplevel").strip())
        report = check_scope(root, args.allow, args.base, args.head)
    except (ScopeError, OSError) as error:
        print(f"check_diff_scope: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
