#!/usr/bin/env python3
"""Check whether a branch or pull-request head moved since an expected commit.

This replaces the head-invalidation and pre-publication head checks of
`docs/development-mutation-protocol.md` and the maintainer guide. The current
head comes from one of three sources:

- `--ref`: the remote ref as `git ls-remote` reports it (a branch name means
  `refs/heads/<name>`; a pull request is `refs/pull/<n>/head`); its commit is
  fetched when it is missing locally;
- `--current`: a local revision, read without network access;
- `--compare-json`: a GitHub compare response for `<expected>...<current>`
  (REST `GET /repos/{owner}/{repo}/compare/{expected}...{current}`), for a
  connector without a Git checkout; `--current` then names the compared head.

The relation is `unchanged`, `advanced` (the expected commit is an ancestor),
`behind` (the current head is an ancestor), or `diverged`. Only an unchanged
head is fresh, unless `--allow-advance` accepts an advanced head whose changes
touch none of the `--path` entries (a file, or a directory that covers every
path below it); `--allow-advance` needs at least one `--path`. Each entry is
repository-relative: backslashes become `/`, and an entry that could never
equal a changed path is refused (see `watched_path`). A GitHub comparison that
lists 300 files is incomplete, and one that lists fewer commits than it counts
cannot confirm the current head; either leaves an advanced head stale.

With `--base <revision>` (Git sources only), the result also has
`baseMergeOnly`: true when the head advanced only by merges that brought the
base in, as the Update Pull Request Branches workflow does. Each commit on the
first-parent chain from the current head back to the expected commit must be a
two-parent merge whose second parent is already in the base and whose tree is
exactly the clean automatic merge of its parents (`git merge-tree
--write-tree`), so a merge with a resolved conflict or any other edit does not
qualify. It does not change `fresh`: the head still moved.
With `--base-ref <branch or full ref>`, read the live remote base after capturing
the current head instead of using a potentially stale local base revision. The
result also reports the pinned `baseCommit` SHA. Both refs use `--remote`.

Usage:
  python scripts/verify_head_freshness.py --expected <sha> --ref main
  python scripts/verify_head_freshness.py --expected <sha> --ref refs/pull/12/head --allow-advance --path docs/a.md
  python scripts/verify_head_freshness.py --expected <sha> --current origin/main
  python scripts/verify_head_freshness.py --expected <published sha> --ref <work branch> --base-ref main
  python scripts/verify_head_freshness.py --expected <sha> --current <sha> --compare-json compare.json

Exit status: 0 when the head is fresh, 1 when it is stale, 2 on invalid
arguments, inconsistent evidence, or a Git failure. A Git command that reaches
the remote never prompts for credentials, and one still running after
`NETWORK_TIMEOUT_SECONDS` is a Git failure. For remote work/base reconciliation
(`--ref` with `--base-ref`), exit 2 may carry an incomplete JSON record with
`captureRace: true` only if a second remote read confirms that an advertised
commit missing after a successful fetch was replaced. This is not freshness
evidence; the caller may repeat the entire classification once from the same
verified expected SHA. Other failures produce no JSON.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import script_helpers
from script_helpers import git_output

SHA_PATTERN = re.compile(r"[0-9a-f]{40}")
NETWORK_TIMEOUT_SECONDS = 120
# GitHub's comparison lists at most 300 files and gives no total.
COMPARE_FILE_LIMIT = 300
COMPARE_RELATIONS = {"identical": "unchanged", "ahead": "advanced", "behind": "behind", "diverged": "diverged"}


class FreshnessError(RuntimeError):
    pass


class CaptureRace(FreshnessError):
    """A second successful remote read confirmed a ref moved during capture."""

    def __init__(self, remote: str, ref: str, advertised: str, observed: str):
        super().__init__(f"{ref} moved on {remote} from {advertised} to {observed} while its commit was fetched; run the check again")
        self.details = {"remote": remote, "ref": ref, "advertised": advertised, "observed": observed}


def _git(root: Path, *arguments: str) -> str:
    return git_output(root, *arguments, error=FreshnessError)


def _network_git(root: Path, *arguments: str) -> str:
    """Run a Git command that reaches the remote, without prompting for credentials.

    Its output goes to files rather than pipes: on Windows, a remote helper that
    outlives a killed Git would hold a pipe open and keep the call waiting past
    its timeout.
    """
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        try:
            completed = subprocess.run(
                ["git", "-C", str(root), *arguments],
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                env=environment,
                timeout=NETWORK_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise FreshnessError(f"git {' '.join(arguments)} timed out after {NETWORK_TIMEOUT_SECONDS} seconds") from None
        stdout.seek(0)
        stderr.seek(0)
        output = stdout.read().decode("utf-8", errors="replace")
        error = stderr.read().decode("utf-8", errors="replace")
    if completed.returncode != 0:
        raise FreshnessError(f"git {' '.join(arguments)} failed: {error.strip()}")
    return output


def has_commit(root: Path, revision: str) -> bool:
    completed = script_helpers.run_git(root, "cat-file", "-e", f"{revision}^{{commit}}", error=FreshnessError, check=False)
    return completed.returncode == 0


def resolve_commit(root: Path, revision: str) -> str:
    return script_helpers.resolve_commit(root, revision, error=FreshnessError)


def is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    return script_helpers.is_ancestor(root, ancestor, descendant, error=FreshnessError)


def full_ref(ref: str) -> str:
    return ref if ref.startswith("refs/") else f"refs/heads/{ref}"


def advertised_head(root: Path, remote: str, ref: str) -> str:
    lines = [line.split("\t") for line in _network_git(root, "ls-remote", "--", remote, ref).splitlines()]
    matches = [sha for sha, name in lines if name == ref]
    if len(matches) != 1:
        raise FreshnessError(f"{remote} has no ref named {ref}")
    sha = matches[0]
    if not SHA_PATTERN.fullmatch(sha):
        raise FreshnessError(f"{remote} advertised an invalid SHA for {ref}")
    return sha


def remote_head(root: Path, remote: str, ref: str) -> str:
    """Read the remote SHA of `ref` and fetch its commit when it is missing locally."""
    sha = advertised_head(root, remote, ref)
    if not has_commit(root, sha):
        _network_git(root, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--", remote, ref)
        if not has_commit(root, sha):
            observed = advertised_head(root, remote, ref)
            if observed != sha:
                raise CaptureRace(remote, ref, sha, observed)
            raise FreshnessError(f"{ref} on {remote} still advertises {sha}, but its commit is unavailable after fetch")
    return sha


def changed_paths(root: Path, expected: str, current: str) -> list[str]:
    output = _git(root, "diff", "--name-only", "--no-renames", "-z", expected, current, "--")
    return sorted(path for path in output.split("\0") if path)


def watched_path(value: str) -> str:
    """Return a `--path` entry in Git's repository-relative form.

    Backslashes become `/` and one trailing `/` is dropped. An empty, absolute,
    or drive-qualified entry, one with an empty, `.`, or `..` segment, a glob
    character, or surrounding whitespace raises ValueError: such an entry is
    probably a mistaken glob or padding, and a path that matches no change would
    make the check pass silently. Letter case is compared exactly.
    """
    path = value.replace("\\", "/")
    if path.endswith("/"):
        path = path[:-1]
    segments = path.split("/")
    if (
        not path
        or path != path.strip()
        or ":" in segments[0]
        or any(character in path for character in "*?[")
        or any(segment in ("", ".", "..") for segment in segments)
    ):
        raise ValueError(f"--path must be a repository-relative path such as docs/a.md: {value!r}")
    return path


def touched(paths: list[str], watched: list[str]) -> list[str]:
    """The watched entries that a changed path equals or lies under."""
    result = []
    for entry in watched:
        prefix = entry + "/"
        if any(path == entry or path.startswith(prefix) for path in paths):
            result.append(entry)
    return result


def git_evidence(root: Path, expected: str, current: str) -> dict[str, object]:
    """Relate `current` to `expected` in local Git history and list what changed between them."""
    if not has_commit(root, expected):
        raise FreshnessError(f"the expected commit {expected} is not available locally; fetch it first")
    expected = resolve_commit(root, expected)
    evidence: dict[str, object] = {"expected": expected, "current": current, "complete": True}
    if expected == current:
        evidence.update(relation="unchanged", commits=[], changedPaths=[])
        return evidence
    if is_ancestor(root, expected, current):
        relation = "advanced"
    elif is_ancestor(root, current, expected):
        relation = "behind"
    else:
        relation = "diverged"
    commits = _git(root, "rev-list", "--reverse", f"{expected}..{current}", "--").split()
    evidence.update(relation=relation, commits=commits, changedPaths=changed_paths(root, expected, current))
    return evidence


def merge_parents(root: Path, commit: str) -> list[str]:
    return _git(root, "rev-list", "--parents", "-n", "1", commit, "--").split()[1:]


def clean_merge_tree(root: Path, first: str, second: str) -> str | None:
    """The tree of the automatic merge of two commits, or None when it conflicts."""
    completed = script_helpers.run_git(root, "merge-tree", "--write-tree", first, second, error=FreshnessError, allowed=(0, 1))
    if completed.returncode != 0:
        return None
    return completed.stdout.split("\n", 1)[0].strip()


def base_merge_only(root: Path, expected: str, current: str, base: str) -> bool:
    """Whether `current` differs from `expected` only by clean merges of commits already in `base`.

    Every commit outside the first-parent chain comes from a second parent,
    which must be in the base, so walking that chain covers every new commit.
    """
    if expected == current or not is_ancestor(root, expected, current):
        return False
    node = current
    while node != expected:
        parents = merge_parents(root, node)
        if len(parents) != 2:
            return False
        first, second = parents
        if not is_ancestor(root, expected, first) or not is_ancestor(root, second, base):
            return False
        if clean_merge_tree(root, first, second) != _git(root, "rev-parse", "--verify", f"{node}^{{tree}}").strip():
            return False
        node = first
    return True


def field(data: object, *keys: str, kind: type = str) -> object:
    for key in keys:
        if not isinstance(data, dict) or key not in data:
            raise FreshnessError(f"the compare response has no {'.'.join(keys)} field")
        data = data[key]
    if not isinstance(data, kind) or isinstance(data, bool):
        raise FreshnessError(f"the compare response field {'.'.join(keys)} is not a {kind.__name__}")
    return data


def compare_evidence(response: object, expected: str, current: str) -> dict[str, object]:
    """Read a GitHub compare response and bind it to the expected and current commits."""
    status = field(response, "status")
    if status not in COMPARE_RELATIONS:
        raise FreshnessError(f"the compare response has an unknown status {status!r}")
    base = field(response, "base_commit", "sha")
    if base != expected:
        raise FreshnessError(f"the compare response starts at {base}, not at the expected commit {expected}")
    commits = [field(commit, "sha") for commit in field(response, "commits", kind=list)]
    total = field(response, "total_commits", kind=int)
    files = field(response, "files", kind=list)
    paths = set()
    for entry in files:
        paths.add(field(entry, "filename"))
        if entry.get("previous_filename"):
            paths.add(field(entry, "previous_filename"))
    relation = COMPARE_RELATIONS[status]
    reasons = []
    if relation == "unchanged" and current != expected:
        raise FreshnessError(f"the compare response is identical, but the current head {current} is not {expected}")
    if relation == "advanced":
        if len(commits) < total:
            reasons.append(f"the comparison lists {len(commits)} of {total} commits, so it cannot confirm the current head")
        elif not commits or commits[-1] != current:
            raise FreshnessError(f"the compare response ends at {commits[-1] if commits else None}, not at {current}")
    if len(files) >= COMPARE_FILE_LIMIT:
        reasons.append(f"the comparison lists {len(files)} files, the most GitHub returns, so it may be incomplete")
    return {
        "expected": expected,
        "current": current,
        "relation": relation,
        "commits": commits,
        "changedPaths": sorted(paths),
        "complete": not reasons,
        "incompleteReasons": reasons,
    }


def verdict(evidence: dict[str, object], watched: list[str], allow_advance: bool) -> dict[str, object]:
    """Decide freshness: every reason found, including an incomplete comparison, makes the head stale."""
    relation = evidence["relation"]
    touched_paths = touched(list(evidence["changedPaths"]), watched)
    reasons = list(evidence.pop("incompleteReasons", []))
    if relation == "advanced":
        if not allow_advance:
            reasons.append(f"the head advanced by {len(evidence['commits'])} commit(s)")
        if touched_paths:
            reasons.append("the new commits change " + ", ".join(touched_paths))
    elif relation in ("behind", "diverged"):
        reasons.append(f"the head was rewritten: it is {relation} relative to the expected commit")
    return {**evidence, "touchedPaths": touched_paths, "fresh": not reasons, "reasons": reasons}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--expected", required=True, help="Full SHA of the head the work was based on")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--ref", help="Remote branch name or full ref, such as main or refs/pull/12/head")
    source.add_argument("--current", help="Local revision, or the full compared SHA with --compare-json")
    parser.add_argument("--compare-json", help="GitHub compare response for <expected>...<current>")
    parser.add_argument("--remote", default="origin", help="Remote for --ref (default: origin)")
    parser.add_argument("--repository", default=".", help="Repository checkout for Git sources")
    parser.add_argument("--path", action="append", default=[], help="File or directory the work depends on; repeatable")
    parser.add_argument("--allow-advance", action="store_true", help="Accept an advanced head that touches no --path; needs --path")
    base = parser.add_mutually_exclusive_group()
    base.add_argument("--base", help="Base revision, such as origin/main: report whether the head advanced only by clean merges of it")
    base.add_argument("--base-ref", help="Live remote base branch or full ref, read after the current head; report base-only merges and the pinned baseCommit")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        watched = [watched_path(value) for value in args.path]
    except ValueError as error:
        parser.error(str(error))
    if args.allow_advance and not watched:
        parser.error("--allow-advance needs at least one --path, or it would accept any new commit")
    if args.compare_json is not None:
        if args.current is None:
            parser.error("--compare-json needs --current with the compared head SHA")
        if not SHA_PATTERN.fullmatch(args.expected) or not SHA_PATTERN.fullmatch(args.current):
            parser.error("--compare-json needs full lowercase SHAs for --expected and --current")
        if args.base is not None or args.base_ref is not None:
            parser.error("--base and --base-ref need a Git source (--ref or --current), not --compare-json")
    root = Path(args.repository)
    try:
        if args.compare_json is not None:
            response = json.loads(Path(args.compare_json).read_text(encoding="utf-8-sig"))
            evidence = compare_evidence(response, args.expected, args.current)
            source = f"compare response {args.compare_json}"
        elif args.ref is not None:
            ref = full_ref(args.ref)
            evidence = git_evidence(root, args.expected, remote_head(root, args.remote, ref))
            source = f"{ref} on {args.remote}"
        else:
            evidence = git_evidence(root, args.expected, resolve_commit(root, args.current))
            source = f"local revision {args.current}"
        if args.base_ref is not None or args.base is not None:
            if args.base_ref is not None:
                base = remote_head(root, args.remote, full_ref(args.base_ref))
                evidence["baseCommit"] = base
            else:
                base = resolve_commit(root, args.base)
            evidence["baseMergeOnly"] = base_merge_only(root, str(evidence["expected"]), str(evidence["current"]), base)
    except CaptureRace as error:
        print(str(error), file=sys.stderr)
        if args.ref is not None and args.base_ref is not None and SHA_PATTERN.fullmatch(args.expected):
            print(json.dumps({"expected": args.expected, "complete": False, "captureRace": True, **error.details}, indent=2))
        return 2
    except (FreshnessError, OSError, UnicodeDecodeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    result = {"source": source, **verdict(evidence, watched, args.allow_advance)}
    print(json.dumps(result, indent=2))
    return 0 if result["fresh"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
