"""Installer-managed skill surfaces: `~/.agents/skills` and the Claude-native `~/.claude/skills`.

Every installed skill is a copy carrying `.agent-context-managed.json`, which
records the repository identity, the manifest path, and the tree digest. An
entry is proven managed when its marker matches the repository identity and a
current, previously recorded, or legacy manifest path, or when it is a junction
or symbolic link that points at the current, recorded, or legacy source. A
proven entry that is unmodified is replaced in place; anything that could hold
user edits is moved to a backup first. Staging and backups live in folders
beside the skill root, because any folder of the root that holds a SKILL.md is
discovered as a duplicate skill. A link is removed as a link, so its target is
never touched.
"""

from __future__ import annotations

import os
import re
import shutil
import time
import uuid
from collections.abc import Callable

from .manifest import (
    BYTECODE_CACHE_DIRECTORY,
    SkillEntry,
    digest_matches_recorded,
    is_bytecode_cache,
    is_skill_name,
    sha256_file,
    tree_digest,
)
from .paths import (
    IS_WINDOWS,
    MARKER_NAME,
    SetupError,
    backup_path,
    find_entry,
    is_link,
    is_regular_dir,
    json_bytes,
    link_target,
    normalize,
    read_json_file,
    remove_link,
    remove_tree,
    same_lexical_path,
    same_name,
    same_path,
    write_bytes_atomic,
)


MODE = "Mirror"
REPLACE_HINT = "Rerun with --replace-existing-skills (-ReplaceExistingSkills in PowerShell) to back it up before replacement."
_BACKUP_NAME = re.compile(r"\.backup-\d{8}-\d{9}(?:-\d+)?$", re.IGNORECASE)
_STAGING_NAME = re.compile(r"^\..*\.agent-context-staging-", re.IGNORECASE)
# Skill staging and backups live beside a skill root, never in it: Claude loads
# every folder of the root that holds a SKILL.md, hidden or not, as a skill.
STAGING_FOLDER_NAME = ".agent-context-staging"
BACKUP_FOLDER_NAME = ".agent-context-skill-backups"
STAGING_MAXIMUM_AGE_SECONDS = 600
# An installed entry that a new copy replaces is moved aside into the staging
# folder as `<name>.aside-<UNIX seconds>-<hex>` until the copy is in place; the
# name carries its age, which a rename does not change on every system.
_ASIDE_NAME = re.compile(r"\.aside-(?P<seconds>\d+)-[0-9a-f]{32}$")
LEGACY_BACKUP_NAME = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*?)\.backup-\d{8}-\d{9}(?:-\d+)?$", re.IGNORECASE)


def is_backup_or_staging(name: str) -> bool:
    return bool(_BACKUP_NAME.search(name) or _STAGING_NAME.search(name))


def work_folder(root: str, folder_name: str) -> str:
    """Return a work folder (staging or backups) beside a skill root, on the same volume."""
    return os.path.join(os.path.dirname(normalize(root)), folder_name)


def _free_path(path: str) -> str:
    candidate = path
    index = 1
    while find_entry(candidate) is not None:
        candidate = f"{path}-{index}"
        index += 1
    return candidate


def move_skill_to_backup(path: str) -> str:
    """Move a skill entry of a skill root to `<backup folder>/<name>.backup-<UTC timestamp>`."""
    folder = work_folder(os.path.dirname(normalize(path)), BACKUP_FOLDER_NAME)
    os.makedirs(folder, exist_ok=True)
    backup = backup_path(os.path.join(folder, os.path.basename(normalize(path))))
    os.rename(path, backup)
    return backup


def _remove_empty_folder(path: str) -> None:
    try:
        if is_regular_dir(path) and not os.listdir(path):
            os.rmdir(path)
    except OSError:
        pass  # Another install may have just staged into it.


