#!/usr/bin/env python3
"""Declare a new mirrored skill in the Agent Context registries.

A skill directory under `.agents/skills` that no manifest declares fails the
skill-sync lock, and `.agents/README.md` requires a new development skill to be
classified in the same change. For the skill at `--path` (default
`.agents/skills/<name>`), this script:

- checks that the name is lowercase hyphen-case, equals the directory name and
  the `name` of the `SKILL.md` frontmatter, and is declared by no manifest;
- appends a `skills` entry with status `mirrored-and-git-sync-enabled` to
  `--manifest` (the root manifest by default, or one of its extensions);
- with `--group development` (repeatable), appends the name to the members of
  that existing group of the same manifest;
- with `--eval-set`, writes an empty eval set skeleton at
  `.agents/skill-evals/<name>/evals.json` when none exists; fill its queries
  and tasks as `skill-builder/references/evaluation.md` requires, because the
  eval-set test rejects empty lists;
- with `--effort <level>`, gives the skill its Claude effort in the
  `skillEfforts` mapping of `.agents/routing.json`; the level that a route the
  skill owns, or `skillEfforts`, already gives it changes nothing, and another
  level is refused;
- regenerates `.agents/skill-sync-lock.json` with `verify_skill_sync.py
  --write-lock`, unless `--no-lock`;
- runs `check_governance_registry.py` and lists the routes whose owner is the
  skill; a skill that no route owns is reported, not refused, and the report
  asks for `--effort` when `skillEfforts` gives it no level either.

The manifest is edited as text, so its comments, order, and line endings stay
as they are, and it is rewritten only when an entry or a member is added. A
name already declared by the same manifest with the same path is left alone.
`.agents/routing.json` is edited the same way, on its one compact
`skillEfforts` line only: the new name goes before the first name that sorts
after it, and the edit is parsed back before anything is written. A mapping
that is not on one compact line is refused.
The path follows the lock verifier's rule: relative, without a drive, and
without an empty, `.`, or `..` segment. Run `quick_validate.py` on the skill
before registering it.

Usage:
  python scripts/register_skill.py <name> --group development --eval-set --effort medium
  python scripts/register_skill.py <name> --manifest .agents/repository/<scope>/manifest.yaml --path .agents/skills/repositories/<owner>__<repository>/<name>
  python scripts/register_skill.py <name> --dry-run

Exit status: 0 when the skill is registered and the registries agree, 1 when
the lock or the governance check fails after the edit, 2 on invalid input,
before anything is written.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from check_governance_registry import DEFAULT_ROUTING, ROOT_MANIFEST, RegistryError, check, manifest_set
from script_helpers import run_bounded

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.DOTALL)
FRONTMATTER_NAME_RE = re.compile(r"^name:[ \t]*(.*?)[ \t]*$", re.MULTILINE)
STATUS = "mirrored-and-git-sync-enabled"
EVAL_ROOT = ".agents/skill-evals"
SYNC_SCRIPT = Path(__file__).resolve().with_name("verify_skill_sync.py")
# The levels that verify_skill_sync.py and the setup accept; importing them would
# make PyYAML, which only the lock step needs, a requirement of every run.
CLAUDE_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
EFFORTS_LINE_RE = re.compile(r'^(?P<prefix>[ \t]*"skillEfforts":[ \t]*)(?P<mapping>\{.*\})(?P<tail>,?[ \t]*)$')


class RegistrationError(RuntimeError):
    """Input that prevents the registration; nothing has been written."""


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def path_errors(path: str) -> list[str]:
    """Apply the lock verifier's manifest path rule, then require the skills root."""
    segments = path.split("/")
    if path.startswith("/") or ":" in path or any(segment in {"", ".", ".."} for segment in segments):
        return [f"the skill path {path} is unsafe: it must be relative, without a drive, and without an empty, '.', or '..' segment"]
    if segments[:2] != [".agents", "skills"] or len(segments) < 3:
        return [f"the skill path {path} is not under .agents/skills/"]
    return []


def skill_name_errors(root: Path, name: str, path: str) -> list[str]:
    errors = []
    if not NAME_RE.fullmatch(name) or len(name) > 64:
        errors.append(f"{name} is not a lowercase hyphen-case name of at most 64 characters")
    directory = root / path
    if directory.name != name:
        errors.append(f"the directory {path} is not named {name}")
    skill = directory / "SKILL.md"
    if not skill.is_file():
        return errors + [f"{path} has no SKILL.md"]
    frontmatter = FRONTMATTER_RE.match(skill.read_text(encoding="utf-8"))
    match = FRONTMATTER_NAME_RE.search(frontmatter.group(1)) if frontmatter else None
    declared = _unquote(match.group(1)) if match else None
    if declared != name:
        errors.append(f"the SKILL.md frontmatter name is {declared!r}, not {name!r}")
    return errors


def section_bounds(lines: list[str], key: str) -> tuple[int, int] | None:
    """The index of the top-level `key:` line and the end of its section."""
    start = next((index for index, line in enumerate(lines) if line.rstrip() == f"{key}:"), None)
    if start is None:
        return None
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or lines[end].startswith((" ", "#"))):
        end += 1
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return start, end


