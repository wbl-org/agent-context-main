#!/usr/bin/env python3
"""Run a hook script of this folder when it exists, and do nothing when it does not.

The Claude and Codex `Stop` hooks of `setup/claude-local/settings.fragment.json`
and `setup/codex-local/hooks.fragment.json` start `finisher_check.py` through
this launcher. A checkout without that script, such as the public projection,
which withholds it, then ends the turn: Python's exit status 2 for a missing
script would instead block every end of turn.

Usage:
    python scripts/run_optional_hook.py <script name> [script arguments...]

The script name is a file name of this folder, never a path. The script runs as
`__main__` with its own arguments and this folder first on the import path, as
when Python starts it directly, and its exit status is the launcher's. Exit
status: 0 when the script is absent, 2 on a missing or invalid name.
"""

from __future__ import annotations

import runpy
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if not argv or not argv[0] or Path(argv[0]).name != argv[0] or not argv[0].endswith(".py"):
        print("usage: run_optional_hook.py <script name>.py [arguments...]", file=sys.stderr)
        return 2
    script = Path(__file__).resolve().parent / argv[0]
    if not script.is_file():
        return 0
    sys.argv = [str(script), *argv[1:]]
    runpy.run_path(str(script), run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