def root_leftovers(root: str) -> list[str]:
    """Return the staging and backup folders that older installers left inside a skill root."""
    if not is_regular_dir(root):
        return []
    return [
        child
        for child in sorted(os.listdir(root))
        if (_STAGING_NAME.search(child) or LEGACY_BACKUP_NAME.match(child))
        and (is_link(os.path.join(root, child)) or os.path.isdir(os.path.join(root, child)))
    ]


def clear_root_leftovers(root: str, warnings: list[str], protected_names: dict[str, bool] | None = None) -> None:
    """Remove leftover staging and move leftover backups out of a skill root.

    Staging only holds a copy of the repository source and is removed; a backup
    may hold user edits and is moved, never deleted, into the backup folder.
    Staging in the staging folder is removed once it is older than any running
    install. Names the checkout tracks are left in place.
    """
    for child in root_leftovers(root):
        if protected_names is not None and child.casefold() in protected_names:
            continue
        path = os.path.join(root, child)
        try:
            if _STAGING_NAME.search(child):
                if not is_link(path):
                    remove_tree(path)
                    warnings.append(f"Removed the leftover skill staging folder '{path}'.")
                continue
            folder = work_folder(root, BACKUP_FOLDER_NAME)
            os.makedirs(folder, exist_ok=True)
            destination = _free_path(os.path.join(folder, child))
            os.rename(path, destination)
            warnings.append(f"Skill backup '{path}' was moved out of the skill root to '{destination}'.")
        except (OSError, SetupError) as exc:
            warnings.append(f"Leftover '{path}' could not be moved out of the skill root: {exc}")

    staging_folder = work_folder(root, STAGING_FOLDER_NAME)
    if is_regular_dir(staging_folder):
        cutoff = time.time() - STAGING_MAXIMUM_AGE_SECONDS
        for child in sorted(os.listdir(staging_folder)):
            path = os.path.join(staging_folder, child)
            try:
                aside = _ASIDE_NAME.search(child)
                if aside is not None:
                    if int(aside.group("seconds")) < cutoff:
                        _remove_entry(path)
                elif is_regular_dir(path) and os.lstat(path).st_mtime < cutoff:
                    remove_tree(path)
            except (OSError, SetupError) as exc:
                warnings.append(f"Stale skill staging '{path}' could not be removed: {exc}")
        _remove_empty_folder(staging_folder)


def read_marker(directory: str) -> dict[str, object] | None:
    """Return the installer marker of a regular directory, or None."""
    if not is_regular_dir(directory):
        return None
    marker_path = os.path.join(directory, MARKER_NAME)
    if not os.path.isfile(marker_path):
        return None
    try:
        marker = read_json_file(marker_path)
    except (SetupError, OSError):
        return None
    if not isinstance(marker, dict):
        return None
    version = marker.get("schemaVersion")
    if isinstance(version, bool) or version != 1:
        return None
    return marker


def _text(mapping: object, key: str) -> str:
    if not isinstance(mapping, dict):
        return ""
    value = mapping.get(key)
    return "" if value is None else str(value)


