#!/usr/bin/env python3
"""Check that the repository contexts under `.agents/repository/` still match their repositories.

A `.agents/repository/<name>/context.md` that names a `- Repository:` is
orientation for that repository, trusted only while its freshness identifiers
still match. This script compares them with the current head of the context's
`- Compared branch:`, or else of its `- Default branch:`, read through `gh api`
or from a local clone:

- `blob-stale`, `blob-missing` (errors): a ``- `<path>` blob `<sha>` `` line
  whose path now has another blob, or no longer exists;
- `cited-path-removed`, `cited-path-added`, `cited-path-changed` (warnings): a
  path cited in backticks in the context, or in another Markdown file of its
  directory, that existed at the baseline and is gone, did not exist and now
  does (so a statement that it is absent is stale), or holds another blob;
- `baseline-unknown` (warning): no baseline commit, so cited paths are not
  compared.

The baseline is the context's `- Verified head:` commit, or else the latest
commit reachable from the compared branch that is dated on or before its
`- Snapshot date:` (UTC). A cited token that exists in neither tree, such as a
command or a path of another repository, is ignored.

Usage:
  python scripts/check_repository_context.py
  python scripts/check_repository_context.py --repository example-org/example-app
  python scripts/check_repository_context.py --checkout example-org/example-app=../example-app

`--checkout` reads `origin/<compared branch>` of a local clone, or the local
branch when it has no remote one, instead of GitHub; fetch the clone first. The
clone's `origin` URL (https or ssh, any case) must name the repository, else the
check stops. A `context.md` without a `- Repository: <owner/name>` line is the
error `context-unparsable`, unless a `> Repository: <owner/name>` header marks it
as instructions only: it is then listed under `instructionsOnly`, unchecked. No
checkable context at all is the error `no-contexts`.
GitHub returns an incomplete tree for a very large repository, so the check
then stops and asks for `--checkout`.

Exit status: 0 without errors, 1 with errors, 2 when a context or a repository
cannot be read.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import quote

from github_api import ApiError, GitHubApi
from script_helpers import run_bounded

CONTEXT_DIRECTORY = Path(".agents") / "repository"
FIELD = re.compile(r"- (?P<name>Repository|Default branch|Compared branch|Snapshot date|Verified head): (?P<value>.+)")
# An instructions-only context names its repository in a `> Repository:` header and holds no snapshot to check.
INSTRUCTIONS_ONLY = re.compile(r"> Repository: `?[\w.-]+/[\w.-]+`?")
PIN = re.compile(r"\s*- `(?P<path>[^`]+)` blob `(?P<sha>[0-9a-f]{40})`")
SPAN = re.compile(r"`([^`\n]+)`")
NOT_PATH = re.compile(r"[\s<>*%$?{}|\"'@:]|\.\.\.")
COMMIT = re.compile(r"[0-9a-f]{40}")
HTTP_STATUS = re.compile(r"HTTP (\d{3})")
NOT_FOUND_STATUSES = {404, 422}
ORIGIN_REPOSITORY = re.compile(r"github\.com[:/]+(?P<repository>[^/\s:]+/[^/\s]+?)(?:\.git)?/*\Z", re.IGNORECASE)

Tree = dict[str, tuple[str, str]]
Runner = Callable[[list[str]], str]


class ContextError(RuntimeError):
    """A context or repository that cannot be read."""


class SourceError(ContextError):
    """A failed `gh` or `git` command; `not_found` when GitHub answered 404 or 422."""

    def __init__(self, message: str, not_found: bool = False):
        super().__init__(message)
        self.not_found = not_found


def run_command(arguments: list[str]) -> str:
    try:
        completed = run_bounded(arguments, binary=True)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SourceError(f"{arguments[0]} cannot run: {error}") from error
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", "replace").strip()
        status = HTTP_STATUS.search(message)
        not_found = bool(status) and int(status.group(1)) in NOT_FOUND_STATUSES
        raise SourceError(f"{' '.join(arguments[:3])} failed: {message}", not_found)
    return completed.stdout.decode("utf-8", "replace")


@dataclass
class Context:
    path: str
    repository: str
    branch: str
    snapshot: date | None
    verified_head: str | None
    pins: list[tuple[str, int, str, str]] = field(default_factory=list)
    citations: dict[str, tuple[str, int]] = field(default_factory=dict)


def cited_path(token: str) -> str | None:
    """Return the repository path a backticked token may name, or None when it cannot be one."""
    if NOT_PATH.search(token) or token.startswith(("-", "/")):
        return None
    path = token.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.rstrip("/") or None


def citations(text: str) -> Iterator[tuple[int, str]]:
    """Yield `(line, path)` for each backticked token outside pin lines and Markdown link text."""
    for number, line in enumerate(text.split("\n"), start=1):
        if PIN.match(line):
            continue
        for match in SPAN.finditer(line):
            if line[: match.start()].endswith("[") and line[match.end() :].startswith("]("):
                continue
            path = cited_path(match.group(1))
            if path:
                yield number, path


def _read(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8").replace("\r\n", "\n")
    except (OSError, UnicodeDecodeError) as error:
        raise ContextError(f"cannot read {path}: {error}") from error


def _fields(relative: str, text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in text.split("\n"):
        match = FIELD.fullmatch(line.rstrip())
        if match and match["name"] not in fields:
            fields[match["name"]] = match["value"].strip().strip("`")
    if "Repository" in fields and "Default branch" not in fields:
        raise ContextError(f"{relative} names no default branch")
    if "Verified head" in fields and not COMMIT.fullmatch(fields["Verified head"]):
        raise ContextError(f"{relative}: the verified head is not a 40-character commit SHA")
    if "Snapshot date" in fields:
        # `strptime` alone also accepts one-digit months and days, such as `2026-1-5`.
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fields["Snapshot date"]):
                raise ValueError(fields["Snapshot date"])
            datetime.strptime(fields["Snapshot date"], "%Y-%m-%d")
        except ValueError as error:
            raise ContextError(f"{relative}: the snapshot date is not YYYY-MM-DD") from error
    return fields


def load_contexts(root: Path, unparsable: list[str] | None = None, instructions_only: list[str] | None = None) -> list[Context]:
    """Return every context that names a repository, with the pins and citations of its directory.

    A `context.md` without a `- Repository: <owner/name>` line is appended to `instructions_only` when given and its
    text has a `> Repository: <owner/name>` header line, else to `unparsable`, so the check can list the first and
    report the second as an error.
    """
    directory = root / CONTEXT_DIRECTORY
    if not directory.is_dir():
        raise ContextError(f"{CONTEXT_DIRECTORY.as_posix()} is not a directory")
    contexts = []
    for context_file in sorted(directory.glob("*/context.md")):
        relative = context_file.relative_to(root).as_posix()
        text = _read(context_file)
        fields = _fields(relative, text)
        if "Repository" not in fields:
            header = any(INSTRUCTIONS_ONLY.fullmatch(line.rstrip()) for line in text.split("\n"))
            target = instructions_only if header else unparsable
            if target is not None:
                target.append(relative)
            continue
        snapshot = fields.get("Snapshot date")
        context = Context(
            relative,
            fields["Repository"],
            fields.get("Compared branch", fields["Default branch"]),
            datetime.strptime(snapshot, "%Y-%m-%d").date() if snapshot else None,
            fields.get("Verified head"),
        )
        for markdown in sorted(context_file.parent.rglob("*.md")):
            file = markdown.relative_to(root).as_posix()
            text = _read(markdown)
            for number, line in enumerate(text.split("\n"), start=1):
                pin = PIN.match(line)
                if pin:
                    context.pins.append((file, number, pin["path"], pin["sha"]))
            for number, path in citations(text):
                context.citations.setdefault(path, (file, number))
        contexts.append(context)
    return contexts


class GitHub:
    name = "github"

    def __init__(self, repository: str, runner: Runner = run_command):
        self.repository = repository
        self.runner = runner
        # The context's runner raises `SourceError`, which keeps its `not_found` flag through `GitHubApi`.
        self.api = GitHubApi(repository, lambda arguments, data: self.runner(["gh", *arguments]).encode("utf-8"))

    def _api(self, endpoint: str, read):
        """Return `read` applied to the JSON of one `gh api` call; any other shape stops the check."""
        try:
            return read(self.api.get(endpoint))
        except (ApiError, ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
            raise ContextError(f"gh api repos/{self.repository}/{endpoint} returned an unexpected response: {error!r}") from error

    @staticmethod
    def _sha(value) -> str:
        if not (isinstance(value, str) and COMMIT.fullmatch(value)):
            raise TypeError(f"expected a commit SHA, got {str(value)[:60]!r}")
        return value

    def head(self, branch: str) -> str:
        return self._api(f"branches/{quote(branch, safe='')}", lambda data: self._sha(data["commit"]["sha"]))

    def commit(self, sha: str) -> str | None:
        try:
            return self._api(f"git/commits/{sha}", lambda data: self._sha(data["sha"]))
        except SourceError as error:
            if error.not_found:
                return None
            raise

    def last_commit_on(self, head: str, day: date) -> str | None:
        def read(commits) -> str | None:
            if not isinstance(commits, list):
                raise TypeError(f"expected a list of commits, got {type(commits).__name__}")
            return self._sha(commits[0]["sha"]) if commits else None

        return self._api(f"commits?sha={head}&until={day.isoformat()}T23:59:59Z&per_page=1", read)

    def tree(self, commit: str) -> Tree:
        def read(data) -> Tree:
            if data.get("truncated"):
                raise ContextError(f"GitHub truncated the tree of {self.repository} at {commit}; use --checkout")
            return {item["path"]: (item["type"], item["sha"]) for item in data["tree"]}

        return self._api(f"git/trees/{commit}?recursive=1", read)


def origin_repository(url: str) -> str | None:
    """Return the `owner/name` a GitHub https or ssh remote URL names, or None when it is not a GitHub URL."""
    match = ORIGIN_REPOSITORY.search(url.strip())
    return match["repository"] if match else None


class Checkout:
    name = "checkout"

    def __init__(self, directory: Path, runner: Runner = run_command):
        self.directory = directory
        self.runner = runner

    def _git(self, *arguments: str) -> str:
        return self.runner(["git", "-C", str(self.directory), *arguments])

    def verify(self, repository: str) -> None:
        """Stop unless the `origin` remote of the directory names `repository`, so another clone is never read in its place."""
        try:
            url = self._git("remote", "get-url", "origin").strip()
        except SourceError as error:
            raise ContextError(f"{self.directory} has no origin remote, so it cannot be verified as {repository}: {error}") from error
        if (origin_repository(url) or "").lower() != repository.lower():
            raise ContextError(f"{self.directory} is not a clone of {repository}: its origin is {url}")

    def head(self, branch: str) -> str:
        for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
            try:
                return self._git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()
            except SourceError:
                continue
        raise ContextError(f"{self.directory} has neither origin/{branch} nor {branch}")

    def commit(self, sha: str) -> str | None:
        try:
            return self._git("rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}").strip()
        except SourceError:
            return None

    def last_commit_on(self, head: str, day: date) -> str | None:
        return self._git("rev-list", "-1", f"--before={day.isoformat()} 23:59:59 +0000", head).strip() or None

    def tree(self, commit: str) -> Tree:
        tree = {}
        for record in self._git("ls-tree", "-r", "-t", "-z", "--full-tree", commit).split("\0"):
            if record:
                metadata, path = record.split("\t", 1)
                _, kind, sha = metadata.split(" ")
                tree[path] = (kind, sha)
        return tree


def finding(context: Context, file: str, line: int | None, rule: str, path: str | None, message: str) -> dict:
    result: dict[str, object] = {"context": context.path, "file": file, "rule": rule, "message": message}
    if line is not None:
        result["line"] = line
    if path is not None:
        result["path"] = path
    return result


def baseline(context: Context, source, head: str) -> tuple[str | None, str]:
    """Return the baseline commit and how it was chosen, or None and why there is none."""
    if context.verified_head:
        commit = source.commit(context.verified_head)
        return (commit, "verified head") if commit else (None, f"the verified head {context.verified_head} is not in {context.repository}")
    if context.snapshot:
        commit = source.last_commit_on(head, context.snapshot)
        return (commit, "snapshot date") if commit else (None, f"no commit of {context.branch} is dated on or before {context.snapshot.isoformat()}")
    return None, "the context has neither a verified head nor a snapshot date"


def check_context(context: Context, source, today: date) -> tuple[dict, list[dict], list[dict]]:
    """Return the summary, errors, and warnings of one context."""
    head = source.head(context.branch)
    current = source.tree(head)
    errors, warnings = [], []
    for file, line, path, sha in context.pins:
        entry = current.get(path)
        if entry is None:
            errors.append(finding(context, file, line, "blob-missing", path, f"{path} no longer exists on {context.branch}"))
        elif entry[1] != sha:
            errors.append(finding(context, file, line, "blob-stale", path, f"{path} is now blob {entry[1]}, not {sha}"))
    commit, reason = baseline(context, source, head)
    if commit is None:
        warnings.append(finding(context, context.path, None, "baseline-unknown", None, f"cited paths are not compared: {reason}"))
    else:
        before = current if commit == head else source.tree(commit)
        for path, (file, line) in sorted(context.citations.items()):
            old, new = before.get(path), current.get(path)
            if old and not new:
                warnings.append(finding(context, file, line, "cited-path-removed", path, f"{path} existed at the baseline and is gone"))
            elif new and not old:
                warnings.append(
                    finding(context, file, line, "cited-path-added", path, f"{path} did not exist at the baseline and now does")
                )
            elif old and new and old[0] == "blob" and old[1] != new[1]:
                warnings.append(finding(context, file, line, "cited-path-changed", path, f"{path} changed since the baseline"))
    summary = {
        "context": context.path,
        "repository": context.repository,
        "source": source.name,
        "branch": context.branch,
        "head": head,
        "baseline": commit,
        "baselineFrom": reason if commit else None,
        "snapshotDate": context.snapshot.isoformat() if context.snapshot else None,
        "snapshotAgeDays": (today - context.snapshot).days if context.snapshot else None,
        "pins": len(context.pins),
        "citedPaths": len(context.citations),
    }
    return summary, errors, warnings


def check(
    root: Path,
    repositories: list[str] | None = None,
    checkouts: dict[str, Path] | None = None,
    today: date | None = None,
    runner: Runner = run_command,
) -> dict:
    """Check the selected contexts, reading a repository from its checkout when one is given."""
    today = today or datetime.now(timezone.utc).date()
    checkouts = {name.lower(): path for name, path in (checkouts or {}).items()}
    unparsable: list[str] = []
    instructions_only: list[str] = []
    contexts = load_contexts(root, unparsable, instructions_only)
    known = {context.repository.lower() for context in contexts}
    wanted = {name.lower() for name in repositories or []}
    unknown = sorted((wanted | set(checkouts)) - known)
    if unknown:
        raise ContextError(f"no context names {', '.join(unknown)}")
    summaries, errors, warnings = [], [], []
    for path in unparsable:
        errors.append({"context": path, "file": path, "rule": "context-unparsable", "message": "no `- Repository: <owner/name>` line, so the context is not checked"})
    if not contexts and not unparsable:
        directory = CONTEXT_DIRECTORY.as_posix()
        errors.append({"context": directory, "file": directory, "rule": "no-contexts", "message": "no repository context was found, so nothing was checked"})
    for context in contexts:
        key = context.repository.lower()
        if wanted and key not in wanted:
            continue
        if key in checkouts:
            source = Checkout(checkouts[key], runner)
            source.verify(context.repository)
        else:
            source = GitHub(context.repository, runner)
        summary, context_errors, context_warnings = check_context(context, source, today)
        summaries.append(summary)
        errors += context_errors
        warnings += context_warnings
    return {"contexts": summaries, "instructionsOnly": instructions_only, "errors": errors, "warnings": warnings, "valid": not errors}


def checkout_argument(value: str) -> tuple[str, Path]:
    repository, separator, directory = value.partition("=")
    if not separator or repository.count("/") != 1 or not directory:
        raise argparse.ArgumentTypeError("expected OWNER/REPOSITORY=DIRECTORY")
    return repository, Path(directory)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository-root", default=".", help="Agent Context checkout")
    parser.add_argument("--repository", action="append", help="Check only this OWNER/REPOSITORY; repeatable")
    parser.add_argument("--checkout", action="append", type=checkout_argument, default=[], help="OWNER/REPOSITORY=DIRECTORY of a local clone; repeatable")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = check(Path(args.repository_root), args.repository, dict(args.checkout))
    except ContextError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
