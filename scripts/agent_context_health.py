#!/usr/bin/env python3
"""Report the health of the local Agent Context setup in one read-only view.

Each section answers one drift question with a status, `ok`, `warn`, `error`
or `unknown` (the check could not run), a one-line summary, the `problems` that
explain it and can name local folders, and details:

- `skillSync`: the session skill-sync report
  (`~/.agents/agent-context.skill-sync-report.json`): `blocked` is an error, a
  missing or stale report a warning.
- `actions`: which workflows are not `active`, and whether the jobs of the
  latest workflow runs actually started. GitHub completes a job it refused to
  start (billing, spending limit) as a failure with no steps and no runner;
  its first annotation says why.
- `release`: how many commits `main` is ahead of the latest release.
- `instructionBudget`: the largest instruction bundle against the ceiling of
  `.agents/instruction-budget.json`, from `measure_instruction_budget.py`.
- `gates`: the processes of this machine running a gate or check script.
- `fullChecks`: the last full local check, from `local_checks.py status`: a
  `failed` or `error` result is an error; none yet is fine, since Check Agent
  Context runs every check nightly; one that passed 50 or more
  commits behind `origin/main` as last fetched or 3 or more days ago, or one
  still running after 3 days, a warning.
- `repositoryContexts`: what `check_repository_context.py` finds out of date
  in the repository contexts: any error or warning is a warning.
- `followUps`: the open follow-up count of `development_followups.py`.
- `shellGuard`: how often each `common-problems/` entry fired in the
  `shell-guard` mod, most frequent first, from the counts it mirrors to
  `~/.agents/shell-guard.counts.json`: informational, a warning only when
  that file is unreadable. A failed process listing makes `gates` `unknown`.
- `deliveryScorecard`: the last 30 days of `delivery_scorecard.py`: runs,
  deliveries, partial share and, over the runs whose record carries a
  `metrics` block, human messages and review cycles per delivery; the five
  busiest skills and the three latest releases: informational. The
  development-log checks share one synchronization of the evidence store.
- `mods`: whether Claude Code loads each mod the main checkout publishes, from
  `claude_mods.py install --dry-run`, which changes nothing: a mod that is
  stale, not installed or listed twice, or a marketplace that is not registered
  or points elsewhere, is a warning. A mod read from the checkout's folder is
  current whatever version the plugin cache holds.
- `leases`: the live session leases of `session_lease.py` (kind, name,
  session, note), with the dead ones counted: informational, a warning only
  when a lease file is unreadable.

GitHub is read with `gh api` GET calls only, here and by the
repository-context check, and the evidence store, when no `--logs-root` or
`AGENT_CONTEXT_LOGS` names a snapshot, through a read-only fresh
synchronization. `--offline` skips all of them. Nothing is ever written to
GitHub or to the evidence repository; other tools, such as the `ac-health`
mod, read the `--json` output.

Usage:
  python scripts/agent_context_health.py [--json] [--offline] [--logs-root <root>] [--repository owner/repo] [--sync-report <path>] [--shell-guard-counts <path>]

Exit status: 0 when the report was produced, whatever the statuses; 2 on
invalid arguments.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import re
import shlex
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import quote

from github_api import GitHubApi
from repository_identity import AGENT_CONTEXT_REPOSITORY

SCRIPTS = Path(__file__).resolve().parent
DEFAULT_REPOSITORY = AGENT_CONTEXT_REPOSITORY
SYNC_REPORT = Path.home() / ".agents" / "agent-context.skill-sync-report.json"
SYNC_REPORT_MAX_AGE = timedelta(days=2)
# The per-entry counts the shell-guard mod mirrors from its private store.
SHELL_GUARD_COUNTS = Path.home() / ".agents" / "shell-guard.counts.json"
SEVERITY = {"ok": 0, "unknown": 1, "warn": 2, "error": 3}
# Scripts that make up a pre-push gate or a check run, as the argv token or trailing path they appear as.
GATE_SCRIPTS = ("run_checks.py", "local_checks.py", "review_approval.py", "git-hooks/pre-push")
RECENT_RUNS = 5
MODS_SCRIPT = Path(".agents") / "skills" / "mod-publisher" / "scripts" / "claude_mods.py"
# The states of `claude_mods.py install` that mean Claude Code does not load what the checkout publishes.
MOD_DRIFT = {"stale": "stale", "planned": "not installed", "duplicate": "listed twice"}
COMMAND_TIMEOUT = 300
# A passed full check this far behind origin/main, or this old, no longer vouches for main.
FULL_CHECK_MAX_COMMITS = 50
FULL_CHECK_MAX_AGE = timedelta(days=3)
SCORECARD_WINDOW = timedelta(days=30)
FOLLOW_UP_WARNINGS_SHOWN = 20
FOLLOW_UP_TRIAGE_DAYS = 14
FOLLOW_UP_TRIAGE_REPOSITORY = "wbl-org/agent-context"

Runner = Callable[[list[str], int], "subprocess.CompletedProcess[str]"]


def run_command(argv: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)


def section(status: str, summary: str, problems: Iterable[object] = (), **details: object) -> dict:
    """One section of the report. The portal shows `summary`, so a text that can name a local folder goes to `problems`."""
    lines = (" ".join(str(problem).split()) for problem in problems)
    return {"status": status, "summary": summary, "problems": [line for line in lines if line], **details}


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def check_skill_sync(path: Path, now: datetime) -> dict:
    """The setup's own verdict on the installed skills, with its age."""
    if not path.is_file():
        return section("warn", "no skill-sync report: the session sync has not run on this machine", path=str(path))
    try:
        report = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return section("error", "unreadable skill-sync report", path=str(path), problems=[error])
    state = str(report.get("status") or "unknown")
    generated = _time(report.get("generatedAtUtc"))
    head = str(report.get("head") or "")[:12] or "unknown"
    details = {
        "path": str(path),
        "syncStatus": state,
        "head": report.get("head"),
        "generatedAtUtc": report.get("generatedAtUtc"),
        "errors": report.get("errors") or [],
        "warnings": report.get("warnings") or [],
    }
    if state == "blocked":
        return section("error", f"skill sync blocked at {head}", **details)
    if generated is None or now - generated > SYNC_REPORT_MAX_AGE:
        return section("warn", f"skill sync {state} at {head}, report older than {SYNC_REPORT_MAX_AGE.days} days", **details)
    if state in {"current", "updated"}:
        return section("ok", f"skill sync {state} at {head}", **details)
    return section("warn", f"skill sync {state} at {head}", **details)