def state_entry_map(surface: object) -> dict[str, dict[str, object]]:
    """Index the recorded entries of a surface by case-folded name."""
    result: dict[str, dict[str, object]] = {}
    entries = surface.get("entries") if isinstance(surface, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        name = _text(entry, "name")
        if is_skill_name(name):
            result[name.casefold()] = entry
    return result


def legacy_entry_map(entries: list[SkillEntry]) -> dict[str, SkillEntry]:
    return {entry.name.casefold(): entry for entry in entries}


def _link_points_at(path: str, expected: list[str]) -> bool:
    target = link_target(path)
    if target is None:
        return False
    return any(candidate and same_path(target, candidate) for candidate in expected)


def is_existing_managed(
    path: str,
    entry: SkillEntry,
    previous: dict[str, object] | None,
    legacy: SkillEntry | None,
    identity: str,
) -> bool:
    """Return whether an existing entry is proven to belong to this installer."""
    targets = [entry.source_path]
    paths = [entry.relative_path]
    if previous is not None:
        targets.append(_text(previous, "sourcePath"))
        paths.append(_text(previous, "relativePath"))
    if legacy is not None:
        targets.append(legacy.source_path)
        paths.append(legacy.relative_path)
    if _link_points_at(path, targets):
        return True
    marker = read_marker(path)
    if marker is None or not same_name(_text(marker, "repositoryIdentity"), identity):
        return False
    recorded = _text(marker, "relativePath")
    return any(same_name(recorded, candidate) for candidate in paths)


def is_exact_copy(path: str, entry: SkillEntry, identity: str) -> bool:
    """Return whether an existing entry is already the exact managed copy of the entry."""
    marker = read_marker(path)
    if marker is None:
        return False
    if not same_name(_text(marker, "repositoryIdentity"), identity):
        return False
    if not same_name(_text(marker, "relativePath"), entry.relative_path):
        return False
    try:
        digest, _ = tree_digest(path)
    except (SetupError, OSError):
        return False
    return digest == entry.tree_sha256


def is_unmodified(path: str) -> bool:
    """Return whether a proven managed entry holds no user edits."""
    if link_target(path) is not None:
        return True
    marker = read_marker(path)
    if marker is None:
        return False
    try:
        return digest_matches_recorded(path, _text(marker, "treeSha256"))
    except (SetupError, OSError):
        return False


def _ignore_bytecode_caches(directory: str, names: list[str]) -> set[str]:
    """Leave out the Python bytecode caches that the tree digest does not cover."""
    return {
        name
        for name in names
        if is_bytecode_cache(name)
        and (name == BYTECODE_CACHE_DIRECTORY or not os.path.isdir(os.path.join(directory, name)))
    }


def install_copy(
    entry: SkillEntry,
    destination: str,
    identity: str,
    displace: Callable[[], Callable[[bool], None]] | None = None,
) -> None:
    """Stage the entry next to the destination, prove its digest, mark it, and move it into place.

    `displace` moves the installed entry the copy replaces out of the way and
    returns the step that finishes it: called with True once the copy is in
    place, with False when the swap failed, which puts the installed entry back.
    It runs only once the staged copy is proven, so a failed stage leaves the
    installed skill in place.
    """
    # Staging beside the skill root: an interrupted install never leaves a second
    # copy where it would load as a duplicate skill.
    staging_folder = work_folder(os.path.dirname(destination), STAGING_FOLDER_NAME)
    staging = os.path.join(staging_folder, f"{entry.name}.{uuid.uuid4().hex}")
    try:
        shutil.copytree(entry.source_path, staging, symlinks=True, ignore=_ignore_bytecode_caches)
        # copytree gives the folder its source's time; a fresh one keeps a concurrent cleanup from removing it as stale.
        os.utime(staging)
        if entry.skill_text is not None:
            # A Claude-native copy carries its route effort; the digest check below
            # proves the staged tree is exactly the projected source.
            write_bytes_atomic(os.path.join(staging, "SKILL.md"), entry.skill_text.encode("utf-8"))
        digest, count = tree_digest(staging)
        if digest != entry.tree_sha256:
            raise SetupError(f"Staged mirror for '{entry.name}' does not match the repository source.")
        marker = {
            "schemaVersion": 1,
            "repositoryIdentity": identity,
            "relativePath": entry.relative_path,
            "treeSha256": entry.tree_sha256,
            "fileCount": count,
        }
        write_bytes_atomic(os.path.join(staging, MARKER_NAME), json_bytes(marker))
        finish = displace() if displace is not None else None
        try:
            if find_entry(destination) is not None:
                raise SetupError(f"Skill destination appeared during installation: {destination}")
            os.rename(staging, destination)
        except BaseException:
            if finish is not None:
                finish(False)
            raise
        if finish is not None:
            finish(True)
    finally:
        if os.path.isdir(staging) and not is_link(staging):
            remove_tree(staging)
        _remove_empty_folder(staging_folder)


def _remove_entry(path: str) -> None:
    """Remove a link or junction itself, or a regular directory tree."""
    if link_target(path) is not None:
        remove_link(path)
    else:
        remove_tree(path)


def _displacement(
    entry: SkillEntry, found: str | None, action: str, warnings: list[str]
) -> Callable[[], Callable[[bool], None]] | None:
    """Return the step that moves aside the installed entry a new copy replaces, or None when none is installed.

    The step backs the entry up, or moves it aside into the staging folder, and
    returns how to finish: with True, the backup is reported and an entry moved
    aside is removed; with False, the entry is moved back to `found`.
    """
    if found is None:
        return None

    def restore(moved: str) -> None:
        try:
            os.rename(moved, found)
        except OSError as exc:
            raise SetupError(f"Skill '{entry.name}' could not be restored from '{moved}' to '{found}': {exc}") from exc

    def displace() -> Callable[[bool], None]:
        if action == "backup":
            backup = move_skill_to_backup(found)

            def finish_backup(installed: bool) -> None:
                if not installed:
                    restore(backup)
                    return
                warnings.append(f"Existing skill '{entry.name}' was backed up to '{backup}'.")

            return finish_backup
        if link_target(found) is None and not is_regular_dir(found):
            raise SetupError(f"Installed skill entry is neither a link nor a folder: {found}")
        folder = work_folder(os.path.dirname(normalize(found)), STAGING_FOLDER_NAME)
        os.makedirs(folder, exist_ok=True)
        aside = os.path.join(folder, f"{entry.name}.aside-{int(time.time())}-{uuid.uuid4().hex}")
        os.rename(found, aside)

        def finish_aside(installed: bool) -> None:
            if not installed:
                restore(aside)
                return
            try:
                _remove_entry(aside)
            except (OSError, SetupError) as exc:
                warnings.append(f"Replaced skill '{entry.name}' left '{aside}', which a later install removes: {exc}")

        return finish_aside

    return displace


def _remove_obsolete(
    root: str,
    current_names: set[str],
    previous_map: dict[str, dict[str, object]],
    legacy_map: dict[str, SkillEntry],
    identity: str,
    repository_skills_root: str,
    warnings: list[str],
    protected_names: dict[str, bool] | None = None,
) -> None:
    candidates = set(previous_map) | set(legacy_map)
    if is_regular_dir(root):
        for child in sorted(os.listdir(root)):
            if not is_skill_name(child) or is_backup_or_staging(child):
                continue
            child_path = os.path.join(root, child)
            if _link_points_at(child_path, [os.path.join(repository_skills_root, child)]):
                candidates.add(child.casefold())
                continue
            if is_link(child_path) or not os.path.isdir(child_path):
                continue
            marker = read_marker(child_path)
            if marker is not None and same_name(_text(marker, "repositoryIdentity"), identity):
                candidates.add(child.casefold())

    for key in sorted(candidates):
        if key in current_names:
            continue
        previous = previous_map.get(key)
        legacy = legacy_map.get(key)
        if previous is not None:
            name = _text(previous, "name")
        elif legacy is not None:
            name = legacy.name
        else:
            name = key
        if not is_skill_name(name):
            warnings.append(f"Ignored unsafe obsolete managed entry name '{name}'.")
            continue
        destination = os.path.join(root, name)
        found = find_entry(destination)
        if found is None:
            continue
        if protected_names is not None and key in protected_names:
            # The application repository now tracks this name: its directory holds
            # repository files and is never moved; only an untracked marker of ours
            # is removed.
            marker = read_marker(found)
            if protected_names[key]:
                warnings.append(f"The checkout tracks the installer marker in '{destination}'; it was left in place.")
            elif marker is not None and same_name(_text(marker, "repositoryIdentity"), identity):
                os.remove(os.path.join(found, MARKER_NAME))
                warnings.append(f"The checkout now tracks '{destination}'; only the installer marker was removed from it.")
            continue
        targets = [os.path.join(repository_skills_root, name)]
        if previous is not None:
            targets.append(_text(previous, "sourcePath"))
        if legacy is not None:
            targets.append(legacy.source_path)
        if _link_points_at(found, targets):
            remove_link(found)
            continue
        marker = read_marker(found)
        if marker is not None and same_name(_text(marker, "repositoryIdentity"), identity):
            try:
                unchanged = digest_matches_recorded(found, _text(marker, "treeSha256"))
            except (SetupError, OSError):
                backup = move_skill_to_backup(found)
                warnings.append(f"Unverifiable obsolete managed skill '{name}' was preserved at '{backup}'.")
                continue
            if unchanged:
                remove_tree(found)
            else:
                backup = move_skill_to_backup(found)
                warnings.append(f"Modified obsolete managed skill '{name}' was preserved at '{backup}'.")
            continue
        warnings.append(f"Preserved unproven obsolete entry '{destination}'.")


def _assert_previous_root(previous_surface: object, root: str) -> None:
    if previous_surface is None:
        return
    previous_root = _text(previous_surface, "root")
    if not previous_root.strip() or not same_path(previous_root, root):
        raise SetupError(f"Previous managed surface ownership does not match the requested root '{root}'.")


def preflight_surface(
    entries: list[SkillEntry],
    root: str,
    previous_surface: object,
    legacy_entries: list[SkillEntry],
    identity: str,
    replace_existing: bool = False,
) -> None:
    """Fail before any change when an existing entry would block installation."""
    found_root = find_entry(root)
    if found_root is not None and not is_regular_dir(found_root):
        raise SetupError(f"Skill surface root is not a regular directory: {root}")
    _assert_previous_root(previous_surface, root)
    previous_map = state_entry_map(previous_surface)
    legacy_map = legacy_entry_map(legacy_entries)
    for entry in entries:
        found = find_entry(os.path.join(root, entry.name))
        if found is None or is_exact_copy(found, entry, identity):
            continue
        key = entry.name.casefold()
        managed = is_existing_managed(found, entry, previous_map.get(key), legacy_map.get(key), identity)
        if not managed and not replace_existing:
            raise SetupError(
                f"Existing unproven skill entry blocks installation: {os.path.join(root, entry.name)}. {REPLACE_HINT}"
            )


def install_surface(
    entries: list[SkillEntry],
    root: str,
    previous_surface: object,
    legacy_entries: list[SkillEntry],
    identity: str,
    repository_skills_root: str,
    replace_existing: bool = False,
    protected_names: dict[str, bool] | None = None,
) -> tuple[dict[str, object], list[str]]:
    """Install every entry as a managed copy, then reconcile obsolete managed entries."""
    _assert_previous_root(previous_surface, root)
    os.makedirs(root, exist_ok=True)
    warnings: list[str] = []
    clear_root_leftovers(root, warnings, protected_names)
    previous_map = state_entry_map(previous_surface)
    legacy_map = legacy_entry_map(legacy_entries)

    actions: list[tuple[SkillEntry, str, str | None, str]] = []
    current_names: set[str] = set()
    for entry in entries:
        key = entry.name.casefold()
        current_names.add(key)
        destination = os.path.join(root, entry.name)
        found = find_entry(destination)
        if found is None:
            actions.append((entry, destination, None, "install"))
            continue
        if is_exact_copy(found, entry, identity):
            actions.append((entry, destination, found, "keep"))
            continue
        managed = is_existing_managed(found, entry, previous_map.get(key), legacy_map.get(key), identity)
        if not managed and not replace_existing:
            raise SetupError(f"Existing unproven skill entry blocks installation: {destination}. {REPLACE_HINT}")
        action = "replace" if managed and is_unmodified(found) else "backup"
        actions.append((entry, destination, found, action))

    state_entries: list[dict[str, object]] = []
    for entry, destination, found, action in actions:
        if action != "keep":
            install_copy(entry, destination, identity, _displacement(entry, found, action, warnings))
        state_entry: dict[str, object] = {
            "name": entry.name,
            "relativePath": entry.relative_path,
            "sourcePath": entry.source_path,
            "destinationPath": destination,
            "mode": MODE,
            "treeSha256": entry.tree_sha256,
        }
        if entry.skill_text is not None:
            if entry.skill_effort is not None:
                state_entry["skillEffort"] = entry.skill_effort
            if entry.skill_model is not None:
                state_entry["skillModel"] = entry.skill_model
            state_entry["skillSha256"] = entry.skill_sha256 or ""
        state_entries.append(state_entry)

    _remove_obsolete(
        root, current_names, previous_map, legacy_map, identity, repository_skills_root, warnings, protected_names
    )
    return {"root": root, "mode": MODE, "entries": state_entries}, warnings


def surface_entry_error(entry: SkillEntry, root: str, identity: str, junction_mode: bool = False) -> str | None:
    """Return why an installed entry does not match the repository, or None.

    With `junction_mode`, for a surface the PowerShell setup installed in `Junction` mode, a link whose
    own target is the entry's source folder is exact, as that setup's check holds; a symbolic link on
    Windows, a chain through another link, a link elsewhere, or one for an entry whose `SKILL.md`
    setup projects is still refused.
    """
    destination = os.path.join(root, entry.name)
    found = find_entry(destination)
    if found is None:
        return f"Missing installed skill '{entry.name}' at '{destination}'."
    if is_link(found):
        target = link_target(found)
        if (
            junction_mode
            and entry.skill_text is None
            and target is not None
            and not (IS_WINDOWS and os.path.islink(found))
            and same_lexical_path(target, entry.source_path)
        ):
            return None
        return (
            f"Installed skill '{entry.name}' is a symbolic link or junction; "
            "rerun setup to replace it with an installer-managed copy."
        )
    marker = read_marker(found)
    if marker is None:
        return f"Installed skill '{entry.name}' is not an installer-managed copy."
    if not same_name(_text(marker, "repositoryIdentity"), identity):
        return f"Installed mirror '{entry.name}' has an unexpected repository identity."
    if not same_name(_text(marker, "relativePath"), entry.relative_path):
        return f"Installed mirror '{entry.name}' has an unexpected manifest path."
    try:
        digest, _ = tree_digest(found)
    except (SetupError, OSError) as exc:
        return str(exc)
    if digest != entry.tree_sha256:
        return f"Installed mirror '{entry.name}' does not match the current repository tree."
    installed_skill = os.path.join(found, "SKILL.md")
    if not os.path.isfile(installed_skill):
        return f"Installed skill '{entry.name}' does not expose SKILL.md."
    expected = entry.skill_sha256 or sha256_file(os.path.join(entry.source_path, "SKILL.md"))
    if expected != sha256_file(installed_skill):
        return f"Installed SKILL.md for '{entry.name}' does not match the current repository content."
    return None


def extra_managed_entries(root: str, entries: list[SkillEntry], identity: str, repository_skills_root: str) -> list[str]:
    """Return installer-managed entries under root that the manifest no longer declares."""
    if not is_regular_dir(root):
        return []
    declared = {entry.name.casefold() for entry in entries}
    extras: set[str] = set()
    for child in os.listdir(root):
        if child.casefold() in declared or is_backup_or_staging(child):
            continue
        child_path = os.path.join(root, child)
        if _link_points_at(child_path, [os.path.join(repository_skills_root, child)]):
            extras.add(child)
            continue
        marker = read_marker(child_path)
        if marker is not None and same_name(_text(marker, "repositoryIdentity"), identity):
            extras.add(child)
    return sorted(extras, key=lambda name: (name.casefold(), name))

