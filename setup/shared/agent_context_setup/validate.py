"""Read-only validation of an Agent Context installation.

The result has the JSON shape documented under "Verification" in
`setup/README.md`. It checks the checkout, the setup state, the installed
manifest, both skill surfaces, the recorded Claude session hook and native config
fragments, and the client instruction blocks: those of `clients` when given,
else those the state records, and, when Claude is among them, the installed
scheduled tasks (`claudeScheduledTasks`, null otherwise). An unset required user environment variable is a
warning, never an error, and so is a Claude settings sync that is off while the
repository has a Claude settings fragment.
"""

from __future__ import annotations

import os
import re
import shutil

from . import claude_agents, next_playwright, repository_skills, scheduled_tasks
from .adapters import (
    CLIENT_ORDER,
    adapter_map,
    check_antigravity_skills_config,
    check_instruction,
    client_definition,
)
from .claude_hook import check_hook
from .manifest import claude_native_entries, parse_manifest, sha256_file, tree_digest
from .native_config import STATE_KEYS, native_config_action, native_config_definition
from .paths import IS_WINDOWS, SetupError, default_paths, normalize, read_json_file, same_name, same_path
from .repository import (
    CONFIG_FRAGMENTS,
    INSTRUCTION_FRAGMENTS,
    fsmonitor_warning,
    git,
    git_result,
    push_gate_state,
    protected_pathspecs,
    remote_identity,
    repository_clean,
    repository_head,
)
from .required_env import missing_warning
from .state import INSTALLED_MANIFEST_FILE, read_state, state_path
from .surfaces import extra_managed_entries, surface_entry_error


def _unique_sorted(values: list[str]) -> list[str]:
    seen: dict[str, str] = {}
    for value in values:
        if value and value.strip():
            seen.setdefault(value.casefold(), value)
    return sorted(seen.values(), key=lambda value: (value.casefold(), value))


MAIN_SIGNING_IDENTITIES = tuple(f"{host}/{name}" for host in ("github.com", "ssh.github.com") for name in ("wbld4a/agent-context", "wbl-org/agent-context"))


def main_signing_warning(repository_path: str) -> str | None:
    """Name what a signed push to `main` of Agent Context still lacks; ``None`` when it is all set.

    The pre-push gate refuses a main push without one local `agentcontext.allowedSignersFile` and an SSH
    signature on the pushed head, so a delivery would otherwise learn it only after its review. Like the gate,
    this reads the signers setting from the checkout's own configuration only.
    """
    values = {}
    for key in ("agentcontext.allowedSignersFile", "gpg.format", "user.signingkey", "commit.gpgsign"):
        scope = ["--local"] if key.startswith("agentcontext.") else ["--type=bool"] if key == "commit.gpgsign" else []
        try:
            code, output = git_result(["-C", repository_path, "config", *scope, "--get-all", key], repository_path)
        except SetupError:
            return None
        if code not in (0, 1):
            return None
        values[key] = [line.strip() for line in output if line.strip()] if code == 0 else []
    signers = [os.path.expanduser(value) for value in values["agentcontext.allowedSignersFile"]]
    missing = []
    if not (len(signers) == 1 and os.path.isabs(signers[0]) and os.path.isfile(signers[0])):
        missing.append("one agentcontext.allowedSignersFile naming an existing file by its absolute path")
    values = {key: found[-1] if found else "" for key, found in values.items()}
    if not (values["gpg.format"] == "ssh" and values["user.signingkey"] and values["commit.gpgsign"] == "true"):
        missing.append("SSH commit signing (gpg.format ssh, user.signingkey, commit.gpgsign true)")
    if not missing:
        return None
    return (
        "The Agent Context pre-push gate refuses direct pushes to main until these are set: "
        + ", ".join(missing)
        + ". Create the signing trust anchor as 'Signing main pushes' in setup/README.md describes; "
        "until then push the task branch and report a blocker."
    )


