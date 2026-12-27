#!/usr/bin/env python3
"""Codex-only helper for the Agent Context native config fragment.

`config-fragment` installs, checks, or removes the versioned portable fragment
(`config.fragment.toml`) in the native Codex `config.toml` without disturbing the
rest of the file (Codex-written `[projects.*]` trust entries, the machine-specific
`notify` key, comments, formatting).

TOML has no include mechanism and Python's `tomllib` is read-only, so the merge is
a set of textual line edits. Every managed `key = value` line ends with the marker
comment `# agent-context:managed`; the marker is the ownership record. An existing
unmarked line for a fragment key is adopted (its value is replaced only when it
differs), missing keys are inserted into their own table, and tables that this
helper created are removed again when they become empty. Anything ambiguous
(duplicate or stray markers, a file `tomllib` rejects, a key that clashes with a
table) fails closed, and every edit is verified by parsing the result with
`tomllib` and comparing it with the expected semantic content before it is written.
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType

# The helper runs from the checkout; bytecode caches would leave untracked files beside it.
sys.dont_write_bytecode = True

MARKER = "agent-context:managed"
RULES_FILE_NAME = "agent-context.rules"
# The first line of the managed rules file; scripts/permission_profiles.py writes it.
RULES_MARKER_PREFIX = f"# {MARKER} "
HOOKS_FILE_NAME = "hooks.json"
HOOKS_FRAGMENT_NAME = "hooks.fragment.json"
# The `statusMessage` of each managed hook handler: JSON has no comments, so it is the ownership record.
HOOK_MARKER = "Agent Context finisher check"
PLACEHOLDER_PATTERN = re.compile(r"\{\{([A-Za-z][A-Za-z0-9]*)\}\}")
PLACEHOLDER_NAME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9]*")
BARE_KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]+")

KeyPath = tuple[str, ...]


class SyncError(RuntimeError):
    """Raised when a Codex config operation cannot be completed safely."""


# `_utc_stamp`, `_backup_path`, `_write_atomic`, `parse_placeholders` and `load_permission_profiles`
# are copies shared with `setup/claude-local/claude_skill_sync.py`: the setup loads each of the two files alone, by
# path and content digest, so neither can import a common module. Change both copies together;
# `test_setup_helper_copies_stay_identical` in `scripts/tests/test_script_helpers.py` fails otherwise.
def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S%f")[:-3]


def _backup_path(path: Path) -> Path:
    """Mirror the setup module's `<file>.backup-<UTC timestamp>` convention."""
    base = Path(f"{path}.backup-{_utc_stamp()}")
    candidate = base
    index = 1
    while candidate.exists():
        candidate = Path(f"{base}-{index}")
        index += 1
    return candidate


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.tmp-", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def parse_placeholders(values: list[str]) -> dict[str, str]:
    """Parse repeated `name=value` arguments into the fragment placeholder map."""
    placeholders: dict[str, str] = {}
    for value in values:
        name, separator, resolved = value.partition("=")
        if not separator or not PLACEHOLDER_NAME_PATTERN.fullmatch(name):
            raise SyncError(f"--placeholder must look like name=value: {value}")
        placeholders[name] = resolved
    return placeholders


# --------------------------------------------------------------------------------------
# Tokenizer: just enough TOML to locate tables, keys, values, and comments by offset.
# --------------------------------------------------------------------------------------


@dataclass
class Statement:
    kind: str  # "header" or "assignment"
    start: int  # offset of the statement's first line
    end: int  # offset just past the statement's last newline
    newline_start: int  # offset where the statement's final newline begins (== end at EOF)
    table: KeyPath  # for a header, its own path; for an assignment, the table in effect
    key: KeyPath  # relative key path of an assignment
    array_table: bool  # header of `[[...]]`, or an assignment beneath one
    value_start: int  # assignment only
    value_end: int  # assignment only
    comment: str | None  # comment body after '#', stripped

    @property
    def full(self) -> KeyPath:
        return self.table + self.key

    @property
    def managed(self) -> bool:
        return self.comment == MARKER


def _line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _skip_blanks(text: str, index: int) -> int:
    while index < len(text) and text[index] in " \t":
        index += 1
    return index


def _scan_string(text: str, index: int, quote: str, escapes: bool, label: str) -> int:
    """`index` is just past the opening quote; return the offset just past the closing quote."""
    while index < len(text):
        char = text[index]
        if escapes and char == "\\":
            index += 2
        elif char == quote:
            return index + 1
        elif char in "\r\n":
            raise SyncError(f"{label}: unterminated string on line {_line_number(text, index)}")
        else:
            index += 1
    raise SyncError(f"{label}: unterminated string at the end of the file")


def _scan_multiline(text: str, index: int, delimiter: str, escapes: bool, label: str) -> int:
    while index < len(text):
        if escapes and text[index] == "\\":
            index += 2
        elif text.startswith(delimiter, index):
            end = index + 3
            # A closing delimiter may be preceded by up to two literal quote characters.
            while end < len(text) and text[end] == delimiter[0] and end - index < 5:
                end += 1
            return end
        else:
            index += 1
    raise SyncError(f"{label}: unterminated multi-line string at the end of the file")


