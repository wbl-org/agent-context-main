#!/usr/bin/env python3
"""Publish an exact filtered Git-tree projection to a generated repository."""

from __future__ import annotations

import argparse
import base64
import codecs
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable, Mapping
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))

from repository_identity import canonical_repository
from script_helpers import run_bounded, GIT_TIMEOUT_SECONDS
from scan_sensitive_content import decode_views
from sync_repository_content import (
    PROFILE_RULE_FILES,
    SyncRule,
    load_rules,
    normalize_repository_path,
    path_is_included,
    select_paths,
)


DEFAULT_BRANCH = "main"
DEFAULT_MAX_ATTEMPTS = 4
PUBLICATION_TARGETS = {
    "wbl-org/agent-context-main": "public",
}
# Projection-only profiles extend the synchronization profiles; `public` is not a
# `sync_repository_content.py` profile because path rules alone cannot keep it clean.
PROJECTION_PROFILE_RULE_FILES = {
    **PROFILE_RULE_FILES,
    "public": ".agents/public-paths.txt",
}
# A profile with a denylist drops every file whose path or text matches one of its
# case-insensitive patterns, read from the same source commit as its rules. Under a
# unit root, the whole unit (one skill, skill evaluation, scheduled task, or mod
# directory) goes.
PROFILE_DENYLIST_FILES = {
    "public": ".agents/public-denylist.txt",
}
CONTENT_EXCLUSION_UNIT_ROOTS = (".agents/skills/", ".agents/skill-evals/", ".agents/scheduled-tasks/", "claude-mods/")
# Registries a denylist profile publishes pruned instead of withholding them: every
# entry that matches the denylist or names a withheld skill is removed, so the
# published registry stays consistent with the published tree. A registry that still
# matches after pruning is withheld like any other file.
PROFILE_PRUNED_REGISTRIES = {
    "public": (
        ".agents/instruction-index.json",
        ".agents/manifest.yaml",
        ".agents/permissions.json",
        ".agents/repository-aliases.json",
        ".agents/routing.json",
        "setup/required/environment.json",
    ),
}
# Script-launcher catalogs of this repository that a profile publishes without the
# entries naming a withheld path, so the published catalog lists only scripts of the
# published tree.
PROFILE_PRUNED_SCRIPT_CATALOGS = {
    "public": ("claude-mods/script-launcher/catalog/wbl-org__agent-context.json",),
}
SKILLS_ROOT = ".agents/skills/"
# The seams of two source string literals (`"a" + "b"`, `"a" "b"`, `"a" + f"b"`): quote,
# optional separator (whitespace, `+` or line continuation) and string prefix, quote.
# Removing them reads a term that a file assembles from parts as the one term it spells.
# The first reading takes a prefix only after a separator, so a whole literal such as
# `"B"` stays a piece; the second also takes one with no separator (`"a"f"b"`). Each
# reading only adds denials.
JOINED_STRING_LITERALS = (
    re.compile(r"[\"'`](?:(?=[\s+\\])\s*(?:[+\\]\s*)*[rbfuRBFU]{0,2})?[\"'`]"),
    re.compile(r"[\"'`]\s*(?:[+\\]\s*)*[rbfuRBFU]{0,2}[\"'`]"),
)
# A denylist profile replaces each source author e-mail listed here (`<source>
# <public>` per line) with its public address, read from the requested source commit.
# An unlisted e-mail is kept only when it is a GitHub noreply address that matches no
# denylist pattern; any other one becomes the publisher e-mail.
PROFILE_AUTHOR_EMAIL_FILES = {
    "public": ".agents/public-author-emails.txt",
}
GITHUB_NOREPLY_SUFFIX = "@users.noreply.github.com"
SOURCE_SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
SUPPORTED_BLOB_MODES = frozenset({"100644", "100755", "120000"})
TARGET_REF = "refs/projection/target-main"
RESCUE_REF_PREFIX = "refs/heads/rescue/"
EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
ZERO_SHA = "0" * 40
IMPORT_BATCH_SIZE = 100
SOURCE_TRAILER = "Projection-Source"
PROFILE_TRAILER = "Projection-Profile"
SNAPSHOT_TRAILER = "Projection-Snapshot"
# Projection commits published before source commits were replayed carry this
# exact message; it stays recognised so the existing derived histories continue.
PROJECTION_MESSAGE_PATTERN = re.compile(
    r"chore\(projection\): publish (?P<profile>\S+) from (?P<source_sha>[0-9a-f]{40})\n"
)
PROJECTION_TRAILERS_PATTERN = re.compile(
    rf"(?:\A|\n){SOURCE_TRAILER}: (?P<source_sha>[0-9a-f]{{40}})\n"
    rf"{PROFILE_TRAILER}: (?P<profile>\S+)\n"
    rf"(?:{SNAPSHOT_TRAILER}: (?P<snapshot_sha>[0-9a-f]{{40}})\n)?\Z"
)
TRAILER_LINE_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*: \S.*")
COMMITTER_HEADER_PATTERN = re.compile(
    r"committer (?P<name>.*) <(?P<email>[^<>]*)> \d+ [+-]\d{4}"
)
IDENTITY_HEADER_PATTERN = re.compile(
    r"(?P<role>author|committer) (?P<name>.*) <(?P<email>[^<>]*)> "
    r"(?P<date>\d+ [+-]\d{4})"
)


class PublicationError(RuntimeError):
    """Raised when an exact, fast-forward-only publication cannot be proven."""


class ProfileRulesMissing(PublicationError):
    """Raised when a source commit predates the rule file of the selected profile."""


@dataclass(frozen=True)
class GitTreeEntry:
    """Represent one blob entry from an exact source commit tree."""

    mode: str
    object_id: str
    path: str


@dataclass(frozen=True)
class ProjectionSnapshot:
    """Describe one complete filtered source snapshot."""

    source_sha: str
    entries: tuple[GitTreeEntry, ...]
    included_paths: tuple[str, ...]
    excluded_paths: tuple[str, ...]
    # Pruned registries and Markdown files without their links to withheld paths:
    # published path and the content that replaces its source blob.
    rewritten: tuple[tuple[str, bytes], ...] = ()

    @property
    def rewritten_paths(self) -> tuple[str, ...]:
        return tuple(path for path, _ in self.rewritten)


@dataclass(frozen=True)
class PublicationResult:
    """Summarize one verified publication or no-op."""

    status: str
    source_sha: str
    target_name: str
    profile: str
    target_head: str
    parent_sha: str | None
    tree_sha: str
    attempts: int
    included_paths: tuple[str, ...]
    excluded_paths: tuple[str, ...]
    verified: bool
    rescued_refs: tuple[str, ...] = ()
    projected_sources: tuple[str, ...] = ()
    rewritten_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class SourceCommit:
    """Carry the identity and message one projection commit copies from its source."""

    sha: str
    parents: tuple[str, ...]
    author_name: str
    author_email: str
    author_date: str
    committer_date: str
    message: str


@dataclass(frozen=True)
class VerificationResult:
    """Summarize an exact target-tree verification."""

    source_sha: str
    target_name: str
    profile: str
    target_head: str
    tree_sha: str
    included_paths: tuple[str, ...]
    excluded_paths: tuple[str, ...]


def validate_target_profile(target_name: str, profile: str) -> None:
    """Require the canonical target-to-profile mapping."""

    required_profile = PUBLICATION_TARGETS.get(canonical_repository(target_name))
    if required_profile is None:
        raise PublicationError(f"Unknown generated target repository: {target_name}")
    if profile != required_profile:
        raise PublicationError(
            f"Generated target {target_name} requires profile {required_profile}, got {profile}"
        )


