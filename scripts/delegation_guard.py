#!/usr/bin/env python3
"""Shared target reservation, launch receipts and recovery decision for delegated deliveries.

`task-delivery-controller` may hand a long delivery to a one-shot worker (section 12
of its `delivery-loop.md`). Between the controller's lease release and the worker's
lease acquisition no ordinary lease protects the target, so a reservation does.
It is one JSON file per alias (pull request, branch, issue, Jira key) under
`<machine state>/delegation/reservations/`, found without the run ID, never expiring,
and removed only by `cleanup` after the terminal plan and the fencing of the job are
established. Every entry path honors it: `session_lease.py` (leases and the pre-push
gate), `route_target.py` (CLI and the Claude `target-router` hook) and
`dev_run.py new`. A missing or unreadable reservation store never proves absence of a
reservation in an enabled domain: an unreadable file is `uncertain` and blocks.

The module also holds the pure helpers the protocol needs and nothing else: the
append-only launch-intent history (`delegation.json`), the completion-notification
receipt (`completion-notification.json`), the resume decision (`decide`) and the
delegation-domain gate (`capability`, `verify`, `enable`). Publishing the receipts to
the evidence repository stays with `evidence_store.py`.

Usage:
  python scripts/delegation_guard.py reserve --repository <o/r> --run-id <id> --intent-key <key> --session <id> [--pr N] [--branch B] [--issue N] [--jira KEY] [--plan-path <logical path>]
  python scripts/delegation_guard.py check-entry --repository <o/r> [--pr N] [--branch B] [--issue N] [--jira KEY] [--run-id <id> --session <id>]
  python scripts/delegation_guard.py accept|claim|cleanup|list ...
  python scripts/delegation_guard.py intent new|transition|validate ... ; notify new|transition ...
  python scripts/delegation_guard.py decide --input <json file>
  python scripts/delegation_guard.py capability|verify|enable|disable ...

Exit status: 0 done, 1 refused (held, reserved, uncertain, blocked, not eligible, an invalid `delegation.json`),
2 another invalid input or an error.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import os
import re
import secrets
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

PROTOCOL_VERSION = 1
STATE_DIRECTORY = "delegation"
DEFAULT_BRANCHES = {"main", "master", "develop"}
GUARD_STALE_SECONDS = 30.0
GUARD_PATIENCE_SECONDS = 10.0
WRITE_PATIENCE_SECONDS = 10.0
EXIT_OK, EXIT_REFUSED, EXIT_ERROR = 0, 1, 2
RESERVATION_STATES = ("reserved", "accepted", "worker-active")
INTENT_STATES = ("intent", "accepted", "worker-active", "finished", "rejected", "uncertain")
INTENT_FINAL = {"finished", "rejected"}
INTENT_TRANSITIONS = {
    "intent": {"accepted", "rejected", "uncertain"},
    "accepted": {"worker-active", "finished", "rejected", "uncertain"},
    "worker-active": {"finished", "uncertain"},
    "uncertain": {"accepted", "worker-active", "finished", "rejected"},
    "finished": set(),
    "rejected": set(),
}
# A receipt holds four levels: document, attempts, attempt, history entry and its values.
MAX_NESTING = 20
PROOF_FACTS = ("authoritativeAbsence", "noInflightSubmitter", "submitterFenced", "fenced", "terminalVerified", "nonDelegationVerified",
               "retryAuthorized")
NOTIFICATION_STATES = ("pending", "sending", "sent", "failed", "unavailable", "uncertain")
NOTIFICATION_TRANSITIONS = {
    "pending": {"sending"},
    "sending": {"sent", "failed", "unavailable", "uncertain"},
    "uncertain": {"sent", "failed", "unavailable"},
    "failed": {"sending"},
    "unavailable": {"sending"},
    "sent": set(),
}
REQUIRED_SCHEDULER_CAPABILITIES = ("one-shot", "lookup-by-id", "stable-task-id", "cancel")
ENTRY_PATH_FILES = (
    "scripts/delegation_guard.py",
    "scripts/session_lease.py",
    "scripts/machine_lock.py",
    "scripts/route_target.py",
    "scripts/dev_run.py",
    "scripts/review_approval.py",
    "claude-mods/target-router/hooks/route.ts",
    "claude-mods/target-router/hooks/register.ts",
)
FULL_SHA = re.compile(r"\b[0-9a-f]{40}\b", re.I)
LOCAL_PATH = re.compile(r"(?:\b[A-Za-z]:[\\/]|/Users/|/home/|%USERPROFILE%)")
HEAD12 = re.compile(r"^[0-9a-f]{12}$")


class DelegationError(Exception):
    """An invalid input or an unreadable store; exit status 2."""


class GuardBusy(DelegationError):
    """A target or run guard stayed held by another live process."""


def _load_sibling(name: str, alias: str):
    path = Path(__file__).resolve().with_name(name)
    spec = importlib.util.spec_from_file_location(alias, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


machine_lock = _load_sibling("machine_lock.py", "delegation_guard_machine_lock")


def _now() -> float:
    return time.time()


def _iso(epoch: float | None = None) -> str:
    return datetime.fromtimestamp(_now() if epoch is None else epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- aliases and storage ------------------------------------------------------


def alias_pr(repository: str, number: int) -> str:
    return f"pr:{repository.strip().lower()}#{int(number)}"


def alias_issue(repository: str, number: int) -> str:
    return f"issue:{repository.strip().lower()}#{int(number)}"


def alias_branch(repository: str, branch: str) -> str:
    return f"branch:{repository.strip().lower()}:{branch.strip()}"


def alias_jira(key: str) -> str:
    return f"jira:{key.strip().upper()}"


def build_aliases(repository: str, *, pr=None, branch=None, issue=None, jira=None) -> list[str]:
    """The distinct aliases that name one target; a default branch is never an alias."""
    aliases: list[str] = []
    if pr:
        aliases.append(alias_pr(repository, pr))
    if branch and branch.strip().lower() not in DEFAULT_BRANCHES:
        aliases.append(alias_branch(repository, branch))
    if issue:
        aliases.append(alias_issue(repository, issue))
    for key in ([jira] if isinstance(jira, str) else list(jira or [])):
        if key:
            aliases.append(alias_jira(key))
    return list(dict.fromkeys(aliases))


def delegation_root(root: Path | None = None) -> Path:
    """`<machine state>/delegation`, or `<root>/delegation` for an explicit state directory."""
    return (Path(root) if root else machine_lock.state_root()) / STATE_DIRECTORY


def reservations_dir(root: Path | None = None) -> Path:
    return delegation_root(root) / "reservations"


def alias_path(alias: str, root: Path | None = None) -> Path:
    return reservations_dir(root) / f"{hashlib.sha256(alias.encode('utf-8')).hexdigest()[:32]}.json"


def _digest(text: str) -> str:
    return hashlib.sha256(text.lower().encode("utf-8")).hexdigest()[:32]


def _read_json(path: Path) -> dict | None:
    return machine_lock.read_json_object(path, f"delegation file {path.name}", DelegationError)


def _write_json(path: Path, data: dict) -> None:
    machine_lock.write_json_atomic(path, data, WRITE_PATIENCE_SECONDS)


def _unlink(path: Path) -> None:
    machine_lock.unlink_patiently(path, WRITE_PATIENCE_SECONDS)


@contextmanager
def _file_guard(path: Path, patience: float) -> Iterator[None]:
    deadline = time.monotonic() + patience
    refusals: dict[str, float] = {}
    while True:
        token = machine_lock.acquire(path, {"purpose": "delegation-guard"}, GUARD_STALE_SECONDS, refusals=refusals)
        if token is not None:
            break
        if time.monotonic() >= deadline:
            raise GuardBusy(f"guard {path.name} stayed busy for {patience:.0f} seconds")
        time.sleep(0.05)
    try:
        yield
    finally:
        machine_lock.release(path, token)


@contextmanager
def guards(run_id: str, *, root: Path | None = None, patience: float = GUARD_PATIENCE_SECONDS) -> Iterator[None]:
    """The shared target guard, then the run launch guard: the only lock order. Never wait for a lease inside.

    One target guard serves every target: a `jira:KEY` alias spans repositories, so a guard per repository would let
    two reservations of the same key check and write at the same time.
    """
    base = delegation_root(root) / "guards"
    with _file_guard(base / "targets.guard", patience):
        with _file_guard(base / f"run-{_digest(run_id)}.guard", patience):
            yield


# --- reservations -------------------------------------------------------------


def _summary(reservation: dict) -> dict:
    keys = ("reservationId", "runId", "intentKey", "generation", "repository", "aliases", "planPath", "ownerSession",
            "ownerKind", "state", "jobId", "revision", "createdAt", "updatedAt")
    return {key: reservation.get(key) for key in keys}


def _valid_reservation(data: dict, path: Path) -> dict:
    for key in ("runId", "intentKey", "generation", "repository", "aliases", "ownerSession", "state"):
        if key not in data:
            raise DelegationError(f"unreadable reservation {path.name}: missing {key}")
    if data["state"] not in RESERVATION_STATES or not isinstance(data["aliases"], list):
        raise DelegationError(f"unreadable reservation {path.name}: invalid state or aliases")
    return data


def _scan(aliases: list[str], root: Path | None) -> tuple[list[dict], list[str]]:
    """The distinct reservations that name any alias, and the problems that stop discovery from proving absence."""
    found: dict[str, dict] = {}
    problems: list[str] = []
    for alias in aliases:
        path = alias_path(alias, root)
        try:
            data = _read_json(path)
            if data is not None:
                found.setdefault(data.get("reservationId") or path.name, _valid_reservation(data, path))
        except (DelegationError, OSError) as error:
            problems.append(str(error))
    return list(found.values()), problems


def _all(root: Path | None) -> tuple[list[tuple[Path, dict]], list[str]]:
    directory = reservations_dir(root)
    rows: list[tuple[Path, dict]] = []
    problems: list[str] = []
    if not directory.is_dir():
        return rows, problems
    for path in sorted(directory.glob("*.json")):
        try:
            data = _read_json(path)
            if data is not None:
                rows.append((path, _valid_reservation(data, path)))
        except (DelegationError, OSError) as error:
            problems.append(str(error))
    return rows, problems


def check_entry(aliases: list[str], *, run_id: str | None = None, session: str | None = None, root: Path | None = None) -> dict:
    """`free`, `own` (this run's owner session), `reserved` or `uncertain` for a target's aliases."""
    found, problems = _scan(aliases, root)
    if problems:
        return {"status": "uncertain", "reason": "unreadable-reservation", "problems": problems[:3]}
    if not found:
        return {"status": "free"}
    others = [item for item in found if not run_id or item.get("runId") != run_id]
    if others:
        return {"status": "reserved", "reason": "other-run", "reservation": _summary(others[0])}
    mine = found[0]
    if session and mine.get("ownerSession") == session:
        return {"status": "own", "reservation": _summary(mine)}
    return {"status": "reserved", "reason": "not-owner", "reservation": _summary(mine)}


def _session_lease():
    module = _load_sibling("session_lease.py", "delegation_guard_session_lease")
    return module


def _lease_blockers(reservation: dict, session: str, root: Path | None) -> dict | None:
    """The live lease of another session on the reservation's pull request or branch, if any."""
    leases = _session_lease()
    for alias in reservation["aliases"]:
        kind, _, rest = alias.partition(":")
        if kind not in ("pr", "branch"):
            continue
        result = leases.check(kind, rest, session, root=root, reservations=False)
        if result["status"] == "held":
            return {"kind": kind, "name": result["name"], "holder": {key: result["holder"].get(key) for key in ("session", "note", "acquiredAt")}}
    return None


def _write_all(reservation: dict, root: Path | None) -> bool:
    written = []
    for alias in reservation["aliases"]:
        path = alias_path(alias, root)
        _write_json(path, reservation)
        written.append(path)
    return all((_read_json(path) or {}).get("reservationId") == reservation["reservationId"]
               and (_read_json(path) or {}).get("revision") == reservation["revision"] for path in written)


def reserve(repository: str, run_id: str, intent_key: str, session: str, aliases: list[str], plan_path: str = "",
            *, root: Path | None = None, patience: float = GUARD_PATIENCE_SECONDS) -> dict:
    """Publish and read back the target reservation for `run_id`; `held`, `lease-held` or `uncertain` refuse it."""
    repository = repository.strip().lower()
    if not aliases or not run_id.strip() or not intent_key.strip() or not session.strip():
        raise DelegationError("reserve needs a repository, a run ID, an intent key, a session and at least one alias")
    with guards(run_id, root=root, patience=patience):
        found, problems = _scan(aliases, root)
        if problems:
            return {"status": "uncertain", "reason": "unreadable-reservation", "problems": problems[:3]}
        others = [item for item in found if item.get("runId") != run_id]
        if others:
            return {"status": "held", "reservation": _summary(others[0])}
        for item in found:
            if item.get("intentKey") != intent_key:
                return {"status": "held", "reason": "intent-key-conflict", "reservation": _summary(item)}
        if found:
            existing = found[0]
            merged = sorted(set(existing["aliases"]) | set(aliases))
            if merged != sorted(existing["aliases"]):
                existing = {**existing, "aliases": merged, "revision": existing.get("revision", 1) + 1, "updatedAt": _iso()}
                blocker = _lease_blockers(existing, session, root)
                if blocker:
                    return {"status": "lease-held", "lease": blocker}
                if not _write_all(existing, root):
                    return {"status": "uncertain", "reason": "readback-mismatch"}
            return {"status": "reserved", "existing": True, "reservation": _summary(existing)}
        now = _iso()
        reservation = {
            "schemaVersion": PROTOCOL_VERSION, "reservationId": secrets.token_hex(12), "runId": run_id, "intentKey": intent_key,
            "generation": secrets.token_hex(8), "repository": repository, "aliases": list(dict.fromkeys(aliases)), "planPath": plan_path,
            "ownerSession": session, "ownerKind": "controller", "state": "reserved", "jobId": None, "revision": 1,
            "createdAt": now, "updatedAt": now,
        }
        blocker = _lease_blockers(reservation, session, root)
        if blocker:
            return {"status": "lease-held", "lease": blocker}
        if not _write_all(reservation, root):
            for alias in reservation["aliases"]:
                path = alias_path(alias, root)
                current = _read_json(path)
                if current and current.get("reservationId") == reservation["reservationId"]:
                    _unlink(path)
            return {"status": "uncertain", "reason": "readback-mismatch"}
        return {"status": "reserved", "existing": False, "reservation": _summary(reservation)}


def _find_run(run_id: str, root: Path | None) -> tuple[dict | None, list[str]]:
    rows, problems = _all(root)
    for _, data in rows:
        if data.get("runId") == run_id:
            return data, problems
    return None, problems


def _matching(run_id: str, intent_key: str, generation: str, root: Path | None) -> tuple[dict | None, dict | None]:
    """(reservation, refusal): the reservation only when run, intent key and generation all match."""
    current, problems = _find_run(run_id, root)
    if problems and current is None:
        return None, {"status": "uncertain", "reason": "unreadable-reservation", "problems": problems[:3]}
    if current is None:
        return None, {"status": "absent"}
    if current.get("intentKey") != intent_key or current.get("generation") != generation:
        return None, {"status": "mismatch", "reservation": _summary(current)}
    return current, None


def _update(run_id: str, intent_key: str, generation: str, change, *, root: Path | None, patience: float) -> dict:
    current, _ = _find_run(run_id, root)
    if current is None:
        return {"status": "absent"}
    with guards(run_id, root=root, patience=patience):
        reservation, refusal = _matching(run_id, intent_key, generation, root)
        if refusal:
            return refusal
        updated, refusal = change(copy.deepcopy(reservation))
        if refusal:
            return refusal
        updated["revision"] = reservation.get("revision", 1) + 1
        updated["updatedAt"] = _iso()
        if not _write_all(updated, root):
            return {"status": "uncertain", "reason": "readback-mismatch"}
        return {"status": updated["state"], "reservation": _summary(updated)}


def accept(run_id: str, intent_key: str, generation: str, job_id: str, *, root: Path | None = None, patience: float = GUARD_PATIENCE_SECONDS) -> dict:
    """Record the scheduler's acceptance (job ID) on the reservation; `reserved` to `accepted`, once."""
    if not job_id.strip():
        raise DelegationError("accept needs the accepted job ID")

    def change(reservation):
        if reservation["state"] == "accepted" and reservation.get("jobId") == job_id:
            return reservation, None
        if reservation["state"] != "reserved":
            return None, {"status": "refused", "reason": f"state {reservation['state']}"}
        reservation.update(state="accepted", jobId=job_id)
        return reservation, None

    return _update(run_id, intent_key, generation, change, root=root, patience=patience)


def succeed(run_id: str, intent_key: str, generation: str, previous_job: str, job_id: str, *, fencing_evidence: str,
            root: Path | None = None, patience: float = GUARD_PATIENCE_SECONDS) -> dict:
    """Record the job of a later phase in place of `previous_job`, proven ended; no session owns it until its claim."""
    if not job_id.strip():
        raise DelegationError("succeed needs the accepted job ID")
    if not (fencing_evidence or "").strip():
        return {"status": "blocked", "reason": "fencing-evidence-missing"}

    def change(reservation):
        if reservation["state"] not in ("accepted", "worker-active") or reservation.get("jobId") != previous_job:
            return None, {"status": "refused", "reason": "job-mismatch"}
        reservation.update(state="accepted", jobId=job_id, ownerSession="", ownerKind="worker")
        return reservation, None

    return _update(run_id, intent_key, generation, change, root=root, patience=patience)


def claim(run_id: str, intent_key: str, generation: str, job_id: str, session: str, *, root: Path | None = None,
          patience: float = GUARD_PATIENCE_SECONDS) -> dict:
    """The accepted worker becomes the reservation's owner once no other session holds a live lease on the target."""
    def change(reservation):
        if reservation["state"] == "worker-active" and reservation["ownerSession"] == session and reservation.get("jobId") == job_id:
            return reservation, None
        if reservation["state"] != "accepted" or reservation.get("jobId") != job_id:
            return None, {"status": "refused", "reason": "job-not-accepted" if reservation["state"] != "accepted" else "job-mismatch"}
        blocker = _lease_blockers(reservation, session, root)
        if blocker:
            return None, {"status": "lease-held", "lease": blocker}
        reservation.update(state="worker-active", ownerSession=session, ownerKind="worker")
        return reservation, None

    return _update(run_id, intent_key, generation, change, root=root, patience=patience)


def cleanup(run_id: str, intent_key: str, generation: str, *, terminal_verified: bool, fencing_evidence: str,
            root: Path | None = None, patience: float = GUARD_PATIENCE_SECONDS) -> dict:
    """Compare-and-remove every alias of the terminal run's reservation after fencing evidence; never another run's."""
    if not terminal_verified:
        return {"status": "blocked", "reason": "terminal-not-verified"}
    if not (fencing_evidence or "").strip():
        return {"status": "blocked", "reason": "fencing-evidence-missing"}
    current, problems = _find_run(run_id, root)
    if current is None:
        return {"status": "uncertain", "reason": "unreadable-reservation", "problems": problems[:3]} if problems else {"status": "absent"}
    with guards(run_id, root=root, patience=patience):
        reservation, refusal = _matching(run_id, intent_key, generation, root)
        if refusal:
            return refusal
        removed = []
        for alias in reservation["aliases"]:
            path = alias_path(alias, root)
            data = _read_json(path)
            if data and data.get("reservationId") == reservation["reservationId"]:
                _unlink(path)
                removed.append(alias)
        remaining, _ = _scan(reservation["aliases"], root)
        if any(item.get("reservationId") == reservation["reservationId"] for item in remaining):
            return {"status": "uncertain", "reason": "removal-not-verified"}
        return {"status": "removed", "removed": removed}


def list_reservations(root: Path | None = None) -> dict:
    rows, problems = _all(root)
    return {"status": "listed", "reservations": [_summary(data) for _, data in rows], "problems": problems}


# --- launch intent history (delegation.json) -----------------------------------


def _check_text(value, label: str) -> None:
    text = json.dumps(value)
    if FULL_SHA.search(text):
        raise DelegationError(f"{label} holds a full commit SHA; record 12 characters")
    if LOCAL_PATH.search(text):
        raise DelegationError(f"{label} holds a local path; record logical paths only")


def new_receipt(run_id: str) -> dict:
    return {"schemaVersion": PROTOCOL_VERSION, "runId": run_id, "attempts": []}


def attempt_key(run_id: str, phase: str, closing_row: int | str) -> str:
    return f"{run_id}:{phase}:{closing_row}"


def idempotency_key(key: str) -> str:
    return "deliver-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def new_attempt(receipt: dict, *, phase: str, closing_row: int | str, next_stage: str, handoff_path: str, repository: str,
                branch: str, head12: str, scheduler: str, lease_domain: str, evidence: str, at: str | None = None,
                idempotent_resubmit: bool = False) -> dict:
    """The receipt with one more `intent` attempt; refused while an attempt is unresolved or its key was used."""
    receipt = copy.deepcopy(receipt)
    key = attempt_key(receipt["runId"], phase, closing_row)
    if not HEAD12.match(head12 or ""):
        raise DelegationError("head must be 12 hexadecimal characters")
    for attempt in receipt["attempts"]:
        if attempt["state"] not in INTENT_FINAL:
            raise DelegationError(f"attempt {attempt['attemptKey']} is unresolved ({attempt['state']}); resolve it first")
        if attempt["attemptKey"] == key and not idempotent_resubmit:
            raise DelegationError(f"attempt key {key} was already used; resubmit only with a scheduler that guarantees idempotency")
    stamp = at or _iso()
    attempt = {
        "attemptKey": key, "phase": phase, "closingRow": closing_row, "nextStage": next_stage, "handoffPath": handoff_path,
        "repository": repository, "branch": branch, "head12": head12, "scheduler": scheduler, "leaseDomain": lease_domain,
        "idempotencyKey": idempotency_key(key), "state": "intent", "jobId": None,
        "history": [{"state": "intent", "at": stamp, "evidence": evidence}],
    }
    _check_text(attempt, "attempt")
    receipt["attempts"].append(attempt)
    return receipt


