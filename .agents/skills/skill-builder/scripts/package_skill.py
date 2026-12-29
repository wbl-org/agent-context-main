#!/usr/bin/env python3
"""Validate and package one complete skill as skill.zip."""

from __future__ import annotations

import argparse
import hashlib
import sys
import tempfile
import zipfile
from pathlib import Path

sys.dont_write_bytecode = True

from quick_validate import is_link, validate_skill, walk_files

MAX_SKILL_ZIP_BYTES = 25 * 1024 * 1024
EXCLUDED_NAMES = {".DS_Store", "Thumbs.db"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".tmp", ".bak", ".swp", ".swo"}


def should_exclude(path: Path) -> bool:
    return (
        path.name in EXCLUDED_NAMES
        or path.name.endswith("~")
        or path.suffix.lower() in EXCLUDED_SUFFIXES
        or "__pycache__" in path.parts
    )


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_files(skill_path: Path) -> dict[Path, str]:
    result: dict[Path, str] = {}
    for path in walk_files(skill_path):
        if not is_link(path) and not should_exclude(path):
            result[path.relative_to(skill_path)] = file_hash(path)
    return result


def inspect_archive(archive: Path, skill_path: Path) -> tuple[bool, str]:
    expected = source_files(skill_path)
    root_name = skill_path.name

    try:
        with zipfile.ZipFile(archive) as bundle:
            names = [name for name in bundle.namelist() if not name.endswith("/")]
            if not names:
                return False, "Archive is empty."
            roots = {Path(name).parts[0] for name in names}
            if roots != {root_name}:
                return False, f"Archive must contain exactly one root directory named {root_name}."
            required = {f"{root_name}/SKILL.md", f"{root_name}/agents/openai.yaml"}
            missing = required - set(names)
            if missing:
                return False, "Archive is missing required file(s): " + ", ".join(sorted(missing))
            if sum(Path(name).name.lower() == "skill.md" for name in names) != 1:
                return False, "Archive must contain exactly one SKILL.md entrypoint."

            with tempfile.TemporaryDirectory(prefix="skill-package-check-") as temp_dir:
                bundle.extractall(temp_dir)
                extracted = Path(temp_dir) / root_name
                actual = source_files(extracted)
                if expected != actual:
                    missing_files = sorted(set(expected) - set(actual))
                    extra_files = sorted(set(actual) - set(expected))
                    changed_files = sorted(
                        path for path in set(expected) & set(actual) if expected[path] != actual[path]
                    )
                    details = []
                    if missing_files:
                        details.append("missing: " + ", ".join(map(str, missing_files)))
                    if extra_files:
                        details.append("extra: " + ", ".join(map(str, extra_files)))
                    if changed_files:
                        details.append("changed: " + ", ".join(map(str, changed_files)))
                    return False, "Archive differs from verified source (" + "; ".join(details) + ")."
    except (OSError, zipfile.BadZipFile) as exc:
        return False, f"Cannot inspect archive: {exc}"

    return True, f"Archive contains {len(expected)} verified files and matches the source."


def package_skill(
    skill_path: str | Path, output_dir: str | Path | None = None, repository: Path | None = None
) -> Path | None:
    skill = Path(skill_path).resolve()
    valid, message = validate_skill(skill, repository)
    print(message)
    if not valid:
        return None

    output = Path(output_dir).resolve() if output_dir else Path.cwd().resolve()
    output.mkdir(parents=True, exist_ok=True)
    final_path = output / "skill.zip"

    with tempfile.NamedTemporaryFile(
        prefix="skill-", suffix=".zip", dir=output, delete=False
    ) as temp_file:
        temp_path = Path(temp_file.name)

    try:
        with zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED) as bundle:
            # Never enter or pack a symlink or junction: its target lies outside the skill.
            for path in walk_files(skill):
                if is_link(path) or should_exclude(path):
                    continue
                if path.resolve() in {temp_path.resolve(), final_path.resolve()}:
                    continue
                arcname = path.relative_to(skill.parent)
                bundle.write(path, arcname)

        size = temp_path.stat().st_size
        if size > MAX_SKILL_ZIP_BYTES:
            print(
                f"Packaging failed: archive is {size:,} bytes; maximum is "
                f"{MAX_SKILL_ZIP_BYTES:,} bytes.",
                file=sys.stderr,
            )
            return None

        inspected, inspection_message = inspect_archive(temp_path, skill)
        print(inspection_message)
        if not inspected:
            return None

        temp_path.replace(final_path)
        print(f"Packaged skill: {final_path} ({size:,} bytes)")
        return final_path
    except (OSError, zipfile.BadZipFile) as exc:
        print(f"Packaging failed: {exc}", file=sys.stderr)
        return None
    finally:
        temp_path.unlink(missing_ok=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("skill_path", help="Path to one skill directory")
    parser.add_argument("output_directory", nargs="?", help="Directory for skill.zip")
    parser.add_argument(
        "--repository", type=Path, metavar="CHECKOUT",
        help="trusted checkout that holds the skill: leave out the bytecode caches its Git ignores instead of refusing them",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    result = package_skill(args.skill_path, args.output_directory, args.repository)
    return 0 if result else 1


if __name__ == "__main__":
    raise SystemExit(main())
