"""Shared helpers of the replay checks under `.agents/skill-evals/<skill>/replay/<task-id>/check.py`.

`skill_eval_bench.py` runs a check as `python -I check.py --workspace <repo> --output <agent answer>
--base <commit>` after the agent finished. A check builds a list of named results with `result()` and
ends with `finish()`, which prints `{"passed": ..., "checks": [...]}` and returns the exit code: 0 only
when every result passed. Checks judge only observable facts (files, Git state, test runs, the final
answer's text) so the same agent output always gets the same verdict.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from script_helpers import run_captured

TEST_TIMEOUT = 120


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check a replayed skill-eval task.")
    parser.add_argument("--workspace", type=Path, required=True, help="the fixture repository after the agent ran")
    parser.add_argument("--output", type=Path, required=True, help="the agent's final answer")
    parser.add_argument("--base", required=True, help="the commit the task started from")
    return parser.parse_args()


def answer(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def result(name: str, passed: bool, detail: str = "") -> dict:
    return {"name": name, "passed": bool(passed), "detail": detail}


def finish(checks: list[dict]) -> int:
    passed = bool(checks) and all(check["passed"] for check in checks)
    print(json.dumps({"passed": passed, "checks": checks}))
    return 0 if passed else 1


def git(workspace: Path, *args: str, strip: bool = True) -> str:
    """Git's output, or "" on failure; `strip=False` keeps it verbatim, as NUL-separated `-z` paths need."""
    # An unavailable probe must fail the replay, not look like an empty diff.
    completed = run_captured(["git", *args], cwd=workspace, capture_output=True, text=True, encoding="utf-8", timeout=120)
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip() if strip else completed.stdout


def changed_paths(workspace: Path, base: str) -> list[str]:
    """Files that differ from `base`, committed or not, plus untracked files Git does not ignore."""
    # -z returns each path verbatim; without it Git quotes a non-ASCII path, which names no file.
    tracked = git(workspace, "diff", "-z", "--name-only", base, strip=False).split("\0")
    untracked = git(workspace, "ls-files", "-z", "--others", "--exclude-standard", strip=False).split("\0")
    return sorted({path for path in tracked + untracked if path})


def run_python(args: list[str], cwd: Path, timeout: int = TEST_TIMEOUT) -> tuple[bool, str]:
    """Run Python in `cwd`; returns whether it exited 0 and the tail of its output. A timeout is a failure."""
    try:
        completed = run_captured([sys.executable, *args], cwd=cwd, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout} s"
    return completed.returncode == 0, (completed.stdout + completed.stderr).strip()[-300:]


def mentions(text: str, pattern: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE) is not None