def _job_started(job: dict) -> bool:
    # A job that its condition skipped, or that was cancelled while queued, has no step and was not refused.
    if job.get("conclusion") in {"skipped", "cancelled"}:
        return True
    return bool(job.get("steps")) or bool(job.get("runner_id")) or job.get("status") in {"queued", "in_progress", "waiting", "pending"}


def check_actions(api: GitHubApi) -> dict:
    """Disabled workflows, and whether the latest runs' jobs started at all."""
    workflows = api.get("actions/workflows?per_page=100").get("workflows") or []
    disabled = sorted(
        ({"name": item.get("name"), "path": item.get("path"), "state": item.get("state")} for item in workflows if item.get("state") != "active"),
        key=lambda item: str(item["name"]),
    )
    runs = api.get(f"actions/runs?per_page={RECENT_RUNS}&exclude_pull_requests=true").get("workflow_runs") or []
    checked, refused, reason = [], 0, None
    for run in runs:
        jobs = api.get(f"actions/runs/{run['id']}/jobs").get("jobs") or []
        started = any(_job_started(job) for job in jobs) if jobs else None
        checked.append(
            {"id": run.get("id"), "name": run.get("name"), "createdAt": run.get("created_at"), "conclusion": run.get("conclusion"), "jobsStarted": started}
        )
        if started is False:
            refused += 1
            if reason is None:
                annotations = api.find(f"check-runs/{jobs[0]['id']}/annotations") or []
                reason = next((str(item.get("message")) for item in annotations if item.get("message")), None)
    details = {"disabledWorkflows": disabled, "recentRuns": checked, "refusedRuns": refused, "refusalReason": reason}
    names = ", ".join(str(item["name"]) for item in disabled)
    # Every recent run with jobs refused means no job can start now; a mix is an intermittent warning.
    if refused and refused == sum(1 for run in checked if run["jobsStarted"] is not None):
        return section("error", f"jobs are not starting ({refused} of the last {len(checked)} runs)" + (f"; disabled: {names}" if names else ""), **details)
    if refused or disabled:
        parts = ([f"{refused} of the last {len(checked)} runs never started their jobs"] if refused else []) + ([f"disabled: {names}"] if names else [])
        return section("warn", "; ".join(parts), **details)
    return section("ok", f"{len(workflows)} workflows active, recent jobs started", **details)