def transition_attempt(receipt: dict, key: str, state: str, *, evidence: str, job_id: str | None = None, at: str | None = None) -> dict:
    """The receipt with `state` appended to the attempt's history; only the protocol's transitions are allowed."""
    receipt = copy.deepcopy(receipt)
    # An idempotent resubmission repeats the key; only its last attempt can still be unresolved.
    matches = [item for item in receipt["attempts"] if item["attemptKey"] == key]
    if not matches:
        raise DelegationError(f"no attempt {key}")
    attempt = matches[-1]
    if state not in INTENT_STATES:
        raise DelegationError(f"unknown state {state}")
    if state not in INTENT_TRANSITIONS[attempt["state"]]:
        raise DelegationError(f"transition {attempt['state']} to {state} is not allowed")
    if not (evidence or "").strip():
        raise DelegationError("a transition needs evidence of the outcome")
    if state == "accepted" and not (job_id or attempt.get("jobId")):
        raise DelegationError("acceptance needs the scheduler job ID")
    if job_id and attempt.get("jobId") and job_id != attempt["jobId"]:
        raise DelegationError("the job ID differs from the one recorded")
    attempt["jobId"] = job_id or attempt.get("jobId")
    attempt["state"] = state
    entry = {"state": state, "at": at or _iso(), "evidence": evidence}
    if job_id:
        entry["jobId"] = job_id
    attempt["history"].append(entry)
    _check_text(attempt, "attempt")
    return receipt


