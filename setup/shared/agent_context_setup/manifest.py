"""Skill manifest parsing, tree digests, and the Claude route effort projection.

The manifest parser accepts the same small YAML subset as the PowerShell setup
and fails closed on anything else. The tree digest hashes each file's
root-relative path, byte length, and SHA-256 in ordinal path order, leaving out
Python bytecode caches. On Windows, `legacy_tree_digest` reproduces the
culture-sensitive, case-insensitive order of the PowerShell setup, so a copy
that it installed is still proven unmodified.
"""

from __future__ import annotations

import functools
import glob
import hashlib
import os
import re
from dataclasses import dataclass

from .paths import (
    IS_WINDOWS,
    MARKER_NAME,
    SetupError,
    assert_no_links_below,
    find_entry,
    fold,
    is_link,
    lexically_within,
    normalize,
    read_json_file,
    same_name,
)


SKILL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SUPPORTED_STATUS = "mirrored-and-git-sync-enabled"
CLAUDE_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
CLAUDE_MODELS = ("haiku", "sonnet", "opus")
# Python writes bytecode caches next to a skill script that a test or tool
# imports. They are regenerated, never skill content, so mirrors and their
# digests leave out the set that scripts/verify_skill_sync.py skips.
BYTECODE_CACHE_DIRECTORY = "__pycache__"
BYTECODE_SUFFIXES = (".pyc", ".pyo")


def is_bytecode_cache(relative: str) -> bool:
    """Return whether a root-relative path with '/' separators is a Python bytecode cache."""
    segments = relative.split("/")
    name = segments[-1]
    return BYTECODE_CACHE_DIRECTORY in segments or (len(name) > 4 and name[-4:].lower() in BYTECODE_SUFFIXES)


@dataclass
class SkillEntry:
    """One manifest skill and, for a Claude-native copy, its projected SKILL.md."""

    name: str
    relative_path: str
    source_path: str
    tree_sha256: str | None = None
    skill_effort: str | None = None
    skill_model: str | None = None
    skill_text: str | None = None
    skill_sha256: str | None = None


def is_skill_name(value: str) -> bool:
    return SKILL_NAME.fullmatch(value) is not None


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_text(path: str) -> str:
    """Decode text like .NET ReadAllText: honour a UTF-8/16/32 byte-order mark, else UTF-8."""
    with open(path, "rb") as handle:
        data = handle.read()
    for bom, encoding in (
        (b"\xef\xbb\xbf", "utf-8"),
        (b"\xff\xfe\x00\x00", "utf-32-le"),
        (b"\x00\x00\xfe\xff", "utf-32-be"),
        (b"\xff\xfe", "utf-16-le"),
        (b"\xfe\xff", "utf-16-be"),
    ):
        if data.startswith(bom):
            return data[len(bom):].decode(encoding, errors="replace")
    return data.decode("utf-8", errors="replace")


def _scalar(value: str) -> str:
    trimmed = value.strip()
    if not trimmed:
        raise SetupError("Manifest scalar cannot be empty.")
    if trimmed.startswith("&") or trimmed.startswith("*") or trimmed in ("|", ">"):
        raise SetupError(f"Unsupported YAML feature in manifest scalar: {trimmed}")
    if len(trimmed) >= 2:
        if trimmed.startswith("'") and trimmed.endswith("'"):
            return trimmed[1:-1].replace("''", "'")
        if trimmed.startswith('"') and trimmed.endswith('"'):
            inner = trimmed[1:-1]
            if "\\" in inner:
                raise SetupError("Backslash escapes are not supported in manifest skill scalars.")
            return inner
    if "#" in trimmed:
        raise SetupError("Inline comments are not supported in manifest skill scalars.")
    return trimmed


def _is_unsafe_relative(value: str) -> bool:
    parts = value.split("/")
    return not value or any(part in ("", ".", "..") for part in parts)


def _is_rooted(value: str) -> bool:
    return value.startswith("/") or ":" in value


def _section_end(line: str) -> bool:
    return bool(re.match(r"^\S", line)) and bool(line.strip())


def _skip(line: str) -> bool:
    return not line.strip() or line.lstrip().startswith("#")


def _walk_entries(root: str):
    """Yield (path, is_dir) for every entry below root, depth first, without following links."""
    stack = [root]
    while stack:
        current = stack.pop()
        with os.scandir(current) as iterator:
            children = sorted(iterator, key=lambda item: item.name)
        for child in children:
            yield child.path, (not is_link(child.path)) and child.is_dir(follow_symlinks=False)
        for child in reversed(children):
            if not is_link(child.path) and child.is_dir(follow_symlinks=False):
                stack.append(child.path)