def check_release(api: GitHubApi, branch: str = "main") -> dict:
    """How far `branch` is ahead of the latest published release."""
    latest = api.find("releases/latest")
    if latest is None:
        return section("warn", "no published release")
    tag = str(latest.get("tag_name"))
    comparison = api.get(f"compare/{quote(tag, safe='')}...{quote(branch, safe='')}")
    ahead, behind = int(comparison.get("ahead_by") or 0), int(comparison.get("behind_by") or 0)
    details = {"tag": tag, "publishedAt": latest.get("published_at"), "branch": branch, "aheadBy": ahead, "behindBy": behind}
    if ahead == 0:
        return section("ok", f"{branch} is at release {tag}", **details)
    published = _time(latest.get("published_at"))
    age = f", released {published.date().isoformat()}" if published else ""
    return section("warn", f"{branch} is {ahead} commits ahead of release {tag}{age}", **details)


def check_budget(runner: Runner, repository_root: Path) -> dict:
    """The largest instruction bundle against the configured ceiling."""
    completed = runner([sys.executable, str(SCRIPTS / "measure_instruction_budget.py"), "--repository-root", str(repository_root)], COMMAND_TIMEOUT)
    try:
        report = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return section("unknown", f"budget measurement failed (exit {completed.returncode})", problems=[completed.stderr.strip()[-500:]])
    ceiling = int(report["budget"]["maxBundleBytes"])
    largest = int(report["bundleBytes"]["max"])
    over = int(report.get("overBudgetCount") or 0)
    details = {
        "maxBundleBytes": ceiling,
        "largestBundleBytes": largest,
        "medianBundleBytes": report["bundleBytes"].get("median"),
        "headroomBytes": ceiling - largest,
        "overBudgetCount": over,
        "largest": (report.get("largest") or {}).get("combination"),
        "enforcement": report["budget"].get("enforcement"),
    }
    percent = round(100 * largest / ceiling)
    if over:
        return section("error", f"{over} bundles exceed {ceiling} bytes", **details)
    return section("warn" if percent >= 90 else "ok", f"largest bundle {largest} of {ceiling} bytes ({percent}%)", **details)


def _require_listing(completed: subprocess.CompletedProcess[str]) -> None:
    """A listing that failed would read as no process at all: raise so the gate check reports `unknown`, not `ok`."""
    if completed.returncode != 0:
        reason = completed.stderr.strip().splitlines()[-1:] or ["no error output"]
        raise subprocess.SubprocessError(f"process listing failed (exit {completed.returncode}): {reason[0][:300]}")


def list_processes(runner: Runner) -> list[dict]:
    """Every process of this machine with its command line."""
    if platform.system() == "Windows":
        script = "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CommandLine | ConvertTo-Json -Compress"
        completed = runner(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], 60)
        _require_listing(completed)
        data = json.loads(completed.stdout or "[]")
        rows = data if isinstance(data, list) else [data]
        return [{"pid": row.get("ProcessId"), "parent": row.get("ParentProcessId"), "command": row.get("CommandLine") or ""} for row in rows]
    completed = runner(["ps", "-eo", "pid=,ppid=,args="], 60)
    _require_listing(completed)
    processes = []
    for line in completed.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit():
            processes.append({"pid": int(parts[0]), "parent": int(parts[1]), "command": parts[2]})
    return processes


