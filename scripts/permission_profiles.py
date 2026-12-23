#!/usr/bin/env python3
"""Resolve and render the permission profiles of `.agents/permissions.json`.

The registry is the single source of the permission profiles that
`docs/permission-profiles.md` defines. This module validates it, resolves the
profile of a Windows account (an account without an assignment gets the default
profile), and builds the native overlays that the setup merges: the Claude
`settings.json` leaves, the Codex `config.toml` keys, and the Codex rules file
that prompts for dangerous commands under the interactive profile. The setup helpers load this file by
path, so it imports nothing beyond the standard library.

Usage:
    python scripts/permission_profiles.py show [--user <account>] [--json]
    python scripts/permission_profiles.py check
"""

from __future__ import annotations

import argparse
import copy
import getpass
import itertools
import json
import os
import sys
from pathlib import Path


REGISTRY_RELATIVE_PATH = (".agents", "permissions.json")
RULES_HEADER = (
    "# agent-context:managed - generated from .agents/permissions.json by the Agent Context setup;"
    " local edits are overwritten.\n"
)
_TOKEN_FORBIDDEN = set(" \t\r\n\"'`")
CLAUDE_COMMAND_TOOLS = ("Bash", "PowerShell")
GLOBAL_OPTION_PROGRAMS = frozenset({"git", "docker", "docker-compose"})


class PermissionRegistryError(ValueError):
    """The registry is missing, malformed, or inconsistent."""


def registry_path(repository_root: Path | str) -> Path:
    return Path(repository_root).joinpath(*REGISTRY_RELATIVE_PATH)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise PermissionRegistryError(message)


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _names_key(value: object, mapping: dict) -> bool:
    """Whether `value` is a key of `mapping`; a list or an object never is, rather than raising TypeError."""
    return isinstance(value, str) and value in mapping


