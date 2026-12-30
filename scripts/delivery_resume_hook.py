#!/usr/bin/env python3
"""Tell a resumed or compacted Claude session which delivery it must resume.

The managed Claude SessionStart hook passes its input here. For the `compact` and
`resume` sources, the session's own `branch` and `pr` leases, whose notes hold the
run ID of the `task-delivery-controller` delivery that took them, name the delivery
the session was running. With exactly one such running delivery, the hook adds a
context line telling the model to resume that exact run under section 8 of the
controller's delivery loop at once, without waiting for a user prompt; after an
automatic compaction the model continues the same turn, so the delivery resumes
with no continuation prompt. Several deliveries get a notice and no instruction, and so does a
delivery whose branch or pull request the shared delegation reservation holds for another run or
owner session, for its own still unclaimed delegated job, or unreadably (the target gate of section 12).
The hook only reads: it takes no lease and changes no reservation.
Any other source, no matching lease, a terminal plan or an error outside that reservation check
prints nothing: the hook never fails the session.

Usage:
  python scripts/delivery_resume_hook.py < <SessionStart hook input JSON>
  python scripts/delivery_resume_hook.py --input <file> [--logs-root <evidence clone>] [--lease-root <state dir>]

Exit status: always 0. Stdout holds the context line, or nothing.
"""

from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

RESUME_SOURCES = ("compact", "resume")
LEASE_KINDS = ("branch", "pr")
RUN_ID = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[a-z0-9]+(?:-[a-z0-9]+)*$")
STATE_LINE = re.compile(r"^- (Session status|Current stage|Waiting for): `([^`]*)`\s*$", re.MULTILINE)
PLAN_GLOBS = ("logs/Development/*/*/plans/{run}/delivery-plan.md", "logs/Development/*/*/*/plans/{run}/delivery-plan.md")
LOGS_VARIABLE = "AGENT_CONTEXT_LOGS"
SCRIPTS = Path(__file__).resolve().parent


@functools.lru_cache(maxsize=None)
def _sibling(name: str):
    # The sibling's own imports resolve from the scripts directory, also when this
    # module is loaded by path from the Python SessionStart entry.
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, module)
    spec.loader.exec_module(module)
    return module


def _session_lease():
    return _sibling("session_lease")


def default_logs_root() -> Path:
    configured = os.environ.get(LOGS_VARIABLE)
    return Path(configured) if configured else SCRIPTS.parent.parent / "agent-context-logs"


def lease_run(session: str, lease: dict) -> str | None:
    """The run ID that one of this session's unexpired branch or pull-request leases names, else None."""
    note = str(lease.get("note") or "").strip()
    if (
        lease.get("kind") in LEASE_KINDS
        and str(lease.get("session") or "").lower() == session.lower()
        and lease.get("state") != "expired"
        and RUN_ID.fullmatch(note)
    ):
        return note
    return None


def session_runs(session: str, leases: list[dict]) -> list[str]:
    """The run IDs that this session's unexpired branch and pull-request leases name, in order."""
    runs: list[str] = []
    for lease in leases:
        run = lease_run(session, lease)
        if run and run not in runs:
            runs.append(run)
    return runs


def reservation_block(session: str, run: str, leases: list[dict], lease_root: Path | None) -> str | None:
    """Why the shared reservation forbids resuming `run` here, or None when it does not.

    Each target that the run's leases name goes through `session_lease.reservation_refusal`: only the
    reserving run's owner session passes, and an unreadable reservation refuses. The owner controller
    of a job that no worker has claimed yet is refused too, as it must report the job, not compete.
    """
    try:
        module = _session_lease()
        for lease in leases:
            if lease_run(session, lease) != run:
                continue
            kind, name = str(lease["kind"]), str(lease.get("name") or "")
            refusal = module.reservation_refusal(kind, name, session, run, lease_root)
            if refusal:
                held = refusal.get("reservation") or {}
                if held:
                    return f"a delegated delivery reserves {name} (run {held.get('runId')}, state {held.get('state')})"
                return f"the shared reservation of {name} cannot be read"
            own = _sibling("delegation_guard").check_entry([f"{kind}:{name}"], run_id=run, session=session, root=lease_root)
            held = own.get("reservation") or {}
            if own["status"] == "own" and held.get("ownerKind") == "controller" and held.get("state") in ("reserved", "accepted"):
                return f"its own delegated job for {name} is {held['state']}, not claimed by a worker"
            if own["status"] not in ("own", "free"):
                return f"the shared reservation of {name} changed while it was checked"
    except Exception as error:  # noqa: BLE001 - an unknown reservation never proves absence
        return f"the shared reservation cannot be checked ({type(error).__name__})"
    return None


