#!/usr/bin/env python3
"""Claude-only helpers for the Agent Context skill sync.

`settings-hook` installs, checks, or removes the managed SessionStart hook in the
native Claude settings file without disturbing unrelated settings. A `.ps1` script
runs through Windows PowerShell; any other script runs as `<interpreter> <script>
sync`, the form of the Python setup CLI. Either installer replaces the other's
entry.
`settings-fragment` merges the versioned portable settings fragment into the same
file leaf by leaf: the repository wins for every managed leaf, ownership is passed
in as `--owned=<pointer>=<sha256>` and returned so the installer can persist it,
and only leaves that still equal the recorded value are ever removed.
`claude-ai-report` compares the claude.ai-synced skill copies cached by the
Claude desktop app with the repository mirror and packages upload-ready archives
for every outdated copy that is present and turned on. Manifest skills that are
absent from claude.ai or turned off there are only reported: the Claude-native
bridge already provides them, and a claude.ai duplicate would enlarge the skill
listing of every session.
`skills-upload` keeps one installable `<skill-name>.zip` of each selected skill,
built by skill-updater's `package_skills.py`, in the checkout's ignored
`.agents/skills-upload` folder for import into ChatGPT. Archives that still match
their skill are kept, and archives of skills the manifest no longer declares are
deleted. Packaging stops after 90 seconds unless `--timeout` sets another limit
(`0` for none), and `--fail-on-error` exits 1 when the status is `failed` or
`unavailable`, for manual runs. The session sync never waits for it: it starts
the command detached with `--result-file`, which also writes the summary to that
file for the next sync to report, and ends `running` without packaging while
another such run holds the lock beside that file. `--head` records in that
summary the commit the sync packages.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import stat
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType

# The helper runs from the checkout at every session start; bytecode caches would
# leave untracked files beside it.
sys.dont_write_bytecode = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from script_helpers import run_captured  # noqa: E402


HOOK_EVENT = "SessionStart"
HOOK_MATCHER = "startup|resume|compact"
HOOK_STATUS_MESSAGE = "Syncing Agent Context skills"
MANAGED_SCRIPT_SUFFIXES = (
    ("setup", "claude-local", "sync-claude-skills.ps1"),
    ("setup", "agent_context_setup.py"),
)
UPLOAD_INDEX_NAME = ".agent-context-upload-index.json"
# How long Claude waits for the SessionStart hook before it gives up on it.
HOOK_TIMEOUT_SECONDS = 90
# Default limit of a manual packaging run; the session sync passes its own.
SKILLS_UPLOAD_TIMEOUT_SECONDS = 90
PLACEHOLDER_PATTERN = re.compile(r"\{\{([A-Za-z][A-Za-z0-9]*)\}\}")
PLACEHOLDER_NAME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9]*")
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
ARCHIVE_NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
MISSING = object()
PLUGIN_RELATIVE_ROOT = Path("Claude") / "local-agent-mode-sessions" / "skills-plugin"


class SyncError(RuntimeError):
    """Raised when a Claude sync operation cannot be completed safely."""


# `_utc_stamp`, `_backup_path`, `_write_atomic`, `parse_placeholders` and `load_permission_profiles`
# are copies shared with `setup/codex-local/codex_config_sync.py`: the setup loads each of the two files alone, by
# path and content digest, so neither can import a common module. Change both copies together;
# `test_setup_helper_copies_stay_identical` in `scripts/tests/test_script_helpers.py` fails otherwise.
def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S%f")[:-3]


def _backup_path(path: Path) -> Path:
    """Mirror the setup module's `<file>.backup-<UTC timestamp>` convention."""
    base = Path(f"{path}.backup-{_utc_stamp()}")
    candidate = base
    index = 1
    while candidate.exists():
        candidate = Path(f"{base}-{index}")
        index += 1
    return candidate


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.tmp-", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _is_managed_script(value: object) -> bool:
    if not isinstance(value, str):
        return False
    parts = tuple(part.casefold() for part in value.replace("\\", "/").split("/") if part)
    return any(
        parts[-len(suffix):] == tuple(part.casefold() for part in suffix) for suffix in MANAGED_SCRIPT_SUFFIXES
    )


def _is_managed_hook(hook: object) -> bool:
    return isinstance(hook, dict) and any(_is_managed_script(arg) for arg in hook.get("args") or [])


def _without_managed_hooks(groups: list[object]) -> tuple[list[object], int]:
    """Drop managed hook entries while keeping user hooks that share their group."""
    kept: list[object] = []
    removed = 0
    for group in groups:
        hooks = group.get("hooks") if isinstance(group, dict) else None
        if not isinstance(hooks, list):
            kept.append(group)
            continue
        remaining = [hook for hook in hooks if not _is_managed_hook(hook)]
        removed += len(hooks) - len(remaining)
        if len(remaining) == len(hooks):
            kept.append(group)
        elif remaining:
            kept.append({**group, "hooks": remaining})
    return kept, removed