def _validate(data: object, path: Path) -> dict:
    label = f"Permission registry {path}"
    _require(isinstance(data, dict), f"{label} must contain a JSON object")
    _require(data.get("schemaVersion") == 1, f"{label} must declare schemaVersion 1")
    classes = data.get("actionClasses")
    _require(isinstance(classes, dict) and classes, f"{label} needs actionClasses")
    for name, text in classes.items():
        _require(_is_text(name) and _is_text(text), f"{label} has an invalid action class '{name}'")
    profiles = data.get("profiles")
    _require(isinstance(profiles, dict) and profiles, f"{label} needs profiles")
    _require(_names_key(data.get("defaultProfile"), profiles), f"{label} defaultProfile must name a profile")
    for name, profile in profiles.items():
        where = f"{label} profile '{name}'"
        _require(isinstance(profile, dict), f"{where} must be an object")
        _require(_is_text(profile.get("description")), f"{where} needs a description")
        ask = profile.get("askBefore")
        _require(isinstance(ask, list), f"{where} needs an askBefore list")
        for action in ask:
            _require(_names_key(action, classes), f"{where} asks before unknown action class '{action}'")
        refuse = profile.get("refuseWithoutPriorAuthorization", [])
        _require(isinstance(refuse, list), f"{where} refuseWithoutPriorAuthorization must be a list")
        for action in refuse:
            _require(_names_key(action, classes), f"{where} refuses unknown action class '{action}'")
            _require(action not in ask, f"{where} both asks before and refuses '{action}'")
        _require(
            isinstance(profile.get("skillOwnedPublication", False), bool),
            f"{where} skillOwnedPublication must be a boolean",
        )
        grants = profile.get("skillGrants", [])
        _require(isinstance(grants, list), f"{where} skillGrants must be a list")
        for grant in grants:
            _require(
                isinstance(grant, dict) and _is_text(grant.get("skill")) and _is_text(grant.get("effect")),
                f"{where} has a skill grant without a skill or an effect",
            )
            _require(
                grant.get("class") in refuse or grant.get("class") in ask,
                f"{where} grants '{grant.get('skill')}' a class that the profile neither asks before nor refuses",
            )
        claude = profile.get("claude", {})
        _require(isinstance(claude, dict), f"{where} claude must be an object")
        _require(isinstance(claude.get("settings", {}), dict), f"{where} claude.settings must be an object")
        _require(
            isinstance(claude.get("askDangerousCommands", False), bool),
            f"{where} claude.askDangerousCommands must be a boolean",
        )
        codex = profile.get("codex", {})
        _require(isinstance(codex, dict), f"{where} codex must be an object")
        _require(isinstance(codex.get("config", {}), dict), f"{where} codex.config must be an object")
        _require(isinstance(codex.get("rulesFile", False), bool), f"{where} codex.rulesFile must be a boolean")
    seen_users: set[str] = set()
    assignments = data.get("assignments", [])
    _require(isinstance(assignments, list), f"{label} assignments must be a list")
    for assignment in assignments:
        _require(isinstance(assignment, dict), f"{label} has an invalid assignment")
        user = assignment.get("windowsUser")
        _require(_is_text(user), f"{label} has an assignment without windowsUser")
        _require(_names_key(assignment.get("profile"), profiles), f"{label} assigns '{user}' to an unknown profile")
        folded = str(user).casefold()
        _require(folded not in seen_users, f"{label} assigns '{user}' twice")
        seen_users.add(folded)
    commands = data.get("dangerousCommands", [])
    _require(isinstance(commands, list), f"{label} dangerousCommands must be a list")
    seen_prefixes: set[tuple[str, ...]] = set()
    for command in commands:
        _require(isinstance(command, dict), f"{label} has an invalid dangerous command")
        _require(_names_key(command.get("class"), classes), f"{label} has a dangerous command of unknown class")
        prefix = command.get("prefix")
        claude_only = command.get("claudeOnly", False)
        _require(isinstance(claude_only, bool), f"{label} has a dangerous command whose claudeOnly is not a boolean")
        _require(
            isinstance(prefix, list)
            and prefix
            and all(_is_text(token) and not (_TOKEN_FORBIDDEN & set(token)) for token in prefix),
            f"{label} has a dangerous command whose prefix is not a list of plain tokens: {prefix!r}",
        )
        _require(
            claude_only or not any("*" in token for token in prefix),
            f"{label} has a dangerous command with a wildcard token that is not claudeOnly: {prefix!r}",
        )
        _require(
            isinstance(command.get("exact", False), bool),
            f"{label} has a dangerous command whose exact is not a boolean: {prefix!r}",
        )
        _require(
            isinstance(command.get("needsFlag", False), bool),
            f"{label} has a dangerous command whose needsFlag is not a boolean: {prefix!r}",
        )
        tools = command.get("tools", list(CLAUDE_COMMAND_TOOLS))
        _require(
            isinstance(tools, list)
            and tools
            and all(tool in CLAUDE_COMMAND_TOOLS for tool in tools)
            and len(set(tools)) == len(tools)
            and (claude_only or set(tools) == set(CLAUDE_COMMAND_TOOLS)),
            f"{label} has a dangerous command whose tools are not a claudeOnly subset of {CLAUDE_COMMAND_TOOLS}: {prefix!r}",
        )
        codex_prefixes = command.get("codexPrefixes", [])
        _require(
            isinstance(codex_prefixes, list)
            and all(
                isinstance(extra, list)
                and extra
                and all(_is_text(token) and not (_TOKEN_FORBIDDEN & set(token)) and "*" not in token for token in extra)
                for extra in codex_prefixes
            ),
            f"{label} has a dangerous command whose codexPrefixes are not lists of plain tokens without a wildcard: {prefix!r}",
        )
        gaps = command.get("gaps", [])
        _require(
            isinstance(gaps, list)
            and all(type(gap) is int and 1 <= gap < len(prefix) for gap in gaps)
            and len(set(gaps)) == len(gaps),
            f"{label} has a dangerous command whose gaps are not distinct token positions after the first: {prefix!r}",
        )
        _require(
            claude_only or not gaps or codex_prefixes,
            f"{label} has a dangerous command with explicit gaps that Codex cannot match without codexPrefixes: {prefix!r}",
        )
        key = tuple(prefix)
        _require(key not in seen_prefixes, f"{label} lists the prefix {' '.join(prefix)} twice")
        seen_prefixes.add(key)
    never = data.get("neverAuthorized", [])
    _require(isinstance(never, list), f"{label} neverAuthorized must be a list")
    seen_never: set[tuple[str, ...]] = set()
    for entry in never:
        _require(isinstance(entry, dict), f"{label} has an invalid neverAuthorized entry")
        prefix = entry.get("prefix")
        _require(_is_text(entry.get("reason")), f"{label} has a neverAuthorized entry without a reason: {prefix!r}")
        _require(
            isinstance(prefix, list)
            and prefix
            and all(_is_text(token) and not (_TOKEN_FORBIDDEN & set(token)) for token in prefix),
            f"{label} has a neverAuthorized entry whose prefix is not a list of plain tokens: {prefix!r}",
        )
        for flag in ("exact", "needsFlag"):
            _require(
                isinstance(entry.get(flag, False), bool),
                f"{label} has a neverAuthorized entry whose {flag} is not a boolean: {prefix!r}",
            )
        gaps = entry.get("gaps", [])
        _require(
            isinstance(gaps, list)
            and all(type(gap) is int and 1 <= gap < len(prefix) for gap in gaps)
            and len(set(gaps)) == len(gaps),
            f"{label} has a neverAuthorized entry whose gaps are not distinct token positions after the first: {prefix!r}",
        )
        key = tuple(prefix)
        _require(key not in seen_never, f"{label} lists the neverAuthorized prefix {' '.join(prefix)} twice")
        seen_never.add(key)
    every_profile = data.get("everyProfileGrants", [])
    _require(isinstance(every_profile, list), f"{label} everyProfileGrants must be a list")
    for grant in every_profile:
        _require(
            isinstance(grant, dict)
            and _is_text(grant.get("skill"))
            and _is_text(grant.get("effect"))
            and _names_key(grant.get("class"), classes),
            f"{label} has an everyProfileGrants entry without a skill, an effect or a known class",
        )
    publication = data.get("automaticPublication", [])
    _require(
        isinstance(publication, list) and all(_is_text(item) for item in publication),
        f"{label} automaticPublication must be a list of repositories",
    )
    protected = data.get("protectedRepositories", [])
    _require(isinstance(protected, list), f"{label} protectedRepositories must be a list")
    seen_repositories: set[str] = set()
    for entry in protected:
        _require(isinstance(entry, dict), f"{label} has an invalid protected repository")
        repository = entry.get("repository")
        _require(
            _is_text(repository)
            and repository.count("/") == 1
            and all(part.strip() == part and part for part in repository.split("/")),
            f"{label} has a protected repository that is not owner/name: {repository!r}",
        )
        folded = repository.casefold()
        _require(folded not in seen_repositories, f"{label} protects '{repository}' twice")
        seen_repositories.add(folded)
        entry_classes = entry.get("classes")
        _require(
            isinstance(entry_classes, list) and entry_classes,
            f"{label} protected repository '{repository}' needs a non-empty classes list",
        )
        for action in entry_classes:
            _require(_names_key(action, classes), f"{label} protected repository '{repository}' names unknown class '{action}'")
    return data


