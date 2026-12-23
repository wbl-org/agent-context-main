#!/usr/bin/env python3
"""Create or resume the GitHub Release that a release plan asks for, then verify it.

The release workflow runs this script after ``agent_context_release.py`` has
written the plan, the notes, and the archive (``docs/releases.md``):

- ``publish`` creates the annotated tag and its ref when the tag does not exist,
  then publishes the release with its archive. A new release stays a draft
  until its archive is uploaded and checked, so a published release always
  carries it. A published release is never edited, except that one without its
  uploaded archive gains it; a draft left by a failed run is reused.
- ``verify`` checks that the tag points to the source commit and that the
  published release carries its uploaded archive.

Both print JSON; ``--github-output`` also appends the step outputs the workflow
reads and reports notices as workflow annotations.

Exit status: 0 when published, not due, or verified; 1 when a check fails; 2
when an input cannot be read or a GitHub call fails.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from github_api import FULL_SHA, VERSION_TAG, ApiError, GitHubApi, error, notice, write_outputs

TAGGER = {"name": "github-actions[bot]", "email": "41898282+github-actions[bot]@users.noreply.github.com"}


class CheckFailed(RuntimeError):
    """A plan, archive, tag, or release that does not match what the release requires."""


def check_plan(plan: dict[str, Any], source_sha: str, archive: bytes | None = None, archive_stem: str = "agent-context") -> None:
    """Check the plan's target, tag, and archive name, then the archive size when `archive` is given."""
    if plan.get("targetSha") != source_sha:
        raise CheckFailed(f"Plan target {plan.get('targetSha')} does not match source {source_sha}.")
    tag = str(plan.get("tag"))
    if not VERSION_TAG.fullmatch(tag):
        raise CheckFailed(f"Planned tag is not a release version: {tag}")
    if plan.get("archiveName") != f"{archive_stem}-{tag}.zip":
        raise CheckFailed(f"Planned archive name {plan.get('archiveName')} does not match tag {tag}.")
    if archive is not None and len(archive) != plan.get("archiveSize"):
        raise CheckFailed(f"Release archive holds {len(archive)} bytes, the plan recorded {plan.get('archiveSize')}.")


def upload_archive(api: GitHubApi, release: dict[str, Any], plan: dict[str, Any], archive: bytes) -> None:
    uploaded = api.upload(release["upload_url"], plan["archiveName"], archive, "application/zip")
    digest = uploaded.get("digest")
    if uploaded.get("state") != "uploaded" or uploaded.get("size") != len(archive) or (digest and digest != f"sha256:{plan['archiveSha256']}"):
        raise CheckFailed(f"Uploaded {plan['archiveName']} does not match the planned archive.")


def delete_assets(api: GitHubApi, release: dict[str, Any], name: str) -> None:
    for asset in release.get("assets") or []:
        if asset.get("name") == name:
            api.send("DELETE", f"releases/assets/{asset['id']}")


def publish(api: GitHubApi, plan: dict[str, Any], notes: str, archive: bytes, source_sha: str, now: datetime, archive_stem: str = "agent-context") -> dict[str, Any]:
    """Publish the planned release, or resume it; return what was done.

    `archive_stem` names the expected asset, ``<stem>-<tag>.zip``; the derived
    repository release of ``publish_projection_release.py`` passes its own.
    """
    if not plan.get("release"):
        return {"published": False, "reason": plan.get("reason"), "notice": f"No release for {plan.get('targetSha')}: {plan.get('reason')}."}
    check_plan(plan, source_sha, archive, archive_stem)
    tag, name = plan["tag"], plan["archiveName"]
    if not plan.get("tagExists"):
        tag_object = api.send(
            "POST",
            "git/tags",
            {
                "tag": tag,
                "message": f"Agent Context {tag}",
                "object": plan["targetSha"],
                "type": "commit",
                "tagger": {**TAGGER, "date": now.strftime("%Y-%m-%dT%H:%M:%SZ")},
            },
        )
        # Creating the ref is the atomic step: it fails if another run already created the tag.
        api.send("POST", "git/refs", {"ref": f"refs/tags/{tag}", "sha": tag_object["sha"]})

    existing = api.find(f"releases/tags/{quote(tag, safe='')}")
    if existing is not None:
        stored = [asset for asset in existing.get("assets") or [] if asset.get("name") == name]
        if any(asset.get("state") == "uploaded" for asset in stored):
            action, message = "unchanged", f"GitHub Release {tag} already exists with its archive; leaving it unchanged."
        else:
            # Only an interrupted upload of this archive is removed before it is uploaded again.
            delete_assets(api, existing, name)
            upload_archive(api, existing, plan, archive)
            action, message = "archive-attached", f"GitHub Release {tag} already existed; attached its missing archive."
    else:
        # The release stays a draft until its archive is stored; the release lookup skips drafts,
        # so a draft left by a failed run is found by listing releases.
        draft = next((item for item in api.list("releases") if item.get("draft") and item.get("tag_name") == tag), None)
        action, message = "draft-resumed", None
        if draft is None:
            draft = api.send("POST", "releases", {"tag_name": tag, "name": tag, "body": notes, "draft": True, "prerelease": False})
            action = "created"
        delete_assets(api, draft, name)
        upload_archive(api, draft, plan, archive)
        api.send(
            "PATCH",
            f"releases/{draft['id']}",
            {
                "tag_name": tag,
                "name": tag,
                "body": notes,
                "draft": False,
                "prerelease": False,
                "make_latest": "true" if plan.get("latest") else "false",
            },
        )
    bump = plan.get("bump")
    result = {"published": True, "reason": plan.get("reason"), "tag": tag, "bump": "null" if bump is None else str(bump), "archive": name, "action": action}
    if message:
        result["notice"] = message
    return result


