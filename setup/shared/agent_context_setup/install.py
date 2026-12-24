"""The install sequence: prepare the checkout, preflight, install, record, validate.

Every deterministic conflict check runs before any managed skill, client
instruction, hook, native config, manifest, state, or backup changes: the skill
surfaces, then the client instruction blocks, the Claude session hook, and the
native config fragments. The changes then follow in the order of the PowerShell
setup: surfaces, client instructions, hook, native config, state, installed
manifest, and the final validation.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from .adapters import (
    adapter_map,
    adapter_records,
    client_definition,
    install_antigravity_skills_config,
    install_instruction,
)
from .claude_hook import hook_action, hook_arguments, python_hook_definition
from .manifest import SkillEntry, claude_native_entries, parse_manifest, sha256_file, tree_digest
from .native_config import apply_plan, assert_plan, fragment_clients, native_config_plan
from .paths import (
    SetupError,
    assert_not_link,
    default_paths,
    find_entry,
    fold,
    is_regular_file,
    is_within,
    move_to_backup,
    normalize,
    overlaps,
    same_path,
    write_bytes_atomic,
)
from . import claude_agents, next_playwright, repository_skills, scheduled_tasks
from .repository import (
    DEFAULT_REPOSITORY_URL,
    assert_no_ignored_skill_files,
    prepare_repository,
    protected_pathspecs,
    remote_identity,
    require_git,
)
from .state import INSTALLED_MANIFEST_FILE, build_state, read_state, session_sync_default, state_path, write_state
from .surfaces import REPLACE_HINT, install_surface, preflight_surface
from .validate import validate_setup


CLIENTS = ("Codex", "Claude", "Copilot", "Antigravity")
# The minimum supported installation; the other clients are opt-in.
DEFAULT_CLIENTS = ("Codex", "Claude")
TOGGLES = ("unchanged", "enable", "disable")


@dataclass
class InstallOptions:
    clients: list[str] = field(default_factory=lambda: list(DEFAULT_CLIENTS))
    repository_url: str = DEFAULT_REPOSITORY_URL
    branch: str = "main"
    repository_path: str = field(default_factory=lambda: default_paths()["repository"])
    agents_path: str = field(default_factory=lambda: default_paths()["agents"])
    codex_home: str = field(default_factory=lambda: default_paths()["codex"])
    claude_home: str = field(default_factory=lambda: default_paths()["claude"])
    copilot_home: str = field(default_factory=lambda: default_paths()["copilot"])
    antigravity_home: str = field(default_factory=lambda: default_paths()["antigravity"])
    git_user_name: str = "WBLD4A"
    claude_native_skills: str = "unchanged"
    claude_session_sync: str = "unchanged"
    claude_skill_effort: str = "unchanged"
    claude_settings_sync: str = "unchanged"
    codex_config_sync: str = "unchanged"
    # None keeps the recorded checkouts; a list (possibly empty) replaces them.
    claude_repository_checkouts: list[str] | None = None
    replace_existing_skills: bool = False
    skip_repository_update: bool = False
    skip_client_instructions: bool = False
    # The session-start sync sets it: its hook time limit leaves no room for an npm download.
    skip_next_playwright_install: bool = False
    allow_unrelated_local_changes: bool = False


def canonical_clients(clients: list[str]) -> list[str]:
    requested = {client.casefold() for client in clients}
    result = [client for client in CLIENTS if client.casefold() in requested]
    if not result:
        raise SetupError("Select at least one client: Codex, Claude, Copilot, or Antigravity.")
    return result


def default_clients(agents_path: str) -> list[str]:
    """Return the default clients plus the opt-in ones the setup state records, so a rerun keeps those current."""
    recorded = adapter_map(read_state(state_path(normalize(agents_path))))
    return [client for client in CLIENTS if client in DEFAULT_CLIENTS or client in recorded]


def _assert_non_overlapping_roots(repository_path: str, roots: dict[str, str]) -> None:
    for name, path in roots.items():
        if overlaps(path, repository_path):
            raise SetupError(f"Managed root '{name}' overlaps the Agent Context checkout: {path}")
    names = sorted(roots)
    for index, left in enumerate(names):
        for right in names[index + 1:]:
            if overlaps(roots[left], roots[right]):
                raise SetupError(f"Managed roots '{left}' and '{right}' overlap: '{roots[left]}' and '{roots[right]}'.")


def _assert_safe_managed_root(path: str, repository_path: str) -> None:
    if overlaps(path, repository_path):
        raise SetupError(f"Managed destination overlaps the Agent Context checkout: {path}")
    assert_not_link(path, "Managed destination root")


def _text(mapping: object, key: str) -> str:
    if not isinstance(mapping, dict):
        return ""
    value = mapping.get(key)
    return "" if value is None else str(value)


def _surface_root(surface: dict[str, object], label: str) -> str:
    root = _text(surface, "root")
    if not root.strip():
        raise SetupError(f"Previous {label} ownership state has no root path.")
    return normalize(root)


def check_options(options: InstallOptions) -> list[str]:
    """Return the canonical clients, or refuse options that contradict each other; it reads and writes no file."""
    clients = canonical_clients(options.clients)
    for toggle, label, required in (
        (options.claude_native_skills.lower(), "--claude-native-skills", "Claude"),
        (options.claude_session_sync.lower(), "--claude-session-sync", "Claude"),
        (options.claude_skill_effort.lower(), "--claude-skill-effort", "Claude"),
        (options.claude_settings_sync.lower(), "--claude-settings-sync", "Claude"),
        (options.codex_config_sync.lower(), "--codex-config-sync", "Codex"),
    ):
        if toggle not in TOGGLES:
            raise SetupError(f"{label} must be one of: {', '.join(TOGGLES)}.")
        if toggle != "unchanged" and required not in clients:
            raise SetupError(f"{label} enable or disable requires {required} in --clients.")
    if options.claude_repository_checkouts is not None and "Claude" not in clients:
        raise SetupError("--claude-repository-checkouts requires Claude in --clients.")
    return clients


def check_agents_root(repository_path: str, agents_path: str) -> str:
    """Return the agents root, or refuse one that overlaps the checkout or is a link, before anything is created."""
    root = normalize(agents_path)
    _assert_non_overlapping_roots(normalize(repository_path), {"AgentsPath": root})
    assert_not_link(root, "Managed root 'AgentsPath'")
    return root


def check_managed_roots(options: InstallOptions) -> dict[str, str]:
    """Return the managed roots of the selected clients, or refuse roots that overlap the checkout, each other, or a link.

    It only reads the file system, so the install command runs it before it takes
    the skill-sync lock, which creates the agents root and its lock file.
    """
    clients = canonical_clients(options.clients)
    managed_roots = {"AgentsPath": normalize(options.agents_path)}
    if "Codex" in clients:
        managed_roots["CodexHome"] = normalize(options.codex_home)
    if "Claude" in clients:
        managed_roots["ClaudeHome"] = normalize(options.claude_home)
    if "Copilot" in clients:
        managed_roots["CopilotHome"] = normalize(options.copilot_home)
    if "Antigravity" in clients:
        managed_roots["AntigravityHome"] = normalize(options.antigravity_home)
    _assert_non_overlapping_roots(normalize(options.repository_path), managed_roots)
    for name, path in managed_roots.items():
        assert_not_link(path, f"Managed root '{name}'")
    return managed_roots


def run_install(options: InstallOptions) -> dict[str, object]:
    """Install the shared and Claude-native skill surfaces and return the validation result."""
    require_git()
    clients = check_options(options)
    claude_selected = "Claude" in clients
    native_toggle = options.claude_native_skills.lower()
    session_toggle = options.claude_session_sync.lower()
    effort_toggle = options.claude_skill_effort.lower()
    settings_toggle = options.claude_settings_sync.lower()
    config_toggle = options.codex_config_sync.lower()
    instruction_clients = [] if options.skip_client_instructions else list(clients)

    repository_path = normalize(options.repository_path)
    agents_path = normalize(options.agents_path)
    codex_home = normalize(options.codex_home)
    claude_home = normalize(options.claude_home)
    copilot_home = normalize(options.copilot_home)
    antigravity_home = normalize(options.antigravity_home)
    config_clients = fragment_clients(state_path(agents_path), clients, settings_toggle, config_toggle)
    protected = protected_pathspecs(instruction_clients, config_clients)
    managed_roots = check_managed_roots(options)

    repository = prepare_repository(
        repository_path,
        options.repository_url,
        options.branch,
        options.git_user_name,
        skip_update=options.skip_repository_update,
        allow_unrelated_local_changes=options.allow_unrelated_local_changes,
        protected=protected,
    )
    identity = str(repository["identity"])
    if identity.casefold() != remote_identity(options.repository_url).casefold():
        raise SetupError("Prepared repository identity changed unexpectedly.")
    assert_no_ignored_skill_files(repository_path)
    destinations = [agents_path, os.path.join(agents_path, "skills")]
    if "Codex" in clients:
        destinations.append(codex_home)
    if claude_selected:
        destinations += [claude_home, os.path.join(claude_home, "skills")]
    if "Copilot" in clients:
        destinations.append(copilot_home)
    if "Antigravity" in clients:
        destinations.append(antigravity_home)
    for destination in destinations:
        _assert_safe_managed_root(destination, repository_path)

    manifest_path = os.path.join(repository_path, ".agents", "manifest.yaml")
    entries = parse_manifest(manifest_path, repository_path, require_sources=True)
    for entry in entries:
        entry.tree_sha256, _ = tree_digest(entry.source_path)
    global_scopes = repository_skills.global_skill_scopes(repository_path)
    shared_entries = repository_skills.shared_entries(entries, global_scopes)
    manifest_hash = sha256_file(manifest_path)
    repository_skills_root = normalize(os.path.join(repository_path, ".agents", "skills"))

    path = state_path(agents_path)
    previous_state = read_state(path, identity)
    previous_shared = previous_state.get("sharedSkills") if isinstance(previous_state, dict) else None
    previous_native = previous_state.get("claudeNativeSkills") if isinstance(previous_state, dict) else None
    previous_effort = previous_native.get("skillEffort") if isinstance(previous_native, dict) else None
    # Route effort projection defaults to enabled and persists in setup state, so an
    # unchanged rerun or the session sync keeps the last explicit choice.
    if effort_toggle != "unchanged":
        skill_effort = effort_toggle == "enable"
    elif previous_effort is not None:
        skill_effort = bool(previous_effort)
    else:
        skill_effort = True

    was_native_enabled = isinstance(previous_native, dict) and bool(previous_native.get("enabled"))
    state_roots: dict[str, str] = {}
    if previous_shared is not None:
        state_roots["PreviousSharedSkills"] = _surface_root(previous_shared, "shared skill")
    if was_native_enabled:
        state_roots["PreviousClaudeNativeSkills"] = _surface_root(previous_native, "Claude-native skill")
    for name, state_root in state_roots.items():
        _assert_safe_managed_root(state_root, repository_path)
        for active_name, active_root in managed_roots.items():
            if name == "PreviousSharedSkills" and active_name == "AgentsPath" and is_within(state_root, agents_path):
                continue
            if name == "PreviousClaudeNativeSkills" and active_name == "ClaudeHome" and is_within(state_root, claude_home):
                continue
            if overlaps(state_root, active_root):
                raise SetupError(
                    f"State-owned root '{name}' overlaps unrelated active managed root '{active_name}': "
                    f"'{state_root}' and '{active_root}'."
                )
    if len(state_roots) == 2:
        first, second = sorted(state_roots)
        if overlaps(state_roots[first], state_roots[second]):
            raise SetupError(f"State-owned roots '{first}' and '{second}' overlap.")

    warnings: list[str] = list(repository["warnings"])
    legacy_entries: list[SkillEntry] = []
    manifest_backup_reason = None
    installed_manifest = os.path.join(agents_path, INSTALLED_MANIFEST_FILE)
    found_manifest = find_entry(installed_manifest)
    if found_manifest is not None:
        if not is_regular_file(found_manifest):
            if not options.replace_existing_skills:
                raise SetupError(f"Installed manifest path is not a regular file: {installed_manifest}. {REPLACE_HINT}")
            manifest_backup_reason = "Untrusted installed manifest entry"
        else:
            try:
                legacy_entries = parse_manifest(found_manifest, repository_path)
            except SetupError as exc:
                if not options.replace_existing_skills:
                    raise SetupError(
                        f"Legacy installed manifest is invalid and will not be overwritten: {exc} {REPLACE_HINT}"
                    ) from None
                manifest_backup_reason = "Invalid legacy installed manifest"

    # Complete all deterministic conflict checks before changing any managed skill,
    # manifest, state, or backup.
    shared_root = normalize(os.path.join(agents_path, "skills"))
    shared_for_target = previous_shared
    if previous_shared is not None:
        previous_shared_root = _surface_root(previous_shared, "shared skill")
        if not same_path(previous_shared_root, shared_root):
            if overlaps(previous_shared_root, shared_root):
                raise SetupError(f"Previous and requested shared skill roots overlap: '{previous_shared_root}' and '{shared_root}'.")
            if find_entry(previous_shared_root) is not None:
                preflight_surface([], previous_shared_root, previous_shared, [], identity)
            shared_for_target = None
    preflight_surface(shared_entries, shared_root, shared_for_target, legacy_entries, identity, options.replace_existing_skills)

    requested_native_root = normalize(os.path.join(claude_home, "skills"))
    previous_native_root = _surface_root(previous_native, "Claude-native skill") if was_native_enabled else None
    disable_native = claude_selected and native_toggle == "disable"
    enable_native = claude_selected and (
        native_toggle == "enable" or (native_toggle == "unchanged" and was_native_enabled)
    )
    # The checkouts that receive repository-scoped skills persist like the toggles:
    # a given list replaces the recorded one (an empty list clears it).
    previous_repository = previous_state.get("claudeRepositorySkills") if isinstance(previous_state, dict) else None
    if options.claude_repository_checkouts is not None:
        repository_checkouts = repository_skills.checkout_list(list(options.claude_repository_checkouts))
    else:
        recorded_checkouts = previous_repository.get("checkouts") if isinstance(previous_repository, dict) else None
        repository_checkouts = repository_skills.checkout_list(recorded_checkouts or [])
    repository_surfaces: list[repository_skills.Surface] = []
    native_entries: list[SkillEntry] = list(entries)
    target_native_root = None
    native_for_target = None
    if disable_native:
        if was_native_enabled and find_entry(previous_native_root) is not None:
            preflight_surface([], previous_native_root, previous_native, [], identity)
        if (not was_native_enabled or not same_path(previous_native_root, requested_native_root)) and find_entry(
            requested_native_root
        ) is not None:
            preflight_surface([], requested_native_root, None, [], identity)
    elif was_native_enabled or enable_native:
        target_native_root = previous_native_root if was_native_enabled and not claude_selected else requested_native_root
        native_for_target = previous_native if was_native_enabled else None
        if was_native_enabled and not same_path(previous_native_root, target_native_root):
            if overlaps(previous_native_root, target_native_root):
                raise SetupError(
                    f"Previous and requested Claude-native skill roots overlap: '{previous_native_root}' and '{target_native_root}'."
                )
            if find_entry(previous_native_root) is not None:
                preflight_surface([], previous_native_root, previous_native, [], identity)
            native_for_target = None
        # Projection errors surface here, before any managed surface changes.
        native_entries = claude_native_entries(entries, repository_path, skill_effort)
        checkouts = repository_skills.resolve_checkouts(
            repository_checkouts,
            repository_path,
            managed_roots,
            repository_skills.scoped_repositories(entries),
            warnings,
        )
        native_entries, repository_surfaces = repository_skills.place_entries(
            native_entries, checkouts, identity, warnings, global_scopes
        )
        warnings += repository_skills.hidden_skill_warnings(checkouts, repository_path)
        repository_skills.preflight_surfaces(repository_surfaces, previous_repository, identity)
        preflight_surface(
            native_entries, target_native_root, native_for_target, [], identity, options.replace_existing_skills
        )

    for client in instruction_clients:
        install_instruction(
            client_definition(client, repository_path, agents_path, codex_home, claude_home, copilot_home, antigravity_home),
            preflight_only=True,
        )
        if client == "Antigravity":
            install_antigravity_skills_config(antigravity_home, agents_path, preflight_only=True)

    # The session hook follows the native-skill pattern: an explicit enable or
    # disable needs Claude selected, and an enabled hook is kept current by every
    # later run.
    previous_session = previous_state.get("claudeSessionSync") if isinstance(previous_state, dict) else None
    was_session_enabled = isinstance(previous_session, dict) and bool(previous_session.get("enabled"))
    previous_session_settings = str(previous_session.get("settingsPath") or "") if was_session_enabled else ""
    if was_session_enabled and not claude_selected and previous_session_settings.strip():
        session_settings = normalize(previous_session_settings)
    else:
        session_settings = normalize(os.path.join(claude_home, "settings.json"))
    if claude_selected and session_toggle == "disable":
        session_action = "remove"
    elif (claude_selected and session_toggle == "enable") or was_session_enabled:
        session_action = "install"
    else:
        session_action = None
    session_arguments = hook_arguments(options.repository_url, options.branch, agents_path, os.path.dirname(session_settings))
    session_definition = None
    previous_session_definition = None
    if session_action is not None:
        session_definition = python_hook_definition(repository_path, session_settings, session_arguments)
        if (
            was_session_enabled
            and previous_session_settings.strip()
            and fold(normalize(previous_session_settings)) != fold(session_settings)
        ):
            previous_session_definition = python_hook_definition(repository_path, normalize(previous_session_settings))
        hook_action(repository_path, session_definition, "check")
        if previous_session_definition is not None:
            hook_action(repository_path, previous_session_definition, "check")

    # Native config fragments follow the same pattern; their read-only check runs
    # before any managed surface changes.
    settings_plan = native_config_plan(
        "Claude",
        previous_state.get("claudeSettingsSync") if isinstance(previous_state, dict) else None,
        settings_toggle,
        claude_selected,
        normalize(os.path.join(claude_home, "settings.json")),
        repository_path,
        agents_path,
    )
    config_plan = native_config_plan(
        "Codex",
        previous_state.get("codexConfigSync") if isinstance(previous_state, dict) else None,
        config_toggle,
        "Codex" in clients,
        normalize(os.path.join(codex_home, "config.toml")),
        repository_path,
        agents_path,
    )
    assert_plan(repository_path, settings_plan)
    assert_plan(repository_path, config_plan)
    # Scheduled task definitions are checked with the other inputs; only Claude
    # reads them, from the Agent Context checkout and the recorded checkouts.
    agent_plan = claude_agents.plan(repository_path, claude_home) if claude_selected else []
    task_sources: list[scheduled_tasks.TaskSource] = []
    if claude_selected:
        task_sources = scheduled_tasks.sources_for(repository_path, repository_checkouts, warnings)
        task_preflight = scheduled_tasks.preflight(task_sources, claude_home, agents_path)
        if task_preflight["errors"]:
            raise SetupError("Scheduled task definitions are invalid:\n - " + "\n - ".join(task_preflight["errors"]))

    if manifest_backup_reason is not None:
        backup = move_to_backup(found_manifest)
        warnings.append(f"{manifest_backup_reason} was backed up to '{backup}'.")
    os.makedirs(agents_path, exist_ok=True)

    if previous_shared is not None and shared_for_target is None:
        previous_shared_root = _surface_root(previous_shared, "shared skill")
        if find_entry(previous_shared_root) is not None:
            _, cleanup_warnings = install_surface([], previous_shared_root, previous_shared, [], identity, repository_skills_root)
            warnings += cleanup_warnings
    shared_surface, shared_warnings = install_surface(
        shared_entries,
        shared_root,
        shared_for_target,
        legacy_entries,
        identity,
        repository_skills_root,
        options.replace_existing_skills,
    )
    warnings += shared_warnings

    if disable_native:
        if was_native_enabled and find_entry(previous_native_root) is not None:
            _, disable_warnings = install_surface([], previous_native_root, previous_native, [], identity, repository_skills_root)
            warnings += disable_warnings
        if (not was_native_enabled or not same_path(previous_native_root, requested_native_root)) and find_entry(
            requested_native_root
        ) is not None:
            _, disable_warnings = install_surface([], requested_native_root, None, [], identity, repository_skills_root)
            warnings += disable_warnings
        native_state = {"enabled": False, "root": requested_native_root, "mode": None, "entries": [], "skillEffort": skill_effort}
    elif target_native_root is not None:
        if was_native_enabled and native_for_target is None and find_entry(previous_native_root) is not None:
            _, cleanup_warnings = install_surface([], previous_native_root, previous_native, [], identity, repository_skills_root)
            warnings += cleanup_warnings
        _assert_safe_managed_root(target_native_root, repository_path)
        native_surface, native_warnings = install_surface(
            native_entries,
            target_native_root,
            native_for_target,
            [],
            identity,
            repository_skills_root,
            options.replace_existing_skills,
        )
        warnings += native_warnings
        native_state = {
            "enabled": True,
            "root": native_surface["root"],
            "mode": native_surface["mode"],
            "entries": native_surface["entries"],
            "skillEffort": skill_effort,
        }
    else:
        native_state = {"enabled": False, "root": requested_native_root, "mode": None, "entries": [], "skillEffort": skill_effort}
    # Repository surfaces exist only while Claude-native discovery is enabled;
    # otherwise the recorded ones are cleaned up.
    repository_state = {
        "checkouts": repository_checkouts,
        "surfaces": repository_skills.install_surfaces(
            repository_surfaces, previous_repository, identity, repository_skills_root, warnings
        ),
    }
    if options.claude_repository_checkouts is not None and repository_checkouts and not native_state["enabled"]:
        warnings.append(
            "Claude repository checkouts were recorded, but they receive skills only while -ClaudeNativeSkills is enabled."
        )

    adapters = adapter_map(previous_state)
    for client in instruction_clients:
        adapters[client] = install_instruction(
            client_definition(client, repository_path, agents_path, codex_home, claude_home, copilot_home, antigravity_home)
        )
        if client == "Antigravity":
            install_antigravity_skills_config(antigravity_home, agents_path)

    session_state = session_sync_default(session_settings)
    if previous_session_definition is not None:
        previous_hook = hook_action(repository_path, previous_session_definition, "remove")
        if str(previous_hook.get("backup") or "").strip():
            warnings.append(f"Previous Claude settings were backed up to '{previous_hook['backup']}'.")
    if session_action is not None:
        hook = hook_action(repository_path, session_definition, session_action)
        if str(hook.get("backup") or "").strip():
            warnings.append(f"Claude settings were backed up to '{hook['backup']}'.")
        if session_action == "install":
            session_state = {
                "enabled": True,
                "settingsPath": session_settings,
                "scriptPath": session_definition.script_path,
                "interpreterPath": session_definition.interpreter_path,
                "hookArguments": list(session_arguments),
            }

    settings_state = apply_plan(repository_path, settings_plan, warnings)
    config_state = apply_plan(repository_path, config_plan, warnings)
    if claude_selected:
        claude_agents.install(agent_plan)
        task_result = scheduled_tasks.install(task_sources, repository_path, claude_home, agents_path)
        if task_result["errors"]:
            raise SetupError("Scheduled task installation failed:\n - " + "\n - ".join(task_result["errors"]))
        warnings += task_result["warnings"]
        warnings += next_playwright.install(repository_path, agents_path,
                                            run_npm=not options.skip_next_playwright_install)["warnings"]

    state = build_state(
        identity,
        repository_path,
        options.branch,
        str(repository["head"]),
        manifest_hash,
        len(shared_entries),
        shared_surface,
        native_state,
        repository_state,
        session_state,
        settings_state,
        config_state,
        adapter_records(adapters),
    )
    write_state(path, state)
    with open(manifest_path, "rb") as handle:
        write_bytes_atomic(installed_manifest, handle.read())

    validation = validate_setup(
        repository_path,
        agents_path,
        claude_home,
        allow_unrelated_local_changes=options.allow_unrelated_local_changes,
        protected=protected,
        additional_warnings=warnings,
        codex_home=codex_home,
        copilot_home=copilot_home,
        antigravity_home=antigravity_home,
        clients=instruction_clients,
        native_clients=clients,
    )
    if validation["status"] != "passed":
        raise SetupError("Setup verification failed:\n - " + "\n - ".join(validation["errors"]))
    return validation
