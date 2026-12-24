#!/usr/bin/env python3
"""Decide, without a model, whether a hosted scheduled task has work before its agent starts.

`.github/workflows/automation-gate.yml` runs `decide` before the agent job of
each caller. It only reads the GitHub API. The agent starts when:

- `agent-context-daily-improvement-pr`: no improvement pull request is open and
  the latest Check Agent Context run on `main` holds a warning, or an eligible
  issue is labelled `documentation`, that no earlier run attempted. A manual run
  always starts;
- `agent-context-ci-red-fixer`: the latest Check Agent Context result on `main`
  is a failure of the current head, no open pull request links that run, and no
  earlier run attempted that head;
- `daily-agent-context-issue-fixer`: an issue passes the common metadata
  eligibility, and no earlier run had exactly the same eligible issues;
- `agent-context-new-issue-fixer`: the given issue passes that eligibility;
- `agent-context-dependabot-merge`: an open Dependabot pull request of the
  `actions-minor-patch` group changes only workflows, has both checks green on
  its head, and no earlier run attempted that head;
- `agent-context-pr-review-merge`: an open pull request matches the metadata of
  the standing review and merge authorization.

An attempt is an earlier run of the caller workflow whose agent job started: the
caller puts the candidate in that job's name, so the Actions history is the only
state. A manual run (`workflow_dispatch`) ignores earlier attempts: it is the
explicit retry. The task still applies its own full rules after the gate.

`issues` prints the eligible owner issues, oldest first, and why each other one
is skipped, for the issue fixer tasks.

Usage:
  python scripts/automation_gate.py decide <task> --repository <owner/repository> [--issue <number>] [--manual] [--run-id <id>]
  python scripts/automation_gate.py issues --repository <owner/repository> [--issue <number>]

Exit status: 0 with a decision, 2 when GitHub cannot be read or an argument is
invalid; the caller then starts no agent.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from github_api import ApiError, GitHubApi, write_outputs
from repository_identity import same_repository

OWNER = "WBLD4A"
AGENT_LOGINS = {OWNER, "claude[bot]"}
AGENT_BRANCHES = ("claude/", "worktree-")
DEPENDABOT = "dependabot[bot]"
DEPENDABOT_BRANCH = "dependabot/github_actions/actions-minor-patch-"
PERSON_LABELS = ("user-input", "local-agent-required")
BACKLOG_LABEL = "documentation"
IMPROVEMENT_MARKER = "<!-- daily-improvement-task -->"
CHECK_WORKFLOW = "check-agent-context.yml"
TEST_WORKFLOW = "test-agent-context.yml"
NEW_ISSUE_WORKFLOW = "new-issue-fixer.yml"
FAILURES = {"failure", "timed_out", "startup_failure"}
ATTEMPT_WINDOW = timedelta(days=60)
WARNING_TITLE = re.compile(r"([a-z0-9][a-z0-9-]*): warning")
RUN_TITLE = re.compile(r"New issue fixer #([1-9][0-9]*)")


@dataclass(frozen=True)
class Decision:
    start: bool
    reason: str
    candidate: str = ""


def open_pulls(api: GitHubApi) -> list[dict[str, Any]]:
    """The open pull requests, oldest first."""
    return sorted(api.list("pulls?state=open"), key=lambda pull: pull["number"])


def same_repository_head(pull: dict[str, Any], api: GitHubApi) -> bool:
    return ((pull["head"].get("repo") or {}).get("full_name") or "").lower() == api.repository.lower()


def main_result(api: GitHubApi) -> dict[str, Any] | None:
    """The latest Check Agent Context run of `main` that passed or failed; a cancelled run decides nothing."""
    runs = api.get(f"actions/workflows/{CHECK_WORKFLOW}/runs?branch=main&status=completed&per_page=30")["workflow_runs"]
    for run in runs:
        if run["event"] not in ("pull_request", "pull_request_target") and run["conclusion"] in FAILURES | {"success"}:
            return run
    return None


def attempted(api: GitHubApi, workflow: str, candidates: list[str], since: datetime, current_run: str) -> set[str]:
    """The candidates for which an earlier run of `workflow` started its agent job.

    A skipped job, and a job cancelled before any of its steps finished, such as one cancelled while it waited for a
    runner (no step) or during `Set up job` (that step alone, cancelled), made no attempt."""
    if not candidates:
        return set()
    created = quote(">=" + since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), safe="")
    found: set[str] = set()
    for run in api.list(f"actions/workflows/{workflow}/runs?created={created}", "workflow_runs"):
        if str(run["id"]) == current_run or run["conclusion"] == "skipped":
            continue
        for job in api.list(f"actions/runs/{run['id']}/jobs?filter=all", "jobs"):
            ran = any(step.get("conclusion") not in (None, "skipped", "cancelled") for step in job.get("steps") or [])
            if job["conclusion"] != "skipped" and (job["conclusion"] != "cancelled" or ran):
                words = job["name"].split()
                found.update(candidate for candidate in candidates if candidate in words)
        if found.issuperset(candidates):
            break
    return found


CLOSING_WORDS = ("close", "closes", "closed", "fix", "fixes", "fixed", "resolve", "resolves", "resolved", "ref", "refs")


def references(text: str, number: int, repository: str) -> bool:
    """Whether `text` refers to issue `number` of `repository`: a bare `#N`, also in a list such as `#11/#12` or
    `#11-#12` or a range `#11..#12`, emphasized as `_#N_`, and as `issue#N`, `PR-#N` or `Fixes#N`; `name#N` with the repository's own name; `owner/name#N` or a GitHub issue or
    pull request link that names that repository; or a relative `/issues/N` link. `wbl-org/agent-context-logs#12` and
    `agent-context-ui#12` refer to another repository's issue."""
    name = repository.rsplit("/", 1)[-1].lower()
    for match in re.finditer(rf"#{number}(?![0-9])", text):
        # A bounded look back: a repository name is short, and a whole body searched per match would be quadratic.
        before = text[max(0, match.start() - 300) : match.start()]
        chain = re.search(r"#\d+(?:[/-]#\d+)*[/-]\Z", before)
        if chain:
            before = before[: chain.start()]
        found = re.search(r"[\w./-]*\Z", before)
        # Emphasis and joining marks around the token, as in `_#12_` or `PR-#12`, are not part of it; a number right
        # after `#`, as in `#10..#12`, is a range of this repository's issues.
        token = found.group(0).strip("_.-")
        if not token or (token.isdigit() and before[: found.start()].endswith("#")):
            return True
        if "/" in token:
            if re.fullmatch(r"[\w.-]+/[\w.-]+", token) and same_repository(token, repository):
                return True
        elif token.lower() in ("issue", "issues", "pr", "pull", name, *CLOSING_WORDS):
            return True
    links = re.finditer(rf"(?:github\.com/(?:repos/)?([\w.-]+/[\w.-]+))?/(?:issues|pull)/{number}(?![0-9])", text)
    return any(match.group(1) is None or same_repository(match.group(1), repository) for match in links)