def gate_script(command: str) -> str | None:
    """The gate script a command line runs, matched on whole argv tokens rather than on any substring of the line."""
    try:
        tokens = shlex.split(command, posix=False)
    except ValueError:
        tokens = command.split()
    for token in tokens:
        normalized = token.strip("\"'").replace("\\", "/")
        for name in GATE_SCRIPTS:
            if normalized == name or normalized.endswith("/" + name):
                return name
    return None


def check_gates(runner: Runner, own_pid: int) -> dict:
    """Gate and check scripts running now, excluding this process, the scripts it runs and the listing itself.

    Every descendant of this process is excluded, not only its children: a
    launcher, such as a Windows virtual-environment `python.exe`, starts the
    interpreter that runs a script as its own child.
    """
    processes = list_processes(runner)
    parents = {process["pid"]: process["parent"] for process in processes}

    def descends_from_own(pid: object) -> bool:
        seen = set()
        while pid is not None and pid not in seen:
            if pid == own_pid:
                return True
            seen.add(pid)
            pid = parents.get(pid)
        return False

    running = []
    for process in processes:
        command = str(process["command"])
        if descends_from_own(process["pid"]) or "Win32_Process" in command:
            continue
        script = gate_script(command)
        if script is not None:
            running.append({"pid": process["pid"], "script": script, "command": command[:300]})
    if not running:
        return section("ok", "no gate or check running", processes=[])
    return section("warn", f"{len(running)} gate or check processes running", processes=running)


# A failure line of `local_checks.py` that names a check; the lines after it give the errors.
FAILED_CHECK = re.compile(r"\[(?:failed|error)\] ([\w-]+):")
# The first failure lines; the log holds them all.
FAILURE_LINES_SHOWN = 3


def _commits_behind(runner: Runner, repository_root: Path, tip: str) -> int | None:
    """How many commits `origin/main`, as last fetched, holds past `tip`; None when Git cannot tell."""
    if not tip:
        return None
    completed = runner(["git", "-C", str(repository_root), "rev-list", "--count", f"{tip}..refs/remotes/origin/main"], 60)
    count = completed.stdout.strip()
    return int(count) if completed.returncode == 0 and count.isdigit() else None


def _ago(age: timedelta) -> str:
    return "today" if age.days == 0 else "1 day ago" if age.days == 1 else f"{age.days} days ago"


def check_full_checks(runner: Runner, repository_root: Path, now: datetime) -> dict:
    """The last full local check: its verdict, and how far `origin/main` and time have moved past it."""
    completed = runner([sys.executable, str(SCRIPTS / "local_checks.py"), "--repository", str(repository_root), "status"], COMMAND_TIMEOUT)
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError:
        result = None
    if not isinstance(result, dict):
        return section("unknown", f"full-check status unreadable (exit {completed.returncode})", problems=[completed.stderr.strip()[-500:]])
    state = str(result.get("status") or "unknown")
    tip = str(result.get("tip") or "")
    started, finished = _time(result.get("startedAt")), _time(result.get("finishedAt"))
    behind = _commits_behind(runner, repository_root, tip)
    since = finished or started
    age = max(now - since, timedelta(0)) if since else None
    lines = [str(line) for line in result.get("failed") or []]
    failed = [match[1] for line in lines if (match := FAILED_CHECK.match(line))]
    details = {
        "fullStatus": state,
        "tip": result.get("tip"),
        "startedAt": result.get("startedAt"),
        "finishedAt": result.get("finishedAt"),
        "commitsBehind": behind,
        "ageDays": age.days if age else None,
        "failed": failed,
        "failure": result.get("failure"),
        "log": result.get("log"),
    }
    at = f" at {tip[:12]}" if tip else ""
    when = f" {_ago(age)}" if age else ""
    lag = f", {behind} commits behind origin/main" if behind is not None else ""
    if state == "never-run":
        return section("ok", "no full check has run here; Check and Test Agent Context run every check nightly", **details)
    if state == "failed":
        names = ", ".join(failed)
        return section("error", f"full check failed{at}{when}" + (f": {names}" if names else ""), problems=[line.removeprefix("- ") for line in lines[:FAILURE_LINES_SHOWN]] or [result.get("failure") or ""], **details)
    if state == "error":
        return section("error", f"full check could not finish{at}{when}", problems=[result.get("failure") or ""], **details)
    if state == "running":
        stuck = age is not None and age >= FULL_CHECK_MAX_AGE
        return section("warn" if stuck else "ok", f"full check running{at} since {_ago(age) if age else 'an unknown time'}", **details)
    if state != "passed":
        return section("unknown", f"full check {state}{at}", **details)
    if age is None and behind is None:
        return section("unknown", f"full check passed{at}; its age and lag are unknown", **details)
    old = (behind is not None and behind >= FULL_CHECK_MAX_COMMITS) or (age is not None and age >= FULL_CHECK_MAX_AGE)
    return section("warn" if old else "ok", f"full check passed{at}{when}{lag}", **details)