def add_skill(lines: list[str], name: str, path: str, newline: str) -> list[str]:
    """Insert the skills entry; each line keeps its own ending and new lines take `newline`."""
    bounds = section_bounds(lines, "skills")
    entry = [f"  - name: {name}{newline}", f"    path: {path}{newline}", f"    status: {STATUS}{newline}"]
    if bounds is None:
        return lines + [f"skills:{newline}"] + entry
    return lines[: bounds[1]] + entry + lines[bounds[1] :]


def add_member(lines: list[str], group: str, name: str, newline: str) -> tuple[list[str], bool]:
    """Append `name` after the last member of `group`; the flag is False when it is already a member.

    The members list runs past comment and blank lines up to the group's next key.
    """
    bounds = section_bounds(lines, "skill_groups")
    if bounds is None:
        raise RegistrationError(f"the manifest has no skill_groups section, so it has no {group} group")
    header = next((index for index in range(*bounds) if lines[index].rstrip() == f"  {group}:"), None)
    if header is None:
        raise RegistrationError(f"the manifest has no skill group {group}")
    end = next((index for index in range(header + 1, bounds[1]) if re.match(r"  \S", lines[index])), bounds[1])
    members = next((index for index in range(header + 1, end) if lines[index].rstrip() == "    members:"), None)
    if members is None:
        raise RegistrationError(f"the skill group {group} has no members list")
    last = members
    for position in range(members + 1, end):
        text = lines[position].strip()
        if lines[position].startswith("      - "):
            if _unquote(text[2:].strip()) == name:
                return lines, False
            last = position
        elif text and not text.startswith("#"):
            break
    return lines[: last + 1] + [f"      - {name}{newline}"] + lines[last + 1 :], True


def eval_skeleton(name: str) -> str:
    skeleton = {"skill": name, "version": 1, "trigger": {"should_trigger": [], "should_not_trigger": []}, "tasks": []}
    return json.dumps(skeleton, indent=2) + "\n"


def add_effort(raw: str, routing: dict[str, object], name: str, level: str) -> str | None:
    """Return the routing text whose `skillEfforts` gives `name` the `level`, or None when it already has it.

    A route that the skill owns or a `skillEfforts` entry with another level is
    refused: the registry readers reject a skill whose effort is declared twice.
    """
    routes = routing.get("routes")
    owned = [route for route in routes if isinstance(route, dict) and route.get("ownerSkill") == name] if isinstance(routes, list) else []
    efforts = routing.get("skillEfforts")
    present = [route["claudeEffort"] for route in owned if "claudeEffort" in route]
    if isinstance(efforts, dict) and name in efforts:
        present.append(efforts[name])
    others = sorted({str(value) for value in present if value != level})
    if others:
        raise RegistrationError(f"{DEFAULT_ROUTING} already gives {name} the Claude effort {', '.join(others)}, not {level}")
    if present:
        return None
    lines = raw.splitlines(keepends=True)
    found = [(index, match) for index, line in enumerate(lines) if (match := EFFORTS_LINE_RE.match(line.rstrip("\r\n")))]
    if len(found) != 1 or not isinstance(efforts, dict) or json.dumps(efforts, separators=(",", ":")) != found[0][1]["mapping"]:
        raise RegistrationError(f"{DEFAULT_ROUTING} has no skillEfforts mapping on one compact line; add {name} to it by hand")
    index, match = found[0]
    items = list(efforts.items())
    position = next((offset for offset, (key, _) in enumerate(items) if key > name), len(items))
    updated = dict(items[:position] + [(name, level)] + items[position:])
    line = lines[index]
    lines[index] = match["prefix"] + json.dumps(updated, separators=(",", ":")) + match["tail"] + line[len(line.rstrip("\r\n")) :]
    text = "".join(lines)
    if json.loads(text) != {**routing, "skillEfforts": updated}:
        raise RegistrationError(f"adding {name} to the skillEfforts line of {DEFAULT_ROUTING} would change more than that mapping")
    return text


def regenerate_lock(root: Path) -> dict[str, object]:
    try:
        completed = run_bounded(
            [sys.executable, "-B", str(SYNC_SCRIPT), "--repository-root", str(root), "--write-lock"],
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "failed", "error": f"verify_skill_sync.py failed: {exc}"}
    if completed.returncode != 0:
        return {"status": "failed", "error": (completed.stderr or completed.stdout).strip()}
    try:
        report = json.loads(completed.stdout)
        return {"status": report["status"], "skillCount": report["skillCount"]}
    except (ValueError, KeyError, TypeError) as error:
        return {"status": "failed", "error": f"verify_skill_sync.py printed no lock report: {error}"}


