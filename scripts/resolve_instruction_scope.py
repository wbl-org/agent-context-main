#!/usr/bin/env python3
"""Resolve scoped Agent Context instructions and compute a deterministic fingerprint.

Usage:
  python scripts/resolve_instruction_scope.py --runtime-profile <profile> --source-repository <owner/repository> --mode <mode> [--bundle-dir <directory>] [--known <previous resolution.json>]

Exit status: 0 when the scope resolved; 2 on invalid arguments, an invalid or
unreadable index, repository scope, known resolution or instruction file, or an
unknown mode or runtime profile.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import re
import sys
from functools import lru_cache
from pathlib import Path

# Callers such as `review_approval.py` load this script by file path.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from repository_identity import canonical_repository, same_repository

CHECKOUT = Path(__file__).resolve().parents[1]
SECTION_HASH_LENGTH = 16
DEFAULT_INDEX = ".agents/instruction-index.json"
VALID_MODES = {"read-only", "mutation", "planning", "skill-maintenance"}
# `onDemand` exists only from these schema versions, so a resolver that predates
# it rejects the index instead of silently dropping the pointers.
INDEX_SCHEMAS = {1, 2, 3}
ON_DEMAND_INDEX_SCHEMA = 3
SCOPE_SCHEMAS = {1, 2}
ON_DEMAND_SCOPE_SCHEMA = 2
ON_DEMAND_FILTERS = ("modes", "projects", "runtimeProfiles")
ON_DEMAND_KEYS = {"path", "skill", "stage", "when", *ON_DEMAND_FILTERS}
LIFECYCLE_STAGES = range(1, 9)
POINTER_HEADING = "## Load on demand"
POINTER_ROW = re.compile(
    r"^\| `(?P<path>[^`|]+)` \| `(?P<sha256>[0-9a-f]{64})` \| "
    r"(?:skill `(?P<skill>[^`|]+)`|stage (?P<stage>[1-8])|—) \| (?P<when>[^|]+) \|$"
)


class ScopeError(RuntimeError):
    pass


def validate_path_list(value: object, label: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ScopeError(f"{label} must be a list of instruction paths")
    return normalize_paths(value)


def validate_scope_map(value: object, label: str) -> dict[str, list[str]]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ScopeError(f"{label} must be an object")
    result: dict[str, list[str]] = {}
    for key, paths in value.items():
        if not isinstance(key, str) or not key:
            raise ScopeError(f"{label} keys must be non-empty strings")
        result[key] = validate_path_list(paths, f"{label}.{key}")
    return result


def validate_on_demand(value: object, label: str) -> list[dict]:
    """Validate on-demand reference entries and return them normalized.

    An entry names one file that a bundle lists but does not contain, the
    trigger (`when`) that makes reading it mandatory, and at most one owner: the
    `skill` whose SKILL.md links it, or the lifecycle `stage` whose instructions
    link it from a file inline in the same bundle.
    The optional filters restrict the scopes that list it; an absent filter
    matches every scope. `when` is one table cell, so it cannot hold `|` or a
    line break.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise ScopeError(f"{label} must be a list of on-demand references")
    entries: list[dict] = []
    for position, item in enumerate(value):
        where = f"{label}[{position}]"
        if not isinstance(item, dict):
            raise ScopeError(f"{where} must be an object")
        unknown = sorted(set(item) - ON_DEMAND_KEYS)
        if unknown:
            raise ScopeError(f"{where} has unknown key {unknown[0]}")
        if not isinstance(item.get("path"), str) or re.search(r"[`|\s]", item["path"]):
            raise ScopeError(f"{where}.path must be an instruction path without spaces, ` or |")
        entry: dict = {"path": normalize_paths([item["path"]])[0]}
        skill, stage = item.get("skill"), item.get("stage")
        if skill is not None and stage is not None:
            raise ScopeError(f"{where} names both a skill and a stage owner")
        if skill is not None:
            if not isinstance(skill, str) or re.fullmatch(r"[a-z0-9][a-z0-9-]*", skill) is None:
                raise ScopeError(f"{where}.skill must be a skill name")
            entry["skill"] = skill
        if stage is not None:
            if isinstance(stage, bool) or not isinstance(stage, int) or stage not in LIFECYCLE_STAGES:
                raise ScopeError(f"{where}.stage must be a lifecycle stage from 1 to 8")
            entry["stage"] = stage
        when = item.get("when")
        if not isinstance(when, str) or not when.strip() or "|" in when or "\n" in when or "\r" in when:
            raise ScopeError(f"{where}.when must be one non-empty line without |")
        entry["when"] = " ".join(when.split())
        for name in ON_DEMAND_FILTERS:
            if name not in item:
                continue
            values = item[name]
            if not isinstance(values, list) or not values or any(not isinstance(v, str) or not v for v in values):
                raise ScopeError(f"{where}.{name} must be a non-empty list of names")
            entry[name] = list(dict.fromkeys(values))
        unknown_modes = sorted(set(entry.get("modes", [])) - VALID_MODES)
        if unknown_modes:
            raise ScopeError(f"{where}.modes has unknown mode {unknown_modes[0]}")
        entries.append(entry)
    return entries


