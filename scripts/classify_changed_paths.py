#!/usr/bin/env python3
"""Classify changed repository paths by the Agent Context rules that depend on them.

One definition serves every consumer: the pre-push review gate
(``review_approval.py``), the release planner (``agent_context_release.py``),
upstream contribution checks (``upstream_projection_contribution.py``), and
agents that must decide, before a commit or a connector write, whether a change
needs an independent review, publishes a release, changes skill-sync lock
inputs, touches upstream-sensitive controls, or carries a path that must never
be tracked.

Usage:
  python scripts/classify_changed_paths.py --paths docs/a.md logs/x.json
  python scripts/classify_changed_paths.py --commit HEAD
  python scripts/classify_changed_paths.py --range origin/main..HEAD
  git diff --name-only -z | python scripts/classify_changed_paths.py --stdin

Paths are normalized before the `logs/` exemption and the `state.json` rule
apply (`logs/../scripts/x.py` is `scripts/x.py`; a path leaving the repository
is never exempt). The `logs/` exemption matches the exact case, as Git paths do,
and the `state.json` rule, which forbids, matches any case.

Exit status: 0 when classified, 1 when a forbidden tracked path is present,
2 on invalid arguments, a Git failure or an empty `--stdin`.
"""

from __future__ import annotations

import argparse
import json
import posixpath
import re
import sys
from pathlib import Path
from typing import Iterable

# Some callers load this module directly by its file path.
_SCRIPTS_DIRECTORY = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIRECTORY not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIRECTORY)

from script_helpers import run_git  # noqa: E402

# Changes limited to these prefixes need no independent review and publish no release.
LOGS_PREFIX = "logs/"
REVIEW_EXEMPT_PREFIXES = (LOGS_PREFIX,)
RELEASE_IGNORED_PREFIXES = (LOGS_PREFIX,)
SKILL_SOURCE_PREFIX = ".agents/skills/"
SKILL_SYNC_FILES = frozenset({".agents/manifest.yaml", ".agents/skill-sync-lock.json"})
UPSTREAM_SENSITIVE_PREFIXES = (".github/", "setup/")
UPSTREAM_SENSITIVE_PATHS = frozenset(
    {
        ".agents/company-internal-paths.txt",
        ".agents/public-author-emails.txt",
        ".agents/public-denylist.txt",
        ".agents/public-paths.txt",
        ".agents/repository-content-sync-paths.txt",
        ".gitattributes",
        "requirements-dev.txt",
        "scripts/agent_context_release.py",
        "scripts/classify_changed_paths.py",
        "scripts/evidence_store.py",
        "scripts/github_api.py",
        "scripts/lint_knowledge_base.py",
        "scripts/local_checks.py",
        "scripts/publish_projection_release.py",
        "scripts/publish_release.py",
        "scripts/publish_repository_projection.py",
        "scripts/refresh_knowledge_index.py",
        "scripts/commit_msg_hook.py",
        "scripts/repository_identity.py",
        "scripts/review_approval.py",
        "scripts/run_checks.py",
        "scripts/scan_sensitive_content.py",
        "scripts/script_helpers.py",
        "scripts/sync_repository_content.py",
        "scripts/upstream_projection_contribution.py",
        "scripts/validate_commit_message.py",
        "scripts/verify_skill_sync.py",
    }
)
# Inputs of the Windows setup and PowerShell tests: a change to one of them makes the
# local checks add the PowerShell tests, which run only locally on Windows
# (`run_checks.py --check powershell-tests`): `check-setup-platforms.yml` stays disabled.
SETUP_PLATFORM_PREFIXES = ("setup/",)
SETUP_PLATFORM_PATHS = frozenset(
    {
        "scripts/verify_skill_sync.py",
        "scripts/run_checks.py",
        "scripts/review_approval.py",
        "scripts/classify_changed_paths.py",
        "scripts/local_checks.py",
        "scripts/tests/test_claude_skill_sync.py",
        "scripts/tests/test_claude_skill_effort.py",
        "scripts/tests/test_claude_app_bootstrap.py",
        "scripts/tests/test_codex_config_sync.py",
        ".agents/skills/skill-updater/scripts/package_skill.py",
        ".agents/skills/skill-updater/scripts/package_skills.py",
        ".agents/skills/skill-updater/scripts/quick_validate.py",
        ".github/workflows/check-setup-platforms.yml",
    }
)
SETUP_PLATFORM_TEST_PREFIXES = ("scripts/tests/test_setup_", "scripts/tests/test_skill_sync_")
# Derived-state mode: development state is projected from immutable runs, never tracked
# (the same rule as the `logs/Development/**/state.json` entry of .gitignore).
DEVELOPMENT_LOGS_PREFIX = "logs/Development/"
DERIVED_STATE_NAME = "state.json"