def _scan_compound(text: str, index: int, label: str) -> int:
    depth = 0
    while index < len(text):
        char = text[index]
        if char in "[{":
            depth += 1
            index += 1
        elif char in "]}":
            depth -= 1
            index += 1
            if depth == 0:
                return index
        elif text.startswith('"""', index):
            index = _scan_multiline(text, index + 3, '"""', True, label)
        elif text.startswith("'''", index):
            index = _scan_multiline(text, index + 3, "'''", False, label)
        elif char == '"':
            index = _scan_string(text, index + 1, '"', True, label)
        elif char == "'":
            index = _scan_string(text, index + 1, "'", False, label)
        elif char == "#":
            while index < len(text) and text[index] != "\n":
                index += 1
        else:
            index += 1
    raise SyncError(f"{label}: unterminated array or inline table at the end of the file")


def _scan_value(text: str, index: int, label: str) -> int:
    if index >= len(text) or text[index] in "\r\n#":
        raise SyncError(f"{label}: missing value on line {_line_number(text, index)}")
    if text.startswith('"""', index):
        return _scan_multiline(text, index + 3, '"""', True, label)
    if text.startswith("'''", index):
        return _scan_multiline(text, index + 3, "'''", False, label)
    if text[index] == '"':
        return _scan_string(text, index + 1, '"', True, label)
    if text[index] == "'":
        return _scan_string(text, index + 1, "'", False, label)
    if text[index] in "[{":
        return _scan_compound(text, index, label)
    end = index
    while end < len(text) and text[end] not in "#\r\n":
        end += 1
    while end > index and text[end - 1] in " \t":
        end -= 1
    return end


def _parse_key(text: str, index: int, label: str) -> tuple[KeyPath, int]:
    parts: list[str] = []
    while True:
        index = _skip_blanks(text, index)
        if index >= len(text):
            raise SyncError(f"{label}: incomplete key at the end of the file")
        if text[index] == '"':
            end = _scan_string(text, index + 1, '"', True, label)
        elif text[index] == "'":
            end = _scan_string(text, index + 1, "'", False, label)
        else:
            match = BARE_KEY_PATTERN.match(text, index)
            if match is None:
                raise SyncError(f"{label}: invalid key on line {_line_number(text, index)}")
            end = match.end()
        raw = text[index:end]
        if raw[0] in "\"'":
            try:
                parts.append(tomllib.loads(f"k = {raw}")["k"])
            except tomllib.TOMLDecodeError as exc:
                raise SyncError(f"{label}: invalid quoted key on line {_line_number(text, index)}") from exc
        else:
            parts.append(raw)
        index = _skip_blanks(text, end)
        if index < len(text) and text[index] == ".":
            index += 1
            continue
        return tuple(parts), index


def _finish_line(text: str, index: int, label: str) -> tuple[str | None, int, int]:
    """Consume trailing blanks, an optional comment, and the newline; return (comment, newline_start, end)."""
    index = _skip_blanks(text, index)
    comment: str | None = None
    if index < len(text) and text[index] == "#":
        stop = text.find("\n", index)
        stop = len(text) if stop == -1 else stop
        body = text[index + 1 : stop]
        comment = body[:-1].strip() if body.endswith("\r") else body.strip()
        index = stop - 1 if (stop > index and text[stop - 1 : stop] == "\r") else stop
    if index >= len(text):
        return comment, len(text), len(text)
    if text[index] == "\n":
        return comment, index, index + 1
    if text.startswith("\r\n", index):
        return comment, index, index + 2
    raise SyncError(f"{label}: unexpected characters on line {_line_number(text, index)}")


def parse_statements(text: str, label: str) -> list[Statement]:
    statements: list[Statement] = []
    table: KeyPath = ()
    in_array_table = False
    index = 0
    while index < len(text):
        line_start = index
        cursor = _skip_blanks(text, index)
        if cursor >= len(text):
            break
        char = text[cursor]
        if char in "\r\n":
            index = text.find("\n", cursor)
            index = len(text) if index == -1 else index + 1
            continue
        if char == "#":
            stop = text.find("\n", cursor)
            stop = len(text) if stop == -1 else stop
            body = text[cursor + 1 : stop].strip()
            if MARKER in body:
                raise SyncError(
                    f"{label}: stray managed marker on line {_line_number(text, cursor)}; "
                    "it must trail a key or table header"
                )
            index = min(stop + 1, len(text))
            continue
        if char == "[":
            array = text.startswith("[[", cursor)
            key, after = _parse_key(text, cursor + (2 if array else 1), label)
            closing = "]]" if array else "]"
            if not text.startswith(closing, after):
                raise SyncError(f"{label}: malformed table header on line {_line_number(text, cursor)}")
            comment, newline_start, end = _finish_line(text, after + len(closing), label)
            table = key
            in_array_table = array
            statements.append(
                Statement("header", line_start, end, newline_start, key, (), array, 0, 0, comment)
            )
        else:
            key, after = _parse_key(text, cursor, label)
            after = _skip_blanks(text, after)
            if after >= len(text) or text[after] != "=":
                raise SyncError(f"{label}: expected '=' on line {_line_number(text, cursor)}")
            value_start = _skip_blanks(text, after + 1)
            value_end = _scan_value(text, value_start, label)
            comment, newline_start, end = _finish_line(text, value_end, label)
            statements.append(
                Statement(
                    "assignment", line_start, end, newline_start, table, key,
                    in_array_table, value_start, value_end, comment,
                )
            )
        if comment is not None and MARKER in comment and comment != MARKER:
            raise SyncError(f"{label}: malformed managed marker on line {_line_number(text, cursor)}")
        index = end
    return statements