def _is_powershell_script(script: str) -> bool:
    return script.casefold().endswith(".ps1")


def default_interpreter(script: str) -> str:
    return "powershell.exe" if _is_powershell_script(script) else sys.executable


def desired_hook_group(interpreter: str, script: str, timeout: int, hook_args: list[str]) -> dict[str, object]:
    """Build the exec-form hook group; exec form avoids any shell quoting of the paths.

    `hook_args` carries the installation's own paths (agents root, Claude home,
    repository URL, branch) so the hook never falls back to profile defaults.
    """
    if _is_powershell_script(script):
        args = ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script, *hook_args]
    else:
        args = [script, "sync", *hook_args]
    return {
        "matcher": HOOK_MATCHER,
        "hooks": [
            {
                "type": "command",
                "command": interpreter,
                "args": args,
                "timeout": timeout,
                "statusMessage": HOOK_STATUS_MESSAGE,
            }
        ],
    }


class SettingsDocument:
    """A Claude settings file read with its encoding, newline, and indentation.

    Rewrites preserve data, key order, indent width, newline style, and BOM;
    inline arrays or objects are re-expanded by the JSON serializer.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.exists = path.exists()
        self.bom = False
        self.newline = "\n"
        self.indent: int | str = 2
        self.trailing_newline = True
        self.raw = b""
        self.data: dict[str, object] = {}
        if not self.exists:
            return
        if path.is_symlink() or not path.is_file():
            raise SyncError(f"Claude settings is not a regular file: {path}")
        self.raw = path.read_bytes()
        text_bytes = self.raw
        if text_bytes.startswith(b"\xef\xbb\xbf"):
            self.bom = True
            text_bytes = text_bytes[3:]
        try:
            text = text_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SyncError(f"Claude settings is not UTF-8 and will not be rewritten: {path}") from exc
        if not text.strip():
            return
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SyncError(f"Claude settings is invalid JSON and will not be rewritten: {path}") from exc
        if not isinstance(data, dict):
            raise SyncError(f"Claude settings must contain a JSON object: {path}")
        self.data = data
        self.newline = "\r\n" if "\r\n" in text else "\n"
        self.trailing_newline = text.endswith(("\n", "\r"))
        for line in text.splitlines():
            stripped = line.lstrip(" \t")
            if stripped.startswith('"') and len(stripped) < len(line):
                prefix = line[: len(line) - len(stripped)]
                self.indent = "\t" if prefix.startswith("\t") else len(prefix)
                break

    def session_start_groups(self) -> list[object]:
        hooks = self.data.get("hooks", {})
        if not isinstance(hooks, dict):
            raise SyncError(f"Claude settings 'hooks' must be an object: {self.path}")
        groups = hooks.get(HOOK_EVENT, [])
        if not isinstance(groups, list):
            raise SyncError(f"Claude settings 'hooks.{HOOK_EVENT}' must be an array: {self.path}")
        return groups

    def render(self, data: dict[str, object]) -> bytes:
        text = json.dumps(data, indent=self.indent, ensure_ascii=False)
        if self.newline != "\n":
            text = text.replace("\n", self.newline)
        if self.trailing_newline:
            text += self.newline
        encoded = text.encode("utf-8")
        return (b"\xef\xbb\xbf" + encoded) if self.bom else encoded

    def save(self, data: dict[str, object]) -> str | None:
        """Persist `data`, backing up the previous bytes; return the backup path when one was made."""
        rendered = self.render(data)
        if self.exists and rendered == self.raw:
            return None
        backup = None
        if self.exists:
            backup_path = _backup_path(self.path)
            shutil.copy2(self.path, backup_path)
            backup = os.fspath(backup_path)
        _write_atomic(self.path, rendered)
        return backup


def _with_session_start(data: dict[str, object], groups: list[object]) -> dict[str, object]:
    updated = dict(data)
    hooks = dict(updated.get("hooks", {}) or {})
    if groups:
        hooks[HOOK_EVENT] = groups
    else:
        hooks.pop(HOOK_EVENT, None)
    if hooks:
        updated["hooks"] = hooks
    else:
        updated.pop("hooks", None)
    return updated


def settings_hook(
    action: str,
    settings: Path,
    script: str,
    interpreter: str,
    timeout: int,
    hook_args: list[str],
) -> tuple[dict[str, object], int]:
    document = SettingsDocument(settings)
    groups = document.session_start_groups()
    kept, managed_count = _without_managed_hooks(groups)
    desired = desired_hook_group(interpreter, script, timeout, hook_args)
    present = managed_count == 1 and sum(_same_document(group, desired) for group in groups) == 1

    if action == "check":
        if present:
            return {"status": "present", "settings": os.fspath(settings)}, 0
        status = "absent" if managed_count == 0 else "different"
        return {"status": status, "settings": os.fspath(settings)}, 3

    if action == "install":
        if present:
            return {"status": "unchanged", "settings": os.fspath(settings), "backup": None}, 0
        backup = document.save(_with_session_start(document.data, kept + [desired]))
        return {"status": "installed", "settings": os.fspath(settings), "backup": backup}, 0

    if managed_count == 0:
        return {"status": "absent", "settings": os.fspath(settings), "backup": None}, 0
    backup = document.save(_with_session_start(document.data, kept))
    return {"status": "removed", "settings": os.fspath(settings), "backup": backup}, 0


def parse_placeholders(values: list[str]) -> dict[str, str]:
    """Parse repeated `name=value` arguments into the fragment placeholder map."""
    placeholders: dict[str, str] = {}
    for value in values:
        name, separator, resolved = value.partition("=")
        if not separator or not PLACEHOLDER_NAME_PATTERN.fullmatch(name):
            raise SyncError(f"--placeholder must look like name=value: {value}")
        placeholders[name] = resolved
    return placeholders


def parse_owned(values: list[str]) -> dict[str, str]:
    """Parse repeated `pointer=sha256` arguments (the ownership recorded by a previous install)."""
    owned: dict[str, str] = {}
    for value in values:
        pointer, separator, digest = value.rpartition("=")
        if not separator or not pointer.startswith("/") or not SHA256_PATTERN.fullmatch(digest):
            raise SyncError(f"--owned must look like <pointer>=<sha256>: {value}")
        owned[pointer] = digest
    return owned


def _resolve_placeholders(value: object, placeholders: dict[str, str]) -> object:
    if isinstance(value, str):

        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in placeholders:
                raise SyncError(f"Unknown placeholder '{{{{{name}}}}}' in the settings fragment.")
            return placeholders[name]

        return PLACEHOLDER_PATTERN.sub(replace, value)
    if isinstance(value, list):
        return [_resolve_placeholders(item, placeholders) for item in value]
    if isinstance(value, dict):
        return {key: _resolve_placeholders(item, placeholders) for key, item in value.items()}
    return value


def _leaf_paths(data: dict[str, object], prefix: tuple[str, ...] = ()) -> dict[tuple[str, ...], object]:
    """Flatten nested objects; scalars, arrays, empty objects and each marketplace entry are owned wholesale."""
    leaves: dict[tuple[str, ...], object] = {}
    for key, value in data.items():
        path = prefix + (key,)
        # A marketplace entry is one source (directory, github, git...): merging it key by key could
        # leave keys of another source type behind, which Claude Code rejects.
        marketplace_entry = len(path) == 2 and path[0] == "extraKnownMarketplaces"
        if isinstance(value, dict) and value and not marketplace_entry:
            leaves.update(_leaf_paths(value, path))
        else:
            leaves[path] = value
    return leaves


def _pointer(path: tuple[str, ...]) -> str:
    return "/" + "/".join(part.replace("~", "~0").replace("/", "~1") for part in path)


def _path_from_pointer(pointer: str) -> tuple[str, ...]:
    return tuple(part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/"))


def _value_digest(value: object) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _same_document(left: object, right: object) -> bool:
    """Compare JSON values by their canonical form so that 1, true, and 1.0 stay distinct."""
    return _value_digest(left) == _value_digest(right)


def load_permission_profiles(registry: Path) -> ModuleType:
    """Load `scripts/permission_profiles.py` from the checkout that holds the registry."""
    path = registry.resolve().parent.parent / "scripts" / "permission_profiles.py"
    spec = importlib.util.spec_from_file_location("agent_context_permission_profiles", path)
    if spec is None or spec.loader is None or not path.is_file():
        raise SyncError(f"Cannot load the permission profiles module: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def permission_overlay_leaves(registry: Path) -> tuple[str, dict[tuple[str, ...], object]]:
    """Return the active permission profile and the settings leaves it manages."""
    profiles = load_permission_profiles(registry)
    data = profiles.load_registry(registry)
    name = profiles.active_profile(data)
    return name, _leaf_paths(profiles.claude_settings_overlay(data, name))


def _merge_permission_overlay(
    leaves: dict[tuple[str, ...], object], registry: Path, path: Path
) -> dict[tuple[str, ...], object]:
    name, overlay = permission_overlay_leaves(registry)
    deny = ("permissions", "deny")
    merged_deny = None
    if isinstance(leaves.get(deny), list) and isinstance(overlay.get(deny), list):
        # The registry's never-authorized commands add to the fragment's own deny rules (the MCP servers).
        merged_deny = leaves[deny] + [rule for rule in overlay[deny] if rule not in leaves[deny]]
    for leaf in overlay:
        if leaf == deny and merged_deny is not None:
            continue
        for owned in leaves:
            shorter, longer = sorted((leaf, owned), key=len)
            if longer[: len(shorter)] == shorter:
                raise SyncError(
                    f"Permission profile '{name}' and the settings fragment both manage '{_pointer(shorter)}': {path}"
                )
    merged = {**leaves, **overlay}
    if merged_deny is not None:
        merged[deny] = merged_deny
    return merged


def load_settings_fragment(
    path: Path, placeholders: dict[str, str], permissions: Path | None = None
) -> dict[tuple[str, ...], object]:
    """Return the managed leaf paths of the fragment, plus the active permission profile's, resolved."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise SyncError(f"Cannot read the Claude settings fragment: {path}") from exc
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SyncError(f"Claude settings fragment is not valid UTF-8 JSON: {path}") from exc
    if not isinstance(data, dict):
        raise SyncError(f"Claude settings fragment must contain a JSON object: {path}")
    leaves = _leaf_paths(_resolve_placeholders(data, placeholders))  # type: ignore[arg-type]
    if permissions is not None:
        leaves = _merge_permission_overlay(leaves, permissions, path)
    for leaf in leaves:
        if leaf[0] == "hooks" and (len(leaf) == 1 or leaf[1] == HOOK_EVENT):
            raise SyncError(
                f"The settings fragment must not manage 'hooks.{HOOK_EVENT}'; -ClaudeSessionSync owns it: {path}"
            )
    return leaves


