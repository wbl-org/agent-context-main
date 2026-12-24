"""Keep the installed skills current for Claude sessions: the SessionStart hook.

A sync never raises for a sync problem. It fast-forwards the checkout when it can
(the fetch is throttled, and the protected installation inputs must be clean),
reconciles the shared and Claude-native surfaces only when the commit, the
manifest, or an installed entry changed, installs the versioned scheduled
tasks, compares the claude.ai skill copies,
keeps one archive per skill current in the checkout's `.agents/skills-upload`
through a detached packaging run it never waits for (the next sync reports its
result), and records everything in `agent-context.skill-sync-report.json`. The result asks to
notify only when the session should be told: on an action, on an error, while a
scheduled task waits for registration, or when the warnings or claude.ai
findings changed since the last report.

One sync runs at a time per agents root: a run holds an exclusive lock on
`agent-context.skill-sync.lock` and a second run that cannot take it within the
timeout ends `skipped`. On Windows the run also holds the named mutex of the
installation, the one the PowerShell sync and setup hold, so the two cores never
run at once.
"""

from __future__ import annotations

import errno
import json
import os
import re
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from . import claude_agents, repository_skills, scheduled_tasks
from .adapters import adapter_map, check_instruction, client_definition
from .install import InstallOptions, check_agents_root, run_install
from .manifest import parse_manifest, sha256_file, sha256_text
from .native_config import CLAUDE_HELPER, HELPER_ERRORS, fragment_clients, load_helper
from .paths import IS_WINDOWS, SetupError, default_paths, fold, json_bytes, link_target, normalize, read_json_file, write_bytes_atomic
from .repository import (
    CONFIG_FRAGMENTS,
    DEFAULT_REPOSITORY_URL,
    INSTRUCTION_FRAGMENTS,
    git_result,
    prepare_repository,
    protected_inputs_unchanged,
    protected_pathspecs,
    repository_changes,
    repository_head,
)
from .state import read_state, set_state_head, state_path
from .surfaces import read_marker, root_leftovers
from .validate import _unique_sorted


REPORT_FILE = "agent-context.skill-sync-report.json"
NOTIFICATION_REPORT_LIMIT = 32
RECOVERED_NOTIFICATION_LIMIT = 32
REPORT_WRITE_WARNING_PREFIXES = (
    "The sync report could not be written:", "The notification report could not be written:",
)
NOTIFICATION_REPORT_PATTERN = re.compile(r"\d{20}-[0-9a-f]{32}\.json\Z")
LOCK_FILE = "agent-context.skill-sync.lock"
UPLOAD_DIRECTORY = "claude-ai-upload"
SKILLS_UPLOAD_DIRECTORY = (".agents", "skills-upload")
SKILLS_UPLOAD_RESULT_FILE = "agent-context.skills-upload-result.json"
# Written by the shell-guard mod; the SessionStart hook prints it as context.
SHELL_GUARD_LESSON_FILE = "shell-guard.lesson.txt"
SKILLS_UPLOAD_BACKGROUND_TIMEOUT_SECONDS = 600
SKILLS_UPLOAD_START_FAILURE = "packaging could not start: "
# A sync that holds the lock is doing this one's work; a session start waits for
# it only briefly.
LOCK_TIMEOUT_SECONDS = 10
LOCK_BUSY_WARNING = "Another Agent Context skill sync or setup is still running."
# Must equal the prefix of `Get-SkillSyncMutexName` in AgentContext.Setup.psm1.
MUTEX_NAME_PREFIX = "Local\\WBLD4A-AgentContext-SkillSync-"
# What a lock that another run holds reports: `msvcrt.locking` fails with EACCES (or
# EDEADLOCK after its own retries), `flock` with EAGAIN. Anything else, such as
# ENOLCK or a permission error on the file, is a real failure.
CONTENTION_ERRNOS = frozenset(
    {errno.EACCES, errno.EDEADLK} if IS_WINDOWS else {errno.EAGAIN, errno.EWOULDBLOCK}
)
_WAIT_OBJECT_0 = 0x00000000
_WAIT_ABANDONED = 0x00000080
_WAIT_TIMEOUT = 0x00000102
_WAIT_MAXIMUM_MILLISECONDS = 0xFFFFFFFE
# Installer paths trigger a reconcile but, unlike the installed inputs, may carry
# local changes.
INSTALLER_PATHSPECS = ["setup/shared", "setup/claude-local", "setup/agent_context_setup.py"]
DEFAULT_SSH_COMMAND = "ssh -o BatchMode=yes -o ConnectTimeout=10"
_TIME = re.compile(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,7}))?(Z|[+-]\d{2}:\d{2})?")


def _invariant_upper(text: str) -> str:
    """Upper-case like .NET's ToUpperInvariant: a character whose upper case is longer stays as it is."""
    return "".join(char.upper() if len(char.upper()) == 1 else char for char in text)