# --------------------------------------------------------------------------------------
# Semantics helpers.
# --------------------------------------------------------------------------------------


def _equivalent(left: object, right: object) -> bool:
    """Structural equality that does not conflate bool with int or int with float."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_equivalent(left[k], right[k]) for k in left)  # type: ignore[union-attr]
    if isinstance(left, list):
        return len(left) == len(right) and all(_equivalent(a, b) for a, b in zip(left, right))  # type: ignore[arg-type]
    return left == right


class _Missing:
    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<missing>"


_MISSING = _Missing()


def _get(data: dict, path: KeyPath) -> object:
    current: object = data
    for part in path:
        if not isinstance(current, dict) or part not in current:
            return _MISSING
        current = current[part]
    return current


def _set(data: dict, path: KeyPath, value: object, label: str) -> None:
    current = data
    for part in path[:-1]:
        child = current.get(part, _MISSING)
        if child is _MISSING:
            child = {}
            current[part] = child
        elif not isinstance(child, dict):
            raise SyncError(f"{label}: '{'.'.join(path)}' clashes with the non-table value at '{part}'")
        current = child
    current[path[-1]] = value


def _delete(data: dict, path: KeyPath) -> None:
    parent = _get(data, path[:-1]) if len(path) > 1 else data
    if isinstance(parent, dict):
        parent.pop(path[-1], None)


# --------------------------------------------------------------------------------------
# Fragment loading.
# --------------------------------------------------------------------------------------


@dataclass
class FragmentItem:
    table: KeyPath
    key: KeyPath
    value_text: str
    value: object

    @property
    def full(self) -> KeyPath:
        return self.table + self.key


def _toml_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _resolve_value_text(value_text: str, placeholders: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in placeholders:
            raise SyncError(f"Unknown placeholder '{{{{{name}}}}}' in the Codex config fragment.")
        return _toml_escape(placeholders[name])

    return PLACEHOLDER_PATTERN.sub(replace, value_text)


def load_permission_profiles(registry: Path) -> ModuleType:
    """Load `scripts/permission_profiles.py` from the checkout that holds the registry."""
    path = registry.resolve().parent.parent / "scripts" / "permission_profiles.py"
    spec = importlib.util.spec_from_file_location("agent_context_permission_profiles", path)
    if spec is None or spec.loader is None or not path.is_file():
        raise SyncError(f"Cannot load the permission profiles module: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@dataclass
class PermissionOverlay:
    profile: str
    items: list[FragmentItem]
    rules: str | None


def load_permission_overlay(registry: Path) -> PermissionOverlay:
    """Return the active permission profile's config keys and rules-file content."""
    profiles = load_permission_profiles(registry)
    data = profiles.load_registry(registry)
    name = profiles.active_profile(data)
    items = []
    for table, key, value in profiles.codex_config_overlay(data, name):
        value_text = profiles.toml_value_text(value)
        items.append(FragmentItem(table, key, value_text, tomllib.loads(f"value = {value_text}")["value"]))
    return PermissionOverlay(name, items, profiles.codex_rules_text(data, name))


def load_fragment(
    path: Path, placeholders: dict[str, str], overlay: PermissionOverlay | None = None
) -> list[FragmentItem]:
    label = f"Codex config fragment {path}"
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise SyncError(f"Cannot read the Codex config fragment: {path}") from exc
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SyncError(f"{label} is not UTF-8") from exc
    statements = parse_statements(text, label)
    # Resolve placeholders in value text only; comments may mention them freely.
    resolved = text
    replacements: list[tuple[int, int, str]] = []
    for statement in statements:
        if statement.kind == "assignment":
            value_text = text[statement.value_start : statement.value_end]
            replacements.append((statement.value_start, statement.value_end, _resolve_value_text(value_text, placeholders)))
    for start, end, replacement in sorted(replacements, reverse=True):
        resolved = resolved[:start] + replacement + resolved[end:]
    try:
        document = tomllib.loads(resolved)
    except tomllib.TOMLDecodeError as exc:
        raise SyncError(f"{label} is not valid TOML after placeholder resolution: {exc}") from exc
    items: list[FragmentItem] = []
    seen: set[KeyPath] = set()
    for statement, replacement in zip((s for s in statements if s.kind == "assignment"), (r[2] for r in replacements)):
        if statement.array_table:
            raise SyncError(f"{label} must not contain array-of-tables entries")
        if statement.comment == MARKER:
            raise SyncError(f"{label} must not carry the managed marker")
        item = FragmentItem(statement.table, statement.key, replacement, _get(document, statement.full))
        if item.full in seen:
            raise SyncError(f"{label} defines '{'.'.join(item.full)}' twice")
        seen.add(item.full)
        items.append(item)
    for statement in statements:
        if statement.kind == "header" and statement.array_table:
            raise SyncError(f"{label} must not contain array-of-tables entries")
    for item in overlay.items if overlay is not None else []:
        for other in seen:
            shorter, longer = sorted((item.full, other), key=len)
            if longer[: len(shorter)] == shorter:
                raise SyncError(f"Permission profile '{overlay.profile}' and {label} both manage '{'.'.join(shorter)}'")
        seen.add(item.full)
        items.append(item)
    return items


# --------------------------------------------------------------------------------------
# Config document and edit planning.
# --------------------------------------------------------------------------------------