class ClassificationError(RuntimeError):
    pass


def normalize_path(path: str) -> str | None:
    """The normalized repository path, or None when it is absolute or leaves the repository.

    `logs/../scripts/x.py` resolves to `scripts/x.py`, so a prefix exemption never applies to a path that only starts
    with the prefix as written. The case is kept: Git paths are case-sensitive, so `LOGS/x.py` is not under the exempt
    `logs/`; only `is_forbidden_tracked`, which tightens, compares case-folded.
    """
    normalized = posixpath.normpath(path.replace("\\", "/"))
    if normalized.startswith("/") or normalized == ".." or normalized.startswith("../") or re.match(r"[A-Za-z]:", normalized):
        return None
    return normalized


def _under(path: str, prefixes: tuple[str, ...]) -> bool:
    normalized = normalize_path(path)
    return normalized is not None and normalized.startswith(prefixes)


def requires_review(path: str) -> bool:
    return not _under(path, REVIEW_EXEMPT_PREFIXES)


def is_release_relevant(path: str) -> bool:
    return not _under(path, RELEASE_IGNORED_PREFIXES)


def affects_skill_sync(path: str) -> bool:
    """Whether `path` is an input of the skill-sync lock (skills, manifests, or the lock)."""
    if path.startswith(SKILL_SOURCE_PREFIX) or path in SKILL_SYNC_FILES:
        return True
    parts = path.split("/")
    return len(parts) == 4 and parts[:2] == [".agents", "repository"] and parts[3] == "manifest.yaml"


def affects_setup_platforms(path: str) -> bool:
    """Whether `path` is an input of the setup tests that differ between Windows and other systems."""
    if path in SETUP_PLATFORM_PATHS or path.startswith(SETUP_PLATFORM_PREFIXES):
        return True
    if path.startswith("scripts/tests/") and path.count("/") == 2:
        return path.endswith(".ps1") or (path.endswith(".py") and path.startswith(SETUP_PLATFORM_TEST_PREFIXES))
    return False


def is_upstream_sensitive(path: str) -> bool:
    """Whether an upstream contribution touching `path` needs explicit maintainer acceptance.

    The path compares case-folded, as the projection path rules match it.
    """
    folded = path.casefold()
    return folded in UPSTREAM_SENSITIVE_PATHS or folded.startswith(UPSTREAM_SENSITIVE_PREFIXES)


def is_forbidden_tracked(path: str) -> bool:
    """Whether `path` must never enter a commit."""
    normalized = normalize_path(path)
    if normalized is None:
        return False
    folded = normalized.casefold()
    return folded.startswith(DEVELOPMENT_LOGS_PREFIX.casefold()) and folded.rsplit("/", 1)[-1] == DERIVED_STATE_NAME