def skill_sync_mutex_name(agents_path: str) -> str:
    """Return the name of the named mutex that PowerShell's `Get-SkillSyncMutexName` gives the same agents root."""
    return MUTEX_NAME_PREFIX + sha256_text(_invariant_upper(normalize(agents_path)))[:16]


def _kernel32():
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel32.ReleaseMutex.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


class SyncLock:
    """An exclusive lock of one installation, held for one whole sync or setup.

    The lock is an operating-system lock on a file under the agents root. The file
    stays in place, so a crashed run never leaves a stale lock behind. On Windows
    the run first takes the named mutex of the same installation that the
    PowerShell sync and setup hold, so a Python run and a PowerShell run exclude
    each other; the file lock still excludes Python runs of other sessions, which
    a `Local\\` mutex does not reach. Only contention is retried until the timeout:
    any other error is raised at once.
    """

    def __init__(self, path: str, timeout_seconds: float) -> None:
        self.path = path
        self.timeout_seconds = timeout_seconds
        self._handle = None
        self._mutex = None

    def _take_mutex(self, deadline: float) -> bool:
        if not IS_WINDOWS:
            return True
        import ctypes

        kernel32 = _kernel32()
        mutex = kernel32.CreateMutexW(None, False, skill_sync_mutex_name(os.path.dirname(self.path)))
        if not mutex:
            raise ctypes.WinError(ctypes.get_last_error())
        milliseconds = max(0, min(int((deadline - time.monotonic()) * 1000), _WAIT_MAXIMUM_MILLISECONDS))
        waited = kernel32.WaitForSingleObject(mutex, milliseconds)
        if waited in (_WAIT_OBJECT_0, _WAIT_ABANDONED):
            self._mutex = mutex
            return True
        error = ctypes.get_last_error()
        kernel32.CloseHandle(mutex)
        if waited == _WAIT_TIMEOUT:
            return False
        raise ctypes.WinError(error)

    def _release_mutex(self) -> None:
        if self._mutex is None:
            return
        kernel32 = _kernel32()
        try:
            kernel32.ReleaseMutex(self._mutex)
        finally:
            kernel32.CloseHandle(self._mutex)
            self._mutex = None

    def _try_lock(self) -> None:
        if IS_WINDOWS:
            import msvcrt

            self._handle.seek(0)
            msvcrt.locking(self._handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _take_file_lock(self, deadline: float) -> bool:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._handle = open(self.path, "a+b")
        while True:
            try:
                self._try_lock()
                return True
            except OSError as exc:
                if exc.errno not in CONTENTION_ERRNOS or time.monotonic() >= deadline:
                    self._handle.close()
                    self._handle = None
                    if exc.errno in CONTENTION_ERRNOS:
                        return False
                    raise
                time.sleep(0.1)

    def acquire(self) -> bool:
        deadline = time.monotonic() + self.timeout_seconds
        if not self._take_mutex(deadline):
            return False
        try:
            locked = self._take_file_lock(deadline)
        except BaseException:
            self._release_mutex()
            raise
        if not locked:
            self._release_mutex()
        return locked

    def release(self) -> None:
        try:
            if self._handle is not None:
                try:
                    if IS_WINDOWS:
                        import msvcrt

                        self._handle.seek(0)
                        msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
                finally:
                    self._handle.close()
                    self._handle = None
        finally:
            self._release_mutex()


@contextmanager
def _non_interactive_git(repository_path: str) -> Iterator[None]:
    """A session hook must never block on a credential, passphrase, or host-key prompt."""
    names = ("GIT_TERMINAL_PROMPT", "GCM_INTERACTIVE", "GIT_SSH_COMMAND")
    saved = {name: os.environ.get(name) for name in names}
    try:
        os.environ["GIT_TERMINAL_PROMPT"] = "0"
        os.environ["GCM_INTERACTIVE"] = "never"
        # GIT_SSH_COMMAND outranks core.sshCommand and GIT_SSH, so the default is
        # supplied only when the user configured no SSH program at all.
        if not (os.environ.get("GIT_SSH_COMMAND") or "").strip() and not (os.environ.get("GIT_SSH") or "").strip():
            code, output = git_result(["-C", repository_path, "config", "--get", "core.sshCommand"], repository_path)
            if code != 0 or not "".join(output).strip():
                os.environ["GIT_SSH_COMMAND"] = DEFAULT_SSH_COMMAND
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_time(value: datetime) -> str:
    """Format like .NET's round-trip `o` format of a UTC time, with seven fraction digits."""
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    match = _TIME.fullmatch(value.strip())
    if match is None:
        return None
    year, month, day, hour, minute, second = (int(match.group(index)) for index in range(1, 7))
    fraction = (match.group(7) or "").ljust(6, "0")[:6]
    zone = match.group(8)
    if zone is None or zone == "Z":
        offset = timezone.utc
    else:
        sign = -1 if zone[0] == "-" else 1
        offset = timezone(sign * timedelta(hours=int(zone[1:3]), minutes=int(zone[4:6])))
    try:
        parsed = datetime(year, month, day, hour, minute, second, int(fraction), tzinfo=offset)
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc)


