#!/usr/bin/env python3
"""Run the Agent Context repository checks locally, by hand.

GitHub Actions runs the Linux checks of ``run_checks.py`` on each push to main
and pull request: ``check-agent-context.yml`` every check but the tests, and
``test-agent-context.yml`` the tests that cover the change, every test
nightly; the pre-push hook does not
run them. This script reproduces the nightly run on this machine, by hand:

- the full checks, ``full``, run by hand only: every check of the tip in a
  temporary worktree, every unit test included, plus ``--native-tests`` when
  the tip's checks know it, or for older ones ``--powershell`` when the range
  changes a setup-platform input and a PowerShell is available.
  Without ``--tip`` they check ``<remote>/<branch>`` as last fetched. Without ``--base`` the range starts at the
  closest ancestor that a full run passed; every tree check runs whatever the
  range (``--tests always``). One full run works at a time; ``--wait-lock`` waits
  for the running one instead of leaving. A run whose checks could not run
  records ``error`` and is retried by the next full run of the same tip.

The checks are killed with every process they started 15 minutes after the
longest limit that ``run_checks.py`` gives one of them, the unit tests counting
for the minimum of a full selection (``full_timeout_seconds``), which then
records ``error``. The full-run lock frees itself at once when the process that
took it no longer runs, and 30 minutes after the end of that time in any case.

``status`` prints the last full result; ``--wait SECONDS`` first waits for a
running one. With ``--tip <sha>`` it prints the result of that commit instead, waiting until a
full run of it ends, and reports ``pending`` without one.

The pass records (``passed/<sha>.json``, whose ``scope`` is ``full``, or
``push`` for a record the former pre-push gate wrote), the last full result (``full.json``), its log, and
its lock live under ``agent-context-checks/`` in the clone's Git common
directory and are never versioned.

Usage:
  python scripts/local_checks.py full [--tip <sha> --base <sha>] [--remote origin] [--branch main] [--background] [--wait-lock]
  python scripts/local_checks.py status [--tip <sha>] [--wait 1800]

Exit status: 0 when the checks pass or nothing needs checking, 1 when a check
fails, the checks cannot run, or ``status --tip`` finds no result, 2 on
invalid arguments.
"""

from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

sys.dont_write_bytecode = True

import script_helpers  # noqa: E402
from script_helpers import run_bounded, run_git  # noqa: E402
from script_helpers import utc_timestamp as _now  # noqa: E402
from script_helpers import write_json as _write_json  # noqa: E402

STATE_DIRECTORY = "agent-context-checks"
PASSED_DIRECTORY = "passed"
FULL_RESULT = "full.json"
FULL_LOG = "full.log"
FULL_LOCK = "full.lock"
# How late the longest check may start, since the checks other than the unit tests share their workers.
START_MARGIN_SECONDS = 15 * 60
# What a full run may spend outside its checks, such as on its worktree, while it holds the lock.
LOCK_MARGIN_SECONDS = 30 * 60
LOCK_DENIED_RETRIES = 12
# Without waiting, a denied creation is retried this often, this far apart, before it is raised.
LOCK_DENIED_QUICK_RETRIES = 3
LOCK_DENIED_QUICK_SECONDS = 0.2
LOCK_POLL_SECONDS = 5
# Windows refuses to delete a file that another process has open, as a run
# reading the lock to see whether it is live.
LOCK_RELEASE_SECONDS = 30
LOCK_RELEASE_POLL_SECONDS = 0.05
# Every removal of the lock runs while its remover holds this guard, so a run
# that found the lock stale never deletes a lock another run has just taken.
# A guard older than LOCK_GUARD_STALE_SECONDS was left by a remover that died.
LOCK_GUARD_SUFFIX = ".takeover"
LOCK_GUARD_STALE_SECONDS = 60
PASS_RECORD_DAYS = 30
CHECKS_SCRIPT = "scripts/run_checks.py"
PUSH_SCOPE = "push"
FULL_SCOPE = "full"
FINAL_STATUSES = ("passed", "failed")


