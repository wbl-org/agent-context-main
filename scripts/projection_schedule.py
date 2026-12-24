#!/usr/bin/env python3
"""Decide what a scheduled projection run publishes (docs/repository-projections.md).

``gate`` runs on a shallow checkout, before the full history, the App token and
the publisher. It answers ``publish=false`` when the requested source commit
is the one the derived repository's head records, or the head of the
workflow's last successful run on ``main``: a no-op publication leaves the
target unchanged, so the run history is the only record that the commit was
already checked. A manual dispatch follows the same rule. It also answers ``last``, the source the target head records, empty when none.

``plan`` runs on the full history with tags. It lists the source commits to
publish, oldest first: the commit of each release version tag that comes after
``last`` on the requested commit's first-parent history, then the requested
commit. Each release commit then ends its own replay chain with its exact
projected tree, which the release mirror needs; ``tags`` lists those release
tags. A long history is also cut at first-parent commits into chains of at
most ``--max-replay`` commits where it can be. A chain ends only at a commit
whose publication rules (path rules, denylist, author e-mails) match the
requested commit's: the publisher applies the rules of the commit that ends a
chain, so an older end could publish what a later rule withholds. A release
whose commit has other rules stays inside a chain and is listed in ``held``.

Reads GitHub through ``gh`` with ``GH_TOKEN``. Exit status: 0 on an answer,
2 when an input cannot be read.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from github_api import VERSION_TAG, ApiError, GitHubApi, error, notice, write_outputs
from publish_repository_projection import (
    DEFAULT_BRANCH,
    PROFILE_AUTHOR_EMAIL_FILES,
    PROFILE_DENYLIST_FILES,
    PROJECTION_PROFILE_RULE_FILES,
    PUBLICATION_TARGETS,
    PublicationError,
    _git_text,
    _run_git,
    projection_source_sha,
)
from repository_identity import AGENT_CONTEXT_REPOSITORY, canonical_repository

FULL_SHA_LENGTH = 40
DEFAULT_MAX_REPLAY = 100


def gate(
    target: GitHubApi,
    source: GitHubApi,
    *,
    source_sha: str,
    profile: str,
    workflow: str,
) -> dict[str, str | bool]:
    """Return whether the run publishes `source_sha`, why, and the source the target head records."""
    head = target.get(f"commits/{DEFAULT_BRANCH}")
    message = str(head["commit"]["message"]).rstrip("\n") + "\n"
    last = projection_source_sha(message, profile) or ""
    if last == source_sha:
        return {"publish": False, "reason": "the target already holds this source", "last": last}
    runs = source.get(f"actions/workflows/{workflow}/runs?branch={DEFAULT_BRANCH}&status=success&per_page=1")
    previous = runs["workflow_runs"]
    if previous and previous[0]["head_sha"] == source_sha:
        return {"publish": False, "reason": "the last successful run already checked this source", "last": last}
    return {"publish": True, "reason": "main changed since the last publication", "last": last}


def _is_ancestor(source_root: Path, ancestor: str, descendant: str) -> bool:
    return _run_git(source_root, ["merge-base", "--is-ancestor", ancestor, descendant], check=False).returncode == 0


def release_commits(source_root: Path) -> dict[str, list[str]]:
    """Return the release version tags of the checkout by the commit they point to."""
    listing = _git_text(source_root, ["for-each-ref", "refs/tags", "--format=%(refname:strip=2) %(objectname) %(*objectname)"])
    commits: dict[str, list[str]] = {}
    for line in listing.splitlines():
        name, target, peeled = (line.split(" ") + [""])[:3]
        if VERSION_TAG.fullmatch(name):
            commits.setdefault(peeled or target, []).append(name)
    return commits


def rule_blobs(source_root: Path, commit: str, profile: str) -> tuple[str, ...]:
    """Return the blob of each publication rule file of `profile` at `commit`, empty for an absent file."""
    blobs = []
    for files in (PROJECTION_PROFILE_RULE_FILES, PROFILE_DENYLIST_FILES, PROFILE_AUTHOR_EMAIL_FILES):
        if path := files.get(profile):
            found = _run_git(source_root, ["rev-parse", "--verify", "--quiet", f"{commit}:{path}"], check=False)
            blobs.append(found.stdout.decode().strip() if found.returncode == 0 else "")
    return tuple(blobs)


def plan(
    source_root: Path, *, source_sha: str, last: str, profile: str, max_replay: int = DEFAULT_MAX_REPLAY,
) -> dict[str, str]:
    """Return the source commits to publish, oldest first, the release tags among them and the tags held back.

    A first-parent commit also ends a chain when the commits replayed since the
    previous end would otherwise exceed `max_replay`: each publication pushes on
    its own, so a run stopped by its time bound keeps the chains it published
    and the next run continues from there.
    """
    tagged = release_commits(source_root)
    rules = rule_blobs(source_root, source_sha, profile)
    chain, held = [source_sha], []
    if last and last != source_sha and _is_ancestor(source_root, last, source_sha):
        history = _git_text(source_root, ["rev-list", "--reverse", "--first-parent", f"{last}..{source_sha}"]).split()
        chain, previous, pending = [], last, None
        for commit in history:
            if not _is_ancestor(source_root, last, commit):
                continue
            if pending is not None and int(_git_text(source_root, ["rev-list", "--count", f"{previous}..{commit}"])) > max_replay:
                chain.append(pending)
                previous, pending = pending, None
            same_rules = commit == source_sha or rule_blobs(source_root, commit, profile) == rules
            if commit == source_sha or (commit in tagged and same_rules):
                chain.append(commit)
                previous, pending = commit, None
            else:
                held.extend(sorted(tagged.get(commit, [])))
                if same_rules:
                    pending = commit
    tags = [tag for commit in chain for tag in sorted(tagged.get(commit, []))]
    return {"sources": " ".join(chain), "tags": " ".join(tags), "held": " ".join(held)}


def _full_sha(value: str) -> str:
    if len(value) != FULL_SHA_LENGTH or any(character not in "0123456789abcdef" for character in value):
        raise argparse.ArgumentTypeError(f"not a full commit SHA: {value}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    gate_parser = commands.add_parser("gate", help="decide whether the run publishes")
    gate_parser.add_argument("--source-sha", type=_full_sha, required=True)
    gate_parser.add_argument("--target-repository", type=canonical_repository, choices=sorted(PUBLICATION_TARGETS), required=True)
    gate_parser.add_argument("--profile", required=True)
    gate_parser.add_argument("--source-repository", default=AGENT_CONTEXT_REPOSITORY)
    gate_parser.add_argument("--workflow", required=True, help="file name of the calling workflow")
    plan_parser = commands.add_parser("plan", help="list the source commits to publish")
    plan_parser.add_argument("--source-root", type=Path, required=True)
    plan_parser.add_argument("--source-sha", type=_full_sha, required=True)
    plan_parser.add_argument("--last", type=lambda value: _full_sha(value) if value else "", default="")
    plan_parser.add_argument("--profile", required=True)
    plan_parser.add_argument("--max-replay", type=int, default=DEFAULT_MAX_REPLAY, help="most commits one publication replays, when history allows")
    for command in (gate_parser, plan_parser):
        command.add_argument("--github-output", help="append the step outputs to this file, usually $GITHUB_OUTPUT")
    return parser


def main(argv: list[str] | None = None, target: GitHubApi | None = None, source: GitHubApi | None = None) -> int:
    args = build_parser().parse_args(argv)
    annotate = bool(args.github_output)
    try:
        if args.command == "gate":
            answer = gate(
                target or GitHubApi(args.target_repository),
                source or GitHubApi(args.source_repository),
                source_sha=args.source_sha,
                profile=args.profile,
                workflow=args.workflow,
            )
            notice(f"projection_schedule: {'publish' if answer['publish'] else 'skip'} {args.source_sha}: {answer['reason']}", annotate)
            outputs: dict[str, object] = {"publish": answer["publish"], "last": answer["last"]}
        else:
            outputs = dict(plan(
                args.source_root.resolve(), source_sha=args.source_sha, last=args.last, profile=args.profile, max_replay=args.max_replay,
            ))
            if outputs["held"]:
                notice(f"projection_schedule: not mirrored, their publication rules differ from {args.source_sha}: {outputs['held']}", annotate)
    except (OSError, ValueError, ApiError, PublicationError) as exc:
        error(f"projection_schedule: {exc}", annotate)
        return 2
    except (KeyError, TypeError, IndexError) as exc:
        error(f"projection_schedule: GitHub returned an unexpected response: {exc!r}", annotate)
        return 2
    write_outputs(args.github_output, outputs)
    for key, value in outputs.items():
        print(f"{key}={str(value).lower() if isinstance(value, bool) else value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