def load_registry(path: Path | str) -> dict:
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise PermissionRegistryError(f"Cannot read the permission registry: {path}") from exc
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PermissionRegistryError(f"Permission registry is not valid UTF-8 JSON: {path}") from exc
    return _validate(data, path)


def current_user() -> str:
    """Return the account name; an unreadable one is empty and therefore gets the default profile."""
    try:
        return os.environ.get("USERNAME") or getpass.getuser()
    except (OSError, ImportError, KeyError):
        return ""


def active_profile(registry: dict, user: str | None = None) -> str:
    """Return the profile assigned to the account, compared case-insensitively, or the default."""
    folded = (current_user() if user is None else user).casefold()
    for assignment in registry.get("assignments", []):
        if str(assignment["windowsUser"]).casefold() == folded:
            return str(assignment["profile"])
    return str(registry["defaultProfile"])


def _profile(registry: dict, name: str) -> dict:
    if name not in registry["profiles"]:
        raise PermissionRegistryError(f"Unknown permission profile '{name}'")
    return registry["profiles"][name]


def _default_gaps(prefix: list[str]) -> list[int]:
    gaps = []
    if prefix[0] in GLOBAL_OPTION_PROGRAMS and len(prefix) > 1:
        gaps.append(1)
    if len(prefix) > 1 and prefix[-1].startswith("-") and len(prefix) - 1 not in gaps:
        gaps.append(len(prefix) - 1)
    return gaps