def _is_document(value) -> bool:
    """Whether `value` has the version, run ID and attempts that a receipt and a notification share."""
    return isinstance(value, dict) and type(value.get("schemaVersion")) is int and value["schemaVersion"] == PROTOCOL_VERSION and \
        isinstance(value.get("runId"), str) and bool(value["runId"]) and isinstance(value.get("attempts"), list)


def _nests_too_deep(value) -> bool:
    level = [value]
    for _ in range(MAX_NESTING):
        level = [child for item in level if isinstance(item, (dict, list)) for child in (item.values() if isinstance(item, dict) else item)]
    return bool(level)


def shape_errors(receipt) -> list[str]:
    """Errors in the types and states that every reader of a receipt relies on."""
    if not _is_document(receipt):
        return ["receipt needs schemaVersion, runId and attempts"]
    if _nests_too_deep(receipt):
        return [f"receipt nests deeper than {MAX_NESTING} levels"]
    errors = []
    for number, attempt in enumerate(receipt["attempts"], 1):
        if not isinstance(attempt, dict):
            errors.append(f"attempt {number}: must be an object")
            continue
        history = attempt.get("history")
        rules = {
            "attemptKey must be text": isinstance(attempt.get("attemptKey"), str),
            "idempotencyKey must be text": isinstance(attempt.get("idempotencyKey"), str),
            "jobId must be text or null": isinstance(attempt.get("jobId"), (str, type(None))),
            "state is unknown": attempt.get("state") in INTENT_STATES,
            "history must list objects with a known state": isinstance(history, list) and bool(history) and all(
                isinstance(entry, dict) and entry.get("state") in INTENT_STATES for entry in history),
        }
        errors.extend(f"attempt {number}: {rule}" for rule, holds in rules.items() if not holds)
    return errors