def _check_source(entry: SkillEntry, repository_path: str) -> None:
    source = entry.source_path
    assert_no_links_below(source, repository_path, f"Manifest skill source '{entry.name}'")
    if not os.path.isdir(source):
        raise SetupError(f"Manifest skill directory does not exist: {source}")
    if is_link(source):
        raise SetupError(f"Manifest skill source cannot be a symbolic link or junction: {source}")
    skill_file = os.path.join(source, "SKILL.md")
    if not os.path.isfile(skill_file):
        raise SetupError(f"Manifest skill has no SKILL.md: {source}")
    if find_entry(os.path.join(source, MARKER_NAME)) is not None:
        raise SetupError(f"Manifest skill contains the reserved installer marker '{MARKER_NAME}': {source}")
    entries = list(_walk_entries(source))
    for path, _ in entries:
        if is_link(path):
            raise SetupError(f"Manifest skill source contains a symbolic link or junction: {path}")
    for path, is_dir in entries:
        if not is_dir and same_name(os.path.basename(path), MARKER_NAME):
            raise SetupError(f"Manifest skill source contains the reserved installer marker '{MARKER_NAME}': {path}")


def parse_manifest(
    manifest_path: str,
    repository_path: str,
    require_sources: bool = False,
    skip_extensions: bool = False,
) -> list[SkillEntry]:
    """Parse a root or extension manifest into skill entries, in declaration order."""
    if not os.path.isfile(manifest_path):
        raise SetupError(f"The repository manifest is required but was not found: {manifest_path}")
    content = _read_text(manifest_path)
    if "\t" in content:
        raise SetupError(f"Tabs are not allowed in the repository manifest: {manifest_path}")
    lines = re.split(r"\r\n|\n|\r", content)
    version_lines = [line for line in lines if re.match(r"^version:\s*", line, re.IGNORECASE)]
    if len(version_lines) != 1 or not re.match(r"^version:\s*1\s*$", version_lines[0], re.IGNORECASE):
        raise SetupError("The repository manifest must declare exactly version: 1.")
    manifest_indexes = [index for index, line in enumerate(lines) if re.match(r"^skill_manifests:\s*$", line, re.IGNORECASE)]
    if len(manifest_indexes) > 1:
        raise SetupError("The repository manifest may contain at most one top-level skill_manifests list.")
    if skip_extensions and manifest_indexes:
        raise SetupError(f"Manifest extensions cannot declare nested skill_manifests lists: {manifest_path}")
    patterns: list[str] = []
    if not skip_extensions and len(manifest_indexes) == 1:
        for index in range(manifest_indexes[0] + 1, len(lines)):
            line = lines[index]
            if _section_end(line):
                break
            if _skip(line):
                continue
            match = re.match(r"^  -\s*(?P<value>.+?)\s*$", line)
            if not match:
                raise SetupError(f"Malformed skill_manifests entry at line {index + 1}: {line}")
            patterns.append(_scalar(match.group("value")))
    skills_indexes = [index for index, line in enumerate(lines) if re.match(r"^skills:\s*$", line, re.IGNORECASE)]
    if len(skills_indexes) != 1:
        raise SetupError("The repository manifest must contain exactly one top-level skills list.")

    raw_entries: list[dict[str, str | None]] = []
    current: dict[str, str | None] | None = None
    for index in range(skills_indexes[0] + 1, len(lines)):
        line = lines[index]
        if _section_end(line):
            break
        if _skip(line):
            continue
        name_match = re.match(r"^  - name:\s*(?P<value>.+?)\s*$", line)
        if name_match:
            if current is not None:
                raw_entries.append(current)
            current = {"name": _scalar(name_match.group("value")), "path": None, "status": None}
            continue
        field_match = re.match(r"^    (?P<field>[A-Za-z][A-Za-z0-9_-]*):\s*(?P<value>.+?)\s*$", line)
        if current is None or not field_match:
            raise SetupError(f"Malformed manifest skills entry at line {index + 1}: {line}")
        field_name = field_match.group("field")
        if field_name not in ("path", "status"):
            raise SetupError(f"Unknown manifest skill field '{field_name}' at line {index + 1}.")
        if current[field_name] is not None:
            raise SetupError(f"Duplicate manifest skill field '{field_name}' at line {index + 1}.")
        current[field_name] = _scalar(field_match.group("value"))
    if current is not None:
        raw_entries.append(current)
    if not raw_entries:
        raise SetupError("The repository manifest skills list is empty.")

    skills_root = normalize(os.path.join(repository_path, ".agents", "skills"))
    seen_names: set[str] = set()
    seen_paths: set[str] = set()
    entries: list[SkillEntry] = []
    for raw in raw_entries:
        if raw["path"] is None or raw["status"] is None:
            raise SetupError(f"Manifest skill '{raw['name']}' must declare exactly name, path, and status.")
        name = str(raw["name"])
        relative_path = str(raw["path"]).replace("\\", "/")
        status = str(raw["status"])
        if not is_skill_name(name):
            raise SetupError(f"Manifest skill name is invalid: {name}")
        if status != SUPPORTED_STATUS:
            raise SetupError(f"Manifest skill '{name}' has unsupported status '{status}'.")
        if _is_rooted(relative_path):
            raise SetupError(f"Manifest skill path must be repository-relative: {relative_path}")
        if _is_unsafe_relative(relative_path):
            raise SetupError(f"Manifest skill path is unsafe: {relative_path}")
        if fold(name) in seen_names:
            raise SetupError(f"Duplicate manifest skill name: {name}")
        if fold(relative_path) in seen_paths:
            raise SetupError(f"Duplicate manifest skill path: {relative_path}")
        source_path = normalize(os.path.join(repository_path, *relative_path.split("/")))
        if not lexically_within(source_path, skills_root):
            raise SetupError(f"Manifest skill path is outside .agents/skills: {relative_path}")
        if os.path.basename(source_path) != name:
            raise SetupError(f"Manifest skill name '{name}' does not match its directory '{relative_path}'.")
        entry = SkillEntry(name=name, relative_path=relative_path, source_path=source_path)
        if require_sources:
            _check_source(entry, repository_path)
        seen_names.add(fold(name))
        seen_paths.add(fold(relative_path))
        entries.append(entry)

    repository_root = normalize(repository_path)
    extension_paths: list[str] = []
    for pattern in patterns:
        normalized_pattern = pattern.replace("\\", "/")
        if _is_rooted(normalized_pattern):
            raise SetupError(f"Manifest extension glob must be repository-relative: {normalized_pattern}")
        if _is_unsafe_relative(normalized_pattern):
            raise SetupError(f"Manifest extension glob is unsafe: {normalized_pattern}")
        # Only the pattern is a glob: a root such as `repo [1]` is matched literally.
        candidate = os.path.join(glob.escape(repository_root), *normalized_pattern.split("/"))
        matches = sorted((path for path in glob.glob(candidate) if os.path.isfile(path)), key=lambda path: fold(normalize(path)))
        for match in matches:
            resolved = normalize(match)
            if not lexically_within(resolved, repository_root):
                raise SetupError(f"Manifest extension is outside the repository: {resolved}")
            if any(fold(resolved) == fold(existing) for existing in extension_paths):
                continue
            extension_paths.append(resolved)

    for extension_path in extension_paths:
        for entry in parse_manifest(extension_path, repository_path, require_sources, skip_extensions=True):
            if fold(entry.name) in seen_names:
                raise SetupError(f"Duplicate manifest skill name: {entry.name}")
            if fold(entry.relative_path) in seen_paths:
                raise SetupError(f"Duplicate manifest skill path: {entry.relative_path}")
            seen_names.add(fold(entry.name))
            seen_paths.add(fold(entry.relative_path))
            entries.append(entry)
    return entries