def _get_value(data: dict[str, object], path: tuple[str, ...]) -> object:
    current: object = data
    for part in path:
        if not isinstance(current, dict) or part not in current:
            return MISSING
        current = current[part]
    return current


def _set_value(data: dict[str, object], path: tuple[str, ...], value: object, settings: Path) -> None:
    current = data
    for depth, part in enumerate(path[:-1]):
        child = current.get(part, MISSING)
        if child is MISSING:
            child = {}
            current[part] = child
        elif not isinstance(child, dict):
            raise SyncError(
                f"Claude settings '{_pointer(path[: depth + 1])}' is not an object, so the fragment "
                f"cannot manage '{_pointer(path)}': {settings}"
            )
        current = child  # type: ignore[assignment]
    existing = current.get(path[-1], MISSING)
    if isinstance(existing, dict) and existing and not (isinstance(value, dict) and value):
        raise SyncError(
            f"Claude settings '{_pointer(path)}' is a non-empty object that the fragment would replace: {settings}"
        )
    current[path[-1]] = value


def _remove_value(data: dict[str, object], path: tuple[str, ...]) -> None:
    parents: list[dict[str, object]] = [data]
    for part in path[:-1]:
        parents.append(parents[-1][part])  # type: ignore[arg-type]
    del parents[-1][path[-1]]
    # Prune only the objects that this removal emptied.
    for depth in range(len(path) - 1, 0, -1):
        if parents[depth]:
            break
        del parents[depth - 1][path[depth - 1]]