def installed_surface_current(surface: object) -> bool:
    """Cheap structural check for the fast path: each recorded entry still resolves to its source."""
    entries = surface.get("entries") if isinstance(surface, dict) else None
    if not isinstance(entries, list) or not entries:
        return False
    # Staging or backups an interrupted run left in the root load as duplicate
    # skills; reconciliation moves them out.
    root = str(surface.get("root") or "") if isinstance(surface, dict) else ""
    if root.strip() and root_leftovers(root):
        return False
    for entry in entries:
        if not isinstance(entry, dict):
            return False
        destination = str(entry.get("destinationPath") or "")
        source = str(entry.get("sourcePath") or "")
        if not destination.strip() or not source.strip():
            return False
        installed_skill = os.path.join(destination, "SKILL.md")
        if not os.path.lexists(destination) or not os.path.isfile(installed_skill):
            return False
        if str(entry.get("mode") or "") == "Junction":
            target = link_target(destination)
            if target is None or fold(target) != fold(normalize(source)):
                return False
        else:
            # A projected Claude-native copy records the hash of its own SKILL.md.
            expected = str(entry.get("skillSha256") or "")
            if not expected.strip():
                expected = sha256_file(os.path.join(source, "SKILL.md"))
            if read_marker(destination) is None or sha256_file(installed_skill) != expected:
                return False
    return True


def take_skills_upload_result(result_file: str) -> dict[str, object] | None:
    """Return the summary a background packaging left, removing it so it is reported once.

    The file is renamed before it is read: a summary a background run writes
    meanwhile is a new file, which stays for the next sync.
    """
    taken = f"{result_file}.taken"
    try:
        os.replace(result_file, taken)
    except OSError:
        return None
    try:
        result = read_json_file(taken)
    except (SetupError, OSError):
        result = None
    try:
        os.unlink(taken)
    except OSError:
        pass
    return result if isinstance(result, dict) else None


def carried_skills_upload_error(previous: object) -> str | None:
    """Return the packaging error the previous report still stands for, if any.

    A failed background run is reported by the sync that reads its summary. Until
    another summary arrives the failure still holds, so the following syncs keep
    its warning instead of dropping it and notifying again when it comes back. A
    packaging that could not start is not carried: the next start settles it.
    """
    if not isinstance(previous, dict):
        return None
    error = str(previous.get("error") or "")
    if previous.get("status") == "failed" and not error.startswith(SKILLS_UPLOAD_START_FAILURE):
        return error or None
    return str(previous.get("lastError") or "") or None


def start_skills_upload(repository_path: str, result_file: str, head: str = "") -> None:
    """Start the archive packaging detached from this process; nothing waits for it.

    It shares no stream with the hook, so the hook's output closes when the hook
    ends, and the helper's own lock keeps a second run from overlapping it. The
    helper records `head`, the commit this sync packages, in its summary.
    """
    command = [
        sys.executable,
        os.path.join(repository_path, *CLAUDE_HELPER),
        "skills-upload",
        "--repository-root",
        repository_path,
        "--output-dir",
        os.path.join(repository_path, *SKILLS_UPLOAD_DIRECTORY),
        "--timeout",
        str(SKILLS_UPLOAD_BACKGROUND_TIMEOUT_SECONDS),
        "--result-file",
        result_file,
    ]
    if head:
        command += ["--head", head]
    options: dict[str, object] = {}
    if IS_WINDOWS:
        options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    subprocess.Popen(  # noqa: S603 - fixed command from the checkout
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        cwd=repository_path,
        **options,
    )


def _enabled(entry: object) -> bool:
    return isinstance(entry, dict) and bool(entry.get("enabled"))


def _strings(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if item is not None]
    return [] if value is None else [str(value)]


def run_sync(
    repository_url: str = DEFAULT_REPOSITORY_URL,
    branch: str = "main",
    repository_path: str | None = None,
    agents_path: str | None = None,
    codex_home: str | None = None,
    claude_home: str | None = None,
    copilot_home: str | None = None,
    antigravity_home: str | None = None,
    git_user_name: str = "WBLD4A",
    fetch_interval_minutes: int = 10,
    lock_timeout_seconds: float = LOCK_TIMEOUT_SECONDS,
    skip_claude_ai_report: bool = False,
    claude_ai_plugin_roots: list[str] | tuple[str, ...] = (),
    skip_skills_upload: bool = False,
    always_report: bool = False,
) -> dict[str, object]:
    """Run one sync and return its report, or the `skipped` result when another sync or a setup holds the lock."""
    defaults = default_paths()
    repository_path = normalize(repository_path or defaults["repository"])
    agents_path = check_agents_root(repository_path, agents_path or defaults["agents"])
    homes = {
        "codex": codex_home or defaults["codex"],
        "claude": claude_home or defaults["claude"],
        "copilot": copilot_home or defaults["copilot"],
        "antigravity": antigravity_home or defaults["antigravity"],
    }
    report_path = os.path.join(agents_path, REPORT_FILE)
    lock = SyncLock(os.path.join(agents_path, LOCK_FILE), lock_timeout_seconds)
    if not lock.acquire():
        return {"status": "skipped", "notify": False, "reportPath": report_path, "warnings": [LOCK_BUSY_WARNING]}
    try:
        with _non_interactive_git(repository_path):
            return _sync_locked(
                repository_url,
                branch,
                repository_path,
                agents_path,
                homes,
                git_user_name,
                fetch_interval_minutes,
                skip_claude_ai_report,
                list(claude_ai_plugin_roots),
                skip_skills_upload,
                report_path,
                always_report,
            )
    finally:
        lock.release()


