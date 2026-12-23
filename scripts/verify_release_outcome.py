#!/usr/bin/env python3
"""Verify the release outcome of a pushed Agent Context head.

This is the final release verification for a publisher with a Git checkout. The release planner (`agent_context_release.py`)
decides, from the local release tags and history, which outcome the head has:

- `released`: a release tag points to the head;
- `covered`: the head is behind the latest release, which includes it;
- `not-required`: every commit since the latest release changes only
  `logs/**`, so no release is due;
- `missing`: a release is due, but no tag points to the head or past it yet,
  for example while the release workflow is still running.

The release workflow creates the tag before it publishes the release, so for an
outcome with a tag, `gh release view` must also show a published, non-draft
release; `--offline` skips that check and reports `publication: not-checked`.
The local tags must be current: `--fetch` fetches them first, never prompts for
credentials, and fails after `FETCH_TIMEOUT_SECONDS`. Stale tags can only turn
an outcome into `missing`, never into a false success. Diverged history between
the head and the latest release fails closed.

Usage:
  python scripts/verify_release_outcome.py --head origin/main --fetch
  python scripts/verify_release_outcome.py --head <sha> --offline

Exit status: 0 when the outcome is `released`, `covered`, or `not-required`
and its release is published (or `--offline`), 1 when the release is missing
or unpublished, 2 on invalid arguments, diverged history, or a Git or `gh`
failure, a timed-out fetch included.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from agent_context_release import ReleaseError, build_plan
from repository_identity import AGENT_CONTEXT_REPOSITORY, REPOSITORY_PATTERN
from script_helpers import GIT_TIMEOUT_SECONDS, run_bounded

CHECKOUT = Path(__file__).resolve().parents[1]
DEFAULT_REPOSITORY = AGENT_CONTEXT_REPOSITORY
FETCH_TIMEOUT_SECONDS = 120
OUTCOMES = {
    "tag-exists": "released",
    "superseded": "covered",
    "no-release-relevant-changes": "not-required",
    "release": "missing",
    "initial-release": "missing",
}


def fetch_tags(root: Path, remote: str) -> None:
    """Fetch the branches and tags of `remote` without prompting for credentials.

    The error output goes to a file rather than a pipe: on Windows, a remote
    helper that outlives a killed Git would hold a pipe open and keep the call
    waiting past its timeout.
    """
    arguments = ["fetch", "--quiet", "--tags", "--", remote]
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    with tempfile.TemporaryFile() as stderr:
        try:
            completed = subprocess.run(
                ["git", "-C", str(root), *arguments],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=stderr,
                env=environment,
                timeout=FETCH_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise ReleaseError(f"git {' '.join(arguments)} timed out after {FETCH_TIMEOUT_SECONDS} seconds") from None
        stderr.seek(0)
        message = stderr.read().decode("utf-8", errors="replace").strip()
    if completed.returncode != 0:
        raise ReleaseError(f"git {' '.join(arguments)} failed: {message}")


def _gh(*arguments: str) -> subprocess.CompletedProcess[str]:
    try:
        return run_bounded(["gh", *arguments], timeout=GIT_TIMEOUT_SECONDS,
                           stdin=subprocess.DEVNULL, env={**os.environ, "GH_PROMPT_DISABLED": "1"})
    except subprocess.TimeoutExpired as error:
        raise ReleaseError(f"gh {' '.join(arguments[:2])} timed out after {error.timeout} seconds") from error


def release_publication(repository: str, tag: str) -> str:
    """Return `published`, `draft`, or `missing` for the GitHub Release of `tag`."""
    completed = _gh("release", "view", tag, "--repo", repository, "--json", "tagName,isDraft")
    if completed.returncode != 0:
        if "release not found" in completed.stderr.lower():
            # gh says the same for a repository it cannot see, so only a readable repository proves a missing release.
            checked = _gh("repo", "view", repository, "--json", "name")
            if checked.returncode != 0:
                raise ReleaseError(f"gh repo view {repository} failed: {checked.stderr.strip()}")
            return "missing"
        raise ReleaseError(f"gh release view {tag} failed: {completed.stderr.strip()}")
    try:
        release = json.loads(completed.stdout)
    except ValueError as error:
        raise ReleaseError(f"gh release view {tag} returned invalid JSON: {error}") from error
    if release.get("tagName") != tag:
        raise ReleaseError(f"gh release view {tag} returned the release of {release.get('tagName')!r}")
    return "draft" if release.get("isDraft") is not False else "published"


def verify(root: Path, head: str, repository: str, offline: bool) -> dict[str, object]:
    plan = build_plan(root, head)
    outcome = OUTCOMES.get(plan["reason"])
    if outcome is None:
        raise ReleaseError(f"the release planner returned an unknown reason {plan['reason']!r}")
    # A released head carries its own tag; a covered or log-only head relies on the latest release.
    tag = {"released": plan["tag"], "covered": plan["previousTag"], "not-required": plan["previousTag"]}.get(outcome)
    result: dict[str, object] = {
        "head": plan["targetSha"],
        "outcome": outcome,
        "tag": tag,
        "dueTag": plan["tag"] if outcome == "missing" else None,
        "bump": plan["bump"] if outcome == "missing" else None,
        "latestTag": plan["previousTag"] if outcome != "released" else None,
        "unreleasedCommits": [f"{commit['shortSha']} {commit['subject']}" for commit in plan["commits"]] if outcome == "missing" else [],
        "ignoredLogOnlyCommitCount": plan["ignoredLogOnlyCommitCount"] if outcome in ("missing", "not-required") else 0,
    }
    errors = []
    if outcome == "missing":
        publication = "missing"
        errors.append(f"a release ({plan['tag']}) is due for this head, and no release tag points to it or past it yet")
    elif offline:
        publication = "not-checked"
    else:
        publication = release_publication(repository, tag)
        if publication != "published":
            errors.append(f"the GitHub Release of {tag} is {publication}")
    result.update(publication=publication, verified=not errors, errors=errors)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--head", default="HEAD", help="Pushed head to verify; defaults to HEAD")
    parser.add_argument("--repository-root", default=str(CHECKOUT), help="Agent Context checkout")
    parser.add_argument("--fetch", action="store_true", help="Fetch the remote branches and tags first")
    parser.add_argument("--remote", default="origin", help="Remote for --fetch (default: origin)")
    parser.add_argument("--github-repository", default=DEFAULT_REPOSITORY, help=f"Repository of the GitHub Releases (default: {DEFAULT_REPOSITORY})")
    parser.add_argument("--offline", action="store_true", help="Skip the GitHub Release check")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not REPOSITORY_PATTERN.fullmatch(args.github_repository):
        parser.error(f"invalid --github-repository: {args.github_repository!r}")
    root = Path(args.repository_root)
    try:
        if args.fetch:
            fetch_tags(root, args.remote)
        result = verify(root, args.head, args.github_repository, args.offline)
    except (ReleaseError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
