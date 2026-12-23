#!/usr/bin/env python3
"""Prepare a Claude app session clone of Agent Context for one task.

Run from the session clone of wbl-org/agent-context. The script enables the
versioned pre-push gate (`core.hooksPath` set to `setup/git-hooks`) when no
configuration scope sets it, and reads the effective value again afterwards. A
value from any scope (system, global, local, worktree, or command line) is left
unchanged; the gate is active only when the effective value is
`setup/git-hooks`. It then resolves the scoped instructions with the
`claude-app` runtime profile, writes them as one bundle under
`.cache/instruction-bundles`, and prints JSON with the hooks state, the
fingerprint, the file count, and the bundle path to read.

Usage:
  python3 setup/claude-app/bootstrap.py --source-repository <owner/repository> \
      --mode <read-only|planning|mutation|skill-maintenance> [--mode ...]

Exit status: 0 when the gate is active and the instructions are resolved; 1
when the effective `core.hooksPath` holds another value; 2 when the clone,
Git, or the resolver cannot be used, or the resolver prints unusable JSON.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from script_helpers import run_bounded  # noqa: E402

HOOKS_PATH = "setup/git-hooks"
RUNTIME_PROFILE = "claude-app"
RESOLVER = Path("scripts") / "resolve_instruction_scope.py"
BUNDLE_DIR = Path(".cache") / "instruction-bundles"


class BootstrapError(RuntimeError):
    pass


def git(root: Path, *arguments: str) -> subprocess.CompletedProcess:
    try:
        return run_bounded(["git", "-C", str(root), *arguments])
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BootstrapError(f"Git cannot run: {exc}") from None


def hooks_path(root: Path) -> str | None:
    completed = git(root, "config", "--get", "core.hooksPath")
    if completed.returncode not in (0, 1):
        raise BootstrapError(f"core.hooksPath cannot be read: {completed.stderr.strip() or completed.returncode}")
    return completed.stdout.strip() if completed.returncode == 0 else None


def enable_gate(root: Path) -> dict[str, object]:
    current = hooks_path(root)
    changed = current is None
    if changed:
        if git(root, "config", "--local", "core.hooksPath", HOOKS_PATH).returncode != 0:
            raise BootstrapError("core.hooksPath cannot be set")
        current = hooks_path(root)
    return {"value": current, "active": current == HOOKS_PATH, "changed": changed}


def resolve(root: Path, source_repository: str, modes: list[str]) -> dict[str, object]:
    command = [
        sys.executable,
        str(root / RESOLVER),
        "--repository-root",
        str(root),
        "--runtime-profile",
        RUNTIME_PROFILE,
        "--source-repository",
        source_repository,
        "--bundle-dir",
        str(root / BUNDLE_DIR),
    ]
    for mode in modes:
        command += ["--mode", mode]
    try:
        completed = run_bounded(command)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BootstrapError(f"the instruction resolver cannot run: {exc}") from None
    if completed.returncode != 0:
        raise BootstrapError(f"the instruction resolver failed: {completed.stderr.strip() or completed.returncode}")
    try:
        result = json.loads(completed.stdout)
        return {
            "fingerprint": result["fingerprint"],
            "fileCount": result["fileCount"],
            "bundle": result["bundle"]["path"],
            "bundleReused": result["bundle"]["reused"],
            "repositoryScopeMatched": result["repositoryScopeMatched"],
        }
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise BootstrapError(f"the instruction resolver printed no usable JSON: {exc!r}") from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository-root", type=Path, default=Path("."), help="Session clone of wbl-org/agent-context (default: current directory)")
    parser.add_argument("--source-repository", required=True, help="Exact target repository, owner/repository")
    parser.add_argument("--mode", action="append", required=True, choices=("read-only", "planning", "mutation", "skill-maintenance"))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        top = git(args.repository_root, "rev-parse", "--show-toplevel")
        if top.returncode != 0:
            raise BootstrapError(f"not a Git clone: {args.repository_root}")
        root = Path(top.stdout.strip())
        if not (root / RESOLVER).is_file():
            raise BootstrapError(f"not an Agent Context clone: {RESOLVER.as_posix()} is missing")
        hooks = enable_gate(root)
        instructions = resolve(root, args.source_repository, args.mode)
    except BootstrapError as exc:
        print(f"bootstrap: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"repository": str(root), "hooksPath": hooks, "instructions": instructions}, indent=2))
    return 0 if hooks["active"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