def validate_receipt(receipt) -> list[str]:
    errors = shape_errors(receipt)
    if errors:
        return errors
    unresolved = 0
    for attempt in receipt["attempts"]:
        key, history = attempt["attemptKey"], attempt["history"]
        if history[0].get("state") != "intent":
            errors.append(f"{key}: history must start with intent")
            continue
        for before, after in zip(history, history[1:]):
            if after.get("state") not in INTENT_TRANSITIONS.get(before.get("state"), set()):
                errors.append(f"{key}: {before.get('state')} to {after.get('state')} is not allowed")
        if history[-1].get("state") != attempt.get("state"):
            errors.append(f"{key}: state differs from the last history entry")
        if attempt.get("state") not in INTENT_FINAL:
            unresolved += 1
    if unresolved > 1:
        errors.append("more than one unresolved attempt")
    try:
        _check_text(receipt, "receipt")
    except DelegationError as error:
        errors.append(str(error))
    return errors


def validate_update(old, new) -> list[str]:
    """Errors when `new` is not an append-only continuation of `old`."""
    errors = validate_receipt(new) + [f"previous receipt: {error}" for error in validate_receipt(old)]
    if errors:
        return errors
    if old.get("runId") != new.get("runId"):
        errors.append("run ID changed")
    for index, attempt in enumerate(old.get("attempts", [])):
        later = (new.get("attempts") or [])[index:index + 1]
        if not later:
            errors.append(f"attempt {attempt.get('attemptKey')} was removed")
            continue
        for field in ("attemptKey", "phase", "closingRow", "nextStage", "handoffPath", "repository", "branch", "head12", "scheduler",
                      "leaseDomain", "idempotencyKey"):
            if attempt.get(field) != later[0].get(field):
                errors.append(f"attempt {attempt.get('attemptKey')}: {field} was rewritten")
        if later[0].get("history", [])[:len(attempt.get("history", []))] != attempt.get("history", []):
            errors.append(f"attempt {attempt.get('attemptKey')}: history was rewritten")
    return errors