def find_plan(run: str, logs_root: Path) -> Path | None:
    for pattern in PLAN_GLOBS:
        matches = sorted(logs_root.glob(pattern.format(run=run)))
        if matches:
            return matches[0]
    return None


def plan_state(plan: Path) -> dict[str, str]:
    return dict(STATE_LINE.findall(plan.read_text(encoding="utf-8")))


def resume_context(hook_input: dict, leases: list[dict], logs_root: Path, lease_root: Path | None = None) -> str | None:
    """The context line for this SessionStart input, or None when it must add nothing."""
    session = hook_input.get("session_id")
    if hook_input.get("source") not in RESUME_SOURCES or not isinstance(session, str) or not session:
        return None
    candidates = []
    blocked = []
    for run in session_runs(session, leases):
        plan = find_plan(run, logs_root)
        state = plan_state(plan) if plan else {}
        if state.get("Session status", "RUNNING") != "RUNNING":
            continue
        logical = plan.relative_to(logs_root).as_posix() if plan else None
        candidates.append((run, logical, state))
        reason = reservation_block(session, run, leases, lease_root)
        if reason:
            blocked.append(f"{run}: {reason}")
    if not candidates:
        return None
    if blocked:
        several = f"this session's leases name several running deliveries ({', '.join(run for run, _, _ in candidates)}); " if len(candidates) > 1 else ""
        notice = (
            f"Delivery resume: {several}{'; '.join(blocked)}. Do not resume automatically: apply the target gate of "
            "section 12 of the delivery loop (`delegation_guard.py decide`) and follow the action it returns; run no stage before that."
        )
        if several:
            notice += " With several deliveries, ask which one to continue before following any action."
        return notice
    if len(candidates) > 1:
        runs = ", ".join(run for run, _, _ in candidates)
        return (
            f"Delivery resume: this session's leases name several running deliveries ({runs}). "
            "Do not resume any of them automatically; report them and ask which one to continue."
        )
    run, logical, state = candidates[0]
    where = f"plan {logical}" if logical else "plan not found in the local evidence clone; locate it by run ID"
    stage = state.get("Current stage", "unknown")
    waiting = state.get("Waiting for", "unknown")
    return (
        f"Delivery resume after {hook_input['source']}: this session runs task-delivery-controller delivery {run} "
        f"({where}; current stage {stage}; waiting for {waiting}). Invoke task-delivery-controller now with that run ID "
        "and resume it under section 8 of its delivery loop from the published plan and latest phase handoff, before any "
        "other work and without waiting for a user prompt."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", type=Path, help="Hook input JSON file; stdin by default")
    parser.add_argument("--logs-root", type=Path, help="Evidence clone; AGENT_CONTEXT_LOGS or the sibling agent-context-logs by default")
    parser.add_argument("--lease-root", type=Path, help="Machine state directory of the leases; machine_lock's by default")
    try:
        arguments = parser.parse_args(argv)
        raw = arguments.input.read_text(encoding="utf-8") if arguments.input else sys.stdin.read()
        hook_input = json.loads(raw) if raw.strip() else {}
        if not isinstance(hook_input, dict) or hook_input.get("source") not in RESUME_SOURCES:
            return 0
        leases = _session_lease().list_leases(root=arguments.lease_root)
        context = resume_context(hook_input, leases, arguments.logs_root or default_logs_root(), arguments.lease_root)
        if context:
            # The PowerShell caller decodes UTF-8; the Windows default code page lacks characters a plan can hold.
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(encoding="utf-8")
            sys.stdout.write(context + "\n")
            sys.stdout.flush()
    except (Exception, SystemExit):  # noqa: BLE001
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
