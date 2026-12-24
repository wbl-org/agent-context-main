#!/usr/bin/env python3
"""Whether this machine has room for one more agent session or a heavy test suite.

Reads the available memory (on Windows, never more than the memory the commit
limit still allows: at that limit programs fail while physical memory remains),
the free disk space of each `--path` (the user's home folder by default, where
the agent clients and T3 Code keep their state) and the running agent sessions: Claude Code and Codex processes whose
parent is not a process of the same program, whether or not they hold a session
lease. A session's own helper processes (a Claude Code `rg` search server runs
from its own executable) and the Claude desktop app are not counted. The Codex
threads of one app server count as one session, and a Codex desktop app adds
its own `codex` process, so the count is an estimate.

`check` passes when the available memory and the free disk of every path are at
least the floors of `--kind` and, for `--kind session`, the running sessions are
fewer than the machine cap of `delivery_sessions.py` (logical CPUs and total
memory per session), so one more still fits. A value that cannot be read is
reported unknown and never fails the check by itself.

When it fails, start nothing new on this machine: start the work on the linked
machine with the most room, or wait ([rule](../docs/delegation-context.md#machine-load)).
Nothing here stops, starts or slows a session.

Usage:
  python scripts/machine_load.py check [--kind session|suite] [--path DIR] [--json]

Exit status: 0 room; 1 low; 2 invalid input.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

GIB = float(1 << 30)
GIB_PER_SESSION = 4.0
CPUS_PER_SESSION = 2
# Floors in GiB: available memory and free disk each kind of work needs before it starts.
FLOORS = {
    "session": {"memory": GIB_PER_SESSION, "disk": 10.0},
    "suite": {"memory": 6.0, "disk": 10.0},
}
AGENT_PROGRAMS = ("claude", "codex")
# The Claude desktop app's executables share the `claude` name with Claude Code but are not sessions.
CLAUDE_DESKTOP_MARKERS = ("anthropicclaude", "\\windowsapps\\", "/windowsapps/", ".app/contents/macos/")


def _windows_memory_status():
    """The `GlobalMemoryStatusEx` reading, None when the call fails."""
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
    return status if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else None


def memory_reading() -> tuple[tuple[float | None, float | None], tuple[float | None, float | None] | None]:
    """(memory_gib(), Windows (limit, available) commit in GiB) from one reading; the commit is None when not on Windows.

    One reading keeps the two pairs consistent, so a commit equal to the available memory means the commit limit binds.
    """
    if os.name != "nt":
        return memory_gib(), None
    status = _windows_memory_status()
    if not status:
        return (None, None), (None, None)
    return (status.total / GIB, min(status.available, status.availablePage) / GIB), (status.totalPage / GIB, status.availablePage / GIB)


def memory_gib() -> tuple[float | None, float | None]:
    """(total physical, available) memory in GiB, None when unknown; available is capped by the Windows commit limit."""
    if os.name == "nt":
        return memory_reading()[0]
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        values = {}
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            name, _, rest = line.partition(":")
            if rest.strip().endswith("kB"):
                values[name] = int(rest.split()[0]) * 1024 / GIB
        return values.get("MemTotal"), values.get("MemAvailable")
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / GIB, None
    except (AttributeError, OSError, ValueError):
        return None, None


def disk_free_gib(path: Path) -> float | None:
    """Free space in GiB of the volume holding `path`, None when unreadable."""
    try:
        return shutil.disk_usage(path).free / GIB
    except OSError:
        return None


def _windows_processes() -> list[tuple[int, int, str, str]]:
    """(pid, parent pid, executable name, full image path or '') of every process, from a Toolhelp snapshot."""
    from ctypes import wintypes

    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD), ("priority", ctypes.c_long), ("flags", wintypes.DWORD),
            ("name", ctypes.c_wchar * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.OpenProcess.restype = wintypes.HANDLE
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    if snapshot in (None, wintypes.HANDLE(-1).value):
        raise OSError(ctypes.get_last_error(), "process snapshot refused")
    rows = []
    try:
        entry = ProcessEntry()
        entry.size = ctypes.sizeof(ProcessEntry)
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            rows.append((entry.pid, entry.parent, entry.name))
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    result = []
    for pid, parent, name in rows:
        image = ""
        if _program(name) in AGENT_PROGRAMS:
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if handle:
                buffer = ctypes.create_unicode_buffer(32768)
                size = wintypes.DWORD(len(buffer))
                if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                    image = buffer.value
                kernel32.CloseHandle(handle)
        result.append((pid, parent, name, image))
    return result


def _posix_processes() -> list[tuple[int, int, str, str]]:
    output = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,comm="], capture_output=True, text=True,
                            check=True, timeout=30).stdout
    result = []
    for line in output.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            command = parts[2].strip()
            result.append((int(parts[0]), int(parts[1]), os.path.basename(command), command if "/" in command else ""))
    return result


def list_processes() -> list[tuple[int, int, str, str]]:
    """(pid, parent pid, executable name, image path or '') of every process on this machine."""
    return _windows_processes() if os.name == "nt" else _posix_processes()


def _program(name: str) -> str:
    lowered = name.lower()
    return lowered[:-4] if lowered.endswith(".exe") else lowered


def agent_sessions(processes: list[tuple[int, int, str, str]]) -> dict:
    """Running Claude Code and Codex sessions among `processes`, by program.

    A process counts when its program is an agent, its image is not a desktop app, and its parent
    is not a process of the same image (or, without an image path, of the same program).
    """
    by_pid = {pid: (name, image) for pid, _, name, image in processes}
    counts = {program: 0 for program in AGENT_PROGRAMS}
    for _, parent, name, image in processes:
        program = _program(name)
        if program not in AGENT_PROGRAMS or (
                program == "claude" and any(marker in image.lower() for marker in CLAUDE_DESKTOP_MARKERS)):
            continue
        parent_name, parent_image = by_pid.get(parent, ("", ""))
        same = (image and parent_image and image.lower() == parent_image.lower()) or (
            not (image and parent_image) and _program(parent_name) == program)
        if not same:
            counts[program] += 1
    return counts


def machine_cap(cpus: int | None, total_memory: float | None) -> int | None:
    """Sessions this machine runs at once: logical CPUs and total memory per session, as in delivery_sessions.py."""
    bounds = []
    if cpus:
        bounds.append(max(1, cpus // CPUS_PER_SESSION))
    if total_memory:
        bounds.append(max(1, int(total_memory // GIB_PER_SESSION)))
    return min(bounds) if bounds else None


def running_sessions() -> tuple[int | None, dict | None, str | None]:
    """(total, per program, error) of the running agent sessions; the total is None when the process list is unreadable."""
    try:
        counts = agent_sessions(list_processes())
    except (OSError, ValueError, subprocess.SubprocessError, AttributeError) as error:
        return None, None, f"process list unreadable ({error})"
    return sum(counts.values()), counts, None


def check(kind: str, memory: tuple[float | None, float | None], disks: dict[str, float | None],
          sessions: tuple[int | None, dict | None, str | None], cpus: int | None,
          commit: tuple[float | None, float | None] | None = None) -> dict:
    """Whether one more `kind` of work fits, with every value read and the reasons it does not.

    `commit` is the Windows (limit, available) commit, which names the limit a low memory reached;
    None elsewhere adds no commit value.
    """
    if kind not in FLOORS:
        raise ValueError(f"unknown kind {kind!r}")
    floors = FLOORS[kind]
    total, available = memory
    limit, committable = commit if commit is not None else (None, None)
    running, programs, session_error = sessions
    cap = machine_cap(cpus, total)
    low, unknown = [], []
    if available is None:
        unknown.append("available memory")
    elif available < floors["memory"]:
        reason = f"available memory {available:.1f} GiB is under {floors['memory']:g} GiB"
        if committable is not None:
            reason += (": the Windows commit limit is nearly reached" + (f" ({limit:.1f} GiB)" if limit else "")
                       if committable <= available else ": physical memory is nearly used up")
        low.append(reason)
    if commit is not None and committable is None and available is not None:
        unknown.append("available commit")
    for path, free in disks.items():
        if free is None:
            unknown.append(f"free disk of {path}")
        elif free < floors["disk"]:
            low.append(f"free disk {free:.1f} GiB of {path} is under {floors['disk']:g} GiB")
    if kind == "session":
        if running is None:
            unknown.append(session_error or "running sessions")
        elif cap is None:
            unknown.append("machine cap")
        elif running >= cap:
            low.append(f"{running} running agent sessions fill the machine cap of {cap}")
    report = {
        "kind": kind,
        "room": not low,
        "low": low,
        "unknown": unknown,
        "memoryTotalGiB": round(total, 1) if total else None,
        "memoryAvailableGiB": round(available, 1) if available is not None else None,
        "diskFreeGiB": {path: round(free, 1) if free is not None else None for path, free in disks.items()},
        "runningSessions": running,
        "runningByProgram": programs,
        "machineCap": cap,
        "cpus": cpus,
        "floors": floors,
    }
    if commit is not None:
        report["commitLimitGiB"] = round(limit, 1) if limit else None
        report["commitAvailableGiB"] = round(committable, 1) if committable is not None else None
    return report


def render(report: dict) -> str:
    disks = ", ".join(f"{path} {free if free is not None else 'unknown'} GiB" for path, free in report["diskFreeGiB"].items())
    lines = [
        f"{'Room' if report['room'] else 'Low'} for one more {report['kind']}",
        f"  memory {report['memoryAvailableGiB']} of {report['memoryTotalGiB']} GiB available (floor {report['floors']['memory']:g})",
        f"  free disk {disks} (floor {report['floors']['disk']:g})",
    ]
    if "commitLimitGiB" in report:
        lines.append("  Windows commit unknown" if report["commitAvailableGiB"] is None else
                     f"  Windows commit {report['commitAvailableGiB']} of {report['commitLimitGiB']} GiB available (caps the available memory)")
    lines += [
        f"  running agent sessions {report['runningSessions'] if report['runningSessions'] is not None else 'unknown'}"
        + (f" {report['runningByProgram']}" if report["runningByProgram"] else "")
        + f", machine cap {report['machineCap']} ({report['cpus']} CPUs)",
    ]
    lines += [f"  low: {reason}" for reason in report["low"]]
    lines += [f"  unknown: {item}" for item in report["unknown"]]
    if not report["room"]:
        lines.append("  next: start it on the linked machine with the most room, or wait; never stop a running session for load")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    checker = commands.add_parser("check", help="Whether one more session or heavy suite fits on this machine")
    checker.add_argument("--kind", choices=sorted(FLOORS), default="session", help="session (default): a new session or delegated task; suite: a heavy test suite or build")
    checker.add_argument("--path", type=Path, action="append", help="Folder whose volume needs free disk (repeatable; default: the home folder)")
    checker.add_argument("--json", action="store_true", help="Print JSON")
    arguments = parser.parse_args(argv)
    paths = arguments.path or [Path.home()]
    memory, commit = memory_reading()
    report = check(arguments.kind, memory, {str(path): disk_free_gib(path) for path in paths},
                   running_sessions(), os.cpu_count(), commit)
    print(json.dumps(report, indent=2) if arguments.json else render(report))
    return 0 if report["room"] else 1


if __name__ == "__main__":
    sys.exit(main())