def parse_index(data: object) -> dict:
    """Validate a parsed instruction index; `onDemand` becomes its normalized entry list."""
    if not isinstance(data, dict):
        raise ScopeError("Instruction index must be an object")
    if data.get("schemaVersion") not in INDEX_SCHEMAS:
        raise ScopeError("Unsupported instruction index schemaVersion")
    if "onDemand" in data and data["schemaVersion"] < ON_DEMAND_INDEX_SCHEMA:
        raise ScopeError(f"Instruction index onDemand requires schemaVersion {ON_DEMAND_INDEX_SCHEMA}")
    data["onDemand"] = validate_on_demand(data.get("onDemand"), "Instruction index onDemand")
    data["always"] = validate_path_list(data.get("always", []), "Instruction index always")
    for section in ("modes", "projects", "runtimeProfiles"):
        data[section] = validate_scope_map(data.get(section), f"Instruction index {section}")
    return data


def load_index(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ScopeError(f"Instruction index not found: {path}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ScopeError(f"Invalid instruction index JSON: {exc}") from exc
    return parse_index(data)


def repository_scope_glob(index: dict) -> str | None:
    """Return the validated repository-scope discovery glob of the index, if it declares one."""
    discovery = index.get("repositoryScopeDiscovery")
    if discovery is None:
        return None
    if not isinstance(discovery, dict):
        raise ScopeError("Instruction index repositoryScopeDiscovery must be an object")
    pattern = discovery.get("glob")
    if not isinstance(pattern, str) or not pattern.strip():
        raise ScopeError("Instruction index repositoryScopeDiscovery.glob must be a string")
    slashed = pattern.replace("\\", "/").strip()
    if slashed.startswith("/") or re.match(r"[A-Za-z]:", slashed):
        raise ScopeError(f"Unsafe repository scope glob (absolute): {pattern}")
    normalized_pattern = slashed.strip("/")
    if normalized_pattern.startswith("../") or "/../" in f"/{normalized_pattern}/":
        raise ScopeError(f"Unsafe repository scope glob: {pattern}")
    return normalized_pattern


def load_repository_scopes(root: Path, index: dict) -> list[dict]:
    """Load deterministic repository-scope descriptors declared by the generic index."""
    normalized_pattern = repository_scope_glob(index)
    if normalized_pattern is None:
        return []
    root_resolved = root.resolve()
    descriptors: list[tuple[str, object]] = []
    for path in sorted(root.glob(normalized_pattern), key=lambda item: item.as_posix()):
        resolved = path.resolve()
        try:
            relative = resolved.relative_to(root_resolved).as_posix()
        except ValueError as exc:
            raise ScopeError(f"Repository scope escapes repository root: {path}") from exc
        if not resolved.is_file():
            continue
        try:
            descriptors.append((relative, json.loads(resolved.read_text(encoding="utf-8"))))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ScopeError(f"Invalid repository scope JSON in {relative}: {exc}") from exc
    return parse_repository_scopes(descriptors)


def parse_repository_scopes(descriptors: list[tuple[str, object]]) -> list[dict]:
    """Validate parsed repository-scope descriptors, given with their repository-relative paths."""
    scopes: list[dict] = []
    seen_repositories: set[str] = set()
    default_count = 0
    for relative, descriptor in descriptors:
        if not isinstance(descriptor, dict):
            raise ScopeError(f"Repository scope in {relative} must be an object")
        if descriptor.get("schemaVersion") not in SCOPE_SCHEMAS:
            raise ScopeError(f"Unsupported repository scope schemaVersion in {relative}")
        if "onDemand" in descriptor and descriptor["schemaVersion"] < ON_DEMAND_SCOPE_SCHEMA:
            raise ScopeError(
                f"Repository scope onDemand requires schemaVersion {ON_DEMAND_SCOPE_SCHEMA} in {relative}"
            )
        descriptor["onDemand"] = validate_on_demand(
            descriptor.get("onDemand"), f"Repository scope onDemand in {relative}"
        )
        repository = normalize_repository(descriptor.get("repository"))
        repository_key = canonical_repository(repository).casefold()
        if repository_key in seen_repositories:
            raise ScopeError(f"Duplicate repository scope: {repository}")
        seen_repositories.add(repository_key)
        if descriptor.get("default") is True:
            default_count += 1
        elif descriptor.get("default") not in {None, False}:
            raise ScopeError(f"Repository scope default must be boolean in {relative}")
        descriptor["always"] = validate_path_list(
            descriptor.get("always", []),
            f"Repository scope always in {relative}",
        )
        descriptor["modes"] = validate_scope_map(
            descriptor.get("modes"),
            f"Repository scope modes in {relative}",
        )
        unknown_modes = set(descriptor["modes"]) - VALID_MODES
        if unknown_modes:
            raise ScopeError(
                f"Unknown repository scope mode in {relative}: {sorted(unknown_modes)[0]}"
            )
        descriptor["projects"] = validate_scope_map(
            descriptor.get("projects"),
            f"Repository scope projects in {relative}",
        )
        descriptor["runtimeProfiles"] = validate_scope_map(
            descriptor.get("runtimeProfiles"),
            f"Repository scope runtimeProfiles in {relative}",
        )
        descriptor["repository"] = repository
        descriptor["descriptorPath"] = relative
        scopes.append(descriptor)
    if default_count > 1:
        raise ScopeError("Multiple repository scopes are marked as default")
    return scopes


def normalize_repository(value: object) -> str:
    """Normalize an owner/repository identity without accepting URLs or filesystem paths."""
    if not isinstance(value, str):
        raise ScopeError("Repository identity must be a string")
    repository = value.strip().strip("/")
    parts = repository.split("/")
    if (
        len(parts) != 2
        or any(not part or part in {".", ".."} for part in parts)
        # `repository_identity.REPOSITORY_PATTERN`, spelled out: the review gate loads this file by path
        # from another checkout, whose `repository_identity` may predate it. `test_script_helpers.py` compares them.
        or re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) is None
    ):
        raise ScopeError(f"Invalid repository identity: {value}")
    return repository


def select_repository_scope(
    scopes: list[dict], source_repository: str | None
) -> tuple[str | None, dict | None, str]:
    """Select an explicit repository scope or the single configured default."""
    if source_repository is not None:
        repository = normalize_repository(source_repository)
        matched = next(
            (
                scope
                for scope in scopes
                if same_repository(scope["repository"], repository)
            ),
            None,
        )
        return repository, matched, "explicit"
    matched = next((scope for scope in scopes if scope.get("default") is True), None)
    if matched is None:
        return None, None, "none"
    return matched["repository"], matched, "default"


@lru_cache(maxsize=None)
def normalize_path(value: str) -> str:
    """One normalized instruction path; cached, since a history replay resolves the same paths for every tree."""
    path = value.replace("\\", "/").strip("/")
    if not path or path.startswith("../") or "/../" in f"/{path}/":
        raise ScopeError(f"Unsafe instruction path: {value}")
    path = posixpath.normpath(path)
    # A drive-qualified path such as `C:docs/**` is not absolute for posixpath, yet names another root.
    if path in {".", ".."} or path.startswith("../") or re.match(r"\s*[A-Za-z]:", path):
        raise ScopeError(f"Unsafe instruction path: {value}")
    return path


def normalize_paths(values: list[str]) -> list[str]:
    return list(dict.fromkeys(map(normalize_path, values)))


# The `project` parameters and the index/repository-scope `projects` keys stay for the
# library callers (instruction_rule_ledger, measure_instruction_budget) that replay
# historical trees whose index still has `projects`; the CLI no longer passes one.
def resolve(
    index: dict,
    modes: list[str],
    project: str | None,
    profile: str | None,
    source_repository: str | None = None,
    repository_scopes: list[dict] | None = None,
) -> list[str]:
    for mode in modes:
        if mode not in VALID_MODES:
            raise ScopeError(
                f"Unknown mode: {mode}; valid modes: {', '.join(sorted(VALID_MODES))}"
            )
    profiles = index.get("runtimeProfiles", {})
    if not isinstance(profiles, dict):
        raise ScopeError("Instruction index runtimeProfiles must be an object")
    if profile is not None and profile not in profiles:
        raise ScopeError(
            f"Unknown runtime profile: {profile}; valid profiles: {', '.join(sorted(profiles))}"
        )

    values = list(index.get("always", []))
    for mode in modes:
        values.extend(index.get("modes", {}).get(mode, []))
    if project is not None:
        projects = index.get("projects", {})
        if project not in projects:
            raise ScopeError(
                f"Unknown project: {project}; valid projects: {', '.join(sorted(projects))}"
            )
        values.extend(projects[project])
    if profile is not None:
        values.extend(profiles[profile])

    _, repository_scope, _ = select_repository_scope(
        repository_scopes or [], source_repository
    )
    if repository_scope is not None:
        values.extend(repository_scope.get("always", []))
        for mode in modes:
            values.extend(repository_scope.get("modes", {}).get(mode, []))
        if project is not None:
            values.extend(repository_scope.get("projects", {}).get(project, []))
        if profile is not None:
            values.extend(repository_scope.get("runtimeProfiles", {}).get(profile, []))
    return normalize_paths(values)


def on_demand_matches(entry: dict, modes: list[str], project: str | None, profile: str | None) -> bool:
    """Return whether every filter of an on-demand entry admits the selected scope."""
    if "modes" in entry and not set(entry["modes"]) & set(modes):
        return False
    if "projects" in entry and project not in entry["projects"]:
        return False
    if "runtimeProfiles" in entry and profile not in entry["runtimeProfiles"]:
        return False
    return True


def resolve_on_demand(
    index: dict,
    modes: list[str],
    project: str | None,
    profile: str | None,
    source_repository: str | None = None,
    repository_scopes: list[dict] | None = None,
    inline: list[str] | tuple[str, ...] = (),
) -> list[dict]:
    """Return the on-demand entries of the selected scope, index entries first.

    A path the bundle already holds inline needs no pointer, and a path listed
    twice keeps its first entry.
    """
    entries = list(index.get("onDemand", []))
    _, repository_scope, _ = select_repository_scope(repository_scopes or [], source_repository)
    if repository_scope is not None:
        entries.extend(repository_scope.get("onDemand", []))
    seen = set(inline)
    selected: list[dict] = []
    for entry in entries:
        if entry["path"] in seen or not on_demand_matches(entry, modes, project, profile):
            continue
        seen.add(entry["path"])
        selected.append(entry)
    return selected


def pointer_records(root: Path, entries: list[dict]) -> list[dict]:
    """Describe each on-demand file by its canonical SHA-256 and size, with its trigger and owner."""
    records: list[dict] = []
    for (relative, data), entry in zip(read_scope_files(root, [e["path"] for e in entries]), entries):
        record: dict = {
            "path": relative,
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
            "when": entry["when"],
        }
        for owner in ("skill", "stage"):
            if owner in entry:
                record[owner] = entry[owner]
        records.append(record)
    return records


def pointer_owner(pointer: dict) -> str:
    if "skill" in pointer:
        return f"skill:{pointer['skill']}"
    if "stage" in pointer:
        return f"stage:{pointer['stage']}"
    return ""


def canonical_bytes(data: bytes) -> bytes:
    """Return the line-ending-independent bytes that fingerprints and bundles use.

    Git stores the governance files with LF endings, while a Windows checkout with
    `core.autocrlf` materializes CRLF. Normalizing CRLF to LF gives the same
    committed content the same fingerprint on every runtime. Content containing a
    NUL byte is treated as binary and kept unchanged.
    """
    if b"\0" in data:
        return data
    return data.replace(b"\r\n", b"\n")


def read_scope_files(root: Path, paths: list[str]) -> list[tuple[str, bytes]]:
    """Read every resolved path inside the repository root as canonical bytes."""
    contents: list[tuple[str, bytes]] = []
    root_resolved = root.resolve()
    for relative in paths:
        path = (root / relative).resolve()
        try:
            path.relative_to(root_resolved)
        except ValueError as exc:
            raise ScopeError(f"Instruction path escapes repository root: {relative}") from exc
        if not path.is_file():
            raise ScopeError(f"Instruction file is missing: {relative}")
        contents.append((relative, canonical_bytes(path.read_bytes())))
    return contents


def fingerprint_contents(
    contents: list[tuple[str, bytes]],
    pointers: list[dict] | None = None,
) -> tuple[str, list[dict[str, str | int]]]:
    """Hash the inline files and, when there are any, the on-demand pointers.

    Without pointers the digest is the one earlier resolvers produced, so a scope
    that lists none keeps its fingerprint. A pointer contributes its path,
    SHA-256, owner, and trigger: changing a referenced file or its trigger
    changes the fingerprint even though the bundle does not contain the file.
    """
    digest = hashlib.sha256()
    files: list[dict[str, str | int]] = []
    for relative, data in contents:
        file_sha = hashlib.sha256(data).hexdigest()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(data)
        digest.update(b"\0")
        files.append({"path": relative, "sha256": file_sha, "bytes": len(data)})
    if pointers:
        digest.update(b"onDemand\0")
        for pointer in pointers:
            for field in (pointer["path"], pointer["sha256"], pointer_owner(pointer), pointer["when"]):
                digest.update(field.encode("utf-8"))
                digest.update(b"\0")
    return digest.hexdigest(), files


def fingerprint(root: Path, paths: list[str]) -> tuple[str, list[dict[str, str | int]]]:
    return fingerprint_contents(read_scope_files(root, paths))


def load_known_resolution(path: Path) -> tuple[str, dict[str, str], set[tuple]]:
    """Load a previous resolver output as its fingerprint, path-to-SHA map, and pointer keys.

    The file must be this script's own JSON output, so the map describes files
    that the caller already read at those exact canonical bytes, and the pointer
    keys the on-demand rows it already read. An output without `onDemand`, or
    with an entry this script would not write, contributes no pointer key, so
    every current row stays in the delta.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise ScopeError(f"Known resolution not found: {path}") from exc
    # Windows PowerShell redirection saves the output with a UTF-8 or UTF-16 BOM.
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        data = json.loads(raw.decode(encoding))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ScopeError(f"Invalid known resolution JSON: {exc}") from exc
    known_fingerprint = data.get("fingerprint") if isinstance(data, dict) else None
    files = data.get("files") if isinstance(data, dict) else None
    if (
        not isinstance(known_fingerprint, str)
        or re.fullmatch(r"sha256:[0-9a-f]{64}", known_fingerprint) is None
        or not isinstance(files, list)
    ):
        raise ScopeError("Known resolution must be a resolver output with fingerprint and files")
    known: dict[str, str] = {}
    for item in files:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("path"), str)
            or not isinstance(item.get("sha256"), str)
        ):
            raise ScopeError("Known resolution files must list path and sha256")
        known[item["path"]] = item["sha256"]
    pointers = data.get("onDemand")
    known_pointers = {
        pointer_key(item)
        for item in (pointers if isinstance(pointers, list) else [])
        if isinstance(item, dict)
        and all(isinstance(item.get(field), str) for field in ("path", "sha256", "when"))
    }
    return known_fingerprint, known, known_pointers


def pointer_key(pointer: dict) -> tuple:
    """Identify an on-demand row by everything its bundle table shows."""
    return (pointer["path"], pointer["sha256"], pointer_owner(pointer), pointer["when"])


def pointer_row(pointer: dict) -> str:
    if "skill" in pointer:
        owner = f"skill `{pointer['skill']}`"
    elif "stage" in pointer:
        owner = f"stage {pointer['stage']}"
    else:
        owner = "—"
    return f"| `{pointer['path']}` | `{pointer['sha256']}` | {owner} | {pointer['when']} |"


def parse_pointer_table(header: str) -> list[dict]:
    """Read back the on-demand pointers that `render_bundle` wrote into a bundle header."""
    lines = header.split("\n")
    if POINTER_HEADING not in lines:
        return []
    pointers: list[dict] = []
    for line in lines[lines.index(POINTER_HEADING) + 1 :]:
        match = POINTER_ROW.match(line)
        if match is None:
            continue
        pointer: dict = {"path": match["path"], "sha256": match["sha256"], "when": match["when"]}
        if match["skill"] is not None:
            pointer["skill"] = match["skill"]
        elif match["stage"] is not None:
            pointer["stage"] = int(match["stage"])
        pointers.append(pointer)
    return pointers


def render_bundle(
    fingerprint_value: str,
    contents: list[tuple[str, bytes]],
    total_count: int,
    known_fingerprint: str | None,
    pointers: list[dict] | None = None,
    omitted_pointer_count: int = 0,
) -> bytes:
    """Render the bundle document from data the file name already determines.

    The header never names modes, projects, or profiles: different scopes can
    resolve the same files, and they must share one byte-identical bundle. Each
    section is delimited by its BEGIN line and byte count, so file content that
    happens to look like a delimiter cannot end a section early. A table gives the lines of each section,
    so that a reader can read only the ones a step needs. On-demand pointers form a
    table at the end of the header. A delta bundle lists only the pointers that
    differ from the known resolution and states how many it omits.
    """
    lines = [
        "# Agent Context instruction bundle",
        "",
        f"- Fingerprint: `{fingerprint_value}`",
        f"- Files in this bundle: {len(contents)} of {total_count} resolved",
    ]
    if known_fingerprint is not None:
        lines.append(
            f"- Delta since `{known_fingerprint}`: files already read at the same"
            " bytes are omitted"
        )
        if omitted_pointer_count:
            lines.append(
                f"- On-demand rows already listed in that resolution: {omitted_pointer_count}"
                " omitted, still mandatory when their triggers apply"
            )
    lines.extend([
        "",
        "Each section holds the LF-normalized bytes of one resolved file. The byte"
        " count and SHA-256 prefix on its BEGIN line identify those bytes, so"
        " reading a section is equivalent to reading that file.",
        "",
        "Read each section at most once per session, when the current step needs it,"
        " by offset and limit from the table below; when unsure whether a section"
        " applies, read it. The resolving session resolves again with"
        " `--known <saved resolver JSON>` and reads only the delta bundle (a governed"
        " subagent handed this bundle never resolves); after a context compaction,"
        " reread only the sections you need.",
        "",
    ])
    sections_at = len(lines)
    if pointers:
        lines.extend([
            POINTER_HEADING,
            "",
            "These files are not in this bundle. When a row's trigger applies, read that"
            " file at the SHA-256 shown before acting on it; a file a skill owns is also"
            " a mandatory read whenever that skill runs.",
            "",
            "| Path | SHA-256 | Owner | When |",
            "|---|---|---|---|",
            *(pointer_row(pointer) for pointer in pointers),
            "",
        ])
    sections = []
    for relative, data in contents:
        section = (
            f"\n===== BEGIN FILE {relative} sha256={hashlib.sha256(data).hexdigest()[:SECTION_HASH_LENGTH]}"
            f" bytes={len(data)} =====\n"
        ).encode("utf-8") + data
        if not data.endswith(b"\n"):
            section += b"\n"
        sections.append(section)
    # The table's length is known before its numbers are, so its numbers can count it.
    table_lines = 5 + len(contents)
    line = sum(text.count("\n") + 1 for text in lines) - 1 + table_lines
    rows = []
    for (relative, _), section in zip(contents, sections):
        count = section.count(b"\n")
        rows.append(f"| {line + 2}-{line + count} | `{relative}` |")
        line += count
    lines[sections_at:sections_at] = ["## Sections", "", "| Lines | File |", "|---|---|", *rows, ""]
    return "\n".join(lines).encode("utf-8") + b"".join(sections)


def write_bundle(directory: Path, name: str, content: bytes) -> tuple[Path, bool]:
    """Write the bundle unless identical bytes already exist; return (path, reused).

    A reused bundle gets the current modification time, so the cache eviction of
    `env_preflight.py --repair`, which keeps recently written or reused files,
    never deletes a bundle a session is reading.
    """
    path = directory / name
    if path.is_file() and path.read_bytes() == content:
        try:
            os.utime(path)
        except OSError:
            pass
        return path, True
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / f".{name}.{os.getpid()}.tmp"
    try:
        temporary.write_bytes(content)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path, False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository-root", default=str(CHECKOUT), help="Agent Context checkout (default: the current directory)")
    parser.add_argument("--index", default=DEFAULT_INDEX, help=f"Instruction index, relative to --repository-root (default: {DEFAULT_INDEX})")
    parser.add_argument("--mode", action="append", default=[], choices=sorted(VALID_MODES), help="Lifecycle mode; repeatable")
    parser.add_argument("--runtime-profile", help="Runtime profile, such as claude-local")
    parser.add_argument("--source-repository", help="Target repository as owner/repository, which selects its repository scope")
    parser.add_argument("--paths-only", action="store_true", help="Print only the resolved paths, one per line")
    parser.add_argument(
        "--bundle-dir",
        help="Write the resolved files as one bundle named after the fingerprint; reuse it when unchanged.",
    )
    parser.add_argument(
        "--known",
        help=(
            "A previous resolver output whose bundle this execution already read; report and bundle only"
            " new or changed files and on-demand rows. Use it for every later resolution in the session."
        ),
    )
    parser.add_argument(
        "--brief",
        action="store_true",
        help=(
            "With --bundle-dir, save the complete output beside the bundle as <bundle name>.json and print"
            " only the fingerprint, both paths, the counts, and the delta paths. Pass the saved file to --known."
        ),
    )
    args = parser.parse_args(argv)
    if args.brief and (args.bundle_dir is None or args.paths_only):
        print("--brief needs --bundle-dir and excludes --paths-only", file=sys.stderr)
        return 2

    try:
        root = Path(args.repository_root)
        index_path = root / args.index
        index = load_index(index_path)
        repository_scopes = load_repository_scopes(root, index)
        source_repository, repository_scope, repository_origin = select_repository_scope(
            repository_scopes, args.source_repository
        )
        paths = resolve(
            index,
            args.mode,
            None,
            args.runtime_profile,
            source_repository,
            repository_scopes,
        )
        contents = read_scope_files(root, paths)
        pointers = pointer_records(
            root,
            resolve_on_demand(
                index,
                args.mode,
                None,
                args.runtime_profile,
                source_repository,
                repository_scopes,
                inline=paths,
            ),
        )
        fp, files = fingerprint_contents(contents, pointers)
        fingerprint_value = f"sha256:{fp}"

        delta = None
        bundle_contents = contents
        bundle_pointers = pointers
        known_fingerprint = None
        if args.known is not None:
            known_fingerprint, known, known_pointers = load_known_resolution(Path(args.known))
            current = {str(item["path"]): str(item["sha256"]) for item in files}
            read_paths = [path for path in paths if known.get(path) != current[path]]
            delta = {
                "knownFingerprint": known_fingerprint,
                "readPaths": read_paths,
                "unchangedPaths": [path for path in paths if path not in read_paths],
                "removedPaths": sorted(set(known) - set(current)),
            }
            bundle_contents = [item for item in contents if item[0] in read_paths]
            bundle_pointers = [p for p in pointers if pointer_key(p) not in known_pointers]
            delta["onDemandOmitted"] = len(pointers) - len(bundle_pointers)

        bundle = None
        if args.bundle_dir is not None:
            name = f"{fp}.md"
            if known_fingerprint is not None:
                name = f"{fp}-since-{known_fingerprint.removeprefix('sha256:')[:16]}.md"
            bundle_path, reused = write_bundle(
                Path(args.bundle_dir),
                name,
                render_bundle(
                    fingerprint_value,
                    bundle_contents,
                    len(files),
                    known_fingerprint,
                    bundle_pointers,
                    len(pointers) - len(bundle_pointers),
                ),
            )
            bundle = {
                "path": os.fspath(bundle_path),
                "reused": reused,
                "fileCount": len(bundle_contents),
            }
    except (ScopeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.paths_only:
        for path in paths:
            print(path)
        return 0

    result = {
        "status": "resolved",
        "schemaVersion": index["schemaVersion"],
        "modes": args.mode,
        "runtimeProfile": args.runtime_profile,
        "sourceRepository": source_repository,
        "sourceRepositoryOrigin": repository_origin,
        "repositoryScopeMatched": repository_scope is not None,
        "repositoryScopePath": (
            repository_scope.get("descriptorPath")
            if repository_scope is not None
            else None
        ),
        "fingerprint": fingerprint_value,
        "fileCount": len(files),
        "files": files,
    }
    if pointers:
        result["onDemand"] = pointers
    if delta is not None:
        result["delta"] = delta
    if bundle is not None:
        result["bundle"] = bundle
    output = json.dumps(result, indent=2, sort_keys=True)
    if not args.brief:
        print(output)
        return 0
    try:
        resolution_path, _ = write_bundle(
            bundle_path.parent, f"{bundle_path.stem}.json", (output + "\n").encode("utf-8")
        )
    except OSError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(brief_result(result, os.fspath(resolution_path)), sort_keys=True))
    return 0


def brief_result(result: dict, resolution_path: str) -> dict:
    """Keep what a session needs in context; the saved resolution holds the rest."""
    brief = {
        "status": result["status"],
        "fingerprint": result["fingerprint"],
        "bundle": result["bundle"]["path"],
        "resolution": resolution_path,
        "fileCount": result["fileCount"],
        "bundleFileCount": result["bundle"]["fileCount"],
        "onDemandCount": len(result.get("onDemand", [])),
    }
    delta = result.get("delta")
    if delta is not None:
        brief["delta"] = {
            "readPaths": delta["readPaths"],
            "removedPaths": delta["removedPaths"],
            "onDemandOmitted": delta["onDemandOmitted"],
        }
    return brief


if __name__ == "__main__":
    raise SystemExit(main())