class LocalChecksError(RuntimeError):
    """Raised when the checks cannot be prepared."""


def _load_path_rules():
    path = Path(__file__).resolve().with_name("classify_changed_paths.py")
    spec = importlib.util.spec_from_file_location("local_checks_path_rules", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PATH_RULES = _load_path_rules()


def git(root: Path, *arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    return run_git(root, *arguments, error=LocalChecksError, check=check)


def repository_root(start: Path) -> Path:
    return Path(git(start, "rev-parse", "--show-toplevel").stdout.strip()).resolve()


def state_root(root: Path) -> Path:
    common = Path(git(root, "rev-parse", "--git-common-dir").stdout.strip())
    if not common.is_absolute():
        common = root / common
    return common.resolve() / STATE_DIRECTORY


def known_commit(root: Path, revision: str) -> str | None:
    completed = git(root, "rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}", check=False)
    sha = completed.stdout.strip()
    return sha if completed.returncode == 0 and sha else None


def is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    return script_helpers.is_ancestor(root, ancestor, descendant, error=LocalChecksError)


def child_environment() -> dict[str, str]:
    """Isolate check subprocesses from Git hooks and PowerShell host overrides.

    Windows PowerShell must find its native modules before PowerShell Core's
    inherited modules, otherwise Get-FileHash can disappear and force a full
    rerun. Only the returned environment changes; other hosts keep their paths.
    """
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    if sys.platform != "win32":
        return environment
    system_root = next((value for key, value in environment.items() if key.upper() == "SYSTEMROOT"), None)
    if not system_root:
        return environment
    native_modules = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "Modules"
    if not native_modules.is_dir():
        return environment
    module_keys = [key for key in environment if key.upper() == "PSMODULEPATH"]
    inherited = environment.get(module_keys[0], "") if module_keys else ""
    native_key = os.path.normcase(os.path.normpath(str(native_modules)))
    remaining = [path for path in inherited.split(os.pathsep) if path and os.path.normcase(os.path.normpath(path)) != native_key]
    for key in module_keys:
        del environment[key]
    environment["PSModulePath"] = os.pathsep.join([str(native_modules), *remaining])
    return environment


def powershell_available() -> bool:
    if os.name == "nt":
        return bool(shutil.which("powershell") or shutil.which("pwsh"))
    return bool(shutil.which("pwsh"))


def load_pass(root: Path, sha: str, scopes: tuple[str, ...] = (PUSH_SCOPE, FULL_SCOPE)) -> dict[str, object] | None:
    try:
        data = json.loads((state_root(root) / PASSED_DIRECTORY / f"{sha}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("commit") != sha or data.get("valid") is not True:
        return None
    return data if data.get("scope") in scopes else None


def record_pass(root: Path, sha: str, base: str | None, scope: str, report: dict[str, object]) -> None:
    """Record a pass; a push-scope pass never replaces a full one."""
    if scope == PUSH_SCOPE and load_pass(root, sha, (FULL_SCOPE,)) is not None:
        return
    directory = state_root(root) / PASSED_DIRECTORY
    _write_json(
        directory / f"{sha}.json",
        {
            "schemaVersion": 1,
            "commit": sha,
            "base": base,
            "scope": scope,
            "valid": True,
            "checkedAt": _now(),
            "warningCount": report.get("warningCount", 0),
            "checks": {check["name"]: check["status"] for check in report.get("checks", []) if isinstance(check, dict)},
        },
    )
    cutoff = time.time() - PASS_RECORD_DAYS * 24 * 60 * 60
    for old in directory.glob("*.json"):
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            pass


def _remove_tree(path: Path) -> None:
    """Delete a temporary checkout; rmtree removes a junction or link without entering it."""

    def retry_writable(function, target, _):
        os.chmod(target, stat.S_IWRITE)
        function(target)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry_writable)
    else:
        shutil.rmtree(path, onerror=retry_writable)


def _own_record(tree: Path) -> tuple[Path, str] | None:
    """The worktree record of `tree` and the text of its `gitdir` file, or None unless that record points back to `tree`.

    Read while the checkout still exists, so both paths resolve the same way.
    """
    try:
        pointer = (tree / ".git").read_text(encoding="utf-8").strip()
        if not pointer.startswith("gitdir: "):
            return None
        record = (tree / pointer.removeprefix("gitdir: ")).resolve()
        back = (record / "gitdir").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    if record.parent.name != "worktrees" or os.path.normcase(str((record / back).resolve())) != os.path.normcase(str((tree / ".git").resolve())):
        return None
    return record, back


@contextmanager
def checked_tree(root: Path, tip: str) -> Iterator[Path]:
    """Yield a temporary checkout whose HEAD and files are exactly `tip`.

    A temporary checkout is removed with its own worktree record only. A
    repository-wide `git worktree prune` would also delete the record of every
    other worktree whose folder is gone, and with it the `HEAD` that may be the
    only reference to that worktree's unpushed commits.
    """
    parent = Path(tempfile.mkdtemp(prefix="agent-context-checks-"))
    tree = parent / "tree"
    own = None
    try:
        git(root, "worktree", "add", "--quiet", "--detach", str(tree), tip)
        own = _own_record(tree)
        if own is None:
            print(f"Agent Context checks: the worktree record of {tree} could not be verified and is left to Git's own expiry.", file=sys.stderr)
        yield tree
    finally:
        try:
            if parent.exists():
                _remove_tree(parent)
        except OSError as exc:
            print(f"Agent Context checks: the temporary checkout {parent} could not be removed: {exc}", file=sys.stderr)
        if own is not None and not (tree / ".git").exists():
            record, back = own
            try:
                # A record that no longer points to this checkout was pruned and its name reused by another worktree.
                if (record / "gitdir").read_text(encoding="utf-8").strip() == back:
                    shutil.rmtree(record)
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as exc:
                print(f"Agent Context checks: the worktree record {record} could not be removed: {exc}", file=sys.stderr)


@functools.lru_cache(maxsize=None)
def full_timeout_seconds() -> int:
    """How long the checks of a full run may take: the longest of them, started `START_MARGIN_SECONDS` late."""
    import run_checks as checks  # Not at the top: run_checks.py imports this script.

    root = Path(__file__).resolve().parents[1]
    return checks.longest_check_seconds(root, ("unit-tests", *checks.NATIVE_CHECKS)) + START_MARGIN_SECONDS


def lock_stale_seconds() -> int:
    """The age from which a full-run lock belongs to a holder that hangs outside its checks."""
    return full_timeout_seconds() + LOCK_MARGIN_SECONDS


def run_checks(
    tree: Path, base: str | None, extra: list[str], log_stream=None, tests: str = "always", *, timeout: float
) -> tuple[int, dict[str, object] | None, str]:
    """Run the tip's own checks; return the exit code, the JSON report, and a failure description.

    The checks are killed, with every process they started, after `timeout`
    seconds. Their report goes through a temporary file: reading a pipe with a
    timeout takes a thread, and `Thread.start()` waits forever when the new
    thread dies before it runs, as under memory exhaustion (CPython gh-140746).
    """
    script = tree / CHECKS_SCRIPT
    if not script.is_file():
        return 2, None, f"{CHECKS_SCRIPT} is missing at the checked commit"
    command = [sys.executable, str(script), "--repository-root", str(tree), "--tests", tests, "--jobs", "auto", *extra]
    if base:
        command += ["--base", base]
    # The launcher stays in the bounded runner's process group and redirects
    # only the checked CLI's stdout. Its stderr keeps streaming to the full log
    # (or the caller's stderr), including when checking an older tree.
    launcher = (
        "import subprocess, sys\n"
        "with open(sys.argv[1], 'wb') as report:\n"
        "    raise SystemExit(subprocess.call(sys.argv[2:], stdout=report))\n"
    )
    # A process that was just killed can still hold the report on Windows; that
    # must not replace the result.
    with tempfile.TemporaryDirectory(prefix="ac-local-check-", ignore_cleanup_errors=True) as directory:
        report_path = Path(directory) / "report.json"
        options = {"inherit_output": True} if log_stream is None else {
            "binary": True, "stdout_file": log_stream, "merge_output": True,
        }
        try:
            completed = run_bounded(
                [sys.executable, "-B", "-c", launcher, str(report_path), *command],
                cwd=tree, env=child_environment(), timeout=timeout, **options,
            )
        except subprocess.TimeoutExpired:
            return 2, None, f"{CHECKS_SCRIPT} timed out after {timeout:g} s and was killed with its processes"
        returncode = completed.returncode
        output = report_path.read_text(encoding="utf-8", errors="replace") if report_path.is_file() else ""
    try:
        report = json.loads(output)
    except ValueError:
        return returncode or 2, None, f"{CHECKS_SCRIPT} printed no JSON report (exit {returncode})"
    if not isinstance(report, dict):
        return 2, None, f"{CHECKS_SCRIPT} printed an unexpected report"
    if returncode == 0 and report.get("valid") is True:
        return 0, report, ""
    failed = report.get("failed") or [f"exit {returncode}"]
    return returncode or 1, report, "failed: " + ", ".join(str(name) for name in failed)


def failure_lines(report: dict[str, object] | None) -> list[str]:
    lines = []
    for check in (report or {}).get("checks", []):
        if isinstance(check, dict) and check.get("status") in ("failed", "error"):
            lines.append(f"  [{check['status']}] {check.get('name')}: {check.get('summary')}")
            lines.extend(f"    - {item}" for item in (check.get("errors") or [])[:10])
    return lines


def supports_native_tests(tree: Path) -> bool:
    """Whether the checks of `tree` know `--native-tests`; missing checks do not, and fail when they run."""
    try:
        return '"--native-tests"' in (tree / CHECKS_SCRIPT).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def read_full(root: Path) -> dict[str, object]:
    try:
        data = json.loads((state_root(root) / FULL_RESULT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "never-run"}
    return data if isinstance(data, dict) else {"status": "never-run"}


def full_base(root: Path, tip: str, previous: dict[str, object]) -> str | None:
    """The closest ancestor of `tip` that a full run passed: the last full tip when it passed, and every full pass.

    A failed tip is no base: the native tests are selected from the range, so the one that failed there would not
    run again and `tip` would get a full pass while it still fails.
    """
    candidates = []
    if previous.get("status") == "passed" and isinstance(previous.get("tip"), str):
        candidates.append(previous["tip"])
    candidates.extend(
        path.stem for path in (state_root(root) / PASSED_DIRECTORY).glob("*.json") if load_pass(root, path.stem, (FULL_SCOPE,))
    )
    best: tuple[int, str] | None = None
    for candidate in dict.fromkeys(candidates):
        if candidate == tip or not known_commit(root, candidate) or not is_ancestor(root, candidate, tip):
            continue
        distance = int(git(root, "rev-list", "--count", f"{candidate}..{tip}").stdout.strip() or 0)
        if best is None or distance < best[0]:
            best = (distance, candidate)
    return best[1] if best else None


def _process_running(pid: int, token_ns: int) -> bool:
    """Whether process `pid` runs and already ran at `token_ns`, so it can be the one that wrote a lock token then.

    `machine_lock.process_running` decides: it adds to `_process_alive` the
    start time of a POSIX process, so a PID that a later process reuses does
    not hold the lock. `machine_lock` is imported here, not at load,
    because it loads this file when it is imported.
    """
    import machine_lock

    return machine_lock.process_running(pid, token_ns)


def _process_alive(pid: int, token_ns: int) -> bool:
    """Whether process `pid` runs; on Windows also whether it already ran at `token_ns`.

    On Windows `os.kill(pid, 0)` would terminate the process, so the process is
    queried instead, and its creation time tells a reused PID apart. Elsewhere
    `os.kill` also reaches a zombie, a process that ended but whose parent has
    not reaped it yet, so where `/proc` exists a zombie counts as ended; the
    start time of a POSIX process is left to `machine_lock.process_running`.
    """
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return True
        return stat.rpartition(")")[2].split()[:1] != ["Z"]
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    query_limited_information, access_denied, still_active = 0x1000, 5, 259
    handle = kernel32.OpenProcess(query_limited_information, False, pid)
    if not handle:
        return ctypes.get_last_error() == access_denied
    try:
        code = wintypes.DWORD()
        if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != still_active:
            return False
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(handle, *(ctypes.byref(item) for item in times)):
            return True
        # FILETIME counts 100 ns intervals since 1601; the token counts ns since 1970.
        created = (times[0].dwHighDateTime << 32 | times[0].dwLowDateTime) * 100 - 11_644_473_600 * 10**9
        return created <= token_ns + 10**9
    finally:
        kernel32.CloseHandle(handle)


def _lock_is_live(lock: Path) -> bool:
    """Whether a run holds the lock: written less than `lock_stale_seconds()` ago by a holder that still runs.

    A token that does not name its holder, as while the holder writes it, leaves the age alone to decide.
    """
    try:
        if time.time() - lock.stat().st_mtime >= lock_stale_seconds():
            return False
        fields = lock.read_text(encoding="utf-8").split()
    except FileNotFoundError:
        return False
    except (OSError, UnicodeDecodeError):
        return True
    if len(fields) != 2 or not all(field.isdigit() for field in fields):
        return True
    return _process_running(int(fields[0]), int(fields[1]))


def _remove_lock_if(lock: Path, matches: Callable[[bytes], bool]) -> bool:
    """Remove the lock if its bytes still match, while holding the removal guard; False when another run holds it.

    Reading and removing the lock in two steps is safe only because every
    removal holds the guard: no other run can remove the lock and take it anew
    in between. A guard older than `LOCK_GUARD_STALE_SECONDS` was left by a
    remover that died; it is cleared and the caller retries. Errors reading or
    removing the lock are raised after the guard is released.
    """
    guard = lock.with_name(lock.name + LOCK_GUARD_SUFFIX)
    try:
        os.close(os.open(guard, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except (FileExistsError, PermissionError):
        try:
            if time.time() - os.stat(guard).st_mtime >= LOCK_GUARD_STALE_SECONDS:
                os.remove(guard)
        except OSError:
            pass
        return False
    try:
        if matches(lock.read_bytes()):
            lock.unlink()
        return True
    except FileNotFoundError:
        return True
    finally:
        try:
            os.remove(guard)
        except OSError:
            pass


def _acquire(lock: Path, wait: bool) -> str | None:
    """Take the lock; return its token, which only its holder may remove it with."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    denied = 0
    while True:
        try:
            handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except PermissionError:
            # Windows reports a lock file another run is deleting or holding open as access denied, not as existing:
            # retry it like a held lock, and raise a lasting denial, which is a real permission problem.
            denied += 1
            if denied > (LOCK_DENIED_RETRIES if wait else LOCK_DENIED_QUICK_RETRIES):
                raise
            time.sleep(LOCK_POLL_SECONDS if wait else LOCK_DENIED_QUICK_SECONDS)
            continue
        except FileExistsError:
            denied = 0
            try:
                found = lock.read_bytes()
            except FileNotFoundError:
                continue
            except OSError:
                found = None
            if found is None or _lock_is_live(lock):
                if not wait:
                    return None
                time.sleep(LOCK_POLL_SECONDS)
                continue
            # Another run may have taken the stale lock over since it was read: remove only the text found stale.
            try:
                handled = _remove_lock_if(lock, lambda data: data == found)
            except PermissionError:
                # Windows refuses to remove a file another process holds open: wait for it as for a live lock.
                handled = False
            if not handled:
                # The removal was refused, or another run is removing the lock now.
                if not wait:
                    return None
                time.sleep(LOCK_POLL_SECONDS)
            continue
        token = f"{os.getpid()} {time.time_ns()}"
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(token + "\n")
        return token


def _release(lock: Path, token: str) -> None:
    """Remove the lock unless a run that found it stale has taken it over.

    A refused removal is retried for `LOCK_RELEASE_SECONDS`, unless a directory
    stands at the path, which no retry removes. A lock still left
    then never fails the run that held it: the next run takes it over once
    this one has exited.
    """
    deadline = time.monotonic() + LOCK_RELEASE_SECONDS
    while True:
        try:
            if _remove_lock_if(lock, lambda data: data.decode("utf-8").strip() == token):
                return
            exc: Exception = OSError(f"another run holds {lock.name}{LOCK_GUARD_SUFFIX}")
            if time.monotonic() < deadline:
                time.sleep(LOCK_RELEASE_POLL_SECONDS)
                continue
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            exc = error
            if isinstance(exc, PermissionError) and not lock.is_dir() and time.monotonic() < deadline:
                time.sleep(LOCK_RELEASE_POLL_SECONDS)
                continue
        print(f"Agent Context checks: {lock} could not be removed and is left to the next run: {exc}", file=sys.stderr)
        return


def full(
    root: Path, remote: str, branch: str, tip: str | None = None, base: str | None = None, wait: bool = False
) -> dict[str, object]:
    """Run every check of `tip`, by default `<remote>/<branch>`, once per tip; return the recorded result."""
    ref = "the pushed commit" if tip else f"{remote}/{branch}"
    tip = known_commit(root, tip) if tip else known_commit(root, f"refs/remotes/{remote}/{branch}")
    if tip is None:
        return {"status": "skipped", "reason": f"{ref} does not exist"}
    states = state_root(root)
    lock = states / FULL_LOCK
    token = _acquire(lock, wait)
    if token is None:
        return {"status": "running", "tip": tip}
    try:
        previous = read_full(root)
        if previous.get("tip") == tip and previous.get("status") in FINAL_STATUSES:
            return previous
        result_path = states / FULL_RESULT
        if load_pass(root, tip, (FULL_SCOPE,)) is not None:
            result = {"schemaVersion": 1, "status": "passed", "tip": tip, "ref": ref, "source": "pass record", "finishedAt": _now()}
            _write_json(result_path, result)
            return result
        base = base or full_base(root, tip, previous)
        tests = "always"
        paths = PATH_RULES.range_paths(root, f"{base}..{tip}") if base else []
        powershell = powershell_available() and (base is None or any(PATH_RULES.affects_setup_platforms(path) for path in paths))
        native = False
        started = _now()
        _write_json(
            result_path, {"schemaVersion": 1, "status": "running", "tip": tip, "base": base, "tests": tests, "ref": ref, "startedAt": started}
        )
        try:
            with open(states / FULL_LOG, "w", encoding="utf-8") as log_stream:
                try:
                    with checked_tree(root, tip) as tree:
                        native = supports_native_tests(tree)
                        extra = ["--native-tests"] if native else ["--powershell"] if powershell else []
                        code, report, failure = run_checks(tree, base, extra, log_stream, tests, timeout=full_timeout_seconds())
                except (LocalChecksError, OSError) as exc:
                    code, report, failure = 2, None, str(exc)
            passed = code == 0 and report is not None
            if passed:
                record_pass(root, tip, base, FULL_SCOPE, report)
        except BaseException as exc:
            # Never leave `running` behind a run that ended: readers would wait on it until it ages out.
            try:
                _write_json(
                    result_path,
                    {"schemaVersion": 1, "status": "error", "tip": tip, "base": base, "tests": tests, "ref": ref,
                     "startedAt": started, "finishedAt": _now(), "failure": f"{type(exc).__name__}: {exc}", "failed": [],
                     "log": str(states / FULL_LOG)},
                )
            except OSError:
                pass  # The original failure matters more than its status record.
            raise
        result = {
            "schemaVersion": 1,
            "status": "passed" if passed else "failed" if report is not None else "error",
            "tip": tip,
            "base": base,
            "tests": tests,
            "ref": ref,
            "powershell": powershell and not native,
            "nativeTests": native,
            "startedAt": started,
            "finishedAt": _now(),
            "failure": failure or None,
            "failed": [line.strip() for line in failure_lines(report)],
            "log": str(states / FULL_LOG),
        }
        _write_json(result_path, result)
        return result
    finally:
        _release(lock, token)


def start_background(root: Path, arguments: list[str]) -> None:
    """Start this script detached: it outlives the caller and writes nothing to its streams."""
    command = [sys.executable, str(Path(__file__).resolve()), "--repository", str(root), *arguments]
    options: dict[str, object] = {
        "cwd": root,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        # This worker explicitly outlives its caller, so it cannot inherit
        # the caller's bounded-command registry (which will be retired).
        "env": {key: value for key, value in child_environment().items()
                if key not in (script_helpers._SCOPE_ROOT, script_helpers._SCOPE_PARENT)},
        "close_fds": True,
    }
    if os.name != "nt":
        subprocess.Popen(command, start_new_session=True, **options)
        return
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    try:
        subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
    except OSError:
        subprocess.Popen(command, creationflags=flags, **options)


def tip_result(root: Path, tip: str) -> dict[str, object] | None:
    """The ended full result of `tip`, from the last full run or its full pass record."""
    result = read_full(root)
    if result.get("tip") == tip and result.get("status") in (*FINAL_STATUSES, "error"):
        return result
    if load_pass(root, tip, (FULL_SCOPE,)) is not None:
        return {"schemaVersion": 1, "status": "passed", "tip": tip, "source": "pass record"}
    return None


def wait_for_full(root: Path, seconds: float, tip: str | None = None) -> None:
    """Wait for the running full check to end or, with `tip`, for a full run of that commit to end."""
    lock = state_root(root) / FULL_LOCK
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if (tip_result(root, tip) is not None) if tip else not _lock_is_live(lock):
            return
        time.sleep(LOCK_POLL_SECONDS)



def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository", default=".", help="Agent Context checkout")
    commands = parser.add_subparsers(dest="command", required=True)
    full_parser = commands.add_parser("full", help="Run every check of a tip once.")
    full_parser.add_argument("--remote", default="origin")
    full_parser.add_argument("--branch", default="main")
    full_parser.add_argument("--tip", help="Commit to check instead of <remote>/<branch>")
    full_parser.add_argument("--base", help="Commit before the range to check; default: the closest fully checked ancestor")
    full_parser.add_argument("--background", action="store_true", help="Start the run detached and return at once")
    full_parser.add_argument("--wait-lock", action="store_true", help="Wait for a running full check instead of leaving")
    status_parser = commands.add_parser("status", help="Print the last full result.")
    status_parser.add_argument("--tip", help="Print the result of this commit, pending until a full run of it ends")
    status_parser.add_argument("--wait", type=float, default=0, metavar="SECONDS", help="First wait for a running full check")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        root = repository_root(Path(args.repository))
        if args.command == "status":
            tip = None
            if args.tip:
                tip = known_commit(root, args.tip)
                if tip is None:
                    raise LocalChecksError(f"{args.tip} is not a known commit")
            if args.wait > 0:
                wait_for_full(root, args.wait, tip)
            result = read_full(root) if tip is None else tip_result(root, tip) or {"status": "pending", "tip": tip}
            print(json.dumps(result, indent=2))
            return 1 if result.get("status") in ("failed", "error", "pending") else 0
        if args.background:
            arguments = ["full", "--remote", args.remote, "--branch", args.branch]
            arguments += [*(["--tip", args.tip] if args.tip else []), *(["--base", args.base] if args.base else [])]
            start_background(root, arguments + (["--wait-lock"] if args.wait_lock else []))
            print(json.dumps({"status": "started", "ref": args.tip or f"{args.remote}/{args.branch}"}))
            return 0
        result = full(root, args.remote, args.branch, args.tip, args.base, args.wait_lock)
    except (LocalChecksError, PATH_RULES.ClassificationError, OSError) as exc:
        print(f"Agent Context local checks: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 1 if result.get("status") in ("failed", "error") else 0


if __name__ == "__main__":
    raise SystemExit(main())
