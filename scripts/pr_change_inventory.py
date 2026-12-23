#!/usr/bin/env python3
"""Resolve what to review or test, and inventory its changed files.

`pr-reviewer` and the test specialty planners/writers resolve their target before reading any
diff. This script applies their rules:

- `latest --repo OWNER/REPO [--author LOGIN]`: among the open pull requests
  opened by the author (default `WBLD4A`), the one holding the newest commit
  that the author authored or committed, by commit date rather than pull
  request activity or number;
- `for-branch --repo OWNER/REPO --branch [OWNER:]BRANCH`: the open pull
  requests whose head branch is exactly that branch;
- `inventory --repo OWNER/REPO --pr N`, or `inventory --base REV [--head REV]`
  in a local checkout: each changed file with its status, whether it existed on
  the base, and its added and deleted lines, then the totals and
  `largeChangeMode`, true from 1,000 changed lines;
- `scope --path PATH` or `scope --last-commit` in a local checkout: the last
  commit that touched the path, or the last commit, with its inventory.

A local inventory compares the merge base of `--base` and `--head` with
`--head`, as a pull request does, and `existedOnBase` follows from the status:
an added or copied file, or the new name of a renamed one, did not exist.
GitHub modes read through the authenticated `gh` CLI. Output is JSON.

Exit status: 0 when the target is resolved; 1 when `latest` finds no candidate
or several, or `for-branch` finds several pull requests; 2 when the command
cannot run, including a file list that GitHub returns incomplete.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable

sys.dont_write_bytecode = True

import github_api  # noqa: E402
from script_helpers import run_bounded  # noqa: E402

LARGE_CHANGE_LINES = 1000
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
PAGE_SIZE = 100
MAX_FILE_PAGES = 30
GIT_STATUS = {"A": "added", "C": "copied", "D": "removed", "M": "modified", "R": "renamed", "T": "changed"}
NEW_PATH_STATUSES = {"added", "copied", "renamed"}

PULL_REQUESTS = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: 50, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number url title isDraft author { login }
        headRefName headRefOid baseRefName headRepositoryOwner { login }
      }
    }
  }
}
"""
PULL_REQUESTS_FOR_BRANCH = """
query($owner: String!, $name: String!, $branch: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, headRefName: $branch, first: 50, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number url title isDraft author { login }
        headRefName headRefOid baseRefName headRepositoryOwner { login }
      }
    }
  }
}
"""
PULL_REQUEST_COMMITS = """
query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      commits(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes { commit { oid committedDate author { user { login } } committer { user { login } } } }
      }
    }
  }
}
"""

Runner = Callable[[list[str]], str]


class InventoryError(RuntimeError):
    """A target or inventory that cannot be resolved."""


def run_gh(arguments: list[str]) -> str:
    try:
        return github_api.run_gh(arguments).decode("utf-8", "replace")
    except github_api.ApiError as error:
        raise InventoryError(str(error)) from error