def _tree_lines(
    root: str,
    exclude_name: str | None,
    overrides: dict[str, str] | None,
    include_bytecode: bool = False,
):
    if not os.path.isdir(root):
        raise SetupError(f"Tree root does not exist: {root}")
    if is_link(root):
        raise SetupError(f"Tree contains a symbolic link or junction: {root}")
    normalized_root = normalize(root)
    files: list[tuple[str, str]] = []
    for path, is_dir in _walk_entries(normalized_root):
        if is_link(path):
            raise SetupError(f"Tree contains a symbolic link or junction: {path}")
        if is_dir:
            continue
        relative = os.path.relpath(path, normalized_root).replace(os.sep, "/")
        if exclude_name and "/" not in relative and same_name(relative, exclude_name):
            continue
        if not include_bytecode and is_bytecode_cache(relative):
            continue
        files.append((relative, path))
    folded_overrides = {fold(key): value for key, value in (overrides or {}).items()}
    lines: dict[str, str] = {}
    for relative, path in files:
        override = folded_overrides.get(fold(relative))
        if override is not None:
            lines[relative] = f"{relative}\0{len(override.encode('utf-8'))}\0{sha256_text(override)}"
        else:
            lines[relative] = f"{relative}\0{os.path.getsize(path)}\0{sha256_file(path)}"
    return lines


