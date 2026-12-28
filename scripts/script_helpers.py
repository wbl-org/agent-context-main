#!/usr/bin/env python3
"""Helpers that several Agent Context scripts share: UTC time, text values, JSON files, links, child processes, and Git.

Import from here instead of copying a helper into another script. Each Git
helper takes the calling script's exception class as `error`, so a failure keeps
the type that script's callers catch. Git runs in text mode, decoded as UTF-8
with replacement; a script that needs Git's raw bytes (a lone carriage return
inside a line) keeps its own byte-mode runner. The GitHub CLI belongs to
`github_api.py`.
"""

from __future__ import annotations

import errno
import json
import locale
import os
import queue
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO

FULL_COMMIT = re.compile(r"[0-9a-f]{40}")
GIT_TIMEOUT_SECONDS = 120
NETWORK_GIT_TIMEOUT_SECONDS = 120
_CLEANUP_TIMEOUT = 5
_SCOPE_ROOT = "_AGENT_CONTEXT_COMMAND_ROOT"
_SCOPE_PARENT = "_AGENT_CONTEXT_COMMAND_SCOPE"


class ProcessTreeCleanupError(OSError):
    """A timed-out command whose process tree could not be confirmed stopped."""


class GitImageVerificationError(OSError):
    """The Windows detached Git identity verifier could not complete."""


class CommandExecutableNotFound(FileNotFoundError):
    """The child executable could not be started, rather than registry I/O failing."""


def _start_process(command, **options):
    try:
        return subprocess.Popen(command, **options)
    except FileNotFoundError as exc:
        raise CommandExecutableNotFound(*exc.args) from exc


def utc_timestamp() -> str:
    """The current UTC time as `YYYY-MM-DDTHH:MM:SSZ`."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def has_text(value: object) -> bool:
    """Whether `value` is a string holding something other than whitespace."""
    return isinstance(value, str) and bool(value.strip())


def write_json(path: Path, data: object) -> None:
    """Write `data` as indented JSON through a temporary file, so a reader never sees a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(data, indent=2) + "\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def kill_tree(process: subprocess.Popen, *, timeout: float | None = None) -> None:
    """Kill the isolated process tree; optionally bound both cleanup operations."""
    try:
        if os.name == "nt":
            completed = subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=timeout,
            )
            if timeout is not None and completed.returncode != 0:
                raise OSError(f"taskkill could not terminate process tree {process.pid}")
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    finally:
        process.kill()
        process.wait(timeout=timeout)


@contextmanager
def _registry_lock(root: Path):
    """Serialize nested launches and cancellation, without an unbounded lock wait."""
    import fcntl

    with (root / ".lock").open("r+") as stream:
        deadline = time.monotonic() + _CLEANUP_TIMEOUT
        while True:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise OSError("timed out acquiring bounded-command registry lock")
                time.sleep(0.01)
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


@contextmanager
def _command_registry():
    """An inherited registry belongs only to the launched process group.

    A deliberately detached service has a different process group and starts
    its own registry even if it inherited the original environment.
    """
    if os.name == "nt":
        yield None, None
        return
    inherited_root = os.environ.get(_SCOPE_ROOT)
    inherited_parent = os.environ.get(_SCOPE_PARENT)
    if inherited_root is not None or inherited_parent is not None:
        if not inherited_root or not inherited_parent:
            raise OSError("incomplete inherited bounded-command registry metadata")
        root, parent = Path(inherited_root), Path(inherited_parent)
        if not root.is_absolute() or not parent.is_relative_to(root) or ".." in parent.parts:
            raise OSError("invalid inherited bounded-command registry path")
        try:
            with _registry_lock(root):
                group = int((parent / ".group").read_text(encoding="ascii"))
                if group <= 1:
                    raise ValueError("invalid process group")
        except (OSError, ValueError) as exc:
            raise OSError(f"cannot verify inherited bounded-command registry ownership: {exc}") from exc
        if group == os.getpgrp():
            yield root, parent
            return
        # Only a verified group mismatch permits a detached command to own a new registry.
    with tempfile.TemporaryDirectory(prefix="ac-command-") as directory:
        root = Path(directory)
        (root / ".lock").touch()
        yield root, None


def _retire_scope(root: Path, scope: Path) -> None:
    """Remove only empty completed nested scopes, never a live descendant."""
    while scope != root:
        try:
            scope.rmdir()
        except OSError as exc:
            if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                return
            if exc.errno != errno.ENOENT:
                raise
        scope = scope.parent


def _launch_registered(root: Path, parent: Path | None, command: list[str] | str, *, env, **options):
    """Launch and record a group transactionally under the cancellation lock."""
    with _registry_lock(root):
        scope = root if parent is None else Path(tempfile.mkdtemp(prefix="child-", dir=parent))
        child_env = dict(os.environ if env is None else env)
        child_env.update({_SCOPE_ROOT: str(root), _SCOPE_PARENT: str(scope)})
        record = scope / ".group"
        process = None
        try:
            with record.open("w", encoding="ascii") as stream:
                process = _start_process(command, env=child_env, **options)
                stream.write(str(process.pid))
                stream.flush()
        except BaseException:
            if process is not None:
                # Do not discard the record if termination itself fails.
                try:
                    kill_tree(process, timeout=_CLEANUP_TIMEOUT)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise ProcessTreeCleanupError(f"could not terminate unregistered group {process.pid}: {exc}") from exc
            record.unlink(missing_ok=True)
            _retire_scope(root, scope)
            raise
        return process, scope


