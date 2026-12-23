#!/usr/bin/env python3
"""Clone tracked repository content through a named ordered exclusion profile."""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import shutil
import stat
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

# Some callers load this module directly by its file path.
_SCRIPTS_DIRECTORY = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIRECTORY not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIRECTORY)

from script_helpers import run_bounded  # noqa: E402


DEFAULT_PROFILE = "repository-content"
DEFAULT_REF = "main"
DEFAULT_REPOSITORY = "https://github.com/wbl-org/agent-context.git"
PROFILE_RULE_FILES = {
    "company-internal": ".agents/company-internal-paths.txt",
    "repository-content": ".agents/repository-content-sync-paths.txt",
}


class SyncError(RuntimeError):
    """Raised when a synchronization profile or clone operation is unsafe."""


@dataclass(frozen=True)
class SyncRule:
    """Represent one ordered exclude or re-include pattern."""

    pattern: str
    include: bool


@dataclass(frozen=True)
class CloneResult:
    """Summarize the files selected and copied by a completed clone."""

    repository_root: Path
    destination: Path
    profile: str
    tracked_file_count: int
    included_file_count: int
    excluded_file_count: int


@dataclass(frozen=True)
class BootstrapResult:
    """Summarize a completed synchronization from a cloneable Git source."""

    repository: str
    ref: str
    destination: Path
    profile: str
    tracked_file_count: int
    included_file_count: int
    excluded_file_count: int


def normalize_repository_path(value: str, *, label: str) -> str:
    """Return a safe repository-relative POSIX path or pattern."""

    normalized = value.replace("\\", "/")
    if (
        not normalized
        or normalized.startswith("/")
        or normalized.endswith("/")
        or ":" in normalized.split("/", 1)[0]
    ):
        raise SyncError(f"Unsafe {label}: {value}")
    segments = normalized.split("/")
    if any(segment in {"", ".", ".."} for segment in segments):
        raise SyncError(f"Unsafe {label}: {value}")
    return normalized


def load_rules(path: Path) -> tuple[SyncRule, ...]:
    """Load ordered exclusion rules from a line-oriented profile file."""

    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError as exc:
        raise SyncError(f"Synchronization rules not found: {path}") from exc

    rules: list[SyncRule] = []
    for line_number, raw_line in enumerate(lines, start=1):
        value = raw_line.strip()
        if not value:
            continue
        include = value.startswith("!")
        pattern_value = value[1:] if include else value
        if not pattern_value or pattern_value.startswith("!"):
            raise SyncError(f"Malformed synchronization rule at line {line_number}: {raw_line}")
        pattern = normalize_repository_path(pattern_value, label="synchronization pattern")
        rules.append(SyncRule(pattern=pattern, include=include))

    if not rules:
        raise SyncError(f"Synchronization rules are empty: {path}")
    return tuple(rules)


def resolve_profile_rules(repository_root: Path, profile: str) -> tuple[SyncRule, ...]:
    """Resolve and load one named synchronization profile from the repository."""

    relative_path = PROFILE_RULE_FILES.get(profile)
    if relative_path is None:
        raise SyncError(f"Unknown synchronization profile: {profile}")
    return load_rules(repository_root / relative_path)


def path_is_included(relative_path: str, rules: Iterable[SyncRule]) -> bool:
    """Apply ordered last-match-wins rules to one repository-relative file path.

    The path and each pattern are case-folded, so that `Logs/Development/x.md`
    is excluded like `logs/Development/x.md` when a case-insensitive checkout
    holds it.
    """

    normalized = normalize_repository_path(relative_path, label="repository path").casefold()
    included = True
    for rule in rules:
        if fnmatch.fnmatchcase(normalized, rule.pattern.casefold()):
            included = rule.include
    return included