class GitHub:
    def __init__(self, repository: str, runner: Runner = run_gh):
        owner, _, name = repository.partition("/")
        if not owner or not name or "/" in name:
            raise InventoryError(f"--repo must be OWNER/REPO, not {repository!r}")
        self.repository, self.owner, self.name, self.runner = repository, owner, name, runner

    def _json(self, arguments: list[str]):
        output = self.runner(arguments)
        try:
            return json.loads(output)
        except ValueError as error:
            raise InventoryError(f"gh {' '.join(arguments[:2])} returned no JSON: {error}") from error

    def graphql(self, query: str, **variables) -> dict:
        arguments = ["api", "graphql", "-f", f"query={query}", "-f", f"owner={self.owner}", "-f", f"name={self.name}"]
        for key, value in variables.items():
            if value is not None:
                arguments += ["-F" if isinstance(value, int) else "-f", f"{key}={value}"]
        data = self._json(arguments)
        if not isinstance(data, dict) or data.get("errors") or not isinstance(data.get("data"), dict):
            raise InventoryError(f"gh api graphql returned an unexpected response: {str(data)[:200]}")
        return data["data"]

    def rest(self, endpoint: str):
        return self._json(["api", f"repos/{self.repository}/{endpoint}"])

    def pull_requests(self, query: str, **variables) -> list[dict]:
        nodes, cursor = [], None
        while True:
            try:
                connection = self.graphql(query, cursor=cursor, **variables)["repository"]["pullRequests"]
                nodes += connection["nodes"]
                page = connection["pageInfo"]
            except (KeyError, TypeError) as error:
                raise InventoryError(f"gh api graphql returned an unexpected pull request list: {error!r}") from error
            if not page["hasNextPage"]:
                return nodes
            cursor = page["endCursor"]

    def commits(self, number: int) -> list[dict]:
        commits, cursor = [], None
        while True:
            try:
                connection = self.graphql(PULL_REQUEST_COMMITS, number=number, cursor=cursor)["repository"]["pullRequest"]["commits"]
                commits += [node["commit"] for node in connection["nodes"]]
                page = connection["pageInfo"]
            except (KeyError, TypeError) as error:
                raise InventoryError(f"gh api graphql returned unexpected commits for #{number}: {error!r}") from error
            if not page["hasNextPage"]:
                return commits
            cursor = page["endCursor"]


def _login(actor: dict | None, *keys: str) -> str:
    for key in keys:
        actor = actor.get(key) if isinstance(actor, dict) else None
    return actor.lower() if isinstance(actor, str) else ""


