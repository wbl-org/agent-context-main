#!/usr/bin/env python3
"""Paved road for the shell steps that agents keep assembling as quoted one-liners.

``ac.py json [--key PATH ...] -- COMMAND [ARG ...]`` runs COMMAND without a
shell, keeps its standard error apart from its standard output, parses the
standard output as JSON and prints the selected keys (all of it without
``--key``). A PATH is dotted, with numbers for list items: ``items.0.name``.
The command's standard error is shown only when the command fails or its
output is not JSON, so a warning never breaks the parse.

COMMAND is looked up on the PATH first, so Windows ``.cmd`` shims such as
``npm`` run too; arguments containing ``& | < > ^ % " !`` or a newline are
refused for such a shim, because cmd.exe would parse them.

``ac.py py FILE [ARG ...]`` runs a Python file with UTF-8 output, in place of
``python -c`` strings that need quoting in two shells.

Both modes default to a 120-second command deadline; use --timeout SECONDS
before the command or file for an explicitly longer finite operation.
Exit status: the command's own, 124 on timeout, or 1 when its output is not
JSON or a key is missing.
"""

from __future__ import annotations

import argparse
import math
import json
import os
import shutil
import subprocess
import sys
from typing import Any, Sequence

from script_helpers import GIT_TIMEOUT_SECONDS, run_bounded

_MISSING = object()
_CMD_SHELL_SUFFIXES = (".cmd", ".bat")
_CMD_UNSAFE = set('&|<>^%"!\r\n')


def _utf8_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def select(document: Any, path: str) -> Any:
    """Return the value at a dotted PATH of a JSON document, or ``_MISSING``."""
    current = document
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return _MISSING
    return current


def run_json(command: Sequence[str], keys: Sequence[str], timeout: float = GIT_TIMEOUT_SECONDS) -> int:
    program = shutil.which(command[0]) or command[0]
    if program.lower().endswith(_CMD_SHELL_SUFFIXES):
        unsafe = [argument for argument in command[1:] if _CMD_UNSAFE & set(argument)]
        if unsafe:
            print(
                f"ac.py: {command[0]} runs through cmd.exe, which would parse & | < > ^ % \" ! or a newline in: {unsafe[0]!r}",
                file=sys.stderr,
            )
            return 2
    try:
        done = run_bounded([program, *command[1:]], env=_utf8_env(), timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"ac.py: {command[0]} timed out after {timeout} seconds", file=sys.stderr)
        return 124
    except OSError as error:
        print(f"ac.py: cannot run {command[0]}: {error}", file=sys.stderr)
        return 127
    try:
        document = json.loads(done.stdout)
    except json.JSONDecodeError as error:
        sys.stderr.write(done.stderr)
        print(f"ac.py: the output of {command[0]} is not JSON: {error}", file=sys.stderr)
        return done.returncode or 1
    if done.returncode != 0:
        sys.stderr.write(done.stderr)
    if not keys:
        print(json.dumps(document, ensure_ascii=False, indent=2))
        return done.returncode
    chosen = {key: select(document, key) for key in keys}
    missing = [key for key, value in chosen.items() if value is _MISSING]
    for key in missing:
        print(f"ac.py: no key {key} in the output", file=sys.stderr)
    shown = {key: value for key, value in chosen.items() if value is not _MISSING}
    print(json.dumps(shown, ensure_ascii=False, indent=2))
    return done.returncode or (1 if missing else 0)


def run_py(file: str, args: Sequence[str], timeout: float = GIT_TIMEOUT_SECONDS) -> int:
    if not os.path.isfile(file):
        print(f"ac.py: no such file: {file}", file=sys.stderr)
        return 2
    try:
        return run_bounded([sys.executable, file, *args], env=_utf8_env(),
                           timeout=timeout, inherit_output=True).returncode
    except subprocess.TimeoutExpired:
        print(f"ac.py: {file} timed out after {timeout} seconds", file=sys.stderr)
        return 124
    except OSError as error:
        print(f"ac.py: cannot run {file}: {error}", file=sys.stderr)
        return 127


def positive_timeout(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("timeout must be positive and finite")
    return seconds


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="action", required=True)
    json_parser = commands.add_parser("json", help="run a command and print selected keys of its JSON output")
    json_parser.add_argument("--timeout", type=positive_timeout, default=GIT_TIMEOUT_SECONDS, help="command deadline in seconds")
    json_parser.add_argument("--key", action="append", default=[], help="dotted path to print; repeatable")
    json_parser.add_argument("command", nargs=argparse.REMAINDER, help="-- COMMAND [ARG ...]")
    py_parser = commands.add_parser("py", help="run a Python file with UTF-8 output")
    py_parser.add_argument("--timeout", type=positive_timeout, default=GIT_TIMEOUT_SECONDS, help="command deadline in seconds")
    py_parser.add_argument("file")
    py_parser.add_argument("args", nargs=argparse.REMAINDER)
    options = parser.parse_args(argv)
    if options.action == "py":
        return run_py(options.file, options.args, options.timeout)
    command = options.command[1:] if options.command[:1] == ["--"] else options.command
    if not command:
        parser.error("json needs a command after --")
    return run_json(command, options.key, options.timeout)


if __name__ == "__main__":
    sys.exit(main())