class ConfigDocument:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.exists = path.exists()
        self.bom = False
        self.text = ""
        self.raw = b""
        self.newline = "\n"
        if not self.exists:
            return
        if path.is_symlink() or not path.is_file():
            raise SyncError(f"Codex config is not a regular file: {path}")
        self.raw = path.read_bytes()
        body = self.raw
        if body.startswith(b"\xef\xbb\xbf"):
            self.bom = True
            body = body[3:]
        try:
            self.text = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SyncError(f"Codex config is not UTF-8 and will not be rewritten: {path}") from exc
        crlf = self.text.count("\r\n")
        self.newline = "\r\n" if crlf > self.text.count("\n") - crlf else "\n"

    def encode(self, text: str) -> bytes:
        encoded = text.encode("utf-8")
        return (b"\xef\xbb\xbf" + encoded) if self.bom else encoded

    def save(self, text: str) -> str | None:
        """Persist `text`, backing up the previous bytes; return the backup path when one was made."""
        encoded = self.encode(text)
        if self.exists and encoded == self.raw:
            return None
        backup = None
        if self.exists:
            backup_path = _backup_path(self.path)
            shutil.copy2(self.path, backup_path)
            backup = os.fspath(backup_path)
        _write_atomic(self.path, encoded)
        return backup


@dataclass
class Plan:
    text: str
    inserted: int = 0
    replaced: int = 0
    adopted: int = 0
    removed: int = 0


def _line(content: str, newline: str) -> str:
    return f"{content}{newline}"


def _managed_line(statement_text: str) -> str:
    return f"{statement_text} # {MARKER}"


def _table_name(table: KeyPath) -> str:
    def part(value: str) -> str:
        return value if BARE_KEY_PATTERN.fullmatch(value) else '"' + _toml_escape(value) + '"'

    return ".".join(part(value) for value in table)


def _validate_markers(statements: list[Statement], label: str) -> None:
    seen_assignments: set[KeyPath] = set()
    seen_headers: set[KeyPath] = set()
    for statement in statements:
        if not statement.managed:
            continue
        if statement.kind == "assignment":
            if statement.full in seen_assignments:
                raise SyncError(f"{label}: '{'.'.join(statement.full)}' is managed twice; remove the duplicate marker")
            seen_assignments.add(statement.full)
        else:
            if statement.table in seen_headers:
                raise SyncError(f"{label}: table '{'.'.join(statement.table)}' is marked managed twice")
            seen_headers.add(statement.table)


def _previous_blank_start(text: str, start: int) -> int:
    """Return the start of a single blank line directly above `start`, or `start` itself."""
    if start == 0:
        return start
    previous_start = text.rfind("\n", 0, start - 1) + 1
    if not text[previous_start:start].strip():
        return previous_start
    return start


_BLANK_LINE = re.compile(r"[ \t]*\r?\n")