def issue_refusal(issue: dict[str, Any], pulls: list[dict[str, Any]], active: set[int], repository: str) -> str | None:
    """Why no issue fixer may take `issue` of `repository`, from its metadata alone; `None` when it is eligible."""
    number = issue["number"]
    if "pull_request" in issue:
        return "it is a pull request"
    if issue["user"]["login"] != OWNER:
        return f"its author is not {OWNER}"
    if issue["state"] != "open":
        return "it is closed"
    labels = {label["name"] for label in issue["labels"]}
    for label in PERSON_LABELS:
        if label in labels:
            return f"it is labelled {label}"
    if any(assignee["login"] != OWNER for assignee in issue["assignees"]):
        return "it is assigned to someone else"
    for pull in pulls:
        if references(f"{pull['title']}\n{pull['body'] or ''}", number, repository):
            return f"open pull request #{pull['number']} references it"
    if number in active:
        return "a New issue fixer run is handling it"
    return None


def active_issue_runs(api: GitHubApi, current_run: str) -> set[int]:
    """The issues that a New issue fixer run not yet completed names, other than the current run's."""
    runs = api.get(f"actions/workflows/{NEW_ISSUE_WORKFLOW}/runs?per_page=100")["workflow_runs"]
    titles = [
        RUN_TITLE.fullmatch(run["display_title"]) for run in runs if run["status"] != "completed" and str(run["id"]) != current_run
    ]
    return {int(title[1]) for title in titles if title}