def _apply_fragment(
    data: dict[str, object],
    desired: dict[tuple[str, ...], object],
    owned: dict[str, str],
    settings: Path,
) -> tuple[dict[str, object], list[str], list[str]]:
    """Return the settings with the fragment applied, the stale leaves removed, and those preserved."""
    updated = copy.deepcopy(data)
    desired_pointers = {_pointer(path) for path in desired}
    removed: list[str] = []
    preserved: list[str] = []
    for pointer, digest in owned.items():
        if pointer in desired_pointers:
            continue
        path = _path_from_pointer(pointer)
        current = _get_value(updated, path)
        if current is MISSING:
            continue
        if _value_digest(current) == digest:
            _remove_value(updated, path)
            removed.append(pointer)
        else:
            preserved.append(pointer)
    for path, value in desired.items():
        _set_value(updated, path, copy.deepcopy(value), settings)
    return updated, removed, preserved


def _remove_fragment(
    data: dict[str, object],
    desired: dict[tuple[str, ...], object],
    owned: dict[str, str],
) -> tuple[dict[str, object], list[str], list[str]]:
    updated = copy.deepcopy(data)
    accepted: dict[str, set[str]] = {}
    for path, value in desired.items():
        accepted.setdefault(_pointer(path), set()).add(_value_digest(value))
    for pointer, digest in owned.items():
        accepted.setdefault(pointer, set()).add(digest)
    removed: list[str] = []
    preserved: list[str] = []
    for pointer in sorted(accepted):
        path = _path_from_pointer(pointer)
        current = _get_value(updated, path)
        if current is MISSING:
            continue
        if _value_digest(current) in accepted[pointer]:
            _remove_value(updated, path)
            removed.append(pointer)
        else:
            preserved.append(pointer)
    return updated, removed, preserved


def _is_link(path: Path) -> bool:
    info = os.lstat(path)
    reparse = getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return stat.S_ISLNK(info.st_mode) or bool(reparse)