def verify(api: GitHubApi, tag: str, archive_name: str, source_sha: str) -> dict[str, Any]:
    """Check that `tag` points to `source_sha` and its published release carries the uploaded archive."""
    kind, sha = api.tag_target(tag)
    if kind != "commit" or sha != source_sha:
        raise CheckFailed(f"Tag {tag} points to {kind} {sha}, expected commit {source_sha}.")
    release = api.find(f"releases/tags/{quote(tag, safe='')}")
    if release is None or release.get("tag_name") != tag or release.get("draft"):
        raise CheckFailed(f"GitHub Release for {tag} is missing, mismatched, or still a draft.")
    asset = next((item for item in release.get("assets") or [] if item.get("name") == archive_name), None)
    if asset is None or asset.get("state") != "uploaded" or not (asset.get("size") or 0) > 0:
        raise CheckFailed(f"GitHub Release {tag} does not carry the uploaded archive {archive_name}.")
    return {"verified": True, "tag": tag, "commit": sha, "archive": archive_name, "archiveSize": asset["size"]}


def read_plan(path: Path) -> dict[str, Any]:
    plan = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(plan, dict):
        raise ValueError(f"{path} does not hold a JSON object")
    return plan


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY"), help="OWNER/REPO (default: $GITHUB_REPOSITORY)")
    parser.add_argument("--github-output", help="Append the step outputs to this file, usually $GITHUB_OUTPUT")
    commands = parser.add_subparsers(dest="command", required=True)
    publish_command = commands.add_parser("publish", help="Create or resume the planned release")
    publish_command.add_argument("--plan", type=Path, required=True, help="Release plan written by agent_context_release.py")
    publish_command.add_argument("--notes", type=Path, required=True, help="Release notes written by agent_context_release.py")
    publish_command.add_argument("--archive", type=Path, required=True, help="Archive written by agent_context_release.py")
    publish_command.add_argument("--source-sha", required=True, help="Full SHA of the release source")
    verify_command = commands.add_parser("verify", help="Verify the tag and the published release")
    verify_command.add_argument("--tag", required=True)
    verify_command.add_argument("--archive-name", required=True)
    verify_command.add_argument("--source-sha", required=True)
    return parser


def main(argv: list[str] | None = None, api: GitHubApi | None = None, now: datetime | None = None) -> int:
    args = build_parser().parse_args(argv)
    annotate = bool(args.github_output)
    if not args.repository or args.repository.count("/") != 1:
        error("publish_release: pass --repository OWNER/REPO", annotate)
        return 2
    if not FULL_SHA.fullmatch(args.source_sha):
        error(f"publish_release: --source-sha must be a full lowercase SHA, not {args.source_sha!r}", annotate)
        return 2
    api = api or GitHubApi(args.repository)
    outputs: dict[str, object] = {}
    try:
        if args.command == "publish":
            plan = read_plan(args.plan)
            write_outputs(args.github_output, {"reason": plan.get("reason")})
            notes, archive = "", b""
            if plan.get("release"):
                # The plan is checked before its files are read, as the old step did.
                check_plan(plan, args.source_sha)
                notes, archive = args.notes.read_text(encoding="utf-8"), args.archive.read_bytes()
            result = publish(api, plan, notes, archive, args.source_sha, now or datetime.now(timezone.utc))
            outputs = {"published": result["published"]}
            if result["published"]:
                outputs.update(tag=result["tag"], bump=result["bump"], archive=result["archive"])
        else:
            result = verify(api, args.tag, args.archive_name, args.source_sha)
    except CheckFailed as exc:
        error(f"publish_release: {exc}", annotate)
        return 1
    except (OSError, ValueError, ApiError) as exc:
        error(f"publish_release: {exc}", annotate)
        return 2
    except (KeyError, TypeError, AttributeError) as exc:
        error(f"publish_release: GitHub returned an unexpected response: {exc!r}", annotate)
        return 2
    if result.get("notice"):
        notice(result["notice"], annotate)
    write_outputs(args.github_output, outputs)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