def issue_report(api: GitHubApi, current_run: str, number: int | None = None) -> dict[str, list[dict[str, Any]]]:
    """Split the open issues, or issue `number` alone, into eligible (oldest first) and skipped with the reason.

    Only the list skips the issue of an active New issue fixer run. The run for
    one issue must not: two runs of that issue would refuse each other, and the
    per-issue concurrency group of the agent job already orders them.
    """
    issues = [api.get(f"issues/{number}")] if number else api.list("issues?state=open&sort=created&direction=asc")
    pulls, active = open_pulls(api), set() if number else active_issue_runs(api, current_run)
    report: dict[str, list[dict[str, Any]]] = {"eligible": [], "skipped": []}
    for issue in issues:
        if number is None and "pull_request" in issue:
            continue
        refusal = issue_refusal(issue, pulls, active, api.repository)
        if refusal:
            report["skipped"].append({"number": issue["number"], "url": issue["html_url"], "reason": refusal})
        else:
            labels = [label["name"] for label in issue["labels"]]
            report["eligible"].append(
                {"number": issue["number"], "url": issue["html_url"], "title": issue["title"], "labels": labels}
            )
    return report


def warning_candidates(api: GitHubApi) -> list[str]:
    """One candidate per check that warns on `main`; its hash changes with the findings, not with the summary line."""
    run = main_result(api)
    if run is None:
        return []
    candidates = []
    for job in api.list(f"actions/runs/{run['id']}/jobs", "jobs"):
        for note in api.list(f"check-runs/{job['id']}/annotations"):
            title = WARNING_TITLE.fullmatch(note["title"] or "")
            if title:
                summary, *findings = note["message"].splitlines() or [""]
                evidence = "\n".join(sorted(findings)) or re.sub(r"[0-9]+", "", summary)
                candidates.append(f"check-{title[1]}-{hashlib.sha256(evidence.encode('utf-8')).hexdigest()[:8]}")
    return candidates


def decide_improvement(api: GitHubApi, manual: bool, current_run: str, now: datetime) -> Decision:
    for pull in open_pulls(api):
        if IMPROVEMENT_MARKER in (pull["body"] or ""):
            return Decision(False, f"improvement pull request #{pull['number']} is still open")
    backlog = [
        f"issue-{issue['number']}" for issue in issue_report(api, current_run)["eligible"] if BACKLOG_LABEL in issue["labels"]
    ]
    candidates = [*warning_candidates(api), *backlog]
    if manual:
        return Decision(True, "manual run", candidates[0] if candidates else "manual")
    done = attempted(api, "daily-improvement-pr.yml", candidates, now - ATTEMPT_WINDOW, current_run)
    for candidate in candidates:
        if candidate not in done:
            return Decision(True, "a measured candidate has no earlier attempt", candidate)
    return Decision(False, f"no candidate without an earlier attempt ({len(candidates)} attempted)")


def decide_ci_repair(api: GitHubApi, manual: bool, current_run: str) -> Decision:
    run = main_result(api)
    if run is None or run["conclusion"] == "success":
        return Decision(False, "the latest Check Agent Context result on main is not a failure")
    head = api.get("commits/main")
    if run["head_sha"] != head["sha"]:
        return Decision(False, f"run {run['id']} failed on a head that main no longer has")
    link = re.compile(rf"/actions/runs/{run['id']}(?![0-9])")
    for pull in open_pulls(api):
        if link.search(pull["body"] or ""):
            return Decision(False, f"open pull request #{pull['number']} already links run {run['id']}")
    candidate = f"main-{head['sha'][:12]}"
    since = datetime.fromisoformat(head["commit"]["committer"]["date"])
    if not manual and attempted(api, "ci-red-fixer.yml", [candidate], since, current_run):
        return Decision(False, f"the failure of {candidate} already had its attempt; a manual run retries it")
    return Decision(True, f"run {run['id']} failed on the current head of main", candidate)


def decide_new_issue(api: GitHubApi, current_run: str, number: int) -> Decision:
    report = issue_report(api, current_run, number)
    if report["eligible"]:
        return Decision(True, f"issue #{number} is eligible")
    return Decision(False, f"issue #{number} is not eligible: {report['skipped'][0]['reason']}")


def decide_catch_up(api: GitHubApi, manual: bool, current_run: str, now: datetime) -> Decision:
    numbers = ", ".join(f"#{issue['number']}" for issue in issue_report(api, current_run)["eligible"])
    if not numbers:
        return Decision(False, "no open issue is eligible")
    candidate = f"issues-{hashlib.sha256(numbers.encode('utf-8')).hexdigest()[:12]}"
    if not manual and attempted(api, "daily-issue-fixer.yml", [candidate], now - ATTEMPT_WINDOW, current_run):
        return Decision(False, f"these eligible issues already had their attempt; a manual run retries them: {numbers}")
    return Decision(True, f"eligible issues: {numbers}", candidate)


