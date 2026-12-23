"""The managed Claude SessionStart hook that keeps the installed skills current.

The Python setup registers `<interpreter> <checkout>/setup/agent_context_setup.py
sync` with the installation's own repository URL, branch, agents root, and Claude
home, so the hook never falls back to defaults that could reconcile a different
Claude home. The interpreter is the absolute path of the Python running setup; the
state records it and the validator fails when it is gone, until setup refreshes
it. A state written by the PowerShell setup records its `.ps1` script and is
checked in the PowerShell form, with Windows PowerShell from the system directory.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .native_config import CLAUDE_HELPER, HELPER_ERRORS, load_helper
from .paths import IS_WINDOWS, SetupError, assert_no_links_below, normalize


HOOK_TIMEOUT = 90
PYTHON_SCRIPT = ("setup", "agent_context_setup.py")
POWERSHELL_SCRIPT = ("setup", "claude-local", "sync-claude-skills.ps1")


@dataclass
class HookDefinition:
    settings_path: str
    script_path: str
    interpreter_path: str
    hook_arguments: list[str] = field(default_factory=list)


def windows_powershell_path() -> str:
    """Return Windows PowerShell under the system directory, as [Environment]::SystemDirectory does."""
    system = ""
    if IS_WINDOWS:
        try:
            import ctypes

            buffer = ctypes.create_unicode_buffer(32768)
            length = ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
            if 0 < length < len(buffer):
                system = buffer.value
        except (AttributeError, OSError):
            system = ""
    if not system:
        system = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32")
    return os.path.join(system, "WindowsPowerShell", "v1.0", "powershell.exe")


def interpreter_path() -> str:
    if not sys.executable:
        raise SetupError("The running Python interpreter has no path; the Claude session hook cannot record it.")
    return os.path.abspath(sys.executable)


def is_powershell_script(script: object) -> bool:
    return isinstance(script, str) and script.casefold().endswith(".ps1")


def hook_arguments(repository_url: str, branch: str, agents_path: str, claude_home: str) -> list[str]:
    # The hook must sync exactly the installation that registered it; defaults
    # could reconcile (and uninstall) a different Claude home.
    return ["--repository-url", repository_url, "--branch", branch, "--agents-path", agents_path, "--claude-home", claude_home]


def python_hook_definition(
    repository_path: str, settings_path: str, arguments: list[str] | None = None, interpreter: str | None = None
) -> HookDefinition:
    return HookDefinition(
        settings_path=settings_path,
        script_path=os.path.join(repository_path, *PYTHON_SCRIPT),
        interpreter_path=interpreter or interpreter_path(),
        hook_arguments=list(arguments or []),
    )


def powershell_hook_definition(repository_path: str, settings_path: str, arguments: list[str] | None = None) -> HookDefinition:
    return HookDefinition(
        settings_path=settings_path,
        script_path=os.path.join(repository_path, *POWERSHELL_SCRIPT),
        interpreter_path=windows_powershell_path(),
        hook_arguments=list(arguments or []),
    )


def hook_action(repository_path: str, definition: HookDefinition, action: str) -> dict[str, object]:
    """Install, check, or remove the hook in process; `check` returns its status instead of failing."""
    settings = definition.settings_path
    assert_no_links_below(settings, os.path.dirname(os.path.dirname(normalize(settings))), "Claude settings path")
    helper = load_helper(repository_path, CLAUDE_HELPER, "Claude session sync helper")
    try:
        result, code = helper.settings_hook(
            action,
            Path(settings),
            definition.script_path,
            definition.interpreter_path,
            HOOK_TIMEOUT,
            list(definition.hook_arguments),
        )
    except HELPER_ERRORS as exc:
        raise SetupError(f"Claude session hook {action} failed for '{settings}': claude skill sync failed: {exc}") from None
    if code not in ((0, 3) if action == "check" else (0,)):
        raise SetupError(f"Claude session hook {action} failed for '{settings}': exit code {code}")
    return result


def recorded_hook_definition(repository_path: str, session_state: dict[str, object], claude_home: str) -> HookDefinition:
    """Return the hook a recorded enabled session sync expects, from the current checkout."""
    settings = str(session_state.get("settingsPath") or os.path.join(claude_home, "settings.json"))
    raw_arguments = session_state.get("hookArguments")
    arguments = [str(value) for value in raw_arguments] if isinstance(raw_arguments, list) else []
    if is_powershell_script(session_state.get("scriptPath")):
        return powershell_hook_definition(repository_path, settings, arguments)
    interpreter = str(session_state.get("interpreterPath") or "")
    if not interpreter.strip() or not os.path.isfile(interpreter):
        raise SetupError(f"Claude session sync interpreter is missing: {interpreter or '(not recorded)'}")
    return python_hook_definition(repository_path, settings, arguments, interpreter)


def check_hook(repository_path: str, session_state: dict[str, object], claude_home: str) -> str | None:
    """Return why the recorded hook is not in place, or None."""
    try:
        definition = recorded_hook_definition(repository_path, session_state, claude_home)
        status = hook_action(repository_path, definition, "check").get("status") or "unknown"
        if status != "present":
            return f"Claude session sync hook is {status} in '{definition.settings_path}'."
        return None
    except (SetupError, OSError) as exc:
        return str(exc)
