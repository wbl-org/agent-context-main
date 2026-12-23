#!/usr/bin/env python3
"""Generate and verify deterministic content locks for mirrored ChatGPT skills."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import yaml

# Some callers load this module directly by its file path.
_SCRIPTS_DIRECTORY = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIRECTORY not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIRECTORY)

from script_helpers import CommandExecutableNotFound, ProcessTreeCleanupError, run_bounded  # noqa: E402

ALGORITHM = "sha256-tree-v1"
DEFAULT_MANIFEST = ".agents/manifest.yaml"
DEFAULT_LOCK = ".agents/skill-sync-lock.json"
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_UI_INTERFACE_KEYS = {
    "display_name",
    "short_description",
    "icon_small",
    "icon_large",
    "brand_color",
}
RUNTIME_PROFILES = ("default", "claude-local")
_OPENAI_METADATA_PATH = "agents/openai.yaml"
_IMAGE_SUFFIXES = {".svg", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp"}
DEFAULT_ROUTING = ".agents/routing.json"
_INSTALLER_MARKER_PATH = ".agent-context-managed.json"
_BYTECODE_CACHE_DIRECTORY = "__pycache__"
_BYTECODE_SUFFIXES = {".pyc", ".pyo"}
CLAUDE_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
_FRONTMATTER_OPENING_RE = re.compile(r"---(\r?\n)")
_FRONTMATTER_CLOSING_RE = re.compile(r"^---\r?$", re.MULTILINE)
_FRONTMATTER_EFFORT_RE = re.compile(r"^effort[ \t]*:", re.MULTILINE)
CLAUDE_MODELS = ("haiku", "sonnet", "opus")
_FRONTMATTER_MODEL_RE = re.compile(r"^model[ \t]*:", re.MULTILINE)


class VerificationError(RuntimeError):
    """Raised when repository skill synchronization cannot be proven."""


@dataclass(frozen=True)
class SkillEntry:
    name: str
    path: str
    status: str


def is_repository_skill_path(path: str) -> bool:
    """Recognize the entire reserved private subtree, including malformed layouts."""
    normalized = path.replace("\\", "/").casefold()
    root = ".agents/skills/repositories"
    return normalized == root or normalized.startswith(root + "/")


def select_global_skills(entries: list[SkillEntry], repository_root: Path) -> list[SkillEntry]:
    """Select the core catalog plus exact, locally opted-in repository scopes."""
    result = subprocess.run(
        ["git", "-C", str(repository_root), "config", "--local", "--get-all", "agentcontext.globalSkillScope"],
        capture_output=True, text=True, check=False,
    )
    values = result.stdout.splitlines()
    if result.returncode == 1 and not values and not result.stderr:
        values = []
    elif result.returncode != 0:
        raise VerificationError("Could not read local agentcontext.globalSkillScope configuration.")
    if any(re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", value) is None for value in values):
        raise VerificationError("agentcontext.globalSkillScope must contain exact owner/repository values.")
    scopes = {value.lower() for value in values}
    selected = []
    for entry in entries:
        match = re.fullmatch(
            r"\.agents/skills/repositories/([A-Za-z0-9._-]+)__([A-Za-z0-9._-]+)/[^/]+",
            entry.path.replace("\\", "/"),
        )
        if match is None:
            if is_repository_skill_path(entry.path):
                raise VerificationError(f"Malformed repository-scoped skill path: {entry.path}")
            selected.append(entry)
        elif f"{match[1]}/{match[2]}".lower() in scopes:
            selected.append(entry)
    return selected


def _strip_scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _parse_manifest_file(
    path: Path,
) -> tuple[dict[str, str], list[SkillEntry], list[str]]:
    """Parse one file from the repository's deliberately small YAML subset."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError as exc:
        raise VerificationError(f"Manifest not found: {path}") from exc

    sync: dict[str, str] = {}
    skills: list[SkillEntry] = []
    skill_manifests: list[str] = []
    section: str | None = None
    current: dict[str, str] | None = None

    def finish_current() -> None:
        nonlocal current
        if current is None:
            return
        missing = [key for key in ("name", "path", "status") if not current.get(key)]
        if missing:
            raise VerificationError(
                f"Malformed skill entry in {path}: missing {', '.join(missing)}"
            )
        skills.append(
            SkillEntry(
                name=current["name"],
                path=current["path"].replace("\\", "/"),
                status=current["status"],
            )
        )
        current = None

    for line_number, raw in enumerate(lines, start=1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw.startswith(" "):
            finish_current()
            key, sep, value = raw.partition(":")
            if not sep:
                raise VerificationError(f"Malformed manifest line {line_number}: {raw}")
            section = key.strip()
            if section not in {
                "version",
                "context",
                "mirror",
                "sync",
                "skill_manifests",
                "skill_groups",
                "skills",
            }:
                section = None
            continue

        if section == "sync" and raw.startswith("  ") and not raw.startswith("    "):
            key, sep, value = raw.strip().partition(":")
            if not sep:
                raise VerificationError(f"Malformed sync line {line_number}: {raw}")
            sync[key] = _strip_scalar(value)
            continue

        if section == "skills":
            stripped = raw.strip()
            if stripped.startswith("- "):
                finish_current()
                current = {}
                key, sep, value = stripped[2:].partition(":")
                if not sep:
                    raise VerificationError(f"Malformed skill line {line_number}: {raw}")
                current[key.strip()] = _strip_scalar(value)
            elif current is not None:
                key, sep, value = stripped.partition(":")
                if not sep:
                    raise VerificationError(f"Malformed skill line {line_number}: {raw}")
                current[key.strip()] = _strip_scalar(value)
            else:
                raise VerificationError(f"Skill field without entry at line {line_number}")
            continue

        if section == "skill_manifests":
            stripped = raw.strip()
            if not stripped.startswith("- "):
                raise VerificationError(
                    f"Malformed skill manifest line {line_number}: {raw}"
                )
            skill_manifests.append(_strip_scalar(stripped[2:]))

    finish_current()

    if not skills:
        raise VerificationError(f"Manifest contains no skills: {path}")

    return sync, skills, skill_manifests


def _manifest_extension_paths(path: Path, patterns: list[str]) -> list[Path]:
    """Resolve generic extension globs inside the repository containing the root manifest."""
    repository_root = path.parent.parent.resolve()
    extensions: list[Path] = []
    seen: set[Path] = set()
    for pattern in patterns:
        normalized = pattern.replace("\\", "/").strip("/")
        segments = normalized.split("/")
        if (
            Path(normalized).is_absolute()
            or ":" in normalized
            or not segments
            or any(segment in {"", ".", ".."} for segment in segments)
        ):
            raise VerificationError(f"Manifest extension glob is unsafe: {pattern}")
        matches = sorted(repository_root.glob(normalized), key=lambda item: item.as_posix())
        if not matches:
            continue
        for match in matches:
            resolved = match.resolve()
            try:
                resolved.relative_to(repository_root)
            except ValueError as exc:
                raise VerificationError(
                    f"Manifest extension escapes repository root: {match}"
                ) from exc
            if not resolved.is_file():
                raise VerificationError(f"Manifest extension is not a file: {match}")
            if resolved not in seen:
                seen.add(resolved)
                extensions.append(resolved)
    return extensions


def parse_manifest(path: Path) -> tuple[dict[str, str], list[SkillEntry]]:
    """Parse the generic manifest plus every declared protected extension."""
    sync, skills, patterns = _parse_manifest_file(path)
    for extension in _manifest_extension_paths(path, patterns):
        extension_sync, extension_skills, nested_patterns = _parse_manifest_file(extension)
        if extension_sync:
            raise VerificationError(
                f"Manifest extension must not redefine sync settings: {extension}"
            )
        if nested_patterns:
            raise VerificationError(
                f"Manifest extension must not declare nested extensions: {extension}"
            )
        skills.extend(extension_skills)

    seen_names: set[str] = set()
    seen_paths: set[str] = set()
    for entry in skills:
        if not _NAME_RE.fullmatch(entry.name):
            raise VerificationError(f"Invalid skill name: {entry.name}")
        name_key = entry.name.casefold()
        path_key = entry.path.casefold()
        if name_key in seen_names:
            raise VerificationError(f"Duplicate skill name: {entry.name}")
        if path_key in seen_paths:
            raise VerificationError(f"Duplicate skill path: {entry.path}")
        seen_names.add(name_key)
        seen_paths.add(path_key)

    return sync, skills


def _regular_files(root: Path) -> list[Path]:
    if not root.is_dir():
        raise VerificationError(f"Skill directory does not exist: {root}")
    files: list[Path] = []
    for path in root.rglob("*"):
        if _is_link_or_reparse(path):
            raise VerificationError(
                f"Symbolic links and reparse points are not allowed in mirrored skills: {path}"
            )
        # Python writes bytecode caches next to a skill script whenever a test or
        # tool imports it with bytecode writing on. They are regenerated, never
        # committed, and excluded from skill packages, so they are not skill content.
        # Links are still rejected first, so a cache name cannot hide one.
        if _BYTECODE_CACHE_DIRECTORY in path.relative_to(root).parts or path.suffix.lower() in _BYTECODE_SUFFIXES:
            continue
        if path.is_file():
            files.append(path)
        elif not path.is_dir():
            raise VerificationError(f"Unsupported filesystem entry: {path}")
    files.sort(key=lambda item: item.relative_to(root).as_posix())
    return files


def inventory(root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for path in _regular_files(root):
        relative = path.relative_to(root).as_posix()
        result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def _git_blob_object_id(content: bytes, algorithm: str) -> str:
    """Return the Git object identity for one candidate blob byte sequence."""
    digest = hashlib.new(algorithm)
    digest.update(f"blob {len(content)}\0".encode("ascii"))
    digest.update(content)
    return digest.hexdigest()


def _bounded_git(command: list[str], *, input_data: str | None = None) -> subprocess.CompletedProcess:
    try:
        return run_bounded(command, input_data=input_data)
    except subprocess.TimeoutExpired as exc:
        raise VerificationError(f"Git timed out after {exc.timeout} seconds during skill verification") from exc
    except ProcessTreeCleanupError as exc:
        raise VerificationError(f"Git process-tree cleanup failed during skill verification: {exc}") from exc
    except CommandExecutableNotFound:
        raise
    except OSError as exc:
        raise VerificationError(f"Git command infrastructure failed during skill verification: {exc}") from exc


def git_clean_inventory(repository_root: Path, root: Path) -> dict[str, str]:
    """Hash the bytes Git would persist while tolerating Windows CRLF worktrees."""
    return git_clean_inventories(repository_root, [root])[0]


def git_clean_inventories(
    repository_root: Path, roots: list[Path]
) -> list[dict[str, str]]:
    """Return `git_clean_inventory` for several roots with one Git clean-filter batch.

    Resolving the repository and hashing every file through a single
    `hash-object --stdin-paths` keeps the Git process count constant instead of
    three processes per skill.
    """
    files_by_root = [_regular_files(root) for root in roots]
    try:
        top_level_result = _bounded_git(
            ["git", "-C", os.fspath(repository_root), "rev-parse", "--show-toplevel"],
        )
    except CommandExecutableNotFound:
        return [inventory(root) for root in roots]
    if top_level_result.returncode != 0:
        return [inventory(root) for root in roots]
    top_level = Path(top_level_result.stdout.strip()).resolve()
    if top_level != repository_root.resolve():
        return [inventory(root) for root in roots]

    files = [path for root_files in files_by_root for path in root_files]
    # Compare canonical forms only: the caller may spell the root as an alias (for
    # example an 8.3 short name) while the skill files may already be resolved.
    repository_paths = [path.resolve().relative_to(top_level).as_posix() for path in files]
    if any("\n" in path or "\r" in path for path in repository_paths):
        raise VerificationError("Skill file paths containing newlines are not supported")
    object_format_result = _bounded_git(
        ["git", "-C", os.fspath(repository_root), "rev-parse", "--show-object-format"],
    )
    if object_format_result.returncode != 0:
        message = (
            "Unable to resolve the Git object format for skill locking "
            f"(git rev-parse --show-object-format exited with {object_format_result.returncode})"
        )
        stderr = object_format_result.stderr.strip()
        if stderr:
            message += f": {stderr}"
        raise VerificationError(message)
    object_format = object_format_result.stdout.strip()
    if object_format not in hashlib.algorithms_available:
        raise VerificationError(f"Unsupported Git object format for skill locking: {object_format}")
    # Git reads and prints paths as UTF-8, whatever the locale's code page.
    filtered_result = _bounded_git(
        ["git", "-C", os.fspath(repository_root), "hash-object", "--stdin-paths"],
        input_data="".join(f"{path}\n" for path in repository_paths),
    )
    if filtered_result.returncode != 0:
        message = filtered_result.stderr.strip()
        raise VerificationError(message or "Unable to apply Git clean filters to skill files")
    filtered_ids = filtered_result.stdout.splitlines()
    if len(filtered_ids) != len(files):
        raise VerificationError("Git clean-filter inventory count does not match skill files")

    canonical_hashes: list[str] = []
    for path, repository_path, filtered_id in zip(
        files, repository_paths, filtered_ids, strict=True
    ):
        raw = path.read_bytes()
        normalized = raw.replace(b"\r\n", b"\n")
        if filtered_id == _git_blob_object_id(raw, object_format):
            canonical = raw
        elif filtered_id == _git_blob_object_id(normalized, object_format):
            canonical = normalized
        else:
            raise VerificationError(
                "Unsupported Git clean-filter transformation for skill file: "
                f"{repository_path}"
            )
        canonical_hashes.append(hashlib.sha256(canonical).hexdigest())

    results: list[dict[str, str]] = []
    position = 0
    for root, root_files in zip(roots, files_by_root, strict=True):
        result: dict[str, str] = {}
        for path in root_files:
            result[path.relative_to(root).as_posix()] = canonical_hashes[position]
            position += 1
        results.append(result)
    return results


def tree_digest(items: dict[str, str]) -> str:
    digest = hashlib.sha256()
    for relative in sorted(items):
        digest.update(b"file\0")
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(bytes.fromhex(items[relative]))
    return f"{ALGORITHM}:{digest.hexdigest()}"


def _resolve_inside(repository_root: Path, relative: str, expected_root: Path) -> Path:
    normalized = relative.replace("\\", "/")
    segments = normalized.split("/")
    if (
        Path(normalized).is_absolute()
        or ":" in normalized
        or not segments
        or any(segment in {"", ".", ".."} for segment in segments)
    ):
        raise VerificationError(f"Manifest skill path is unsafe: {relative}")
    resolved = repository_root.joinpath(*segments).resolve()
    expected = expected_root.resolve()
    try:
        resolved.relative_to(expected)
    except ValueError as exc:
        raise VerificationError(f"Manifest skill path escapes {expected_root}: {relative}") from exc
    return resolved


def _is_link_or_reparse(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if is_junction is not None and is_junction():
        return True
    try:
        attributes = getattr(path.lstat(), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _reject_reparse_components(path: Path, root: Path) -> None:
    root_absolute = root.absolute()
    path_absolute = path.absolute()
    try:
        relative = path_absolute.relative_to(root_absolute)
    except ValueError as exc:
        raise VerificationError(f"Manifest skill path escapes {root}: {path}") from exc

    current = root_absolute
    if _is_link_or_reparse(current):
        raise VerificationError(
            f"Symbolic links and reparse points are not allowed under .agents/skills: {current}"
        )
    for segment in relative.parts:
        current /= segment
        if _is_link_or_reparse(current):
            raise VerificationError(
                f"Symbolic links and reparse points are not allowed under .agents/skills: {current}"
            )


def _discover_skill_roots(skills_root: Path) -> set[str]:
    discovered: set[str] = set()
    pending = [skills_root]
    while pending:
        directory = pending.pop()
        for child in directory.iterdir():
            if _is_link_or_reparse(child):
                raise VerificationError(
                    f"Symbolic links and reparse points are not allowed under .agents/skills: {child}"
                )
            if child.is_dir():
                pending.append(child)
            elif child.is_file():
                if child.name == "SKILL.md":
                    discovered.add(child.parent.relative_to(skills_root).as_posix().casefold())
            else:
                raise VerificationError(f"Unsupported filesystem entry: {child}")
    return discovered


def build_lock(repository_root: Path, manifest_path: Path) -> dict[str, object]:
    sync, entries = parse_manifest(manifest_path)
    expected_algorithm = sync.get("digest_algorithm", ALGORITHM)
    if expected_algorithm != ALGORITHM:
        raise VerificationError(
            f"Unsupported digest algorithm in manifest: {expected_algorithm}; expected {ALGORITHM}"
        )

    skills_root_path = repository_root / ".agents" / "skills"
    if not skills_root_path.is_dir():
        raise VerificationError(f"Skills root does not exist: {skills_root_path}")
    _reject_reparse_components(skills_root_path, skills_root_path)
    skills_root = skills_root_path.resolve()
    declared_skill_roots: set[str] = set()
    sources: list[Path] = []

    for entry in entries:
        source_path = repository_root.joinpath(*entry.path.split("/"))
        _reject_reparse_components(source_path, skills_root_path)
        source = _resolve_inside(repository_root, entry.path, skills_root)
        if source.name.casefold() != entry.name.casefold():
            raise VerificationError(
                f"Manifest name/path mismatch: {entry.name} -> {entry.path}"
            )
        if not (source / "SKILL.md").is_file():
            raise VerificationError(f"Skill has no SKILL.md: {entry.path}")
        declared_skill_roots.add(source.relative_to(skills_root).as_posix().casefold())
        sources.append(source)

    lock_entries: list[dict[str, object]] = []
    inventories = git_clean_inventories(repository_root, sources)
    for entry, files in zip(entries, inventories, strict=True):
        lock_entries.append(
            {
                "name": entry.name,
                "path": entry.path,
                "status": entry.status,
                "fileCount": len(files),
                "digest": tree_digest(files),
            }
        )

    actual_skill_roots = _discover_skill_roots(skills_root)
    extras = sorted(actual_skill_roots - declared_skill_roots)
    missing = sorted(declared_skill_roots - actual_skill_roots)
    if extras:
        raise VerificationError(f"Unlisted skill directories containing SKILL.md: {', '.join(extras)}")
    if missing:
        raise VerificationError(f"Missing skill directories: {', '.join(missing)}")

    lock_entries.sort(key=lambda item: str(item["name"]).casefold())
    return {
        "schemaVersion": 1,
        "algorithm": ALGORITHM,
        "manifestPath": manifest_path.relative_to(repository_root).as_posix(),
        "skills": lock_entries,
    }


def canonical_json(data: object) -> bytes:
    return (json.dumps(data, indent=2, ensure_ascii=False, sort_keys=False) + "\n").encode(
        "utf-8"
    )


def verify_lock(expected: dict[str, object], lock_path: Path) -> str:
    try:
        raw = lock_path.read_bytes()
    except FileNotFoundError as exc:
        raise VerificationError(f"Skill sync lock not found: {lock_path}") from exc
    try:
        actual = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise VerificationError(f"Invalid skill sync lock JSON: {lock_path}: {exc}") from exc
    expected_bytes = canonical_json(expected)
    if raw != expected_bytes:
        normalized_raw = raw.replace(b"\r\n", b"\n")
        if normalized_raw == expected_bytes:
            return hashlib.sha256(expected_bytes).hexdigest()
        if actual == expected:
            raise VerificationError(
                f"Skill sync lock is semantically correct but not canonically formatted: {lock_path}"
            )
        raise VerificationError(f"Skill sync lock does not match mirrored skill content: {lock_path}")
    return hashlib.sha256(raw).hexdigest()


def _load_openai_metadata(path: Path) -> dict[str, object] | None:
    if not path.is_file():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return None
    return data if isinstance(data, dict) else None


def _operational_openai_metadata(data: dict[str, object] | None) -> dict[str, object] | None:
    if data is None:
        return None
    normalized = dict(data)
    interface = normalized.get("interface")
    if isinstance(interface, dict):
        normalized_interface = {
            key: value for key, value in interface.items() if key not in _UI_INTERFACE_KEYS
        }
        normalized["interface"] = normalized_interface
    return normalized


def _icon_paths(data: dict[str, object] | None) -> set[str]:
    if data is None:
        return set()
    interface = data.get("interface")
    if not isinstance(interface, dict):
        return set()
    result: set[str] = set()
    for key in ("icon_small", "icon_large"):
        value = interface.get(key)
        if isinstance(value, str) and value.strip():
            candidate = Path(value.strip())
            if not candidate.is_absolute() and ".." not in candidate.parts:
                result.add(candidate.as_posix())
    return result


def _classify_runtime_differences(
    mirror: Path, other: Path, differing: list[str]
) -> tuple[list[str], list[str]]:
    if not differing:
        return [], []

    mirror_openai = _load_openai_metadata(mirror / "agents" / "openai.yaml")
    other_openai = _load_openai_metadata(other / "agents" / "openai.yaml")
    icon_paths = _icon_paths(mirror_openai) | _icon_paths(other_openai)
    ui_only: set[str] = set()

    if "agents/openai.yaml" in differing:
        if (
            mirror_openai is not None
            and other_openai is not None
            and _operational_openai_metadata(mirror_openai)
            == _operational_openai_metadata(other_openai)
        ):
            ui_only.add("agents/openai.yaml")

    ui_only.update(path for path in differing if path in icon_paths)
    blocking = sorted(set(differing) - ui_only)
    return blocking, sorted(ui_only)


def _claude_ignored_paths(mirror: Path, differing: list[str]) -> set[str]:
    """Return differing paths that a Claude runtime never reads.

    Claude loads SKILL.md and the files it references; OpenAI product metadata
    and image assets that no operational file mentions are packaging leftovers
    (claude.ai uploads drop them), so they must not count as drift.
    """
    operational_text = []
    for path in _regular_files(mirror):
        relative = path.relative_to(mirror).as_posix()
        if relative == _OPENAI_METADATA_PATH or path.suffix.lower() in _IMAGE_SUFFIXES:
            continue
        operational_text.append(path.read_bytes().decode("utf-8", errors="ignore"))
    corpus = "\n".join(operational_text)

    ignored: set[str] = set()
    for relative in differing:
        if relative == _OPENAI_METADATA_PATH:
            ignored.add(relative)
            continue
        candidate = Path(relative)
        if (
            candidate.parts[:1] == ("assets",)
            and candidate.suffix.lower() in _IMAGE_SUFFIXES
            and relative not in corpus
            and candidate.name not in corpus
        ):
            ignored.add(relative)
    return ignored


def claude_effort_map(repository_root: Path) -> dict[str, str]:
    """Return the route effort levels of the routing registry, keyed by lowercase owner skill.

    A missing registry yields an empty map. An unsupported level, an invalid owner
    name, or two routes giving one owner skill different levels raise, matching the
    fail-closed setup installer that projects these levels into Claude-native copies.
    """
    routing_path = repository_root / DEFAULT_ROUTING
    if not routing_path.is_file():
        return {}
    try:
        routing = json.loads(routing_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VerificationError(f"Cannot read {DEFAULT_ROUTING}: {exc}") from exc
    routes = routing.get("routes") if isinstance(routing, dict) else None
    if not isinstance(routes, list):
        raise VerificationError(f"{DEFAULT_ROUTING} must contain a routes list.")
    efforts: dict[str, str] = {}
    for route in routes:
        if not isinstance(route, dict) or "claudeEffort" not in route:
            continue
        route_id = route.get("id")
        owner = route.get("ownerSkill")
        effort = route["claudeEffort"]
        if effort not in CLAUDE_EFFORT_LEVELS:
            raise VerificationError(
                f"Route {route_id!r} in {DEFAULT_ROUTING} has an unsupported claudeEffort {effort!r}."
            )
        if not isinstance(owner, str) or not _NAME_RE.fullmatch(owner):
            raise VerificationError(f"Route {route_id!r} in {DEFAULT_ROUTING} has an invalid ownerSkill {owner!r}.")
        key = owner.casefold()
        if efforts.get(key, effort) != effort:
            raise VerificationError(
                f"Routes in {DEFAULT_ROUTING} give owner skill {owner!r} conflicting claudeEffort levels."
            )
        efforts[key] = effort
    defaults = routing.get("skillEfforts", {})
    if not isinstance(defaults, dict):
        raise VerificationError(f"{DEFAULT_ROUTING} skillEfforts must be a mapping.")
    for owner, effort in defaults.items():
        if not isinstance(owner, str) or not _NAME_RE.fullmatch(owner):
            raise VerificationError(f"Invalid skillEfforts skill name: {owner!r}.")
        if not isinstance(effort, str) or effort not in CLAUDE_EFFORT_LEVELS:
            raise VerificationError(f"Unsupported skillEfforts level for {owner!r}: {effort!r}.")
        key = owner.casefold()
        if key in efforts:
            raise VerificationError(f"Skill {owner!r} declares effort in both routes and skillEfforts.")
        efforts[key] = effort
    return efforts


def claude_model_map(repository_root: Path) -> dict[str, str]:
    """Return the ``skillModels`` mapping of the routing registry, keyed by lowercase skill.

    A missing registry or mapping yields an empty map; an unsupported alias or an
    invalid skill name raises, matching the setup installer.
    """
    routing_path = repository_root / DEFAULT_ROUTING
    if not routing_path.is_file():
        return {}
    try:
        routing = json.loads(routing_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VerificationError(f"Cannot read {DEFAULT_ROUTING}: {exc}") from exc
    models = routing.get("skillModels", {}) if isinstance(routing, dict) else {}
    if not isinstance(models, dict):
        raise VerificationError(f"{DEFAULT_ROUTING} skillModels must be a mapping.")
    result: dict[str, str] = {}
    for owner, model in models.items():
        if not isinstance(owner, str) or not _NAME_RE.fullmatch(owner):
            raise VerificationError(f"Invalid skillModels skill name: {owner!r}.")
        if not isinstance(model, str) or model not in CLAUDE_MODELS:
            raise VerificationError(f"Unsupported skillModels model for {owner!r}: {model!r}.")
        key = owner.casefold()
        if key in result:
            raise VerificationError(f"Skill {owner!r} declares its model twice in skillModels.")
        result[key] = model
    return result


def project_claude_effort(content: bytes, effort: str | None, model: str | None = None) -> bytes:
    """Add ``effort: <level>`` then ``model: <alias>`` before the closing frontmatter delimiter of SKILL.md.

    This mirrors ``Get-ClaudeEffortSkillText`` in setup/shared/AgentContext.Setup.psm1
    byte for byte: each line is added only when its value is given, the file's
    newline style is kept and every other byte is unchanged. A byte-order mark, a
    missing or unclosed frontmatter block, or an existing ``effort`` or ``model`` key
    that would be added again raises instead of guessing.
    """
    if effort is None and model is None:
        raise VerificationError("No Claude effort or model to project.")
    if effort is not None and effort not in CLAUDE_EFFORT_LEVELS:
        raise VerificationError(f"Unsupported Claude effort level: {effort!r}")
    if model is not None and model not in CLAUDE_MODELS:
        raise VerificationError(f"Unsupported Claude model: {model!r}")
    if content.startswith(b"\xef\xbb\xbf"):
        raise VerificationError("SKILL.md starts with a byte-order mark.")
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise VerificationError(f"SKILL.md is not valid UTF-8: {exc}") from exc
    opening = _FRONTMATTER_OPENING_RE.match(text)
    if opening is None:
        raise VerificationError("SKILL.md has no YAML frontmatter.")
    closing = _FRONTMATTER_CLOSING_RE.search(text, opening.end())
    if closing is None:
        raise VerificationError("SKILL.md frontmatter is not closed.")
    if effort is not None and _FRONTMATTER_EFFORT_RE.search(text, opening.end(), closing.start()):
        raise VerificationError("SKILL.md frontmatter already declares effort.")
    if model is not None and _FRONTMATTER_MODEL_RE.search(text, opening.end(), closing.start()):
        raise VerificationError("SKILL.md frontmatter already declares model.")
    newline = opening.group(1)
    added = "".join(f"{key}: {value}{newline}" for key, value in (("effort", effort), ("model", model)) if value is not None)
    projected = text[: closing.start()] + added + text[closing.start() :]
    return projected.encode("utf-8")


def _is_installer_marker(other: Path) -> bool:
    """Return whether the copy holds the setup installer's managed-mirror marker."""
    try:
        marker = json.loads((other / _INSTALLER_MARKER_PATH).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return (
        isinstance(marker, dict)
        and marker.get("schemaVersion") == 1
        and isinstance(marker.get("treeSha256"), str)
        and isinstance(marker.get("relativePath"), str)
    )


def _claude_effort_projection_matches(mirror: Path, other: Path, effort: str | None, model: str | None = None) -> bool:
    """Return whether the other SKILL.md is exactly the setup's effort and model projection of the mirror."""
    if effort is None and model is None:
        return False
    other_skill = other / "SKILL.md"
    if not other_skill.is_file():
        return False
    try:
        expected = project_claude_effort((mirror / "SKILL.md").read_bytes(), effort, model)
    except VerificationError:
        return False
    return other_skill.read_bytes() == expected


def compare_root(
    entries: Iterable[SkillEntry],
    repository_root: Path,
    other_root: Path,
    runtime_profile: str = "default",
) -> list[dict[str, object]]:
    if runtime_profile not in RUNTIME_PROFILES:
        raise VerificationError(f"Unsupported runtime profile: {runtime_profile}")
    skills_root = (repository_root / ".agents" / "skills").resolve()
    comparisons: list[dict[str, object]] = []
    effort_map: dict[str, str] | None = None
    model_map: dict[str, str] | None = None
    for entry in sorted(entries, key=lambda item: item.name.casefold()):
        mirror = _resolve_inside(repository_root, entry.path, skills_root)
        other = other_root / entry.name
        mirror_inventory = inventory(mirror)
        if not other.is_dir():
            comparisons.append(
                {
                    "name": entry.name,
                    "status": "missing",
                    "mirrorDigest": tree_digest(mirror_inventory),
                    "otherDigest": None,
                    "differentPaths": sorted(mirror_inventory),
                    "blockingDifferentPaths": sorted(mirror_inventory),
                    "uiDifferentPaths": [],
                    "runtimeIgnoredPaths": [],
                }
            )
            continue
        other_inventory = inventory(other)
        differing = sorted(
            set(mirror_inventory) ^ set(other_inventory)
            | {
                path
                for path in set(mirror_inventory) & set(other_inventory)
                if mirror_inventory[path] != other_inventory[path]
            }
        )
        blocking, ui_only = _classify_runtime_differences(mirror, other, differing)
        runtime_ignored: set[str] = set()
        if runtime_profile == "claude-local":
            runtime_ignored = _claude_ignored_paths(mirror, blocking)
            if "SKILL.md" in blocking:
                # The installer-managed Claude-native copy adds its route effort and
                # model to the frontmatter; only that exact projection is a runtime difference.
                if effort_map is None:
                    effort_map = claude_effort_map(repository_root)
                    model_map = claude_model_map(repository_root)
                key = entry.name.casefold()
                if _claude_effort_projection_matches(mirror, other, effort_map.get(key), (model_map or {}).get(key)):
                    runtime_ignored.add("SKILL.md")
        # Installer-managed copies carry the setup ownership marker, which no client
        # reads, on every root that setup installs.
        if (
            _INSTALLER_MARKER_PATH in blocking
            and _INSTALLER_MARKER_PATH not in mirror_inventory
            and _is_installer_marker(other)
        ):
            runtime_ignored.add(_INSTALLER_MARKER_PATH)
        blocking = sorted(set(blocking) - runtime_ignored)
        status = "drift" if blocking else "match"
        comparisons.append(
            {
                "name": entry.name,
                "status": status,
                "mirrorDigest": tree_digest(mirror_inventory),
                "otherDigest": tree_digest(other_inventory),
                "differentPaths": differing,
                "blockingDifferentPaths": blocking,
                "uiDifferentPaths": ui_only,
                "runtimeIgnoredPaths": sorted(runtime_ignored),
            }
        )
    return comparisons


def _git_output(repository_root: Path, *arguments: str) -> str:
    try:
        completed = _bounded_git(
            ["git", "-C", os.fspath(repository_root), *arguments],
        )
    except OSError as exc:
        raise VerificationError(f"Git cannot run: {exc}") from None
    if completed.returncode != 0:
        raise VerificationError(completed.stderr.strip() or f"git {arguments[0]} exited with {completed.returncode}")
    return completed.stdout


def _ref_blobs(repository_root: Path, commit: str, path: str) -> dict[str, tuple[str, str]]:
    """Return the mode and object ID of every entry under `path` at `commit`, keyed by path relative to it."""
    entries: dict[str, tuple[str, str]] = {}
    for record in _git_output(repository_root, "ls-tree", "-r", "-z", "--full-tree", commit, "--", path).split("\0"):
        if not record:
            continue
        metadata, _, full_path = record.partition("\t")
        mode, _kind, object_id = metadata.split()
        if full_path.startswith(path + "/"):
            entries[full_path[len(path) + 1 :]] = (mode, object_id)
    return entries


def compare_ref(
    entries: Iterable[SkillEntry],
    repository_root: Path,
    ref: str,
    source_root: Path | None = None,
) -> tuple[str, list[dict[str, object]]]:
    """Compare each skill source with the skill tree committed at `ref`.

    The source is the repository mirror, or `<source_root>/<name>` when given. A
    file matches when its bytes, or its bytes with CRLF line endings turned into
    LF, form the blob committed at the ref, so a Windows checkout compares equal.
    """
    try:
        commit = _git_output(repository_root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}").strip()
    except VerificationError:
        raise VerificationError(f"Unknown Git ref: {ref}") from None
    object_format = _git_output(repository_root, "rev-parse", "--show-object-format").strip()
    if object_format not in hashlib.algorithms_available:
        raise VerificationError(f"Unsupported Git object format: {object_format}")
    skills_root = (repository_root / ".agents" / "skills").resolve()
    comparisons: list[dict[str, object]] = []
    for entry in sorted(entries, key=lambda item: item.name.casefold()):
        mirror = _resolve_inside(repository_root, entry.path, skills_root)
        source = source_root / entry.name if source_root is not None else mirror
        repository_path = entry.path.replace("\\", "/")
        committed = _ref_blobs(repository_root, commit, repository_path)
        local = {path.relative_to(source).as_posix(): path for path in _regular_files(source)}
        changed = []
        for relative in sorted(set(local) & set(committed)):
            mode, object_id = committed[relative]
            raw = local[relative].read_bytes()
            candidates = {_git_blob_object_id(raw, object_format), _git_blob_object_id(raw.replace(b"\r\n", b"\n"), object_format)}
            if mode == "120000" or object_id not in candidates:
                changed.append(relative)
        missing = sorted(set(local) - set(committed))
        extra = sorted(set(committed) - set(local))
        if not committed:
            status = "missing"
        elif missing or extra or changed:
            status = "drift"
        else:
            status = "match"
        comparisons.append(
            {
                "name": entry.name,
                "path": repository_path,
                "source": os.fspath(source),
                "status": status,
                "fileCount": len(local),
                "missingAtRef": missing,
                "extraAtRef": extra,
                "changedPaths": changed,
            }
        )
    return commit, comparisons


def summarize_comparison(result: dict[str, object]) -> dict[str, object]:
    """Omit clean matches from stdout while retaining every diagnostic entry."""
    if "comparison" not in result:
        return result
    comparisons = result["comparison"]
    retained = [
        item for item in comparisons
        if item["status"] != "match"
        or any(isinstance(value, list) and value for value in item.values())
    ]
    return {
        **result,
        "comparison": retained,
        "comparisonSummary": {
            "matched": sum(item["status"] == "match" for item in comparisons),
            "drift": sum(item["status"] == "drift" for item in comparisons),
            "missing": sum(item["status"] == "missing" for item in comparisons),
            "omittedMatches": len(comparisons) - len(retained),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    parser.add_argument("--manifest", default=DEFAULT_MANIFEST)
    parser.add_argument("--lock-file")
    parser.add_argument("--write-lock", action="store_true")
    parser.add_argument("--compare-root", type=Path)
    parser.add_argument("--installed-selection", action="store_true", help="Compare the opted-in shared catalog; still verify the complete source lock.")
    parser.add_argument(
        "--compare-ref",
        help="Compare each skill source with the skill tree committed at this Git ref, such as origin/main after a push.",
    )
    parser.add_argument(
        "--source-root",
        type=Path,
        help="With --compare-ref, read each skill from <source-root>/<name> instead of the repository mirror.",
    )
    parser.add_argument("--comparison-report", type=Path, help="Save the complete JSON report, including with --summary.")
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Omit clean matching entries from comparison stdout and include counts; keep every difference and the complete saved report.",
    )
    parser.add_argument("--allow-drift", action="store_true")
    parser.add_argument(
        "--skill",
        action="append",
        dest="skills",
        help="Limit --compare-root or --compare-ref checks to one or more manifest-declared skill names. Repeat for multiple skills.",
    )
    parser.add_argument(
        "--runtime-profile",
        choices=RUNTIME_PROFILES,
        default="default",
        help="Classify --compare-root differences for one runtime. Every profile ignores a valid setup ownership marker that the mirror lacks. claude-local also ignores OpenAI product metadata, image assets that no operational skill file references, and, in Claude-native copies, the exact route effort and model lines that setup adds.",
    )
    args = parser.parse_args(argv)

    try:
        # Validate every flag before `--write-lock` changes the lock.
        if args.installed_selection and not args.compare_root:
            raise VerificationError("--installed-selection requires --compare-root")
        if args.compare_root and args.compare_ref:
            raise VerificationError("--compare-root and --compare-ref cannot be combined")
        if args.skills and not (args.compare_root or args.compare_ref):
            raise VerificationError("--skill requires --compare-root or --compare-ref")
        if args.source_root and not args.compare_ref:
            raise VerificationError("--source-root requires --compare-ref")

        repository_root = args.repository_root.resolve()
        manifest_path = (repository_root / args.manifest).resolve()
        sync, entries = parse_manifest(manifest_path)
        lock_relative = args.lock_file or sync.get("lock_file") or DEFAULT_LOCK
        lock_path = (repository_root / lock_relative).resolve()
        # `--write-lock` writes the lock, so both paths are proven inside the repository first.
        for label, checked in (("manifest", manifest_path), ("lock file", lock_path)):
            if not checked.is_relative_to(repository_root):
                raise VerificationError(f"The {label} must be inside the repository: {checked}")

        comparison_entries = select_global_skills(entries, repository_root) if args.installed_selection else entries
        if args.installed_selection:
            selected_names = {entry.name.casefold() for entry in comparison_entries}
            for entry in entries:
                if entry.name.casefold() in selected_names:
                    continue
                installed = args.compare_root / entry.name
                if installed.is_dir() and (
                    _is_installer_marker(installed)
                    or installed.resolve() == (repository_root / entry.path).resolve()
                ):
                    raise VerificationError(f"Unselected managed skill is still installed: {entry.name}")
        if args.skills:
            requested = {name.casefold(): name for name in args.skills}
            by_name = {entry.name.casefold(): entry for entry in comparison_entries}
            unknown = sorted(original for key, original in requested.items() if key not in by_name)
            if unknown:
                raise VerificationError(
                    f"Unknown manifest skill name(s): {', '.join(unknown)}"
                )
            comparison_entries = [
                by_name[key] for key in requested
            ]

        expected = build_lock(repository_root, manifest_path)
        if args.write_lock:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_path.write_bytes(canonical_json(expected))

        lock_digest = verify_lock(expected, lock_path)
        result: dict[str, object] = {
            "status": "verified",
            "algorithm": ALGORITHM,
            "manifest": manifest_path.relative_to(repository_root).as_posix(),
            "lockFile": lock_path.relative_to(repository_root).as_posix(),
            "lockSha256": lock_digest,
            "skillCount": len(entries),
        }

        drift = False
        if args.compare_root:
            comparisons = compare_root(
                comparison_entries,
                repository_root,
                args.compare_root.resolve(),
                args.runtime_profile,
            )
            drift = any(item["status"] in {"drift", "missing"} for item in comparisons)
            result["runtimeProfile"] = args.runtime_profile
            result["comparisonRoot"] = os.fspath(args.compare_root.resolve())
            result["comparisonSkillCount"] = len(comparison_entries)
            result["comparison"] = comparisons
            result["comparisonStatus"] = "drift" if drift else "match"
        if args.compare_ref:
            source_root = args.source_root.resolve() if args.source_root else None
            commit, comparisons = compare_ref(comparison_entries, repository_root, args.compare_ref, source_root)
            drift = any(item["status"] != "match" for item in comparisons)
            result["comparisonRef"] = args.compare_ref
            result["comparisonCommit"] = commit
            result["comparisonSkillCount"] = len(comparison_entries)
            result["comparison"] = comparisons
            result["comparisonStatus"] = "drift" if drift else "match"

        output = canonical_json(result)
        sys.stdout.buffer.write(canonical_json(summarize_comparison(result)) if args.summary else output)
        if args.comparison_report:
            args.comparison_report.parent.mkdir(parents=True, exist_ok=True)
            args.comparison_report.write_bytes(output)
        if drift and not args.allow_drift:
            return 2
        return 0
    except VerificationError as exc:
        print(f"skill sync verification failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
