#!/usr/bin/env python3
"""Check that the repository scripts are referenced and that the paths naming them exist.

`references` reads every tracked Markdown, Python, YAML and JSON file outside
`logs/` and reports:

- each backticked `scripts/<path>.py` that names no tracked file, relative to
  the root or to a directory holding the file, such as its skill, unless
  `KNOWN_MISSING` lists it;
- each `scripts/*.py` that no other file names, by its file name, an import of
  its module, or its quoted module name, outside itself and its `scripts/tests/test_<module>*.py` tests. The
  catalogue of `docs/scripts-and-workflows.md` counts as a reference.

`catalogue` compares the rows of `docs/scripts-and-workflows.md`, by the
`../scripts/<name>.py` or `../.github/workflows/<name>.yml` link that opens each
table row, with the tracked `scripts/*.py` and `.github/workflows/*.yml`: a
file without a row, a row naming no tracked file, a second row for one file and
a missing catalogue are errors.

`copies` reports each skill script of `SKILL_SCRIPT_COPIES` that is no longer
byte for byte the same as its source, since the skills ship their own copy.
`--sync-copies` regenerates only those copies from their canonical sources before
running the full check; regeneration errors are reported without further checks.

`run_checks.py` runs the three as the `script-references` check.

Usage:
  python scripts/check_script_references.py [--root <path>] [--sync-copies]

Exit status: 0 without errors, 1 with errors.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

from script_helpers import git_output  # noqa: E402

SCANNED_SUFFIXES = frozenset({".md", ".py", ".yml", ".yaml", ".json"})
BACKTICK_SPAN = re.compile(r"`([^`\n]+)`")
# A repository-root `scripts/` path, not the `scripts/` directory of a skill.
SCRIPT_PATH = re.compile(r"(?<![\w./-])scripts/[\w./-]+?\.py\b")
# The backticked paths that name no tracked file on purpose, by the file that names them.
KNOWN_MISSING = {
    ("claude-mods/README.md", "scripts/tool.py"): "an example name",
    ("scripts/classify_changed_paths.py", "scripts/x.py"): "an example name",
    ("common-problems/windows-short-temp-path-relative-to.md", "scripts/maintain_scheduled_log_retention.py"): "moved to another repository",
    ("docs/instruction-context-budget.md", "scripts/fnmatch.py"): "the module a migration must not add",
    ("scripts/instruction_rule_ledger.py", "scripts/fnmatch.py"): "the module a migration must not add",
    ("docs/evidence-store.md", "scripts/build_index.py"): "a script of the evidence repository",
    ("scripts/tests/test_instruction_drift.py", "scripts/helper.py"): "a test fixture name",
    ("scripts/tests/test_instruction_drift.py", "scripts/absent.py"): "a test fixture name",
}
CATALOGUE = "docs/scripts-and-workflows.md"
LINUX_MOUNTINFO = Path("/proc/self/mountinfo")
CATALOGUED = re.compile(r"scripts/[^/]+\.py|\.github/workflows/[^/]+\.ya?ml")
# The link that opens a catalogue table row, relative to `docs/`.
CATALOGUE_ROW = re.compile(r"^\|\s*\[[^\]]*\]\(\.\./([^)\s]+)\)")
# Generated standalone package copies, mapped to their only maintained source.
SKILL_SCRIPT_COPIES = {
    ".agents/skills/cleanup/scripts/agent_context_command_helpers.py": "scripts/script_helpers.py",
    ".agents/skills/gh-fix-ci/scripts/agent_context_command_helpers.py": "scripts/script_helpers.py",
    ".agents/skills/github-issue-reporter/scripts/agent_context_command_helpers.py": "scripts/script_helpers.py",
    ".agents/skills/implementation-tester/scripts/agent_context_command_helpers.py": "scripts/script_helpers.py",
    ".agents/skills/mod-publisher/scripts/agent_context_command_helpers.py": "scripts/script_helpers.py",
    ".agents/skills/pr-page-explorer/scripts/agent_context_command_helpers.py": "scripts/script_helpers.py",
    ".agents/skills/review-follow-up/scripts/agent_context_command_helpers.py": "scripts/script_helpers.py",
    ".agents/skills/skill-updater/scripts/package_skill.py": ".agents/skills/skill-builder/scripts/package_skill.py",
    ".agents/skills/skill-updater/scripts/quick_validate.py": ".agents/skills/skill-builder/scripts/quick_validate.py",
}


def tracked_files(root: Path) -> list[str]:
    return git_output(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")


def scanned_texts(root: Path, paths: list[str]) -> dict[str, str]:
    texts = {}
    for path in paths:
        if not path or path.startswith("logs/") or Path(path).suffix not in SCANNED_SUFFIXES:
            continue
        try:
            texts[path] = (root / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return texts


def names_tracked_file(path: str, name: str, tracked: set[str]) -> bool:
    """Whether `name` is tracked relative to the root or to a directory holding `path`, such as a skill's."""
    return any(f"{parent.as_posix()}/{name}".removeprefix("./") in tracked for parent in Path(path).parents)