def _digest(lines: dict[str, str], order: list[str]) -> str:
    return sha256_text("\n".join(lines[relative] for relative in order))


def tree_digest(
    root: str,
    exclude_name: str | None = MARKER_NAME,
    overrides: dict[str, str] | None = None,
    include_bytecode: bool = False,
) -> tuple[str, int]:
    """Return the canonical (ordinal path order) tree digest and the file count."""
    lines = _tree_lines(root, exclude_name, overrides, include_bytecode)
    return _digest(lines, sorted(lines)), len(lines)


def _windows_compare():
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    compare = kernel32.CompareStringEx
    compare.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.LPCWSTR,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    compare.restype = ctypes.c_int
    norm_ignore_case = 0x1

    def cmp(left: str, right: str) -> int:
        result = compare(None, norm_ignore_case, left, -1, right, -1, None, None, None)
        if result == 0:
            raise OSError(ctypes.get_last_error(), "CompareStringEx failed")
        return result - 2

    return cmp


def _legacy_digest(lines: dict[str, str]) -> str:
    return _digest(lines, sorted(lines, key=functools.cmp_to_key(_windows_compare())))


def legacy_tree_digest(
    root: str,
    exclude_name: str | None = MARKER_NAME,
    include_bytecode: bool = False,
) -> str | None:
    """Return the digest in the PowerShell setup's order on Windows, or None elsewhere.

    PowerShell `Sort-Object` orders the relative paths with the user's culture,
    ignoring case; `CompareStringEx` with `NORM_IGNORECASE` reproduces it.
    """
    if not IS_WINDOWS:
        return None
    return _legacy_digest(_tree_lines(root, exclude_name, None, include_bytecode))


def digest_matches_recorded(root: str, recorded: str, canonical: str | None = None) -> bool:
    """Return whether a managed copy still matches the digest recorded in its marker.

    A copy installed before mirrors left out bytecode caches may hold copied
    caches that its recorded digest covers; it is unmodified too.
    """
    if not recorded:
        return False
    if canonical is None:
        canonical, _ = tree_digest(root)
    if canonical == recorded or legacy_tree_digest(root) == recorded:
        return True
    lines = _tree_lines(root, MARKER_NAME, None, include_bytecode=True)
    if not any(is_bytecode_cache(relative) for relative in lines):
        return False
    if _digest(lines, sorted(lines)) == recorded:
        return True
    return IS_WINDOWS and _legacy_digest(lines) == recorded


def claude_effort_map(repository_path: str) -> dict[str, str]:
    """Read the route effort levels of .agents/routing.json, keyed by case-folded owner skill."""
    routing_path = os.path.join(repository_path, ".agents", "routing.json")
    if not os.path.isfile(routing_path):
        return {}
    routing = read_json_file(routing_path)
    routes = routing.get("routes") if isinstance(routing, dict) else None
    if not isinstance(routes, list):
        raise SetupError(".agents/routing.json must contain a routes list.")
    efforts: dict[str, str] = {}
    for route in routes:
        if not isinstance(route, dict) or "claudeEffort" not in route:
            continue
        route_id = _as_text(route.get("id"))
        owner = _as_text(route.get("ownerSkill"))
        effort = _as_text(route["claudeEffort"])
        if effort not in CLAUDE_EFFORT_LEVELS:
            raise SetupError(
                f"Route '{route_id}' in .agents/routing.json has an unsupported claudeEffort '{effort}'. "
                f"Use one of: {', '.join(CLAUDE_EFFORT_LEVELS)}."
            )
        if not is_skill_name(owner):
            raise SetupError(f"Route '{route_id}' in .agents/routing.json has an invalid ownerSkill '{owner}'.")
        key = fold(owner)
        if key in efforts and efforts[key] != effort:
            raise SetupError(f"Routes in .agents/routing.json give owner skill '{owner}' conflicting claudeEffort levels.")
        efforts[key] = effort
    defaults = routing.get("skillEfforts", {})
    if not isinstance(defaults, dict):
        raise SetupError(".agents/routing.json skillEfforts must be a mapping.")
    for owner, effort in defaults.items():
        if not isinstance(owner, str) or not is_skill_name(owner):
            raise SetupError(f"Invalid skillEfforts skill name: {owner!r}.")
        if not isinstance(effort, str) or effort not in CLAUDE_EFFORT_LEVELS:
            raise SetupError(f"Unsupported skillEfforts level for '{owner}': {effort!r}.")
        key = fold(owner)
        if key in efforts:
            raise SetupError(f"Skill '{owner}' declares effort in both routes and skillEfforts.")
        efforts[key] = effort
    return efforts


