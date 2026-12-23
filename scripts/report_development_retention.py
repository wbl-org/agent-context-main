#!/usr/bin/env python3
"""Report which development targets under logs/Development may be compacted.

Applies the completed-target rule of `docs/development-workflows.md` section 12:
a target is compacted or removed only after its pull request, task, or branch is
closed and no follow-up is expected. The script lists every `pr-<number>`,
`tasks/<jira-key>`, and `branches/<encoded-branch>` directory with its run and
plan counts, its latest run time, and the implementation plans that no
repository-complete run covers and no run closes under `closesPlans`. It never
deletes or rewrites anything.

With `--github`, it reads the pull request state and whether the branch still
exists with the GitHub CLI. A target is a candidate only when its pull request
is merged or closed, or GitHub answers that its branch is not found, and no
plan is pending. Any other GitHub answer, such as a repository that is not
found or cannot be read, makes the verdict `unknown`. Jira is not read: a task
target stays `manual`. Without `--github`, pull request and branch targets stay
`unknown`.

The tree is read under `--logs-root`, else `AGENT_CONTEXT_LOGS`: a
synchronized evidence snapshot root or a clone of the evidence repository.
Without either, a configured evidence store synchronizes `logs/Development`
afresh, and an unconfigured checkout reads its own `logs/`.

Usage:
  python scripts/report_development_retention.py [--repository-root .] [--logs-root <snapshot root>] [--repository owner/repo ...] [--github]

Exit status: 0 when the report was produced, 2 when the development log root
cannot be read. A GitHub CLI failure is reported per target, not as an error.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import timezone
from pathlib import Path
from urllib.parse import quote, unquote

from branch_name import JIRA_KEY_PATTERN
from dev_run import DEVELOPMENT_ROOT, PULL_REQUEST_DIRECTORY_PATTERN, pending_plans
from evidence_store import EvidenceError, reader_root
from github_api import ApiError, gh_process
from project_development_state import ProjectionError, run_id_time
from repository_identity import canonical_repository, evidence_directory_name
from validate_development_records import REPOSITORY_FILES

CLOSED_PULL_REQUEST_STATES = {"MERGED", "CLOSED"}
MISSING_BRANCH_PATTERN = re.compile(r"\bBranch not found \(HTTP 404\)")


class RetentionError(RuntimeError):
    pass


class GitHubError(RuntimeError):
    pass


def run_gh(*arguments: str) -> subprocess.CompletedProcess:
    try:
        return gh_process(list(arguments), text=True)
    except ApiError as exc:
        raise GitHubError(str(exc)) from None


def pull_request_state(repository: str, number: int) -> str:
    completed = run_gh("pr", "view", str(number), "--repo", repository, "--json", "state")
    if completed.returncode != 0:
        raise GitHubError(completed.stderr.strip() or f"gh pr view exited with {completed.returncode}")
    try:
        return str(json.loads(completed.stdout)["state"]).upper()
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise GitHubError(f"gh pr view printed no state: {exc}") from None


def branch_exists(repository: str, branch: str) -> bool:
    completed = run_gh("api", f"repos/{repository}/branches/{quote(branch, safe='')}", "--silent")
    if completed.returncode == 0:
        return True
    if MISSING_BRANCH_PATTERN.search(completed.stderr):
        return False
    raise GitHubError(completed.stderr.strip() or f"gh api exited with {completed.returncode}")


def last_run_time(runs: list[Path]) -> str | None:
    times = []
    for moment in filter(None, map(run_id_time, (run.stem for run in runs))):
        try:
            times.append(moment.astimezone(timezone.utc))
        except OverflowError:
            continue
    return max(times).strftime("%Y-%m-%dT%H:%M:%SZ") if times else None


def describe(directory: Path, root: Path, repository: str, kind: str, identifier: object) -> dict[str, object]:
    runs = sorted((directory / "runs").glob("*.json"))
    target: dict[str, object] = {
        "repository": repository,
        "kind": kind,
        "identifier": identifier,
        "path": directory.relative_to(root).as_posix(),
        "runCount": len(runs),
        "planCount": len(list((directory / "plans").glob("*/implementation-plan.md"))),
        "lastRunAt": last_run_time(runs),
        "fileCount": sum(1 for path in directory.rglob("*") if path.is_file()),
        "pendingPlans": None,
        "live": None,
        "liveError": None,
    }
    try:
        target["pendingPlans"] = [plan["runId"] for plan in pending_plans(directory)]
    except (ProjectionError, OSError, ValueError, KeyError) as exc:
        target["pendingPlansError"] = str(exc)
    return target


def targets_of(repository_directory: Path, root: Path) -> tuple[list[dict[str, object]], list[str]]:
    owner, _, name = repository_directory.name.partition("__")
    repository = canonical_repository(f"{owner}/{name}")
    targets: list[dict[str, object]] = []
    unrecognized: list[str] = []
    for child in sorted(repository_directory.iterdir()):
        match = PULL_REQUEST_DIRECTORY_PATTERN.fullmatch(child.name)
        if child.is_file() and child.name in REPOSITORY_FILES:
            continue
        if child.is_dir() and match:
            targets.append(describe(child, root, repository, "pull-request", int(match.group(1))))
        elif child.is_dir() and child.name == "tasks":
            for task in sorted(path for path in child.iterdir() if path.is_dir()):
                if JIRA_KEY_PATTERN.fullmatch(task.name):
                    targets.append(describe(task, root, repository, "task", task.name))
                else:
                    unrecognized.append(task.relative_to(root).as_posix())
        elif child.is_dir() and child.name == "branches":
            for branch in sorted(path for path in child.iterdir() if path.is_dir()):
                targets.append(describe(branch, root, repository, "branch", unquote(branch.name)))
        else:
            unrecognized.append(child.relative_to(root).as_posix())
    return targets, unrecognized


def classify(target: dict[str, object], github: bool) -> None:
    pending = target["pendingPlans"]
    if pending is None:
        target["verdict"], target["reason"] = "keep", "the run records cannot be read"
        return
    if pending:
        target["verdict"], target["reason"] = "keep", f"{len(pending)} implementation plan(s) have no repository-complete run"
        return
    if target["kind"] == "task":
        target["verdict"], target["reason"] = "manual", "the Jira task state is not read; check it before compacting"
        return
    if not github:
        target["verdict"], target["reason"] = "unknown", "the GitHub state was not read; pass --github"
        return
    try:
        if target["kind"] == "pull-request":
            state = pull_request_state(str(target["repository"]), int(target["identifier"]))
            target["live"] = {"pullRequestState": state}
            closed = state in CLOSED_PULL_REQUEST_STATES
            target["verdict"] = "candidate" if closed else "keep"
            target["reason"] = f"the pull request is {state.lower()}"
        else:
            exists = branch_exists(str(target["repository"]), str(target["identifier"]))
            target["live"] = {"branchExists": exists}
            target["verdict"] = "keep" if exists else "candidate"
            target["reason"] = "the branch still exists" if exists else "the branch no longer exists"
    except GitHubError as exc:
        target["liveError"] = str(exc)
        target["verdict"], target["reason"] = "unknown", "the GitHub state cannot be read"


def report(root: Path, repositories: list[str] | None, github: bool) -> dict[str, object]:
    development = root / DEVELOPMENT_ROOT
    if not development.is_dir():
        raise RetentionError(f"no development log directory: {development}")
    wanted = {evidence_directory_name(repository).casefold() for repository in repositories or []}
    targets: list[dict[str, object]] = []
    unrecognized: list[str] = []
    for directory in sorted(path for path in development.iterdir() if path.is_dir()):
        if "__" not in directory.name:
            unrecognized.append(directory.relative_to(root).as_posix())
            continue
        if wanted and directory.name.casefold() not in wanted:
            continue
        found, other = targets_of(directory, root)
        targets.extend(found)
        unrecognized.extend(other)
    for target in targets:
        classify(target, github)
    summary = {verdict: sum(1 for target in targets if target["verdict"] == verdict) for verdict in ("candidate", "keep", "manual", "unknown")}
    return {"github": github, "targetCount": len(targets), "summary": summary, "targets": targets, "unrecognized": unrecognized}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository-root", type=Path, default=Path("."), help="Agent Context checkout (default: current directory)")
    parser.add_argument("--logs-root", type=Path, help="Directory holding logs/Development (default: $AGENT_CONTEXT_LOGS, else the evidence store)")
    parser.add_argument("--repository", action="append", help="Limit the report to this owner/repository; repeat for several")
    parser.add_argument("--github", action="store_true", help="Read pull request states and branch existence with the GitHub CLI")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = report(reader_root(args.repository_root, args.logs_root).resolve(), args.repository, args.github)
    except (RetentionError, EvidenceError, OSError) as exc:
        print(f"report_development_retention: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