def claude_agent_team_warnings(
    fragment_path: str,
    msys2_root: str | None = None,
    claude_cli: str | None = None,
    windows_host: bool = IS_WINDOWS,
) -> list[str]:
    """What the PowerShell setup's Get-ClaudeAgentTeamWarnings warns: agent teams enabled on Windows without tmux or the CLI.

    Teammates open in split panes only when the Claude Code CLI runs inside MSYS2 tmux; a missing
    piece is only a warning, since teammates still run in-process.
    """
    if not windows_host or not os.path.isfile(fragment_path):
        return []
    fragment = read_json_file(fragment_path)
    environment = fragment.get("env") if isinstance(fragment, dict) else None
    if not isinstance(environment, dict) or str(environment.get("CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS", "")) != "1":
        return []
    root = msys2_root or os.environ.get("MSYS2_ROOT") or "C:\\msys64"
    if claude_cli is None:
        claude_cli = shutil.which("claude") or os.path.join(os.path.expanduser("~"), ".local", "bin", "claude.exe")
    installer = "setup\\claude-local\\install-agent-teams-prereqs.ps1"
    warnings = []
    if not os.path.isfile(os.path.join(root, "usr", "bin", "tmux.exe")):
        warnings.append(
            f"Claude agent teams are enabled, but MSYS2 tmux is missing under '{root}', so teammates run in-process "
            f"instead of in split panes; run {installer}."
        )
    if not claude_cli.strip() or not os.path.isfile(claude_cli):
        warnings.append(
            "Claude agent teams are enabled, but the Claude Code CLI is not installed, so no terminal session can open "
            f"teammate panes; run {installer} (it prints the SHA-256 of the official installer, which you pass back as "
            "-ClaudeInstallerSha256 after reading the script)."
        )
    return warnings


def _enabled(state: object, key: str) -> bool:
    entry = state.get(key) if isinstance(state, dict) else None
    return isinstance(entry, dict) and bool(entry.get("enabled"))


