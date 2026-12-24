#!/usr/bin/env python3
"""Named leases that tell parallel agent sessions on one machine who holds a resource.

A session takes a lease on a branch, a pull request, a checkout, a Docker
compose project or an end-to-end run before it writes to it, and releases it
when done. Another session that finds the lease held by a live session refuses
the push, the `docker compose down` or the second end-to-end run. Leases are
plain JSON files under the machine-wide state directory of `machine_lock.py`
(`<state>/leases/<kind>/<digest>.json`), so Claude, Codex and Copilot sessions
of this user share them.

A lease outlives the command that takes it, so it names the holder's long-lived
process, the nearest ancestor of this command that is not a shell, a wrapper or
a Python launcher (normally the agent client), with its start token; a chain cut
at an ended parent with only relays below it names the `claude` process of
`CLAUDE_PID` (a background command behind Git Bash's `timeout`). Its holder is dead,
and the lease free, once one of these holds:

- the lease expired (`--ttl`, eight hours by default, renewed by acquiring again);
- the holder process no longer runs, or its PID names a later process, and no
  open Claude desktop session in the app's session store has the session id.

The procedure is `docs/runtime-profiles/local-agent-leases.md`. Exit status: 0 done (acquired, renewed, released, free or own), 1 held by
another live session, 2 invalid input or an unreadable lease. Every command
prints one JSON object; `list --table` prints a table instead.

Usage:
  python scripts/session_lease.py acquire --kind branch --name wbl-org/agent-context:main --session <id> [--note <text>] [--ttl <seconds>] [--pid <pid>]
  python scripts/session_lease.py check --kind pr --name wbl-org/agent-context#12 --session <id>
  python scripts/session_lease.py release --kind e2e --name wbl-org/agent-context --session <id> [--force]
  python scripts/session_lease.py list [--kind docker] [--live] [--table]
  python scripts/session_lease.py prune
  python scripts/session_lease.py holder
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
import re
import secrets
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

KINDS = ("branch", "pr", "checkout", "docker", "e2e")
DEFAULT_TTL_SECONDS = 8 * 3600
MAX_TTL_SECONDS = 30 * 24 * 3600
GUARD_STALE_SECONDS = 30.0
GUARD_PATIENCE_SECONDS = 30.0
WRITE_PATIENCE_SECONDS = 10.0
ANCESTOR_DEPTH = 16
SESSION_STORE_VARIABLE = "AGENT_CONTEXT_SESSION_STORE"
PUSH_SESSION_VARIABLE = "AGENT_CONTEXT_SESSION_ID"
PUSH_RUN_VARIABLE = "AGENT_CONTEXT_RUN_ID"
CLIENT_PID_VARIABLE = "CLAUDE_PID"
EXIT_OK, EXIT_HELD, EXIT_ERROR = 0, 1, 2
# Processes that only relay a command: the lease names the first ancestor that is none of these.
RELAYS = {
    "bash", "sh", "dash", "zsh", "fish", "ksh", "tcsh", "csh", "pwsh", "powershell", "cmd", "conhost",
    "env", "nohup", "timeout", "time", "nice", "sudo", "xargs", "winpty", "py", "pyw", "uv", "uvx", "git",
}
PYTHON = re.compile(r"^python[0-9.]*w?$")


class LeaseError(Exception):
    """An invalid input or an unreadable lease; exit status 2."""


def _load_machine_lock():
    path = Path(__file__).resolve().with_name("machine_lock.py")
    spec = importlib.util.spec_from_file_location("session_lease_machine_lock", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


machine_lock = _load_machine_lock()


def _load_delegation_guard():
    """`delegation_guard.py` and None, or None and its load error.

    It loads with this module, while a caller that puts this folder on `sys.path` only for the load
    (the cleanup skill does) still lets its siblings import `script_helpers` by name. A load error is
    kept for the reservation check to refuse branch and pull request leases; other kinds still work.
    """
    try:
        path = Path(__file__).resolve().with_name("delegation_guard.py")
        spec = importlib.util.spec_from_file_location("session_lease_delegation_guard", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as error:  # noqa: BLE001 - reported by reservation_refusal, never swallowed
        return None, error
    return module, None


_DELEGATION_GUARD, _DELEGATION_GUARD_ERROR = _load_delegation_guard()


def _delegation_guard():
    """`delegation_guard.py`, which holds the shared target reservations; raises its load error."""
    if _DELEGATION_GUARD is None:
        raise _DELEGATION_GUARD_ERROR
    return _DELEGATION_GUARD


def reservation_refusal(kind: str, canonical: str, session: str, run_id: str | None, root: Path | None) -> dict | None:
    """The refusal when a delegated delivery reserves this branch or pull request for another run or session.

    Only the authorized owner of the reserving run (its `run_id` and its owner session) passes. An unreadable
    reservation is `uncertain` and refuses too: it never proves absence. Other kinds are never reserved.
    """
    if kind not in ("branch", "pr"):
        return None
    try:
        verdict = _delegation_guard().check_entry([f"{kind}:{canonical}"], run_id=run_id, session=session, root=root)
    except Exception as error:  # noqa: BLE001 - an unreadable reservation store must refuse, not allow
        verdict = {"status": "uncertain", "reason": f"reservation check failed: {error}"[:300]}
    if verdict["status"] in ("free", "own"):
        return None
    return {"status": "reserved", "kind": kind, "name": canonical, "reason": verdict.get("reason"),
            "reservation": verdict.get("reservation"), "problems": verdict.get("problems")}


def _now() -> float:
    return time.time()


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def leases_root(root: Path | None = None) -> Path:
    """`<machine state>/leases`, or `<root>/leases` for an explicit state directory."""
    return (root or machine_lock.state_root()) / "leases"


def normalize_name(kind: str, name: str) -> str:
    """The canonical lease name: a checkout's absolute normalized path; a repository part in lower case."""
    if kind not in KINDS:
        raise LeaseError(f"unknown kind {kind!r}; expected one of {', '.join(KINDS)}")
    name = (name or "").strip()
    if not name:
        raise LeaseError("--name must not be empty")
    if kind == "checkout":
        # realpath resolves symlinks and Windows 8.3 short names, so one folder has one name.
        return os.path.normcase(os.path.realpath(name))
    separator = {"branch": ":", "pr": "#"}.get(kind)
    if separator and separator in name:
        repository, _, rest = name.partition(separator)
        return f"{repository.strip().lower()}{separator}{rest.strip()}"
    return name