def check_repository_contexts(runner: Runner, repository_root: Path) -> dict:
    """What `check_repository_context.py` finds out of date in each repository context."""
    completed = runner([sys.executable, str(SCRIPTS / "check_repository_context.py"), "--repository-root", str(repository_root)], COMMAND_TIMEOUT)
    try:
        report = json.loads(completed.stdout)
    except json.JSONDecodeError:
        report = None
    if not isinstance(report, dict) or not isinstance(report.get("contexts"), list):
        return section("unknown", f"repository-context check failed (exit {completed.returncode})", problems=[completed.stderr.strip()[-500:]])
    errors, warnings = report.get("errors") or [], report.get("warnings") or []
    contexts = []
    for item in report["contexts"]:
        name = item.get("context")
        own_errors = [finding for finding in errors if finding.get("context") == name]
        own_warnings = [finding for finding in warnings if finding.get("context") == name]
        contexts.append(
            {
                "context": name,
                "repository": item.get("repository"),
                "errors": len(own_errors),
                "warnings": len(own_warnings),
                "rules": sorted({str(finding.get("rule")) for finding in own_errors + own_warnings}),
                "snapshotDate": item.get("snapshotDate"),
                "snapshotAgeDays": item.get("snapshotAgeDays"),
            }
        )
    affected = sum(1 for item in contexts if item["errors"] or item["warnings"])
    if not errors and not warnings:
        return section("ok", f"{len(contexts)} repository contexts current", contexts=contexts)
    return section(
        "warn", f"{affected} of {len(contexts)} repository contexts out of date ({len(errors)} errors, {len(warnings)} warnings)", contexts=contexts
    )


def check_follow_ups(repository_root: Path, logs_root: Path | None, offline: bool) -> dict:
    """The open follow-up count; offline, only an already synchronized root is read."""
    import development_followups
    from evidence_store import LOGS_ROOT_VARIABLE, reader_root

    if offline and logs_root is None and not os.environ.get(LOGS_ROOT_VARIABLE):
        return section("unknown", "offline: pass --logs-root to count follow-ups")
    root = reader_root(repository_root, logs_root).resolve()
    development = root / development_followups.DEVELOPMENT
    if not development.is_dir():
        return section("unknown", "development logs not found", problems=[f"not found under {root}"])
    report = development_followups.collect(development)
    summary = report["summary"]
    open_items = [{"ref": item["ref"], "summary": item["summary"], "target": item["target"]} for item in report["followUps"] if item["status"] == "open"]
    status = "warn" if summary["open"] or summary["unmatchedCloses"] or report["warnings"] else "ok"
    triaged = {**report, "followUps": [item for item in report["followUps"] if item["repository"] == FOLLOW_UP_TRIAGE_REPOSITORY]}
    stale = development_followups.older_than(triaged, FOLLOW_UP_TRIAGE_DAYS)["summary"]["open"]
    text = f"{summary['open']} open follow-ups, {summary['closed']} closed, {summary['legacyRemainingItems']} legacy remaining items"
    problems = []
    if not summary["complete"]:
        status = "error"
        text = (
            f"incomplete: {summary['unreadable']} unreadable run records, so the follow-up counts may be too low"
            if summary["unreadable"]
            else "incomplete: no run record, so zero open follow-ups proves nothing"
        )
        if not summary["unreadable"]:
            problems.append(f"no run record under {development}")
    elif report["warnings"]:
        text += f"; {len(report['warnings'])} record warnings"
    if stale:
        text += f"; {stale} of {FOLLOW_UP_TRIAGE_REPOSITORY} open for {FOLLOW_UP_TRIAGE_DAYS} days or more wait for triage (docs/follow-up-triage.md)"
    return section(status, text, counts=summary, open=open_items, warnings=report["warnings"][:FOLLOW_UP_WARNINGS_SHOWN], problems=problems)