def _sync_locked(
    repository_url: str,
    branch: str,
    repository_path: str,
    agents_path: str,
    homes: dict[str, str],
    git_user_name: str,
    fetch_interval_minutes: int,
    skip_claude_ai_report: bool,
    claude_ai_plugin_roots: list[str],
    skip_skills_upload: bool,
    report_path: str,
    always_report: bool,
) -> dict[str, object]:
    actions: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []
    notes: list[str] = []

    previous_report = None
    if os.path.isfile(report_path):
        try:
            previous_report = read_json_file(report_path)
        except (SetupError, OSError):
            previous_report = None
    if not isinstance(previous_report, dict):
        previous_report = {}
    last_fetch = parse_time(previous_report.get("lastFetchUtc"))
    last_attempt = parse_time(previous_report.get("lastFetchAttemptUtc", previous_report.get("lastFetchUtc")))
    # Fetch-derived warnings (ahead, diverged, unreachable) stay valid until the
    # next real fetch attempt, including across throttled or blocked runs.
    fetch_warnings = _strings(previous_report.get("fetchWarnings"))
    head: str | None = None
    previous_head: str | None = None
    fetched = False
    claude_ai = None
    skills_upload = None
    state_file = state_path(agents_path)

    try:
        state = read_state(state_file)
        if state is None:
            raise SetupError(
                "Agent Context local setup has not run on this machine. Run "
                + os.path.join("setup", "claude-local", "setup-claude-agent-context.ps1")
                + " first."
            )
        include_fragments = "Claude" in adapter_map(state)
        # An enabled Claude settings sync keeps its fragment commit-identified like
        # the other installed inputs; the session hook reconciles it with the rest.
        config_clients = fragment_clients(state_file, ["Claude"], "unchanged", "unchanged")
        pathspecs = protected_pathspecs(["Claude"] if include_fragments else [], config_clients)
        # Throttle on the last attempt, not the last success, so an unreachable
        # remote is not retried (and waited on) at every session start.
        skip_fetch = (
            fetch_interval_minutes > 0
            and last_attempt is not None
            and (_utc_now() - last_attempt).total_seconds() / 60 < fetch_interval_minutes
        )
        attempt_started = _utc_now()
        repository = prepare_repository(
            repository_path,
            repository_url,
            branch,
            git_user_name,
            skip_update=skip_fetch,
            allow_unrelated_local_changes=True,
            protected=pathspecs,
            no_clone=True,
        )
        # Setup and validation pin the state to the checkout's origin; so does the sync, which
        # would otherwise report another repository's installed surfaces current.
        read_state(state_file, str(repository["identity"]))
        head = str(repository["head"])
        previous_head = str(repository["previousHead"])
        fetched = bool(repository["fetched"])
        if repository["fetchAttempted"]:
            last_attempt = attempt_started
            fetch_warnings = list(repository["fetchWarnings"])
        if fetched:
            last_fetch = _utc_now()
        for warning in repository["warnings"]:
            if warning not in repository["fetchWarnings"]:
                warnings.append(warning)
        if head != previous_head:
            actions.append(f"Fast-forwarded {branch} from {previous_head[:12]} to {head[:12]}.")
        unrelated = len(repository_changes(repository_path))
        if unrelated > 0:
            notes.append(f"The checkout has {unrelated} unrelated local change(s); installed inputs remain commit-identified.")

        manifest_hash = sha256_file(os.path.join(repository_path, ".agents", "manifest.yaml"))
        state_head = str(state.get("head") or "")
        head_recorded = state_head == head
        # A new commit that leaves every installed input and the installer itself
        # untouched (log or doc commits) needs no reconciliation, only a new
        # recorded commit.
        known_state_head = re.fullmatch(r"[0-9a-f]{40}", state_head, re.IGNORECASE) is not None
        inputs_unchanged = head_recorded or (
            known_state_head
            and protected_inputs_unchanged(repository_path, state_head, head, pathspecs + INSTALLER_PATHSPECS)
        )
        if not head_recorded and known_state_head:
            for other in sorted(client for client in adapter_map(state) if client != "Claude"):
                other_fragment = [INSTRUCTION_FRAGMENTS[other]] if other in INSTRUCTION_FRAGMENTS else []
                if other_fragment and not protected_inputs_unchanged(repository_path, state_head, head, other_fragment):
                    warnings.append(
                        f"The {other} instruction fragment changed; the Claude session sync does not update it. "
                        f"Rerun setup for {other}."
                    )
                if other == "Codex" and _enabled(state.get("codexConfigSync")):
                    if not protected_inputs_unchanged(repository_path, state_head, head, list(CONFIG_FRAGMENTS["Codex"])):
                        warnings.append(
                            f"The {other} config fragment changed; the Claude session sync does not update it. "
                            f"Rerun setup for {other}."
                        )
        surfaces_current = (
            inputs_unchanged
            and str(state.get("manifestSha256") or "") == manifest_hash
            and installed_surface_current(state.get("sharedSkills"))
        )
        if surfaces_current:
            entries = parse_manifest(os.path.join(repository_path, ".agents", "manifest.yaml"), repository_path)
            selected = repository_skills.shared_entries(entries, repository_skills.global_skill_scopes(repository_path))
            recorded = state["sharedSkills"]["entries"]
            surfaces_current = {entry.name.casefold() for entry in selected} == {
                str(entry.get("name", "")).casefold() for entry in recorded
            }
        native_state = state.get("claudeNativeSkills")
        if surfaces_current and _enabled(native_state):
            # A state written before route effort projection has no recorded choice;
            # reconcile once so the enabled default reaches the native copies.
            surfaces_current = "skillEffort" in native_state and installed_surface_current(native_state)
            # Repository skills installed in application checkouts must still be in
            # place; a checkout that appears or changes is reconciled with the next
            # installed-input change.
            repository_state = state.get("claudeRepositorySkills")
            recorded = repository_state.get("surfaces") if isinstance(repository_state, dict) else None
            for repository_surface in recorded if isinstance(recorded, list) else []:
                if surfaces_current and not installed_surface_current(repository_surface):
                    surfaces_current = False
        if surfaces_current:
            surfaces_current = claude_agents.current(repository_path, homes["claude"])
        if surfaces_current and include_fragments:
            definition = client_definition(
                "Claude",
                repository_path,
                agents_path,
                homes["codex"],
                homes["claude"],
                homes["copilot"],
                homes["antigravity"],
            )
            surfaces_current = check_instruction(definition) is None
        if surfaces_current and not head_recorded:
            set_state_head(state_file, head)
            notes.append(
                f"Recorded {head[:12]} as the installed commit; no installed input changed since {state_head[:12]}."
            )
        if not surfaces_current:
            validation = run_install(
                InstallOptions(
                    clients=["Claude"],
                    repository_url=repository_url,
                    branch=branch,
                    repository_path=repository_path,
                    agents_path=agents_path,
                    codex_home=homes["codex"],
                    claude_home=homes["claude"],
                    copilot_home=homes["copilot"],
                    antigravity_home=homes["antigravity"],
                    git_user_name=git_user_name,
                    skip_repository_update=True,
                    skip_client_instructions=not include_fragments,
                    skip_next_playwright_install=True,
                    allow_unrelated_local_changes=True,
                )
            )
            warnings.extend(_strings(validation.get("warnings")))
            native_count = next(
                (surface["installedSkillCount"] for surface in validation["surfaces"] if surface["id"] == "claude-native"),
                None,
            )
            repository_count = sum(
                int(surface["installedSkillCount"])
                for surface in validation["surfaces"]
                if surface["id"] == "claude-repository"
            )
            repository_text = f", {repository_count} in repository checkouts" if repository_count else ""
            actions.append(
                f"Reconciled installed skills at {head[:12]}: {validation['installedSkillCount']}/"
                f"{validation['manifestSkillCount']} shared, {native_count} Claude-native{repository_text}."
            )
    except Exception as exc:  # noqa: BLE001 - every sync problem becomes a reported error
        errors.append(str(exc))
        if head is None:
            try:
                head = repository_head(repository_path)
            except Exception:  # noqa: BLE001
                head = None
    warnings.extend(warning for warning in fetch_warnings if warning)

    tasks = None
    if not errors:
        try:
            recorded = read_state(state_file)
            repository_state = recorded.get("claudeRepositorySkills") if isinstance(recorded, dict) else None
            checkouts = repository_skills.checkout_list(
                repository_state.get("checkouts") if isinstance(repository_state, dict) else []
            )
            tasks = scheduled_tasks.session_sync(repository_path, agents_path, homes["claude"], checkouts)
            actions.extend(tasks["actions"])
            warnings.extend(tasks["warnings"])
            errors.extend(tasks["errors"])
        except Exception as exc:  # noqa: BLE001 - every sync problem becomes a reported error
            errors.append(f"Scheduled tasks could not be installed: {exc}")

    if not skip_claude_ai_report and not errors:
        try:
            helper = load_helper(repository_path, CLAUDE_HELPER, "Claude session sync helper")
            try:
                claude_ai = helper.claude_ai_report(
                    Path(repository_path).resolve(),
                    Path(os.path.join(agents_path, UPLOAD_DIRECTORY)),
                    [Path(root) for root in claude_ai_plugin_roots],
                    True,
                )
                private_enabled = _strings(claude_ai.get("privateEnabled"))
                if private_enabled:
                    warnings.append(
                        "Disable or remove these repository-scoped claude.ai copies manually: "
                        + ", ".join(private_enabled)
                    )
            except HELPER_ERRORS as exc:
                raise SetupError(f"claude skill sync failed: {exc}") from None
        except Exception as exc:  # noqa: BLE001 - the comparison never blocks the sync
            claude_ai = None
            warnings.append(f"The claude.ai skill comparison failed: {exc}")

    if not skip_skills_upload and not errors:
        # Packaging takes longer than a session should wait: this sync reports what
        # the previous background run left, then starts the next one without waiting.
        result_file = os.path.join(agents_path, SKILLS_UPLOAD_RESULT_FILE)
        synced_head = str(head or "")
        taken = take_skills_upload_result(result_file)
        skills_upload = taken or {"status": "started"}
        if skills_upload.get("status") in ("current", "packaged") and (
            not synced_head or skills_upload.get("head") != synced_head
        ):
            # Readers of the report take `current` or `packaged` as true of the recorded
            # commit, and the summary names the commit its run packaged; one without
            # that name, or with another, says nothing of this commit.
            skills_upload = {"status": "started"}
        selected_names = {
            str(entry.get("name", "")) for entry in recorded["sharedSkills"]["entries"]
        }
        reported_names = skills_upload.get("selectedSkills")
        offered = set(_strings(skills_upload.get("packaged"))) | set(_strings(skills_upload.get("current")))
        if (reported_names is not None and set(_strings(reported_names)) != selected_names) or not offered <= selected_names:
            skills_upload = {"status": "started"}
        if taken is None:
            last_error = carried_skills_upload_error(previous_report.get("skillsUpload"))
            if last_error:
                skills_upload = {**skills_upload, "lastError": last_error}
        try:
            start_skills_upload(repository_path, result_file, synced_head)
        except Exception as exc:  # noqa: BLE001 - packaging never blocks the sync
            skills_upload = {
                **skills_upload,
                "status": "failed",
                "error": f"{SKILLS_UPLOAD_START_FAILURE}{exc}",
            }
        packaged = list(skills_upload.get("packaged") or [])
        removed = list(skills_upload.get("removed") or [])
        if packaged:
            actions.append(
                f"Packaged {len(packaged)} skill archive(s) in {skills_upload.get('uploadDirectory')}: "
                f"{', '.join(packaged)}; import them in ChatGPT."
            )
        if removed:
            actions.append(f"Removed the archives of undeclared skills: {', '.join(removed)}.")
        if skills_upload.get("kept"):
            warnings.append("Potentially obsolete skill archives could not be inspected or removed; do not import them and retry: " + ", ".join(_strings(skills_upload["kept"])))
        if skills_upload.get("status") == "failed":
            warnings.append(f"Some skill archives could not be packaged: {skills_upload.get('error')}")
        elif skills_upload.get("lastError"):
            warnings.append(f"Some skill archives could not be packaged: {skills_upload.get('lastError')}")

    status = "blocked" if errors else "updated" if actions else "current"
    # Unchanged warnings and claude.ai findings are reported once, not at every
    # session start; actions and blocking errors are always surfaced. The status
    # is left out so an 'updated' run is not echoed by the next 'current' one.
    ai = claude_ai if isinstance(claude_ai, dict) else {}
    fingerprint_source = {
        "warnings": _unique_sorted(warnings),
        "errors": _unique_sorted(errors),
        "claudeAiDrift": _strings(ai.get("drift")),
        "claudeAiPackageErrors": _strings(ai.get("packageErrors")),
    }
    fingerprint = sha256_text(json.dumps(fingerprint_source, separators=(",", ":"), ensure_ascii=False))
    # A pending registration needs Claude, so it is surfaced at every session start
    # until it is confirmed.
    pending_tasks = list(tasks["pending"]) if isinstance(tasks, dict) else []
    notify = (
        bool(actions)
        or bool(errors)
        or bool(pending_tasks)
        or fingerprint != str(previous_report.get("notificationFingerprint") or "")
    )

    report = {
        "schemaVersion": 1,
        "generatedAtUtc": format_time(_utc_now()),
        "status": status,
        "repositoryPath": repository_path,
        "branch": branch,
        "head": head,
        "previousHead": previous_head,
        "fetched": fetched,
        "lastFetchUtc": format_time(last_fetch) if last_fetch is not None else None,
        "lastFetchAttemptUtc": format_time(last_attempt) if last_attempt is not None else None,
        "fetchWarnings": [warning for warning in fetch_warnings if warning],
        "actions": actions,
        "warnings": _unique_sorted(warnings),
        "errors": _unique_sorted(errors),
        "notes": notes,
        "claudeAi": claude_ai,
        "skillsUpload": skills_upload,
        "scheduledTasks": (
            {
                "pending": pending_tasks,
                "confirmCommand": tasks["confirmCommand"],
                "releaseCommand": tasks["releaseCommand"],
                "lines": tasks["lines"],
            }
            if isinstance(tasks, dict)
            else None
        ),
        "notificationFingerprint": fingerprint,
        "notify": notify,
        "reportPath": report_path,
    }
    return persist_sync_report(report, report_path, always_report, previous_report)


