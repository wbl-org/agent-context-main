#!/usr/bin/env python3
"""Install, check, or confirm the versioned Claude desktop scheduled tasks.

The PowerShell setup, its validator, and the Claude session sync call this
helper; the Python setup core imports the same module. Every command prints one
JSON object.

- `preflight`: validate the definitions and targets without writing; exit 1
  when setup must stop.
- `install`: write each task's prompt under `<claude-home>/scheduled-tasks` and
  record it; exit 1 when a definition of the Agent Context checkout is invalid.
- `check`: report whether the installed prompts match; exit 3 on drift.
- `sync`: install as the Claude session sync does and return its actions,
  pending registrations, and hook context lines; exit 1 on an error.
- `release`: move a recorded task's installed folder out of the desktop app's
  `scheduled-tasks` directory, which refuses to create a task whose folder
  exists, and print the description, cron, state, and prompt to create it with.
- `confirm`: record that Claude registered, skipped, or retired a pending task
  with the desktop app's scheduled-tasks tools.

`--checkout` names an application checkout whose `.agents/scheduled-tasks`
also installs; it repeats.

Usage:
  python setup/claude-local/claude_scheduled_tasks.py install --agent-context <checkout> --agents-path <agents> --claude-home <claude-home> [--checkout <path>]...
  python setup/claude-local/claude_scheduled_tasks.py release --agents-path <agents> --task <id>
  python setup/claude-local/claude_scheduled_tasks.py confirm --agents-path <agents> --task <id> --outcome registered
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "shared"))

from agent_context_setup import scheduled_tasks  # noqa: E402
from agent_context_setup.paths import SetupError  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    """Return the command-line parser with one subcommand per helper action."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preflight", "install", "check", "sync"):
        command = commands.add_parser(name)
        command.add_argument("--agent-context", required=True, help="Agent Context checkout")
        command.add_argument("--agents-path", required=True, help="shared agents root holding the ownership file")
        command.add_argument("--claude-home", required=True, help="Claude home holding scheduled-tasks")
        command.add_argument("--checkout", action="append", default=[], help="application checkout declaring tasks")
    command = commands.add_parser("release")
    command.add_argument("--agents-path", required=True, help="shared agents root holding the ownership file")
    command.add_argument("--task", required=True, help="task id")
    command = commands.add_parser("confirm")
    command.add_argument("--agents-path", required=True, help="shared agents root holding the ownership file")
    command.add_argument("--task", required=True, help="task id")
    command.add_argument("--outcome", required=True, choices=scheduled_tasks.CONFIRM_OUTCOMES)
    return parser


def run(arguments: argparse.Namespace) -> tuple[int, dict[str, object]]:
    """Run one helper command and return its exit code and JSON result."""
    if arguments.command == "confirm":
        return 0, scheduled_tasks.confirm(arguments.agents_path, arguments.task, arguments.outcome)
    if arguments.command == "release":
        return 0, scheduled_tasks.release(arguments.agents_path, arguments.task)
    if arguments.command == "sync":
        result = scheduled_tasks.session_sync(
            arguments.agent_context, arguments.agents_path, arguments.claude_home, arguments.checkout
        )
        return (1 if result["errors"] else 0), result
    warnings: list[str] = []
    sources = scheduled_tasks.sources_for(arguments.agent_context, arguments.checkout, warnings)
    if arguments.command == "preflight":
        result = scheduled_tasks.preflight(sources, arguments.claude_home, arguments.agents_path)
        code = 0 if result["status"] == "ready" else 1
    elif arguments.command == "install":
        result = scheduled_tasks.install(sources, arguments.agent_context, arguments.claude_home, arguments.agents_path)
        code = 0 if result["status"] == "installed" else 1
    else:
        result = scheduled_tasks.check(sources, arguments.agent_context, arguments.claude_home, arguments.agents_path)
        code = 0 if result["status"] == "present" else 3
    result["warnings"] = warnings + list(result.get("warnings", []))
    return code, result


def main(argv: list[str] | None = None) -> int:
    """Print the command's JSON result; a setup error is printed to stderr with exit 1."""
    arguments = build_parser().parse_args(argv)
    try:
        code, result = run(arguments)
    except (OSError, SetupError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    # ASCII escapes keep the result printable on a pipe whose code page lacks a path's characters.
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