def _command_patterns(command: dict) -> list[str]:
    """Expand one dangerous command into Claude wildcard patterns.

    A gap is a token position where other words may sit: `-*` at index 1 of a program that takes global
    options (`git -C x push`), `*` elsewhere (`git push origin --force`). Every subset of the gaps is rendered.

    Because `*` also matches spaces, the global-option form would match the words of a commit message or a
    `--grep` argument, so `needsFlag` ends that form with `-*` (a flag must follow the subcommand, as `git clean`
    needs) and `exact` ends every form at the last token.
    """
    prefix = command["prefix"]
    gaps = command.get("gaps", _default_gaps(prefix))
    patterns = []
    for chosen in itertools.product((False, True), repeat=len(gaps)):
        open_gaps = {gap for gap, used in zip(gaps, chosen) if used}
        words = [prefix[0]]
        for index, token in enumerate(prefix[1:], start=1):
            if index in open_gaps:
                words.append("-*" if index == 1 and prefix[0] in GLOBAL_OPTION_PROGRAMS else "*")
            words.append(token)
        if command.get("needsFlag") and 1 in open_gaps:
            words.append("-*")
        elif not command.get("exact"):
            words.append("*")
        patterns.append(" ".join(words))
    return patterns


def claude_deny_rules(registry: dict) -> list[str]:
    """Return the `permissions.deny` rules of every never-authorized command, for each tool the commands apply to.

    A never-authorized action needs no exception under any profile, so the rules apply to every profile and a
    deny rule holds even under `bypassPermissions`. Tokens may hold a `*` wildcard; the patterns are expanded
    like the ask rules.
    """
    rules: list[str] = []
    for tool in CLAUDE_COMMAND_TOOLS:
        seen: set[str] = set()
        for entry in registry.get("neverAuthorized", []):
            for pattern in _command_patterns(entry):
                program, _, arguments = pattern.partition(" ")
                variants = [pattern]
                if program in {"git", "gh"}:
                    variants.append(f"{program}.exe {arguments}")
                for variant in variants:
                    if variant not in seen:
                        seen.add(variant)
                        rules.append(f"{tool}({variant})")
    return rules


def claude_ask_rules(registry: dict) -> list[str]:
    """Return dangerous-command prompts, excluding identical native deny rules."""
    denied = set(claude_deny_rules(registry))
    rules: list[str] = []
    for tool in CLAUDE_COMMAND_TOOLS:
        seen: set[str] = set()
        for command in registry.get("dangerousCommands", []):
            if tool not in command.get("tools", CLAUDE_COMMAND_TOOLS):
                continue
            for pattern in _command_patterns(command):
                rule = f"{tool}({pattern})"
                if pattern not in seen and rule not in denied:
                    seen.add(pattern)
                    rules.append(rule)
    return rules


