#!/usr/bin/env python3
"""One read-only view of the task-delivery-controller deliveries of this machine.

A delivery is found from the `branch` and `pr` session leases whose note is its
run ID (taken at intake step 10), and from the delivery plans of the evidence
clone whose run ID is at most `--since-days` old: leases are released at a
terminal status, so a finished delivery only shows through its plan. The plan's
`Session status` and `Waiting for`, and the liveness of the lease holder, give
its state:

- `needs-user`: `NEEDS_HUMAN_DECISION`, or `RUNNING` waiting for a user decision or
  answer or for an external review session (a brief the user runs elsewhere);
- `blocked`: `FAILED`, or a plan without a readable status;
- `working`: `RUNNING`, otherwise held by a live session;
- `resumable`: `RUNNING` with no live holder, waiting for nothing or for a new session from a handoff;
- `waiting`: `RUNNING` with no live holder, waiting for another dependency;
- `done`: `SUCCESS` or `CANCELLED`.

`slots` gives the concurrency limit, the smallest of the machine cap (logical
CPUs and memory per session), the weekly-quota batch (about 5 sessions, fewer as
the remaining weekly quota nears its reserve) and `--max-sessions`, and the free
slots: that limit minus every distinct live session holding a `branch` or `pr`
lease, whether or not its lease note is a run ID yet, and at most the sessions
the available memory still fits. The weekly used share comes from
`--weekly-used`, else `AGENT_CONTEXT_WEEKLY_USED`, else the value that the
opt-in status line recorder `weekly_quota.py record` saved on this machine
within the last hour (Claude Code passes `rate_limits.seven_day.used_percentage`
only to a status line). With none of them, or a missing, malformed or stale
recorded value, it is unknown: the batch keeps its full size and the report
says why. The free slots are also at most the worktree places left under the
cap of `docker_workspace_select.py` (default 4, agent-context 6, or
`--max-worktrees`), counted by its shared helpers in the repository of
`--checkout` (the Agent Context checkout of this script by default; pass the
target repository's checkout for its deliveries, and only that clone's
worktrees count). A worktree a running session of `--sessions` (a Claude desktop
`list_sessions` result) works in takes no place; without it every worktree
the cap counts takes one (an app-managed worktree not named for a task never
does), so the count is conservative and a free worktree the selector would
reuse still takes a place. A checkout whose worktrees cannot be listed
leaves the worktree places unknown and unbounded, and the report says why.

`resume <run ID>` prints the brief a new session resumes from: plan, stage,
phase, waiting state and latest phase handoff. It refuses while a live session
holds the run's lease or once the plan is terminal. Nothing here writes a lease,
plan or file, or starts or stops a session.

Usage:
  python scripts/delivery_sessions.py list [--json] [--since-days N] [--fetch] [--ref REF] [--logs-root DIR] [--lease-root DIR]
  python scripts/delivery_sessions.py slots [--weekly-used PCT] [--max-sessions N] [--json] [...]
  python scripts/delivery_sessions.py resume <run ID> [--json] [...]

Plans are read from the evidence clone's working tree. `--ref <ref>` reads them
from that ref instead, and `--fetch` fetches the clone's `origin` first and reads
`origin/main` unless `--ref` names another: plans other sessions published are
then seen without changing the clone's working tree or branch.

Exit status: 0 done (`slots`: a slot is free; `resume`: the run can resume);
1 refused (`slots`: no slot free; `resume`: live holder or terminal plan);
2 invalid input or unknown run.
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import json
import math
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import delivery_resume_hook  # noqa: E402
import docker_workspace_select  # noqa: E402
import session_lease  # noqa: E402
import validate_plan  # noqa: E402
import weekly_quota  # noqa: E402

RUN_ID = delivery_resume_hook.RUN_ID
LEASE_KINDS = delivery_resume_hook.LEASE_KINDS
PLAN_PATTERNS = tuple(f"logs/Development/{'*/' * depth}plans/*/delivery-plan.md" for depth in (1, 2, 3))
PLAN_PATH = re.compile(r"^logs/Development/(?:[^/]+/){1,3}plans/([^/]+)/delivery-plan\.md$")
FIELD_LINE = re.compile(
    r"^- (Repository|Target|Session status|Current stage|Waiting for|Pull request): `([^`]*)`", re.MULTILINE
)
LEDGER_ROW = re.compile(r"^\|\s*\d+\s*\|\s*([a-z-]+)\s*\|", re.MULTILINE)
PHASES = ("plan", "implement", "test", "review")
RESUME_WAIT = re.compile(r"new session from handoff (plan|implement|test|review)\b")
STAGE_PHASE = {
    "intake": "plan", "plan": "plan",
    "implement": "implement", "correct": "implement", "regression": "implement",
    "test-plan": "test", "test-author": "test", "test": "test",
    "publish": "review", "review-plan": "review", "review": "review", "checks": "review",
    "evidence": "review", "ready": "review", "close": "review", "recover": "recovery",
}
STATES = ("needs-user", "blocked", "resumable", "working", "waiting", "done")
STATE_TITLES = {
    "needs-user": "Needs you", "blocked": "Blocked", "resumable": "Stopped, resumable",
    "working": "Working", "waiting": "Waiting", "done": "Done",
}
LIVE_HOLDER = ("process-running", "session-open")
TERMINAL_STATUSES = tuple(status for status in validate_plan.SESSION_STATUSES if status != "RUNNING")
DEFAULT_SINCE_DAYS = 3
MAX_SINCE_DAYS = 3650
BATCH_SIZE = 5
QUOTA_RESERVE = 10.0
QUOTA_FULL_BATCH = 50.0
GIB_PER_SESSION = 4.0
CPUS_PER_SESSION = 2
WEEKLY_USED_VARIABLE = "AGENT_CONTEXT_WEEKLY_USED"
MAX_SESSIONS_VARIABLE = "AGENT_CONTEXT_MAX_SESSIONS"


class SessionsError(Exception):
    """Invalid input or an unreadable source."""


@dataclass
class Delivery:
    run: str
    state: str
    status: str
    stage: str
    phase: str
    waiting: str
    repository: str = "unknown"
    target: str = "unknown"
    pullRequest: str = "none"
    plan: str | None = None
    holder: str | None = None
    holderState: str = "none"
    leases: list[str] = field(default_factory=list)
    handoffs: list[str] = field(default_factory=list)
    latestHandoff: str | None = None


class PlanSource:
    """Delivery plans of the evidence clone, from its working tree or from one Git ref."""

    def __init__(self, logs_root: Path, ref: str | None = None):
        self.root = logs_root
        self.ref = ref
        self._paths: list[str] | None = None
        self._known: set[str] = set()

    def _git(self, *arguments: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(self.root), *arguments], capture_output=True, text=True, encoding="utf-8", check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        if result.returncode != 0:
            raise SessionsError(f"git {' '.join(arguments[:2])} failed in {self.root}: {result.stderr.strip()}")
        return result.stdout

    def fetch(self) -> None:
        """Update the clone's remote-tracking refs from `origin`; its working tree and branch stay as they are."""
        self._git("fetch", "--quiet", "origin")
        self._paths = None

    def paths(self) -> list[str]:
        """Logical paths of every delivery plan and phase handoff."""
        if self._paths is None:
            if self.ref:
                listed = self._git("ls-tree", "-r", "--name-only", self.ref, "--", "logs/Development").splitlines()
                self._paths = sorted(path for path in listed if "/plans/" in path)
            else:
                found = set()
                for pattern in PLAN_PATTERNS:
                    for plan in self.root.glob(pattern):
                        for item in plan.parent.glob("*.md"):
                            found.add(item.relative_to(self.root).as_posix())
                self._paths = sorted(found)
            self._known = set(self._paths)
        return self._paths

    def exists(self, path: str) -> bool:
        self.paths()
        return path in self._known

    def plans(self) -> dict[str, str]:
        """Run ID to logical plan path."""
        plans = {}
        for path in self.paths():
            match = PLAN_PATH.match(path)
            if match and RUN_ID.fullmatch(match.group(1)):
                plans.setdefault(match.group(1), path)
        return plans

    def read(self, path: str) -> str:
        if self.ref:
            return self._git("show", f"{self.ref}:{path}")
        return (self.root / path).read_text(encoding="utf-8")


