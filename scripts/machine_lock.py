#!/usr/bin/env python3
"""Locks that every Agent Context checkout of this user on this machine shares.

Several sessions push and check in parallel, each from its own clone or
worktree, so the per-clone state of ``local_checks.py`` cannot coordinate them.
Their machine-wide state lives under ``<local application data>/agent-context``
(``%LOCALAPPDATA%`` on Windows, ``$XDG_CACHE_HOME`` or ``~/.cache`` elsewhere),
or under the directory that ``AGENT_CONTEXT_MACHINE_STATE`` names. A unit-test
subprocess of ``run_checks.py`` gets its own temporary directory there, so a
gate or check that a test starts never waits for the real ones.

- ``queue`` serializes holders of one lock, printing whom it waits for;
- ``slot`` takes one of a fixed number of slot locks, a counting semaphore:
  every unit-test subprocess of every ``run_checks.py`` takes one, so
  concurrent checks share one CPU budget.

A lock is a file created exclusively whose JSON names its holder's process.
It is free once that process no longer runs, its PID names a process started
later, or it is older than the caller's stale limit, so a crashed or killed
holder never blocks the others. `session_lease.py` builds named session leases
on the same state directory and process check.
"""

from __future__ import annotations

import importlib.util
import json
import os
import secrets
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, TextIO

from script_helpers import utc_timestamp as _now

STATE_VARIABLE = "AGENT_CONTEXT_MACHINE_STATE"
SLOTS_VARIABLE = "AGENT_CONTEXT_CPU_SLOTS"
STATE_NAME = "agent-context"
RELEASED_SUFFIX = ".released"
POLL_SECONDS = 1.0
NOTICE_SECONDS = 60.0
RELEASE_PATIENCE_SECONDS = 30.0


def _load_local_checks():
    """`local_checks.py` next to this file, for its process check; loaded by path like the gate's other siblings."""
    path = Path(__file__).resolve().with_name("local_checks.py")
    spec = importlib.util.spec_from_file_location("machine_lock_local_checks", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_process_exists = _load_local_checks()._process_alive
# A process may start this long after a token it wrote: `/proc/stat` gives the
# boot time in whole seconds and `ps` the start time in whole seconds.
START_TOLERANCE_NS = 2 * 10**9


def _windows_started_ns(pid: int) -> int | None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(handle, *(ctypes.byref(item) for item in times)):
            return None
        # FILETIME counts 100 ns intervals since 1601.
        return (times[0].dwHighDateTime << 32 | times[0].dwLowDateTime) * 100 - 11_644_473_600 * 10**9
    finally:
        kernel32.CloseHandle(handle)


def process_started_ns(pid: int) -> int | None:
    """When process `pid` started, in nanoseconds since the epoch, or None when the system does not tell.

    Windows answers through the process times, Linux through `/proc/<pid>/stat`
    and the boot time, and other POSIX systems through `ps -o lstart=`.
    """
    if os.name == "nt":
        return _windows_started_ns(pid)
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
        boot = next(
            int(line.split()[1]) for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines() if line.startswith("btime ")
        )
        # Field 22 of the stat line, counted from the state, field 3.
        return boot * 10**9 + int(fields[19]) * 10**9 // os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        pass
    try:
        result = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=10,
            env={**os.environ, "LC_ALL": "C"},
        )
        started = time.strptime(" ".join(result.stdout.split()), "%a %b %d %H:%M:%S %Y")
        return int(time.mktime(started)) * 10**9
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def process_running(pid: int, token_ns: int) -> bool:
    """Whether process `pid` runs and already ran at `token_ns`, so it can be the one that wrote a token then.

    A process that started after the token reuses the PID of the one that wrote
    it, which ended: the lock it names is free. An unknown start time counts as
    a match. On Linux the start time derives from the boot time, which follows
    the wall clock, so a forward clock step of more than the tolerance after
    a holder started (an NTP step, a virtual machine resuming) can make that
    live holder look like a reused PID; the stale limits of the callers bound
    the same risk on every system.
    """
    if not _process_exists(pid, token_ns):
        return False
    if os.name == "nt":
        return True
    started = process_started_ns(pid)
    return started is None or started <= token_ns + START_TOLERANCE_NS