def _git_environment(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return a Git environment with transient target authentication when supplied."""

    environment = os.environ.copy()
    token = environment.pop("AGENT_CONTEXT_PROJECTION_TOKEN", "")
    if token:
        try:
            config_count = int(environment.get("GIT_CONFIG_COUNT", "0"))
        except ValueError as exc:
            raise PublicationError("GIT_CONFIG_COUNT must be an integer") from exc
        authorization = base64.b64encode(
            f"x-access-token:{token}".encode("utf-8")
        ).decode("ascii")
        # An empty extraheader first drops any header a runner's own Git configuration still sends.
        headers = ("", f"AUTHORIZATION: basic {authorization}")
        environment["GIT_CONFIG_COUNT"] = str(config_count + len(headers))
        for offset, header in enumerate(headers):
            environment[f"GIT_CONFIG_KEY_{config_count + offset}"] = (
                "http.https://github.com/.extraheader"
            )
            environment[f"GIT_CONFIG_VALUE_{config_count + offset}"] = header

    environment.setdefault("GIT_AUTHOR_NAME", "WBLD4A")
    environment.setdefault("GIT_AUTHOR_EMAIL", "actions@users.noreply.github.com")
    environment.setdefault("GIT_COMMITTER_NAME", "WBLD4A")
    environment.setdefault("GIT_COMMITTER_EMAIL", "actions@users.noreply.github.com")
    if extra:
        environment.update(extra)
    return environment


def _run_git(
    repository_root: Path,
    arguments: list[str],
    *,
    input_bytes: bytes | None = None,
    environment: dict[str, str] | None = None,
    check: bool = True,
    timeout: float = GIT_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[bytes]:
    """Run Git with bounded, file-backed byte input and output (no reader threads)."""

    command = [
        "git",
        "-C",
        os.fspath(repository_root),
        *arguments,
    ]
    try:
        result = run_bounded(command, binary=True, input_data=input_bytes, env=environment or _git_environment(), timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PublicationError(f"git {arguments[0]} failed: {exc}") from exc
    if check and result.returncode != 0:
        message = result.stderr.decode(errors="replace").strip()
        raise PublicationError(message or f"Git exited with code {result.returncode}")
    return result


def _git_text(repository_root: Path, arguments: list[str]) -> str:
    return _run_git(repository_root, arguments).stdout.decode(errors="strict").strip()


def _validate_source(source_root: Path, source_sha: str) -> Path:
    """Require an exact full commit SHA in the supplied Git root."""

    if not SOURCE_SHA_PATTERN.fullmatch(source_sha):
        raise PublicationError(
            "Source SHA must be a lowercase 40-character hexadecimal commit ID"
        )
    source_root = source_root.resolve()
    top_level = Path(
        _git_text(source_root, ["rev-parse", "--show-toplevel"])
    ).resolve()
    if top_level != source_root:
        raise PublicationError(
            f"Source root must be the Git top level: expected {top_level}, got {source_root}"
        )
    resolved_commit = _git_text(
        source_root,
        ["rev-parse", "--verify", f"{source_sha}^{{commit}}"],
    )
    if resolved_commit != source_sha:
        raise PublicationError(
            f"Source SHA mismatch: expected {source_sha}, resolved {resolved_commit}"
        )
    return source_root


def _read_profile_file(source_root: Path, source_sha: str, relative_path: str) -> bytes:
    """Return one profile file of the exact source commit, or report that it predates it."""

    exists = _run_git(
        source_root,
        ["cat-file", "-e", f"{source_sha}:{relative_path}"],
        check=False,
    )
    if exists.returncode != 0:
        raise ProfileRulesMissing(
            f"Source commit {source_sha} has no profile file {relative_path}"
        )
    return _run_git(source_root, ["show", f"{source_sha}:{relative_path}"]).stdout


def _load_denylist_at_commit(
    source_root: Path,
    source_sha: str,
    profile: str,
) -> tuple[re.Pattern[str], ...]:
    """Load the profile's case-insensitive content denylist from the exact source commit."""

    denylist_path = PROFILE_DENYLIST_FILES.get(profile)
    if denylist_path is None:
        return ()
    text = _read_profile_file(source_root, source_sha, denylist_path).decode("utf-8")
    patterns: list[re.Pattern[str]] = []
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        value = raw_line.strip()
        if not value:
            continue
        try:
            patterns.append(re.compile(value, re.IGNORECASE))
        except re.error as exc:
            raise PublicationError(
                f"Malformed denylist pattern at {denylist_path}:{line_number}: {exc}"
            ) from exc
    if not patterns:
        raise PublicationError(f"Denylist is empty: {denylist_path}")
    return tuple(patterns)


def _load_author_emails_at_commit(
    source_root: Path,
    source_sha: str,
    profile: str,
) -> dict[str, str]:
    """Load the profile's source-to-public author e-mail map; a missing file maps nothing."""

    mapping_path = PROFILE_AUTHOR_EMAIL_FILES.get(profile)
    if mapping_path is None:
        return {}
    try:
        text = _read_profile_file(source_root, source_sha, mapping_path).decode("utf-8")
    except ProfileRulesMissing:
        return {}
    except UnicodeDecodeError as exc:
        raise PublicationError(f"Author e-mail mapping is not UTF-8: {mapping_path}") from exc
    mapping: dict[str, str] = {}
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        value = raw_line.split("#", 1)[0].strip()
        if not value:
            continue
        fields = value.split()
        if len(fields) != 2:
            raise PublicationError(
                f"Malformed author e-mail mapping at {mapping_path}:{line_number}"
            )
        mapping[fields[0].lower()] = fields[1]
    return mapping


@dataclass(frozen=True)
class PublicationPolicy:
    """Carry what a denylist profile applies to every published tree and commit."""

    profile: str
    patterns: tuple[re.Pattern[str], ...] = ()
    registries: frozenset[str] = frozenset()
    author_emails: Mapping[str, str] = field(default_factory=dict)
    # Whether a blob's text matches the denylist, by object id: a replay reads each
    # blob once instead of once per replayed commit.
    blob_denials: dict[str, bool] = field(default_factory=dict, compare=False)
    # Markdown blob bytes by object id, for the link reduction of each replayed tree.
    markdown_blobs: dict[str, bytes] = field(default_factory=dict, compare=False)


def _content_exclusion_unit(path: str) -> str | None:
    """Return the directory dropped as a whole when one of its files is denied.

    The unit is case-folded, as the path rules match case-folded paths, so a file
    under any case variant of a unit root or unit directory names the same unit.
    """

    folded = path.casefold()
    for root in CONTENT_EXCLUSION_UNIT_ROOTS:
        remainder = folded[len(root):] if folded.startswith(root) else ""
        if "/" in remainder:
            return root + remainder.split("/", 1)[0] + "/"
    return None


def _read_blobs(source_root: Path, entries: Iterable[GitTreeEntry]) -> dict[str, bytes]:
    """Return the exact bytes of each entry's blob, read in one batch."""

    entries = tuple(entries)
    if not entries:
        return {}
    listing = _run_git(
        source_root,
        ["cat-file", "--batch"],
        input_bytes="".join(f"{entry.object_id}\n" for entry in entries).encode("ascii"),
    ).stdout
    contents: dict[str, bytes] = {}
    offset = 0
    for entry in entries:
        header_end = listing.index(b"\n", offset)
        header = listing[offset:header_end].decode("ascii").split(" ")
        if len(header) != 3 or header[0] != entry.object_id or header[1] != "blob":
            raise PublicationError(f"Unexpected object while scanning {entry.path}")
        start = header_end + 1
        size = int(header[2])
        contents[entry.path] = listing[start : start + size]
        offset = start + size + 1
    return contents


def _matches_any(text: str, patterns: tuple[re.Pattern[str], ...]) -> bool:
    return any(pattern.search(text) for pattern in patterns)


def _blob_matches_any(blob: bytes, patterns: tuple[re.Pattern[str], ...]) -> bool:
    """Return whether any reading of `blob` matches: lenient UTF-8, or one the sensitive scan reads.

    The scan's readings decode UTF-16 and UTF-32 text and read NUL-bearing bytes
    without their NULs, so a denied term in wide or mixed text is found too. Each
    reading is also matched with the seams of adjacent string literals removed,
    so a term split as `"Part" + "Two"` is denied as well.
    """

    readings = (blob.decode("utf-8", errors="replace"), *decode_views(blob))
    return any(
        _matches_any(text, patterns)
        or any(_matches_any(seam.sub("", text), patterns) for seam in JOINED_STRING_LITERALS)
        for text in readings
    )


def _apply_content_exclusions(
    source_root: Path,
    snapshot: ProjectionSnapshot,
    patterns: tuple[re.Pattern[str], ...],
    exempt_paths: frozenset[str] = frozenset(),
    blob_denials: dict[str, bool] | None = None,
    markdown_blobs: dict[str, bytes] | None = None,
) -> ProjectionSnapshot:
    """Drop every included file whose path or text matches the denylist.

    A matching file under a unit root drops its whole unit, so a skill is either
    published complete or not at all. Blobs are decoded leniently, as UTF-8 and
    as every reading of the sensitive scan, UTF-16 and UTF-32 included: a
    binary file is denied only when a pattern matches one of those readings.
    Exempt paths (the registries pruned afterwards) are left for the pruning
    step. A `blob_denials` cache, valid for these patterns only, holds each
    blob's text verdict by object id, so only blobs missing from it are read; a
    `markdown_blobs` cache receives the bytes of each Markdown blob read, for the
    link reduction.
    """

    if not patterns or not snapshot.entries:
        return snapshot
    denials = {} if blob_denials is None else blob_denials
    scanned = [entry for entry in snapshot.entries if entry.path not in exempt_paths]
    unread = {entry.object_id: entry for entry in scanned if entry.object_id not in denials}
    unread_ids = {entry.path: object_id for object_id, entry in unread.items()}
    for path, blob in _read_blobs(source_root, unread.values()).items():
        denials[unread_ids[path]] = _blob_matches_any(blob, patterns)
        if markdown_blobs is not None and path.casefold().endswith(".md"):
            markdown_blobs[unread_ids[path]] = blob
    denied_paths = {
        entry.path
        for entry in scanned
        if _matches_any(entry.path, patterns) or denials[entry.object_id]
    }
    denied_units = {
        unit for unit in (_content_exclusion_unit(path) for path in denied_paths) if unit
    }
    kept = tuple(
        entry
        for entry in snapshot.entries
        if entry.path not in denied_paths
        and not any(entry.path.casefold().startswith(unit) for unit in denied_units)
    )
    kept_paths = tuple(entry.path for entry in kept)
    kept_set = set(kept_paths)
    newly_excluded = [path for path in snapshot.included_paths if path not in kept_set]
    return ProjectionSnapshot(
        source_sha=snapshot.source_sha,
        entries=kept,
        included_paths=kept_paths,
        excluded_paths=tuple(sorted((*snapshot.excluded_paths, *newly_excluded))),
    )


def _withheld_skill_names(snapshot: ProjectionSnapshot) -> frozenset[str]:
    """Name, case-folded, every source skill (a directory holding `SKILL.md`) that is not published.

    Paths compare case-folded, as the path rules match them.
    """

    published = set(snapshot.included_paths)
    return frozenset(
        folded[: -len("/skill.md")].rsplit("/", 1)[-1]
        for path, folded in ((path, path.casefold()) for path in snapshot.excluded_paths)
        if folded.startswith(SKILLS_ROOT) and folded.endswith("/skill.md") and path not in published
    )


_PRUNED = object()
_YAML_ITEM_PATTERN = re.compile(r"^( *)- ")
_YAML_FIELD_PATTERN = re.compile(r"^ *(?:- +)?(?:(?P<key>[^:#\s][^:#]*?) *: *)?(?P<value>.*?) *$")


def _json_mentions(value: object, drops: "Callable[[str], bool]") -> bool:
    if isinstance(value, dict):
        return any(drops(key) or _json_mentions(item, drops) for key, item in value.items())
    if isinstance(value, list):
        return any(_json_mentions(item, drops) for item in value)
    return isinstance(value, str) and drops(value)


def _prune_json(value: object, drops: "Callable[[str], bool]") -> object:
    """Drop each key, string, or whole list element that mentions a dropped value."""

    if isinstance(value, dict):
        pruned_dict = {}
        for key, item in value.items():
            if drops(key):
                continue
            pruned = _prune_json(item, drops)
            if pruned is not _PRUNED:
                pruned_dict[key] = pruned
        return pruned_dict
    if isinstance(value, list):
        return [
            _prune_json(item, drops)
            for item in value
            if not _json_mentions(item, drops)
        ]
    if isinstance(value, str) and drops(value):
        return _PRUNED
    return value


def _yaml_line_mentions(line: str, drops: "Callable[[str], bool]") -> bool:
    match = _YAML_FIELD_PATTERN.match(line.rstrip("\r\n"))
    if match is None:
        return drops(line)
    key = match.group("key") or ""
    value = match.group("value").strip("'\"")
    return drops(line) or bool(key and drops(key)) or bool(value and drops(value))


def _prune_yaml_list_items(text: str, drops: "Callable[[str], bool]") -> str:
    """Drop each YAML list item (with its nested lines) that mentions a dropped value.

    Inner items are judged first, so an outer item is dropped only for its own lines.
    """

    lines = text.splitlines(keepends=True)
    blocks: list[tuple[int, int, int]] = []
    for start, line in enumerate(lines):
        match = _YAML_ITEM_PATTERN.match(line)
        if match is None:
            continue
        indent = len(match.group(1))
        end = start + 1
        while end < len(lines) and (
            not lines[end].strip() or len(lines[end]) - len(lines[end].lstrip(" ")) > indent
        ):
            end += 1
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
        blocks.append((indent, start, end))
    dropped: set[int] = set()
    for _, start, end in sorted(blocks, key=lambda block: -block[0]):
        if any(
            _yaml_line_mentions(lines[index], drops)
            for index in range(start, end)
            if index not in dropped
        ):
            dropped.update(range(start, end))
    return "".join(line for index, line in enumerate(lines) if index not in dropped)


def _prune_registry_text(path: str, text: str, drops: "Callable[[str], bool]") -> str:
    if path.endswith(".json"):
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            return text
        pruned = _prune_json(value, drops)
        if pruned == value:
            return text
        return json.dumps(pruned, indent=2, ensure_ascii=False) + "\n"
    if path.endswith((".yaml", ".yml")):
        return _prune_yaml_list_items(text, drops)
    return text


def _prune_registries(
    source_root: Path,
    snapshot: ProjectionSnapshot,
    patterns: tuple[re.Pattern[str], ...],
    registries: frozenset[str],
) -> ProjectionSnapshot:
    """Publish each registry without the entries that match the denylist or name a
    withheld skill; withhold a registry that still matches after pruning."""

    present = [entry for entry in snapshot.entries if entry.path in registries]
    if not patterns or not present:
        return snapshot
    withheld = _withheld_skill_names(snapshot)

    def drops(value: str) -> bool:
        return _matches_any(value, patterns) or any(
            segment.casefold() in withheld for segment in value.strip().split("/")
        )

    blobs = _read_blobs(source_root, present)
    rewritten: list[tuple[str, bytes]] = []
    denied: set[str] = set()
    for entry in present:
        try:
            text = blobs[entry.path].decode("utf-8")
        except UnicodeDecodeError:
            denied.add(entry.path)
            continue
        pruned = _prune_registry_text(entry.path, text, drops)
        if _matches_any(entry.path, patterns) or _matches_any(pruned, patterns):
            denied.add(entry.path)
        elif pruned != text:
            rewritten.append((entry.path, pruned.encode("utf-8")))
    kept = tuple(entry for entry in snapshot.entries if entry.path not in denied)
    return ProjectionSnapshot(
        source_sha=snapshot.source_sha,
        entries=kept,
        included_paths=tuple(entry.path for entry in kept),
        excluded_paths=tuple(sorted((*snapshot.excluded_paths, *denied))),
        rewritten=tuple(rewritten),
    )


# A Markdown inline image, then an inline link whose text may hold two levels of
# brackets (such as an image badge) and backslash escapes: a target without spaces
# or parentheses and an optional title in double quotes, single quotes or parentheses.
_MARKDOWN_LINK_TARGET = r"\((?P<target>[^()\s]+)(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?\s*\)"
_MARKDOWN_TEXT_CHAR = r"(?:\\[^\n]|[^\[\]\\\n])"
_MARKDOWN_LINK_TEXT = (
    r"\[(?P<text>(?:" + _MARKDOWN_TEXT_CHAR
    + r"|\[(?:" + _MARKDOWN_TEXT_CHAR + r"|\[" + _MARKDOWN_TEXT_CHAR + r"*\])*\])*)\]"
)
_MARKDOWN_IMAGE_PATTERN = re.compile(r"!" + _MARKDOWN_LINK_TEXT + _MARKDOWN_LINK_TARGET)
_MARKDOWN_LINK_PATTERN = re.compile(_MARKDOWN_LINK_TEXT + _MARKDOWN_LINK_TARGET)
# A fence may follow blockquote markers, list markers and indentation; a backtick
# fence whose info string holds a backtick is an inline code span instead.
_MARKDOWN_FENCE_PATTERN = re.compile(
    r"^(?:[ \t]*(?:>|(?:[-*+]|\d+[.)])(?=[ \t])))*[ \t]*(?P<fence>`{3,}(?![^\n]*`)|~{3,})"
)
_MARKDOWN_QUOTE_PREFIX_PATTERN = re.compile(r"(?:[ \t]*>)*")
_MARKDOWN_LIST_MARKER_PATTERN = re.compile(r"(?:^|[ \t>])(?:[-*+]|\d+[.)])[ \t]")
_MARKDOWN_CODE_SPAN_PATTERN = re.compile(r"(?<!`)(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`)")
_URL_SCHEME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def _withheld_link_target(source_path: str, target: str, published: "Callable[[str], bool]") -> bool:
    """Return whether a relative link of `source_path` names a path the projection does not publish.

    Absolute URLs, anchors and links that leave the repository are kept. A target
    is published when it is a published file or a directory holding one.
    """

    if _URL_SCHEME_PATTERN.match(target) or target.startswith(("#", "<", "//")):
        return False
    path = unquote(target.split("#", 1)[0].split("?", 1)[0])
    if not path:
        return False
    base = "" if path.startswith("/") else posixpath.dirname(source_path)
    resolved = posixpath.normpath(posixpath.join(base, path.lstrip("/")))
    if resolved == ".." or resolved.startswith("../"):
        return False
    return not published("" if resolved == "." else resolved)


def _unlink_line(source_path: str, line: str, published: "Callable[[str], bool]") -> str:
    """Replace each image, then each link, of one line that targets a withheld path by its text.

    The text of every image or link is reduced in turn, so a link nested in the
    text of a kept or reduced one is reduced too.
    """

    for pattern in (_MARKDOWN_IMAGE_PATTERN, _MARKDOWN_LINK_PATTERN):
        code_spans = [span.span() for span in _MARKDOWN_CODE_SPAN_PATTERN.finditer(line)]

        def unlink(match: re.Match[str]) -> str:
            if any(start <= match.start() < end for start, end in code_spans):
                return match.group(0)
            text = _unlink_line(source_path, match.group("text"), published)
            if _withheld_link_target(source_path, match.group("target"), published):
                return text
            whole, offset = match.group(0), match.start()
            return whole[: match.start("text") - offset] + text + whole[match.end("text") - offset :]

        line = pattern.sub(unlink, line)
    return line


def _indent_width(line: str) -> int:
    """Return the width of the leading whitespace of `line`, a tab stopping every four columns."""

    expanded = line.expandtabs(4)
    return len(expanded) - len(expanded.lstrip(" "))


def _unlink_withheld_targets_text(source_path: str, text: str, published: "Callable[[str], bool]") -> str:
    """Replace each Markdown image or link to a withheld path by its text.

    Fenced code blocks and code spans are left unchanged; an indented code block
    is not recognized, so a link in one is reduced like any other.

    A fence closes on a fence of the same character at least as long as the one
    that opened it with only whitespace after it, or on a non-blank line with fewer `>` markers than its
    opening line, or, for a fence opened on a list marker line outside a
    blockquote, indented less than the item's content. Any other fence stays
    open until its closing fence, which only keeps more text unchanged. A code
    span is delimited by equal backtick runs on one line.
    """

    lines = text.splitlines(keepends=True)
    fence = ""
    quotes = 0
    content_indent = 0
    for index, line in enumerate(lines):
        if fence and line.strip():
            prefix = _MARKDOWN_QUOTE_PREFIX_PATTERN.match(line).group(0)
            if prefix.count(">") < quotes or (
                not quotes and _indent_width(line) < content_indent
            ):
                fence = ""
        match = _MARKDOWN_FENCE_PATTERN.match(line)
        if match and not fence:
            container = line[: match.start("fence")]
            quotes = container.count(">")
            listed = _MARKDOWN_LIST_MARKER_PATTERN.search(container) is not None
            content_indent = len(container.expandtabs(4)) if listed and not quotes else 0
        if match:
            marker = match.group("fence")
            if not fence:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence) and not line[match.end():].strip():
                fence = ""
            continue
        if not fence and "](" in line:
            lines[index] = _unlink_line(source_path, line, published)
    return "".join(lines)