def _absorb_blank_separators(text: str, edits: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """Also drop the blank line that separated a removed block of whole lines from what follows.

    Root keys inserted ahead of the first table carry one blank separator line; taking it
    with the block makes install followed by removal restore the original bytes.
    """
    lines = [e for e in edits if e[2] == "" and e[1] > e[0] and (e[0] == 0 or text[e[0] - 1] == "\n")
             and (e[1] == len(text) or text[e[1] - 1] == "\n")]
    others = [e for e in edits if e not in lines]
    insertion_points = {e[0] for e in edits if e[0] == e[1]}
    blocks: list[list[int]] = []
    for start, end, _ in sorted(lines):
        if blocks and start <= blocks[-1][1]:
            blocks[-1][1] = max(blocks[-1][1], end)
        else:
            blocks.append([start, end])
    merged: list[tuple[int, int, str]] = []
    for start, end in blocks:
        previous_is_blank = start == 0 or not text[text.rfind("\n", 0, start - 1) + 1 : start].strip()
        following = _BLANK_LINE.match(text, end)
        if previous_is_blank and following and end not in insertion_points:
            end = following.end()
        merged.append((start, end, ""))
    return others + merged


def build_plan(document: ConfigDocument, items: list[FragmentItem], remove: bool) -> Plan:
    label = f"Codex config {document.path}"
    text = document.text
    newline = document.newline
    try:
        before = tomllib.loads(text) if text.strip() else {}
    except tomllib.TOMLDecodeError as exc:
        raise SyncError(f"Codex config is invalid TOML and will not be rewritten: {document.path}: {exc}") from exc
    statements = parse_statements(text, label)
    _validate_markers(statements, label)

    assignments = {s.full: s for s in statements if s.kind == "assignment" and not s.array_table}
    wanted = {} if remove else {item.full: item for item in items}
    edits: list[tuple[int, int, str]] = []
    plan = Plan(text)
    expected = copy.deepcopy(before)

    deleted_assignments: set[int] = set()
    # Stale or removed managed assignments.
    for statement in statements:
        if statement.kind == "assignment" and statement.managed and statement.full not in wanted:
            edits.append((statement.start, statement.end, ""))
            deleted_assignments.add(statement.start)
            _delete(expected, statement.full)
            plan.removed += 1

    insertions: dict[int, list[str]] = {}
    new_tables: dict[KeyPath, list[str]] = {}
    first_header = next((s for s in statements if s.kind == "header"), None)
    for item in items if not remove else []:
        current = assignments.get(item.full)
        if current is not None:
            existing = _get(before, item.full)
            same = _equivalent(existing, item.value)
            if same and current.managed:
                continue
            value_text = text[current.value_start : current.value_end] if same else item.value_text
            edits.append((current.value_start, current.newline_start, _managed_line(value_text)))
            if same:
                plan.adopted += 1
            else:
                plan.replaced += 1
            _set(expected, item.full, copy.deepcopy(item.value), label)
            continue
        content = _managed_line(f"{_table_name(item.key)} = {item.value_text}")
        plan.inserted += 1
        _set(expected, item.full, copy.deepcopy(item.value), label)
        table_statements = [s for s in statements if s.kind == "assignment" and s.table == item.table and not s.array_table]
        header = next((s for s in statements if s.kind == "header" and s.table == item.table and not s.array_table), None)
        if item.table == ():
            if table_statements:
                anchor = table_statements[-1].end
            elif first_header is not None:
                anchor = first_header.start
            else:
                anchor = len(text)
        elif header is not None:
            anchor = table_statements[-1].end if table_statements else header.end
        else:
            new_tables.setdefault(item.table, []).append(content)
            continue
        insertions.setdefault(anchor, []).append(content)

    # Tables this helper created that are now empty go away with their marker.
    for statement in statements:
        if statement.kind != "header" or not statement.managed or statement.array_table:
            continue
        remaining = [
            s for s in statements
            if s.kind == "assignment" and s.table == statement.table and s.start not in deleted_assignments
        ]
        keeps = any(item.table == statement.table for item in items) and not remove
        if remaining or keeps:
            if remove:
                edits.append((statement.newline_start - _comment_length(text, statement), statement.newline_start, ""))
            continue
        edits.append((_previous_blank_start(text, statement.start), statement.end, ""))
        table = _get(expected, statement.table)
        if isinstance(table, dict) and not table:
            _delete(expected, statement.table)

    for anchor, lines in insertions.items():
        block = "".join(_line(line, newline) for line in lines)
        if anchor == len(text) and text and not text.endswith("\n"):
            block = newline + block[: -len(newline)]
        elif first_header is not None and anchor == first_header.start and not any(
            s.kind == "assignment" and s.table == () for s in statements
        ):
            block += newline
        edits.append((anchor, anchor, block))

    if new_tables:
        tail = ""
        if text and not text.endswith("\n"):
            tail += newline
        if (text.strip() and not (text.endswith("\n\n") or text.endswith("\r\n\r\n"))) or len(text) in insertions:
            tail += newline
        for table, lines in new_tables.items():
            tail += _line(_managed_line(f"[{_table_name(table)}]"), newline)
            tail += "".join(_line(line, newline) for line in lines)
            tail += newline
        tail = tail[: -len(newline)]
        edits.append((len(text), len(text), tail))

    output: list[str] = []
    cursor = 0
    for start, end, replacement in sorted(_absorb_blank_separators(text, edits), key=lambda edit: (edit[0], edit[1])):
        if start < cursor:
            raise SyncError(f"{label}: the managed lines overlap existing content in a way that cannot be edited safely")
        output.append(text[cursor:start])
        output.append(replacement)
        cursor = end
    output.append(text[cursor:])
    plan.text = "".join(output)

    if plan.text != text:
        try:
            after = tomllib.loads(plan.text) if plan.text.strip() else {}
        except tomllib.TOMLDecodeError as exc:
            raise SyncError(f"{label}: the edited file failed verification and was not written: {exc}") from exc
        if not _equivalent(after, expected):
            raise SyncError(f"{label}: the edited file does not match the expected content and was not written")
    return plan


def _comment_length(text: str, statement: Statement) -> int:
    """Length of the ` # marker` suffix (with its leading blanks) before the statement's newline."""
    head = text[statement.start : statement.newline_start]
    marker_at = head.rfind("#")
    trimmed = head[:marker_at].rstrip(" \t")
    return len(head) - len(trimmed)


def rules_path(config: Path) -> Path:
    return config.parent / "rules" / RULES_FILE_NAME


class RulesFile:
    """The managed Codex rules file beside `config.toml`; its first line is the ownership record."""

    def __init__(self, config: Path) -> None:
        self.path = rules_path(config)
        self.text: str | None = None
        if self.path.is_symlink() or (self.path.exists() and not self.path.is_file()):
            raise SyncError(f"Codex rules file is not a regular file: {self.path}")
        if self.path.exists():
            try:
                self.text = self.path.read_bytes().decode("utf-8")
            except UnicodeDecodeError as exc:
                raise SyncError(f"Codex rules file is not UTF-8 and will not be rewritten: {self.path}") from exc

    @property
    def managed(self) -> bool:
        return self.text is not None and self.text.startswith(RULES_MARKER_PREFIX)

    def assert_replaceable(self) -> None:
        if self.text is not None and not self.managed:
            raise SyncError(f"Codex rules file exists and is not managed by Agent Context: {self.path}")

    def install(self, wanted: str | None) -> str:
        self.assert_replaceable()
        if wanted is None:
            return self.remove()
        if self.text == wanted:
            return "unchanged"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(self.path, wanted.encode("utf-8"))
        return "installed"

    def remove(self) -> str:
        if not self.managed:
            return "absent" if self.text is None else "preserved"
        self.path.unlink()
        return "removed"

    def restore(self) -> None:
        """Put back the content read at construction, after a later write of the same run failed."""
        if self.text is None:
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(self.path, self.text.encode("utf-8"))


def hooks_path(config: Path) -> Path:
    return config.parent / HOOKS_FILE_NAME


def _managed_handler(handler: object) -> bool:
    return isinstance(handler, dict) and handler.get("statusMessage") == HOOK_MARKER


def load_hooks_fragment(fragment: Path, placeholders: dict[str, str]) -> dict[str, list] | None:
    """The hook groups of `hooks.fragment.json` beside the config fragment, by event; None when there is none."""
    path = fragment.parent / HOOKS_FRAGMENT_NAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SyncError(f"Codex hooks fragment is not valid UTF-8 JSON: {path}") from exc

    def resolve(value: object) -> object:
        if isinstance(value, dict):
            return {key: resolve(item) for key, item in value.items()}
        if isinstance(value, list):
            return [resolve(item) for item in value]
        if not isinstance(value, str):
            return value

        def substitute(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in placeholders:
                raise SyncError(f"Codex hooks fragment uses an unknown placeholder {{{{{name}}}}}: {path}")
            if '"' in placeholders[name]:
                raise SyncError(f"Placeholder {name} contains a double quote, which a hook command cannot quote.")
            return placeholders[name]

        return PLACEHOLDER_PATTERN.sub(substitute, value)

    hooks = resolve(data.get("hooks")) if isinstance(data, dict) else None
    valid = isinstance(hooks, dict) and all(
        isinstance(groups, list) and groups and all(
            isinstance(group, dict) and isinstance(group.get("hooks"), list) and group["hooks"]
            and all(_managed_handler(handler) for handler in group["hooks"])
            for group in groups
        )
        for groups in hooks.values()
    )
    if not valid:
        raise SyncError(f"Codex hooks fragment must hold event groups whose handlers carry the marker: {path}")
    return hooks


class HooksFile:
    """`hooks.json` beside `config.toml`: only the handlers whose `statusMessage` is the marker are managed."""

    def __init__(self, config: Path) -> None:
        self.path = hooks_path(config)
        self.data: dict | None = None
        self.bom = False
        if self.path.is_symlink() or (self.path.exists() and not self.path.is_file()):
            raise SyncError(f"Codex hooks file is not a regular file: {self.path}")
        if not self.path.exists():
            return
        raw = self.path.read_bytes()
        self.bom = raw.startswith(b"\xef\xbb\xbf")
        try:
            data = json.loads(raw.decode("utf-8-sig")) if raw.strip() else {}
        except (UnicodeDecodeError, ValueError) as exc:
            raise SyncError(f"Codex hooks file is not valid UTF-8 JSON and will not be rewritten: {self.path}") from exc
        events = data.get("hooks", {}) if isinstance(data, dict) else None
        if not isinstance(events, dict) or not all(isinstance(groups, list) for groups in events.values()):
            raise SyncError(f"Codex hooks file has no object of event lists under `hooks`: {self.path}")
        self.data = data

    def managed(self) -> dict[str, list]:
        """The groups holding a managed handler, by event."""
        events = (self.data or {}).get("hooks", {})
        found = {
            event: [
                g for g in groups
                if isinstance(g, dict) and isinstance(g.get("hooks"), list) and any(map(_managed_handler, g["hooks"]))
            ]
            for event, groups in events.items()
        }
        return {event: groups for event, groups in found.items() if groups}

    def current(self, wanted: dict[str, list]) -> bool:
        return self.managed() == wanted

    def _without_managed(self) -> dict:
        data = copy.deepcopy(self.data or {})
        events = data.get("hooks", {})
        for event in list(events):
            kept = []
            for group in events[event]:
                handlers = group.get("hooks") if isinstance(group, dict) else None
                if isinstance(handlers, list) and any(map(_managed_handler, handlers)):
                    group = {**group, "hooks": [h for h in handlers if not _managed_handler(h)]}
                    if not group["hooks"]:
                        continue
                kept.append(group)
            if kept:
                events[event] = kept
            else:
                del events[event]
        return data

    def _write(self, data: dict) -> str | None:
        """Write `data`, backing up a file that holds more than managed hooks; return the backup path."""
        backup = None
        unmanaged = self._without_managed()
        if self.data is not None and (unmanaged.get("hooks") or set(unmanaged) - {"hooks"}):
            backup = _backup_path(self.path)
            shutil.copy2(self.path, backup)
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        _write_atomic(self.path, (b"\xef\xbb\xbf" if self.bom else b"") + text.encode("utf-8"))
        return os.fspath(backup) if backup else None

    def install(self, wanted: dict[str, list]) -> tuple[str, str | None]:
        if self.current(wanted):
            return "unchanged", None
        data = self._without_managed()
        events = data.setdefault("hooks", {})
        for event, groups in wanted.items():
            events.setdefault(event, []).extend(copy.deepcopy(groups))
        return "installed", self._write(data)

    def remove(self) -> tuple[str, str | None]:
        if not self.managed():
            return ("absent" if self.data is None else "preserved"), None
        data = self._without_managed()
        if not data.get("hooks") and set(data) <= {"hooks"}:
            self.path.unlink()  # the file held only the managed hooks
            return "removed", None
        return "removed", self._write(data)


class _AppServer:
    """A `codex app-server` over stdio, for the two requests that read and record hook trust."""

    def __init__(self, codex: str, home: Path, timeout: float) -> None:
        self.timeout = timeout
        self.sent = 0
        self.lines: queue.Queue = queue.Queue()
        self.process = subprocess.Popen(
            [codex, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", env={**os.environ, "CODEX_HOME": os.fspath(home)},
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def send(self, message: dict) -> None:
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def request(self, method: str, params: dict) -> dict:
        self.sent += 1
        self.send({"id": self.sent, "method": method, "params": params})
        while True:
            line = self.lines.get(timeout=self.timeout)
            if line is None:
                raise SyncError(f"codex app-server closed during {method}")
            message = json.loads(line)
            if message.get("id") == self.sent:
                if "error" in message:
                    raise SyncError(f"codex app-server refused {method}: {message['error']}")
                return message.get("result") or {}

    def close(self) -> None:
        try:
            self.process.stdin.close()
            self.process.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()
            self.process.wait()


def _untrusted_managed_hooks(server: _AppServer, home: Path, source: Path, ours: set[tuple]) -> list[dict]:
    """Our own hooks Codex would skip: marked, from the managed hooks file, with a fragment's event and command."""
    listed = server.request("hooks/list", {"cwds": [os.fspath(home)]})
    expected = os.path.normcase(os.path.realpath(source))
    found = [
        hook
        for entry in listed.get("data", [])
        for hook in entry.get("hooks", [])
        if hook.get("statusMessage") == HOOK_MARKER
        and (str(hook.get("eventName")).lower(), hook.get("command")) in ours
        and os.path.normcase(os.path.realpath(hook.get("sourcePath") or "")) == expected
    ]
    if not found:
        raise SyncError("codex app-server does not list the managed hook")
    return [hook for hook in found if hook.get("trustStatus") not in ("trusted", "managed")]


def trust_hooks(codex: str, config: Path, wanted: dict[str, list], timeout: float = 30) -> int:
    """Record Codex's trust for the managed hooks, and only for them; return how many were newly trusted."""
    home = config.parent
    ours = {
        (event.lower(), h["commandWindows"] if os.name == "nt" and h.get("commandWindows") else h.get("command"))
        for event, groups in wanted.items()
        for g in groups
        for h in g.get("hooks", [])
    }
    server = _AppServer(codex, home, timeout)
    try:
        server.request("initialize", {"clientInfo": {"name": "agent-context-setup", "version": "1"}})
        server.send({"method": "initialized"})
        source = hooks_path(config)
        pending = _untrusted_managed_hooks(server, home, source, ours)
        if not pending:
            return 0
        state = {hook["key"]: {"trusted_hash": hook["currentHash"]} for hook in pending}
        server.request(
            "config/batchWrite",
            {"edits": [{"keyPath": "hooks.state", "value": state, "mergeStrategy": "upsert"}]},
        )
        if _untrusted_managed_hooks(server, home, source, ours):
            raise SyncError("codex app-server still reports the managed hook as untrusted")
        return len(pending)
    finally:
        server.close()


def find_codex() -> str | None:
    """The Codex program that records hook trust; `AGENT_CONTEXT_CODEX` overrides it, and `none` turns it off."""
    codex = os.environ.get("AGENT_CONTEXT_CODEX") or shutil.which("codex")
    return None if codex == "none" else codex


def _trust_notices(codex: str | None, config: Path, wanted: dict[str, list] | None) -> list[str]:
    if not codex or not wanted:
        return []
    try:
        trust_hooks(codex, config, wanted)
    except (SyncError, OSError, ValueError, KeyError, AttributeError, TypeError, queue.Empty) as exc:
        return [f"Codex hook trust could not be recorded ({exc!r}): trust the Stop hook through /hooks."]
    return []


def _hooks_notices(status: str, backup: str | None, path: Path, trusts: bool = False) -> list[str]:
    notices = []
    if status == "installed" and not trusts:
        notices.append(
            f"Codex Stop hook (Agent Context finisher check) installed or changed in '{path}': Codex skips it until "
            "you trust it through /hooks, and again after each change."
        )
    if backup:
        notices.append(f"Codex hooks file was backed up to '{backup}'.")
    return notices


def _skip_sync(action: str, document: ConfigDocument, reason: str) -> tuple[dict[str, object], int]:
    """Keep the sync off, taking back managed settings an earlier run wrote: they rely on the rules."""
    result: dict[str, object] = {"status": "skipped", "config": os.fspath(document.path), "backup": None}
    managed = any(s.managed for s in parse_statements(document.text, "Codex config"))
    if action == "check":
        return {**result, "status": "different" if managed else "absent"}, 3
    notices = [
        f"Codex config sync skipped: {reason}. Move that file away, then rerun setup with the Codex config "
        "sync enabled."
    ]
    if managed:
        result["backup"] = document.save(build_plan(document, [], remove=True).text)
        notices.append("The managed Codex settings written earlier were removed, since their rules are not in place.")
    if result["backup"]:
        notices.append(f"Codex config was backed up to '{result['backup']}'.")
    try:
        hooks = HooksFile(document.path)
        status, backup = hooks.remove()
        if status == "removed":
            notices.append(f"The managed Codex Stop hook was removed from '{hooks.path}'.")
        notices += _hooks_notices(status, backup, hooks.path)
    except SyncError as exc:
        notices.append(f"A managed Codex Stop hook there is left in place: {exc}.")
    return {**result, "notices": notices}, 0


def config_fragment(
    action: str,
    config: Path,
    fragment: Path,
    placeholders: dict[str, str],
    permissions: Path | None = None,
    codex: str | None = None,
) -> tuple[dict[str, object], int]:
    document = ConfigDocument(config)
    # Removal is driven by the markers alone, so it must not depend on the fragment file.
    overlay = None if action == "remove" or permissions is None else load_permission_overlay(permissions)
    items = [] if action == "remove" else load_fragment(fragment, placeholders, overlay)
    # Only a run that names the registry manages the rules file; every removal removes it.
    rules = None
    if action == "remove":
        rules = RulesFile(config)
    elif overlay is not None:
        # The managed settings are only safe beside their rules, so a rules file that is
        # not Agent Context's keeps the whole sync off without failing setup.
        try:
            rules = RulesFile(config)
            rules.assert_replaceable()
        except SyncError as exc:
            return _skip_sync(action, document, str(exc))
    # Read before any write: an unusable hooks file skips the hook, and stops a removal first.
    wanted_hooks = None if action == "remove" else load_hooks_fragment(fragment, placeholders)
    hooks, skipped_hooks = None, []
    try:
        hooks = HooksFile(config)
    except SyncError as exc:
        if action == "remove":
            raise
        wanted_hooks = None
        skipped_hooks = [f"Codex Stop hook not installed: {exc}. Fix that file and rerun setup."]
    base: dict[str, object] = {"config": os.fspath(config)}
    if overlay is not None:
        base["permissionProfile"] = overlay.profile

    if action == "remove":
        plan = build_plan(document, items, remove=True) if document.exists else None
        changed = plan is not None and plan.text != document.text
        # Remove managed config before the profile's rules, so a failed config
        # write preserves the existing permission policy and its matching rules.
        backup = document.save(plan.text) if changed else None
        rules_status = rules.remove()
        hooks_status, hooks_backup = hooks.remove()
        extra = {"rules": rules_status, "hooks": hooks_status,
                 "notices": _hooks_notices(hooks_status, hooks_backup, hooks.path)}
        if not changed:
            status = "removed" if "removed" in (rules_status, hooks_status) else "absent"
            return {"status": status, **base, "backup": None, "removed": 0, **extra}, 0
        return {"status": "removed", **base, "backup": backup, "removed": plan.removed, **extra}, 0

    plan = build_plan(document, items, remove=False)
    if action == "check":
        rules_current = True
        if rules is not None:
            rules_current = rules.text == overlay.rules
        hooks_current = wanted_hooks is None or hooks.current(wanted_hooks)
        if plan.text == document.text and rules_current and hooks_current:
            return {"status": "present", **base}, 0
        managed = any(s.managed for s in parse_statements(document.text, "Codex config"))
        managed = managed or (rules is not None and rules.managed) or bool(hooks and hooks.managed())
        return {"status": "different" if managed else "absent", **base}, 3

    # Reconcile profile-specific rules first; restore them if saving config fails
    # so switching between interactive and non-interactive policies is atomic.
    rules_status = rules.install(overlay.rules) if rules is not None else None
    try:
        backup = document.save(plan.text) if plan.text != document.text else None
    except BaseException:
        if rules_status in ("installed", "removed"):
            # If the restore itself fails, the save error survives only as its
            # __context__. Leaving installed rules is the safe direction, since a
            # prompt never widens what Codex may run; after a removal, the old
            # config keeps no prompts until setup runs again.
            rules.restore()
        raise
    # The Stop hook comes last: Codex skips a new or changed hook until the user trusts it.
    hooks_status, hooks_backup = hooks.install(wanted_hooks) if wanted_hooks is not None else (None, None)
    notices = skipped_hooks + _hooks_notices(hooks_status or "", hooks_backup, hooks_path(config), trusts=bool(codex))
    notices += _trust_notices(codex, config, wanted_hooks)
    if (
        plan.text == document.text and rules_status not in ("installed", "removed")
        and hooks_status != "installed"
    ):
        return {
            "status": "unchanged", **base, "backup": None, "inserted": 0, "replaced": 0, "adopted": 0, "removed": 0,
            "rules": rules_status, "hooks": hooks_status, "notices": notices,
        }, 0
    return {
        "status": "installed",
        **base,
        "backup": backup,
        "inserted": plan.inserted,
        "replaced": plan.replaced,
        "adopted": plan.adopted,
        "removed": plan.removed,
        "rules": rules_status,
        "hooks": hooks_status,
        "notices": notices,
    }, 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    fragment = commands.add_parser("config-fragment", help="Manage the versioned portable config fragment.")
    fragment.add_argument("action", choices=("install", "check", "remove"))
    fragment.add_argument("--config", type=Path, required=True)
    fragment.add_argument("--fragment", type=Path, required=True)
    fragment.add_argument(
        "--placeholder",
        action="append",
        default=[],
        help="Fragment placeholder as name=value; pass as --placeholder=<name>=<value>.",
    )
    fragment.add_argument(
        "--permissions",
        type=Path,
        default=None,
        help="Permission registry (.agents/permissions.json) whose active profile's keys and rules file are managed too.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result, code = config_fragment(
            args.action, args.config, args.fragment, parse_placeholders(args.placeholder), args.permissions,
            find_codex() if args.action == "install" else None,
        )
    except (RuntimeError, OSError, ValueError) as exc:
        print(f"codex config sync failed: {exc}", file=sys.stderr)
        return 1
    # ASCII-only stdout: the PowerShell caller decodes it with the console code page.
    sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=True) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