def claude_model_map(repository_path: str) -> dict[str, str]:
    """Read the `skillModels` mapping of .agents/routing.json, keyed by case-folded skill."""
    routing_path = os.path.join(repository_path, ".agents", "routing.json")
    if not os.path.isfile(routing_path):
        return {}
    routing = read_json_file(routing_path)
    models = routing.get("skillModels", {}) if isinstance(routing, dict) else {}
    if not isinstance(models, dict):
        raise SetupError(".agents/routing.json skillModels must be a mapping.")
    result: dict[str, str] = {}
    for owner, model in models.items():
        if not isinstance(owner, str) or not is_skill_name(owner):
            raise SetupError(f"Invalid skillModels skill name: {owner!r}.")
        if not isinstance(model, str) or model not in CLAUDE_MODELS:
            raise SetupError(f"Unsupported skillModels model for '{owner}': {model!r}. Use one of: {', '.join(CLAUDE_MODELS)}.")
        key = fold(owner)
        if key in result:
            raise SetupError(f"Skill '{owner}' declares its model twice in skillModels.")
        result[key] = model
    return result


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "True" if value else "False"
    return str(value)


def claude_effort_text(skill_path: str, effort: str | None, model: str | None = None) -> str:
    """Return SKILL.md text with `effort: <level>` then `model: <alias>` added before the frontmatter's closing delimiter.

    Each line is added only when its value is given.
    """
    with open(skill_path, "rb") as handle:
        data = handle.read()
    if data.startswith(b"\xef\xbb\xbf"):
        raise SetupError(f"Cannot add a Claude effort to '{skill_path}': the file starts with a byte-order mark.")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SetupError(f"Cannot add a Claude effort to '{skill_path}': the file is not valid UTF-8.") from None
    opening = re.match(r"---(\r?\n)", text)
    if not opening:
        raise SetupError(f"Cannot add a Claude effort to '{skill_path}': it has no YAML frontmatter.")
    closing = re.compile(r"^---\r?$", re.MULTILINE).search(text, opening.end())
    if not closing:
        raise SetupError(f"Cannot add a Claude effort to '{skill_path}': its YAML frontmatter is not closed.")
    frontmatter = text[opening.end():closing.start()]
    if effort is not None and re.search(r"^effort[ \t]*:", frontmatter, re.MULTILINE):
        raise SetupError(f"Cannot add a Claude effort to '{skill_path}': its frontmatter already declares effort.")
    if model is not None and re.search(r"^model[ \t]*:", frontmatter, re.MULTILINE):
        raise SetupError(f"Cannot add a Claude model to '{skill_path}': its frontmatter already declares model.")
    newline = opening.group(1)
    added = "".join(f"{key}: {value}{newline}" for key, value in (("effort", effort), ("model", model)) if value is not None)
    return text[:closing.start()] + added + text[closing.start():]


def claude_native_entries(entries: list[SkillEntry], repository_path: str, enabled: bool) -> list[SkillEntry]:
    """Return the Claude-native entries, projecting each skill's routed effort and model when enabled."""
    if not enabled:
        return list(entries)
    efforts = claude_effort_map(repository_path)
    models = claude_model_map(repository_path)
    declared = {fold(entry.name) for entry in entries}
    for owner in sorted(efforts):
        if owner not in declared:
            raise SetupError(
                f"Owner skill '{owner}' has a claudeEffort in .agents/routing.json but is not declared in the manifest."
            )
    for owner in sorted(models):
        if owner not in declared:
            raise SetupError(
                f"Skill '{owner}' has a skillModels entry in .agents/routing.json but is not declared in the manifest."
            )
    native: list[SkillEntry] = []
    for entry in entries:
        effort = efforts.get(fold(entry.name))
        model = models.get(fold(entry.name))
        if effort is None and model is None:
            native.append(entry)
            continue
        text = claude_effort_text(os.path.join(entry.source_path, "SKILL.md"), effort, model)
        digest, _ = tree_digest(entry.source_path, overrides={"SKILL.md": text})
        native.append(
            SkillEntry(
                name=entry.name,
                relative_path=entry.relative_path,
                source_path=entry.source_path,
                tree_sha256=digest,
                skill_effort=effort,
                skill_model=model,
                skill_text=text,
                skill_sha256=sha256_text(text),
            )
        )
    return native