def active_attempt(receipt: dict) -> dict | None:
    for attempt in reversed(receipt.get("attempts", [])):
        if attempt.get("state") not in INTENT_FINAL:
            return attempt
    return None


# --- completion notification (completion-notification.json) --------------------


def new_notification(run_id: str, provider: str, recipient_ref: str, result_path: str) -> dict:
    document = {"schemaVersion": PROTOCOL_VERSION, "runId": run_id, "key": f"notify-{run_id}", "provider": provider,
                "recipientRef": recipient_ref, "resultPath": result_path, "status": "pending", "attempts": []}
    _check_text(document, "notification")
    return document


def notification_transition(document: dict, state: str, *, evidence: str, provider_receipt: str | None = None,
                            retry_authorized: bool = False, at: str | None = None) -> dict:
    """Append a notification state; `sent` needs the provider's receipt and a retry needs an authorized capability."""
    if not _is_document(document) or not all(isinstance(item, dict) for item in document["attempts"]) or \
            not isinstance(document.get("key"), str) or not document["key"] or document.get("status") not in NOTIFICATION_STATES:
        raise DelegationError("notification needs schemaVersion, runId, key, a known status and attempts")
    document = copy.deepcopy(document)
    current = document["status"]
    if state not in NOTIFICATION_STATES or state not in NOTIFICATION_TRANSITIONS[current]:
        raise DelegationError(f"notification transition {current} to {state} is not allowed")
    if not (evidence or "").strip():
        raise DelegationError("a notification transition needs evidence")
    if state == "sent" and not (provider_receipt or "").strip():
        raise DelegationError("sent needs the provider receipt")
    if state == "sending" and current in ("failed", "unavailable") and not retry_authorized:
        raise DelegationError(f"a retry after {current} needs an authorized capability")
    entry = {"n": len(document["attempts"]) + (1 if state == "sending" else 0), "state": state, "at": at or _iso(),
             "evidence": evidence, "idempotencyKey": document["key"]}
    if provider_receipt:
        entry["providerReceipt"] = provider_receipt
    document["attempts"].append(entry)
    document["status"] = state
    _check_text(document, "notification")
    return document


# --- recovery decision ---------------------------------------------------------


def _states(receipt) -> list[str]:
    return [attempt.get("state") for attempt in (receipt or {}).get("attempts", [])]


def decide(facts: dict) -> dict:
    """The resume decision of section 12 from authoritative facts; missing, unknown or unreadable input fails closed.

    Facts: `planTerminal`, `domainEnabled`, `authoritativeAbsence` (guarded discovery found no reservation and
    no receipt), `noInflightSubmitter`, `reservation` and `receipt` (None, "unreadable" or the document),
    `notification`, `unattended`, `scheduler` (accepted, rejected, absent, finished, unknown), `submitterFenced`,
    `fenced`, `terminalVerified`, `nonDelegationVerified`, `previousSendEstablished`, `retryAuthorized`.
    `planTerminal` must be a boolean. An absent `reservation` or `receipt` key means not read, unlike None; an absent
    `domainEnabled` counts as enabled. A receipt that does not validate and a reservation that is no document
    count as unreadable. Only `true` proves one of the PROOF_FACTS.
    """
    facts = {**facts, **{name: facts.get(name) is True for name in PROOF_FACTS}}
    reservation, receipt = facts.get("reservation"), facts.get("receipt")
    if reservation is not None and not isinstance(reservation, dict):
        reservation = "unreadable"
    if receipt is not None and validate_receipt(receipt):
        receipt = "unreadable"
    if not isinstance(facts.get("planTerminal"), bool):
        return {"phase": "unknown", "action": "fail-closed", "reason": "missing-plan-terminal-fact"}
    if facts["planTerminal"]:
        return _decide_terminal(facts, reservation, receipt)
    if reservation == "unreadable" or receipt == "unreadable":
        return {"phase": "nonterminal", "action": "fail-closed", "reason": "unreadable-reservation-or-receipt"}
    if "reservation" not in facts or "receipt" not in facts:
        return {"phase": "nonterminal", "action": "fail-closed", "reason": "missing-reservation-or-receipt-fact"}
    if reservation is None and receipt is None:
        if (facts.get("domainEnabled") is not False or facts.get("possibleIntent")) and not (facts.get("authoritativeAbsence") and facts.get("noInflightSubmitter")):
            return {"phase": "nonterminal", "action": "fail-closed", "reason": "absence-not-authoritative"}
        return {"phase": "nonterminal", "action": "continue-foreground", "reason": "no-reservation-no-intent"}
    if reservation is not None and receipt is None:
        return {"phase": "nonterminal", "action": "fail-closed", "reason": "reservation-without-receipt"}
    attempt = active_attempt(receipt) if receipt else None
    scheduler = facts.get("scheduler")
    if reservation is None:
        if attempt is not None:
            return {"phase": "nonterminal", "action": "fail-closed", "reason": "unresolved-intent-without-reservation"}
        return {"phase": "nonterminal", "action": "continue-foreground", "reason": "history-only"}
    if attempt is None:
        if facts.get("fenced"):
            return {"phase": "nonterminal", "action": "cleanup-then-continue", "reason": "attempts-resolved"}
        return {"phase": "nonterminal", "action": "fail-closed", "reason": "resolved-attempts-reservation-unfenced"}
    state = attempt["state"]
    if state in ("intent", "uncertain"):
        if scheduler == "accepted":
            return {"phase": "nonterminal", "action": "record-accepted", "reason": "scheduler-lookup"}
        if scheduler in ("rejected", "absent") and facts.get("submitterFenced"):
            return {"phase": "nonterminal", "action": "record-rejected-continue-local", "reason": "fenced-rejection"}
        if scheduler in ("rejected", "absent") and state == "intent":
            return {"phase": "nonterminal", "action": "wait", "reason": "submitter-not-fenced"}
        return {"phase": "nonterminal", "action": "fail-closed", "reason": "launch-uncertain"}
    if scheduler == "finished":
        if facts.get("fenced"):
            return {"phase": "nonterminal", "action": "recover-local-after-fencing", "reason": "finished-job-nonterminal-plan"}
        return {"phase": "nonterminal", "action": "fail-closed", "reason": "finished-job-not-fenced"}
    if scheduler in ("absent", "rejected") and facts.get("fenced"):
        return {"phase": "nonterminal", "action": "recover-local-after-fencing", "reason": f"accepted-job-{scheduler}"}
    if scheduler != "accepted":
        return {"phase": "nonterminal", "action": "fail-closed", "reason": "accepted-job-not-confirmed-by-scheduler"}
    return {"phase": "nonterminal", "action": "report-running", "reason": f"attempt-{state}"}