def persist_sync_report(
    report: dict[str, object], report_path: str, always_report: bool, previous_report: dict[str, object]
) -> dict[str, object]:
    """Persist sync state and recover undelivered notifications under the installation lock."""
    recovered = []
    omitted = 0
    if previous_report.get("notificationPending"):
        omitted = int(previous_report.get("recoveredNotificationsOmitted") or 0)
        seen = set()
        # Walk newest first so a recurring identity retains its latest payload and position.
        for candidate in reversed([*(previous_report.get("recoveredNotifications") or []), previous_report]):
            if not isinstance(candidate, dict):
                continue
            historical = {
                key: candidate.get(key)
                for key in ("generatedAtUtc", "head", "status", "actions", "warnings", "errors", "claudeAi", "skillsUpload")
            }
            historical["warnings"] = [
                warning for warning in _strings(historical["warnings"])
                if not warning.startswith(REPORT_WRITE_WARNING_PREFIXES)
            ]
            ai = historical["claudeAi"] if isinstance(historical["claudeAi"], dict) else {}
            diagnostics = [
                _strings(historical["actions"]), historical["warnings"], _strings(historical["errors"]),
                _strings(ai.get("drift")), _strings(ai.get("packageErrors")),
            ]
            # A quiet retry or a repeated persistence failure is not a new notification.
            if not any(diagnostics):
                continue
            identity = json.dumps([historical["head"], historical["status"], *diagnostics], ensure_ascii=False)
            if identity in seen:
                continue
            seen.add(identity)
            recovered.append(historical)
        omitted += max(0, len(recovered) - RECOVERED_NOTIFICATION_LIMIT)
        recovered = list(reversed(recovered[:RECOVERED_NOTIFICATION_LIMIT]))
        report["notify"] = True
    report["recoveredNotifications"] = recovered
    report["recoveredNotificationsOmitted"] = omitted
    prefix = report_path + ".notification-"
    snapshot = prefix + _utc_now().strftime("%Y%m%d%H%M%S%f") + "-" + uuid.uuid4().hex + ".json"
    # Journal the undelivered data before attempting the immutable snapshot.
    # A failed final write leaves the journal pending, so replay is at least once.
    report["notificationPending"] = bool(report["notify"] or always_report)
    report["notificationReportPath"] = None
    latest_saved = False
    try:
        write_bytes_atomic(report_path, json_bytes(report))
        latest_saved = True
    except (SetupError, OSError, ValueError) as exc:
        report["warnings"] = list(report["warnings"]) + [f"The sync report could not be written: {exc}"]
        report["notify"] = True
        report["notificationPending"] = True
    if not report["notificationPending"]:
        return report

    report["notificationReportPath"] = snapshot
    report["notificationPending"] = False
    try:
        write_bytes_atomic(snapshot, json_bytes(report))
    except (SetupError, OSError, ValueError) as exc:
        report["warnings"] = list(report["warnings"]) + [f"The notification report could not be written: {exc}"]
        report["notificationReportPath"] = None
        report["notificationPending"] = True
        report["notify"] = True
    if latest_saved:
        try:
            write_bytes_atomic(report_path, json_bytes(report))
        except (SetupError, OSError, ValueError) as exc:
            report["warnings"] = list(report["warnings"]) + [f"The sync report could not be written: {exc}"]
            report["notify"] = True
            if report["notificationReportPath"]:
                # The original snapshot is already valid. Refresh its diagnostics
                # before exposing the pointer, but never invalidate it on failure.
                try:
                    write_bytes_atomic(snapshot, json_bytes(report))
                except (SetupError, OSError, ValueError):
                    pass
    if report["notificationReportPath"]:
        try:
            base = Path(prefix)
            older = sorted(
                (p for p in base.parent.iterdir()
                 if p.name.startswith(base.name)
                 and NOTIFICATION_REPORT_PATTERN.fullmatch(p.name[len(base.name):])
                 and str(p) != snapshot and not p.is_symlink() and p.is_file()),
                reverse=True,
            )
            for path in older[NOTIFICATION_REPORT_LIMIT - 1:]:
                path.unlink(missing_ok=True)
        except OSError:
            pass  # Cleanup must not invalidate the new snapshot.
    return report