def missing_paths(texts: dict[str, str], tracked: set[str]) -> list[str]:
    errors = []
    for path, text in sorted(texts.items()):
        for number, line in enumerate(text.splitlines(), 1):
            names = dict.fromkeys(name for span in BACKTICK_SPAN.findall(line) for name in SCRIPT_PATH.findall(span))
            errors += [
                f"{path}:{number} names {name}, which does not exist"
                for name in names
                if (path, name) not in KNOWN_MISSING and not names_tracked_file(path, name, tracked)
            ]
    return errors


def unreferenced_scripts(texts: dict[str, str], tracked: set[str]) -> list[str]:
    scripts = sorted(path for path in tracked if re.fullmatch(r"scripts/[^/]+\.py", path))
    errors = []
    for script in scripts:
        module = Path(script).stem
        name = re.compile(
            rf"(?<![\w-]){re.escape(module)}\.py(?![\w-])|\b(?:import|from)\s+{re.escape(module)}\b|[\"']{re.escape(module)}[\"']"
        )
        own = re.compile(rf"scripts/tests/test_{re.escape(module)}\w*\.py")
        if not any(name.search(text) for path, text in texts.items() if path != script and not own.fullmatch(path)):
            errors.append(f"{script} is referenced nowhere; list it in docs/scripts-and-workflows.md or remove it")
    return errors


def references(root: Path) -> dict[str, object]:
    paths = tracked_files(root)
    tracked = set(paths)
    texts = scanned_texts(root, paths)
    errors = missing_paths(texts, tracked) + unreferenced_scripts(texts, tracked)
    return {"fileCount": len(texts), "errors": errors}


def catalogue(root: Path) -> dict[str, object]:
    tracked = {path for path in tracked_files(root) if CATALOGUED.fullmatch(path)}
    try:
        text = (root / CATALOGUE).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return {"rowCount": 0, "errors": [f"{CATALOGUE}: cannot read the catalogue: {error}"]}
    rows: dict[str, int] = {}
    errors = []
    for number, line in enumerate(text.splitlines(), 1):
        match = CATALOGUE_ROW.match(line)
        if not match:
            continue
        path = match.group(1)
        if path in rows:
            errors.append(f"{CATALOGUE}:{number} lists {path} again; its row is on line {rows[path]}")
            continue
        rows[path] = number
        if path not in tracked:
            errors.append(f"{CATALOGUE}:{number} lists {path}, which is not a tracked script or workflow; remove the row")
    errors += [f"{path} has no row in {CATALOGUE}; add one" for path in sorted(tracked - set(rows))]
    return {"rowCount": len(rows), "errors": errors}


def linux_mount_points() -> set[bytes]:
    """Read this process's mount namespace, including same-device bind mounts."""
    points = set()
    for line in LINUX_MOUNTINFO.read_bytes().split(b"\n"):
        if not line:
            continue
        fields = line.split(b" ")
        if len(fields) < 10 or b"-" not in fields[6:-3] or not fields[4].startswith(b"/"):
            raise OSError("cannot establish confinement: invalid Linux mountinfo")
        # The kernel escapes space, tab, newline and backslash as octal bytes.
        point = re.sub(rb"\\(040|011|012|134)", lambda match: bytes([int(match[1], 8)]), fields[4])
        points.add(point)
    if not points:
        raise OSError("cannot establish confinement: empty Linux mountinfo")
    return points


