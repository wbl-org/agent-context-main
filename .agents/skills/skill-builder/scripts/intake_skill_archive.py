#!/usr/bin/env python3
"""Inspect an uploaded skill archive, unpack its one skill, validate it, and repackage it.

Usage:
  intake_skill_archive.py <archive.zip> --work-dir <empty-dir> [--output-dir <dir>] [--no-package]

Follows the skill-builder ZIP intake:

1. Reads the archive without extracting it and counts its `SKILL.md` entrypoints. More than one skill,
   no skill, or a file outside the skill folder blocks the intake.
2. Rejects unsafe members before writing anything: absolute or parent-relative paths, a name ending in
   a dot or a space (which Windows would rename), symbolic links, encrypted members, file or directory
   names that collide when case is ignored, and archives over the size or member limits. `__MACOSX/`
   resource forks are ignored.
3. Unpacks the skill into `--work-dir/<skill-name>` and validates that saved source with
   `quick_validate.py`. A member that cannot be read (a bad checksum or corrupt data) removes what was
   unpacked and exits 2.
4. Without `--no-package`, repackages the valid skill as exactly `skill.zip` in `--output-dir` (default:
   the work directory) with `package_skill.py`, which inspects the archive against the source. A local
   agent that installs through the repository setup passes `--no-package`.

It prints one JSON object. Exit codes: 0 when the skill is valid (and packaged unless `--no-package`), 1
when the intake is blocked, the skill is invalid, or packaging fails, 2 when the archive cannot be read or
the work directory is not empty.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import shutil
import stat
import sys
import zipfile
import zlib
from pathlib import Path, PurePosixPath

sys.dont_write_bytecode = True

import yaml

from package_skill import package_skill
from quick_validate import FRONTMATTER_RE, NAME_RE, check_skill

MAX_MEMBERS = 5000
MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
IGNORED_PREFIX = "__MACOSX/"


class Blocked(Exception):
    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


def member_path(name: str) -> PurePosixPath | None:
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    parts = normalized.rstrip("/").split("/")
    if normalized.startswith("/") or ":" in normalized or any(part in {"", ".", ".."} or part != part.rstrip(". ") for part in parts):
        return None
    return path


def plan(bundle: zipfile.ZipFile) -> tuple[PurePosixPath, list[tuple[zipfile.ZipInfo, PurePosixPath]]]:
    """Return the skill folder inside the archive and the members to unpack, or raise Blocked."""
    reasons: list[str] = []
    members: list[tuple[zipfile.ZipInfo, PurePosixPath]] = []
    seen: dict[str, tuple[str, bool]] = {}
    infos = [info for info in bundle.infolist() if not info.filename.replace("\\", "/").startswith(IGNORED_PREFIX)]
    if len(infos) > MAX_MEMBERS:
        raise Blocked([f"the archive has {len(infos)} members; the limit is {MAX_MEMBERS}"])
    total = sum(info.file_size for info in infos)
    if total > MAX_UNCOMPRESSED_BYTES:
        raise Blocked([f"the archive unpacks to {total:,} bytes; the limit is {MAX_UNCOMPRESSED_BYTES:,}"])
    for info in infos:
        path = member_path(info.filename)
        if path is None:
            reasons.append(f"unsafe member path: {info.filename}")
            continue
        if stat.S_ISLNK(info.external_attr >> 16):
            reasons.append(f"symbolic link: {info.filename}")
            continue
        if info.flag_bits & 0x1:
            reasons.append(f"encrypted member: {info.filename}")
            continue
        if info.is_dir() or info.filename.endswith(("/", "\\")):
            continue
        folders = [folder.as_posix() for folder in reversed(path.parents) if folder != PurePosixPath(".")]
        clash = next((seen[name.casefold()][0] for name in folders if seen.get(name.casefold(), (name, False)) != (name, False)), None)
        key = path.as_posix().casefold()
        if clash is None and key in seen:
            clash = seen[key][0]
        if clash is not None:
            reasons.append(f"members collide when case is ignored: {clash} and {info.filename}")
            continue
        for name in folders:
            seen.setdefault(name.casefold(), (name, False))
        seen[key] = (path.as_posix(), True)
        members.append((info, path))
    if reasons:
        raise Blocked(reasons)

    entrypoints = [path for _, path in members if path.name.lower() == "skill.md"]
    if not entrypoints:
        raise Blocked(["the archive holds no SKILL.md"])
    if len(entrypoints) > 1:
        raise Blocked(
            ["the archive holds more than one skill; this intake takes one skill per archive: "
             + ", ".join(sorted(path.as_posix() for path in entrypoints))]
        )
    root = entrypoints[0].parent
    outside = sorted(path.as_posix() for _, path in members if root != PurePosixPath(".") and root not in path.parents)
    if outside:
        raise Blocked(["files outside the skill folder " + root.as_posix() + ": " + ", ".join(outside)])
    return root, members


def skill_folder_name(bundle: zipfile.ZipFile, root: PurePosixPath, members: list[tuple[zipfile.ZipInfo, PurePosixPath]]) -> str:
    if root != PurePosixPath("."):
        return root.name
    info = next(info for info, path in members if path == PurePosixPath(path.name) and path.name.lower() == "skill.md")
    match = FRONTMATTER_RE.match(bundle.read(info).decode("utf-8", errors="replace").lstrip("﻿"))
    try:
        name = (yaml.safe_load(match.group(1)) or {}).get("name") if match else None
    except (yaml.YAMLError, AttributeError):
        name = None
    return name.strip() if isinstance(name, str) and NAME_RE.fullmatch(name.strip()) else "skill"


def unpack(bundle: zipfile.ZipFile, root: PurePosixPath, members: list[tuple[zipfile.ZipInfo, PurePosixPath]], target: Path) -> int:
    for info, path in members:
        relative = path if root == PurePosixPath(".") else path.relative_to(root)
        destination = target.joinpath(*relative.parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with bundle.open(info) as source, destination.open("wb") as output:
            while chunk := source.read(1024 * 1024):
                output.write(chunk)
    return len(members)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def intake(archive: Path, work_dir: Path, output_dir: Path | None, build_package: bool) -> tuple[int, dict]:
    result: dict = {"archive": str(archive), "status": "error"}
    if work_dir.exists() and (not work_dir.is_dir() or any(work_dir.iterdir())):
        result["error"] = f"the work directory must be empty or absent: {work_dir}"
        return 2, result
    try:
        with zipfile.ZipFile(archive) as bundle:
            try:
                root, members = plan(bundle)
            except Blocked as blocked:
                result.update(status="blocked", reasons=blocked.reasons)
                return 1, result
            name = skill_folder_name(bundle, root, members)
            skill = work_dir / name
            existed = work_dir.exists()
            skill.mkdir(parents=True)
            try:
                result.update(skill=name, extractedTo=str(skill), members=unpack(bundle, root, members, skill))
            except BaseException:
                shutil.rmtree(skill, ignore_errors=True)
                if not existed:
                    with contextlib.suppress(OSError):
                        work_dir.rmdir()
                result.pop("extractedTo", None)
                raise
    except (OSError, zipfile.BadZipFile, RuntimeError, EOFError, zlib.error) as exc:
        result["error"] = f"cannot read the archive: {exc}"
        return 2, result

    errors, warnings = check_skill(skill)
    result.update(errors=errors, warnings=warnings)
    if errors:
        result["status"] = "invalid"
        return 1, result
    if not build_package:
        result["status"] = "validated"
        return 0, result

    log = io.StringIO()
    with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        packaged = package_skill(skill, output_dir or work_dir)
    result["packageLog"] = [line for line in log.getvalue().splitlines() if line.strip()]
    if packaged is None:
        result["status"] = "package-failed"
        return 1, result
    result.update(status="packaged", package={"path": str(packaged), "bytes": packaged.stat().st_size, "sha256": digest(packaged)})
    return 0, result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("archive", type=Path, help="the uploaded skill archive")
    parser.add_argument("--work-dir", type=Path, required=True, help="an empty or absent directory to unpack into")
    parser.add_argument("--output-dir", type=Path, help="where to write skill.zip (default: the work directory)")
    parser.add_argument("--no-package", action="store_true", help="validate only; the local setup installs the skill")
    args = parser.parse_args(argv)
    code, result = intake(args.archive.resolve(), args.work_dir.resolve(), args.output_dir.resolve() if args.output_dir else None, not args.no_package)
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