def _cancel_registered(root: Path, scope: Path, process: subprocess.Popen) -> None:
    """Attempt every registered group and always terminate/reap our direct child."""
    failures = []
    direct_attempted = False
    try:
        with _registry_lock(root):
            try:
                records = sorted(scope.rglob(".group"), key=lambda path: len(path.parts), reverse=True)
                for record in records:
                    if record.parent == scope:
                        continue
                    try:
                        group = int(record.read_text(encoding="ascii"))
                        if group <= 1 or group == os.getpgrp():
                            raise OSError("invalid nested bounded-command process group")
                        try:
                            os.killpg(group, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        record.unlink()
                        _retire_scope(root, record.parent)
                    except (OSError, ValueError) as exc:
                        failures.append(f"{record}: {exc}")
            finally:
                direct_attempted = True
                kill_tree(process, timeout=_CLEANUP_TIMEOUT)
            (scope / ".group").unlink(missing_ok=True)
            _retire_scope(root, scope)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        failures.append(str(exc))
    finally:
        if not direct_attempted:
            try:
                kill_tree(process, timeout=_CLEANUP_TIMEOUT)
            except (OSError, subprocess.TimeoutExpired) as exc:
                failures.append(str(exc))
    if failures:
        raise ProcessTreeCleanupError("; ".join(failures))



def _groups_active(groups: list[int]) -> bool:
    """Check registered groups with at most one Linux process-table walk."""
    remaining = set()
    for group in groups:
        try:
            os.killpg(group, 0)
        except ProcessLookupError:
            continue
        except PermissionError:
            return True
        remaining.add(group)
    if not remaining:
        return False
    if not sys.platform.startswith("linux"):
        return True

    found = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            # The comm field can contain spaces and parentheses.
            fields = (entry / "stat").read_text(errors="replace").rsplit(")", 1)[1].split()
            group = int(fields[2])
            if group in remaining:
                found.add(group)
                if fields[0] not in ("Z", "X"):
                    return True
        except (OSError, ValueError, IndexError):
            continue
    # No identifiable member is not proof of completion (e.g. restricted procfs).
    for group in remaining - found:
        try:
            os.killpg(group, 0)
        except ProcessLookupError:
            continue
        except PermissionError:
            return True
        return True
    return False


def _wait_registered(root: Path, scope: Path, process, command, timeout, deadline) -> None:
    """Keep registry ownership until all attached groups have completed."""
    while True:
        with _registry_lock(root):
            records = list(scope.rglob(".group"))
            if scope / ".group" not in records:
                raise OSError("bounded-command registry lost its owning group")
            groups = [int(record.read_text(encoding="ascii")) for record in records]
            if any(group <= 1 or group == os.getpgrp() for group in groups):
                raise OSError("invalid bounded-command process group")
            if not _groups_active(groups):
                for record in sorted(records, key=lambda path: len(path.parts), reverse=True):
                    record.unlink(missing_ok=True)
                    _retire_scope(root, record.parent)
                return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(command, timeout)
        time.sleep(min(0.05, remaining))


def _same_git_executable(installed: Path, candidate: Path) -> bool:
    """Accept an installed hard link or byte-identical copy, not a name match."""
    try:
        if not installed.is_file() or not candidate.is_file():
            return False
        if os.path.samefile(installed, candidate):
            return True
        if installed.stat().st_size != candidate.stat().st_size:
            return False
        with installed.open("rb") as original, candidate.open("rb") as copy:
            while True:
                block = original.read(65536)
                if block != copy.read(65536):
                    return False
                if not block:
                    return True
    except OSError:
        return False


def _git_executable_hint(command) -> list[str]:
    """Return only the optional explicit Git executable, never its arguments."""
    if isinstance(command, list) and command and os.path.basename(command[0]).lower() in ("git", "git.exe"):
        return [command[0]]
    return []


def _git_windows_images(command, env) -> set[str]:
    """Recognize Git for Windows' installed executable and verified exec copies."""
    path = None if env is None else next((value for key, value in env.items() if key.upper() == "PATH"), os.defpath)
    names = ["git", *_git_executable_hint(command)]
    images = set()
    seen_executables = set()
    seen_prefixes = set()
    architectures = ("mingw64", "mingw32", "ucrt64")
    for name in dict.fromkeys(names):
        executable = shutil.which(name, path=path)
        if executable is None or Path(executable).name.lower() != "git.exe":
            continue
        resolved = Path(os.path.abspath(executable))
        identity = os.path.normcase(str(resolved))
        if identity in seen_executables:
            continue
        seen_executables.add(identity)
        images.add(identity)
        if resolved.parent.name.lower() not in ("cmd", "bin"):
            continue
        parent = resolved.parent.parent
        if parent.name.lower() in architectures:
            # PATH can point directly to an architecture-specific binary.
            prefixes = [parent]
        else:
            # The cmd/bin entry points can be wrappers for the actual binary.
            for directory in ("cmd", "bin"):
                sibling = parent / directory / "git.exe"
                if sibling.is_file():
                    images.add(os.path.normcase(str(sibling)))
            prefixes = [parent / architecture for architecture in architectures]
        for prefix in prefixes:
            identity = os.path.normcase(str(prefix))
            if identity in seen_prefixes:
                continue
            seen_prefixes.add(identity)
            installed = prefix / "bin" / "git.exe"
            if not installed.is_file():
                continue
            images.add(os.path.normcase(str(installed)))
            # Internal Git launches search the exec directory first. Trust its
            # git.exe only when it is the same installed binary (link or copy).
            internal = prefix / "libexec" / "git-core" / "git.exe"
            if _same_git_executable(installed, internal):
                images.add(os.path.normcase(str(internal)))
    return images


def _is_fsmonitor_daemon_arguments(arguments: list[str]) -> bool:
    """Match Git's own background launch, not a foreground daemon or a hook."""
    return (len(arguments) == 5
            and arguments[1:4] == ["fsmonitor--daemon", "run", "--detach"]
            and re.fullmatch(r"--ipc-threads=[0-9]+", arguments[4]) is not None)


# The worker loads this same module, including when shipped as a standalone skill.
# Only Git resolution runs there; the supervisor alone owns job release/cancellation.
_GIT_IMAGE_WORKER = (
    "import json, runpy, sys; "
    "command, env = json.load(sys.stdin); "
    "resolve = runpy.run_path(sys.argv[1])['_git_windows_images']; "
    "json.dump(sorted(resolve(command, env)), sys.stdout)"
)


class _WindowsJob:
    """Assign a suspended child to a job before it can spawn descendants.

    When permitted, explicit CREATE_BREAKAWAY_FROM_JOB services can leave the job. Git for
    Windows' fsmonitor daemon instead inherits the job despite disconnecting
    its standard handles. On normal completion, only that verified detached
    Git command may remain; ordinary descendants still have to finish.
    """

    def __init__(self, *, allow_breakaway: bool = True):
        import ctypes as ct
        from ctypes import wintypes as wt

        self.ct = ct
        self.kernel = ct.WinDLL("kernel32", use_last_error=True)

        def api(name, result, *args):
            function = getattr(self.kernel, name)
            function.restype = result
            function.argtypes = args
            return function

        class BasicLimits(ct.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ct.c_int64), ("PerJobUserTimeLimit", ct.c_int64),
                ("LimitFlags", wt.DWORD), ("MinimumWorkingSetSize", ct.c_size_t),
                ("MaximumWorkingSetSize", ct.c_size_t), ("ActiveProcessLimit", wt.DWORD),
                ("Affinity", ct.c_size_t), ("PriorityClass", wt.DWORD), ("SchedulingClass", wt.DWORD),
            ]

        class ExtendedLimits(ct.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimits), ("IoInfo", ct.c_uint64 * 6),
                ("ProcessMemoryLimit", ct.c_size_t), ("JobMemoryLimit", ct.c_size_t),
                ("PeakProcessMemoryUsed", ct.c_size_t), ("PeakJobMemoryUsed", ct.c_size_t),
            ]

        class Accounting(ct.Structure):
            _fields_ = [
                ("TotalUserTime", ct.c_int64), ("TotalKernelTime", ct.c_int64),
                ("ThisPeriodTotalUserTime", ct.c_int64), ("ThisPeriodTotalKernelTime", ct.c_int64),
                ("TotalPageFaultCount", wt.DWORD), ("TotalProcesses", wt.DWORD),
                ("ActiveProcesses", wt.DWORD), ("TotalTerminatedProcesses", wt.DWORD),
            ]

        class ThreadEntry(ct.Structure):
            _fields_ = [
                ("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ThreadID", wt.DWORD),
                ("th32OwnerProcessID", wt.DWORD), ("tpBasePri", wt.LONG),
                ("tpDeltaPri", wt.LONG), ("dwFlags", wt.DWORD),
            ]

        class ProcessIds(ct.Structure):
            _fields_ = [
                ("NumberOfAssignedProcesses", wt.DWORD),
                ("NumberOfProcessIdsInList", wt.DWORD),
                ("ProcessIdList", ct.c_size_t * 256),
            ]

        class UnicodeString(ct.Structure):
            _fields_ = [("Length", wt.USHORT), ("MaximumLength", wt.USHORT), ("Buffer", ct.c_void_p)]

        self.Accounting = Accounting
        self.ThreadEntry = ThreadEntry
        self.ProcessIds = ProcessIds
        self.UnicodeString = UnicodeString
        self.git_images = None
        self.command = None
        self.env = None
        self.close_handle = api("CloseHandle", wt.BOOL, wt.HANDLE)
        self.assign = api("AssignProcessToJobObject", wt.BOOL, wt.HANDLE, wt.HANDLE)
        self.query = api("QueryInformationJobObject", wt.BOOL, wt.HANDLE, wt.INT, ct.c_void_p, wt.DWORD, ct.c_void_p)
        self.terminate = api("TerminateJobObject", wt.BOOL, wt.HANDLE, wt.UINT)
        self.open_process = api("OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
        self.in_job = api("IsProcessInJob", wt.BOOL, wt.HANDLE, wt.HANDLE, ct.POINTER(wt.BOOL))
        self.image_name = api("QueryFullProcessImageNameW", wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPWSTR, ct.POINTER(wt.DWORD))
        self.local_free = api("LocalFree", ct.c_void_p, ct.c_void_p)
        self.snapshot = api("CreateToolhelp32Snapshot", wt.HANDLE, wt.DWORD, wt.DWORD)
        self.thread_first = api("Thread32First", wt.BOOL, wt.HANDLE, ct.POINTER(ThreadEntry))
        self.thread_next = api("Thread32Next", wt.BOOL, wt.HANDLE, ct.POINTER(ThreadEntry))
        self.open_thread = api("OpenThread", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
        self.resume_thread = api("ResumeThread", wt.DWORD, wt.HANDLE)
        # Not documented by Microsoft, so `_resume` does without it when it is missing or fails.
        self.resume_process = getattr(ct.WinDLL("ntdll"), "NtResumeProcess", None)
        if self.resume_process is not None:
            self.resume_process.restype = wt.LONG
            self.resume_process.argtypes = (wt.HANDLE,)
        create = api("CreateJobObjectW", wt.HANDLE, ct.c_void_p, wt.LPCWSTR)
        self.configure = api("SetInformationJobObject", wt.BOOL, wt.HANDLE, wt.INT, ct.c_void_p, wt.DWORD)
        self.handle = create(None, None)
        if not self.handle:
            raise ct.WinError(ct.get_last_error())
        self.limits = ExtendedLimits()
        self.limits.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        if allow_breakaway:
            self.limits.BasicLimitInformation.LimitFlags |= 0x0800  # BREAKAWAY_OK
        if not self.configure(self.handle, 9, ct.byref(self.limits), ct.sizeof(self.limits)):
            error = ct.WinError(ct.get_last_error())
            self.close_handle(self.handle)
            raise error

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close_handle(self.handle)

    def _resume(self, pid: int, handle) -> None:
        """Start the suspended process `pid`, opened as `handle` with PROCESS_SUSPEND_RESUME.

        `NtResumeProcess` takes the process itself. Finding its thread instead means listing every thread of the
        system, which takes longer than most commands, so that is only the fallback.
        """
        if self.resume_process is not None and self.resume_process(handle) >= 0:
            return
        ct = self.ct
        snapshot = self.snapshot(0x00000004, 0)  # TH32CS_SNAPTHREAD
        if snapshot == ct.c_void_p(-1).value:
            raise ct.WinError(ct.get_last_error())
        try:
            entry = self.ThreadEntry()
            entry.dwSize = ct.sizeof(entry)
            available = self.thread_first(snapshot, ct.byref(entry))
            while available:
                if entry.th32OwnerProcessID == pid:
                    thread = self.open_thread(0x0002, False, entry.th32ThreadID)  # THREAD_SUSPEND_RESUME
                    if not thread:
                        raise ct.WinError(ct.get_last_error())
                    try:
                        if self.resume_thread(thread) != 1:
                            raise OSError("could not resume the suspended command thread")
                        return
                    finally:
                        self.close_handle(thread)
                entry.dwSize = ct.sizeof(entry)
                available = self.thread_next(snapshot, ct.byref(entry))
            raise OSError("could not locate the suspended command thread")
        finally:
            self.close_handle(snapshot)

    def launch(self, command, **options):
        self.command = command
        self.env = options.get("env")
        return self._launch_member(command, **options)

    def _launch_member(self, command, **options):
        options["creationflags"] |= 0x00000004  # CREATE_SUSPENDED
        process = _start_process(command, **options)
        try:
            handle = self.open_process(0x0800 | 0x0100 | 0x0001, False, process.pid)  # SUSPEND_RESUME | SET_QUOTA | TERMINATE
            if not handle:
                raise self.ct.WinError(self.ct.get_last_error())
            try:
                if not self.assign(self.handle, handle):
                    raise self.ct.WinError(self.ct.get_last_error())
                self._resume(process.pid, handle)
            finally:
                self.close_handle(handle)
            return process
        except BaseException as launch_error:
            try:
                process.kill()
                process.wait(timeout=_CLEANUP_TIMEOUT)
            except (OSError, subprocess.TimeoutExpired) as cleanup_error:
                raise ProcessTreeCleanupError(
                    f"command did not start; process-tree cleanup failed: {cleanup_error}"
                ) from launch_error
            raise

    def _active(self) -> bool:
        info = self.Accounting()
        if not self.query(self.handle, 1, self.ct.byref(info), self.ct.sizeof(info), None):
            raise self.ct.WinError(self.ct.get_last_error())
        return bool(info.ActiveProcesses)

    def _process_ids(self) -> set[int] | None:
        info = self.ProcessIds()
        if not self.query(self.handle, 3, self.ct.byref(info), self.ct.sizeof(info), None):
            return None  # An incomplete list is never evidence of a detached-only job.
        if info.NumberOfAssignedProcesses != info.NumberOfProcessIdsInList:
            return None
        if info.NumberOfProcessIdsInList > len(info.ProcessIdList):
            return None
        return set(info.ProcessIdList[:info.NumberOfProcessIdsInList])

    def _detached_git_image(self, pid: int) -> str | None:
        from ctypes import wintypes as wt

        ct = self.ct
        handle = self.open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            member = wt.BOOL()
            if not self.in_job(handle, self.handle, ct.byref(member)) or not member.value:
                return None
            image = ct.create_unicode_buffer(32768)
            length = wt.DWORD(len(image))
            if not self.image_name(handle, 0, image, ct.byref(length)):
                return None
            if os.path.basename(image.value).lower() != "git.exe":
                return None

            # ProcessCommandLineInformation returns a UNICODE_STRING in the
            # supplied buffer on supported Windows versions. Fail closed on
            # inaccessible processes, unsupported APIs or malformed data.
            query = ct.WinDLL("ntdll").NtQueryInformationProcess
            query.restype = wt.LONG
            query.argtypes = [wt.HANDLE, wt.ULONG, ct.c_void_p, wt.ULONG, ct.POINTER(wt.ULONG)]
            buffer = ct.create_string_buffer(131072)
            returned = wt.ULONG()
            if query(handle, 60, buffer, ct.sizeof(buffer), ct.byref(returned)) != 0:
                return None
            value = self.UnicodeString.from_buffer(buffer)
            start = ct.addressof(buffer)
            if (not value.Buffer or not value.Length or value.Length % ct.sizeof(ct.c_wchar)
                    or value.Length > value.MaximumLength
                    or not start <= value.Buffer <= start + ct.sizeof(buffer) - value.Length):
                return None
            command_line = ct.wstring_at(value.Buffer, value.Length // ct.sizeof(ct.c_wchar))
            if "\0" in command_line:
                return None
            split = ct.WinDLL("shell32").CommandLineToArgvW
            split.restype = ct.POINTER(wt.LPWSTR)
            split.argtypes = [wt.LPCWSTR, ct.POINTER(ct.c_int)]
            count = ct.c_int()
            argv = split(command_line, ct.byref(count))
            if not argv:
                return None
            try:
                if _is_fsmonitor_daemon_arguments([argv[index] for index in range(count.value)]):
                    return os.path.normcase(image.value)
                return None
            finally:
                self.local_free(ct.cast(argv, ct.c_void_p))
        except (OSError, AttributeError, ValueError):
            return None
        finally:
            self.close_handle(handle)

    def _resolve_git_images(self, command, timeout, deadline) -> set[str]:
        """Resolve executable identity in a cancellable member of this job."""
        if deadline <= time.monotonic():
            raise subprocess.TimeoutExpired(command, timeout)
        # Only PATH is used by the resolver. Do not put environment values on
        # the worker command line or copy unrelated environment secrets.
        env = None if self.env is None else {
            "PATH": next((value for key, value in self.env.items() if key.upper() == "PATH"), os.defpath)
        }
        with tempfile.TemporaryFile() as request, tempfile.TemporaryFile() as output:
            request.write(json.dumps([_git_executable_hint(self.command), env]).encode("ascii"))
            request.seek(0)
            try:
                worker = self._launch_member(
                    [sys.executable, "-I", "-B", "-c", _GIT_IMAGE_WORKER, os.path.abspath(__file__)],
                    stdin=request, stdout=output, stderr=subprocess.DEVNULL, creationflags=0,
                )
            except ProcessTreeCleanupError:
                raise
            except OSError:
                raise GitImageVerificationError("Windows Git identity verifier could not start") from None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                worker.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                # The outer cancellation path terminates the entire job,
                # including a worker blocked in filesystem I/O.
                raise subprocess.TimeoutExpired(command, timeout) from None
            if deadline <= time.monotonic():
                raise subprocess.TimeoutExpired(command, timeout)
            if worker.returncode != 0:
                raise GitImageVerificationError("Windows Git identity verifier exited unsuccessfully")
            try:
                output.seek(0)
                images = json.load(output)
            except (ValueError, OSError):
                raise GitImageVerificationError("Windows Git identity verifier returned an invalid response") from None
            if not isinstance(images, list) or not all(isinstance(image, str) and image for image in images):
                raise GitImageVerificationError("Windows Git identity verifier returned an invalid response")
            return set(images)

    def _release_detached_git(self, command, timeout, deadline) -> bool:
        pids = self._process_ids()
        if not pids:
            return False
        images = {self._detached_git_image(pid) for pid in pids}
        if None in images:
            return False
        if self.git_images is None:
            self.git_images = self._resolve_git_images(command, timeout, deadline)
        if not images.issubset(self.git_images):
            return False
        # Never release while an ordinary member remains or the snapshot changes.
        if self._process_ids() != pids:
            return False
        if deadline <= time.monotonic():
            raise subprocess.TimeoutExpired(command, timeout)
        self.limits.BasicLimitInformation.LimitFlags &= ~0x2000  # Clear KILL_ON_JOB_CLOSE.
        if not self.configure(self.handle, 9, self.ct.byref(self.limits), self.ct.sizeof(self.limits)):
            raise self.ct.WinError(self.ct.get_last_error())
        return True

    def wait(self, command, timeout, deadline, *, preserve_fsmonitor=False) -> None:
        while self._active():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            if preserve_fsmonitor and self._release_detached_git(command, timeout, deadline):
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            time.sleep(min(0.05, remaining))
        if preserve_fsmonitor and deadline <= time.monotonic():
            raise subprocess.TimeoutExpired(command, timeout)

    def cancel(self, process) -> None:
        # The root and job must both be empty, even if termination raced with an exit.
        deadline = time.monotonic() + _CLEANUP_TIMEOUT
        self.terminate(self.handle, 1)
        process.wait(timeout=max(0, deadline - time.monotonic()))
        self.wait(process.args, _CLEANUP_TIMEOUT, deadline)


def run_bounded(
    command: list[str] | str,
    *,
    timeout: float = GIT_TIMEOUT_SECONDS,
    stdin: int | None = None,
    env: dict[str, str] | None = None,
    merge_output: bool = False,
    inherit_output: bool = False,
    cwd: Path | str | None = None,
    shell: bool = False,
    input_data: bytes | str | None = None,
    binary: bool = False,
    stdout_file: BinaryIO | None = None,
    allow_windows_breakaway: bool = True,
) -> subprocess.CompletedProcess:
    """Run an isolated process with file-backed output and bounded tree cleanup.

    Files avoid waiting for EOF from an inherited pipe, including on Windows.
    Optional input is file-backed too; binary output preserves exact bytes.
    A caller-owned stdout_file lets large binary responses be parsed from disk
    after the child exits, rather than loaded into memory.
    The original deadline covers attached descendants even after the direct
    process exits. A timeout is reported only after attempting tree cleanup.
    On Windows, a verified detached Git fsmonitor service can outlive normal
    completion; timeout/cancellation never releases an active job.
    Callers requiring all Windows descendants to stay in the job can disable
    explicit process breakaway.
    On POSIX, nested bounded invocations register their isolated process groups
    with their outer owner, so its deadline also cancels active nested runners.
    """
    if not 0 < timeout < float("inf"):
        raise ValueError("command timeout must be positive and finite")
    if stdout_file is not None and (inherit_output or not binary):
        raise ValueError("stdout_file requires binary output without inheritance")
    options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    windows_job = _WindowsJob(allow_breakaway=allow_windows_breakaway) if os.name == "nt" else nullcontext(None)
    with windows_job as job, _command_registry() as (root, parent), tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr, tempfile.TemporaryFile() as input_file:
        if input_data is not None:
            if stdin is not None:
                raise ValueError("input_data and stdin are mutually exclusive")
            input_file.write(input_data.encode("utf-8") if isinstance(input_data, str) else input_data)
            input_file.seek(0)
            stdin = input_file
        launch_options = dict(
            stdin=stdin, stdout=None if inherit_output else stdout_file if stdout_file is not None else stdout,
            stderr=None if inherit_output else subprocess.STDOUT if merge_output else stderr,
            cwd=cwd, shell=shell, **options,
        )
        if root is None:
            process = job.launch(command, env=env, **launch_options)
            scope = None
        else:
            process, scope = _launch_registered(root, parent, command, env=env, **launch_options)
        deadline = time.monotonic() + timeout
        try:
            process.wait(timeout=timeout)
            if scope is None:
                job.wait(command, timeout, deadline, preserve_fsmonitor=True)
            else:
                _wait_registered(root, scope, process, command, timeout, deadline)
        except BaseException as exc:
            try:
                if scope is None:
                    job.cancel(process)
                else:
                    _cancel_registered(root, scope, process)
            except (OSError, ValueError, subprocess.TimeoutExpired) as cleanup_error:
                raise ProcessTreeCleanupError(f"command did not complete; process-tree cleanup failed: {cleanup_error}") from exc
            raise
        if inherit_output:
            return subprocess.CompletedProcess(command, process.returncode)
        stdout.seek(0)
        stderr.seek(0)
        if binary:
            return subprocess.CompletedProcess(command, process.returncode, None if stdout_file is not None else stdout.read(), None if merge_output else stderr.read())
        def decode(stream) -> str:
            return stream.read().decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
        return subprocess.CompletedProcess(command, process.returncode, decode(stdout), None if merge_output else decode(stderr))


class BoundedPipeProcess:
    """Persistent pipe protocol with a deadline per request and bounded cancellation.

    A single daemon I/O worker owns the pipes; the caller never waits for a
    pipe read, write, or flush directly. The child is registered like other
    bounded commands so an enclosing POSIX deadline also cancels this group.
    """

    def __init__(self, command: list[str], *, timeout: float = GIT_TIMEOUT_SECONDS):
        if not 0 < timeout < float("inf"):
            raise ValueError("command timeout must be positive and finite")
        self.command = command
        self.timeout = timeout
        self.closed = False
        self.registry = _command_registry()
        self.root, parent = self.registry.__enter__()
        options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        options.update(stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            if self.root is None:
                self.process = _start_process(command, **options)
                self.scope = None
            else:
                self.process, self.scope = _launch_registered(self.root, parent, command, env=None, **options)
        except BaseException:
            self.registry.__exit__(None, None, None)
            raise
        self.requests = queue.Queue()
        self.worker = threading.Thread(target=self._work, daemon=True)
        try:
            self.worker.start()
        except BaseException:
            self._abort()
            self.process.stdin.close()
            self.process.stdout.close()
            raise

    def _work(self) -> None:
        try:
            while True:
                request = self.requests.get()
                if request is None:
                    return
                operation, result = request
                try:
                    result.put((True, operation(self.process)))
                except BaseException as exc:
                    result.put((False, exc))
        finally:
            for stream in (self.process.stdin, self.process.stdout):
                try:
                    stream.close()
                except OSError:
                    pass

    def _abort(self) -> None:
        self.closed = True
        try:
            if self.scope is None:
                kill_tree(self.process, timeout=_CLEANUP_TIMEOUT)
            else:
                _cancel_registered(self.root, self.scope, self.process)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            raise ProcessTreeCleanupError(f"persistent command cleanup failed: {exc}") from exc
        finally:
            self.requests.put(None)
            self.registry.__exit__(None, None, None)

    def call(self, operation):
        """Run one synchronous protocol operation, including writes and reads."""
        if self.closed:
            raise OSError("persistent command is closed")
        result = queue.Queue(maxsize=1)
        self.requests.put((operation, result))
        try:
            success, value = result.get(timeout=self.timeout)
        except queue.Empty as exc:
            self._abort()
            raise subprocess.TimeoutExpired(self.command, self.timeout) from exc
        except BaseException:
            self._abort()
            raise
        if not success:
            self._abort()
            raise value
        return value

    def close(self) -> None:
        if self.closed:
            return

        def finish(process):
            process.stdin.close()
            return process.wait()

        try:
            returncode = self.call(finish)
            if returncode:
                raise OSError(f"persistent command exited with code {returncode}")
        finally:
            if not self.closed:
                self.closed = True
                self.requests.put(None)
                try:
                    if self.scope is not None:
                        with _registry_lock(self.root):
                            (self.scope / ".group").unlink(missing_ok=True)
                            _retire_scope(self.root, self.scope)
                finally:
                    self.registry.__exit__(None, None, None)



def run_captured(
    command: list[str] | str,
    *,
    timeout: float,
    capture_output: bool = True,
    text: bool = False,
    encoding: str | None = None,
    errors: str | None = None,
    check: bool = False,
    stdin: int | None = None,
    input: bytes | str | None = None,
    cwd: Path | str | None = None,
) -> subprocess.CompletedProcess:
    """Run captured commands with the shared finite process-tree lifecycle.

    Preserve the caller's text/byte decoding and exit-code policy. No captured
    output uses an inherited pipe.
    """
    if not capture_output:
        raise ValueError("run_captured requires captured output")
    text_mode = text or encoding is not None or errors is not None
    codec = encoding or ("utf-8" if sys.flags.utf8_mode else locale.getpreferredencoding(False))
    if isinstance(input, str) and text_mode:
        input = input.encode(codec, errors or "strict")
    result = run_bounded(command, timeout=timeout, stdin=stdin, input_data=input,
                         cwd=cwd, binary=True)
    if text_mode:
        def decode(value: bytes) -> str:
            return value.decode(codec, errors or "strict").replace("\r\n", "\n").replace("\r", "\n")
        result = subprocess.CompletedProcess(command, result.returncode,
                                             decode(result.stdout), decode(result.stderr))
    if check:
        result.check_returncode()
    return result


def run_git(
    root: Path | None,
    *arguments: str,
    error: type[Exception] = RuntimeError,
    check: bool = True,
    allowed: tuple[int, ...] = (0,),
    timeout: float = GIT_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[str]:
    """Run `git -C <root> <arguments>`, or `git <arguments>` when `root` is `None`.

    With `check`, an exit code outside `allowed` raises `error("git <arguments> failed: <stderr>")`.
    A timeout raises the caller's error even when `check` is false; callers may set a longer finite budget.
    """
    command = ["git", *arguments] if root is None else ["git", "-C", str(root), *arguments]
    try:
        completed = run_bounded(command, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise error(f"git {' '.join(arguments)} timed out after {timeout} seconds") from exc
    except OSError as exc:
        raise error(f"git {' '.join(arguments)} failed: {exc}") from exc
    if check and completed.returncode not in allowed:
        raise error(f"git {' '.join(arguments)} failed: {completed.stderr.strip()}")
    return completed


def network_git_environment(root: Path, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment of a Git command that reaches a remote: it fails rather than waits for an answer.

    `GIT_TERMINAL_PROMPT=0` stops only the terminal prompt and `GCM_INTERACTIVE=never` the credential
    manager's window. An empty `GIT_ASKPASS` also keeps Git from running `core.askPass` or `SSH_ASKPASS`
    (an editor terminal sets one), even one that would answer without asking: credentials come from a
    credential helper. `SSH_ASKPASS_REQUIRE=never` keeps ssh from running one. When no SSH program is
    configured (`GIT_SSH_COMMAND`, `GIT_SSH` or `core.sshCommand`), ssh runs in batch mode, so a passphrase
    or host-key question fails too; a configured one is kept as it is, as setup does, and only the timeout
    bounds a question it asks. `base` replaces `os.environ` as the starting environment, so a caller's own
    variables, such as one that supplies a token, are kept.
    """
    environment = {
        **(os.environ if base is None else base),
        "GIT_TERMINAL_PROMPT": "0",
        "GCM_INTERACTIVE": "never",
        "GIT_ASKPASS": "",
        "SSH_ASKPASS_REQUIRE": "never",
    }
    if not environment.get("GIT_SSH_COMMAND", "").strip() and not environment.get("GIT_SSH", "").strip():
        try:
            configured = run_git(root, "config", "--get", "core.sshCommand", check=False).stdout.strip()
        except RuntimeError:
            return environment
        if not configured:
            environment["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
    return environment


def run_network_git(root: Path, *arguments: str, capture_stdout: bool = False) -> tuple[int, str, str]:
    """Run `git -C <root> <arguments>` against a remote; return its exit code, standard output and error output.

    It runs in `network_git_environment` with no standard input, for at most `NETWORK_GIT_TIMEOUT_SECONDS`
    (`subprocess.TimeoutExpired` past it). The output goes to files rather than pipes: on Windows, a remote
    helper that outlives a killed Git would hold a pipe open and keep the call waiting past its timeout.
    Standard output is discarded unless `capture_stdout`.
    """
    environment = network_git_environment(root)
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        completed = subprocess.run(
            ["git", "-C", str(root), *arguments],
            stdin=subprocess.DEVNULL,
            stdout=stdout if capture_stdout else subprocess.DEVNULL,
            stderr=stderr,
            env=environment,
            timeout=NETWORK_GIT_TIMEOUT_SECONDS,
            check=False,
        )
        stdout.seek(0)
        stderr.seek(0)
        return (
            completed.returncode,
            stdout.read().decode("utf-8", errors="replace"),
            stderr.read().decode("utf-8", errors="replace"),
        )


def git_output(root: Path | None, *arguments: str, error: type[Exception] = RuntimeError) -> str:
    """The standard output of a Git command that must succeed."""
    return run_git(root, *arguments, error=error).stdout


def is_link_or_junction(path: str | os.PathLike[str]) -> bool:
    """Whether `path` itself is a symbolic link or a Windows junction; False when it does not exist.

    `Path.is_symlink()` is False for a junction, and `os.walk` and `Path.rglob`
    enter one, so a walk that moves, copies or deletes files tests each folder
    here before it enters it. An unreadable path counts as a link: a caller
    must not enter what it cannot prove is a plain folder.
    """
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(status.st_mode):
        return True
    return getattr(status, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


def is_untracked_worktree_path(path: Path) -> bool:
    """Exclude special files such as sandbox devices that Git cannot index.

    Keep symlinks without inspecting their targets, and keep directory
    summaries from Git status. An unreadable path still warrants reporting.
    """
    try:
        kind = stat.S_IFMT(path.lstat().st_mode)
    except OSError:
        return True
    return kind in (stat.S_IFREG, stat.S_IFLNK, stat.S_IFDIR)


def is_ancestor(root: Path, ancestor: str, descendant: str, error: type[Exception] = RuntimeError) -> bool:
    """Whether `ancestor` is reachable from `descendant`; an equal commit counts as an ancestor.

    Git failing to compare them (an unknown revision) raises `error`.
    """
    completed = run_git(root, "merge-base", "--is-ancestor", ancestor, descendant, error=error, check=False)
    if completed.returncode not in (0, 1):
        raise error(f"unable to compare {ancestor} with {descendant}: {completed.stderr.strip()}")
    return completed.returncode == 0


def resolve_commit(root: Path, revision: str, error: type[Exception] = RuntimeError) -> str:
    """The full SHA of the commit that `revision` names; anything else raises `error`."""
    sha = git_output(root, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}", error=error).strip()
    if not FULL_COMMIT.fullmatch(sha):
        raise error(f"revision {revision!r} did not resolve to a full commit SHA")
    return sha