def checked_script(root: Path, relative: str, *, allow_missing: bool = False, create_parents: bool = False) -> tuple[Path, os.stat_result | None]:
    """Reject filesystem aliases and non-regular scripts inside the selected checkout."""
    mount_points = linux_mount_points() if sys.platform.startswith("linux") else set()
    path = root
    parts = Path(relative).parts
    for index, part in enumerate(parts):
        path = path / part
        leaf = index == len(parts) - 1
        if os.fsencode(path) in mount_points:
            raise OSError(f"{path}: mount point is not allowed")
        try:
            info = path.lstat()
        except FileNotFoundError:
            if not allow_missing:
                raise
            if leaf:
                return path, None
            if not create_parents:
                return root / relative, None
            path.mkdir()
            info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise OSError(f"{path}: symbolic link or reparse point is not allowed")
        if leaf:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError(f"{path}: expected a regular, independently linked file")
        elif not stat.S_ISDIR(info.st_mode) or path.is_mount():
            raise OSError(f"{path}: expected an ordinary directory")
    return path, info


def copies(root: Path) -> dict[str, object]:
    errors = []
    root = root.resolve()
    for copy, source in sorted(SKILL_SCRIPT_COPIES.items()):
        try:
            canonical, _ = checked_script(root, source)
            target, _ = checked_script(root, copy)
            same = target.read_bytes() == canonical.read_bytes()
        except OSError as error:
            errors.append(f"{copy}: cannot compare with {source}: {error}")
            continue
        if not same:
            errors.append(f"{copy} differs from {source}; regenerate with --sync-copies")
    return {"copyCount": len(SKILL_SCRIPT_COPIES), "errors": errors}


def replace_copy(root: Path, copy: str, content: bytes, mode: int) -> None:
    """Replace the directory entry, never truncate an existing inode."""
    target, _ = checked_script(root, copy, allow_missing=True, create_parents=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".skill-copy-", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(content)
            handle.close()
            temporary.chmod(mode)
            checked_script(root, copy, allow_missing=True)
            os.replace(temporary, target)
        finally:
            handle.close()
            temporary.unlink(missing_ok=True)


def sync_copies(root: Path) -> dict[str, object]:
    """Regenerate declared copies only; never write back to the canonical sources."""
    errors = []
    pending = []
    root = root.resolve()
    for copy, source in sorted(SKILL_SCRIPT_COPIES.items()):
        try:
            canonical, source_info = checked_script(root, source)
            target, target_info = checked_script(root, copy, allow_missing=True)
            content = canonical.read_bytes()
            if target_info is None or target.read_bytes() != content:
                mode = stat.S_IMODE((target_info or source_info).st_mode)
                pending.append((copy, content, mode))
        except OSError as error:
            errors.append(f"{copy}: cannot read {source} or its copy: {error}")
    updated = []
    if not errors:
        for copy, content, mode in pending:
            try:
                replace_copy(root, copy, content, mode)
                updated.append(copy)
            except OSError as error:
                errors.append(f"{copy}: cannot regenerate: {error}")
                break
    if not errors:
        errors.extend(copies(root)["errors"])
    return {"copyCount": len(SKILL_SCRIPT_COPIES), "updated": updated, "errors": errors}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--sync-copies", action="store_true", help="Regenerate standalone copies before checking")
    arguments = parser.parse_args(argv)
    sync_report = sync_copies(arguments.root) if arguments.sync_copies else None
    if sync_report is not None and sync_report["errors"]:
        report = {"copies": sync_report}
    else:
        report = {
            "references": references(arguments.root),
            "catalogue": catalogue(arguments.root),
            "copies": sync_report if sync_report is not None else copies(arguments.root),
        }
    print(json.dumps(report, indent=2))
    return 1 if any(part["errors"] for part in report.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