def _unlink_withheld_targets(
    source_root: Path,
    snapshot: ProjectionSnapshot,
    patterns: tuple[re.Pattern[str], ...],
    blob_cache: dict[str, bytes] | None = None,
) -> ProjectionSnapshot:
    """Publish each Markdown file with its links to withheld paths reduced to their text.

    A link to a file or directory the projection does not publish would be broken
    in the published tree, so its text stays and its target goes. A file whose
    rewritten text matches the denylist (read as the content exclusions read a
    blob) is withheld with its unit, like any other denied file; the reduction then
    runs again against the smaller tree, until no file is newly withheld. A
    `blob_cache` holds each Markdown blob's bytes by object id, so a replay reads
    each blob once across its commits.
    """

    if not patterns:
        return snapshot
    registries = dict(snapshot.rewritten)
    markdown = [
        entry
        for entry in snapshot.entries
        if entry.path.casefold().endswith(".md")
        and entry.mode != "120000"
        and entry.path not in registries
    ]
    markdown_paths = {entry.path for entry in markdown} | {
        path for path in registries if path.casefold().endswith(".md")
    }
    cache = {} if blob_cache is None else blob_cache
    unread = {entry.object_id: entry for entry in markdown if entry.object_id not in cache}
    unread_ids = {entry.path: object_id for object_id, entry in unread.items()}
    for path, blob in _read_blobs(source_root, unread.values()).items():
        cache[unread_ids[path]] = blob
    sources = dict(registries)
    sources.update((entry.path, cache[entry.object_id]) for entry in markdown)
    entries = snapshot.entries
    excluded = set(snapshot.excluded_paths)
    while True:
        published_files = {entry.path for entry in entries}
        published_directories = {
            "/".join(parts[:depth])
            for parts in (path.split("/") for path in published_files)
            for depth in range(len(parts))
        }

        def published(path: str) -> bool:
            return path in published_files or path in published_directories

        rewritten = {path: content for path, content in registries.items() if path in published_files}
        denied: set[str] = set()
        for path in sorted(markdown_paths & published_files):
            try:
                text = sources[path].decode("utf-8")
            except UnicodeDecodeError:
                continue
            unlinked = _unlink_withheld_targets_text(path, text, published)
            if unlinked == text:
                continue
            content = unlinked.encode("utf-8")
            if _blob_matches_any(content, patterns):
                denied.add(path)
            else:
                rewritten[path] = content
        if not denied:
            break
        units = {unit for unit in (_content_exclusion_unit(path) for path in denied) if unit}
        dropped = {
            entry.path
            for entry in entries
            if entry.path in denied or any(entry.path.casefold().startswith(unit) for unit in units)
        }
        excluded.update(dropped)
        entries = tuple(entry for entry in entries if entry.path not in dropped)
    return ProjectionSnapshot(
        source_sha=snapshot.source_sha,
        entries=entries,
        included_paths=tuple(entry.path for entry in entries),
        excluded_paths=tuple(sorted(excluded)),
        rewritten=tuple(sorted(rewritten.items())),
    )