def _sibling_profiles(
    action: str, settings: Path, desired: dict[tuple[str, ...], object]
) -> tuple[list[dict[str, object]], bool]:
    """Apply the attribution leaves to the other Claude profiles (`~/.claude_*`) beside the default one."""
    home = settings.parent
    shared = {path: value for path, value in desired.items() if path[0] == "attribution"}
    if home.name != ".claude" or not shared or action == "remove":
        return [], False
    profiles: list[dict[str, object]] = []
    differs = False
    for sibling in sorted(home.parent.glob(".claude_*")):
        target = sibling / "settings.json"
        try:
            if not sibling.is_dir():
                continue
            linked = _is_link(sibling)
            document = SettingsDocument(target)
            updated, _, _ = _apply_fragment(document.data, shared, {}, target)
            if _same_document(updated, document.data):
                continue
            if linked:
                raise SyncError(f"Claude profile is a symbolic link or junction and is not written through: {sibling}")
            backup = None if action == "check" else document.save(updated)
        except (SyncError, OSError) as exc:
            # An unreadable extra profile must not block writing the default profile.
            print(f"Claude attribution not applied to {target}: {exc}", file=sys.stderr)
            profiles.append({"settings": os.fspath(target), "error": str(exc)})
            differs = differs or action == "check"
            continue
        differs = True
        profiles.append({"settings": os.fspath(target), "backup": backup})
    return profiles, differs


def settings_fragment(
    action: str,
    settings: Path,
    fragment: Path,
    placeholders: dict[str, str],
    owned: dict[str, str],
    permissions: Path | None = None,
) -> tuple[dict[str, object], int]:
    document = SettingsDocument(settings)
    desired = load_settings_fragment(fragment, placeholders, permissions)
    desired_digests = {_pointer(path): _value_digest(value) for path, value in desired.items()}
    base = {"settings": os.fspath(settings)}

    if action == "remove":
        updated, removed, preserved = _remove_fragment(document.data, desired, owned)
        if _same_document(updated, document.data):
            return {"status": "absent", **base, "backup": None, "removed": [], "preserved": preserved, "owned": {}}, 0
        backup = document.save(updated)
        return {"status": "removed", **base, "backup": backup, "removed": removed, "preserved": preserved, "owned": {}}, 0

    updated, removed, preserved = _apply_fragment(document.data, desired, owned, settings)
    profiles, profiles_differ = _sibling_profiles(action, settings, desired)
    if profiles:
        base["profiles"] = profiles
    if action == "check":
        if _same_document(updated, document.data):
            if profiles_differ:
                return {"status": "different", "extraProfilesOnly": True, **base}, 3
            return {"status": "present", **base}, 0
        applied = [path for path in desired if _get_value(document.data, path) is not MISSING]
        return {"status": "different" if applied else "absent", **base}, 3

    if _same_document(updated, document.data):
        return {"status": "installed" if profiles_differ else "unchanged", **base, "backup": None, "removed": [], "preserved": preserved, "owned": desired_digests}, 0
    backup = document.save(updated)
    return {"status": "installed", **base, "backup": backup, "removed": removed, "preserved": preserved, "owned": desired_digests}, 0