def validate_setup(
    repository_path: str,
    agents_path: str,
    claude_home: str,
    allow_unrelated_local_changes: bool = False,
    protected: list[str] | None = None,
    additional_warnings: list[str] | None = None,
    codex_home: str | None = None,
    copilot_home: str | None = None,
    antigravity_home: str | None = None,
    clients: list[str] | None = None,
    native_clients: list[str] | None = None,
) -> dict[str, object]:
    """Validate the installation without changing anything; `clients=None` takes them from the state.

    The native config of a client outside `native_clients` (default: `clients`) is
    only a warning; without either selection every enabled fragment must match.
    """
    if allow_unrelated_local_changes and not protected:
        protected = protected_pathspecs(list(INSTRUCTION_FRAGMENTS), list(CONFIG_FRAGMENTS))
    repository_path = normalize(repository_path)
    agents_path = normalize(agents_path)
    claude_home = normalize(claude_home)
    codex_home = normalize(codex_home or default_paths()["codex"])
    copilot_home = normalize(copilot_home or default_paths()["copilot"])
    antigravity_home = normalize(antigravity_home or default_paths()["antigravity"])
    errors: list[str] = []
    warnings = [warning for warning in (additional_warnings or []) if warning and warning.strip()]

    head = None
    clean = False
    identity = None
    manifest_hash = None
    entries = []
    shared_entries = []
    global_scopes: set[str] = set()
    try:
        origin = git(["-C", repository_path, "remote", "get-url", "origin"], repository_path)
        identity = remote_identity(origin[0].strip() if origin else "")
        head = repository_head(repository_path)
        clean = repository_clean(repository_path)
        if allow_unrelated_local_changes:
            if not repository_clean(repository_path, protected or []):
                errors.append(f"Protected Agent Context installation inputs have local changes: {repository_path}")
        elif not clean:
            errors.append(f"Repository working tree is not clean: {repository_path}")
        manifest_path = os.path.join(repository_path, ".agents", "manifest.yaml")
        manifest_hash = sha256_file(manifest_path)
        entries = parse_manifest(manifest_path, repository_path, require_sources=True)
        for entry in entries:
            entry.tree_sha256, _ = tree_digest(entry.source_path)
        global_scopes = repository_skills.global_skill_scopes(repository_path)
        shared_entries = repository_skills.shared_entries(entries, global_scopes)
    except (SetupError, OSError) as exc:
        errors.append(str(exc))

    state = None
    path = state_path(agents_path)
    try:
        state = read_state(path, identity)
        if state is None:
            errors.append(f"Setup state is missing: {path}")
        else:
            if identity is not None and not same_name(str(state.get("repositoryIdentity") or ""), identity):
                errors.append("Setup state repository identity does not match the current checkout origin.")
            if not same_path(str(state.get("repositoryPath") or repository_path), repository_path):
                errors.append("Setup state repository path does not match the current checkout path.")
            if head is not None and str(state.get("head") or "") != head:
                errors.append("Setup state repository commit does not match the current checkout.")
            if manifest_hash is not None and str(state.get("manifestSha256") or "") != manifest_hash:
                errors.append("Setup state manifest digest does not match the current repository manifest.")
    except SetupError as exc:
        errors.append(str(exc))

    repository_skills_root = os.path.join(repository_path, ".agents", "skills")
    shared_root = os.path.join(agents_path, "skills")
    installed_count = 0
    if entries:
        shared_skills = state.get("sharedSkills") if isinstance(state, dict) else None
        junction_mode = isinstance(shared_skills, dict) and shared_skills.get("mode") == "Junction"
        for entry in shared_entries:
            entry_error = surface_entry_error(entry, shared_root, identity or "", junction_mode)
            if entry_error is None:
                installed_count += 1
            else:
                errors.append(entry_error)
        installed_manifest = os.path.join(agents_path, INSTALLED_MANIFEST_FILE)
        if not os.path.isfile(installed_manifest):
            errors.append(f"Installed manifest is missing: {installed_manifest}")
        elif sha256_file(installed_manifest) != manifest_hash:
            errors.append("Installed manifest does not match the current repository manifest.")
        for extra in extra_managed_entries(shared_root, shared_entries, identity or "", repository_skills_root):
            errors.append(f"Obsolete installer-managed shared skill remains installed: {extra}")

    claude_native_count = 0
    repository_surface_results: list[dict[str, object]] = []
    claude_skill_effort = False
    claude_native_root = os.path.join(claude_home, "skills")
    claude_native = state.get("claudeNativeSkills") if isinstance(state, dict) else None
    if isinstance(claude_native, dict) and claude_native.get("enabled"):
        native_root = str(claude_native.get("root") or "")
        if not native_root.strip():
            errors.append("Claude native skill state has no root path.")
        else:
            claude_native_root = normalize(native_root)
            claude_skill_effort = bool(claude_native.get("skillEffort"))
            native_entries = list(entries)
            repository_surfaces: list[repository_skills.Surface] = []
            try:
                native_entries = claude_native_entries(entries, repository_path, claude_skill_effort)
                recorded = state.get("claudeRepositorySkills") if isinstance(state, dict) else None
                checkouts = repository_skills.resolve_checkouts(
                    repository_skills.checkout_list(recorded.get("checkouts") if isinstance(recorded, dict) else []),
                    repository_path,
                    {"AgentsPath": agents_path, "ClaudeHome": claude_home},
                    repository_skills.scoped_repositories(entries),
                    warnings,
                )
                native_entries, repository_surfaces = repository_skills.place_entries(
                    native_entries, checkouts, identity or "", warnings, global_scopes
                )
                warnings += repository_skills.hidden_skill_warnings(checkouts, repository_path)
                if "Codex" in adapter_map(state):
                    shared_state = state.get("sharedSkills")
                    shared_mode = str(shared_state.get("mode") or "") if isinstance(shared_state, dict) else ""
                    warnings += repository_skills.shared_mirror_warnings(shared_entries, checkouts, shared_mode)
            except (SetupError, OSError) as exc:
                errors.append(f"Claude native discovery: {exc}")
            for surface in repository_surfaces:
                if not surface.entries:
                    continue
                checkout = surface.checkout
                surface_count = 0
                for entry in surface.entries:
                    entry_error = surface_entry_error(entry, checkout.root, identity or "")
                    if entry_error is None:
                        surface_count += 1
                    else:
                        errors.append(f"Claude repository skills in '{checkout.path}': {entry_error}")
                for extra in extra_managed_entries(checkout.root, surface.entries, identity or "", repository_skills_root):
                    errors.append(
                        f"Obsolete installer-managed Claude repository skill remains installed in '{checkout.path}': {extra}"
                    )
                for name in repository_skills.missing_exclude_names(checkout.exclude_path, [entry.name for entry in surface.entries]):
                    errors.append(f"Claude repository skill '{name}' is not excluded from Git in '{checkout.exclude_path}'.")
                repository_surface_results.append(
                    {
                        "id": "claude-repository",
                        "root": checkout.root,
                        "checkoutPath": checkout.path,
                        "repositoryName": checkout.repository_name,
                        "installedSkillCount": surface_count,
                    }
                )
            native_junction_mode = isinstance(claude_native, dict) and claude_native.get("mode") == "Junction"
            for entry in native_entries:
                entry_error = surface_entry_error(entry, claude_native_root, identity or "", native_junction_mode)
                if entry_error is None:
                    claude_native_count += 1
                else:
                    errors.append(f"Claude native discovery: {entry_error}")
            for extra in extra_managed_entries(claude_native_root, native_entries, identity or "", repository_skills_root):
                errors.append(f"Obsolete installer-managed Claude native skill remains installed: {extra}")
    elif isinstance(claude_native, dict):
        disabled_root = str(claude_native.get("root") or claude_native_root)
        if disabled_root.strip():
            claude_native_root = normalize(disabled_root)
            for extra in extra_managed_entries(claude_native_root, [], identity or "", repository_skills_root):
                errors.append(f"Disabled Claude native discovery still contains an installer-managed skill: {extra}")

    push_gate = "unknown"
    try:
        gate = push_gate_state(repository_path)
        push_gate = gate["status"]
        if push_gate == "overridden":
            warnings.append(f"core.hooksPath is '{gate['current']}', so the Agent Context pre-push approval gate is not active.")
        elif push_gate == "unset":
            warnings.append("The Agent Context pre-push approval gate is not enabled; rerun setup to set core.hooksPath.")
    except SetupError as exc:
        warnings.append(f"The pre-push approval gate state could not be read: {exc}")

    monitor_warning = fsmonitor_warning()
    if monitor_warning is not None:
        warnings.append(monitor_warning)

    required_warning = missing_warning(repository_path)
    if required_warning is not None:
        warnings.append(required_warning)

    if identity in MAIN_SIGNING_IDENTITIES and (
        not identity.startswith("ssh.github.com/")
        or re.match(r"ssh://(?:git@)?ssh\.github\.com:443/", origin[0].strip(), re.IGNORECASE | re.ASCII)
    ):
        signing_warning = main_signing_warning(repository_path)
        if signing_warning is not None:
            warnings.append(signing_warning)

    session_sync = _enabled(state, "claudeSessionSync")
    if session_sync:
        try:
            code, output = git_result(["-C", repository_path, "config", "--get", "agentcontext.allowedSignersFile"], repository_path)
            if code not in (0, 1):
                warnings.append("The Agent Context allowed-signers configuration could not be read.")
            elif code == 1 or not any(line.strip() for line in output):
                warnings.append("Claude session sync is enabled without agentcontext.allowedSignersFile; fetched commits can execute without signature verification. Configure an external SSH allowed-signers file (see setup/README.md).")
        except SetupError as exc:
            warnings.append(f"The Agent Context allowed-signers configuration could not be read: {exc}")
        hook_error = check_hook(repository_path, state["claudeSessionSync"], claude_home)
        if hook_error is not None:
            errors.append(hook_error)

    native_scope = {client.casefold() for client in (native_clients if native_clients is not None else clients or [])}
    native_enabled: dict[str, bool] = {}
    for client in ("Claude", "Codex"):
        native_entry = state.get(STATE_KEYS[client]) if isinstance(state, dict) else None
        native_enabled[client] = _enabled(state, STATE_KEYS[client])
        if not native_enabled[client]:
            continue
        problem = None
        try:
            recorded_target = str(native_entry.get("targetPath") or "")
            if not recorded_target.strip():
                raise SetupError(f"{client} native config ownership state has no target path.")
            definition = native_config_definition(client, repository_path, agents_path, normalize(recorded_target))
            native_status = native_config_action(repository_path, definition, "check", native_entry.get("owned"))
            status_text = str(native_status.get("status") or "unknown")
            if status_text != "present":
                extras = native_status.get("profiles") or []
                named = [] if native_status.get("extraProfilesOnly") else [definition.target_path]
                joined = "', '".join(named + [profile["settings"] for profile in extras])
                problem = f"{definition.label} is {status_text} in '{joined}'."
                problem += "".join(f" {profile['error']}" for profile in extras if profile.get("error"))
        except (SetupError, OSError) as exc:
            problem = str(exc)
        if problem is None:
            continue
        if native_scope and client.casefold() not in native_scope:
            warnings.append(f"{problem} Rerun setup for {client}.")
        else:
            errors.append(problem)

    if clients is not None:
        requested = {client.casefold() for client in clients}
        clients_to_validate = [client for client in CLIENT_ORDER if client.casefold() in requested]
    elif state is not None:
        recorded = adapter_map(state)
        clients_to_validate = [client for client in CLIENT_ORDER if client in recorded]
    else:
        clients_to_validate = []
    for client in clients_to_validate:
        try:
            definition = client_definition(
                client, repository_path, agents_path, codex_home, claude_home, copilot_home, antigravity_home
            )
            instruction_error = check_instruction(definition)
            if instruction_error is not None:
                errors.append(instruction_error)
            if client == "Antigravity":
                skills_error = check_antigravity_skills_config(antigravity_home, agents_path)
                if skills_error is not None:
                    errors.append(skills_error)
            if client == "Codex":
                override = os.path.join(codex_home, "AGENTS.override.md")
                if os.path.isfile(override):
                    warnings.append(f"Codex override takes precedence over the managed AGENTS.md bootstrap: {override}")
            # Without the fragment, its skillOverrides do not apply and the skill
            # listing outgrows its budget; an explicit disable is warned about too.
            if client == "Claude" and not native_enabled["Claude"]:
                settings = native_config_definition("Claude", repository_path, agents_path, os.path.join(claude_home, "settings.json"))
                if os.path.isfile(settings.fragment_path):
                    warnings.append(
                        "Claude settings sync is off, so the repository's Claude settings fragment "
                        "(setup/claude-local/settings.fragment.json) is not applied; rerun setup with -ClaudeSettingsSync Enable."
                    )
            if client == "Claude" and native_enabled["Claude"]:
                settings = native_config_definition("Claude", repository_path, agents_path, os.path.join(claude_home, "settings.json"))
                warnings += claude_agent_team_warnings(settings.fragment_path)
        except (SetupError, OSError) as exc:
            errors.append(str(exc))

    if "Claude" in clients_to_validate or "claude" in native_scope:
        try:
            if not claude_agents.current(repository_path, claude_home):
                errors.append("Claude managed agents are missing or stale; rerun setup for Claude.")
        except (SetupError, OSError) as exc:
            errors.append(str(exc))

    scheduled = None
    if "Claude" in clients_to_validate:
        recorded = state.get("claudeRepositorySkills") if isinstance(state, dict) else None
        checkouts = repository_skills.checkout_list(recorded.get("checkouts") if isinstance(recorded, dict) else [])
        try:
            sources = scheduled_tasks.sources_for(repository_path, checkouts, warnings)
            task_status = scheduled_tasks.check(sources, repository_path, claude_home, agents_path)
            errors += task_status["errors"]
            warnings += task_status["warnings"]
            scheduled = {
                "taskCount": task_status["taskCount"],
                "pending": [str(item.get("taskId")) for item in task_status["pending"]],
            }
        except (SetupError, OSError) as exc:
            errors.append(str(exc))
        warnings += next_playwright.check(repository_path, agents_path)["warnings"]

    unique_errors = _unique_sorted(errors)
    status = "passed" if not unique_errors and entries and installed_count == len(shared_entries) else "failed"
    return {
        "schemaVersion": 1,
        "status": status,
        "repositoryIdentity": identity,
        "repositoryPath": repository_path,
        "head": head,
        "workingTreeClean": clean,
        "manifestSha256": manifest_hash,
        "manifestSkillCount": len(shared_entries),
        "installedSkillCount": installed_count,
        "claudeSessionSyncEnabled": session_sync,
        "claudeSettingsSyncEnabled": native_enabled["Claude"],
        "codexConfigSyncEnabled": native_enabled["Codex"],
        "claudeSkillEffortEnabled": claude_skill_effort,
        "claudeScheduledTasks": scheduled,
        "pushApprovalGate": push_gate,
        "clients": clients_to_validate,
        "surfaces": [
            {"id": "shared", "root": shared_root, "installedSkillCount": installed_count},
            {"id": "claude-native", "root": claude_native_root, "installedSkillCount": claude_native_count},
            *repository_surface_results,
        ],
        "errors": unique_errors,
        "warnings": _unique_sorted(warnings),
    }