def state_root() -> Path:
    """The machine-wide state directory; it is created on first use."""
    explicit = os.environ.get(STATE_VARIABLE)
    if explicit:
        return Path(explicit)
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / STATE_NAME
    cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(cache) / STATE_NAME


def default_slots(maximum: int) -> int:
    """The CPU budget: `AGENT_CONTEXT_CPU_SLOTS` when set (0 disables it), else the processor count up to `maximum`."""
    value = os.environ.get(SLOTS_VARIABLE, "").strip()
    if value.isdigit():
        return int(value)
    return max(1, min(maximum, os.cpu_count() or 1))


def read_holder(lock: Path) -> dict | None:
    """The holder a lock names, or None when it is missing or still being written."""
    try:
        data = json.loads(lock.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def read_json_object(path: Path, label: str, error: type[Exception]) -> dict | None:
    """The JSON object at `path`, or None when there is none; raises `error` when it is unreadable.

    `label` names the file in the messages. A file that Windows holds while another process replaces it is read again.
    """
    for _ in range(20):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except PermissionError:
            time.sleep(0.05)  # Windows, while the file is being replaced
            continue
        except (OSError, ValueError) as caught:
            raise error(f"unreadable {label}: {caught}") from caught
        if not isinstance(data, dict):
            raise error(f"unreadable {label}: not an object")
        return data
    raise error(f"{label} stayed locked")


def write_json_atomic(path: Path, data: dict, patience: float) -> None:
    """Replace `path` with `data` as indented JSON through a temporary file, retrying a refused replace for `patience` s."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(6)}.tmp")
    temporary.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    deadline = time.monotonic() + patience
    while True:
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                temporary.unlink(missing_ok=True)
                raise
            time.sleep(0.05)


def unlink_patiently(path: Path, patience: float) -> None:
    """Delete `path` if it exists, retrying for `patience` seconds while another process holds it open."""
    deadline = time.monotonic() + patience
    while True:
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def is_live(lock: Path, stale_seconds: float | None) -> bool:
    """Whether a lock is held: younger than `stale_seconds` (None: no age limit) and naming a running process.

    A file that names no holder yet, as while its holder writes it, counts as
    held until the age limit, or for one minute without one.
    """
    try:
        age = time.time() - lock.stat().st_mtime
    except FileNotFoundError:
        return False
    if stale_seconds is not None and age >= stale_seconds:
        return False
    holder = read_holder(lock)
    if holder is None or not isinstance(holder.get("pid"), int) or not isinstance(holder.get("tokenNs"), int):
        return lock.exists() and (stale_seconds is not None or age < NOTICE_SECONDS)
    return process_running(holder["pid"], holder["tokenNs"])


def acquire(
    lock: Path,
    holder: dict,
    stale_seconds: float | None,
    patience: float = RELEASE_PATIENCE_SECONDS,
    refusals: dict[str, float] | None = None,
) -> str | None:
    """Take `lock` once if it is free; return the token that releases it, or None while another holder has it.

    A stale lock is removed only when it still holds the text found stale, which
    narrows, without closing, the window in which two waiters both take it over.
    Windows refuses to create a file whose removal is still pending, so there
    a refusal counts as held for up to `patience` seconds in a row; a longer
    one, one on another system, or one at a directory is raised. A caller that
    polls passes the same `refusals` map, which belongs to its one wait and
    records when each lock path began refusing it.
    """
    refusals = {} if refusals is None else refusals
    lock.parent.mkdir(parents=True, exist_ok=True)
    key = str(lock)
    for _ in range(2):
        try:
            handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except PermissionError:
            if os.name != "nt" or lock.is_dir():
                raise
            first = refusals.setdefault(key, time.monotonic())
            if time.monotonic() - first >= patience:
                refusals.pop(key, None)
                raise
            return None
        except FileExistsError:
            refusals.pop(key, None)
            if lock.is_dir():
                raise
            try:
                found = lock.read_text(encoding="utf-8")
            except FileNotFoundError:
                continue
            except OSError:
                return None
            if is_live(lock, stale_seconds):
                return None
            try:
                if lock.read_text(encoding="utf-8") == found:
                    lock.unlink()
            except (FileNotFoundError, PermissionError):
                pass
            continue
        token = json.dumps(
            {**holder, "pid": os.getpid(), "tokenNs": time.time_ns(), "nonce": secrets.token_hex(8), "since": _now()}, sort_keys=True
        )
        refusals.pop(key, None)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(token)
        return token
    return None


def release(lock: Path, token: str, patience: float = RELEASE_PATIENCE_SECONDS) -> None:
    """Remove `lock` unless another holder took it over after finding it stale.

    Windows refuses to delete a file that another process has open, and every
    waiter reads the lock while it polls, so the removal is retried for up to
    `patience` seconds before the refusal is raised.
    """
    deadline = time.monotonic() + patience
    while True:
        try:
            if lock.read_text(encoding="utf-8") == token:
                lock.unlink()
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def describe(holder: dict | None) -> str:
    """`pid <pid> (<checkout>, <branch>) since <time>`, from what a holder recorded."""
    if holder is None:
        return "a holder that is still writing its lock"
    details = ", ".join(str(holder[key]) for key in ("checkout", "branch") if holder.get(key))
    return f"pid {holder.get('pid')}{f' ({details})' if details else ''} since {holder.get('since', '?')}"


@contextmanager
def queue(
    lock: Path,
    holder: dict,
    stale_seconds: float,
    label: str,
    stream: TextIO | None = None,
    poll: float = POLL_SECONDS,
    notice_seconds: float = NOTICE_SECONDS,
) -> Iterator[dict]:
    """Hold `lock`, waiting while another process holds it.

    The wait is announced on `stream` (standard error by default) at once, when
    the holder changes, and every `notice_seconds`. The yielded dict says
    whether the caller waited, for whom, and when the previous holder released
    the lock (`releasedAt`, seconds since the epoch, or None), so a caller can
    let that holder's own work settle first.
    """
    stream = stream or sys.stderr
    waited_for: list[str] = []
    last_notice = None
    refusals: dict[str, float] = {}
    while True:
        token = acquire(lock, holder, stale_seconds, refusals=refusals)
        if token is not None:
            break
        found = read_holder(lock)
        current = waited_for[-1] if found is None and waited_for else describe(found)
        now = time.monotonic()
        if not waited_for or waited_for[-1] != current or last_notice is None or now - last_notice >= notice_seconds:
            print(f"{label}: waiting for {current}.", file=stream, flush=True)
            last_notice = now
            if not waited_for or waited_for[-1] != current:
                waited_for.append(current)
        time.sleep(poll)
    marker = lock.with_name(lock.name + RELEASED_SUFFIX)
    try:
        released_at = float(marker.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        released_at = None
    if waited_for:
        print(f"{label}: started after waiting.", file=stream, flush=True)
    try:
        yield {"waited": bool(waited_for), "waitedFor": waited_for, "releasedAt": released_at}
    finally:
        try:
            marker.write_text(f"{time.time()}\n", encoding="utf-8")
        except OSError:
            pass
        release(lock, token)


@contextmanager
def slot(
    directory: Path, count: int, poll: float = 0.5, patience: float = RELEASE_PATIENCE_SECONDS
) -> Iterator[int | None]:
    """Hold one of `count` slot locks in `directory`; yield its index, or None without a budget (`count` 0).

    Slots have no age limit: a unit test may legitimately run for an hour, and
    a killed holder's slot frees itself because its process no longer runs.
    """
    if count <= 0:
        yield None
        return
    holder = {"purpose": "cpu-slot"}
    refusals: dict[str, float] = {}
    while True:
        for index in range(count):
            lock = directory / f"slot-{index}.lock"
            token = acquire(lock, holder, None, patience, refusals)
            if token is None:
                continue
            try:
                yield index
            finally:
                release(lock, token)
            return
        time.sleep(poll)