def claude_settings_overlay(registry: dict, name: str) -> dict:
    """Return the Claude settings that the profile manages, as a nested object."""
    claude = _profile(registry, name).get("claude", {})
    settings = copy.deepcopy(claude.get("settings", {}))
    deny_rules = claude_deny_rules(registry)
    if deny_rules:
        permissions = settings.setdefault("permissions", {})
        if not isinstance(permissions, dict):
            raise PermissionRegistryError(f"Profile '{name}' claude.settings.permissions must be an object")
        deny = permissions.get("deny", [])
        if not isinstance(deny, list):
            raise PermissionRegistryError(f"Profile '{name}' claude.settings.permissions.deny must be a list")
        permissions["deny"] = deny + [rule for rule in deny_rules if rule not in deny]
    if claude.get("askDangerousCommands"):
        permissions = settings.setdefault("permissions", {})
        if not isinstance(permissions, dict):
            raise PermissionRegistryError(f"Profile '{name}' claude.settings.permissions must be an object")
        explicit = permissions.get("ask", [])
        if not isinstance(explicit, list):
            raise PermissionRegistryError(f"Profile '{name}' claude.settings.permissions.ask must be a list")
        permissions["ask"] = explicit + [rule for rule in claude_ask_rules(registry) if rule not in explicit]
    return settings


def codex_config_overlay(registry: dict, name: str) -> list[tuple[tuple[str, ...], tuple[str, ...], object]]:
    """Return the Codex keys of the profile as (table, key, value); nested objects are tables."""
    items: list[tuple[tuple[str, ...], tuple[str, ...], object]] = []

    def walk(table: tuple[str, ...], values: dict) -> None:
        for key, value in values.items():
            if isinstance(value, dict):
                walk(table + (key,), value)
            elif isinstance(value, (str, bool, int)):
                items.append((table, (key,), value))
            else:
                raise PermissionRegistryError(
                    f"Profile '{name}' codex.config '{'.'.join(table + (key,))}' must be a string, boolean, or integer"
                )

    walk((), _profile(registry, name).get("codex", {}).get("config", {}))
    return items


def toml_value_text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    # A JSON string with ASCII escapes is a valid TOML basic string.
    return json.dumps(value, ensure_ascii=True)


def _codex_prefixes(command: dict) -> list[list[str]]:
    """Return the token prefixes of the Codex rules of one dangerous command.

    A Codex `prefix_rule` matches leading tokens only, so it cannot render a gap (`git -C x push`, a flag after
    other arguments). A command with explicit `gaps` must list broader `codexPrefixes` that cover those forms, or
    the render fails (see `_validate`). `exact` and `needsFlag` narrow only the Claude patterns: the plain prefix
    is a superset, so Codex may prompt for a harmless form. A `claudeOnly` command has no base rule and renders
    only its `codexPrefixes`.
    """
    prefixes = [] if command.get("claudeOnly") else [list(command["prefix"])]
    prefixes.extend(list(extra) for extra in command.get("codexPrefixes", []))
    return prefixes


def codex_rules_text(registry: dict, name: str) -> str | None:
    """Render absolute forbids under every profile and prompts only under the interactive profile."""
    prompt = _profile(registry, name).get("codex", {}).get("rulesFile")
    classes = registry["actionClasses"]
    lines = [RULES_HEADER, f"# Permission profile: {name}\n"]
    seen: set[tuple[str, ...]] = set()
    for entry in registry.get("neverAuthorized", []):
        prefix = tuple(entry["prefix"])
        # Codex cannot match globs or argument gaps. Never broaden an absolute
        # forbid to the entire subcommand: that would block authorized actions.
        if any("*" in token for token in prefix) or entry.get("exact"):
            continue
        for executable in (prefix[0], prefix[0] + ".exe") if prefix[0] in {"git", "gh"} else (prefix[0],):
            variant = (executable, *prefix[1:])
            if variant in seen:
                continue
            seen.add(variant)
            pattern = ", ".join(json.dumps(token) for token in variant)
            justification = json.dumps(f"Never authorized: {entry['reason']}")
            lines.append(f'prefix_rule(pattern=[{pattern}], decision="forbidden", justification={justification})\n')
    if not prompt:
        return "".join(lines) if seen else None
    for command in registry.get("dangerousCommands", []):
        justification = json.dumps(f"Dangerous action ({command['class']}): {classes[command['class']]}")
        for prefix in _codex_prefixes(command):
            if tuple(prefix) in seen:
                continue
            seen.add(tuple(prefix))
            pattern = ", ".join(json.dumps(token) for token in prefix)
            lines.append(f"prefix_rule(pattern=[{pattern}], decision=\"prompt\", justification={justification})\n")
    return "".join(lines)