def _decide_terminal(facts: dict, reservation, receipt) -> dict:
    notification = facts.get("notification")
    if notification is not None and not (isinstance(notification, dict) and notification.get("status") in NOTIFICATION_STATES):
        notification = "unreadable"
    result = {"phase": "terminal", "action": "report-immutable-verdict"}
    unattended = facts.get("unattended")
    facts_read = "reservation" in facts and "receipt" in facts
    if facts_read and reservation is None and receipt is None and notification is None and facts.get("nonDelegationVerified") and unattended is False:
        return {**result, "cleanup": "not-applicable", "notification": "not-applicable", "reason": "verified-non-delegation"}
    if reservation == "unreadable" or receipt == "unreadable" or notification == "unreadable":
        return {**result, "cleanup": "fail-closed", "notification": "fail-closed", "reason": "unreadable-evidence"}
    if not facts_read:
        cleanup = "fail-closed"
    elif reservation is None:
        cleanup = "not-applicable" if receipt is None else "complete"
    elif facts.get("terminalVerified") and facts.get("fenced"):
        cleanup = "cleanup"
    else:
        cleanup = "keep-and-report-blocker"
    only_rejected = bool(receipt) and all(state == "rejected" for state in _states(receipt)) and notification is None
    if notification is None:
        if unattended is False and "receipt" in facts and (receipt is None or only_rejected):
            note = "not-applicable"
        elif unattended is True or (receipt is not None and not only_rejected):
            if facts.get("previousSendEstablished") is False:
                note = "recover-pending"
            elif facts.get("previousSendEstablished") is True:
                note = "record-uncertain"
            else:
                note = "report-uncertain"
        else:
            note = "report-uncertain"
    else:
        status = notification.get("status")
        note = {"pending": "send" if facts.get("terminalVerified") else "wait-for-terminal-verification",
                "sending": "reconcile-with-provider", "uncertain": "reconcile-with-provider", "sent": "done"}.get(status)
        if note is None:
            note = "retry" if facts.get("retryAuthorized") else "report-limitation"
    return {**result, "cleanup": cleanup, "notification": note, "reason": "terminal-reconciliation"}


# --- delegation domain gate ----------------------------------------------------


def repository_root() -> Path:
    return Path(__file__).resolve().parents[1]


def domain_path(root: Path | None = None) -> Path:
    return delegation_root(root) / "domain.json"


def entry_digest(repo_root: Path | None = None) -> str:
    base = repo_root or repository_root()
    digest = hashlib.sha256()
    for relative in ENTRY_PATH_FILES:
        path = base / relative
        digest.update(relative.encode("utf-8") + b"\0")
        digest.update(path.read_bytes().replace(b"\r\n", b"\n") if path.is_file() else b"<missing>")
    return digest.hexdigest()


def _import_script(repo_root: Path, name: str):
    path = repo_root / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"delegation_conformance_{name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(path.parent))
    try:
        assert spec.loader is not None
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(path.parent))
    return module


