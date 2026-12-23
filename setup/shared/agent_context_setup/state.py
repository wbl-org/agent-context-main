"""The setup state file `agent-context.setup-state.json` under the agents root.

The state records which roots, entries, client blocks, hook, and native config
the installer owns, so a later run can reconcile them. Its keys and their order
are those of the PowerShell setup; the Python setup adds
`claudeSessionSync.interpreterPath` for the interpreter its hook runs.
"""

from __future__ import annotations

import os

from . import STATE_SCHEMA_VERSION
from .paths import SetupError, find_entry, is_regular_file, json_bytes, read_json_file, same_name, write_bytes_atomic


STATE_FILE = "agent-context.setup-state.json"
INSTALLED_MANIFEST_FILE = "agent-context.manifest.yaml"


def state_path(agents_path: str) -> str:
    return os.path.join(agents_path, STATE_FILE)


def read_state(path: str, expected_identity: str | None = None) -> dict[str, object] | None:
    """Return the previous state, None when absent; refuse anything it cannot trust."""
    found = find_entry(path)
    if found is None:
        return None
    if not is_regular_file(found):
        raise SetupError(f"Setup state is not a regular file and will not be overwritten automatically: {path}")
    try:
        state = read_json_file(found)
    except SetupError:
        raise SetupError(f"Setup state is invalid JSON and will not be overwritten automatically: {path}") from None
    if not isinstance(state, dict):
        raise SetupError(f"Setup state is invalid JSON and will not be overwritten automatically: {path}")
    version = state.get("schemaVersion")
    if isinstance(version, bool) or version != STATE_SCHEMA_VERSION:
        raise SetupError(f"Unsupported setup state schemaVersion in '{path}'.")
    identity = state.get("repositoryIdentity")
    identity = "" if identity is None else str(identity)
    if expected_identity and not same_name(identity, expected_identity):
        raise SetupError(f"Setup state belongs to an unexpected repository identity: {identity}")
    return state


def native_config_default(target_path: str) -> dict[str, object]:
    return {"enabled": False, "targetPath": target_path, "fragmentPath": None, "fragmentSha256": None, "owned": {}}


def session_sync_default(settings_path: str) -> dict[str, object]:
    return {"enabled": False, "settingsPath": settings_path, "scriptPath": None, "interpreterPath": None, "hookArguments": []}


def set_state_head(path: str, head: str) -> None:
    """Record a new installed commit when no installed input changed since the recorded one."""
    state = read_state(path)
    if state is None:
        raise SetupError(f"Setup state is missing: {path}")
    state["head"] = head
    write_state(path, state)


def build_state(
    identity: str,
    repository_path: str,
    branch: str,
    head: str,
    manifest_sha256: str,
    manifest_skill_count: int,
    shared_skills: dict[str, object],
    claude_native_skills: dict[str, object],
    claude_repository_skills: dict[str, object],
    claude_session_sync: dict[str, object],
    claude_settings_sync: dict[str, object],
    codex_config_sync: dict[str, object],
    adapters: list[dict[str, str]],
) -> dict[str, object]:
    """Return the next state in the key order of the PowerShell setup."""
    return {
        "schemaVersion": STATE_SCHEMA_VERSION,
        "repositoryIdentity": identity,
        "repositoryPath": repository_path,
        "branch": branch,
        "head": head,
        "manifestSha256": manifest_sha256,
        "manifestSkillCount": manifest_skill_count,
        "sharedSkills": shared_skills,
        "claudeNativeSkills": claude_native_skills,
        "claudeRepositorySkills": claude_repository_skills,
        "claudeSessionSync": claude_session_sync,
        "claudeSettingsSync": claude_settings_sync,
        "codexConfigSync": codex_config_sync,
        "adapters": adapters,
    }


def write_state(path: str, state: dict[str, object]) -> bool:
    return write_bytes_atomic(path, json_bytes(state))