def classify(paths: Iterable[str]) -> dict[str, object]:
    """Summarize the rules triggered by a set of changed paths.

    A change set needs review or publishes a release as soon as one path does,
    so a commit that touches ``logs/**`` and any other path counts as both.
    """
    unique = sorted(set(paths))
    return {
        "pathCount": len(unique),
        "requiresReview": any(requires_review(path) for path in unique),
        "releaseRelevant": any(is_release_relevant(path) for path in unique),
        "affectsSkillSync": any(affects_skill_sync(path) for path in unique),
        "affectsSetupPlatforms": any(affects_setup_platforms(path) for path in unique),
        "upstreamSensitivePaths": [path for path in unique if is_upstream_sensitive(path)],
        "forbiddenTrackedPaths": [path for path in unique if is_forbidden_tracked(path)],
    }


def _git(root: Path, *arguments: str) -> str:
    # A push sends the original objects, never those of `refs/replace`.
    return run_git(root, "--no-replace-objects", *arguments, error=ClassificationError).stdout


def resolve_commit(root: Path, revision: str) -> str:
    """The SHA of the one commit `revision` names; a range or anything else raises `ClassificationError`."""
    sha = _git(root, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}").strip()
    # `^REV` resolves to `^<sha>`, which is no commit either.
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
        raise ClassificationError(f"revision {revision!r} does not name one commit")
    return sha


def commit_paths(root: Path, revision: str) -> list[str]:
    """List the paths one commit changes against its first parent.

    A merge is judged by its first-parent diff, as the pre-push gate does before it adds what a merge drops.
    Renames are split into a deletion and an addition, so moving a file out of
    ``logs/`` counts as a change outside it.
    """
    sha, *parents = _git(root, "rev-list", "--parents", "-n", "1", "--end-of-options", revision).split()
    if parents:
        # Porcelain `git diff` follows `diff.relative`, `diff.ignoreSubmodules` and `diff.orderFile`; these options
        # keep every path, gitlinks included, and a missing order file from failing the listing.
        output = _git(
            root, "diff", "--no-renames", "--no-relative", "--ignore-submodules=none", "-O/dev/null",
            "--name-only", "-z", parents[0], sha, "--",
        )
    else:
        output = _git(root, "diff-tree", "--root", "--no-commit-id", "--no-renames", "--name-only", "-r", "-z", sha)
    return [path for path in output.split("\0") if path]


def range_paths(root: Path, revision_range: str) -> list[str]:
    """List every path changed by any commit of `revision_range`, commit by commit.

    The union of per-commit changes is used instead of the net diff, because the
    review gate and the release planner both judge each commit on its own.
    """
    output = _git(root, "rev-list", "--end-of-options", revision_range)
    paths: set[str] = set()
    for sha in output.split():
        paths.update(commit_paths(root, sha))
    return sorted(paths)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--paths", nargs="+", help="Repository-relative paths with forward slashes")
    source.add_argument("--commit", action="append", help="Commit whose changed paths are classified; repeatable")
    source.add_argument("--range", dest="revision_range", help="Revision range such as origin/main..HEAD")
    source.add_argument("--stdin", action="store_true", help="Read NUL- or newline-separated paths from stdin")
    parser.add_argument("--repository", default=".", help="Repository checkout for --commit and --range")
    parser.add_argument("--list-paths", action="store_true", help="Include the classified paths in the output")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.repository)
    try:
        if args.paths:
            paths = list(args.paths)
        elif args.commit:
            # Each --commit names one commit; a range is refused instead of being read at its tip only.
            shas = [resolve_commit(root, revision) for revision in args.commit]
            paths = [path for sha in shas for path in commit_paths(root, sha)]
        elif args.revision_range:
            paths = range_paths(root, args.revision_range)
        else:
            data = sys.stdin.read()
            separator = "\0" if "\0" in data else "\n"
            paths = [path.strip("\r") for path in data.split(separator) if path.strip()]
            if not paths:
                raise ClassificationError("--stdin received no paths; an empty input is not a classification")
    except ClassificationError as error:
        print(str(error), file=sys.stderr)
        return 2
    result = classify(paths)
    if args.list_paths:
        result["paths"] = sorted(set(paths))
    print(json.dumps(result, indent=2))
    return 1 if result["forbiddenTrackedPaths"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
