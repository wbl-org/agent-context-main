#!/usr/bin/env python3
"""Check that the Agent Context governance registries agree with each other.

A renamed skill, project, or instruction file can leave a registry entry that
fails only when some later scope or route reaches it. This check reads every
registry at once:

- skill manifests: `.agents/manifest.yaml` and its `skill_manifests`
  extensions. The root manifest alone, and the root manifest with each
  extension, are the active manifest sets. A name listed in a skill group
  names exactly one skill declared in the group's own active set: the root
  set for a root group, the root and that extension for an extension group.
  No group lists a name twice within an active set. Each group `policy` is a
  file, and each declared skill path holds a `SKILL.md`;
- `context`: the instruction index, routing registry, and runtime-profile
  document that the root manifest names are files, and the first two are the
  paths the scripts read (`DEFAULT_INDEX` of `resolve_instruction_scope.py`
  and `INSTRUCTION_INDEX` of `resolve_lifecycle_mode.py`, `DEFAULT_ROUTING`
  here and in `verify_skill_sync.py`);
- routing registry: route ids are unique and each route's `ownerSkill` is a
  declared skill (routes have no `project`);
- instruction index: every path it lists, and every path any repository scope
  lists, is a file, whether or not a resolution would select it; the index
  modes are known modes, and a repository scope's `runtimeProfiles` keys are
  instruction-index profiles. The index `projects` section is optional (absent
  is valid); a repository scope `projects` key must name an index project, so
  with no index projects any such key is an error;
- on-demand references (`onDemand` of the index and of each repository
  scope): each path is a file, each `skill` owner a declared skill whose
  `SKILL.md` links that file, and each `projects` or `runtimeProfiles` filter
  value an instruction-index project or profile (any `projects` filter is an
  error while the index has no projects). The resolver itself rejects a
  malformed entry: two owners, a stage outside 1-8, a missing or multi-line
  `when`, or an unknown mode;
- lifecycle flags: `resolve_lifecycle_mode.consistency_errors`.

Duplicate skill names and paths, route effort levels, and the skill-sync lock
belong to `verify_skill_sync.py`. The manifests use the small YAML subset that
script reads; this check reads the same subset with the standard library, so
it runs without PyYAML.

Usage:
  python scripts/check_governance_registry.py
  python scripts/check_governance_registry.py --repository-root <checkout>

Exit status: 0 when the registries agree, 1 when they do not, 2 when a
registry cannot be read or parsed.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.dont_write_bytecode = True

from resolve_instruction_scope import (
    DEFAULT_INDEX,
    VALID_MODES,
    ScopeError,
    load_index,
    load_repository_scopes,
    validate_path_list,
    validate_scope_map,
)
from instruction_rule_ledger import linked_paths
from resolve_lifecycle_mode import INSTRUCTION_INDEX, LifecycleError, consistency_errors, load_lifecycle

ROOT_MANIFEST = ".agents/manifest.yaml"
CONTEXT_PATHS = ("instruction_index", "routing_registry", "runtime_profiles")
DEFAULT_ROUTING = ".agents/routing.json"
READ_PATHS = {"instruction_index": DEFAULT_INDEX, "routing_registry": DEFAULT_ROUTING}
INDEX_SECTIONS = ("modes", "projects", "runtimeProfiles")


class RegistryError(RuntimeError):
    """A registry that cannot be read or parsed."""


def _scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def _missing(root: Path, path: str) -> bool:
    return not (root / path).is_file()


def read_manifest(path: Path, label: str) -> dict:
    """Return the `context`, `skill_manifests`, `skill_groups`, and `skills` of one manifest.

    Other top-level sections are skipped. A line of these four sections that
    falls outside the subset, or a skill without a name or path, raises
    RegistryError.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise RegistryError(f"cannot read {label}: {error}") from error
    manifest: dict = {"context": {}, "skill_manifests": [], "skill_groups": {}, "skills": []}
    section = group = field = None
    for number, raw in enumerate(lines, start=1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent, text = len(raw) - len(raw.lstrip(" ")), raw.strip()
        key, colon, value = text.partition(":")
        where = f"{label}:{number}"
        if indent == 0:
            if not colon:
                raise RegistryError(f"{where}: expected a top-level key")
            section = key if key in manifest else None
            group = field = None
        elif section is None:
            continue
        elif section == "context" and indent == 2 and colon and value.strip():
            manifest["context"][key] = _scalar(value)
        elif section == "skill_manifests" and indent == 2 and text.startswith("- "):
            manifest["skill_manifests"].append(_scalar(text[2:]))
        elif section == "skill_groups" and indent == 2 and colon and not value.strip():
            group = manifest["skill_groups"].setdefault(key, {"members": [], "policy": None})
            field = None
        elif section == "skill_groups" and indent == 4 and group is not None and key in ("members", "policy") and colon:
            field = key
            if key == "policy":
                group["policy"] = _scalar(value)
            elif value.strip():
                raise RegistryError(f"{where}: members must be a list")
        elif section == "skill_groups" and indent == 6 and field == "members" and text.startswith("- "):
            group["members"].append(_scalar(text[2:]))
        elif section == "skills" and indent == 2 and text.startswith("- ") and ":" in text:
            key, _, value = text[2:].partition(":")
            manifest["skills"].append({key.strip(): _scalar(value)})
        elif section == "skills" and indent == 4 and colon and manifest["skills"]:
            manifest["skills"][-1][key] = _scalar(value)
        else:
            raise RegistryError(f"{where}: line outside the manifest subset: {text}")
    for entry in manifest["skills"]:
        missing = [key for key in ("name", "path") if not entry.get(key)]
        if missing:
            raise RegistryError(f"{label}: skill entry {entry} lacks {', '.join(missing)}")
    return manifest


def manifest_set(root: Path) -> list[tuple[str, dict]]:
    """Return the root manifest and each extension it declares, as (label, manifest)."""
    manifests = [(ROOT_MANIFEST, read_manifest(root / ROOT_MANIFEST, ROOT_MANIFEST))]
    extensions = set()
    for pattern in manifests[0][1]["skill_manifests"]:
        normalized = pattern.replace("\\", "/").strip("/")
        if ":" in normalized or any(segment in ("", ".", "..") for segment in normalized.split("/")):
            raise RegistryError(f"{ROOT_MANIFEST}: unsafe skill_manifests entry {pattern}")
        extensions.update(path.relative_to(root).as_posix() for path in root.glob(normalized) if path.is_file())
    for label in sorted(extensions):
        manifests.append((label, read_manifest(root / label, label)))
    return manifests


def membership_errors(active: list[tuple[str, dict]]) -> list[str]:
    """Return the membership errors of the groups of the last manifest of one active set.

    The root manifest's groups are checked in the root set alone; an extension's
    groups, merged with the root groups of the same name, in the root and that
    extension.
    """
    within = ", ".join(label for label, _ in active)
    counts = Counter(entry["name"] for _, manifest in active for entry in manifest["skills"])
    owner = active[-1][0]
    groups: dict[str, list[tuple[str, str]]] = {}
    for label, manifest in active:
        for name, group in manifest["skill_groups"].items():
            groups.setdefault(name, []).extend((label, member) for member in group["members"])
    errors = []
    for name, members in sorted(groups.items()):
        listed = Counter(member for _, member in members)
        for label, member in members:
            if label == owner and counts[member] != 1:
                state = "no declared skill" if not counts[member] else f"{counts[member]} declared skills"
                errors.append(f"{label}: {name} member {member} names {state} in {within}")
        for member in sorted(member for member, count in listed.items() if count > 1):
            sources = sorted({label for label, other in members if other == member})
            errors.append(f"{name} member {member} is listed {listed[member]} times ({', '.join(sources)})")
    return errors


def manifest_errors(root: Path, manifests: list[tuple[str, dict]]) -> tuple[list[str], list[str]]:
    """Return the manifest errors and the declared skill names."""
    errors = []
    for label, manifest in manifests:
        for entry in manifest["skills"]:
            skill = entry["path"].replace("\\", "/").rstrip("/")
            if _missing(root, f"{skill}/SKILL.md"):
                errors.append(f"{label}: skill {entry['name']} has no SKILL.md under {skill}")
        for name, group in manifest["skill_groups"].items():
            if group["policy"] and _missing(root, group["policy"]):
                errors.append(f"{label}: skill group {name} policy {group['policy']} is not a file")
    for position in range(len(manifests)):
        errors += membership_errors([manifests[0]] if position == 0 else [manifests[0], manifests[position]])
    declared = [entry["name"] for _, manifest in manifests for entry in manifest["skills"]]
    return list(dict.fromkeys(errors)), declared


def context_errors(root: Path, context: dict) -> list[str]:
    errors = []
    if str(INSTRUCTION_INDEX) != DEFAULT_INDEX:
        errors.append(f"resolve_lifecycle_mode.py reads {INSTRUCTION_INDEX}, resolve_instruction_scope.py reads {DEFAULT_INDEX}")
    for key in CONTEXT_PATHS:
        path = context.get(key)
        if not path:
            errors.append(f"{ROOT_MANIFEST}: context has no {key}")
        elif key in READ_PATHS and path != READ_PATHS[key]:
            errors.append(f"{ROOT_MANIFEST}: context {key} {path} is not {READ_PATHS[key]}, the path the scripts read")
        elif _missing(root, path):
            errors.append(f"{ROOT_MANIFEST}: context {key} {path} is not a file")
    return errors


def routing_errors(routing: object, label: str, skills: set[str]) -> list[str]:
    routes = routing.get("routes") if isinstance(routing, dict) else None
    if not isinstance(routes, list) or not all(isinstance(route, dict) for route in routes):
        raise RegistryError(f"{label}: routes must be a list of objects")
    errors = []
    ids = Counter(str(route.get("id")) for route in routes)
    for route_id in sorted(route_id for route_id, count in ids.items() if count > 1):
        errors.append(f"{label}: route id {route_id} is used {ids[route_id]} times")
    for route in routes:
        owner = route.get("ownerSkill")
        if not isinstance(owner, str) or owner not in skills:
            errors.append(f"{label}: route {route.get('id')} ownerSkill {route.get('ownerSkill')} is not a declared skill")
    return errors


def instruction_sources(index: dict, label: str, scopes: list[dict]) -> list[tuple[str, dict]]:
    """Return the index and each repository scope with their path lists validated."""
    try:
        normalized = {"always": validate_path_list(index.get("always", []), f"{label} always")}
        for section in INDEX_SECTIONS:
            normalized[section] = validate_scope_map(index.get(section), f"{label} {section}")
    except ScopeError as error:
        raise RegistryError(str(error)) from error
    normalized["onDemand"] = index.get("onDemand", [])
    return [(label, normalized)] + [(scope["descriptorPath"], scope) for scope in scopes]


def instruction_path_errors(root: Path, sources: list[tuple[str, dict]]) -> list[str]:
    errors = []
    for source, registry in sources:
        listed = [("always", path) for path in registry["always"]]
        for section in INDEX_SECTIONS:
            listed += [(f"{section}.{key}", path) for key, paths in registry[section].items() for path in paths]
        errors += [f"{source} {where}: {path} is not a file" for where, path in listed if _missing(root, path)]
    return errors


def scope_key_errors(sources: list[tuple[str, dict]]) -> list[str]:
    """Return the index modes that are not known modes, and the scope keys the index does not declare."""
    label, index = sources[0]
    errors = [f"{label} modes.{mode} is not a known mode" for mode in sorted(set(index["modes"]) - VALID_MODES)]
    for source, scope in sources[1:]:
        for section, kind in (("projects", "project"), ("runtimeProfiles", "runtime profile")):
            errors += [f"{source} {section}.{key} is not an instruction-index {kind}" for key in sorted(set(scope[section]) - set(index[section]))]
    return errors


def on_demand_errors(root: Path, sources: list[tuple[str, dict]], skills: dict[str, str]) -> list[str]:
    """Return the on-demand references whose file, skill owner, or filter value does not exist.

    `skills` maps each declared skill to its directory. A skill owner's
    `SKILL.md` must link an existing on-demand file, or no skill run would read it.
    """
    index = sources[0][1]
    known = {"projects": set(index["projects"]), "runtimeProfiles": set(index["runtimeProfiles"])}
    errors = []
    for source, registry in sources:
        for position, entry in enumerate(registry.get("onDemand", [])):
            where = f"{source} onDemand[{position}]"
            missing = _missing(root, entry["path"])
            if missing:
                errors.append(f"{where}: {entry['path']} is not a file")
            if "skill" in entry and entry["skill"] not in skills:
                errors.append(f"{where}: skill {entry['skill']} is not a declared skill")
            elif "skill" in entry and not missing:
                skill = f"{skills[entry['skill']]}/SKILL.md"
                links = set() if _missing(root, skill) else linked_paths(skill, (root / skill).read_bytes())
                if entry["path"] not in links:
                    errors.append(f"{where}: {skill} does not link {entry['path']}")
            for section, names in known.items():
                errors += [f"{where}: {section} value {name} is not an instruction-index name" for name in entry.get(section, []) if name not in names]
    return errors


def check(root: Path) -> dict:
    """Return the report of every registry check under `root`."""
    manifests = manifest_set(root)
    context = manifests[0][1]["context"]
    errors = context_errors(root, context)
    membership, declared = manifest_errors(root, manifests)
    errors += membership
    try:
        index = load_index(root / DEFAULT_INDEX)
        scopes = load_repository_scopes(root, index)
    except ScopeError as error:
        raise RegistryError(str(error)) from error
    except (OSError, UnicodeDecodeError, AttributeError, TypeError) as error:
        raise RegistryError(f"cannot load {DEFAULT_INDEX} or its repository scopes: {error}") from error
    sources = instruction_sources(index, DEFAULT_INDEX, scopes)
    try:
        routing = json.loads((root / DEFAULT_ROUTING).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise RegistryError(f"cannot read {DEFAULT_ROUTING}: {error}") from error
    errors += routing_errors(routing, DEFAULT_ROUTING, set(declared))
    errors += instruction_path_errors(root, sources)
    errors += scope_key_errors(sources)
    skill_paths = {
        entry["name"]: entry["path"].replace("\\", "/").rstrip("/") for _, manifest in manifests for entry in manifest["skills"]
    }
    errors += on_demand_errors(root, sources, skill_paths)
    try:
        errors += consistency_errors(root, load_lifecycle(root))
    except LifecycleError as error:
        raise RegistryError(str(error)) from error
    return {
        "repositoryRoot": str(root.resolve()),
        "manifests": [label for label, _ in manifests],
        "counts": {
            "skills": len(declared),
            "routes": len(routing["routes"]),
            "repositoryScopes": len(scopes),
        },
        "valid": not errors,
        "errors": errors,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository-root", default=".", help="Agent Context checkout")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = check(Path(args.repository_root))
    except RegistryError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