def lease_path(kind: str, name: str, root: Path | None = None) -> Path:
    digest = hashlib.sha256(normalize_name(kind, name).encode("utf-8")).hexdigest()[:32]
    return leases_root(root) / kind / f"{digest}.json"


# --- holder process ---------------------------------------------------------


def _windows_processes() -> dict[int, tuple[int, str]]:
    """Every process as {pid: (parent pid, executable name)} from a Toolhelp snapshot."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
    kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    if not snapshot or snapshot == wintypes.HANDLE(-1).value:
        return {}
    processes: dict[int, tuple[int, str]] = {}
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(Entry)
        found = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while found:
            processes[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
            found = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return processes


def _posix_parent(pid: int) -> tuple[int, str] | None:
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        name = text[text.index("(") + 1 : text.rindex(")")]
        return int(text.rpartition(")")[2].split()[1]), name
    except (OSError, ValueError, IndexError):
        pass
    try:
        result = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
        parent, _, command = result.stdout.strip().partition(" ")
        return int(parent), command.strip()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _is_relay(name: str) -> bool:
    base = Path(name.replace("\\", "/")).name.lower()
    base = base[:-4] if base.endswith(".exe") else base
    return base in RELAYS or bool(PYTHON.match(base))


class Chain(list):
    """An ancestor chain; `cut` says it ended at a parent that no longer runs or a reused PID.

    On Windows the top of the tree can be cut too (`explorer.exe` outlives its parent), so only a chain of relays
    that is cut means a lost client.
    """

    cut = False


def ancestors(pid: int | None = None) -> list[dict]:
    """The chain from this process's parent upward, as [{pid, name}], stopping where a parent started after its child."""
    pid = os.getppid() if pid is None else pid
    windows = _windows_processes() if os.name == "nt" else None
    chain = Chain()
    seen: set[int] = set()
    child_started: int | None = machine_lock.process_started_ns(os.getpid())
    while pid > 0 and pid not in seen and len(chain) < ANCESTOR_DEPTH:
        seen.add(pid)
        entry = windows.get(pid) if windows is not None else _posix_parent(pid)
        if entry is None:
            chain.cut = bool(chain)
            break
        started = machine_lock.process_started_ns(pid)
        if started is not None and child_started is not None and started > child_started + machine_lock.START_TOLERANCE_NS:
            chain.cut = True
            break  # a reused PID: the real parent ended
        chain.append({"pid": pid, "name": entry[1]})
        child_started = started if started is not None else child_started
        pid = entry[0]
    return chain


