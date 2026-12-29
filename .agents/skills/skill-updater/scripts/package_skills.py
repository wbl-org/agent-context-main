#!/usr/bin/env python3
"""Keep one validated `<skill-name>.zip` of every manifest skill in one directory.

An archive that already matches its skill source is kept as is. Any other skill
is validated and packaged by `package_skill.py`, then replaces its archive. A
`<name>.zip` whose only root is `<name>/` with a `SKILL.md`, and whose name the
manifest no longer declares, is deleted, and so is a staging file that an
interrupted run left behind; every other file is left untouched.
The summary is printed as JSON; the exit status is 1 when a skill failed.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

sys.dont_write_bytecode = True

from package_skill import inspect_archive, package_skill
from quick_validate import manifest_skills

STAGING_PREFIX = ".skills-upload-"
STAGING_SUFFIX = ".tmp"


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else "packaging failed"


def _skill_archive_root(archive: Path) -> str | None:
    """Return the single skill root, or None for a readable non-skill archive.

    Propagate read errors so cleanup can report an unverified candidate for retry.
    """
    try:
        with zipfile.ZipFile(archive) as opened:
            names = [name.replace("\\", "/") for name in opened.namelist() if not name.endswith("/")]
    except zipfile.BadZipFile:
        return None
    roots = {name.split("/", 1)[0] for name in names}
    if len(roots) != 1:
        return None
    root = next(iter(roots))
    return root if f"{root}/SKILL.md" in names else None


def _package_one(skill: Path, destination: Path, repository: Path | None) -> None:
    output = io.StringIO()
    with tempfile.TemporaryDirectory(prefix="skill-package-") as temporary:
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            built = package_skill(skill, temporary, repository)
        if built is None:
            raise RuntimeError(_last_line(output.getvalue()))
        handle, staged = tempfile.mkstemp(
            prefix=f"{STAGING_PREFIX}{destination.stem}-", suffix=STAGING_SUFFIX, dir=destination.parent
        )
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(Path(built).read_bytes())
            os.replace(staged, destination)
        finally:
            Path(staged).unlink(missing_ok=True)


def package_skills(manifest: Path, output_dir: Path, repository: Path | None = None) -> dict[str, object]:
    targets = manifest_skills(manifest)
    if not targets:
        raise RuntimeError("manifest declares no skills")
    output_dir.mkdir(parents=True, exist_ok=True)
    for leftover in output_dir.glob(f"{STAGING_PREFIX}*{STAGING_SUFFIX}"):
        with contextlib.suppress(OSError):
            leftover.unlink()

    packaged: list[str] = []
    current: list[str] = []
    failed: list[dict[str, str]] = []
    for name, skill in targets:
        destination = output_dir / f"{name}.zip"
        if destination.is_file() and inspect_archive(destination, skill)[0]:
            current.append(name)
            continue
        try:
            _package_one(skill, destination, repository)
        except (OSError, RuntimeError, ValueError, zipfile.BadZipFile) as exc:
            failed.append({"name": name, "error": str(exc)})
            continue
        packaged.append(name)

    declared = {name for name, _ in targets}
    removed: list[str] = []
    kept: list[str] = []
    for archive in sorted(output_dir.glob("*.zip")):
        if archive.stem in declared:
            continue
        try:
            if _skill_archive_root(archive) != archive.stem:
                continue
        except OSError:
            # Its contents are unknown: never delete an unverified archive.
            kept.append(archive.name)
            continue
        # An archive open in an upload dialog cannot be deleted; the next run retries.
        try:
            archive.unlink()
            removed.append(archive.name)
        except OSError:
            kept.append(archive.name)

    return {
        "outputDirectory": os.fspath(output_dir),
        "skillCount": len(targets),
        "packaged": packaged,
        "current": current,
        "failed": failed,
        "removed": removed,
        "kept": kept,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument(
        "--repository", type=Path, metavar="CHECKOUT",
        help="trusted checkout that holds the skills: leave out the bytecode caches its Git ignores instead of refusing them",
    )
    args = parser.parse_args()
    try:
        result = package_skills(args.manifest.resolve(), args.output_directory.resolve(), args.repository)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Skill packaging failed: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=True) + "\n")
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