_CATALOG_GLOB_PARTS = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}


def _catalog_glob(pattern: str) -> re.Pattern[str]:
    """Read a catalog path or glob as the script launcher's `matchesGlob` does:
    `**/` spans folders, `*` and `?` stay within one, and case is ignored."""

    parts = re.split(r"(\*\*/?|\*|\?)", pattern.strip().replace("\\", "/"))
    return re.compile("".join(_CATALOG_GLOB_PARTS.get(part, re.escape(part)) for part in parts), re.IGNORECASE)


def _prune_script_catalog_text(text: str, excluded: set[str], published: set[str]) -> str:
    try:
        catalog = json.loads(text)
    except json.JSONDecodeError:
        return text
    if not isinstance(catalog, dict):
        return text

    withheld = {path.casefold() for path in excluded} - {path.casefold() for path in published}

    def names_withheld(command: object) -> bool:
        if not isinstance(command, str):
            return False
        command = command.replace("\\", "/")
        try:
            words = shlex.split(command)
        except ValueError:
            words = command.split()
        return any(re.sub(r"^(?:\./)+", "", word).casefold() in withheld for word in words)

    def keeps(pattern: object) -> bool:
        if not isinstance(pattern, str):
            return True
        glob = _catalog_glob(pattern)
        if any(glob.fullmatch(path) for path in published):
            return True
        return not any(glob.fullmatch(path) for path in excluded)

    pruned = dict(catalog)
    scripts = catalog.get("scripts")
    if isinstance(scripts, list):
        pruned["scripts"] = [
            entry
            for entry in scripts
            if not (isinstance(entry, dict) and names_withheld(entry.get("command")))
        ]
    discovered = catalog.get("discovered")
    if isinstance(discovered, dict):
        pruned["discovered"] = {
            key: [pattern for pattern in value if keeps(pattern)] if isinstance(value, list) else value
            for key, value in discovered.items()
        }
    if pruned == catalog:
        return text
    return json.dumps(pruned, indent=2, ensure_ascii=False) + "\n"


def _prune_script_catalogs(
    source_root: Path,
    snapshot: ProjectionSnapshot,
    patterns: tuple[re.Pattern[str], ...],
    catalogs: frozenset[str],
) -> ProjectionSnapshot:
    """Publish each script-launcher catalog without the entries that name a withheld path.

    Run on the final tree: a `scripts` entry goes when a word of its command is a
    source path the projection withholds, and a `discovered` path or glob goes when
    it matches such a path and no published one, read as the launcher reads it
    (slashes either way, case ignored). A catalog left whole keeps its bytes; one
    whose pruned text matches the denylist is withheld alone (its mod stays published).
    """

    present = [entry for entry in snapshot.entries if entry.path in catalogs]
    if not present:
        return snapshot
    published = set(snapshot.included_paths)
    excluded = set(snapshot.excluded_paths) - published
    rewritten = dict(snapshot.rewritten)
    denied: set[str] = set()
    sources = _read_blobs(source_root, [entry for entry in present if entry.path not in rewritten])
    sources.update((entry.path, rewritten[entry.path]) for entry in present if entry.path in rewritten)
    for path, blob in sources.items():
        try:
            text = blob.decode("utf-8")
        except UnicodeDecodeError:
            continue
        pruned = _prune_script_catalog_text(text, excluded, published)
        if pruned == text:
            continue
        if _blob_matches_any(pruned.encode("utf-8"), patterns):
            denied.add(path)
            rewritten.pop(path, None)
        else:
            rewritten[path] = pruned.encode("utf-8")
    kept = tuple(entry for entry in snapshot.entries if entry.path not in denied)
    return ProjectionSnapshot(
        source_sha=snapshot.source_sha,
        entries=kept,
        included_paths=tuple(entry.path for entry in kept),
        excluded_paths=tuple(sorted((*snapshot.excluded_paths, *denied))),
        rewritten=tuple(sorted(rewritten.items())),
    )


def _store_rewritten_blobs(
    repository_root: Path,
    snapshot: ProjectionSnapshot,
) -> ProjectionSnapshot:
    """Write each rewritten file into the private repository and point its entry at it."""

    if not snapshot.rewritten:
        return snapshot
    object_ids = {
        path: _run_git(
            repository_root,
            ["hash-object", "-w", "--stdin"],
            input_bytes=content,
        ).stdout.decode("ascii").strip()
        for path, content in snapshot.rewritten
    }
    return replace(
        snapshot,
        entries=tuple(
            replace(entry, object_id=object_ids[entry.path])
            if entry.path in object_ids
            else entry
            for entry in snapshot.entries
        ),
    )


def _load_rules_at_commit(
    source_root: Path,
    source_sha: str,
    profile: str,
) -> tuple[SyncRule, ...]:
    """Load the selected rule file from the exact source commit, not the worktree."""

    rule_path = PROJECTION_PROFILE_RULE_FILES.get(profile)
    if rule_path is None:
        raise PublicationError(f"Unknown synchronization profile: {profile}")
    rule_bytes = _read_profile_file(source_root, source_sha, rule_path)
    with tempfile.TemporaryDirectory(prefix="agent-context-projection-rules-") as temporary:
        materialized_rules = Path(temporary) / "rules.txt"
        materialized_rules.write_bytes(rule_bytes)
        try:
            return load_rules(materialized_rules)
        except (OSError, RuntimeError) as exc:
            raise PublicationError(str(exc)) from exc