def _load_verifier(repository_root: Path) -> ModuleType:
    path = repository_root / "scripts" / "verify_skill_sync.py"
    spec = importlib.util.spec_from_file_location("agent_context_verify_skill_sync", path)
    if spec is None or spec.loader is None:
        raise SyncError(f"Cannot load the skill verifier: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _plugin_base_directories() -> list[Path]:
    bases: list[Path] = []
    if sys.platform == "darwin":
        bases.append(Path.home() / "Library" / "Application Support" / PLUGIN_RELATIVE_ROOT)
    appdata = os.environ.get("APPDATA")
    if appdata:
        bases.append(Path(appdata) / PLUGIN_RELATIVE_ROOT)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        # MSIX installs of the desktop app virtualize %APPDATA%\Claude under its package cache.
        bases.extend(
            package / "LocalCache" / "Roaming" / PLUGIN_RELATIVE_ROOT
            for package in sorted(Path(local, "Packages").glob("Claude_*"))
        )
    return bases


def discover_plugin_roots(explicit: list[Path]) -> list[Path]:
    """Return claude.ai skill-plugin roots, most recently synced first."""
    if explicit:
        candidates = explicit
    else:
        candidates = []
        for base in _plugin_base_directories():
            if base.is_dir():
                candidates.extend(manifest.parent for manifest in base.glob("*/*/manifest.json"))
    unique: dict[str, Path] = {}
    for candidate in candidates:
        if (candidate / "skills").is_dir():
            unique.setdefault(os.path.normcase(os.path.realpath(candidate)), candidate)

    def last_updated(root: Path) -> float:
        try:
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0.0
        value = manifest.get("lastUpdated") if isinstance(manifest, dict) else None
        return float(value) if isinstance(value, (int, float)) else 0.0

    return sorted(unique.values(), key=lambda root: (last_updated(root), root.stat().st_mtime), reverse=True)


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _package(repository_root: Path, packager: Path, skill_path: Path, destination: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="claude-ai-package-") as temporary:
        try:
            completed = run_captured(
                [sys.executable, os.fspath(packager), os.fspath(skill_path), temporary, "--repository", os.fspath(repository_root)],
                capture_output=True,
                text=True,
                cwd=repository_root,
                check=False,
                timeout=120,
            )
        except subprocess.TimeoutExpired as exc:
            raise SyncError(f"packaging {skill_path.name} timed out after {exc.timeout} seconds") from exc
        archive = Path(temporary) / "skill.zip"
        if completed.returncode != 0 or not archive.is_file():
            detail = (completed.stderr or completed.stdout).strip().splitlines()
            raise SyncError(detail[-1] if detail else f"packaging exited with {completed.returncode}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(destination, archive.read_bytes())


def claude_ai_report(repository_root: Path, output_dir: Path, plugin_roots: list[Path], package: bool) -> dict[str, object]:
    roots = discover_plugin_roots(plugin_roots)
    if not roots:
        return {"status": "unavailable", "reason": "No claude.ai skill cache was found."}
    root = roots[0]
    plugin_manifest = root / "manifest.json"
    metadata: dict[str, dict[str, object]] = {}
    last_updated = None
    if plugin_manifest.is_file():
        manifest = json.loads(plugin_manifest.read_text(encoding="utf-8"))
        last_updated = manifest.get("lastUpdated")
        for skill in manifest.get("skills", []):
            if isinstance(skill, dict) and isinstance(skill.get("name"), str):
                metadata[skill["name"]] = skill

    verifier = _load_verifier(repository_root)
    _, entries = verifier.parse_manifest(repository_root / ".agents" / "manifest.yaml")
    private_names = {
        entry.name for entry in entries if verifier.is_repository_skill_path(entry.path)
    }
    private_enabled = sorted(
        name for name in private_names
        if metadata.get(name, {}).get("enabled") is not False
        and (name in metadata or (root / "skills" / name).is_dir())
    )
    entries = [entry for entry in entries if entry.name not in private_names]
    comparisons = verifier.compare_root(entries, repository_root, root / "skills", "claude-local")
    by_name = {entry.name: entry for entry in entries}
    missing = sorted(item["name"] for item in comparisons if item["status"] == "missing")
    disabled = sorted(
        name for name, skill in metadata.items() if name in by_name and skill.get("enabled") is False
    )
    # A copy turned off on claude.ai is intentionally absent from sessions, so its
    # content no longer matters and it is never packaged again.
    drift = sorted(
        item["name"]
        for item in comparisons
        if item["status"] == "drift" and item["name"] not in disabled
    )
    # Sessions load only the copies that are present and turned on; with none of
    # them, nothing was compared, so the status says "absent" rather than "match".
    loaded = [item["name"] for item in comparisons if item["status"] != "missing" and item["name"] not in disabled]

    packages: list[dict[str, object]] = []
    errors: list[str] = []
    if package:
        index_path = output_dir / UPLOAD_INDEX_NAME
        try:
            index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.is_file() else {}
        except ValueError:
            index = {}
        if not isinstance(index, dict):
            index = {}
        packager_entry = by_name.get("skill-updater")
        packager = (
            repository_root / packager_entry.path / "scripts" / "package_skill.py"
            if packager_entry
            else None
        )
        digests = {item["name"]: item["mirrorDigest"] for item in comparisons}
        wanted = set(drift)
        # Only archives recorded in the index are installer-owned; unknown files are never deleted.
        for name in sorted(set(index) - wanted):
            archive = output_dir / f"{name}.zip"
            recorded_entry = index[name]
            if (
                ARCHIVE_NAME_PATTERN.fullmatch(name)
                and isinstance(recorded_entry, dict)
                and archive.resolve().parent == output_dir.resolve()
                and archive.is_file()
                and _file_sha256(archive) == recorded_entry.get("zipSha256")
            ):
                archive.unlink()
            index.pop(name, None)
        for name in sorted(wanted):
            archive = output_dir / f"{name}.zip"
            recorded = index.get(name, {})
            if (
                archive.is_file()
                and recorded.get("mirrorDigest") == digests[name]
                and recorded.get("zipSha256") == _file_sha256(archive)
            ):
                packages.append({"name": name, "path": os.fspath(archive), "reused": True})
                continue
            if packager is None or not packager.is_file():
                errors.append(f"{name}: skill-updater package_skill.py is unavailable")
                continue
            try:
                _package(repository_root, packager, repository_root / by_name[name].path, archive)
            except (OSError, SyncError) as exc:
                errors.append(f"{name}: {exc}")
                continue
            index[name] = {"mirrorDigest": digests[name], "zipSha256": _file_sha256(archive)}
            packages.append({"name": name, "path": os.fspath(archive), "reused": False})
        if index or index_path.exists():
            _write_atomic(index_path, (json.dumps(index, indent=2, sort_keys=True) + "\n").encode("utf-8"))

    return {
        "status": "action-required" if private_enabled else ("drift" if drift else ("match" if loaded else "absent")),
        "privateEnabled": private_enabled,
        "pluginRoot": os.fspath(root),
        "pluginLastUpdated": last_updated,
        "candidateRootCount": len(roots),
        "matchCount": sum(1 for item in comparisons if item["status"] == "match"),
        "drift": drift,
        "missing": missing,
        "disabled": disabled,
        "uploadDirectory": os.fspath(output_dir) if package else None,
        "packages": packages,
        "packageErrors": errors,
    }


def skills_upload(
    repository_root: Path, output_dir: Path, timeout: int | None = SKILLS_UPLOAD_TIMEOUT_SECONDS
) -> dict[str, object]:
    """Keep one `<skill-name>.zip` of every selected global skill current in `output_dir`.

    `timeout` bounds the packaging in seconds; `None` lets it finish however long
    it takes, for a manual run outside the SessionStart hook.
    """
    verifier = _load_verifier(repository_root)
    manifest = repository_root / ".agents" / "manifest.yaml"
    _, entries = verifier.parse_manifest(manifest)
    packager_entry = next((entry for entry in entries if entry.name == "skill-updater"), None)
    packager = repository_root / packager_entry.path / "scripts" / "package_skills.py" if packager_entry else None
    if packager is None or not packager.is_file():
        return {"status": "unavailable", "reason": "skill-updater package_skills.py is unavailable."}

    selected = entries
    if any(verifier.is_repository_skill_path(entry.path) for entry in entries):
        selected = verifier.select_global_skills(entries, repository_root)
    selection_manifest = None
    if len(selected) != len(entries):
        # The packager resolves skill paths relative to the manifest's parent checkout.
        # Keep the temporary selection beside the canonical manifest, not in its place.
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=manifest.parent,
            prefix=".skills-upload-selection-", suffix=".yaml", delete=False,
        ) as temporary:
            selection_manifest = Path(temporary.name)
            try:
                json.dump({"skills": [{"name": entry.name, "path": entry.path} for entry in selected]}, temporary)
            except BaseException:
                temporary.close()
                selection_manifest.unlink(missing_ok=True)
                raise

    command = [
        sys.executable,
        os.fspath(packager),
        "--manifest",
        os.fspath(selection_manifest or manifest),
        "--output-directory",
        os.fspath(output_dir),
        "--repository",
        os.fspath(repository_root),
    ]
    try:
        runner = subprocess.run if timeout is None else run_captured
        completed = runner(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=repository_root,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        # Archives finished before the limit stay; the next session packages the rest.
        return {
            "status": "failed",
            "uploadDirectory": os.fspath(output_dir),
            "error": f"packaging took more than {timeout} seconds; rerun with --timeout 0 to package the rest",
        }
    finally:
        if selection_manifest is not None:
            selection_manifest.unlink(missing_ok=True)
    try:
        summary = json.loads(completed.stdout)
    except ValueError:
        summary = None
    if not isinstance(summary, dict):
        detail = " ".join(line.strip() for line in completed.stderr.splitlines() if line.strip())
        return {
            "status": "failed",
            "uploadDirectory": os.fspath(output_dir),
            "error": detail[:500] or f"packaging exited with {completed.returncode}",
        }

    failed = [item for item in summary.get("failed", []) if isinstance(item, dict)]
    packaged = list(summary.get("packaged", []))
    removed = list(summary.get("removed", []))
    if failed:
        status = "failed"
    elif packaged or removed:
        status = "packaged"
    else:
        status = "current"
    result: dict[str, object] = {
        "status": status,
        "uploadDirectory": os.fspath(output_dir),
        "skillCount": summary.get("skillCount"),
        "selectedSkills": sorted(entry.name for entry in selected),
        "packaged": packaged,
        "current": list(summary.get("current", [])),
        "failed": failed,
        "removed": removed,
        "kept": list(summary.get("kept", [])),
    }
    if failed:
        result["error"] = "; ".join(f"{item.get('name')}: {item.get('error')}" for item in failed)
    return result


def _try_exclusive_lock(path: Path):
    """Return an open handle holding the operating-system lock on `path`, or None while another process holds it.

    Closing the handle, or the end of the process, releases the lock.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def checkout_head(repository_root: Path) -> str:
    """Read the checkout revision at the start or end of detached packaging."""
    completed = run_captured(
        ["git", "-C", os.fspath(repository_root), "rev-parse", "--verify", "HEAD"],
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=30,
    )
    return completed.stdout.strip()


def skills_upload_to_file(
    repository_root: Path, output_dir: Path, timeout: int | None, result_file: Path, head: str | None = None
) -> dict[str, object]:
    """Package like `skills_upload` and also write the summary to `result_file`.

    One such run works at a time: a second one ends `running` and writes nothing.
    A packaging that cannot run at all is written as a `failed` summary, since no
    caller waits for this run's output. If the checkout moves before or during
    packaging, the next session can retry with the new head.
    """
    lock = _try_exclusive_lock(Path(f"{result_file}.lock"))
    if lock is None:
        return {"status": "running"}
    try:
        try:
            if head and checkout_head(repository_root) != head:
                return {"status": "started"}
            result = skills_upload(repository_root, output_dir, timeout)
            if head and checkout_head(repository_root) != head:
                return {"status": "started"}
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            result = {"status": "failed", "uploadDirectory": os.fspath(output_dir), "error": str(exc)}
        if head:
            result = {**result, "head": head}
        _write_atomic(result_file, (json.dumps(result, indent=2, ensure_ascii=True) + "\n").encode("ascii"))
        return result
    finally:
        lock.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    hook = commands.add_parser("settings-hook", help="Manage the Agent Context SessionStart hook.")
    hook.add_argument("action", choices=("install", "check", "remove"))
    hook.add_argument("--settings", type=Path, required=True)
    hook.add_argument("--script", required=True)
    hook.add_argument(
        "--interpreter",
        "--powershell",
        dest="interpreter",
        help="Program that runs the script (default: powershell.exe for a .ps1 script, else this Python).",
    )
    hook.add_argument("--timeout", type=int, default=HOOK_TIMEOUT_SECONDS)
    hook.add_argument(
        "--hook-arg",
        action="append",
        default=[],
        help="Extra argument appended after the script path; pass as --hook-arg=<value>.",
    )

    fragment = commands.add_parser(
        "settings-fragment", help="Manage the versioned portable settings fragment."
    )
    fragment.add_argument("action", choices=("install", "check", "remove"))
    fragment.add_argument("--settings", type=Path, required=True)
    fragment.add_argument("--fragment", type=Path, required=True)
    fragment.add_argument(
        "--placeholder",
        action="append",
        default=[],
        help="Fragment placeholder as name=value; pass as --placeholder=<name>=<value>.",
    )
    fragment.add_argument(
        "--owned",
        action="append",
        default=[],
        help="Leaf recorded by a previous install as <pointer>=<sha256>; pass as --owned=<pointer>=<sha256>.",
    )
    fragment.add_argument(
        "--permissions",
        type=Path,
        default=None,
        help="Permission registry (.agents/permissions.json) whose active profile's settings are merged too.",
    )

    report = commands.add_parser("claude-ai-report", help="Compare claude.ai skill copies with the mirror.")
    report.add_argument("--repository-root", type=Path, required=True)
    report.add_argument("--output-dir", type=Path, required=True)
    report.add_argument("--plugin-root", type=Path, action="append", default=[])
    report.add_argument("--no-package", action="store_true")

    upload = commands.add_parser("skills-upload", help="Keep one archive of every manifest skill current.")
    upload.add_argument("--repository-root", type=Path, required=True)
    upload.add_argument("--output-dir", type=Path, required=True)
    upload.add_argument(
        "--timeout",
        type=int,
        default=SKILLS_UPLOAD_TIMEOUT_SECONDS,
        help=f"Packaging limit in seconds, 0 for none (default: {SKILLS_UPLOAD_TIMEOUT_SECONDS}).",
    )
    upload.add_argument(
        "--result-file",
        type=Path,
        default=None,
        help="Also write the summary to this file, and end `running` while another such run works.",
    )
    upload.add_argument(
        "--head",
        default=None,
        help="The commit being packaged, recorded as `head` in the --result-file summary.",
    )
    upload.add_argument(
        "--fail-on-error",
        action="store_true",
        help="Exit 1 when the status is failed or unavailable; the session sync reads the status instead.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "output_dir", None) is not None:
        # The packagers run with the repository root as their working directory, so a
        # relative output directory is resolved here, against the caller's directory.
        # abspath, like GetFullPath on the PowerShell side, follows no junction or subst drive.
        args.output_dir = Path(os.path.abspath(args.output_dir))
    try:
        if args.command == "settings-hook":
            if args.timeout <= 0:
                raise SyncError("--timeout must be positive")
            result, code = settings_hook(
                args.action,
                args.settings,
                args.script,
                args.interpreter or default_interpreter(args.script),
                args.timeout,
                args.hook_arg,
            )
        elif args.command == "settings-fragment":
            result, code = settings_fragment(
                args.action,
                args.settings,
                args.fragment,
                parse_placeholders(args.placeholder),
                parse_owned(args.owned),
                args.permissions,
            )
        elif args.command == "skills-upload":
            if args.timeout < 0:
                raise SyncError("--timeout must be zero or positive")
            if args.result_file is None:
                result = skills_upload(args.repository_root.resolve(), args.output_dir, args.timeout or None)
            else:
                result = skills_upload_to_file(
                    args.repository_root.resolve(), args.output_dir, args.timeout or None, args.result_file, args.head
                )
            code = 1 if args.fail_on_error and result["status"] in ("failed", "unavailable") else 0
        else:
            result = claude_ai_report(
                args.repository_root.resolve(),
                args.output_dir,
                args.plugin_root,
                not args.no_package,
            )
            code = 0
    except (RuntimeError, OSError, ValueError) as exc:
        print(f"claude skill sync failed: {exc}", file=sys.stderr)
        return 1
    # ASCII-only stdout: the PowerShell caller decodes it with the console code page.
    sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=True) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