def check_shell_guard(path: Path) -> dict:
    """The shell-guard mod's findings per `common-problems/` entry, most frequent first, from the counts it mirrors."""
    if not path.is_file():
        return section("ok", "no shell-guard counts recorded on this machine", path=str(path), total=0, rules=[])
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return section("warn", "unreadable shell-guard counts", path=str(path), total=0, rules=[], problems=[error])
    counts = data.get("counts") if isinstance(data, dict) else None
    if not isinstance(counts, dict):
        return section("warn", "shell-guard counts file holds no counts object", path=str(path), total=0, rules=[])
    rules = sorted(
        (
            {"entry": str(entry), "count": int(value)}
            for entry, value in counts.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 1
        ),
        key=lambda item: (-item["count"], item["entry"]),
    )
    total = sum(item["count"] for item in rules)
    if not rules:
        return section("ok", "shell-guard has recorded no finding", path=str(path), total=0, rules=[])
    top = rules[0]
    return section(
        "ok",
        f"{total} shell-guard findings across {len(rules)} rules; most frequent: {top['entry']} ({top['count']})",
        path=str(path),
        total=total,
        rules=rules,
    )


def check_mods(runner: Runner, repository_root: Path) -> dict:
    """Whether Claude Code loads each mod the main checkout publishes, and the command that fixes each one that is not."""
    completed = runner([sys.executable, "-B", str(repository_root / MODS_SCRIPT), "--repository-root", str(repository_root), "install", "--dry-run"], COMMAND_TIMEOUT)
    try:
        report = json.loads(completed.stdout)
    except ValueError:
        return section("unknown", f"claude_mods.py gave no report (exit {completed.returncode})", drift=[])
    if "mods" not in report:
        causes = report.get("problems") or [report.get("refused") or report.get("error") or f"exit {completed.returncode}"]
        conflict = report.get("marketplace") == "conflict"
        text = "mods not checked: the agent-context marketplace points elsewhere" if conflict else "mods not checked"
        return section("warn" if conflict else "unknown", text, drift=[], problems=causes)
    if report.get("marketplace") == "planned":
        fix = f'python "{repository_root / MODS_SCRIPT}" --repository-root "{repository_root}" install'
        entry = {"id": "agent-context", "state": "marketplace not registered", "reason": None, "fixWith": fix}
        return section("warn", "the agent-context marketplace is not registered, so no mod is loaded", checkout=report.get("checkout"), drift=[entry])
    drift = [
        {
            "id": mod["id"],
            "state": MOD_DRIFT[mod["state"]],
            "reason": mod.get("reason"),
            "fixWith": mod.get("updateWith") or mod.get("disableWith") or f"claude plugin install {mod['id']} --scope user",
        }
        for mod in report["mods"]
        if mod["state"] in MOD_DRIFT
    ]
    current = sum(mod["state"] == "current" for mod in report["mods"])
    disabled = sum(mod["state"] == "disabled" for mod in report["mods"])
    unlisted = report.get("unlisted") or []
    text = f"mods loaded as published: {current}"
    text += "".join(f"; {label}: {count}" for label, count in (("not as published", len(drift)), ("disabled", disabled)) if count)
    text += f"; installed but no longer listed: {', '.join(unlisted)}" if unlisted else ""
    return section("warn" if drift else "ok", text, checkout=report.get("checkout"), drift=drift, unlisted=unlisted)