def _parse_tree_entries(output: bytes) -> tuple[GitTreeEntry, ...]:
    """Parse a recursive NUL-delimited `git ls-tree` inventory."""

    entries: list[GitTreeEntry] = []
    for raw_entry in output.split(b"\0"):
        if not raw_entry:
            continue
        try:
            raw_metadata, raw_path = raw_entry.split(b"\t", 1)
            mode, object_type, object_id = raw_metadata.decode("ascii").split(" ", 2)
        except (ValueError, UnicodeDecodeError) as exc:
            raise PublicationError("Malformed source tree entry") from exc
        path = normalize_repository_path(
            os.fsdecode(raw_path),
            label="source tree path",
        )
        if object_type != "blob" or mode not in SUPPORTED_BLOB_MODES:
            raise PublicationError(
                f"Unsupported source tree entry {path}: mode={mode} type={object_type}"
            )
        entries.append(GitTreeEntry(mode=mode, object_id=object_id, path=path))
    return tuple(sorted(entries, key=lambda entry: entry.path))


def _build_snapshot(
    source_root: Path,
    source_sha: str,
    rules: Iterable[SyncRule],
) -> ProjectionSnapshot:
    entries = _parse_tree_entries(
        _run_git(
            source_root,
            ["ls-tree", "-r", "-z", "--full-tree", source_sha],
        ).stdout
    )
    included_paths, excluded_paths = select_paths(
        (entry.path for entry in entries),
        rules,
    )
    included_set = set(included_paths)
    return ProjectionSnapshot(
        source_sha=source_sha,
        entries=tuple(entry for entry in entries if entry.path in included_set),
        included_paths=included_paths,
        excluded_paths=excluded_paths,
    )


def _initialize_projection_repository(repository_root: Path) -> None:
    """Create the private repository without automatic maintenance.

    A fetch can start a detached `git maintenance` run that keeps repacking the
    repository while the publication continues and while its temporary
    directory is removed, so the private repository never runs one.
    """

    repository_root.mkdir()
    _run_git(repository_root, ["init", "--quiet"])
    _run_git(repository_root, ["config", "gc.auto", "0"])
    _run_git(repository_root, ["config", "maintenance.auto", "false"])


def _import_source_objects(
    repository_root: Path,
    source_root: Path,
    source_sha: str,
) -> None:
    result = _run_git(
        repository_root,
        [
            "fetch",
            "--quiet",
            "--no-tags",
            "--depth=1",
            "--",
            os.fspath(source_root),
            source_sha,
        ],
        check=False,
    )
    if result.returncode != 0:
        message = result.stderr.decode(errors="replace").strip()
        raise PublicationError(message or "Unable to import exact source commit")
    imported = _git_text(repository_root, ["rev-parse", "FETCH_HEAD"])
    if imported != source_sha:
        raise PublicationError(
            f"Imported source SHA mismatch: expected {source_sha}, got {imported}"
        )


def _import_source_commits(
    repository_root: Path,
    source_root: Path,
    commit_shas: Iterable[str],
) -> None:
    """Import the blobs of several exact source commits without their history.

    Each commit is fetched at depth 1 in bounded batches, which keeps the command
    line short on Windows, and every commit must then resolve in the private
    repository before a replayed tree can reference its blobs.
    """

    commit_shas = tuple(dict.fromkeys(commit_shas))
    for start in range(0, len(commit_shas), IMPORT_BATCH_SIZE):
        batch = commit_shas[start : start + IMPORT_BATCH_SIZE]
        result = _run_git(
            repository_root,
            [
                "fetch",
                "--quiet",
                "--no-tags",
                "--no-write-fetch-head",
                "--depth=1",
                "--",
                os.fspath(source_root),
                *batch,
            ],
            check=False,
        )
        if result.returncode != 0:
            message = result.stderr.decode(errors="replace").strip()
            raise PublicationError(message or "Unable to import replayed source commits")
    if not commit_shas:
        return
    listing = _run_git(
        repository_root,
        ["cat-file", "--batch-check=%(objectname) %(objecttype)"],
        input_bytes="".join(f"{sha}\n" for sha in commit_shas).encode("ascii"),
    ).stdout.decode("ascii")
    imported = {
        fields[0]
        for fields in (line.split() for line in listing.splitlines())
        if fields[1:] == ["commit"]
    }
    missing = [sha for sha in commit_shas if sha not in imported]
    if missing:
        raise PublicationError(
            "Replayed source commits were not imported: " + ", ".join(missing)
        )


def _projection_index_environment(repository_root: Path) -> dict[str, str]:
    return _git_environment(
        {"GIT_INDEX_FILE": os.fspath(repository_root / "projection.index")}
    )


def _write_projection_tree(
    repository_root: Path,
    snapshot: ProjectionSnapshot,
    *,
    index_name: str = "projection.index",
) -> str:
    index_environment = _git_environment(
        {"GIT_INDEX_FILE": os.fspath(repository_root / index_name)}
    )
    _run_git(
        repository_root,
        ["read-tree", "--empty"],
        environment=index_environment,
    )
    if snapshot.entries:
        index_info = b"".join(
            f"{entry.mode} {entry.object_id}\t".encode("ascii")
            + os.fsencode(entry.path)
            + b"\0"
            for entry in snapshot.entries
        )
        _run_git(
            repository_root,
            ["update-index", "-z", "--index-info"],
            input_bytes=index_info,
            environment=index_environment,
        )
    return _run_git(
        repository_root,
        ["write-tree"],
        environment=index_environment,
    ).stdout.decode("ascii").strip()


def _fetch_target_head(
    repository_root: Path,
    target_repository: str | Path,
    branch: str,
) -> str:
    _run_git(
        repository_root,
        ["update-ref", "-d", TARGET_REF],
    )
    result = _run_git(
        repository_root,
        [
            "fetch",
            "--quiet",
            "--no-tags",
            "--",
            os.fspath(target_repository),
            f"refs/heads/{branch}:{TARGET_REF}",
        ],
        check=False,
    )
    if result.returncode != 0:
        message = result.stderr.decode(errors="replace").strip()
        raise PublicationError(
            message or f"Unable to fetch target branch refs/heads/{branch}"
        )
    return _git_text(repository_root, ["rev-parse", TARGET_REF])


def _fetch_target_head_or_none(
    repository_root: Path,
    target_repository: str | Path,
    branch: str,
) -> str | None:
    """Return the target branch head, or None when the target has no such branch yet.

    A recreated, empty target repository has no branch; any other fetch failure
    still raises.
    """

    listing = _run_git(
        repository_root,
        ["ls-remote", "--heads", "--", os.fspath(target_repository), f"refs/heads/{branch}"],
        check=False,
    )
    if listing.returncode == 0 and not listing.stdout.strip():
        _run_git(repository_root, ["update-ref", "-d", TARGET_REF])
        return None
    return _fetch_target_head(repository_root, target_repository, branch)


def _tree_for_commit(repository_root: Path, commit_sha: str) -> str:
    return _git_text(repository_root, ["rev-parse", f"{commit_sha}^{{tree}}"])


def _projection_message(
    message: str,
    profile: str,
    source_sha: str,
    *,
    snapshot_sha: str | None = None,
) -> str:
    """Return a source commit message followed by the projection trailers.

    The trailers join a final trailer block such as `Co-authored-by` lines, so
    those stay trailers on the derived commit, and they always end the message,
    which is where `projection_source_sha` looks for them. A snapshot trailer
    names the published commit when the tree is that commit's projection but the
    message comes from an earlier source commit.
    """

    body = message.rstrip()
    trailers = f"{SOURCE_TRAILER}: {source_sha}\n{PROFILE_TRAILER}: {profile}\n"
    if snapshot_sha is not None:
        trailers += f"{SNAPSHOT_TRAILER}: {snapshot_sha}\n"
    if not body:
        return trailers
    paragraphs = body.split("\n\n")
    if len(paragraphs) > 1 and all(
        TRAILER_LINE_PATTERN.fullmatch(line) for line in paragraphs[-1].split("\n")
    ):
        return f"{body}\n{trailers}"
    return f"{body}\n\n{trailers}"


def projection_source_sha(message: str, profile: str) -> str | None:
    """Return the source commit whose projection a projection message records.

    That is the snapshot trailer's commit when present, otherwise the source
    trailer's commit. Both the replayed format, whose message ends with the
    projection trailers, and the earlier exact `chore(projection)` message are
    recognised; any other message, or another profile, yields None.
    """

    match = PROJECTION_TRAILERS_PATTERN.search(message)
    if match is not None:
        if match["profile"] != profile:
            return None
        return match["snapshot_sha"] or match["source_sha"]
    match = PROJECTION_MESSAGE_PATTERN.fullmatch(message)
    if match is None or match["profile"] != profile:
        return None
    return match["source_sha"]


def _is_projection_commit(repository_root: Path, commit_sha: str, profile: str) -> bool:
    """Return whether a target commit is one this publisher created for the profile.

    A projection commit has one parent, or none when it is the root commit of a
    target that had no branch yet, the publisher committer identity,
    and a message that names its source commit for the profile, so an amended
    projection commit or a manual commit is foreign. This guards against
    accidental direct pushes; it is not a security boundary against a
    deliberately forged commit.
    """

    raw_commit = _run_git(repository_root, ["cat-file", "commit", commit_sha]).stdout
    header, separator, message = raw_commit.partition(b"\n\n")
    if not separator:
        return False
    header_lines = header.decode("utf-8", errors="replace").split("\n")
    parent_count = sum(1 for line in header_lines if line.startswith("parent "))
    committers = [
        match
        for match in (COMMITTER_HEADER_PATTERN.fullmatch(line) for line in header_lines)
        if match is not None
    ]
    return len(committers) == 1 and is_projection_commit_fields(
        parent_count,
        committers[0]["name"],
        committers[0]["email"],
        message.decode("utf-8", errors="replace"),
        profile,
    )


