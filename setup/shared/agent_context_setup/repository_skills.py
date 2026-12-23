"""Repository-scoped Claude skills installed into application checkouts.

An extension manifest declares the skills of one application repository under
`.agents/skills/repositories/<owner>__<repository>/<skill>`. When setup knows a
verified checkout of that repository, those skills leave the user-wide
`~/.claude/skills` and install as managed mirrors into `<checkout>/.claude/skills`,
hidden from Git by a managed block of the checkout's `info/exclude` file.
Without a verified checkout or on collision, a scoped skill is omitted from
global discovery unless its owner/repository is explicitly opted in.

A name shared with a tracked skill is an allowed adapter pair when the Agent
Context skill names `.claude/skills/<name>/` as its source. Otherwise setup warns
with `content_duplication` (a repository skill that may diverge from the tracked
copy) or `discovery_collision` (an entry that resolves unexpectedly).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from .manifest import SkillEntry, is_skill_name
from .paths import (
    MARKER_NAME,
    SetupError,
    assert_no_links_below,
    find_entry,
    normalize,
    overlaps,
    same_name,
    same_path,
    write_bytes_atomic,
)
from .repository import git_result, remote_identity
from .surfaces import (
    BACKUP_FOLDER_NAME,
    STAGING_FOLDER_NAME,
    install_surface,
    preflight_surface,
    read_marker,
    work_folder,
)


EXCLUDE_START = "# BEGIN Agent Context managed Claude skills"
EXCLUDE_END = "# END Agent Context managed Claude skills"
_SCOPED_PATH = re.compile(
    r"^\.agents/skills/repositories/(?P<owner>[A-Za-z0-9._-]+)__(?P<repository>[A-Za-z0-9._-]+)/[^/]+$"
)
_TRACKED_SKILL = re.compile(r"^\.claude/skills/(?P<name>[^/]+)(?:/(?P<rest>.+))?$")
_TRACKED_CODEX_SKILL = re.compile(r"^\.agents/skills/([^/]+)/SKILL\.md$")
_BACKUP = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*?)\.backup-\d{8}-\d{9}(?:-\d+)?$")


@dataclass
class Checkout:
    path: str
    repository_name: str
    root: str
    exclude_path: str
    # Case-folded tracked names, each mapped to whether the index tracks an installer marker in it.
    tracked_names: dict[str, bool]


@dataclass
class Surface:
    checkout: Checkout
    entries: list[SkillEntry] = field(default_factory=list)


def scoped_owner(entry: SkillEntry) -> str | None:
    """Return the lowercase owner/repository of a repository-scoped entry, or None."""
    path = entry.relative_path.replace("\\", "/")
    match = _SCOPED_PATH.fullmatch(path)
    if not match:
        normalized = path.casefold()
        root = ".agents/skills/repositories"
        if normalized == root or normalized.startswith(root + "/"):
            raise SetupError(f"Malformed repository-scoped skill path: {entry.relative_path}")
        return None
    return f"{match.group('owner')}/{match.group('repository')}".lower()


def global_skill_scopes(repository_path: str) -> set[str]:
    """Read exact opt-in repository identities from the checkout's local Git config."""
    code, output = git_result(
        ["-C", repository_path, "config", "--local", "--get-all", "agentcontext.globalSkillScope"], repository_path
    )
    if code == 1 and not output:
        return set()
    if code != 0:
        raise SetupError("Could not read local agentcontext.globalSkillScope configuration.")
    if any(re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", value) is None for value in output):
        raise SetupError("agentcontext.globalSkillScope must contain exact owner/repository values.")
    return {value.lower() for value in output}


def shared_entries(entries: list[SkillEntry], scopes: set[str]) -> list[SkillEntry]:
    """Keep core skills and only explicitly opted-in repository scopes."""
    return [entry for entry in entries if (owner := scoped_owner(entry)) is None or owner in scopes]


def scoped_repositories(entries: list[SkillEntry]) -> set[str]:
    return {owner for owner in (scoped_owner(entry) for entry in entries) if owner is not None}


def remote_repository_name(identity: str | None) -> str | None:
    """Return the owner/repository of a hosted identity (host/owner/repository); a local path has none."""
    if not identity or not identity.strip() or os.path.isabs(identity) or identity.startswith(("/", "\\")):
        return None
    parts = [part for part in identity.split("/") if part]
    if len(parts) < 3:
        return None
    return f"{parts[-2]}/{parts[-1]}".lower()


def checkout_list(values: object) -> list[str]:
    """Normalize the configured checkout paths; a value may hold several paths separated by ';'."""
    if isinstance(values, str):
        values = [values]
    paths: list[str] = []
    seen: set[str] = set()
    for value in values if isinstance(values, list) else []:
        for part in str(value).split(";"):
            if not part.strip():
                continue
            path = normalize(part.strip())
            if path.casefold() not in seen:
                seen.add(path.casefold())
                paths.append(path)
    return paths


def tracked_skill_names(checkout_path: str) -> dict[str, bool]:
    """Return the first-level names that the checkout's index tracks under .claude/skills,
    each mapped to whether the index also tracks an installer marker in it."""
    code, output = git_result(["-C", checkout_path, "-c", "core.quotePath=false", "ls-files", "--", ".claude/skills"])
    if code != 0:
        raise SetupError(f"Git could not list the tracked Claude skills of '{checkout_path}': {' '.join(output)}")
    names: dict[str, bool] = {}
    for line in output:
        match = _TRACKED_SKILL.match(line)
        if match:
            key = match.group("name").casefold()
            names[key] = names.get(key, False) or same_name(match.group("rest") or "", MARKER_NAME)
    return names


def resolve_checkouts(
    paths: list[str],
    repository_path: str,
    managed_roots: dict[str, str],
    repositories: set[str],
    warnings: list[str],
) -> list[Checkout]:
    """Verify the configured checkouts; skip an unusable one with a warning and refuse an overlapping one.

    A checkout must be the root of the main work tree: a linked worktree shares the
    info/exclude file of its main work tree, so it is skipped.
    """
    checkouts: list[Checkout] = []
    for path in paths:
        if overlaps(path, repository_path):
            raise SetupError(f"Claude repository checkout overlaps the Agent Context checkout: {path}")
        root = normalize(os.path.join(path, ".claude", "skills"))
        for name in sorted(managed_roots):
            if overlaps(root, managed_roots[name]):
                raise SetupError(f"Claude repository skill root '{root}' overlaps managed root '{name}'.")
        skip = "its repository skills are not installed there."
        if not os.path.isdir(path):
            warnings.append(f"Configured Claude repository checkout is missing: {path}; {skip}")
            continue
        code, output = git_result(["-C", path, "rev-parse", "--show-toplevel"])
        if code != 0 or not output or not same_path(normalize(output[0].strip()), path):
            warnings.append(f"Configured Claude repository checkout is not the root of a Git work tree: {path}; {skip}")
            continue
        code, output = git_result(["-C", path, "remote", "get-url", "origin"])
        repository_name = remote_repository_name(remote_identity(output[0])) if code == 0 and output else None
        if repository_name is None or repository_name not in repositories:
            warnings.append(
                f"Configured Claude repository checkout '{path}' has no origin with repository-scoped "
                "Agent Context skills; it is skipped."
            )
            continue
        code, output = git_result(["-C", path, "rev-parse", "--git-dir", "--git-common-dir"])
        if code != 0 or len(output) < 2:
            warnings.append(f"Git could not resolve the repository directory of '{path}'; {skip}")
            continue
        git_dir, common = (
            normalize(value if os.path.isabs(value) else os.path.join(path, value))
            for value in (output[0].strip(), output[1].strip())
        )
        if not same_path(git_dir, common):
            warnings.append(
                "Configured Claude repository checkout is a linked worktree, which shares the Git exclude "
                f"file of its main work tree: {path}; {skip}"
            )
            continue
        exclude_path = normalize(os.path.join(common, "info", "exclude"))
        try:
            assert_no_links_below(root, os.path.join(os.path.splitdrive(root)[0], os.sep), "Claude repository skill root")
            read_exclude_text(exclude_path)
            tracked = tracked_skill_names(path)
        except SetupError as exc:
            warnings.append(f"Configured Claude repository checkout '{path}' cannot receive skills: {exc}; {skip}")
            continue
        checkouts.append(
            Checkout(
                path=path,
                repository_name=repository_name,
                root=root,
                exclude_path=exclude_path,
                tracked_names=tracked,
            )
        )
    return checkouts


def names_native_source(entry: SkillEntry) -> bool:
    """Return whether the skill's SKILL.md names the tracked skill of its own name as its source."""
    try:
        with open(os.path.join(entry.source_path, "SKILL.md"), encoding="utf-8") as handle:
            text = handle.read()
    except (OSError, UnicodeDecodeError):
        return False
    return f".claude/skills/{entry.name}/".casefold() in text.replace("\\", "/").casefold()


def hidden_skill_warnings(checkouts: list[Checkout], repository_path: str) -> list[str]:
    """Warn for each tracked skill that an `off` override of the settings fragment also hides.

    An override matches a skill name at every level, so it hides the project skill too.
    """
    path = os.path.join(repository_path, "setup", "claude-local", "settings.fragment.json")
    try:
        with open(path, encoding="utf-8") as handle:
            overrides = json.load(handle).get("skillOverrides")
    except (OSError, ValueError, AttributeError):
        return []
    found: list[str] = []
    for name, value in sorted(overrides.items()) if isinstance(overrides, dict) else []:
        if value != "off":
            continue
        for checkout in checkouts:
            if name.casefold() in checkout.tracked_names:
                found.append(
                    f"Claude settings fragment hides the project skill '{os.path.join(checkout.root, name)}' "
                    f"by setting skillOverrides for '{name}' to 'off' (discovery_collision)."
                )
    return found


def shared_mirror_warnings(entries: list[SkillEntry], checkouts: list[Checkout], mode: str) -> list[str]:
    """Warn for each shared mirror that Codex lists under the name of a skill the checkout tracks.

    Codex lists a repository skill and a plain user-wide directory of one name side
    by side; a junction into the Agent Context checkout resolves to a namespaced name.
    """
    if mode != "Mirror":
        return []
    found: list[str] = []
    for checkout in checkouts:
        code, output = git_result(["-C", checkout.path, "-c", "core.quotePath=false", "ls-files", "--", ".agents/skills"])
        if code != 0:
            raise SetupError(f"Git could not list the tracked Codex skills of '{checkout.path}': {' '.join(output)}")
        tracked = {match.group(1).casefold() for match in map(_TRACKED_CODEX_SKILL.match, output) if match}
        for entry in entries:
            if entry.name.casefold() in tracked:
                found.append(
                    f"Shared skill '{entry.name}' is a mirror, so Codex lists it under the same name as the "
                    f"repository skill '{os.path.join(checkout.path, '.agents', 'skills', entry.name)}' (discovery_collision)."
                )
    return found


def place_entries(
    entries: list[SkillEntry], checkouts: list[Checkout], identity: str, warnings: list[str], global_scopes: set[str]
) -> tuple[list[SkillEntry], list[Surface]]:
    """Split the Claude-native entries between the user-wide root and the checkouts.

    A scoped entry moves to every verified checkout of its repository unless one
    of them tracks its name or holds an entry of that name this installer does
    not own. Without placement, only an explicit global scope permits a fallback.
    """
    surfaces = [Surface(checkout) for checkout in checkouts]
    native: list[SkillEntry] = []
    for entry in entries:
        owner = scoped_owner(entry)
        targets = [surface for surface in surfaces if owner is not None and surface.checkout.repository_name == owner]
        if not targets:
            if owner is not None and owner not in global_scopes:
                continue
            native.append(entry)
            for surface in surfaces:
                if entry.name.casefold() in surface.checkout.tracked_names and not names_native_source(entry):
                    warnings.append(
                        f"User-wide Claude skill '{entry.name}' takes precedence over the project skill "
                        f"'{os.path.join(surface.checkout.root, entry.name)}' without naming it as its source "
                        "(discovery_collision)."
                    )
            continue
        collision = None
        tracked = False
        for target in targets:
            destination = os.path.join(target.checkout.root, entry.name)
            if entry.name.casefold() in target.checkout.tracked_names:
                collision = destination
                tracked = True
                break
            found = find_entry(destination)
            if found is None:
                continue
            marker = read_marker(found)
            if marker is None or not same_name(str(marker.get("repositoryIdentity") or ""), identity):
                collision = destination
                break
        if collision is not None:
            if not (tracked and names_native_source(entry)):
                kind = "content_duplication" if tracked else "discovery_collision"
                warnings.append(
                    f"Repository skill '{entry.name}' cannot be placed because "
                    f"'{collision}' exists and is not installer-managed ({kind})."
                )
            if owner in global_scopes:
                native.append(entry)
            continue
        for target in targets:
            target.entries.append(entry)
    return native, surfaces


def exclude_lines(names: list[str]) -> list[str]:
    """Return the Git ignore patterns hiding each installed mirror, its backups, and staging."""
    lines: list[str] = []
    for name in sorted(set(names), key=lambda value: (value.casefold(), value)):
        lines += [
            f"/.claude/skills/{name}/",
            f"/.claude/{BACKUP_FOLDER_NAME}/{name}.backup-*/",
            f"/.claude/{STAGING_FOLDER_NAME}/{name}.*/",
        ]
    return lines


def read_exclude_text(path: str) -> str:
    """Return the info/exclude text, or '' when absent; a file that is not UTF-8 fails
    instead of being rewritten with replacement characters."""
    if not os.path.isfile(path):
        return ""
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise SetupError(f"Git exclude file cannot be read: {path}: {exc.strerror or exc}") from exc
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SetupError(f"Git exclude file is not UTF-8 text: {path}") from exc


def split_exclude_text(text: str) -> tuple[list[str], list[str]]:
    """Split an info/exclude text into the lines outside and inside the managed block.

    A start line opens the block only when an end line follows it before any
    other start line, so a damaged block never hides the user lines after it.
    """
    lines = re.split(r"\r\n|\n", text)
    outside: list[str] = []
    inside: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if line == EXCLUDE_START:
            end = -1
            for following in range(index + 1, len(lines)):
                if lines[following] == EXCLUDE_START:
                    break
                if lines[following] == EXCLUDE_END:
                    end = following
                    break
            if end >= 0:
                inside += lines[index + 1 : end]
                index = end + 1
                continue
        outside.append(line)
        index += 1
    return outside, inside


def set_exclude_block(path: str, names: list[str]) -> None:
    """Write the managed block of an info/exclude file; remove it when no name remains."""
    text = read_exclude_text(path)
    if not text and not names:
        return
    newline = "\r\n" if "\r\n" in text else "\n"
    kept = split_exclude_text(text)[0]
    while kept and not kept[-1]:
        kept.pop()
    lines = list(kept)
    if names:
        lines += [EXCLUDE_START, *exclude_lines(names), EXCLUDE_END]
    content = newline.join(lines) + newline if lines else ""
    if content != text:
        write_bytes_atomic(path, content.encode("utf-8"))


def missing_exclude_names(path: str, names: list[str]) -> list[str]:
    """Return the names whose ignore line is absent from the managed block."""
    try:
        block = set(split_exclude_text(read_exclude_text(path))[1])
    except (SetupError, OSError):
        block = set()
    return sorted(name for name in names if f"/.claude/skills/{name}/" not in block)


def previous_surface_map(previous_state: object) -> dict[str, dict[str, object]]:
    """Index the recorded repository surfaces by case-folded root."""
    result: dict[str, dict[str, object]] = {}
    surfaces = previous_state.get("surfaces") if isinstance(previous_state, dict) else None
    for surface in surfaces if isinstance(surfaces, list) else []:
        if isinstance(surface, dict) and str(surface.get("root") or "").strip():
            result[normalize(str(surface["root"])).casefold()] = surface
    return result


def preflight_surfaces(surfaces: list[Surface], previous_state: object, identity: str) -> None:
    previous = previous_surface_map(previous_state)
    for surface in surfaces:
        if surface.entries:
            preflight_surface(surface.entries, surface.checkout.root, previous.get(surface.checkout.root.casefold()), [], identity)


def backup_names(checkout: Checkout) -> list[str]:
    """Return the untracked skill names that still have an installer backup in the
    checkout; their exclude lines stay so a backup never shows in Git status."""
    names: list[str] = []
    folder = work_folder(checkout.root, BACKUP_FOLDER_NAME)
    if os.path.isdir(folder):
        for child in sorted(os.listdir(folder)):
            match = _BACKUP.match(child)
            if (
                match
                and os.path.isdir(os.path.join(folder, child))
                and match.group("name").casefold() not in checkout.tracked_names
            ):
                names.append(match.group("name"))
    return names


def install_surfaces(
    surfaces: list[Surface],
    previous_state: object,
    identity: str,
    repository_skills_root: str,
    warnings: list[str],
) -> list[dict[str, object]]:
    """Install the placed repository skills, clean up recorded checkouts that receive none, and return their state.

    The exclude block lists the previous and current names while the mirrors
    change, then only the current names. Names a checkout tracks are protected.
    """
    previous_by_root = previous_surface_map(previous_state)
    work: list[tuple[Checkout, list[SkillEntry], dict[str, object] | None]] = []
    # A recorded surface that cannot be cleaned up safely stays recorded, so a later run retries.
    left_in_place: list[dict[str, object]] = []
    for surface in surfaces:
        work.append((surface.checkout, list(surface.entries), previous_by_root.pop(surface.checkout.root.casefold(), None)))
    for key in sorted(previous_by_root):
        previous = previous_by_root[key]
        checkout_path = str(previous.get("checkoutPath") or "")
        exclude_path = str(previous.get("excludePath") or "")
        root = normalize(str(previous.get("root") or ""))
        if not checkout_path.strip() or not exclude_path.strip() or not os.path.isdir(root):
            continue
        try:
            assert_no_links_below(root, os.path.join(os.path.splitdrive(root)[0], os.sep), "Claude repository skill root")
            read_exclude_text(exclude_path)
            tracked = tracked_skill_names(checkout_path)
        except SetupError as exc:
            warnings.append(f"Repository skills of '{checkout_path}' were left in place: {exc}")
            left_in_place.append(previous)
            continue
        checkout = Checkout(checkout_path, str(previous.get("repositoryName") or ""), root, exclude_path, tracked)
        work.append((checkout, [], previous))

    installed: list[dict[str, object]] = list(left_in_place)
    for checkout, entries, previous in work:
        current_names = [entry.name for entry in entries]
        recorded = previous.get("entries") if isinstance(previous, dict) else None
        previous_names = [
            str(item.get("name") or "")
            for item in (recorded if isinstance(recorded, list) else [])
            if isinstance(item, dict) and is_skill_name(str(item.get("name") or ""))
        ]
        if not current_names and not previous_names:
            continue
        set_exclude_block(checkout.exclude_path, current_names + previous_names)
        result = None
        if current_names or os.path.isdir(checkout.root):
            result, surface_warnings = install_surface(
                entries,
                checkout.root,
                previous,
                [],
                identity,
                repository_skills_root,
                protected_names=checkout.tracked_names,
            )
            warnings += surface_warnings
        set_exclude_block(checkout.exclude_path, current_names + backup_names(checkout))
        if current_names and result is not None:
            installed.append(
                {
                    "checkoutPath": checkout.path,
                    "repositoryName": checkout.repository_name,
                    "excludePath": checkout.exclude_path,
                    "root": result["root"],
                    "mode": result["mode"],
                    "entries": result["entries"],
                }
            )
    return installed