def shared_logs_root(repository_root: Path, logs_root: Path | None, offline: bool) -> Callable[[], Path | None]:
    """The logs root to hand the development-log checks, synchronized at most once for all of them.

    Without `--logs-root` or `AGENT_CONTEXT_LOGS`, online, the first caller synchronizes the evidence store
    and the others wait for that snapshot instead of synchronizing the same cache concurrently.
    """
    from evidence_store import LOGS_ROOT_VARIABLE, reader_root

    lock = threading.Lock()
    resolved: list[Path] = []

    def root() -> Path | None:
        if logs_root is not None or offline or os.environ.get(LOGS_ROOT_VARIABLE):
            return logs_root
        with lock:
            if not resolved:
                resolved.append(reader_root(repository_root, None).resolve())
        return resolved[0]

    return root


def check_delivery_scorecard(repository_root: Path, logs_root: Path | None, offline: bool, now: datetime) -> dict:
    """The last 30 days of `delivery_scorecard.py`: totals, the busiest skills and the latest releases."""
    import delivery_scorecard
    from evidence_store import LOGS_ROOT_VARIABLE, reader_root

    if offline and logs_root is None and not os.environ.get(LOGS_ROOT_VARIABLE):
        return section("unknown", "offline: pass --logs-root to read the delivery scorecard")
    root = reader_root(repository_root, logs_root).resolve()
    development = root / delivery_scorecard.DEVELOPMENT
    if not development.is_dir():
        return section("unknown", "development logs not found", problems=[f"not found under {root}"])
    since = (now - SCORECARD_WINDOW).date()
    tags = delivery_scorecard.release_tags(repository_root)
    report = delivery_scorecard.build(delivery_scorecard.load_runs(development, since, None, tags), tags, since, None)
    totals = report["totals"]

    def shown(value: object) -> str:
        return "n/a" if value is None else str(value)

    share = "n/a" if totals["partialShare"] is None else f"{round(totals['partialShare'] * 100)}%"
    return section(
        "ok",
        f"{totals['runs']} runs, {totals['deliveries']} deliveries in {SCORECARD_WINDOW.days} days, {share} partial; "
        f"{totals['withMetrics']} measured: {shown(totals['humanMessagesPerDelivery'])} human messages and "
        f"{shown(totals['reviewCyclesPerDelivery'])} review cycles per delivery",
        window=report["window"],
        totals=totals,
        bySkill=report["bySkill"][:5],
        byRelease=[group for group in report["byRelease"] if group["key"] != delivery_scorecard.UNKNOWN][-3:],
    )


def check_leases(state_root: Path | None = None) -> dict:
    """The live session leases of this machine, from `session_lease.py`; an unreadable lease is a warning."""
    import session_lease

    leases = session_lease.list_leases(root=state_root)
    unreadable = [lease for lease in leases if lease.get("state") == "unreadable"]
    live = [
        {key: lease.get(key) for key in ("kind", "name", "session", "note", "state", "acquiredAt", "expiresAt")}
        for lease in leases
        if lease.get("live")
    ]
    dead = len(leases) - len(live) - len(unreadable)
    summary = f"{len(live)} live session leases" + (f", {dead} dead" if dead else "") + (f", {len(unreadable)} unreadable" if unreadable else "")
    return section("warn" if unreadable else "ok", summary, leases=live, dead=dead, unreadable=[str(lease.get("error")) for lease in unreadable], problems=[lease.get("error") or "" for lease in unreadable])


def guarded(check: Callable[[], dict]) -> dict:
    """Run one check; any failure becomes an `unknown` section instead of stopping the report."""
    try:
        return check()
    except Exception as error:
        return section("unknown", f"check failed: {type(error).__name__}", problems=[error])