def is_projection_commit_fields(
    parent_count: int, committer_name: str, committer_email: str, message: str, profile: str
) -> bool:
    """Apply the projection-commit rule of `_is_projection_commit` to already parsed commit fields."""

    environment = _git_environment()
    return (
        parent_count <= 1
        and committer_name == environment["GIT_COMMITTER_NAME"]
        and committer_email == environment["GIT_COMMITTER_EMAIL"]
        and projection_source_sha(message, profile) is not None
    )


def _read_source_commit(source_root: Path, commit_sha: str) -> SourceCommit:
    """Read the parents, author, dates, and message a projection commit copies.

    Continuation lines of signatures and merge tags are skipped, and the header
    and message are decoded with the commit's declared encoding.
    """

    raw_commit = _run_git(source_root, ["cat-file", "commit", commit_sha]).stdout
    raw_header, _, raw_message = raw_commit.partition(b"\n\n")
    header_lines = [
        line for line in raw_header.split(b"\n") if line and not line.startswith(b" ")
    ]
    encoding = next(
        (
            line[len(b"encoding ") :].decode("ascii", errors="replace")
            for line in header_lines
            if line.startswith(b"encoding ")
        ),
        "utf-8",
    )
    try:
        codecs.lookup(encoding)
    except LookupError:
        encoding = "utf-8"
    parents: list[str] = []
    identities: dict[str, re.Match[str]] = {}
    for line in header_lines:
        text = line.decode(encoding, errors="replace")
        if text.startswith("parent "):
            parents.append(text[len("parent ") :])
            continue
        identity = IDENTITY_HEADER_PATTERN.fullmatch(text)
        if identity is not None:
            identities.setdefault(identity["role"], identity)
    if set(identities) != {"author", "committer"}:
        raise PublicationError(f"Source commit {commit_sha} has no parsable author or committer")
    return SourceCommit(
        sha=commit_sha,
        parents=tuple(parents),
        author_name=identities["author"]["name"],
        author_email=identities["author"]["email"],
        author_date=identities["author"]["date"],
        committer_date=identities["committer"]["date"],
        message=raw_message.decode(encoding, errors="replace"),
    )


def _rescue_foreign_head(
    repository_root: Path,
    target_repository: str | Path,
    head_sha: str,
) -> str:
    """Preserve a foreign target head on its own branch before it is replaced.

    The push never forces: an existing rescue ref at the same head is accepted
    unchanged, and any rejection or read-back mismatch stops publication before
    the target branch is replaced, so the manual content stays on the target.
    """

    rescue_ref = f"{RESCUE_REF_PREFIX}{head_sha}"
    push_result = _run_git(
        repository_root,
        [
            "push",
            "--porcelain",
            "--",
            os.fspath(target_repository),
            f"{head_sha}:{rescue_ref}",
        ],
        check=False,
    )
    if push_result.returncode != 0:
        message = push_result.stderr.decode(errors="replace").strip()
        raise PublicationError(
            f"Unable to preserve foreign target head {head_sha} at {rescue_ref}: "
            + (message or "push rejected")
        )
    listing = _git_text(
        repository_root,
        ["ls-remote", "--", os.fspath(target_repository), rescue_ref],
    )
    listed_heads = [
        fields[0]
        for fields in (line.split() for line in listing.splitlines())
        if len(fields) == 2 and fields[1] == rescue_ref
    ]
    if listed_heads != [head_sha]:
        raise PublicationError(
            f"Rescue ref {rescue_ref} does not point to {head_sha} after the rescue push"
        )
    return rescue_ref


def _published_identity(
    source_commit: SourceCommit,
    policy: PublicationPolicy,
    publisher: Mapping[str, str],
) -> tuple[str, str, str]:
    """Return the author name, author e-mail, and message a projection commit publishes.

    A profile without a denylist copies them unchanged. Under a denylist, a
    mapped e-mail becomes its public address, and an unmapped one is kept only
    when it is a GitHub noreply address; a name, e-mail, or message that matches
    the denylist falls back to the publisher name, publisher e-mail, or the fixed
    `chore(projection): publish <profile> from <source-sha>` message.
    """

    name = source_commit.author_name
    email = source_commit.author_email
    message = source_commit.message
    patterns = policy.patterns
    if not patterns:
        return name, email, message
    email = policy.author_emails.get(email.lower(), email)
    if not email.lower().endswith(GITHUB_NOREPLY_SUFFIX) or _matches_any(email, patterns):
        email = publisher["GIT_COMMITTER_EMAIL"]
    if _matches_any(name, patterns):
        name = publisher["GIT_COMMITTER_NAME"]
    if _matches_any(message, patterns):
        message = f"chore(projection): publish {policy.profile} from {source_commit.sha}\n"
    return name, email, message


def _create_commit(
    repository_root: Path,
    tree_sha: str,
    parent_sha: str | None,
    source_commit: SourceCommit,
    policy: PublicationPolicy,
    *,
    snapshot_sha: str | None = None,
) -> str:
    """Create one projection commit carrying its source commit's author and message.

    The committer stays the publisher identity that `_is_projection_commit`
    checks, with the source committer date, so rebuilding the same chain on the
    same parent yields the same commits. Without a parent, it is the root
    commit of a target that had no branch yet.
    """

    publisher = _git_environment()
    author_name, author_email, source_message = _published_identity(
        source_commit, policy, publisher
    )
    message = _projection_message(
        source_message,
        policy.profile,
        source_commit.sha,
        snapshot_sha=snapshot_sha,
    )
    environment = _git_environment(
        {
            "GIT_AUTHOR_NAME": author_name,
            "GIT_AUTHOR_EMAIL": author_email,
            "GIT_AUTHOR_DATE": f"@{source_commit.author_date}",
            "GIT_COMMITTER_DATE": f"@{source_commit.committer_date}",
        }
    )
    parents = ["-p", parent_sha] if parent_sha is not None else []
    return _run_git(
        repository_root,
        ["commit-tree", tree_sha, *parents],
        input_bytes=message.encode("utf-8"),
        environment=environment,
    ).stdout.decode("ascii").strip()


def _filtered_replay_tree(
    repository_root: Path,
    source_root: Path,
    raw_tree: str,
    source_sha: str,
    rules: tuple[SyncRule, ...],
    policy: PublicationPolicy,
) -> str:
    """Return a replayed tree after the denylist profile's exclusions and pruning.

    The raw tree holds every included path of the replay, whose blobs are in the
    private repository; the same content exclusions, registry pruning and link
    reduction as the published snapshot then apply, with the source commit's rule-excluded paths
    naming the skills it withholds.
    """

    if not policy.patterns:
        return raw_tree
    entries = _parse_tree_entries(
        _run_git(repository_root, ["ls-tree", "-r", "-z", "--full-tree", raw_tree]).stdout
    )
    snapshot = ProjectionSnapshot(
        source_sha=source_sha,
        entries=entries,
        included_paths=tuple(entry.path for entry in entries),
        excluded_paths=_build_snapshot(source_root, source_sha, rules).excluded_paths,
    )
    snapshot = _apply_content_exclusions(
        repository_root,
        snapshot,
        policy.patterns,
        exempt_paths=policy.registries,
        blob_denials=policy.blob_denials,
        markdown_blobs=policy.markdown_blobs,
    )
    snapshot = _prune_registries(repository_root, snapshot, policy.patterns, policy.registries)
    snapshot = _unlink_withheld_targets(
        repository_root, snapshot, policy.patterns, blob_cache=policy.markdown_blobs
    )
    snapshot = _prune_script_catalogs(
        repository_root,
        snapshot,
        policy.patterns,
        frozenset(PROFILE_PRUNED_SCRIPT_CATALOGS.get(policy.profile, ())),
    )
    snapshot = _store_rewritten_blobs(repository_root, snapshot)
    return _write_projection_tree(repository_root, snapshot, index_name="filtered.index")


def _last_projected_source(
    repository_root: Path,
    head_sha: str,
    profile: str,
) -> str | None:
    """Return the source commit the newest projection commit at or below a head records.

    The target main only moves forward, so projection commits form one chain and
    the first one in topological order is the newest, even when a manual merge
    brought it in through a second parent.
    """

    for commit_sha in _git_text(repository_root, ["rev-list", "--topo-order", head_sha]).split():
        if _is_projection_commit(repository_root, commit_sha, profile):
            raw_commit = _run_git(repository_root, ["cat-file", "commit", commit_sha]).stdout
            message = raw_commit.partition(b"\n\n")[2].decode("utf-8", errors="replace")
            return projection_source_sha(message, profile)
    return None