def _date(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as error:
        raise InventoryError(f"GitHub returned an unreadable commit date: {value!r}") from error


def _summary(pull_request: dict) -> dict:
    return {
        "number": pull_request["number"],
        "url": pull_request["url"],
        "title": pull_request["title"],
        "isDraft": pull_request["isDraft"],
        "author": _login(pull_request, "author", "login") or None,
        "headRepositoryOwner": _login(pull_request, "headRepositoryOwner", "login") or None,
        "headRefName": pull_request["headRefName"],
        "headRefOid": pull_request["headRefOid"],
        "baseRefName": pull_request["baseRefName"],
    }


def latest_reviewable(github: GitHub, author: str) -> tuple[dict, int]:
    """Select the open pull request of `author` holding the newest commit `author` wrote or committed."""
    author = author.lower()
    candidates = []
    for pull_request in github.pull_requests(PULL_REQUESTS):
        if _login(pull_request, "author", "login") != author:
            continue
        own = [
            commit for commit in github.commits(pull_request["number"])
            if author in (_login(commit, "author", "user", "login"), _login(commit, "committer", "user", "login"))
        ]
        if not own:
            continue
        newest = max(own, key=lambda commit: _date(commit["committedDate"]))
        candidates.append({**_summary(pull_request), "newestCommit": {"oid": newest["oid"], "committedDate": newest["committedDate"]}})
    candidates.sort(key=lambda candidate: _date(candidate["newestCommit"]["committedDate"]), reverse=True)
    top = candidates[0]["newestCommit"] if candidates else None
    tied = [
        candidate for candidate in candidates
        if top and (candidate["newestCommit"]["oid"] == top["oid"] or _date(candidate["newestCommit"]["committedDate"]) == _date(top["committedDate"]))
    ]
    ambiguous = len(tied) > 1
    selected = candidates[0] if candidates and not ambiguous else None
    report = {"repository": github.repository, "author": author, "selected": selected, "ambiguous": ambiguous, "candidates": candidates}
    return report, 0 if selected else 1


def pull_requests_for_branch(github: GitHub, branch: str) -> tuple[dict, int]:
    owner, separator, name = branch.rpartition(":")
    matches = [
        _summary(pull_request)
        for pull_request in github.pull_requests(PULL_REQUESTS_FOR_BRANCH, branch=name)
        if pull_request["headRefName"] == name and (not separator or _login(pull_request, "headRepositoryOwner", "login") == owner.lower())
    ]
    report = {"repository": github.repository, "branch": branch, "pullRequests": matches}
    return report, 1 if len(matches) > 1 else 0


def summarize(files: list[dict]) -> dict:
    additions = sum(item["additions"] for item in files)
    deletions = sum(item["deletions"] for item in files)
    return {
        "fileCount": len(files),
        "additions": additions,
        "deletions": deletions,
        "changedLines": additions + deletions,
        "largeChangeMode": additions + deletions >= LARGE_CHANGE_LINES,
        "files": files,
    }


def file_entry(path: str, status: str, additions: int, deletions: int, previous: str | None = None, binary: bool = False) -> dict:
    entry = {"path": path, "status": status, "existedOnBase": status not in NEW_PATH_STATUSES, "additions": additions, "deletions": deletions}
    if previous is not None:
        entry["previousPath"] = previous
    if binary:
        entry["binary"] = True
    return entry


def pull_request_inventory(github: GitHub, number: int) -> dict:
    try:
        pull_request = github.rest(f"pulls/{number}")
        expected = pull_request["changed_files"]
        files = []
        for page in range(1, MAX_FILE_PAGES + 1):
            batch = github.rest(f"pulls/{number}/files?per_page={PAGE_SIZE}&page={page}")
            files += [
                file_entry(item["filename"], item["status"], item["additions"], item["deletions"], item.get("previous_filename"))
                for item in batch
            ]
            if len(batch) < PAGE_SIZE:
                break
        header = {
            "source": "pull-request",
            "repository": github.repository,
            "pullRequest": number,
            "url": pull_request["html_url"],
            "base": {"ref": pull_request["base"]["ref"], "sha": pull_request["base"]["sha"]},
            "head": {"ref": pull_request["head"]["ref"], "sha": pull_request["head"]["sha"]},
            "commitCount": pull_request["commits"],
        }
    except (KeyError, TypeError) as error:
        raise InventoryError(f"gh api returned an unexpected pull request shape: {error!r}") from error
    if len(files) != expected:
        raise InventoryError(f"GitHub returned {len(files)} of {expected} changed files of #{number}; inventory the range from a local clone instead.")
    return {**header, **summarize(files)}


def git(repository: Path, *arguments: str) -> str:
    command = ["git", "-C", str(repository), "-c", "core.quotePath=false", *arguments]
    try:
        completed = run_bounded(command, binary=True)
    except subprocess.TimeoutExpired as exc:
        raise InventoryError(f"git {' '.join(arguments[:2])} timed out after {exc.timeout} seconds") from exc
    except OSError as exc:
        raise InventoryError(f"git {' '.join(arguments[:2])} failed: {exc}") from exc
    if completed.returncode != 0:
        raise InventoryError(f"git {' '.join(arguments[:2])} failed: {completed.stderr.decode('utf-8', 'replace').strip()}")
    return completed.stdout.decode("utf-8", "replace")


def resolve(repository: Path, revision: str) -> str:
    return git(repository, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{revision}^{{commit}}").strip()


def diff_files(repository: Path, base: str, head: str) -> list[dict]:
    statuses = git(repository, "diff", "--name-status", "-z", "-M", "--end-of-options", base, head).split("\0")
    counts = git(repository, "diff", "--numstat", "-z", "-M", "--end-of-options", base, head).split("\0")
    numbers: dict[str, tuple[int, int, bool]] = {}
    index = 0
    while index < len(counts) and counts[index]:
        added, deleted, path = counts[index].split("\t", 2)
        if not path:
            path, index = counts[index + 2], index + 2
        numbers[path] = (0 if added == "-" else int(added), 0 if deleted == "-" else int(deleted), added == "-")
        index += 1
    files = []
    index = 0
    while index < len(statuses) and statuses[index]:
        letter = statuses[index][0]
        if letter in "RC":
            previous, path, index = statuses[index + 1], statuses[index + 2], index + 3
        else:
            previous, path, index = None, statuses[index + 1], index + 2
        added, deleted, binary = numbers.get(path, (0, 0, False))
        files.append(file_entry(path, GIT_STATUS.get(letter, letter), added, deleted, previous, binary))
    return files


def local_inventory(repository: Path, base: str, head: str) -> dict:
    head_sha = resolve(repository, head)
    base_sha = resolve(repository, base) if base != EMPTY_TREE else EMPTY_TREE
    merge_base = base_sha if base_sha == EMPTY_TREE else git(repository, "merge-base", "--end-of-options", base_sha, head_sha).strip()
    count_range = head_sha if merge_base == EMPTY_TREE else f"{merge_base}..{head_sha}"
    return {
        "source": "git",
        "repository": str(repository),
        "base": {"ref": base, "sha": base_sha},
        "head": {"ref": head, "sha": head_sha},
        "mergeBase": merge_base,
        "commitCount": int(git(repository, "rev-list", "--count", "--end-of-options", count_range).strip()),
        **summarize(diff_files(repository, merge_base, head_sha)),
    }


def scope(repository: Path, path: str | None, ref: str) -> dict:
    if path is not None:
        commit = git(repository, "log", "--no-show-signature", "-1", "--format=%H", "--end-of-options", ref, "--", path).strip()
        if not commit:
            raise InventoryError(f"No commit reachable from {ref} touches {path}.")
    else:
        commit = resolve(repository, ref)
    sha, parents, subject, author, date = git(repository, "log", "--no-show-signature", "-1", "--format=%H%x00%P%x00%s%x00%an%x00%cI", "--end-of-options", commit).rstrip("\n").split("\0")
    parent = parents.split()[0] if parents else EMPTY_TREE
    return {
        "scope": "path" if path is not None else "last-commit",
        "path": path,
        "ref": ref,
        "commit": {"sha": sha, "subject": subject, "author": author, "committedDate": date, "parent": parent},
        "inventory": local_inventory(repository, parent, sha),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    latest = commands.add_parser("latest", help="The open pull request with the author's newest commit")
    latest.add_argument("--repo", required=True, help="OWNER/REPO")
    latest.add_argument("--author", default="WBLD4A", help="Pull request and commit author (default: WBLD4A)")
    branch = commands.add_parser("for-branch", help="Open pull requests whose head is exactly this branch")
    branch.add_argument("--repo", required=True, help="OWNER/REPO")
    branch.add_argument("--branch", required=True, help="BRANCH, or OWNER:BRANCH for a fork")
    inventory = commands.add_parser("inventory", help="Changed files of a pull request or a local range")
    inventory.add_argument("--repo", help="OWNER/REPO, with --pr")
    inventory.add_argument("--pr", type=int, help="Pull request number, with --repo")
    inventory.add_argument("--base", help="Local base revision")
    inventory.add_argument("--head", default="HEAD", help="Local head revision (default: HEAD)")
    inventory.add_argument("--repository", type=Path, default=Path("."), help="Local checkout (default: current directory)")
    target = commands.add_parser("scope", help="The commit that defines a test scope, with its inventory")
    which = target.add_mutually_exclusive_group(required=True)
    which.add_argument("--path", help="The last commit that touched this path")
    which.add_argument("--last-commit", action="store_true", help="The last commit of --ref, literally")
    target.add_argument("--ref", default="HEAD", help="Where to start (default: HEAD)")
    target.add_argument("--repository", type=Path, default=Path("."), help="Local checkout (default: current directory)")
    return parser


def main(argv: list[str] | None = None, runner: Runner = run_gh) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "inventory" and (args.pr is None) == (args.base is None):
        parser.error("inventory needs either --repo with --pr, or --base")
    if args.command == "inventory" and (args.pr is None) != (args.repo is None):
        parser.error("--pr and --repo go together")
    status = 0
    try:
        if args.command == "latest":
            report, status = latest_reviewable(GitHub(args.repo, runner), args.author)
        elif args.command == "for-branch":
            report, status = pull_requests_for_branch(GitHub(args.repo, runner), args.branch)
        elif args.command == "inventory" and args.pr is not None:
            report = pull_request_inventory(GitHub(args.repo, runner), args.pr)
        elif args.command == "inventory":
            report = local_inventory(args.repository.resolve(), args.base, args.head)
        else:
            report = scope(args.repository.resolve(), args.path, args.ref)
    except InventoryError as error:
        print(f"pr_change_inventory: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