def collect(
    repository_root: Path,
    repository: str = DEFAULT_REPOSITORY,
    offline: bool = False,
    logs_root: Path | None = None,
    sync_report: Path = SYNC_REPORT,
    runner: Runner = run_command,
    api: GitHubApi | None = None,
    now: datetime | None = None,
    shell_guard_counts: Path = SHELL_GUARD_COUNTS,
    lease_state: Path | None = None,
) -> dict:
    now = now or datetime.now(timezone.utc)
    api = api or GitHubApi(repository)
    offline_section = section("unknown", "offline: GitHub not read")
    development_logs = shared_logs_root(repository_root, logs_root, offline)
    checks: dict[str, Callable[[], dict] | None] = {
        "skillSync": lambda: check_skill_sync(sync_report, now),
        "actions": None if offline else lambda: check_actions(api),
        "release": None if offline else lambda: check_release(api),
        "instructionBudget": lambda: check_budget(runner, repository_root),
        "gates": lambda: check_gates(runner, os.getpid()),
        "fullChecks": lambda: check_full_checks(runner, repository_root, now),
        "repositoryContexts": None if offline else lambda: check_repository_contexts(runner, repository_root),
        "followUps": lambda: check_follow_ups(repository_root, development_logs(), offline),
        "shellGuard": lambda: check_shell_guard(shell_guard_counts),
        "deliveryScorecard": lambda: check_delivery_scorecard(repository_root, development_logs(), offline, now),
        "mods": lambda: check_mods(runner, repository_root),
        "leases": lambda: check_leases(lease_state),
    }
    # The checks wait on processes and GitHub, not on each other: side by side, the report takes as long as its slowest check.
    with ThreadPoolExecutor(max_workers=len(checks)) as pool:
        futures = {key: pool.submit(guarded, check) for key, check in checks.items() if check is not None}
    sections = {key: futures[key].result() if key in futures else offline_section for key in checks}
    worst = max((item["status"] for item in sections.values()), key=SEVERITY.__getitem__)
    return {"schemaVersion": 1, "generatedAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "repository": repository, "status": worst, "sections": sections}


TITLES = {
    "skillSync": "Skill sync",
    "actions": "GitHub Actions",
    "release": "Release",
    "instructionBudget": "Instruction budget",
    "gates": "Running gates",
    "fullChecks": "Full checks",
    "repositoryContexts": "Repository contexts",
    "followUps": "Follow-ups",
    "shellGuard": "Shell guard",
    "deliveryScorecard": "Delivery scorecard",
    "mods": "Claude Code mods",
    "leases": "Session leases",
}


def render_text(report: dict) -> str:
    lines = [f"Agent Context health: {report['status']} ({report['repository']}, {report['generatedAt']})"]
    for key, item in report["sections"].items():
        lines.append(f"[{item['status']}] {TITLES.get(key, key)}: {item['summary']}")
        lines.extend(f"  - {problem}" for problem in item.get("problems") or [])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository-root", type=Path, default=SCRIPTS.parent, help="Agent Context checkout")
    parser.add_argument("--repository", default=DEFAULT_REPOSITORY, help="GitHub repository whose Actions and releases are read")
    parser.add_argument("--logs-root", type=Path, help="Directory holding logs/Development (default: $AGENT_CONTEXT_LOGS, else the evidence store)")
    parser.add_argument("--sync-report", type=Path, default=SYNC_REPORT, help="Skill-sync report to read")
    parser.add_argument("--shell-guard-counts", type=Path, default=SHELL_GUARD_COUNTS, help="Counts file the shell-guard mod mirrors")
    parser.add_argument("--offline", action="store_true", help="Read nothing over the network")
    parser.add_argument("--json", action="store_true", help="Print JSON instead of text")
    args = parser.parse_args(argv)
    report = collect(
        args.repository_root.resolve(), args.repository, args.offline, args.logs_root, args.sync_report, shell_guard_counts=args.shell_guard_counts
    )
    # ASCII escapes keep the JSON printable on a console code page that lacks a character.
    print(json.dumps(report, indent=2) if args.json else render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
