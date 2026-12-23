#!/usr/bin/env python3
"""Mirror the source releases of Agent Context on a derived repository.

For each source release tag ``vX.Y.Z``, the script recomputes the exact
projected tree of the tag's commit with the projection publisher's rules,
finds the newest projection commit on the derived ``main`` that carries that
tree, and publishes the same tag there with a GitHub Release whose asset is
``<derived repository name>-vX.Y.Z.zip`` of that commit
(``docs/repository-projections.md``):

- a tag whose projection is not on the derived ``main`` yet is reported as
  ``pending``; it fails only when it was named with ``--tag``;
- a derived tag that already points to a projection commit with that tree only
  completes or keeps its release; one that points elsewhere fails, and nothing
  is moved;
- the release is marked latest only when its tag is the highest version tag of
  the derived repository.

Git reads the derived repository with ``AGENT_CONTEXT_PROJECTION_TOKEN``;
release calls go through ``gh`` with ``GH_TOKEN``. Prints JSON.

A tag whose check or Git or GitHub call fails is reported as ``failed`` and
the other tags are still mirrored.

Exit status: 0 when every tag is mirrored, unchanged, or automatically pending;
1 when a tag failed or a named tag is pending; 2 when an input cannot be read.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import publish_release
from github_api import VERSION_TAG, ApiError, GitHubApi, error, notice, write_outputs
from publish_release import CheckFailed
from publish_repository_projection import (
    DEFAULT_BRANCH,
    PUBLICATION_TARGETS,
    TARGET_REF,
    ProfileRulesMissing,
    PublicationError,
    _fetch_target_head,
    _git_text,
    _is_projection_commit,
    _prepare_projection,
    _run_git,
    validate_target_profile,
)
from repository_identity import AGENT_CONTEXT_REPOSITORY, canonical_repository

DEFAULT_LATEST = 3


def version_key(tag: str) -> tuple[int, int, int]:
    match = VERSION_TAG.fullmatch(tag)
    if match is None:
        raise ValueError(f"{tag!r} is not a release version tag")
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def source_release_tags(source_root: Path, count: int) -> list[str]:
    """Return the `count` highest version tags of the source checkout, highest first."""
    tags = [tag for tag in _git_text(source_root, ["tag", "--list", "v*"]).splitlines() if VERSION_TAG.fullmatch(tag)]
    return sorted(tags, key=version_key, reverse=True)[:count]


def find_projection_commit(repository_root: Path, tree_sha: str, profile: str) -> str | None:
    """Return the newest first-parent projection commit of the fetched target whose tree is `tree_sha`."""
    listing = _git_text(repository_root, ["log", "--no-show-signature", "--first-parent", "--format=%H %T", TARGET_REF])
    for line in listing.splitlines():
        commit, tree = line.split()
        if tree == tree_sha and _is_projection_commit(repository_root, commit, profile):
            return commit
    return None


def carries_tree(repository_root: Path, commit: str, tree_sha: str, profile: str) -> bool:
    """Return whether `commit` is a first-parent projection commit of the fetched target with tree `tree_sha`."""
    listing = _git_text(repository_root, ["log", "--no-show-signature", "--first-parent", "--format=%H %T", TARGET_REF])
    return f"{commit} {tree_sha}" in listing.splitlines() and _is_projection_commit(repository_root, commit, profile)


def build_archive(repository_root: Path, commit: str, name: str) -> bytes:
    """Return the ZIP archive of `commit`, every member under ``<name without .zip>/``."""
    prefix = name.removesuffix(".zip") + "/"
    data = _run_git(repository_root, ["archive", "--format=zip", f"--prefix={prefix}", commit]).stdout
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        if bundle.comment.decode("ascii", "replace") != commit:
            raise CheckFailed(f"Archive comment of {name} does not name {commit}.")
        if any(not member.startswith(prefix) for member in bundle.namelist()):
            raise CheckFailed(f"Archive members of {name} must all sit under {prefix}.")
    return data


def derived_version_tags(api: GitHubApi) -> list[str]:
    refs = api.list("git/matching-refs/tags/v")
    names = (str(ref.get("ref", "")).removeprefix("refs/tags/") for ref in refs)
    return [name for name in names if VERSION_TAG.fullmatch(name)]


def release_notes(tag: str, source_repository: str, source_sha: str, target_name: str, profile: str, commit: str) -> str:
    return (
        f"Agent Context {tag} for `{target_name}`.\n\n"
        f"This release mirrors the source release `{tag}` of `{source_repository}`: "
        f"its tag points to `{commit}`, the `{profile}` projection of source commit `{source_sha}`.\n"
    )


def mirror_release(
    api: GitHubApi,
    *,
    source_root: Path,
    source_repository: str,
    target_repository: str | Path,
    target_name: str,
    profile: str,
    tag: str,
    now: datetime,
) -> dict[str, Any]:
    """Mirror the source release `tag` on the derived repository; return what was done."""
    source_sha = _git_text(source_root, ["rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}"])
    archive_stem = target_name.split("/", 1)[1]
    archive_name = f"{archive_stem}-{tag}.zip"
    with tempfile.TemporaryDirectory(prefix="agent-context-projection-release-", ignore_cleanup_errors=True) as temporary:
        repository_root = Path(temporary) / "projection"
        try:
            _, _, tree_sha = _prepare_projection(source_root, source_sha, profile, repository_root)
        except ProfileRulesMissing:
            # A tag older than the profile was never projected under it and never will be.
            return {"tag": tag, "status": "predates", "sourceSha": source_sha}
        _fetch_target_head(repository_root, target_repository, DEFAULT_BRANCH)
        commit = find_projection_commit(repository_root, tree_sha, profile)
        if commit is None:
            return {"tag": tag, "status": "pending", "sourceSha": source_sha, "treeSha": tree_sha}
        tag_exists = api.find(f"git/ref/tags/{quote(tag, safe='')}") is not None
        if tag_exists:
            kind, sha = api.tag_target(tag)
            # A tag set before the projected tree recurred on a newer commit stays valid.
            if (kind, sha) != ("commit", commit) and not (kind == "commit" and carries_tree(repository_root, sha, tree_sha, profile)):
                raise CheckFailed(f"Derived tag {tag} points to {kind} {sha}, expected projection commit {commit}.")
            commit = sha
        archive = build_archive(repository_root, commit, archive_name)

    others = [other for other in derived_version_tags(api) if other != tag]
    plan = {
        "release": True,
        "reason": "mirror",
        "targetSha": commit,
        "tag": tag,
        "tagExists": tag_exists,
        "latest": all(version_key(tag) > version_key(other) for other in others),
        "bump": None,
        "archiveName": archive_name,
        "archiveSize": len(archive),
        "archiveSha256": hashlib.sha256(archive).hexdigest(),
    }
    notes = release_notes(tag, source_repository, source_sha, target_name, profile, commit)
    result = publish_release.publish(api, plan, notes, archive, commit, now, archive_stem)
    publish_release.verify(api, tag, archive_name, commit)
    return {
        "tag": tag,
        "status": result["action"],
        "sourceSha": source_sha,
        "treeSha": tree_sha,
        "commit": commit,
        "archive": archive_name,
        "latest": plan["latest"],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source-root", type=Path, required=True, help="source checkout holding the release tags")
    parser.add_argument("--source-repository", default=AGENT_CONTEXT_REPOSITORY, help="OWNER/REPO named in the release notes")
    parser.add_argument("--target-repository", type=canonical_repository, choices=sorted(PUBLICATION_TARGETS), required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--tag", action="append", default=[], help="mirror this source tag; a pending tag then fails (repeatable)")
    parser.add_argument("--latest", type=int, default=DEFAULT_LATEST, help="without --tag, mirror the N highest source tags")
    parser.add_argument("--target-url", help="Git URL of the derived repository (default: its GitHub URL)")
    parser.add_argument("--github-output", help="Append the step outputs to this file, usually $GITHUB_OUTPUT")
    return parser


def main(argv: list[str] | None = None, api: GitHubApi | None = None, now: datetime | None = None) -> int:
    args = build_parser().parse_args(argv)
    annotate = bool(args.github_output)
    source_root = args.source_root.resolve()
    explicit = bool(args.tag)
    results: list[dict[str, Any]] = []
    try:
        validate_target_profile(args.target_repository, args.profile)
        if any(not VERSION_TAG.fullmatch(tag) for tag in args.tag):
            raise ValueError(f"--tag must be a release version tag: {args.tag}")
        if args.latest < 1:
            raise ValueError("--latest must be at least 1")
        tags = args.tag or source_release_tags(source_root, args.latest)
        api = api or GitHubApi(args.target_repository)
        target = args.target_url or f"https://github.com/{args.target_repository}.git"
        # Oldest first, so a newer tag mirrored in the same run ends up as the latest release;
        # a tag that fails is reported and does not stop the newer ones.
        for tag in sorted(set(tags), key=version_key):
            try:
                result = mirror_release(
                    api,
                    source_root=source_root,
                    source_repository=args.source_repository,
                    target_repository=target,
                    target_name=args.target_repository,
                    profile=args.profile,
                    tag=tag,
                    now=now or datetime.now(timezone.utc),
                )
            except Exception as exc:  # noqa: BLE001 - a failure of any kind on one tag must not skip the newer tags
                detail = str(exc) or repr(exc)
                error(f"publish_projection_release: {tag}: {detail}", annotate)
                result = {"tag": tag, "status": "failed", "error": detail}
            results.append(result)
    except (OSError, ValueError, ApiError, PublicationError) as exc:
        error(f"publish_projection_release: {exc}", annotate)
        return 2
    except (KeyError, TypeError, AttributeError) as exc:
        error(f"publish_projection_release: GitHub returned an unexpected response: {exc!r}", annotate)
        return 2
    pending = [result["tag"] for result in results if result["status"] == "pending"]
    failed = [result["tag"] for result in results if result["status"] == "failed"]
    mirrored = [result["tag"] for result in results if result["status"] not in {"pending", "failed", "predates"}]
    for tag in pending:
        notice(f"Source release {tag} has no projection commit on {args.target_repository} yet.", annotate)
    write_outputs(args.github_output, {"mirrored": " ".join(mirrored), "pending": " ".join(pending), "failed": " ".join(failed)})
    print(json.dumps({"targetRepository": args.target_repository, "releases": results}, indent=2))
    if failed:
        return 1
    if explicit and pending:
        error(f"publish_projection_release: named tags are not projected yet: {' '.join(pending)}", annotate)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