def check_registry(path: Path | str) -> dict:
    """Load the registry and build every profile's native overlays, which reject a bad value."""
    registry = load_registry(path)
    for name in registry["profiles"]:
        claude_settings_overlay(registry, name)
        codex_config_overlay(registry, name)
        codex_rules_text(registry, name)
    return registry


def describe(registry: dict, name: str) -> dict:
    profile = _profile(registry, name)
    asks = set(profile["askBefore"])
    refuses = set(profile.get("refuseWithoutPriorAuthorization", []))
    return {
        "profile": name,
        "description": profile["description"],
        "askBefore": [action for action in registry["actionClasses"] if action in asks],
        "refuseWithoutPriorAuthorization": [action for action in registry["actionClasses"] if action in refuses],
        "proceedWithoutAsking": [
            action for action in registry["actionClasses"] if action not in asks and action not in refuses
        ],
        "skillOwnedPublication": bool(profile.get("skillOwnedPublication", False)),
        "skillGrants": copy.deepcopy(profile.get("skillGrants", [])),
        "everyProfileGrants": copy.deepcopy(registry.get("everyProfileGrants", [])),
        "neverAuthorized": [entry["reason"] for entry in registry.get("neverAuthorized", [])],
        "automaticPublication": list(registry.get("automaticPublication", [])),
        "protectedRepositories": copy.deepcopy(registry.get("protectedRepositories", [])),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--registry", type=Path, default=None, help="Default: the registry of this checkout.")
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("show", help="Print the active profile and what it asks before or refuses.")
    show.add_argument("--user", default=None, help="Windows account to resolve (default: the current one).")
    show.add_argument("--json", action="store_true")
    commands.add_parser("check", help="Validate the registry and every native overlay.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    path = args.registry or registry_path(Path(__file__).resolve().parents[1])
    try:
        registry = check_registry(path) if args.command == "check" else load_registry(path)
        if args.command == "check":
            print(json.dumps({"valid": True, "registry": os.fspath(path), "profiles": sorted(registry["profiles"])}))
            return 0
        user = args.user if args.user is not None else current_user()
        summary = {"user": user, **describe(registry, active_profile(registry, user))}
    except PermissionRegistryError as exc:
        print(f"permission profiles: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"Permission profile of {user}: {summary['profile']} - {summary['description']}")
        print(f"Ask before: {', '.join(summary['askBefore']) or 'nothing'}")
        refused = ", ".join(summary["refuseWithoutPriorAuthorization"]) or "nothing"
        print(f"Refuse without prior authorization: {refused}")
        if summary["skillOwnedPublication"]:
            print("The invoked skill authorizes the publication its own workflow performs.")
        for grant in summary["skillGrants"]:
            print(f"Skill grant ({grant['skill']}, {grant['class']}): {grant['effect']}")
        print(f"Proceed without asking: {', '.join(summary['proceedWithoutAsking']) or 'nothing'}")
        for entry in summary["protectedRepositories"]:
            print(
                f"Protected under every profile ({entry['repository']}): {', '.join(entry['classes'])}"
                " only on the user's own word naming the exact pull request or push"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