def _client_process() -> dict | None:
    """The Claude Code process `CLAUDE_PID` names, when it runs and is `claude`; else None."""
    try:
        pid = int(os.environ.get(CLIENT_PID_VARIABLE, ""))
    except ValueError:
        return None
    if pid <= 0:
        return None
    entry = _windows_processes().get(pid) if os.name == "nt" else _posix_parent(pid)
    if entry is None:
        return None
    base = Path(entry[1].replace("\\", "/")).name.lower()
    base = base[:-4] if base.endswith(".exe") else base
    return {"pid": pid, "name": entry[1]} if base == "claude" else None


def holder_process(pid: int | None = None) -> dict:
    """The process a lease names: `pid` when given, else the nearest ancestor that is not a relay.

    A background command of Claude Code runs behind `timeout`, whose Git Bash build leaves the chain without its
    parent: the walk ends at a process that no longer runs, with only relays below it. The client then is the
    `claude` process `CLAUDE_PID` names, which a foreign session behind the same wrapper does not share. Otherwise
    the parent is named.
    """
    if pid is not None:
        return {"pid": pid, "name": "", "chain": []}
    chain = ancestors()
    names = [f"{item['pid']}:{item['name']}" for item in chain]
    chosen = next((item for item in chain if not _is_relay(item["name"])), None)
    if chosen is None and getattr(chain, "cut", False):
        client = _client_process()
        if client is not None:
            return {**client, "chain": [*names, f"{client['pid']}:{client['name']} ({CLIENT_PID_VARIABLE})"]}
    if chosen is None:
        chosen = chain[0] if chain else {"pid": os.getppid(), "name": ""}
    return {**chosen, "chain": names}


# --- Claude desktop sessions -------------------------------------------------


def session_store() -> Path | None:
    """The Claude desktop app's session folder: `AGENT_CONTEXT_SESSION_STORE` when set (empty disables it), else the app's own."""
    explicit = os.environ.get(SESSION_STORE_VARIABLE)
    if explicit is not None:
        return Path(explicit) if explicit else None
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    store = base / "Claude" / "claude-code-sessions"
    return store if store.is_dir() else None


_SESSION_CACHE: dict[str, dict[str, bool]] = {}


def _store_sessions(store: Path) -> dict[str, bool]:
    """{lower-case session id: archived} for every `local_*.json` record; read once per process."""
    key = str(store)
    if key not in _SESSION_CACHE:
        sessions: dict[str, bool] = {}
        try:
            files = list(store.rglob("local_*.json"))
        except OSError:
            files = []
        for file in files:
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            archived = bool(data.get("isArchived"))
            for value in [data.get("sessionId"), data.get("cliSessionId"), *(data.get("priorCliSessionIds") or [])]:
                if isinstance(value, str) and value:
                    sessions[value.lower()] = archived
        _SESSION_CACHE[key] = sessions
    return _SESSION_CACHE[key]


def same_claude_session(first: str, second: str) -> bool:
    """Whether one Claude desktop session record names both ids (its `local_` id, CLI id or a prior CLI id)."""
    store = session_store()
    if store is None or not first or not second:
        return False
    wanted = {first.lower(), second.lower()}
    try:
        files = list(store.rglob("local_*.json"))
    except OSError:
        return False
    for file in files:
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        ids = {
            value.lower()
            for value in [data.get("sessionId"), data.get("cliSessionId"), *(data.get("priorCliSessionIds") or [])]
            if isinstance(value, str) and value
        }
        if wanted <= ids:
            return True
    return False


def claude_session_open(session: str) -> bool:
    """Whether the Claude desktop session store holds this session id, not archived."""
    store = session_store()
    if store is None:
        return False
    return _store_sessions(store).get(session.lower()) is False


# --- leases ------------------------------------------------------------------


def holder_state(lease: dict, now: float | None = None) -> tuple[bool, str]:
    """(live, reason): `expired`, `process-running`, `session-open` or `process-ended`."""
    now = _now() if now is None else now
    expires = _epoch(lease.get("expiresAt"))
    if expires is not None and expires <= now:
        return False, "expired"
    pid, token = lease.get("pid"), lease.get("tokenNs")
    if isinstance(pid, int) and isinstance(token, int) and machine_lock.process_running(pid, token):
        return True, "process-running"
    session = lease.get("session")
    if isinstance(session, str) and claude_session_open(session):
        return True, "session-open"
    return False, "process-ended"