def default_logs_root() -> Path:
    """The evidence clone: `AGENT_CONTEXT_LOGS`, else the sibling of this checkout, else of a worktree's main checkout."""
    configured = delivery_resume_hook.default_logs_root()
    if os.environ.get(delivery_resume_hook.LOGS_VARIABLE) or configured.is_dir():
        return configured
    result = subprocess.run(
        ["git", "-C", str(SCRIPTS), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    common = result.stdout.strip() if result.returncode == 0 else ""
    if common and (Path(common).parent.parent / "agent-context-logs").is_dir():
        return Path(common).parent.parent / "agent-context-logs"
    return configured


def run_started(run: str) -> dt.datetime:
    return dt.datetime.strptime(run[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)


def classify(status: str, waiting: str, holder_live: bool) -> str:
    """The delivery state from the plan's status and waiting value and the holder's liveness.

    A user decision or answer, and an external review session (the controller hands the user a
    brief to run elsewhere and waits for its result), need the user whether or not a session
    still holds the lease. A live holder otherwise means the delivery is being worked, also while
    a freshly resumed session has not yet cleared `new session from handoff`. A status outside
    the controller's five, such as a plan without a readable state, is blocked.
    """
    waiting_lower = waiting.strip().lower()
    if status == "NEEDS_HUMAN_DECISION":
        return "needs-user"
    if status in ("SUCCESS", "CANCELLED"):
        return "done"
    if status != "RUNNING":
        return "blocked"
    if "user" in waiting_lower or waiting_lower.startswith("external review"):
        return "needs-user"
    if holder_live:
        return "working"
    if waiting_lower.startswith("new session") or waiting_lower in ("", "nothing", "unknown"):
        return "resumable"
    return "waiting"


def _started_within(run: str, oldest: dt.datetime) -> bool:
    try:
        return run_started(run) >= oldest
    except ValueError:
        return False


def _latest_handoff(handoffs: dict[str, str], ledger_stages: list[str], waiting: str) -> str | None:
    """The handoff a new session resumes from.

    `Waiting for: new session from handoff <phase>` names it. Otherwise it is the handoff of the
    phase of the last ledger row that has one, else the latest phase's handoff present: an
    approximation, since a correction cycle maps back to an earlier phase than a newer handoff.
    """
    named = RESUME_WAIT.match(waiting.strip().lower())
    if named and named.group(1) in handoffs:
        return handoffs[named.group(1)]
    for stage in reversed(ledger_stages):
        phase = STAGE_PHASE.get(stage)
        if phase in handoffs:
            return handoffs[phase]
    for phase in reversed(PHASES):
        if phase in handoffs:
            return handoffs[phase]
    return None


def describe(run: str, plan_path: str | None, source: PlanSource, run_leases: list[dict]) -> Delivery:
    """One delivery from its plan and leases.

    Without a plan (a lease whose plan the clone lacks), the status counts as `RUNNING` and the
    waiting value as `unknown`, so the holder's liveness decides. A plan that cannot be read or
    decoded gets the status `unreadable`, which `classify` reports as blocked, instead of failing
    the whole report.
    """
    fields: dict[str, str] = {}
    ledger: list[str] = []
    handoffs: dict[str, str] = {}
    if plan_path:
        try:
            text = source.read(plan_path)
        except (OSError, UnicodeDecodeError, SessionsError):
            text = "- Session status: `unreadable`\n"
        fields = dict(FIELD_LINE.findall(text))
        ledger = LEDGER_ROW.findall(text)
        directory = plan_path.rsplit("/", 1)[0]
        for phase in PHASES:
            candidate = f"{directory}/handoff-{phase}.md"
            if source.exists(candidate):
                handoffs[phase] = candidate
    live = [lease for lease in run_leases if lease.get("state") in LIVE_HOLDER]
    shown = live[0] if live else (run_leases[0] if run_leases else None)
    stage = fields.get("Current stage", "unknown")
    status = fields.get("Session status", "RUNNING" if plan_path is None else "unknown")
    waiting = fields.get("Waiting for", "unknown" if plan_path is None else "nothing")
    return Delivery(
        run=run,
        state=classify(status, waiting, bool(live)),
        status=status,
        stage=stage,
        phase=STAGE_PHASE.get(stage, "unknown"),
        waiting=waiting,
        repository=fields.get("Repository", "unknown"),
        target=fields.get("Target", "unknown"),
        pullRequest=fields.get("Pull request", "none"),
        plan=plan_path,
        holder=str(shown.get("session")) if shown else None,
        holderState=str(shown.get("state")) if shown else "none",
        leases=sorted(f"{lease.get('kind')}:{lease.get('name')}" for lease in run_leases),
        handoffs=[handoffs[phase] for phase in PHASES if phase in handoffs],
        latestHandoff=_latest_handoff(handoffs, ledger, waiting),
    )


def run_leases(leases: list[dict]) -> dict[str, list[dict]]:
    """Unexpired branch and pull-request leases grouped by the run ID of their note."""
    grouped: dict[str, list[dict]] = {}
    for lease in leases:
        note = str(lease.get("note") or "").strip()
        if lease.get("kind") in LEASE_KINDS and lease.get("state") != "expired" and RUN_ID.fullmatch(note):
            grouped.setdefault(note, []).append(lease)
    return grouped


def collect(source: PlanSource, leases: list[dict], since_days: float, now: dt.datetime | None = None) -> list[Delivery]:
    """Every delivery a lease names, plus those whose plan started within `since_days`."""
    if not 0 <= since_days <= MAX_SINCE_DAYS:
        raise SessionsError(f"--since-days must be a number of days between 0 and {MAX_SINCE_DAYS}")
    now = now or dt.datetime.now(dt.timezone.utc)
    oldest = now - dt.timedelta(days=since_days)
    plans = source.plans()
    grouped = run_leases(leases)
    runs = set(grouped) | {run for run in plans if _started_within(run, oldest)}
    deliveries = [describe(run, plans.get(run), source, grouped.get(run, [])) for run in runs]
    return sorted(deliveries, key=lambda item: (STATES.index(item.state), item.run))


def _session_label(session: str | None) -> str:
    return session[:8] if session else "none"


def render_text(deliveries: list[Delivery]) -> str:
    if not deliveries:
        return "No delivery session found."
    lines = []
    for state in STATES:
        group = [item for item in deliveries if item.state == state]
        if not group:
            continue
        lines.append(f"{STATE_TITLES[state]} ({len(group)})")
        for item in group:
            pull = f" PR {item.pullRequest}" if item.pullRequest not in ("none", "") else ""
            lines.append(
                f"  {item.run}  {item.repository}{pull}  stage {item.stage} ({item.phase})  {item.status}"
                f"  waiting for {item.waiting}  holder {_session_label(item.holder)} [{item.holderState}]"
            )
            if item.plan is None:
                lines.append("    plan not found in the evidence clone; rerun with --fetch")
            elif state not in ("working", "done"):
                lines.append(f"    plan {item.plan}")
                if item.latestHandoff:
                    lines.append(f"    latest handoff {item.latestHandoff}")
    return "\n".join(lines)


def memory_gib() -> tuple[float | None, float | None]:
    """(total, available) physical memory in GiB, None when unknown."""
    gib = float(1 << 30)
    if os.name == "nt":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                ("total", ctypes.c_ulonglong), ("available", ctypes.c_ulonglong),
                ("totalPage", ctypes.c_ulonglong), ("availablePage", ctypes.c_ulonglong),
                ("totalVirtual", ctypes.c_ulonglong), ("availableVirtual", ctypes.c_ulonglong),
                ("availableExtended", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(MemoryStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.total / gib, status.available / gib
        return None, None
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        values = {}
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            name, _, rest = line.partition(":")
            if rest.strip().endswith("kB"):
                values[name] = int(rest.split()[0]) * 1024 / gib
        return values.get("MemTotal"), values.get("MemAvailable")
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / gib, None
    except (AttributeError, OSError, ValueError):
        return None, None


def quota_batch(weekly_used: float | None, batch_size: int = BATCH_SIZE) -> int:
    """Sessions to run at once for the used share of the weekly quota: full at 50% left or more, none at the 10% reserve."""
    if weekly_used is None:
        return batch_size
    if not 0 <= weekly_used <= 100:
        raise SessionsError("--weekly-used must be a percentage between 0 and 100")
    remaining = 100.0 - weekly_used
    if remaining <= QUOTA_RESERVE:
        return 0
    share = (remaining - QUOTA_RESERVE) / (QUOTA_FULL_BATCH - QUOTA_RESERVE)
    return min(batch_size, math.ceil(batch_size * share))


def capacity(
    deliveries: list[Delivery],
    *,
    leases: list[dict] = (),
    weekly_used: float | None,
    max_sessions: int | None,
    cpus: int | None,
    memory: tuple[float | None, float | None],
    weekly_source: str | None = None,
    weekly_recorded_at: str | None = None,
    weekly_unknown: str | None = None,
    worktrees: dict | None = None,
) -> dict:
    """Concurrency limit and free slots for new delivery sessions.

    Every live session holding a branch or pull-request lease takes a slot, including one whose
    lease note is not yet a run ID (a pull-request lease the target router took before intake).
    `weekly_source` names where `weekly_used` came from (`flag`, `environment` or `recorded`, with
    `weekly_recorded_at`); `weekly_unknown` says why an unknown value is unknown.
    """
    if max_sessions is not None and max_sessions < 0:
        raise SessionsError("--max-sessions must not be negative")
    total, available = memory
    machine = []
    if cpus:
        machine.append(max(1, cpus // CPUS_PER_SESSION))
    if total:
        machine.append(max(1, int(total // GIB_PER_SESSION)))
    machine_cap = min(machine) if machine else None
    batch = quota_batch(weekly_used)
    bounds = [value for value in (machine_cap, batch, max_sessions) if value is not None]
    limit = min(bounds)
    held = [item for item in deliveries if item.holderState in LIVE_HOLDER and item.state != "done"]
    active = sorted(item.run for item in held)
    sessions = {str(lease.get("session")).lower() for lease in leases
                if lease.get("kind") in LEASE_KINDS and lease.get("state") in LIVE_HOLDER}
    sessions |= {(item.holder or f"run:{item.run}").lower() for item in held}
    free = max(0, limit - len(sessions))
    memory_slots = None
    if available is not None:
        memory_slots = int(available // GIB_PER_SESSION)
        free = min(free, memory_slots)
    reasons = []
    if worktrees is not None:
        if worktrees.get("room") is None:
            reasons.append(f"worktree places unknown ({worktrees.get('error')})")
        else:
            free = min(free, worktrees["room"])
            if worktrees["room"] == 0:
                reasons.append(
                    f"worktree cap reached in {worktrees['repository']}: a new session can only reuse an existing checkout or worktree, so run the cleanup skill to make room"
                    + ("" if worktrees.get("sessionsKnown", True) else "; pass --sessions so worktrees of running sessions take no place")
                )
    if weekly_used is None:
        reasons.append(
            "weekly quota unknown" + (f" ({weekly_unknown})" if weekly_unknown else "")
            + f": pass --weekly-used or {WEEKLY_USED_VARIABLE}, or record a recent value with the status line recorder scripts/weekly_quota.py"
        )
    if machine_cap is None:
        reasons.append("machine size unknown")
    return {
        "limit": limit,
        "active": len(sessions),
        "activeRuns": active,
        "free": free,
        "machineCap": machine_cap,
        "quotaBatch": batch,
        "weeklyUsed": weekly_used,
        "weeklySource": weekly_source if weekly_used is not None else None,
        "weeklyRecordedAt": weekly_recorded_at if weekly_used is not None else None,
        "maxSessions": max_sessions,
        "cpus": cpus,
        "memoryTotalGiB": round(total, 1) if total else None,
        "memoryAvailableGiB": round(available, 1) if available is not None else None,
        "memorySlots": memory_slots,
        "worktrees": worktrees,
        "notes": reasons,
    }


def render_capacity(report: dict) -> str:
    lines = [
        f"Free slots: {report['free']} (limit {report['limit']}, active {report['active']})",
        f"  machine cap {report['machineCap']} ({report['cpus']} CPUs, {report['memoryTotalGiB']} GiB;"
        f" {report['memoryAvailableGiB']} GiB available = {report['memorySlots']} sessions)",
        f"  quota batch {report['quotaBatch']} (weekly used "
        + (f"{report['weeklyUsed']:g}%" if report["weeklyUsed"] is not None else "unknown")
        + (f", recorded {report['weeklyRecordedAt']})" if report.get("weeklyRecordedAt") else ")")
        + (f", max sessions {report['maxSessions']}" if report["maxSessions"] is not None else ""),
    ]
    places = report.get("worktrees")
    if places and places.get("room") is not None:
        lines.append(f"  worktree places {places['room']} ({places['counted']} of the cap of {places['cap']} used in {places['repository']})")
    lines += [f"  note: {note}" for note in report["notes"]]
    if report["activeRuns"]:
        lines.append("  active: " + ", ".join(report["activeRuns"]))
    return "\n".join(lines)


def resume_brief(run: str, source: PlanSource, leases: list[dict]) -> tuple[int, dict]:
    """(exit status, brief) for resuming one delivery in a new session."""
    if not RUN_ID.fullmatch(run):
        raise SessionsError(f"invalid run ID {run!r}")
    plan = source.plans().get(run)
    if plan is None:
        raise SessionsError(f"no delivery plan for {run} in {source.root}{' at ' + source.ref if source.ref else ''}")
    delivery = describe(run, plan, source, run_leases(leases).get(run, []))
    brief = asdict(delivery)
    if delivery.status in TERMINAL_STATUSES:
        brief["refused"] = f"the plan is terminal ({delivery.status}); further work is a new delivery naming this run ID"
        return 1, brief
    if delivery.status != "RUNNING":
        brief["refused"] = f"the plan has no readable Session status ({delivery.status}); repair or recover it first"
        return 1, brief
    if delivery.holderState in LIVE_HOLDER:
        brief["refused"] = f"live session {delivery.holder} holds its lease ({delivery.holderState}); resume there"
        return 1, brief
    brief["next"] = (
        f"In a new session on {delivery.repository}, invoke task-delivery-controller with run ID {run} "
        f"(plan {plan}); it resumes under section 8 of its delivery loop from the plan and latest handoff."
    )
    return 0, brief


def render_brief(brief: dict) -> str:
    lines = [
        f"Delivery {brief['run']}: {brief['status']}, state {brief['state']}",
        f"  repository {brief['repository']}, target {brief['target']}, pull request {brief['pullRequest']}",
        f"  stage {brief['stage']} ({brief['phase']}), waiting for {brief['waiting']}",
        f"  plan {brief['plan']}",
        f"  latest handoff {brief['latestHandoff'] or 'none'}",
        f"  holder {_session_label(brief['holder'])} [{brief['holderState']}]",
    ]
    if brief.get("refused"):
        lines.append(f"Refused: {brief['refused']}")
    if brief.get("next"):
        lines.append(f"Next: {brief['next']}")
    return "\n".join(lines)


def _number(value: str | None, kind, name: str):
    if value in (None, ""):
        return None
    try:
        return kind(value)
    except ValueError as error:
        raise SessionsError(f"{name} must be a number") from error


def worktree_places(checkout: Path, max_worktrees: int | None = None, worktree_root: Path | None = None,
                    sessions: list[dict] | None = None) -> dict:
    """The worktree places left under the cap of `docker_workspace_select.py` in the repository of `checkout`.

    A worktree one of `sessions` (running sessions from `load_running_sessions`) works in takes no
    place, as in `docker_workspace_select.py`; without them every worktree the cap counts takes one.
    """
    if max_worktrees is not None and max_worktrees < 0:
        raise SessionsError("--max-worktrees must not be negative")
    try:
        rows = docker_workspace_select.list_worktrees(checkout)
        repository = docker_workspace_select.repository_name([checkout]) if rows else None
    except docker_workspace_select.SelectionError as error:
        return {"checkout": str(checkout), "room": None, "error": str(error)}
    if not rows:
        return {"checkout": str(checkout), "room": None, "error": f"no Git checkout at {checkout}"}
    docker_workspace_select.mark_held(rows, sessions)
    cap = docker_workspace_select.worktree_cap(repository, max_worktrees)
    counted = docker_workspace_select.capped_worktrees(rows, repository, worktree_root)
    return {"checkout": str(checkout), "repository": repository, "cap": cap, "counted": counted, "room": max(0, cap - counted),
            "sessionsKnown": sessions is not None}


def _running_sessions(path: str | None, own: list[str]) -> list[dict] | None:
    try:
        return docker_workspace_select.load_running_sessions(path, set(own))
    except docker_workspace_select.SelectionError as error:
        raise SessionsError(str(error)) from error


def weekly_usage(flag: str | None, state_root: Path | None, now: dt.datetime | None = None) -> dict:
    """The weekly used share and its source: the flag, else the variable, else a recent recorded value.

    An invalid flag or variable is an input error; a recorded value that cannot be used only leaves
    the share unknown, with the reason in `weekly_unknown`.
    """
    for source, value in (("flag", flag), ("environment", os.environ.get(WEEKLY_USED_VARIABLE))):
        if value not in (None, ""):
            return {"weekly_used": _number(value, float, "--weekly-used"), "weekly_source": source}
    used, recorded_at, unknown = weekly_quota.read_recent(state_root, now)
    if used is None:
        return {"weekly_used": None, "weekly_unknown": unknown}
    return {"weekly_used": used, "weekly_source": "recorded", "weekly_recorded_at": recorded_at}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--logs-root", type=Path, help="Evidence clone; AGENT_CONTEXT_LOGS or the sibling agent-context-logs by default")
    common.add_argument("--ref", help="Read plans from this ref of the evidence clone, e.g. origin/main")
    common.add_argument("--fetch", action="store_true", help="Fetch the evidence clone's origin first and read origin/main unless --ref names another ref")
    common.add_argument("--lease-root", type=Path, help="Machine state directory of the leases and the recorded weekly quota")
    common.add_argument("--since-days", type=float, default=DEFAULT_SINCE_DAYS, help="Also list plans started this many days ago or later")
    common.add_argument("--json", action="store_true", help="Print JSON")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", parents=[common], help="List the deliveries by state")
    slots = commands.add_parser("slots", parents=[common], help="Concurrency limit and free slots")
    slots.add_argument("--weekly-used", help=f"Used share of the weekly quota in percent; {WEEKLY_USED_VARIABLE}, then a value weekly_quota.py recorded within the hour, by default")
    slots.add_argument("--max-sessions", help=f"Upper bound on concurrent deliveries; {MAX_SESSIONS_VARIABLE} by default")
    slots.add_argument("--checkout", type=Path, default=SCRIPTS.parent, help="Checkout whose repository's worktree cap bounds the free slots (default: this Agent Context checkout)")
    slots.add_argument("--max-worktrees", type=int, help="Worktree cap (default: docker_workspace_select.py's, 4, agent-context 6)")
    slots.add_argument("--worktree-root", type=Path, help="Folder of the app's worktree location setting (default %%USERPROFILE%%\\worktrees)")
    slots.add_argument("--sessions", help="Claude desktop list_sessions result (JSON): worktrees its running sessions work in take no place under the cap")
    slots.add_argument("--own-session", action="append", default=[], help="Session id of the caller's own family, never counted as running (repeatable)")
    resume = commands.add_parser("resume", parents=[common], help="Resume brief of one delivery")
    resume.add_argument("run", help="Run ID")
    arguments = parser.parse_args(argv)
    try:
        source = PlanSource(arguments.logs_root or default_logs_root(), arguments.ref or ("origin/main" if arguments.fetch else None))
        if not source.root.is_dir():
            raise SessionsError(f"evidence clone not found: {source.root}; pass --logs-root or set {delivery_resume_hook.LOGS_VARIABLE}")
        if arguments.fetch:
            source.fetch()
        leases = session_lease.list_leases(root=arguments.lease_root)
        if arguments.command == "resume":
            code, brief = resume_brief(arguments.run, source, leases)
            print(json.dumps(brief, indent=2) if arguments.json else render_brief(brief))
            return code
        deliveries = collect(source, leases, arguments.since_days)
        if arguments.command == "list":
            if arguments.json:
                counts = {state: sum(item.state == state for item in deliveries) for state in STATES}
                print(json.dumps({"deliveries": [asdict(item) for item in deliveries], "counts": counts}, indent=2))
            else:
                print(render_text(deliveries))
            return 0
        report = capacity(
            deliveries,
            leases=leases,
            **weekly_usage(arguments.weekly_used, arguments.lease_root),
            max_sessions=_number(arguments.max_sessions or os.environ.get(MAX_SESSIONS_VARIABLE), int, "--max-sessions"),
            cpus=os.cpu_count(),
            memory=memory_gib(),
            worktrees=worktree_places(arguments.checkout, arguments.max_worktrees, arguments.worktree_root,
                                      _running_sessions(arguments.sessions, arguments.own_session)),
        )
        print(json.dumps(report, indent=2) if arguments.json else render_capacity(report))
        return 0 if report["free"] > 0 else 1
    except (SessionsError, session_lease.LeaseError, OSError, ValueError) as error:
        print(json.dumps({"status": "error", "error": str(error)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