def _replayed_source_commits(
    source_root: Path,
    last_source: str | None,
    source_sha: str,
) -> tuple[str, ...]:
    """Return the source commits published after the last projected one, oldest first.

    Only the requested commit is returned when there is no usable previous
    source: a first publication, a history fetched without it, or a previous
    source that is not an ancestor of the requested commit. A requested commit
    that the last projected source already contains, such as a rerun of an
    older workflow, is refused: its tree would revert the newer projection.
    """

    if last_source is None or last_source == source_sha:
        return (source_sha,)
    older = _run_git(
        source_root,
        ["merge-base", "--is-ancestor", source_sha, last_source],
        check=False,
    )
    if older.returncode == 0:
        raise PublicationError(
            f"Source {source_sha} is older than the last projected source {last_source}; "
            "publish a newer source commit instead"
        )
    ancestry = _run_git(
        source_root,
        ["merge-base", "--is-ancestor", last_source, source_sha],
        check=False,
    )
    if ancestry.returncode != 0:
        return (source_sha,)
    commits = tuple(
        _git_text(
            source_root,
            ["rev-list", "--reverse", "--topo-order", f"{last_source}..{source_sha}"],
        ).split()
    )
    if not commits or commits[-1] != source_sha:
        raise PublicationError(
            f"Source history from {last_source} does not end at {source_sha}"
        )
    return commits


def _apply_source_change(
    repository_root: Path,
    source_root: Path,
    source_commit: SourceCommit,
    rules: tuple[SyncRule, ...],
) -> str:
    """Apply one source commit's projected change to the projection index.

    The change is the commit's own diff against its first parent, limited to the
    paths the profile includes, so a merge contributes only what its first
    parent lacked and an excluded-only commit leaves the tree unchanged.
    """

    base = source_commit.parents[0] if source_commit.parents else EMPTY_TREE_SHA
    output = _run_git(
        source_root,
        ["diff-tree", "-r", "-z", "--no-renames", base, source_commit.sha],
    ).stdout
    fields = output.split(b"\0")
    index_info: list[bytes] = []
    for index in range(0, len(fields) - 1, 2):
        metadata = fields[index].decode("ascii")
        if not metadata:
            continue
        _, new_mode, _, new_object, status = metadata.lstrip(":").split(" ")
        path = normalize_repository_path(
            os.fsdecode(fields[index + 1]),
            label="source change path",
        )
        if not path_is_included(path, rules):
            continue
        if status == "D":
            entry = f"0 {ZERO_SHA}"
        elif new_mode in SUPPORTED_BLOB_MODES:
            entry = f"{new_mode} {new_object}"
        else:
            raise PublicationError(
                f"Unsupported source change {path} in {source_commit.sha}: mode={new_mode}"
            )
        index_info.append(entry.encode("ascii") + b"\t" + os.fsencode(path) + b"\0")
    index_environment = _projection_index_environment(repository_root)
    if index_info:
        _run_git(
            repository_root,
            ["update-index", "-z", "--index-info"],
            input_bytes=b"".join(index_info),
            environment=index_environment,
        )
    return _run_git(
        repository_root,
        ["write-tree"],
        environment=index_environment,
    ).stdout.decode("ascii").strip()


def _build_projection_chain(
    repository_root: Path,
    source_root: Path,
    source_sha: str,
    rules: tuple[SyncRule, ...],
    tree_sha: str,
    parent_sha: str | None,
    policy: PublicationPolicy,
) -> tuple[str, tuple[str, ...]]:
    """Create one projection commit per source commit since the last projection.

    Intermediate source commits are replayed on the previous source commit's
    projection under the requested commit's rules: each applies its own change,
    which keeps a merged branch from appearing to revert work the target already
    has, and a commit that changes no projected path is skipped. The requested
    commit ends the chain with the exact projection tree whenever the replayed
    tree differs from it. When the chain ends on an intermediate commit instead,
    for example after a merge that adds nothing of its own, that last commit also
    names the requested commit in a snapshot trailer, so the next publication
    and the upstream mapping start from the published commit. Under a denylist
    profile, every replayed tree also goes through the snapshot's content
    exclusions, registry pruning and link reduction, and commit metadata through
    `_published_identity`. Returns the chain head and the source commits it holds.

    A target without a branch yet gets a single root commit for the requested
    source commit instead.
    """

    if parent_sha is None:
        commit_sha = _create_commit(
            repository_root,
            tree_sha,
            None,
            _read_source_commit(source_root, source_sha),
            policy,
        )
        return commit_sha, (source_sha,)

    last_source = _last_projected_source(repository_root, parent_sha, policy.profile)
    commits = _replayed_source_commits(source_root, last_source, source_sha)
    head_tree = _tree_for_commit(repository_root, parent_sha)
    chain: list[tuple[SourceCommit, str]] = []
    intermediate = commits[:-1]
    if intermediate and last_source is not None:
        _import_source_commits(repository_root, source_root, (last_source, *intermediate))
        running_tree = _filtered_replay_tree(
            repository_root,
            source_root,
            _write_projection_tree(
                repository_root,
                _build_snapshot(source_root, last_source, rules),
            ),
            last_source,
            rules,
            policy,
        )
        for commit_sha in intermediate:
            source_commit = _read_source_commit(source_root, commit_sha)
            commit_tree = _filtered_replay_tree(
                repository_root,
                source_root,
                _apply_source_change(
                    repository_root,
                    source_root,
                    source_commit,
                    rules,
                ),
                commit_sha,
                rules,
                policy,
            )
            if commit_tree == running_tree:
                continue
            running_tree = head_tree = commit_tree
            chain.append((source_commit, commit_tree))
    if head_tree != tree_sha:
        chain.append((_read_source_commit(source_root, source_sha), tree_sha))

    head_sha = parent_sha
    for position, (source_commit, commit_tree) in enumerate(chain, start=1):
        is_tip = position == len(chain)
        head_sha = _create_commit(
            repository_root,
            commit_tree,
            head_sha,
            source_commit,
            policy,
            snapshot_sha=source_sha if is_tip and source_commit.sha != source_sha else None,
        )
    return head_sha, tuple(source_commit.sha for source_commit, _ in chain)


def _push_commit(
    repository_root: Path,
    target_repository: str | Path,
    commit_sha: str,
    branch: str,
) -> subprocess.CompletedProcess[bytes]:
    """Push one descendant commit without force or force-with-lease."""

    return _run_git(
        repository_root,
        [
            "push",
            "--porcelain",
            "--",
            os.fspath(target_repository),
            f"{commit_sha}:refs/heads/{branch}",
        ],
        check=False,
    )


def _tree_paths(repository_root: Path, commit_sha: str) -> tuple[str, ...]:
    output = _run_git(
        repository_root,
        ["ls-tree", "-r", "-z", "--name-only", commit_sha],
    ).stdout
    return tuple(
        normalize_repository_path(os.fsdecode(path), label="target tree path")
        for path in output.split(b"\0")
        if path
    )


def _verify_target_snapshot(
    repository_root: Path,
    target_repository: str | Path,
    branch: str,
    expected_tree_sha: str,
    expected_paths: tuple[str, ...],
    rules: tuple[SyncRule, ...],
) -> str:
    """Refetch and prove exact target-tree and exclusion equality."""

    target_head = _fetch_target_head(repository_root, target_repository, branch)
    actual_tree_sha = _tree_for_commit(repository_root, target_head)
    if actual_tree_sha != expected_tree_sha:
        raise PublicationError(
            f"Post-publication target tree mismatch: expected {expected_tree_sha}, "
            f"got {actual_tree_sha} at {target_head}"
        )
    actual_paths = _tree_paths(repository_root, target_head)
    if actual_paths != expected_paths:
        raise PublicationError("Post-publication target path inventory mismatch")
    excluded_paths = tuple(
        path for path in actual_paths if not path_is_included(path, rules)
    )
    if excluded_paths:
        raise PublicationError(
            "Post-publication target contains excluded paths: "
            + ", ".join(excluded_paths)
        )
    return target_head


def _prepare_projection(
    source_root: Path,
    source_sha: str,
    profile: str,
    repository_root: Path,
) -> tuple[ProjectionSnapshot, tuple[SyncRule, ...], str]:
    source_root = _validate_source(source_root, source_sha)
    rules = _load_rules_at_commit(source_root, source_sha, profile)
    patterns = _load_denylist_at_commit(source_root, source_sha, profile)
    registries = frozenset(PROFILE_PRUNED_REGISTRIES.get(profile, ()))
    markdown_blobs: dict[str, bytes] = {}
    snapshot = _apply_content_exclusions(
        source_root,
        _build_snapshot(source_root, source_sha, rules),
        patterns,
        exempt_paths=registries,
        markdown_blobs=markdown_blobs,
    )
    snapshot = _prune_registries(source_root, snapshot, patterns, registries)
    snapshot = _unlink_withheld_targets(source_root, snapshot, patterns, blob_cache=markdown_blobs)
    snapshot = _prune_script_catalogs(
        source_root, snapshot, patterns, frozenset(PROFILE_PRUNED_SCRIPT_CATALOGS.get(profile, ()))
    )
    _initialize_projection_repository(repository_root)
    _import_source_objects(repository_root, source_root, source_sha)
    snapshot = _store_rewritten_blobs(repository_root, snapshot)
    tree_sha = _write_projection_tree(repository_root, snapshot)
    return snapshot, rules, tree_sha


def _load_publication_policy(
    source_root: Path,
    source_sha: str,
    profile: str,
) -> PublicationPolicy:
    """Load the denylist, pruned registries, and author e-mail map of the source commit."""

    return PublicationPolicy(
        profile=profile,
        patterns=_load_denylist_at_commit(source_root, source_sha, profile),
        registries=frozenset(PROFILE_PRUNED_REGISTRIES.get(profile, ())),
        author_emails=_load_author_emails_at_commit(source_root, source_sha, profile),
    )