def register(root: Path, name: str, path: str | None, manifest: str, groups: list[str], eval_set: bool, lock: bool, dry_run: bool, effort: str | None = None) -> dict[str, object]:
    path = (path or f".agents/skills/{name}").replace("\\", "/").rstrip("/")
    unsafe = path_errors(path)
    if unsafe:
        raise RegistrationError("; ".join(unsafe))
    manifest = manifest.replace("\\", "/")
    try:
        manifests = dict(manifest_set(root))
    except RegistryError as error:
        raise RegistrationError(str(error)) from error
    if manifest not in manifests:
        raise RegistrationError(f"{manifest} is not {ROOT_MANIFEST} or one of its extensions: {', '.join(manifests)}")
    errors = skill_name_errors(root, name, path)
    declared = [(label, entry["path"]) for label, data in manifests.items() for entry in data["skills"] if entry["name"] == name]
    already = declared == [(manifest, path)]
    if declared and not already:
        errors.append(f"{name} is already declared: {', '.join(f'{label} ({where})' for label, where in declared)}")
    if errors:
        raise RegistrationError("; ".join(errors))
    try:
        routing_raw = (root / DEFAULT_ROUTING).read_bytes().decode("utf-8")
        routing = json.loads(routing_raw)
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise RegistrationError(f"cannot read {DEFAULT_ROUTING}: {error}") from error
    file = root / manifest
    raw = file.read_bytes().decode("utf-8")
    newline = "\r\n" if 2 * raw.count("\r\n") > raw.count("\n") else "\n"
    lines = raw.splitlines(keepends=True)
    if lines and not lines[-1].endswith(("\r", "\n")):
        lines[-1] += newline
    changes = []
    manifest_changed = False
    if not already:
        lines = add_skill(lines, name, path, newline)
        changes.append(f"{manifest}: skills entry {name} at {path}")
        manifest_changed = True
    for group in groups:
        lines, added = add_member(lines, group, name, newline)
        if added:
            changes.append(f"{manifest}: {group} member {name}")
            manifest_changed = True
    evals = root / EVAL_ROOT / name / "evals.json"
    eval_result = None
    if eval_set:
        eval_result = {"path": f"{EVAL_ROOT}/{name}/evals.json", "created": not evals.exists()}
        if eval_result["created"]:
            changes.append(f"{EVAL_ROOT}/{name}/evals.json: empty eval set")
    routing_text = add_effort(routing_raw, routing, name, effort) if effort else None
    if routing_text is not None:
        changes.append(f"{DEFAULT_ROUTING}: skillEfforts {name} {effort}")
    result: dict[str, object] = {"skill": name, "path": path, "manifest": manifest, "dryRun": dry_run, "changes": changes, "evalSet": eval_result}
    if dry_run:
        return result
    if manifest_changed:
        file.write_bytes("".join(lines).encode("utf-8"))
    if eval_result and eval_result["created"]:
        evals.parent.mkdir(parents=True, exist_ok=True)
        evals.write_bytes(eval_skeleton(name).encode("utf-8"))
    if routing_text is not None:
        (root / DEFAULT_ROUTING).write_bytes(routing_text.encode("utf-8"))
    result["lock"] = regenerate_lock(root) if lock else {"status": "skipped"}
    try:
        governance = check(root)
    except RegistryError as error:
        governance = {"valid": False, "errors": [str(error)]}
    result["governance"] = {"valid": governance["valid"], "errors": governance["errors"]}
    result["routes"] = [route.get("id") for route in routing.get("routes", []) if route.get("ownerSkill") == name]
    notes = []
    if not result["routes"]:
        efforts = routing.get("skillEfforts")
        if effort or (isinstance(efforts, dict) and name in efforts):
            notes.append(f"no route of {DEFAULT_ROUTING} names {name} as its owner; add one when a development intent should reach it")
        else:
            notes.append(
                f"no route of {DEFAULT_ROUTING} names {name} as its owner and skillEfforts gives it no Claude effort;"
                " add a route with a claudeEffort when a development intent should reach it, or else rerun with --effort"
            )
    if eval_result and eval_result["created"]:
        notes.append(f"fill {eval_result['path']} before committing; the eval-set test rejects empty trigger lists")
    result["notes"] = notes
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("name", help="Skill name, equal to its directory name")
    parser.add_argument("--path", help="Skill directory relative to the checkout (default .agents/skills/<name>)")
    parser.add_argument("--manifest", default=ROOT_MANIFEST, help="Manifest that declares the skill")
    parser.add_argument("--group", action="append", default=[], help="Existing skill group of the manifest to join, such as development")
    parser.add_argument("--eval-set", action="store_true", help="Write an empty eval set skeleton when none exists")
    parser.add_argument("--effort", choices=CLAUDE_EFFORT_LEVELS, help="Claude effort to add to skillEfforts of .agents/routing.json")
    parser.add_argument("--no-lock", action="store_true", help="Leave the skill-sync lock unchanged")
    parser.add_argument("--dry-run", action="store_true", help="Report the changes without writing")
    parser.add_argument("--repository-root", default=".", help="Agent Context checkout")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = register(Path(args.repository_root), args.name, args.path, args.manifest, args.group, args.eval_set, not args.no_lock, args.dry_run, args.effort)
    except (RegistrationError, OSError, UnicodeDecodeError) as error:
        print(f"register_skill: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    if args.dry_run:
        return 0
    return 0 if result["governance"]["valid"] and result["lock"]["status"] in ("verified", "skipped") else 1


if __name__ == "__main__":
    raise SystemExit(main())