def conformance(repo_root: Path | None = None) -> list[dict]:
    """Exercise each entry path of `repo_root` against a reservation in a throwaway state directory."""
    base = repo_root or repository_root()
    checks: list[dict] = []

    def record(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    with tempfile.TemporaryDirectory() as scratch:
        state = Path(scratch)
        env_store = state / "sessions"
        env_store.mkdir()
        previous = os.environ.get("AGENT_CONTEXT_SESSION_STORE"), os.environ.get("AGENT_CONTEXT_SESSION_ID")
        os.environ["AGENT_CONTEXT_SESSION_STORE"] = str(env_store)
        os.environ.pop("AGENT_CONTEXT_SESSION_ID", None)
        try:
            guard = _import_script(base, "delegation_guard")
            leases = _import_script(base, "session_lease")
            router = _import_script(base, "route_target")
            runner = _import_script(base, "dev_run")
            repository = "conformance/target"
            aliases = guard.build_aliases(repository, pr=7, branch="work/branch", jira="CONF-1")
            reserved = guard.reserve(repository, "run-a", "key-a", "controller-1", aliases, root=state)
            record("reserve", reserved.get("status") == "reserved")
            record("lease refused", leases.acquire("pr", f"{repository}#7", "other-1", root=state, pid=os.getpid()).get("status") == "reserved")
            record("lease owner", leases.acquire("pr", f"{repository}#7", "controller-1", root=state, pid=os.getpid(), run_id="run-a").get("status") == "acquired")
            os.environ["AGENT_CONTEXT_SESSION_ID"] = "other-1"
            try:
                leases.verify_push_owner(f"{repository}:work/branch", root=state)
                record("push gate", False, "push accepted")
            except leases.LeaseError:
                record("push gate", True)
            record("router", router.reservation_status(
                {"kind": "pr", "owner": "conformance", "repo": "target", "number": 7}, {"headBranch": "work/branch", "jiraKey": "CONF-1"},
                "other-1", root=state)["status"] == "reserved")
            record("new run", runner.reserved_target_error(repository, 7, "CONF-1", "work/branch", root=state) is not None)
            record("unreadable fails closed", _corrupt_and_check(guard, aliases, state))
        except Exception as error:  # noqa: BLE001 - a failed import or call is a failed check
            record("conformance run", False, f"{type(error).__name__}: {error}"[:300])
        finally:
            for name, value in zip(("AGENT_CONTEXT_SESSION_STORE", "AGENT_CONTEXT_SESSION_ID"), previous):
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
    return checks


def _corrupt_and_check(guard, aliases: list[str], state: Path) -> bool:
    alias_path_ = guard.alias_path(aliases[0], state)
    alias_path_.write_text("{not json", encoding="utf-8")
    return guard.check_entry(aliases, root=state)["status"] == "uncertain"


def _recorded_checkout() -> Path | None:
    state = Path.home() / ".agents" / "agent-context.setup-state.json"
    try:
        data = json.loads(state.read_text(encoding="utf-8-sig"))
        return Path(data["repositoryPath"]) if isinstance(data, dict) and data.get("repositoryPath") else None
    except (OSError, ValueError, KeyError):
        return None


def capability(*, root: Path | None = None, repo_root: Path | None = None, scheduler_capabilities: list[str] | None = None,
               check_router_checkout: bool = True) -> dict:
    """Whether the controller may delegate here: an enabled, still-verified domain and a complete scheduler declaration."""
    base = repo_root or repository_root()
    blockers: list[str] = []
    try:
        domain = _read_json(domain_path(root))
    except DelegationError as error:
        return {"eligible": False, "blockers": [f"domain-unreadable: {error}"], "domain": None}
    if not domain or not domain.get("enabled"):
        blockers.append("domain-disabled")
    else:
        if domain.get("entryDigest") != entry_digest(base):
            blockers.append("entry-paths-changed-since-verification")
        if domain.get("protocolVersion") != PROTOCOL_VERSION:
            blockers.append("protocol-version-mismatch")
        declared = set(scheduler_capabilities if scheduler_capabilities is not None else (domain.get("scheduler") or {}).get("capabilities", []))
        blockers += [f"scheduler-capability-missing:{name}" for name in REQUIRED_SCHEDULER_CAPABILITIES if name not in declared]
        if check_router_checkout:
            recorded = _recorded_checkout()
            if recorded is None or entry_digest(recorded) != entry_digest(base):
                blockers.append("router-checkout-unverified")
    return {"eligible": not blockers, "blockers": blockers, "domain": domain}


def enable(*, root: Path | None = None, repo_root: Path | None = None, scheduler: str, capabilities: list[str],
           incompatible_clients_excluded: bool, check_router_checkout: bool = True) -> dict:
    """Write the enabled domain record after conformance, a complete scheduler declaration and the exclusion statement."""
    base = repo_root or repository_root()
    blockers: list[str] = []
    checks = conformance(base)
    blockers += [f"conformance-failed:{item['name']}" for item in checks if not item["ok"]]
    blockers += [f"scheduler-capability-missing:{name}" for name in REQUIRED_SCHEDULER_CAPABILITIES if name not in capabilities]
    if not incompatible_clients_excluded:
        blockers.append("incompatible-clients-not-excluded")
    if check_router_checkout:
        recorded = _recorded_checkout()
        if recorded is None or entry_digest(recorded) != entry_digest(base):
            blockers.append("router-checkout-unverified")
    if blockers:
        return {"status": "refused", "blockers": blockers, "checks": checks}
    now = _iso()
    domain = {"enabled": True, "protocolVersion": PROTOCOL_VERSION, "enabledAt": now, "verifiedAt": now, "entryDigest": entry_digest(base),
              "scheduler": {"name": scheduler, "capabilities": sorted(set(capabilities))}}
    _write_json(domain_path(root), domain)
    return {"status": "enabled", "domain": domain, "checks": checks}


def disable(*, root: Path | None = None) -> dict:
    path = domain_path(root)
    domain = _read_json(path) or {}
    domain.update(enabled=False, disabledAt=_iso())
    _write_json(path, domain)
    return {"status": "disabled", "domain": domain}


# --- command line --------------------------------------------------------------


def _aliases(arguments) -> list[str]:
    return build_aliases(arguments.repository, pr=arguments.pr, branch=arguments.branch, issue=arguments.issue, jira=arguments.jira)


def _load(path: str) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as error:
        raise DelegationError(f"cannot read {path}: {error}") from error
    if not isinstance(data, dict):
        raise DelegationError(f"{path} is not a JSON object")
    return data


def _load_receipt(path: str):
    """The JSON value of a receipt file, or None when it holds none; the shape is the caller's check."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (ValueError, RecursionError):
        return None


def _save(path: str, data: dict) -> None:
    Path(path).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state-root", type=Path, help="Machine state directory (default: machine_lock.state_root())")
    commands = parser.add_subparsers(dest="command", required=True)

    def target(sub, *, required_repository=True):
        sub.add_argument("--repository", required=required_repository)
        sub.add_argument("--pr", type=int)
        sub.add_argument("--branch")
        sub.add_argument("--issue", type=int)
        sub.add_argument("--jira", action="append")

    reserve_parser = commands.add_parser("reserve")
    target(reserve_parser)
    for name in ("run-id", "intent-key", "session"):
        reserve_parser.add_argument(f"--{name}", required=True)
    reserve_parser.add_argument("--plan-path", default="")
    check_parser = commands.add_parser("check-entry")
    target(check_parser)
    check_parser.add_argument("--run-id")
    check_parser.add_argument("--session")
    for name in ("accept", "claim", "cleanup"):
        sub = commands.add_parser(name)
        for option in ("run-id", "intent-key", "generation"):
            sub.add_argument(f"--{option}", required=True)
        if name in ("accept", "claim"):
            sub.add_argument("--job-id", required=True)
        if name == "claim":
            sub.add_argument("--session", required=True)
        if name == "cleanup":
            sub.add_argument("--terminal-verified", action="store_true")
            sub.add_argument("--fencing-evidence", default="")
    commands.add_parser("list")
    intent = commands.add_parser("intent").add_subparsers(dest="action", required=True)
    intent_new = intent.add_parser("new")
    intent_new.add_argument("--file", required=True)
    intent_new.add_argument("--run-id", required=True)
    for name in ("phase", "closing-row", "next-stage", "handoff-path", "repository", "branch", "head12", "scheduler", "lease-domain", "evidence"):
        intent_new.add_argument(f"--{name}", required=True)
    intent_new.add_argument("--idempotent-resubmit", action="store_true")
    intent_move = intent.add_parser("transition")
    intent_move.add_argument("--file", required=True)
    for name in ("attempt-key", "state", "evidence"):
        intent_move.add_argument(f"--{name}", required=True)
    intent_move.add_argument("--job-id")
    intent_check = intent.add_parser("validate")
    intent_check.add_argument("--file", required=True)
    intent_check.add_argument("--previous")
    notify = commands.add_parser("notify").add_subparsers(dest="action", required=True)
    notify_new = notify.add_parser("new")
    notify_new.add_argument("--file", required=True)
    for name in ("run-id", "provider", "recipient-ref", "result-path"):
        notify_new.add_argument(f"--{name}", required=True)
    notify_move = notify.add_parser("transition")
    notify_move.add_argument("--file", required=True)
    notify_move.add_argument("--state", required=True)
    notify_move.add_argument("--evidence", required=True)
    notify_move.add_argument("--provider-receipt")
    notify_move.add_argument("--retry-authorized", action="store_true")
    decide_parser = commands.add_parser("decide")
    decide_parser.add_argument("--input", required=True, help="JSON file of facts; write planTerminal as true or false, an observed absence of reservation or receipt "
                               "as null and a disabled domain as domainEnabled false, since a missing key fails closed")
    for name in ("capability", "verify", "enable", "disable"):
        sub = commands.add_parser(name)
        if name in ("capability", "enable"):
            sub.add_argument("--scheduler-capability", action="append", default=None)
            sub.add_argument("--no-router-checkout-check", action="store_true")
        if name == "enable":
            sub.add_argument("--scheduler", required=True)
            sub.add_argument("--incompatible-clients-excluded", action="store_true")
    return parser


def run(arguments) -> tuple[int, dict]:
    root = arguments.state_root
    command = arguments.command
    if command == "reserve":
        result = reserve(arguments.repository, arguments.run_id, arguments.intent_key, arguments.session, _aliases(arguments),
                         arguments.plan_path, root=root)
        return (EXIT_OK if result["status"] == "reserved" else EXIT_REFUSED), result
    if command == "check-entry":
        result = check_entry(_aliases(arguments), run_id=arguments.run_id, session=arguments.session, root=root)
        return (EXIT_OK if result["status"] in ("free", "own") else EXIT_REFUSED), result
    if command == "accept":
        result = accept(arguments.run_id, arguments.intent_key, arguments.generation, arguments.job_id, root=root)
    elif command == "claim":
        result = claim(arguments.run_id, arguments.intent_key, arguments.generation, arguments.job_id, arguments.session, root=root)
    elif command == "cleanup":
        result = cleanup(arguments.run_id, arguments.intent_key, arguments.generation, terminal_verified=arguments.terminal_verified,
                         fencing_evidence=arguments.fencing_evidence, root=root)
        return (EXIT_OK if result["status"] in ("removed", "absent") else EXIT_REFUSED), result
    elif command == "list":
        return EXIT_OK, list_reservations(root)
    elif command == "intent":
        return _intent(arguments)
    elif command == "notify":
        return _notify(arguments)
    elif command == "decide":
        return EXIT_OK, decide(_load(arguments.input))
    elif command == "capability":
        result = capability(root=root, scheduler_capabilities=arguments.scheduler_capability,
                            check_router_checkout=not arguments.no_router_checkout_check)
        return (EXIT_OK if result["eligible"] else EXIT_REFUSED), result
    elif command == "verify":
        checks = conformance()
        return (EXIT_OK if all(item["ok"] for item in checks) else EXIT_REFUSED), {"status": "verified" if all(i["ok"] for i in checks) else "failed", "checks": checks}
    elif command == "enable":
        result = enable(root=root, scheduler=arguments.scheduler, capabilities=arguments.scheduler_capability or [],
                        incompatible_clients_excluded=arguments.incompatible_clients_excluded,
                        check_router_checkout=not arguments.no_router_checkout_check)
        return (EXIT_OK if result["status"] == "enabled" else EXIT_REFUSED), result
    else:
        return EXIT_OK, disable(root=root)
    return (EXIT_OK if result["status"] in ("accepted", "worker-active") else EXIT_REFUSED), result


def _intent(arguments) -> tuple[int, dict]:
    if arguments.action == "new" and not Path(arguments.file).is_file():
        receipt = new_receipt(arguments.run_id)
    else:
        receipt = _load_receipt(arguments.file)
    if arguments.action == "validate":
        errors = validate_update(_load_receipt(arguments.previous), receipt) if arguments.previous else validate_receipt(receipt)
        return (EXIT_OK if not errors else EXIT_REFUSED), {"status": "valid" if not errors else "invalid", "errors": errors}
    errors = validate_receipt(receipt)
    if errors:
        return EXIT_REFUSED, {"status": "invalid", "errors": errors}
    if arguments.action == "new":
        if receipt["runId"] != arguments.run_id:
            return EXIT_REFUSED, {"status": "refused", "reason": "receipt-of-another-run"}
        row = int(arguments.closing_row) if str(arguments.closing_row).isdigit() else arguments.closing_row
        updated = new_attempt(receipt, phase=arguments.phase, closing_row=row, next_stage=arguments.next_stage,
                              handoff_path=arguments.handoff_path, repository=arguments.repository, branch=arguments.branch,
                              head12=arguments.head12, scheduler=arguments.scheduler, lease_domain=arguments.lease_domain,
                              evidence=arguments.evidence, idempotent_resubmit=arguments.idempotent_resubmit)
        _save(arguments.file, updated)
        return EXIT_OK, {"status": "recorded", "attemptKey": updated["attempts"][-1]["attemptKey"],
                         "idempotencyKey": updated["attempts"][-1]["idempotencyKey"]}
    updated = transition_attempt(receipt, arguments.attempt_key, arguments.state, evidence=arguments.evidence, job_id=arguments.job_id)
    _save(arguments.file, updated)
    return EXIT_OK, {"status": "recorded", "state": arguments.state}


def _notify(arguments) -> tuple[int, dict]:
    if arguments.action == "new":
        if Path(arguments.file).exists():
            return EXIT_REFUSED, {"status": "refused", "reason": "notification-exists"}
        _save(arguments.file, new_notification(arguments.run_id, arguments.provider, arguments.recipient_ref, arguments.result_path))
        return EXIT_OK, {"status": "pending"}
    updated = notification_transition(_load(arguments.file), arguments.state, evidence=arguments.evidence,
                                      provider_receipt=arguments.provider_receipt, retry_authorized=arguments.retry_authorized)
    _save(arguments.file, updated)
    return EXIT_OK, {"status": updated["status"]}


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        code, output = run(arguments)
    except (DelegationError, OSError, ValueError, RecursionError) as error:
        print(json.dumps({"status": "error", "error": str(error)}))
        return EXIT_ERROR
    print(json.dumps(output, indent=2, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