def read_lease(path: Path) -> dict | None:
    """The lease at `path`, or None when there is none; an unreadable one raises LeaseError."""
    for attempt in range(20):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except PermissionError:
            time.sleep(0.05)  # Windows, while the file is being replaced
            continue
        except (OSError, ValueError) as error:
            raise LeaseError(f"unreadable lease {path}: {error}") from error
        if not isinstance(data, dict):
            raise LeaseError(f"unreadable lease {path}: not an object")
        return data
    raise LeaseError(f"lease {path} stayed locked")


def _describe(lease: dict, now: float | None = None) -> dict:
    live, reason = holder_state(lease, now)
    return {**lease, "live": live, "state": reason}


@contextmanager
def _guard(path: Path) -> Iterator[None]:
    """Serialize the read-modify-write of one lease across processes."""
    guard = path.with_suffix(".guard")
    deadline = time.monotonic() + GUARD_PATIENCE_SECONDS
    refusals: dict[str, float] = {}
    while True:
        token = machine_lock.acquire(guard, {"purpose": "session-lease"}, GUARD_STALE_SECONDS, refusals=refusals)
        if token is not None:
            break
        if time.monotonic() >= deadline:
            raise LeaseError(f"lease {path} stayed busy for {GUARD_PATIENCE_SECONDS:.0f} seconds")
        time.sleep(0.05)
    try:
        yield
    finally:
        machine_lock.release(guard, token)


