#!/usr/bin/env python3
"""Regenerate the knowledge-base indexes of a commit from the Git hooks.

`setup/git-hooks/pre-commit` runs `staged`. When the commit changes a Markdown
file of `common-problems/` or `code-quality/`, it regenerates both README
indexes from the staged files with `lint_knowledge_base.py`, stages each
changed README in the index being committed, and updates the working copy: the
whole file when it matched the staged one, otherwise only the index section, so
unstaged edits stay unstaged.

`git commit -- <paths>` commits a temporary index, so the regenerated README
reaches the commit while the real index keeps the previous one.
`setup/git-hooks/post-commit` runs `realign`, which sets that entry of the real
index to the committed README when it still holds the replaced one.

Neither command refuses a commit: each failure is a warning, and the Refresh
Knowledge Index workflow, held for now, corrects a stale index pushed to main.

Usage:
  python scripts/refresh_knowledge_index.py staged
  python scripts/refresh_knowledge_index.py realign
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lint_knowledge_base import INDEX_END, INDEX_START, KINDS, KnowledgeBaseError, lint, with_index  # noqa: E402
from script_helpers import run_bounded  # noqa: E402

DIRECTORIES = tuple(kind.directory for kind in KINDS)
KNOWLEDGE_FILE = re.compile(rf"(?:{'|'.join(re.escape(directory) for directory in DIRECTORIES)})/[^/]+\.md")
MARKER = "agent-context-knowledge-index.json"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
WARNING = "Agent Context knowledge-base index"


class GitError(RuntimeError):
    """A Git command that failed."""


def git(root: Path, *arguments: str, stdin: str | None = None, check: bool = True) -> str:
    try:
        completed = run_bounded(["git", *arguments], cwd=root, input_data=stdin)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(f"git {' '.join(arguments)}: {exc}") from exc
    if check and completed.returncode != 0:
        raise GitError(f"git {' '.join(arguments)}: {completed.stderr.strip()}")
    return completed.stdout.strip() if completed.returncode == 0 else ""


def marker_path(root: Path) -> Path:
    return root / git(root, "rev-parse", "--git-path", MARKER)


def index_section(text: str) -> str | None:
    start, end = text.find(INDEX_START), text.find(INDEX_END)
    if start < 0 or end < start:
        return None
    return text[start : end + len(INDEX_END)]


def update_working_copy(root: Path, readme: str, regenerated: Path, staged_blob: str) -> None:
    """Write the regenerated README, or only its index section when the working copy has unstaged edits."""
    working = root / readme
    if not working.is_file():
        return
    if git(root, "hash-object", f"--path={readme}", "--", str(working)) == staged_blob:
        working.write_bytes(regenerated.read_bytes())
        return
    raw = working.read_bytes()
    section = index_section(regenerated.read_bytes().decode("utf-8").replace("\r\n", "\n"))
    updated = with_index(raw.decode("utf-8").replace("\r\n", "\n"), section) if section else None
    if updated is None:
        print(f"{WARNING}: {readme} has unstaged edits around the index markers; its working copy was left as is.", file=sys.stderr)
        return
    newline = "\r\n" if b"\r\n" in raw else "\n"
    working.write_bytes(updated.replace("\n", newline).encode("utf-8"))


def staged(root: Path) -> int:
    marker = marker_path(root)
    marker.unlink(missing_ok=True)
    base = "HEAD" if git(root, "rev-parse", "--verify", "--quiet", "HEAD", check=False) else EMPTY_TREE
    changed = git(root, "diff", "--cached", "--name-only", "--no-renames", "-z", base, "--", *DIRECTORIES).split("\0")
    if not any(KNOWLEDGE_FILE.fullmatch(path) for path in changed):
        return 0
    files = [path for path in git(root, "ls-files", "-z", "--", *DIRECTORIES).split("\0") if KNOWLEDGE_FILE.fullmatch(path)]
    replaced = {}
    with tempfile.TemporaryDirectory(prefix="knowledge-index-") as temporary:
        tree = Path(temporary)
        git(root, "checkout-index", "--force", "-z", "--stdin", f"--prefix={tree.as_posix()}/", stdin="\0".join(files) + "\0")
        report = lint(tree, write_index=True)
        for directory in DIRECTORIES:
            readme = f"{directory}/README.md"
            entry = git(root, "ls-files", "--stage", "--", readme)
            if not entry or not (tree / readme).is_file():
                continue
            mode, staged_blob = entry.split()[:2]
            blob = git(root, "hash-object", "-w", f"--path={readme}", "--", str(tree / readme))
            if blob == staged_blob:
                continue
            git(root, "update-index", "--cacheinfo", f"{mode},{blob},{readme}")
            update_working_copy(root, readme, tree / readme, staged_blob)
            replaced[readme] = {"replaced": staged_blob, "committed": blob}
            print(f"{WARNING}: regenerated and staged {readme}.", file=sys.stderr)
    if replaced:
        marker.write_text(json.dumps(replaced), encoding="utf-8")
    if not report["valid"]:
        print(f"{WARNING}: the entries have errors; run python scripts/lint_knowledge_base.py.", file=sys.stderr)
    return 0


def realign(root: Path) -> int:
    marker = marker_path(root)
    if not marker.is_file():
        return 0
    replaced = json.loads(marker.read_text(encoding="utf-8"))
    marker.unlink()
    for readme, blobs in replaced.items():
        if git(root, "rev-parse", "--verify", "--quiet", f"HEAD:{readme}", check=False) != blobs["committed"]:
            continue
        entry = git(root, "ls-files", "--stage", "--", readme)
        if not entry:
            continue
        mode, blob = entry.split()[:2]
        if blob == blobs["replaced"]:
            git(root, "update-index", "--cacheinfo", f"{mode},{blobs['committed']},{readme}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("staged", "realign"))
    args = parser.parse_args(argv)
    try:
        root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel"))
        return staged(root) if args.command == "staged" else realign(root)
    except (GitError, KnowledgeBaseError, OSError, ValueError, KeyError) as error:
        print(f"{WARNING}: not regenerated ({error}); the commit proceeds.", file=sys.stderr)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