def failure_result(agents_path: str, exc: BaseException) -> dict[str, object]:
    """The result of a sync that could not run at all."""
    return {
        "status": "blocked",
        "notify": True,
        "head": None,
        "reportPath": os.path.join(agents_path, REPORT_FILE),
        "actions": [],
        "warnings": [],
        "errors": [f"Agent Context skill sync could not run: {exc}"],
        "claudeAi": None,
    }


def read_shell_guard_lesson(agents_path: str) -> str | None:
    """Return the trimmed lesson the shell-guard mod writes under `agents_path`, or None.

    A missing, blank, or unreadable file gives None, so the hook never fails over it.
    """
    try:
        with open(os.path.join(agents_path, SHELL_GUARD_LESSON_FILE), encoding="utf-8-sig") as handle:
            lesson = handle.read().strip()
    except (OSError, UnicodeDecodeError):
        return None
    return lesson or None


def hook_payload(result: dict[str, object], lesson: str | None = None, notify: bool = True) -> dict[str, object]:
    """Return the SessionStart hook output of `sync-claude-skills.ps1` for a result.

    The sync context points to the report rather than repeating its contents.
    `lesson`, the shell-guard lesson, is the last context line. When `notify` is false,
    the sync has nothing notable: the payload carries only the lesson, with no message.
    """
    if not notify:
        return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": lesson or ""}}
    head = str(result.get("head") or "")
    short_head = head[:12] if len(head) >= 12 else "unknown"
    actions = [str(item) for item in _strings(result.get("actions")) if item]
    errors = [str(item) for item in _strings(result.get("errors")) if item]
    warnings = [item for item in _strings(result.get("warnings")) if item]

    claude_ai = result.get("claudeAi")
    claude_ai_summary = None
    if isinstance(claude_ai, dict):
        drift = [item for item in _strings(claude_ai.get("drift")) if item]
        # Skills absent from claude.ai or turned off there are intentional (the native
        # bridge provides them), so only outdated copies that sessions still load are reported.
        if drift:
            claude_ai_summary = f"claude.ai: {len(drift)} outdated"

    scheduled = result.get("scheduledTasks")
    task_lines = [str(item) for item in _strings(scheduled.get("lines")) if item] if isinstance(scheduled, dict) else []

    summary = f"Agent Context skills {result.get('status')} ({short_head})"
    if errors:
        first = " ".join(errors[0].split())
        if len(first) > 160:
            first = first[:157] + "..."
        summary += f": {first}"
    elif actions:
        summary += f": {len(actions)} change(s) applied"
    if warnings:
        summary += f"; {len(warnings)} warning(s)"
    if claude_ai_summary:
        summary += f"; {claude_ai_summary}"
    task_summary = None
    if task_lines:
        # The last line holds the steps shared by the task lines before it.
        pending = scheduled.get("pending")
        count = len(pending) if isinstance(pending, list) and pending else len(task_lines)
        task_summary = f"{count} scheduled task change(s) for the desktop app"
        summary += f"; {task_summary}"
    snapshot = result.get("notificationReportPath")
    recovered = result.get("recoveredNotifications") or []
    recovered_actions = [
        action for item in recovered if isinstance(item, dict)
        for action in _strings(item.get("actions")) if action
    ]
    omitted = int(result.get("recoveredNotificationsOmitted") or 0)
    if omitted:
        summary += f"; {omitted} older recovery notification(s) omitted at journal limit"
    if not snapshot:
        summary += "; no fresh report available"
        persistence = [item for item in warnings if item.startswith(REPORT_WRITE_WARNING_PREFIXES)]
        other_warnings = [item for item in warnings if item not in persistence]
        samples = [
            " ".join(item.split())[:120]
            for group in (actions, errors, other_warnings, persistence) for item in group[:2]
        ]
        context = summary + ". " + "; ".join(samples)
        if recovered_actions:
            historical_sample = " ".join(recovered_actions[-1].split())[:120]
            context += f". {len(recovered_actions)} historical action(s); sample: {historical_sample}"
        if any("import them in ChatGPT" in action for action in recovered_actions + actions):
            context += ". Packaged skill archives: import them in ChatGPT"
        context += ". Check sync-report storage permissions and retry session sync with --always (PowerShell -Always); do not use a stale report."
        if task_summary:
            context += " An interactive session with the Claude desktop scheduled-tasks tools must retry to recover scheduledTasks, then register/update/pause and confirm pending tasks; scheduled-task sessions defer registration; sessions without these tools leave it pending and do not report it as open work."
    else:
        notices = [f"{len(errors)} error(s)", f"{len(warnings)} warning(s)"]
        if claude_ai_summary:
            notices.append(claude_ai_summary)
        if task_summary:
            notices.append(task_summary)
        context = (
            f"Agent Context skill sync: {result.get('status')} at {short_head}. Report: {snapshot}. "
            + "; ".join(notices) + ". Read only relevant report fields before acting."
        )
        if recovered:
            context += " Read recoveredNotifications for undelivered historical diagnostics."
        if omitted:
            context += f" {omitted} older recovery notification(s) omitted at journal limit; inspect the sync state before acting."
        if task_summary:
            context += " An interactive session with the Claude desktop scheduled-tasks tools must read scheduledTasks and register/update/pause and confirm pending tasks; scheduled-task sessions defer registration; sessions without these tools leave it pending and do not report it as open work."
    lines = [context]
    if lesson:
        lines.append(lesson)
    return {
        "systemMessage": summary,
        "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "\n".join(lines)},
    }