def head_passed(api: GitHubApi, workflow: str, sha: str) -> bool:
    runs = api.get(f"actions/workflows/{workflow}/runs?head_sha={sha}&per_page=100")["workflow_runs"]
    return any(run["conclusion"] == "success" for run in runs)


def decide_dependabot(api: GitHubApi, manual: bool, current_run: str, now: datetime) -> Decision:
    candidates = []
    for pull in open_pulls(api):
        head = pull["head"]
        if (
            pull["user"]["login"] == DEPENDABOT
            and same_repository_head(pull, api)
            and head["ref"].startswith(DEPENDABOT_BRANCH)
            and all(file["filename"].startswith(".github/workflows/") for file in api.list(f"pulls/{pull['number']}/files"))
            and head_passed(api, CHECK_WORKFLOW, head["sha"])
            and head_passed(api, TEST_WORKFLOW, head["sha"])
        ):
            candidates.append(f"pr-{pull['number']}-{head['sha'][:12]}")
    done = set() if manual else attempted(api, "dependabot-merge.yml", candidates, now - ATTEMPT_WINDOW, current_run)
    for candidate in candidates:
        if candidate not in done:
            return Decision(True, "a Dependabot update is ready to land", candidate)
    return Decision(False, f"no Dependabot update is ready without an earlier attempt ({len(candidates)} attempted)")


def decide_review(api: GitHubApi) -> Decision:
    numbers = [
        pull["number"] for pull in open_pulls(api)
        if not pull["draft"]
        and pull["base"]["ref"] == "main"
        and same_repository_head(pull, api)
        and pull["head"]["ref"].startswith(AGENT_BRANCHES)
        and pull["user"]["login"] in AGENT_LOGINS
    ]
    if numbers:
        return Decision(True, "eligible pull requests: " + ", ".join(f"#{number}" for number in numbers))
    return Decision(False, "no open pull request is eligible")


TASKS = {
    "agent-context-daily-improvement-pr": lambda api, args, now: decide_improvement(api, args.manual, args.run_id, now),
    "agent-context-ci-red-fixer": lambda api, args, now: decide_ci_repair(api, args.manual, args.run_id),
    "daily-agent-context-issue-fixer": lambda api, args, now: decide_catch_up(api, args.manual, args.run_id, now),
    "agent-context-new-issue-fixer": lambda api, args, now: decide_new_issue(api, args.run_id, args.issue),
    "agent-context-dependabot-merge": lambda api, args, now: decide_dependabot(api, args.manual, args.run_id, now),
    "agent-context-pr-review-merge": lambda api, args, now: decide_review(api),
}


def issue_number(value: str) -> int | None:
    if not value:
        return None
    if not re.fullmatch(r"[1-9][0-9]{0,9}", value):
        raise argparse.ArgumentTypeError("an issue number is a positive integer")
    return int(value)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    decide = commands.add_parser("decide", help="Decide whether the agent of one task starts")
    decide.add_argument("task", choices=sorted(TASKS))
    decide.add_argument("--manual", action="store_true", help="The run was dispatched by a person: ignore earlier attempts")
    issues = commands.add_parser("issues", help="List the owner issues that an issue fixer may take")
    for command in (decide, issues):
        command.add_argument("--repository", required=True, help="owner/repository")
        command.add_argument("--issue", type=issue_number, help="The one issue of the run")
        command.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", ""), help="The current run, never an attempt")
    return parser


def main(argv: list[str] | None = None, api: GitHubApi | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "decide" and args.task == "agent-context-new-issue-fixer" and args.issue is None:
        parser.error("agent-context-new-issue-fixer needs --issue")
    api = api or GitHubApi(args.repository)
    try:
        if args.command == "issues":
            print(json.dumps(issue_report(api, args.run_id, args.issue), indent=2))
            return 0
        decision = TASKS[args.task](api, args, datetime.now(timezone.utc))
    except (ApiError, KeyError, TypeError, ValueError) as error:
        print(f"automation gate: GitHub state is unreadable, no agent starts: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    outputs = {"start": decision.start, "candidate": decision.candidate, "reason": decision.reason}
    write_outputs(os.environ.get("GITHUB_OUTPUT"), outputs)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8", newline="\n") as summary:
            summary.write(f"Agent start for `{args.task}`: **{'yes' if decision.start else 'no'}**. {decision.reason}. Candidate: `{decision.candidate or 'none'}`\n")
    print(json.dumps({"task": args.task, **outputs}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