def publish_projection(
    *,
    source_root: Path,
    source_sha: str,
    target_repository: str | Path,
    target_name: str,
    profile: str,
    branch: str = DEFAULT_BRANCH,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> PublicationResult:
    """Publish and verify one complete filtered projection with bounded retries."""

    validate_target_profile(target_name, profile)
    if max_attempts < 1:
        raise PublicationError("Maximum publication attempts must be at least one")
    # Source commits are fetched from inside the private repository, where a
    # relative source root such as the workflow's `.` would name that repository.
    source_root = Path(source_root).resolve()

    with tempfile.TemporaryDirectory(
        prefix="agent-context-projection-publication-",
        ignore_cleanup_errors=True,
    ) as temporary:
        repository_root = Path(temporary) / "projection"
        snapshot, rules, tree_sha = _prepare_projection(
            source_root,
            source_sha,
            profile,
            repository_root,
        )
        policy = _load_publication_policy(source_root, source_sha, profile)
        rescued_refs: list[str] = []

        try:
            for attempt in range(1, max_attempts + 1):
                parent_sha = _fetch_target_head_or_none(
                    repository_root,
                    target_repository,
                    branch,
                )
                if parent_sha is not None and _tree_for_commit(repository_root, parent_sha) == tree_sha:
                    try:
                        verified_head = _verify_target_snapshot(
                            repository_root,
                            target_repository,
                            branch,
                            tree_sha,
                            snapshot.included_paths,
                            rules,
                        )
                    except PublicationError:
                        if attempt == max_attempts:
                            raise
                        continue
                    return PublicationResult(
                        status="noop",
                        source_sha=source_sha,
                        target_name=target_name,
                        profile=profile,
                        target_head=verified_head,
                        parent_sha=None,
                        tree_sha=tree_sha,
                        attempts=attempt,
                        included_paths=snapshot.included_paths,
                        excluded_paths=snapshot.excluded_paths,
                        verified=True,
                        rescued_refs=tuple(rescued_refs),
                        rewritten_paths=snapshot.rewritten_paths,
                    )

                # Only a replacement removes manual content from the published tree,
                # so a no-op attempt rescues nothing and a foreign head is preserved
                # before the projection commit is built on it.
                if parent_sha is not None and not _is_projection_commit(
                    repository_root, parent_sha, profile
                ):
                    rescue_ref = _rescue_foreign_head(
                        repository_root,
                        target_repository,
                        parent_sha,
                    )
                    if rescue_ref not in rescued_refs:
                        rescued_refs.append(rescue_ref)

                commit_sha, projected_sources = _build_projection_chain(
                    repository_root,
                    source_root,
                    source_sha,
                    rules,
                    tree_sha,
                    parent_sha,
                    policy,
                )
                push_result = _push_commit(
                    repository_root,
                    target_repository,
                    commit_sha,
                    branch,
                )
                if push_result.returncode != 0:
                    current_head = _fetch_target_head_or_none(
                        repository_root,
                        target_repository,
                        branch,
                    )
                    if current_head == parent_sha:
                        message = push_result.stderr.decode(errors="replace").strip()
                        raise PublicationError(
                            message or "Target push failed without a concurrent head change"
                        )
                    continue

                try:
                    verified_head = _verify_target_snapshot(
                        repository_root,
                        target_repository,
                        branch,
                        tree_sha,
                        snapshot.included_paths,
                        rules,
                    )
                except PublicationError:
                    if attempt == max_attempts:
                        raise
                    continue
                return PublicationResult(
                    status="published",
                    source_sha=source_sha,
                    target_name=target_name,
                    profile=profile,
                    target_head=verified_head,
                    parent_sha=parent_sha,
                    tree_sha=tree_sha,
                    attempts=attempt,
                    included_paths=snapshot.included_paths,
                    excluded_paths=snapshot.excluded_paths,
                    verified=True,
                    rescued_refs=tuple(rescued_refs),
                    projected_sources=projected_sources,
                    rewritten_paths=snapshot.rewritten_paths,
                )

            raise PublicationError(
                f"Target head kept changing after {max_attempts} publication attempts"
            )
        except PublicationError as exc:
            # A rescue is already on the target when a later step fails, so the
            # failure names it; otherwise the preserved content goes unreported.
            if not rescued_refs:
                raise
            raise PublicationError(
                f"{exc}; manual target content was already preserved at "
                + ", ".join(rescued_refs)
            ) from exc


def verify_projection(
    *,
    source_root: Path,
    source_sha: str,
    target_repository: str | Path,
    target_name: str,
    profile: str,
    branch: str = DEFAULT_BRANCH,
) -> VerificationResult:
    """Build the expected tree again and verify the current target without mutation."""

    validate_target_profile(target_name, profile)
    with tempfile.TemporaryDirectory(
        prefix="agent-context-projection-verification-",
        ignore_cleanup_errors=True,
    ) as temporary:
        repository_root = Path(temporary) / "projection"
        snapshot, rules, tree_sha = _prepare_projection(
            source_root,
            source_sha,
            profile,
            repository_root,
        )
        target_head = _verify_target_snapshot(
            repository_root,
            target_repository,
            branch,
            tree_sha,
            snapshot.included_paths,
            rules,
        )
        return VerificationResult(
            source_sha=source_sha,
            target_name=target_name,
            profile=profile,
            target_head=target_head,
            tree_sha=tree_sha,
            included_paths=snapshot.included_paths,
            excluded_paths=snapshot.excluded_paths,
        )


def _result_payload(result: PublicationResult) -> dict[str, object]:
    return {
        "attempts": result.attempts,
        "excludedFileCount": len(result.excluded_paths),
        "excludedPaths": list(result.excluded_paths),
        "includedFileCount": len(result.included_paths),
        "parentSha": result.parent_sha,
        "profile": result.profile,
        "projectedSources": list(result.projected_sources),
        "rescuedRefs": list(result.rescued_refs),
        "rewrittenPaths": list(result.rewritten_paths),
        "sourceSha": result.source_sha,
        "status": result.status,
        "targetHead": result.target_head,
        "targetRepository": result.target_name,
        "treeSha": result.tree_sha,
        "verified": result.verified,
    }


def _report_rescued_refs(
    result: PublicationResult,
    environment: Mapping[str, str],
) -> None:
    """Announce preserved manual target content without failing the publication.

    A rescue is a successful publication that needs follow-up, so it is reported
    rather than turned into a failed exit: stderr always names each rescued ref,
    and under GitHub Actions a warning annotation and a job-summary entry make it
    visible on the workflow run. An unwritable job summary is reported on stderr
    instead of failing the already verified publication.
    """

    if not result.rescued_refs:
        return
    in_github_actions = environment.get("GITHUB_ACTIONS") == "true"
    for rescue_ref in result.rescued_refs:
        notice = (
            f"Manual commits on {result.target_name} were preserved at {rescue_ref} "
            "and are no longer in its published tree; upstream them into "
            "wbl-org/agent-context."
        )
        print(notice, file=sys.stderr)
        if in_github_actions:
            print(f"::warning title=Manual target content preserved::{notice}")
    summary_path = environment.get("GITHUB_STEP_SUMMARY")
    if in_github_actions and summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as summary:
                summary.write(
                    f"### Manual target content preserved: {result.target_name}\n\n"
                )
                for rescue_ref in result.rescued_refs:
                    summary.write(f"- `{rescue_ref}`\n")
                summary.write("\n")
        except OSError as exc:
            print(f"Unable to write the job summary: {exc}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Publish a complete filtered Agent Context snapshot as a generated "
            "repository tree."
        )
    )
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument(
        "--target-repository",
        type=canonical_repository,
        choices=sorted(PUBLICATION_TARGETS),
        required=True,
    )
    parser.add_argument(
        "--profile",
        choices=sorted(PROJECTION_PROFILE_RULE_FILES),
        required=True,
    )
    parser.add_argument("--target-branch", default=DEFAULT_BRANCH)
    parser.add_argument(
        "--max-attempts",
        type=int,
        default=DEFAULT_MAX_ATTEMPTS,
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Only check that the target branch holds the projection of --source-sha; never push",
    )
    args = parser.parse_args(argv)

    if args.verify:
        try:
            verification = verify_projection(
                source_root=args.source_root,
                source_sha=args.source_sha,
                target_repository=f"https://github.com/{args.target_repository}.git",
                target_name=args.target_repository,
                profile=args.profile,
                branch=args.target_branch,
            )
        except (OSError, PublicationError) as exc:
            print(f"repository projection verification failed: {exc}", file=sys.stderr)
            return 1
        payload = {
            "excludedFileCount": len(verification.excluded_paths),
            "includedFileCount": len(verification.included_paths),
            "profile": verification.profile,
            "sourceSha": verification.source_sha,
            "status": "verified",
            "targetHead": verification.target_head,
            "targetRepository": verification.target_name,
            "treeSha": verification.tree_sha,
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0

    try:
        result = publish_projection(
            source_root=args.source_root,
            source_sha=args.source_sha,
            target_repository=f"https://github.com/{args.target_repository}.git",
            target_name=args.target_repository,
            profile=args.profile,
            branch=args.target_branch,
            max_attempts=args.max_attempts,
        )
    except (OSError, PublicationError) as exc:
        print(f"repository projection publication failed: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(_result_payload(result), indent=2, sort_keys=True))
    _report_rescued_refs(result, os.environ)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