def _write(path: Path, lease: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(6)}.tmp")
    temporary.write_text(json.dumps(lease, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    deadline = time.monotonic() + WRITE_PATIENCE_SECONDS
    while True:
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                temporary.unlink(missing_ok=True)
                raise
            time.sleep(0.05)


def _unlink(path: Path) -> None:
    deadline = time.monotonic() + WRITE_PATIENCE_SECONDS
    while True:
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def _session(session: str) -> str:
    session = (session or "").strip()
    if not session or len(session) > 200:
        raise LeaseError("--session must be a non-empty id of at most 200 characters")
    return session


def acquire(
    kind: str,
    name: str,
    session: str,
    *,
    ttl: float = DEFAULT_TTL_SECONDS,
    pid: int | None = None,
    note: str = "",
    root: Path | None = None,
    run_id: str | None = None,
) -> dict:
    """Take or renew a lease. Status `acquired`, `renewed`, `held` (another live session holds it) or `reserved`.

    `reserved`: a delegated delivery's reservation names this branch or pull request, and `run_id` with this
    session is not its authorized owner (see `delegation_guard.py`); no lease is written.
    """
    session, canonical = _session(session), normalize_name(kind, name)
    if not math.isfinite(ttl) or not 0 <= ttl <= MAX_TTL_SECONDS:
        raise LeaseError(f"--ttl must be 0 (no expiry) to {MAX_TTL_SECONDS} seconds")
    refusal = reservation_refusal(kind, canonical, session, run_id, root)
    if refusal:
        return refusal
    path = lease_path(kind, name, root)
    with _guard(path):
        now = _now()
        current = read_lease(path)
        replaced = None
        if current is not None and current.get("session") != session:
            described = _describe(current, now)
            if described["live"]:
                return {"status": "held", "kind": kind, "name": canonical, "holder": described}
            replaced = described
        own = current if current is not None and current.get("session") == session else None
        process = holder_process(pid)
        lease = {
            "kind": kind,
            "name": canonical,
            "session": session,
            "note": note or (own or {}).get("note", ""),
            "pid": process["pid"],
            "process": process["name"],
            "tokenNs": time.time_ns(),
            "cwd": os.getcwd(),
            "acquiredAt": (own or {}).get("acquiredAt") or _iso(now),
            "renewedAt": _iso(now),
            "expiresAt": _iso(now + ttl) if ttl else None,
        }
        _write(path, lease)
    result = {"status": "renewed" if own else "acquired", "kind": kind, "name": canonical, "lease": _describe(lease)}
    if replaced is not None:
        result["replaced"] = replaced
    return result


def check(kind: str, name: str, session: str, *, root: Path | None = None, run_id: str | None = None,
          reservations: bool = True) -> dict:
    """Status `free` (no lease, or a dead holder's), `own`, `held` by another live session, or `reserved`.

    `reservations=False` reads the ordinary lease alone; `delegation_guard.py` uses it to see who holds a lease.
    """
    session, canonical = _session(session), normalize_name(kind, name)
    refusal = reservation_refusal(kind, canonical, session, run_id, root) if reservations else None
    if refusal:
        return refusal
    current = read_lease(lease_path(kind, name, root))
    if current is None:
        return {"status": "free", "kind": kind, "name": canonical}
    described = _describe(current)
    if current.get("session") == session:
        return {"status": "own", "kind": kind, "name": canonical, "lease": described}
    if described["live"]:
        return {"status": "held", "kind": kind, "name": canonical, "holder": described}
    return {"status": "free", "kind": kind, "name": canonical, "deadHolder": described}


def verify_push_owner(name: str, *, root: Path | None = None) -> None:
    """Refuse a branch update when a live lease cannot be attributed to this pushing session."""
    canonical = normalize_name("branch", name)
    refusal = reservation_refusal(
        "branch", canonical, os.environ.get(PUSH_SESSION_VARIABLE, ""), os.environ.get(PUSH_RUN_VARIABLE) or None, root
    )
    if refusal is not None:
        raise LeaseError(
            f"branch {canonical} is reserved by a delegated delivery "
            f"(run {(refusal.get('reservation') or {}).get('runId') or 'unreadable reservation'}); push refused: "
            f"only its authorized owner may push, with {PUSH_SESSION_VARIABLE} and {PUSH_RUN_VARIABLE} set"
        )
    current = read_lease(lease_path("branch", canonical, root))
    if current is None:
        return
    if (
        current.get("kind") != "branch"
        or current.get("name") != canonical
        or not isinstance(current.get("session"), str)
        or not current["session"].strip()
        or type(current.get("pid")) is not int
        or current["pid"] <= 0
        or type(current.get("tokenNs")) is not int
        or current["tokenNs"] <= 0
        or "expiresAt" not in current
        or (current["expiresAt"] is not None and _epoch(current["expiresAt"]) is None)
    ):
        raise LeaseError(f"invalid branch lease for {canonical}; push refused")
    live, state = holder_state(current)
    if not live:
        return
    if (
        state == "process-running"
        and os.environ.get(PUSH_SESSION_VARIABLE) == current["session"]
        and holder_process()["pid"] == current["pid"]
    ):
        return
    raise LeaseError(
        f"branch {canonical} is held by session {current['session']}; "
        f"push refused: renew the lease from its owning session and supply {PUSH_SESSION_VARIABLE}"
    )


def release(kind: str, name: str, session: str, *, force: bool = False, root: Path | None = None) -> dict:
    """Status `released`, `absent`, `not-held` (a dead holder's lease, left as is) or `held` (another live session).

    `force` removes another session's lease too, and returns it as `forced`;
    only the user may ask for that.
    """
    session, canonical = _session(session), normalize_name(kind, name)
    path = lease_path(kind, name, root)
    with _guard(path):
        current = read_lease(path)
        if current is None:
            return {"status": "absent", "kind": kind, "name": canonical}
        if current.get("session") == session:
            _unlink(path)
            return {"status": "released", "kind": kind, "name": canonical}
        described = _describe(current)
        if force:
            _unlink(path)
            return {"status": "released", "kind": kind, "name": canonical, "forced": described}
        status = "held" if described["live"] else "not-held"
        return {"status": status, "kind": kind, "name": canonical, "holder": described}


def list_leases(kind: str | None = None, *, live_only: bool = False, root: Path | None = None) -> list[dict]:
    """Every lease with its `live` flag and `state`, sorted by kind and name; an unreadable one is listed as such."""
    if kind is not None and kind not in KINDS:
        raise LeaseError(f"unknown kind {kind!r}; expected one of {', '.join(KINDS)}")
    base = leases_root(root)
    now = _now()
    leases = []
    for directory in [base / kind] if kind else [base / item for item in KINDS]:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            try:
                lease = read_lease(path)
            except LeaseError as error:
                leases.append({"kind": directory.name, "name": path.name, "live": False, "state": "unreadable", "error": str(error)})
                continue
            if lease is None:
                continue
            if lease.get("kind") != directory.name or not isinstance(lease.get("name"), str) or not lease["name"]:
                error = f"lease {path} names no kind {directory.name!r} and name"
                leases.append({"kind": directory.name, "name": path.name, "live": False, "state": "unreadable", "error": error})
                continue
            leases.append(_describe(lease, now))
    if live_only:
        leases = [lease for lease in leases if lease["live"]]
    return sorted(leases, key=lambda lease: (str(lease.get("kind")), str(lease.get("name"))))


def prune(*, root: Path | None = None) -> dict:
    """Remove the leases whose holder is dead; status `pruned` with the removed leases."""
    removed = []
    for lease in list_leases(root=root):
        if lease["live"] or lease.get("state") == "unreadable":
            continue
        path = lease_path(lease["kind"], lease["name"], root)
        with _guard(path):
            current = read_lease(path)
            if current is None or current.get("tokenNs") != lease.get("tokenNs") or holder_state(current)[0]:
                continue
            _unlink(path)
            removed.append(lease)
    return {"status": "pruned", "removed": removed}


def table(leases: list[dict]) -> str:
    rows = [("KIND", "NAME", "SESSION", "STATE", "PROCESS", "EXPIRES", "NOTE")]
    for lease in leases:
        process = f"{lease.get('pid', '')}:{lease.get('process', '')}".strip(":")
        rows.append(
            (
                str(lease.get("kind", "")),
                str(lease.get("name", "")),
                str(lease.get("session", "")),
                ("live " if lease.get("live") else "dead ") + str(lease.get("state", "")),
                process,
                str(lease.get("expiresAt") or "never"),
                str(lease.get("note", "")),
            )
        )
    widths = [max(len(row[index]) for row in rows) for index in range(len(rows[0]))]
    return "\n".join("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip() for row in rows)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state-root", type=Path, help="Machine state directory (default: machine_lock.state_root())")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("acquire", "check", "release"):
        sub = commands.add_parser(command)
        sub.add_argument("--kind", required=True, choices=KINDS)
        sub.add_argument("--name", required=True, help="branch: owner/repo:branch; pr: owner/repo#number; checkout: path; docker: compose project; e2e: owner/repo or environment")
        sub.add_argument("--session", required=True, help="This session's stable id (Claude: its CLI session id or local_ id)")
        if command == "acquire":
            sub.add_argument("--ttl", type=float, default=DEFAULT_TTL_SECONDS, help="Seconds until the lease expires unless renewed; 0 never expires")
            sub.add_argument("--pid", type=int, help="Holder process (default: the nearest ancestor that is not a shell, a wrapper or Python)")
            sub.add_argument("--note", default="", help="What the lease is for, shown by list")
        if command in ("acquire", "check"):
            sub.add_argument("--run-id", help="The delivery's run ID: with the owner session, passes a delegated delivery's reservation")
        if command == "release":
            sub.add_argument("--force", action="store_true", help="Also remove another session's lease (only on the user's word)")
    listing = commands.add_parser("list")
    listing.add_argument("--kind", choices=KINDS)
    listing.add_argument("--live", action="store_true", help="Only leases whose holder is live")
    listing.add_argument("--table", action="store_true", help="Print a table instead of JSON")
    commands.add_parser("prune")
    commands.add_parser("holder", help="Print the process a lease taken here would name")
    return parser


def run(arguments: argparse.Namespace) -> tuple[int, object]:
    root = arguments.state_root
    if arguments.command == "acquire":
        result = acquire(arguments.kind, arguments.name, arguments.session, ttl=arguments.ttl, pid=arguments.pid, note=arguments.note, root=root, run_id=arguments.run_id)
    elif arguments.command == "check":
        result = check(arguments.kind, arguments.name, arguments.session, root=root, run_id=arguments.run_id)
    elif arguments.command == "release":
        result = release(arguments.kind, arguments.name, arguments.session, force=arguments.force, root=root)
    elif arguments.command == "list":
        leases = list_leases(arguments.kind, live_only=arguments.live, root=root)
        return EXIT_OK, table(leases) if arguments.table else {"status": "listed", "leases": leases}
    elif arguments.command == "prune":
        result = prune(root=root)
    else:
        return EXIT_OK, {"status": "holder", "holder": holder_process()}
    return (EXIT_HELD if result["status"] in ("held", "reserved") else EXIT_OK), result


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        code, output = run(arguments)
    except (LeaseError, OSError, ValueError, OverflowError) as error:
        print(json.dumps({"status": "error", "error": str(error)}))
        return EXIT_ERROR
    print(output if isinstance(output, str) else json.dumps(output, indent=2, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
