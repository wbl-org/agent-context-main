"""Native config fragments in the Claude `settings.json` and the Codex `config.toml`.

The merge logic lives beside each fragment in the checkout
(`setup/claude-local/claude_skill_sync.py`, `setup/codex-local/codex_config_sync.py`)
and is loaded from there by path, so a fragment and its merge always come from the
same commit. An explicit enable or disable needs its client selected; an enabled
fragment is kept current by every later run that selects that client; disable
removes only what a previous run recorded, so a user's equal-valued keys are never
taken for managed ones. A moved target is cleaned up before the new one is written.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from .manifest import sha256_file
from .paths import SetupError, assert_no_links_below, fold, normalize, read_json_file
from .state import native_config_default


HELPER_ERRORS = (RuntimeError, OSError, ValueError)
CLAUDE_HELPER = ("setup", "claude-local", "claude_skill_sync.py")
CODEX_HELPER = ("setup", "codex-local", "codex_config_sync.py")
PERMISSION_REGISTRY = (".agents", "permissions.json")
STATE_KEYS = {"Claude": "claudeSettingsSync", "Codex": "codexConfigSync"}
_HELPERS: dict[tuple[str, str], ModuleType] = {}


def load_helper(repository_path: str, parts: tuple[str, ...], label: str) -> ModuleType:
    """Import a helper module from the checkout, once per path and content."""
    path = os.path.join(repository_path, *parts)
    if not os.path.isfile(path):
        raise SetupError(f"{label} is missing: {path}")
    with open(path, "rb") as handle:
        digest = hashlib.sha256(handle.read()).hexdigest()
    key = (fold(normalize(path)), digest)
    module = _HELPERS.get(key)
    if module is not None:
        return module
    name = f"agent_context_setup_helper_{digest[:16]}_{len(_HELPERS)}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SetupError(f"{label} cannot be loaded: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    # A __pycache__ written in the checkout, by this import or a later one of
    # the helper, would leave the tree that setup validates as clean with
    # untracked files. The helpers set this flag for the process themselves.
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 - any import failure of a checkout file stops setup
        sys.modules.pop(name, None)
        raise SetupError(f"{label} cannot be loaded from '{path}': {exc}") from None
    _HELPERS[key] = module
    return module


@dataclass
class NativeConfigDefinition:
    client: str
    label: str
    target_path: str
    fragment_path: str
    tracks_ownership: bool
    placeholders: dict[str, str]
    helper_parts: tuple[str, ...]
    failure_prefix: str
    # The permission registry whose active profile's native settings are merged with the fragment.
    permissions_path: str


@dataclass
class NativeConfigPlan:
    client: str
    action: str | None
    definition: NativeConfigDefinition | None
    previous_definition: NativeConfigDefinition | None
    previous_entry: dict[str, object] | None
    previous_owned: object
    target_path: str


def native_config_definition(
    client: str, repository_path: str, agents_path: str, target_path: str
) -> NativeConfigDefinition:
    # Fragments stay machine-independent: every path they need is a {{placeholder}}
    # resolved here from the installation's own parameters.
    native_home = os.path.dirname(target_path)
    permissions_path = os.path.join(repository_path, *PERMISSION_REGISTRY)
    if client == "Claude":
        return NativeConfigDefinition(
            client="Claude",
            label="Claude settings fragment",
            target_path=target_path,
            fragment_path=os.path.join(repository_path, "setup", "claude-local", "settings.fragment.json"),
            tracks_ownership=True,
            placeholders={"repositoryPath": repository_path, "agentsPath": agents_path, "claudeHome": native_home},
            helper_parts=CLAUDE_HELPER,
            failure_prefix="claude skill sync failed",
            permissions_path=permissions_path,
        )
    if client == "Codex":
        return NativeConfigDefinition(
            client="Codex",
            label="Codex config fragment",
            target_path=target_path,
            fragment_path=os.path.join(repository_path, "setup", "codex-local", "config.fragment.toml"),
            tracks_ownership=False,
            placeholders={"repositoryPath": repository_path, "agentsPath": agents_path, "codexHome": native_home},
            helper_parts=CODEX_HELPER,
            failure_prefix="codex config sync failed",
            permissions_path=permissions_path,
        )
    raise SetupError(f"Unsupported native config client: {client}")


def _owned_pairs(owned: object) -> list[str]:
    if not isinstance(owned, dict):
        return []
    return [f"{pointer}={'' if digest is None else digest}" for pointer, digest in owned.items()]


def native_config_action(
    repository_path: str, definition: NativeConfigDefinition, action: str, owned: object = None
) -> dict[str, object]:
    """Run one helper action in process; `check` returns its status instead of failing on a difference."""
    target = definition.target_path
    assert_no_links_below(target, os.path.dirname(os.path.dirname(normalize(target))), f"{definition.label} target")
    helper = load_helper(repository_path, definition.helper_parts, f"{definition.client} native config helper")
    try:
        if definition.tracks_ownership:
            # Ownership is validated exactly as the helper's --owned option would.
            recorded = helper.parse_owned(_owned_pairs(owned)) if owned is not None else {}
            result, code = helper.settings_fragment(
                action,
                Path(target),
                Path(definition.fragment_path),
                dict(definition.placeholders),
                recorded,
                Path(definition.permissions_path),
            )
        else:
            result, code = helper.config_fragment(
                action,
                Path(target),
                Path(definition.fragment_path),
                dict(definition.placeholders),
                Path(definition.permissions_path),
                helper.find_codex() if action == "install" else None,
            )
    except HELPER_ERRORS as exc:
        raise SetupError(
            f"{definition.label} {action} failed for '{target}': {definition.failure_prefix}: {exc}"
        ) from None
    if code not in ((0, 3) if action == "check" else (0,)):
        raise SetupError(f"{definition.label} {action} failed for '{target}': exit code {code}")
    return result


def _enabled(entry: object) -> bool:
    return isinstance(entry, dict) and bool(entry.get("enabled"))


def fragment_clients(
    state_file: str, selected_clients: list[str], claude_settings_sync: str, codex_config_sync: str
) -> list[str]:
    """Return the clients whose config fragment the run installs, from a tolerant state read."""
    previous = None
    if os.path.isfile(state_file):
        try:
            previous = read_json_file(state_file)
        except SetupError:
            previous = None
    result = []
    for client, requested in (("Claude", claude_settings_sync), ("Codex", codex_config_sync)):
        if client not in selected_clients:
            continue
        entry = previous.get(STATE_KEYS[client]) if isinstance(previous, dict) else None
        if requested == "enable" or (requested == "unchanged" and _enabled(entry)):
            result.append(client)
    return result


def native_config_plan(
    client: str,
    previous_entry: object,
    requested: str,
    client_selected: bool,
    target_path: str,
    repository_path: str,
    agents_path: str,
) -> NativeConfigPlan:
    was_enabled = _enabled(previous_entry)
    previous_target = ""
    if was_enabled:
        previous_target = str(previous_entry.get("targetPath") or "")
        if not previous_target.strip():
            raise SetupError(f"Previous {client} native config ownership state has no target path.")
        previous_target = normalize(previous_target)
    action = None
    if client_selected and requested == "disable" and was_enabled:
        action = "remove"
    elif client_selected and (requested == "enable" or (requested == "unchanged" and was_enabled)):
        action = "install"

    definition = None
    previous_definition = None
    if action == "remove":
        definition = native_config_definition(client, repository_path, agents_path, previous_target)
    elif action == "install":
        definition = native_config_definition(client, repository_path, agents_path, target_path)
        if was_enabled and fold(previous_target) != fold(target_path):
            previous_definition = native_config_definition(client, repository_path, agents_path, previous_target)
    return NativeConfigPlan(
        client=client,
        action=action,
        definition=definition,
        previous_definition=previous_definition,
        previous_entry=previous_entry if isinstance(previous_entry, dict) else None,
        previous_owned=previous_entry.get("owned") if was_enabled else None,
        target_path=target_path,
    )


def assert_plan(repository_path: str, plan: NativeConfigPlan) -> None:
    """Read-only: surface invalid targets, unreadable fragments, and merge conflicts first."""
    if plan.action is None:
        return
    moved = plan.previous_definition is not None
    native_config_action(repository_path, plan.definition, "check", None if moved else plan.previous_owned)
    if moved:
        native_config_action(repository_path, plan.previous_definition, "check", plan.previous_owned)


def new_native_state(
    enabled: bool, target_path: str, fragment_path: str | None = None, owned: object = None
) -> dict[str, object]:
    state = native_config_default(target_path)
    state["enabled"] = enabled
    if enabled and fragment_path and fragment_path.strip():
        state["fragmentPath"] = fragment_path
        state["fragmentSha256"] = sha256_file(fragment_path)
    state["owned"] = owned if owned is not None else {}
    return state


def apply_plan(repository_path: str, plan: NativeConfigPlan, warnings: list[str]) -> dict[str, object]:
    """Carry out the plan and return the state entry to record."""
    if plan.action is None:
        if plan.previous_entry is not None:
            return plan.previous_entry
        return new_native_state(False, plan.target_path)
    label = plan.definition.label
    if plan.previous_definition is not None:
        moved = native_config_action(repository_path, plan.previous_definition, "remove", plan.previous_owned)
        if str(moved.get("backup") or "").strip():
            warnings.append(f"Previous {label} target was backed up to '{moved['backup']}'.")
    owned = None if plan.previous_definition is not None else plan.previous_owned
    result = native_config_action(repository_path, plan.definition, plan.action, owned)
    if str(result.get("backup") or "").strip():
        warnings.append(f"{label} target was backed up to '{result['backup']}'.")
    for profile in result.get("profiles") or []:
        if profile.get("error"):
            warnings.append(f"{label} did not update '{profile['settings']}': {profile['error']}")
        elif profile.get("backup"):
            warnings.append(f"{label} extra profile was backed up to '{profile['backup']}'.")
    preserved = [str(value) for value in result.get("preserved") or []]
    if preserved:
        warnings.append(f"{label} left user-modified value(s) unchanged: {', '.join(preserved)}.")
    # The Codex helper's notices, such as trusting a new or changed Stop hook through /hooks.
    warnings.extend(str(notice) for notice in result.get("notices") or [])
    if plan.action == "remove" or result.get("status") == "skipped":
        return new_native_state(False, plan.definition.target_path)
    return new_native_state(True, plan.definition.target_path, plan.definition.fragment_path, result.get("owned"))
