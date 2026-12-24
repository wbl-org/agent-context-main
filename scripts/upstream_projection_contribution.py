#!/usr/bin/env python3
"""Turn one derived-repository contribution into a ready source commit."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from publish_repository_projection import (
    PUBLICATION_TARGETS,
    PublicationError,
    _is_projection_commit,
    _content_exclusion_unit,
    _prepare_projection,
    projection_source_sha,
)
from repository_identity import canonical_repository
from script_helpers import run_bounded, GIT_TIMEOUT_SECONDS, network_git_environment
from sync_repository_content import SyncError, SyncRule, path_is_included
from classify_changed_paths import is_upstream_sensitive
from validate_commit_message import is_conventional_subject, jira_keys


DEFAULT_LANDING_BRANCH = "main"
UPSTREAM_REF_ROOT = "refs/upstream"
WORK_REF_ROOT = "refs/upstream-work"
ZERO_SHA = "0" * 40
SHA_PATTERN = re.compile(r"[0-9a-f]{40}")
IDENT_PATTERN = re.compile(r"(?P<name>.*) <(?P<email>[^<>]*)> \d+ [+-]\d{4}")


class UpstreamError(RuntimeError):
    """Raised when a contribution cannot be upstreamed exactly and safely."""


@dataclass(frozen=True)
class PullRequestMetadata:
    """Carry the derived pull-request fields that gate upstreaming.

    `head_sha`, when known, pins the reviewed pull-request head so a head pushed
    after the metadata was read is refused instead of upstreamed unseen.
    """

    title: str
    state: str
    head_sha: str | None = None


@dataclass(frozen=True)
class TreeChange:
    """Describe one changed path between the base projection and the head.

    `old_mode` keeps the base-side mode, so a deleted submodule entry, whose new
    mode is `000000`, is still recognized as a submodule change.
    """

    mode: str
    object_id: str
    status: str
    path: str
    old_mode: str = "000000"


@dataclass(frozen=True)
class UpstreamResult:
    """Summarize one prepared upstream commit and its landing check."""

    derived_repository: str
    contribution: str
    head_sha: str
    base_sha: str
    source_sha: str
    upstream_commit: str
    upstream_ref: str
    subject: str
    changed_paths: tuple[str, ...]
    sensitive_paths: tuple[str, ...]
    co_authors: tuple[str, ...]
    landing_branch: str
    landing_head: str
    landing_clean: bool
    conflicts: tuple[str, ...]


def _git(
    repository_root: Path,
    arguments: list[str],
    *,
    input_bytes: bytes | None = None,
    environment: dict[str, str] | None = None,
    check: bool = True,
    timeout: float = GIT_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[bytes]:
    """Run Git with the caller's identity and credentials, never prompting."""

    command_environment = dict(environment or os.environ)
    if arguments and arguments[0] in ("fetch", "push", "ls-remote", "clone"):
        command_environment = network_git_environment(repository_root, command_environment)
    command_environment["GIT_TERMINAL_PROMPT"] = "0"
    try:
        result = run_bounded(["git", "-C", os.fspath(repository_root), *arguments], binary=True, input_data=input_bytes, env=command_environment, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpstreamError(f"git {arguments[0]} failed: {exc}") from exc
    if check and result.returncode != 0:
        message = result.stderr.decode(errors="replace").strip()
        raise UpstreamError(message or f"git {arguments[0]} exited with {result.returncode}")
    return result


def _git_text(repository_root: Path, arguments: list[str]) -> str:
    return _git(repository_root, arguments).stdout.decode("utf-8").strip()


def _ref_exists(repository_root: Path, ref: str) -> bool:
    return (
        _git(repository_root, ["rev-parse", "--verify", "--quiet", ref], check=False).returncode
        == 0
    )


def validate_subject(subject: str) -> str:
    """Require a Conventional Commit subject without a Jira key.

    Release versioning reads the Conventional Commit type, and repository rules
    forbid Jira keys in commit messages, so an invalid pull-request title must be
    replaced with an explicit subject instead of being published as is. In a
    Jira-controlled repository every title starts with a Jira key, so `--subject`
    is always needed there.
    """

    normalized = subject.strip()
    if not is_conventional_subject(normalized):
        raise UpstreamError(
            f"Subject is not a Conventional Commit subject: {normalized!r}; "
            "pass --subject '<type>[(scope)]: <description>'"
        )
    if jira_keys(normalized):
        raise UpstreamError(f"Subject must not contain a Jira key: {normalized!r}")
    return normalized


def _is_sensitive(path: str) -> bool:
    return is_upstream_sensitive(path)


def _resolve_base(
    source_root: Path,
    head_sha: str,
    derived_main_ref: str | None,
    profile: str,
) -> str:
    """Return the projection commit the contribution was built on.

    A pull request is compared with the derived main through their merge base,
    so merges of newer projections into the contributor branch drop out, like
    GitHub "Files changed". A rescued head is already an ancestor of the derived
    main, so its base is the newest projection commit among its ancestors: the
    derived main only moves forward, so projection commits form one chain and the
    first one in topological order is the newest, even when a `git pull` merged
    it through a second parent.
    """

    if derived_main_ref is not None:
        merge_base = _git(
            source_root,
            ["merge-base", head_sha, derived_main_ref],
            check=False,
        )
        base_sha = merge_base.stdout.decode("ascii").strip()
        if merge_base.returncode != 0 or not base_sha:
            raise UpstreamError("The contribution shares no history with the derived main")
        if not _is_projection_commit(source_root, base_sha, profile):
            raise UpstreamError(
                f"The contribution base {base_sha} is not a projection commit; "
                "upstream the manual commits it contains first"
            )
        return base_sha

    ancestors = _git_text(source_root, ["rev-list", "--topo-order", head_sha]).split()
    for ancestor in ancestors:
        if _is_projection_commit(source_root, ancestor, profile):
            return ancestor
    raise UpstreamError(f"No projection commit precedes {head_sha}")


def _map_base_to_source(
    source_root: Path,
    base_sha: str,
    profile: str,
) -> tuple[str, tuple[SyncRule, ...], frozenset[str], frozenset[str]]:
    """Return the source commit whose exact projection is the base tree, its rules,
    the source paths that projection excludes (by rule or content denylist), and the
    paths it publishes rewritten.

    The projection message names the source commit, and recomputing that commit's
    projection tree proves the mapping, so a forged or stale message is refused.
    """

    raw_commit = _git(source_root, ["cat-file", "commit", base_sha]).stdout
    message = raw_commit.partition(b"\n\n")[2].decode("utf-8", errors="replace")
    source_sha = projection_source_sha(message, profile)
    if source_sha is None:
        raise UpstreamError(f"{base_sha} carries no projection message")
    if not _ref_exists(source_root, f"{source_sha}^{{commit}}"):
        raise UpstreamError(
            f"Source commit {source_sha} is not available locally; run git fetch origin"
        )
    with tempfile.TemporaryDirectory(
        prefix="agent-context-upstream-projection-",
        ignore_cleanup_errors=True,
    ) as temporary:
        snapshot, rules, expected_tree = _prepare_projection(
            source_root,
            source_sha,
            profile,
            Path(temporary) / "projection",
        )
    base_tree = _git_text(source_root, ["rev-parse", f"{base_sha}^{{tree}}"])
    if base_tree != expected_tree:
        raise UpstreamError(
            f"{base_sha} does not match the {profile} projection of {source_sha}"
        )
    # A pruned registry or a Markdown file without its links to withheld paths
    # differs from its source file, so it cannot be mapped back.
    return source_sha, rules, frozenset(snapshot.excluded_paths), frozenset(snapshot.rewritten_paths)


def _tree_changes(source_root: Path, base_sha: str, head_sha: str) -> tuple[TreeChange, ...]:
    """List changed blobs from the raw tree diff without rename detection."""

    output = _git(
        source_root,
        ["diff-tree", "-r", "-z", "--no-renames", base_sha, head_sha],
    ).stdout
    fields = output.split(b"\0")
    changes: list[TreeChange] = []
    for index in range(0, len(fields) - 1, 2):
        metadata = fields[index].decode("ascii")
        if not metadata:
            continue
        old_mode, new_mode, _, new_object, status = metadata.lstrip(":").split(" ")
        changes.append(
            TreeChange(
                mode=new_mode,
                object_id=new_object,
                status=status,
                path=os.fsdecode(fields[index + 1]),
                old_mode=old_mode,
            )
        )
    return tuple(changes)


def _build_upstream_tree(
    source_root: Path,
    source_sha: str,
    changes: tuple[TreeChange, ...],
) -> str:
    """Apply the contribution's blobs to the source tree in a private index."""

    with tempfile.TemporaryDirectory(prefix="agent-context-upstream-index-") as temporary:
        environment = dict(os.environ)
        environment["GIT_INDEX_FILE"] = os.fspath(Path(temporary) / "index")
        _git(source_root, ["read-tree", source_sha], environment=environment)
        index_info = b"".join(
            (
                f"0 {ZERO_SHA}"
                if change.status == "D"
                else f"{change.mode} {change.object_id}"
            ).encode("ascii")
            + b"\t"
            + os.fsencode(change.path)
            + b"\0"
            for change in changes
        )
        _git(
            source_root,
            ["update-index", "-z", "--index-info"],
            input_bytes=index_info,
            environment=environment,
        )
        tree_sha = _git(source_root, ["write-tree"], environment=environment).stdout
        tree_sha = tree_sha.decode("ascii").strip()

    changed = _git(
        source_root,
        ["diff-tree", "-r", "-z", "--no-renames", "--name-only", source_sha, tree_sha],
    ).stdout
    if {os.fsdecode(path) for path in changed.split(b"\0") if path} != {
        change.path for change in changes
    }:
        raise UpstreamError("The upstream tree does not differ from the source by exactly the contribution")
    return tree_sha


def _co_authors(
    source_root: Path,
    base_sha: str,
    head_sha: str,
    profile: str,
) -> tuple[str, ...]:
    """Return distinct contribution authors in order of first commit.

    Projection commits and the identity that will author the upstream commit are
    left out, so only people who changed the derived content are credited.
    """

    ident = IDENT_PATTERN.fullmatch(_git_text(source_root, ["var", "GIT_AUTHOR_IDENT"]))
    local_author = f"{ident['name']} <{ident['email']}>" if ident else None
    commits = _git_text(
        source_root,
        ["rev-list", "--no-merges", "--reverse", f"{base_sha}..{head_sha}"],
    ).split()
    authors: list[str] = []
    for commit in commits:
        if _is_projection_commit(source_root, commit, profile):
            continue
        author = _git_text(source_root, ["log", "--no-show-signature", "-1", "--format=%an <%ae>", commit])
        if author != local_author and author not in authors:
            authors.append(author)
    return tuple(authors)


def _commit_message(
    subject: str,
    provenance: str,
    head_sha: str,
    base_sha: str,
    co_authors: tuple[str, ...],
) -> str:
    trailers = [
        f"Upstream-From: {provenance}",
        f"Upstream-Head: {head_sha}",
        f"Upstream-Base: {base_sha}",
        *(f"Co-authored-by: {author}" for author in co_authors),
    ]
    return f"{subject}\n\nUpstreamed from {provenance}.\n\n" + "\n".join(trailers) + "\n"


def _landing_check(
    source_root: Path,
    source_sha: str,
    landing_head: str,
    upstream_commit: str,
) -> tuple[bool, tuple[str, ...]]:
    """Merge in memory to show whether the commit applies to the landing branch."""

    result = _git(
        source_root,
        [
            "merge-tree",
            "--write-tree",
            "--name-only",
            "-z",
            "--merge-base",
            source_sha,
            landing_head,
            upstream_commit,
        ],
        check=False,
    )
    if result.returncode not in (0, 1):
        message = result.stderr.decode(errors="replace").strip()
        raise UpstreamError(
            (message or "git merge-tree failed") + "; Git 2.40 or later is required"
        )
    fields = result.stdout.split(b"\0")
    conflicts: list[str] = []
    for field in fields[1:]:
        if not field:
            break
        conflicts.append(os.fsdecode(field))
    return result.returncode == 0, tuple(conflicts)


def _remove_work_refs(source_root: Path, work_root: str) -> None:
    refs = _git(
        source_root,
        ["for-each-ref", "--format=%(refname)", f"{work_root}/"],
        check=False,
    ).stdout.decode("utf-8").split()
    for ref in refs:
        _git(source_root, ["update-ref", "-d", ref], check=False)


def upstream_contribution(
    *,
    source_root: Path,
    derived_repository: str,
    derived_remote: str | Path,
    pull_request: int | None = None,
    rescue_sha: str | None = None,
    pull_request_metadata: PullRequestMetadata | None = None,
    subject: str | None = None,
    allow_sensitive: bool = False,
    landing_branch: str = DEFAULT_LANDING_BRANCH,
) -> UpstreamResult:
    """Prepare one derived contribution as a commit on its exact source commit.

    Only objects and `refs/upstream*` refs are written in the source repository:
    the worktree, the index, and every branch stay untouched, so landing, review,
    and push remain explicit steps of the normal lifecycle.
    """

    profile = PUBLICATION_TARGETS.get(canonical_repository(derived_repository))
    if profile is None:
        raise UpstreamError(f"Unknown derived repository: {derived_repository}")
    if (pull_request is None) == (rescue_sha is None):
        raise UpstreamError("Pass exactly one of a pull request or a rescue ref")

    if pull_request is not None:
        if pull_request_metadata is None:
            raise UpstreamError("Pull-request metadata is required")
        if pull_request_metadata.state != "OPEN":
            raise UpstreamError(
                f"{derived_repository}#{pull_request} is {pull_request_metadata.state}, not OPEN"
            )
        head_ref = f"refs/pull/{pull_request}/head"
        label = f"pr-{pull_request}"
        provenance = f"{derived_repository}#{pull_request}"
        subject = validate_subject(subject or pull_request_metadata.title)
    else:
        if not SHA_PATTERN.fullmatch(rescue_sha or ""):
            raise UpstreamError(f"Rescue ref must be a full lowercase commit SHA: {rescue_sha}")
        if not subject:
            raise UpstreamError("A rescued head has no title; pass --subject")
        head_ref = f"refs/heads/rescue/{rescue_sha}"
        label = f"rescue-{rescue_sha}"
        provenance = f"{derived_repository}@rescue/{rescue_sha}"
        subject = validate_subject(subject)

    landing_head = _git_text(
        source_root,
        ["rev-parse", "--verify", f"refs/heads/{landing_branch}^{{commit}}"],
    )
    upstream_ref = f"{UPSTREAM_REF_ROOT}/{derived_repository.split('/', 1)[1]}/{label}"
    if _ref_exists(source_root, upstream_ref):
        raise UpstreamError(
            f"{upstream_ref} already exists; delete it with git update-ref -d {upstream_ref}"
        )

    work_root = f"{WORK_REF_ROOT}/{secrets.token_hex(8)}"
    try:
        refspecs = [f"{head_ref}:{work_root}/head"]
        if pull_request is not None:
            refspecs.append(f"refs/heads/main:{work_root}/derived-main")
        _git(
            source_root,
            [
                "fetch",
                "--quiet",
                "--no-tags",
                "--no-write-fetch-head",
                "--",
                os.fspath(derived_remote),
                *refspecs,
            ],
        )
        head_sha = _git_text(source_root, ["rev-parse", f"{work_root}/head^{{commit}}"])
        if rescue_sha is not None and head_sha != rescue_sha:
            raise UpstreamError(f"rescue/{rescue_sha} points to {head_sha}")
        expected_head = pull_request_metadata.head_sha if pull_request_metadata else None
        if expected_head is not None and head_sha != expected_head:
            raise UpstreamError(
                f"{provenance} moved from {expected_head} to {head_sha}; rerun to review the new head"
            )

        base_sha = _resolve_base(
            source_root,
            head_sha,
            f"{work_root}/derived-main" if pull_request is not None else None,
            profile,
        )
        source_sha, rules, excluded_paths, rewritten_paths = _map_base_to_source(
            source_root, base_sha, profile
        )
        # A unit (skill, skill evaluation, scheduled task or mod directory) with any excluded file is
        # withheld as a whole, so a contribution cannot add files to it either. A
        # rewritten file is refused alone: its unit stays published.
        withheld_units = {
            unit for unit in (_content_exclusion_unit(path) for path in excluded_paths) if unit
        }
        folded_excluded_paths = {path.casefold() for path in (*excluded_paths, *rewritten_paths)}
        changes = _tree_changes(source_root, base_sha, head_sha)
        if not changes:
            raise UpstreamError(f"{provenance} changes nothing relative to its base")

        gitlinks = [
            change.path for change in changes if "160000" in (change.mode, change.old_mode)
        ]
        if gitlinks:
            raise UpstreamError("Submodule entries cannot be upstreamed: " + ", ".join(gitlinks))
        excluded = [
            change.path
            for change in changes
            if not path_is_included(change.path, rules)
            or change.path.casefold() in folded_excluded_paths
            or _content_exclusion_unit(change.path) in withheld_units
        ]
        if excluded:
            raise UpstreamError(
                f"Paths excluded or rewritten by the {profile} profile cannot be upstreamed: "
                + ", ".join(excluded)
            )
        sensitive = tuple(change.path for change in changes if _is_sensitive(change.path))
        if sensitive and not allow_sensitive:
            raise UpstreamError(
                "Sensitive paths need --allow-sensitive after review: " + ", ".join(sensitive)
            )

        tree_sha = _build_upstream_tree(source_root, source_sha, changes)
        co_authors = _co_authors(source_root, base_sha, head_sha, profile)
        message = _commit_message(subject, provenance, head_sha, base_sha, co_authors)
        upstream_commit = _git(
            source_root,
            ["commit-tree", tree_sha, "-p", source_sha, "-F", "-"],
            input_bytes=message.encode("utf-8"),
        ).stdout.decode("ascii").strip()
        landing_clean, conflicts = _landing_check(
            source_root,
            source_sha,
            landing_head,
            upstream_commit,
        )
        _git(source_root, ["update-ref", upstream_ref, upstream_commit, ZERO_SHA])
    finally:
        _remove_work_refs(source_root, work_root)

    return UpstreamResult(
        derived_repository=derived_repository,
        contribution=provenance,
        head_sha=head_sha,
        base_sha=base_sha,
        source_sha=source_sha,
        upstream_commit=upstream_commit,
        upstream_ref=upstream_ref,
        subject=subject,
        changed_paths=tuple(change.path for change in changes),
        sensitive_paths=sensitive,
        co_authors=co_authors,
        landing_branch=landing_branch,
        landing_head=landing_head,
        landing_clean=landing_clean,
        conflicts=conflicts,
    )


def fetch_pull_request_metadata(derived_repository: str, number: int) -> PullRequestMetadata:
    """Read the pull-request title, state, and head through the authenticated gh CLI."""

    try:
        result = run_bounded(
            [
                "gh",
                "pr",
                "view",
                str(number),
                "--repo",
                derived_repository,
                "--json",
                "title,state,headRefOid",
            ],
            binary=True,
            env={**os.environ, "GH_PROMPT_DISABLED": "1"},
        )
    except FileNotFoundError as exc:
        raise UpstreamError("The gh CLI is required to read pull-request metadata") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpstreamError(f"gh pr view {number} failed: {exc}") from exc
    if result.returncode != 0:
        message = result.stderr.decode(errors="replace").strip()
        raise UpstreamError(message or f"gh pr view {number} failed")
    try:
        payload = json.loads(result.stdout)
        return PullRequestMetadata(
            title=str(payload["title"]),
            state=str(payload["state"]),
            head_sha=str(payload["headRefOid"]),
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise UpstreamError(f"Unexpected gh pr view output for {derived_repository}#{number}") from exc


def _result_payload(result: UpstreamResult) -> dict[str, object]:
    return {
        "baseSha": result.base_sha,
        "changedPaths": list(result.changed_paths),
        "coAuthors": list(result.co_authors),
        "conflicts": list(result.conflicts),
        "contribution": result.contribution,
        "derivedRepository": result.derived_repository,
        "headSha": result.head_sha,
        "landingBranch": result.landing_branch,
        "landingClean": result.landing_clean,
        "landingHead": result.landing_head,
        "sensitivePaths": list(result.sensitive_paths),
        "sourceSha": result.source_sha,
        "subject": result.subject,
        "upstreamCommit": result.upstream_commit,
        "upstreamRef": result.upstream_ref,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Prepare one derived-repository pull request or rescued head as a "
            "commit on its exact source commit."
        )
    )
    parser.add_argument(
        "--derived-repository",
        type=canonical_repository,
        choices=sorted(PUBLICATION_TARGETS),
        required=True,
    )
    contribution = parser.add_mutually_exclusive_group(required=True)
    contribution.add_argument("--pull-request", type=int)
    contribution.add_argument("--rescue-ref")
    parser.add_argument("--subject")
    parser.add_argument("--allow-sensitive", action="store_true")
    parser.add_argument("--source-root", type=Path, default=Path("."))
    parser.add_argument("--derived-remote")
    parser.add_argument("--landing-branch", default=DEFAULT_LANDING_BRANCH)
    args = parser.parse_args()

    try:
        metadata = (
            fetch_pull_request_metadata(args.derived_repository, args.pull_request)
            if args.pull_request is not None
            else None
        )
        result = upstream_contribution(
            source_root=args.source_root,
            derived_repository=args.derived_repository,
            derived_remote=args.derived_remote
            or f"https://github.com/{args.derived_repository}.git",
            pull_request=args.pull_request,
            rescue_sha=args.rescue_ref,
            pull_request_metadata=metadata,
            subject=args.subject,
            allow_sensitive=args.allow_sensitive,
            landing_branch=args.landing_branch,
        )
    except (OSError, PublicationError, SyncError, UpstreamError) as exc:
        print(f"upstream preparation failed: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(_result_payload(result), indent=2, sort_keys=True))
    if result.landing_clean:
        print(
            f"Ready at {result.upstream_ref}; land it on {result.landing_branch} with: "
            f"git cherry-pick {result.upstream_ref}",
            file=sys.stderr,
        )
    else:
        print(
            f"Ready at {result.upstream_ref}, but it conflicts with {result.landing_branch} in: "
            + ", ".join(result.conflicts)
            + f"; resolve them while running git cherry-pick {result.upstream_ref}",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