def select_paths(
    relative_paths: Iterable[str], rules: Iterable[SyncRule]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Partition a complete file inventory into deterministic included and excluded paths.

    Paths that differ only by case are refused, since rules match case-folded
    and one checkout of them would overwrite the other.
    """

    normalized_paths = sorted(
        {
            normalize_repository_path(path, label="repository path")
            for path in relative_paths
        }
    )
    stable_rules = tuple(rules)
    first_by_folded_path: dict[str, str] = {}
    for path in normalized_paths:
        other = first_by_folded_path.setdefault(path.casefold(), path)
        if other != path:
            raise SyncError(f"Tracked paths differ only by case: {other} and {path}")
    included = tuple(
        path for path in normalized_paths if path_is_included(path, stable_rules)
    )
    included_set = set(included)
    excluded = tuple(path for path in normalized_paths if path not in included_set)
    return included, excluded


def _run_git(repository_root: Path, arguments: list[str]) -> bytes:
    command = [
        "git",
        "-C",
        os.fspath(repository_root),
        *arguments,
    ]
    try:
        result = run_bounded(command, binary=True)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SyncError(f"Git failed: {exc}") from exc
    if result.returncode != 0:
        message = result.stderr.decode(errors="replace").strip()
        raise SyncError(message or f"Git exited with code {result.returncode}")
    return result.stdout


def list_tracked_files(repository_root: Path) -> tuple[str, ...]:
    """Return every tracked file after verifying the supplied path is the Git root."""

    repository_root = repository_root.resolve()
    top_level_output = _run_git(repository_root, ["rev-parse", "--show-toplevel"])
    top_level = Path(os.fsdecode(top_level_output).strip()).resolve()
    if top_level != repository_root:
        raise SyncError(
            f"Repository root must be the Git top level: expected {top_level}, got {repository_root}"
        )

    output = _run_git(repository_root, ["ls-files", "-z"])
    paths = tuple(
        os.fsdecode(entry)
        for entry in output.split(b"\0")
        if entry
    )
    return tuple(
        sorted(
            normalize_repository_path(path, label="tracked repository path")
            for path in paths
        )
    )


def _path_at_or_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def validate_destination(repository_root: Path, destination: Path) -> tuple[Path, Path]:
    """Resolve clone roots and reject existing, overlapping, or root destinations."""

    repository_root = repository_root.resolve()
    destination = destination.resolve(strict=False)
    if destination.exists():
        raise SyncError(f"Clone destination already exists: {destination}")
    if destination == Path(destination.anchor):
        raise SyncError(f"Clone destination cannot be a filesystem root: {destination}")
    if _path_at_or_within(destination, repository_root) or _path_at_or_within(
        repository_root, destination
    ):
        raise SyncError(
            f"Clone destination must not overlap the repository root: {destination}"
        )
    return repository_root, destination


def _copy_tracked_entry(source: Path, destination: Path) -> None:
    source_stat = source.lstat()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if stat.S_ISLNK(source_stat.st_mode):
        destination.symlink_to(os.readlink(source), target_is_directory=source.is_dir())
        return
    if not stat.S_ISREG(source_stat.st_mode):
        raise SyncError(f"Tracked path is not a regular file or symbolic link: {source}")
    shutil.copy2(source, destination, follow_symlinks=False)


def _make_writable_and_retry(function, path: str, _error) -> None:
    """Retry removal after clearing a read-only bit left by Git on Windows."""

    os.chmod(path, stat.S_IRWXU)
    function(path)


def _remove_temporary_tree(path: Path) -> None:
    """Remove one synchronization-owned directory, including read-only Git files."""

    if path.exists():
        shutil.rmtree(path, onerror=_make_writable_and_retry)


def _clone_repository_source(repository: str, ref: str, destination: Path) -> None:
    """Create the private source checkout used only during one synchronization."""

    command = [
        "git",
        "clone",
        "--quiet",
        "--no-tags",
        "--single-branch",
        "--depth",
        "1",
        "--branch",
        ref,
        "--",
        repository,
        os.fspath(destination),
    ]
    try:
        result = run_bounded(command, binary=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SyncError(f"Git clone failed: {exc}") from exc
    if result.returncode != 0:
        message = result.stderr.decode(errors="replace").strip()
        raise SyncError(message or f"Git clone exited with code {result.returncode}")


def _validate_bootstrap_destination(destination: Path) -> Path:
    """Accept only a missing or empty non-root destination."""

    destination = destination.resolve(strict=False)
    if destination == Path(destination.anchor):
        raise SyncError(f"Synchronization destination cannot be a filesystem root: {destination}")
    if destination.exists() and (
        not destination.is_dir() or any(destination.iterdir())
    ):
        raise SyncError(f"Synchronization destination is not empty: {destination}")
    return destination


def _validate_local_source_overlap(repository: str, destination: Path) -> None:
    """Reject a destination that contains or sits inside a local source repository."""

    source = Path(repository).expanduser()
    if not source.exists():
        return
    source = source.resolve()
    if _path_at_or_within(destination, source) or _path_at_or_within(
        source,
        destination,
    ):
        raise SyncError(
            f"Synchronization destination must not overlap the local source: {destination}"
        )


def _publish_payload(
    payload: Path,
    destination: Path,
) -> None:
    """Publish a completed payload while preserving concurrent destination content."""

    if not destination.exists():
        payload.rename(destination)
        return
    if not destination.is_dir() or any(destination.iterdir()):
        raise SyncError(f"Synchronization destination is not empty: {destination}")

    moved_entries: list[str] = []
    try:
        for entry in sorted(payload.iterdir(), key=lambda path: path.name):
            entry.rename(destination / entry.name)
            moved_entries.append(entry.name)
    except Exception:
        for entry_name in reversed(moved_entries):
            published_entry = destination / entry_name
            if os.path.lexists(published_entry):
                published_entry.rename(payload / entry_name)
        raise
    payload.rmdir()


def clone_repository_content(
    repository_root: Path,
    destination: Path,
    *,
    profile: str = DEFAULT_PROFILE,
) -> CloneResult:
    """Clone selected tracked content into a new destination through isolated staging."""

    repository_root, destination = validate_destination(repository_root, destination)
    rules = resolve_profile_rules(repository_root, profile)
    tracked_paths = list_tracked_files(repository_root)
    included_paths, excluded_paths = select_paths(tracked_paths, rules)

    destination_parent = destination.parent
    destination_parent.mkdir(parents=True, exist_ok=True)
    staging = destination_parent / (
        f".{destination.name}.repository-sync-staging-{uuid.uuid4().hex}"
    )
    staging.mkdir()
    try:
        for relative_path in included_paths:
            _copy_tracked_entry(
                repository_root / Path(relative_path),
                staging / Path(relative_path),
            )
        if destination.exists():
            raise SyncError(f"Clone destination appeared during synchronization: {destination}")
        staging.rename(destination)
    except Exception:
        if staging.exists():
            shutil.rmtree(staging)
        raise

    return CloneResult(
        repository_root=repository_root,
        destination=destination,
        profile=profile,
        tracked_file_count=len(tracked_paths),
        included_file_count=len(included_paths),
        excluded_file_count=len(excluded_paths),
    )


def bootstrap_repository_content(
    repository: str | Path,
    destination: Path,
    *,
    profile: str = DEFAULT_PROFILE,
    ref: str = DEFAULT_REF,
) -> BootstrapResult:
    """Synchronize a Git source into a missing or empty destination without helpers."""

    repository_value = os.fspath(repository)
    destination = _validate_bootstrap_destination(destination)
    _validate_local_source_overlap(repository_value, destination)
    destination.parent.mkdir(parents=True, exist_ok=True)

    token = uuid.uuid4().hex
    source_checkout = destination.parent / (
        f".{destination.name}.repository-sync-source-{token}"
    )
    payload = destination.parent / (
        f".{destination.name}.repository-sync-payload-{token}"
    )
    clone_result: CloneResult | None = None
    try:
        _clone_repository_source(repository_value, ref, source_checkout)
        clone_result = clone_repository_content(
            source_checkout,
            payload,
            profile=profile,
        )
        _remove_temporary_tree(source_checkout)
        _publish_payload(payload, destination)
    finally:
        _remove_temporary_tree(source_checkout)
        _remove_temporary_tree(payload)

    if clone_result is None:
        raise SyncError("Synchronization ended without a completed payload")
    return BootstrapResult(
        repository=repository_value,
        ref=ref,
        destination=destination,
        profile=profile,
        tracked_file_count=clone_result.tracked_file_count,
        included_file_count=clone_result.included_file_count,
        excluded_file_count=clone_result.excluded_file_count,
    )


def main() -> int:
    """Parse arguments, bootstrap selected content, and print durable JSON evidence."""

    parser = argparse.ArgumentParser(
        description="Synchronize Agent Context content into a missing or empty directory."
    )
    parser.add_argument("destination", type=Path, nargs="?", default=Path("."))
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument("--repository")
    source_group.add_argument("--repository-root", type=Path)
    parser.add_argument("--ref", default=DEFAULT_REF)
    parser.add_argument(
        "--profile",
        choices=sorted(PROFILE_RULE_FILES),
        default=DEFAULT_PROFILE,
    )
    args = parser.parse_args()
    repository = (
        os.fspath(args.repository_root)
        if args.repository_root is not None
        else args.repository or DEFAULT_REPOSITORY
    )

    try:
        result = bootstrap_repository_content(
            repository,
            args.destination,
            profile=args.profile,
            ref=args.ref,
        )
    except (OSError, SyncError) as exc:
        print(f"repository content synchronization failed: {exc}", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "destination": os.fspath(result.destination),
                "excludedFileCount": result.excluded_file_count,
                "includedFileCount": result.included_file_count,
                "profile": result.profile,
                "ref": result.ref,
                "repository": result.repository,
                "status": "synchronized",
                "trackedFileCount": result.tracked_file_count,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
