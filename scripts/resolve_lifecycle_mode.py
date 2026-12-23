#!/usr/bin/env python3
"""Resolve the Agent Context lifecycle flags of a runtime profile.

`.agents/lifecycle.json` is the machine-readable form of the lifecycle contract
in `docs/runtime-profiles.md`:

- `modes`: the canonical lifecycle modes;
- `runtimeProfiles`: the lifecycle mode of each runtime profile;
- `stateProjection`: always `derived`: `state.json` is never tracked and
  `owner` renders the projection from immutable runs.

A more specific verified client override still changes the publication
behavior described in the profile documents; this file does not record it.

Usage:
  python scripts/resolve_lifecycle_mode.py --runtime-profile claude-local
  python scripts/resolve_lifecycle_mode.py --label local-agent-handoff
  python scripts/resolve_lifecycle_mode.py --check

`--check` reports every disagreement between the file and the instruction
index, `LOCAL_AGENT_PROFILES` of `project_development_state.py` (which must run
alone on fetched development history and so keeps its own copy), `.gitignore`, and
the owner files it names.

Exit status: 0 on success, 1 when `--check` finds a disagreement, 2 on an
unknown profile or label, invalid arguments, or an unreadable or malformed file.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path, PurePosixPath

from project_development_state import LOCAL_AGENT_PROFILES

LIFECYCLE_FILE = PurePosixPath(".agents/lifecycle.json")
INSTRUCTION_INDEX = PurePosixPath(".agents/instruction-index.json")
STATE_PROJECTION_MODE = "derived"
LOCAL_HANDOFF_MODE = "local-agent-handoff"


class LifecycleError(RuntimeError):
    pass


def _shape_errors(config: object) -> list[str]:
    if not isinstance(config, dict):
        return ["the file is not a JSON object"]
    errors = []
    if config.get("schemaVersion") != 1:
        errors.append("schemaVersion must be 1")
    modes = config.get("modes")
    if not isinstance(modes, dict) or not modes:
        errors.append("modes must be a non-empty object")
        modes = {}
    for mode, spec in modes.items():
        if spec != {}:
            errors.append(f"modes.{mode} must be an empty object")
    profiles = config.get("runtimeProfiles")
    if not isinstance(profiles, dict) or not profiles:
        errors.append("runtimeProfiles must be a non-empty object")
        profiles = {}
    for profile, mode in profiles.items():
        if not isinstance(mode, str) or mode not in modes:
            errors.append(f"runtimeProfiles.{profile} names an unknown mode {mode!r}")
    projection = config.get("stateProjection")
    if not isinstance(projection, dict):
        errors.append("stateProjection must be an object")
    else:
        if projection.get("mode") != STATE_PROJECTION_MODE:
            errors.append(f"stateProjection.mode must be {STATE_PROJECTION_MODE}")
        for field in ("untrackedPattern", "owner"):
            if not isinstance(projection.get(field), str) or not projection[field]:
                errors.append(f"stateProjection.{field} must be a non-empty string")
    return errors


def load_lifecycle(root: Path) -> dict:
    """Read and shape-check `.agents/lifecycle.json` under `root`."""
    path = root / LIFECYCLE_FILE
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise LifecycleError(f"cannot read {LIFECYCLE_FILE} under {root}: {error}") from error
    errors = _shape_errors(config)
    if errors:
        raise LifecycleError(f"{LIFECYCLE_FILE} is malformed: {'; '.join(errors)}")
    return config


def profile_lifecycle(config: dict, profile: str) -> dict[str, object]:
    mode = config["runtimeProfiles"].get(profile)
    if mode is None:
        raise LifecycleError(f"unknown runtime profile {profile!r}; known: {', '.join(sorted(config['runtimeProfiles']))}")
    return {"runtimeProfile": profile, "lifecycleMode": mode, "stateProjection": dict(config["stateProjection"])}


def normalize_label(config: dict, label: str) -> dict[str, object]:
    """Return the canonical lifecycle mode that `label` names."""
    if label in config["modes"]:
        return {"label": label, "lifecycleMode": label}
    raise LifecycleError(f"unknown lifecycle label {label!r}")


def consistency_errors(root: Path, config: dict, local_agent_profiles: frozenset[str] | set[str] = LOCAL_AGENT_PROFILES) -> list[str]:
    """Return each disagreement between `config` and the repository files that must match it."""
    errors = []
    try:
        indexed = set(json.loads((root / INSTRUCTION_INDEX).read_text(encoding="utf-8"))["runtimeProfiles"])
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as error:
        raise LifecycleError(f"cannot read {INSTRUCTION_INDEX} under {root}: {error}") from error
    declared = set(config["runtimeProfiles"])
    for profile in sorted(indexed - declared):
        errors.append(f"runtime profile {profile} of {INSTRUCTION_INDEX} has no lifecycle mode")
    for profile in sorted(declared - indexed):
        errors.append(f"runtime profile {profile} is not in {INSTRUCTION_INDEX}")
    handoff = {profile for profile, mode in config["runtimeProfiles"].items() if mode == LOCAL_HANDOFF_MODE}
    if handoff != set(local_agent_profiles):
        errors.append(
            f"profiles mapped to {LOCAL_HANDOFF_MODE} ({', '.join(sorted(handoff))}) differ from "
            f"LOCAL_AGENT_PROFILES of project_development_state.py ({', '.join(sorted(local_agent_profiles))})"
        )
    projection = config["stateProjection"]
    try:
        ignored = {line.strip() for line in (root / ".gitignore").read_text(encoding="utf-8").splitlines()}
    except (OSError, UnicodeDecodeError):
        ignored = set()
    if projection["untrackedPattern"] not in ignored:
        errors.append(f".gitignore lacks {projection['untrackedPattern']} for the derived state projection")
    if not (root / projection["owner"]).is_file():
        errors.append(f"named owner file does not exist: {projection['owner']}")
    return errors


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--runtime-profile", help="Runtime profile whose lifecycle flags to print")
    action.add_argument("--label", help="Canonical lifecycle mode label to check")
    action.add_argument("--check", action="store_true", help="Check the file against the repository")
    parser.add_argument("--repository-root", default=".", help="Agent Context checkout")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.repository_root)
    try:
        config = load_lifecycle(root)
        if args.runtime_profile is not None:
            result: dict[str, object] = profile_lifecycle(config, args.runtime_profile)
        elif args.label is not None:
            result = normalize_label(config, args.label)
        else:
            errors = consistency_errors(root, config)
            result = {"consistent": not errors, "errors": errors}
    except LifecycleError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 1 if result.get("consistent") is False else 0


if __name__ == "__main__":
    raise SystemExit(main())
