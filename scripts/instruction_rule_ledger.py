#!/usr/bin/env python3
"""Freeze the instruction units of the governed files and prove that none is lost.

The governed files are every path that the instruction index or a repository
scope lists, in any layer, including `onDemand`. Each Markdown file splits into
units: paragraphs, list items, table rows, blockquotes, and fenced blocks.
Headings, table separator rows, and the `Version` and `Last updated` entries of
a file's leading blockquote are not units. Any other file is one whole-file
unit. A unit is identified by the first 16 hexadecimal digits of the SHA-256 of
its normalized text: whitespace collapsed, list and quote markers dropped, and
relative link targets rewritten to repository-root paths, so a verbatim move
whose links were adjusted keeps its identity. The baseline records the
normalization version, a digest of the tree's combinations, and, for each
file, a digest of the combinations it reaches.

A unit reaches a resolution combination (see `measure_instruction_budget.py`)
when a file that contains it is inline in that combination's bundle, or is
listed in its `Load on demand` table under a mandatory reference: the owner
skill's `SKILL.md` links the file, or, for a stage owner, a file inline in the
same combination links it. Every unit is protected alike: a reference without
an owner, or whose owner does not link the file, reaches nothing. Copies
count: when two files of a combination hold the same unit, dropping one is a
loss, so text whose meaning depends on its file never disappears silently. A
repository scope is identified by its canonical name, so a moved repository
keeps its combinations.

Subcommands:

- `baseline` writes the frozen baseline from the working tree, always at
  `docs/audits/instruction-context-budget/baseline-units.json`; the path is
  fixed so that no configuration can point the check at another baseline.
- `check` anchors on the commit that first added the baseline and fails when a
  later commit deletes, adds again, or changes it, or when the anchor's tree
  does not regenerate it: the running code must resolve that tree exactly as
  the code that froze it did, whichever commit, merge, or imported module
  changed it, so a new normalization or a change to how that tree resolves
  fails the check. It then replays every later non-merge commit that has a parent, without
  an `Instruction-Migration:` trailer as an upstream change: a unit it adds
  becomes protected where it reaches, a unit it removes or narrows is no longer
  required there, and a combination it adds or removes becomes expected or no
  longer expected. Uncommitted edits are replayed the same way unless
  `--migration` is given, which verifies them as a migration. The working tree
  must then resolve every expected combination, and each protected unit must
  reach every combination it is required in, unless a valid disposition covers
  the loss. A requirement counts only in a combination still expected or
  resolved by the working tree, so a commit of a branch that started before an
  upstream change removed a combination, merged after it, protects nothing
  there. Every tree is modeled with the working tree's code, alias registry
  and coverage settings, so a migration may change neither a path under
  `scripts/` outside `scripts/tests/`, nor `.agents/repository-aliases.json`,
  nor the `coverage` section of the budget file: the check
  runs with `scripts/` first on its import path, so a module added there can
  shadow an import as surely as an edit to this file. The check trusts the
  code that runs it; a change that disables the check itself is for review to
  catch. Merge commits are never replayed, so a merge resolution that drops a
  unit is a loss; a `deduplicated` disposition records a resolution that kept
  an equivalent unit. One resolution needs none: when two concurrent commits
  (neither an ancestor of the other) each rewrote the same Markdown unit of a
  file in place, each step of a rewrite swapping one unit for one new unit
  that shares at least 30% of the words of both (`REWRITE_SIMILARITY`), and
  the merge that joins the two sides kept one side's unit, which neither a
  common ancestor of the two rewrites nor the dropping side held before, and
  dropped the other's, the merge records the kept unit as the survivor of an
  implicit `deduplicated` disposition of the dropped one. Both units stay
  protected. The check judges the record against the working tree as a
  recorded disposition, with the kept unit or a later in-place rewrite of it
  as survivor, and names an excused loss in a warning. An upstream change
  that descends from that merge, committed or in the working tree, and drops
  a survivor that reached every combination the dropped unit needs, ends the
  need for it, as for a recorded disposition. A recorded disposition of the
  unit wins, and a later commit that holds the dropped unit again in its file,
  or a later non-merge commit that newly holds it in another Markdown file it
  changes, ends the record. Like a recorded
  disposition, the record names a unit by its text, so it also covers a copy
  of that text that another file already held. A unit that a
  merge drops without such a concurrent rewrite (a rule a side added, put in
  place of an unrelated one, or rewrote beside another in the same hunk, or a
  revert to text a rewrite replaced), a unit dropped before that merge or
  held again after it, or a rewrite the merge replaced with new text, stays a
  loss. When an upstream change drops a survivor of a
  `deduplicated` disposition that the tree before it records, the lost part of
  the unit's requirement moves to its survivors where the disposition held, and
  the copies the unit still has stay required. The change then releases that
  survivor as it releases any unit it removes, and the other survivors stay
  required. A later edit of a merged registry file therefore needs no
  repoint; a migration or a merge resolution that replaces a survivor does.
  `run_checks.py` resumes the replay from a checkpoint that an earlier run
  saved for the same code and the same first commits (`ReplayCache`), with
  the same result as a replay from the anchor. A long replay also saves its
  progress, so the next run continues one that was killed. The replay keeps
  only its recent models, trees and units in memory, since some CI runners
  have 1 GB.
- `links` checks every relative link and heading anchor of the tracked and
  untracked Markdown files outside `logs/`.
- `report` writes the review packet of every disposition.
- `dispose --spec <file>` adds `deduplicated` dispositions and repoints the
  survivors of existing ones, from a JSON spec:
  `{"add": [{"unit", "survivors": [<survivor>], "justification"}],
  "repoint": [{"unit", "replace": [{"from": <hash>, "to": <survivors>}], "note"}]}`.
  A survivor is `{"path", "startsWith"}`: the working-tree file and the start
  of the unit's normalized text, which must match exactly one unit of that
  file. `to` is one survivor, or a list when a split survivor becomes several
  units. A repoint appends its note to the justification. Nothing is written
  unless every entry holds, and no other kind is written. The write keeps the
  file's other top-level keys and replaces the file atomically. The command
  records intent only: `check` still proves each disposition.

Dispositions (`dispositions.json`) record a loss that is intended. Each names
the `unit`, a `kind`, and a `justification`:

- `deduplicated`: the `survivor` unit, or each unit of `survivors` when the
  unit restated several rules, reaches every combination the unit was
  required in; the survivor of a dropped copy may be the unit itself;
- `project-scoped`, `mode-scoped`, `runtime-scoped`: every lost combination is
  outside the listed `projects`, `modes`, or `runtimeProfiles`; a mode-scoped
  loss also needs every guard unit of the baseline to stay reachable, and a
  runtime-scoped unit must name each listed runtime (`runtimeAliases`);
- `runtime-loaded`: every lost combination uses one of the listed
  `runtimeProfiles`, whose client loads the file itself;
- `removed`: `userApproval` records the date and the user's words.

Usage:
  python scripts/instruction_rule_ledger.py baseline
  python scripts/instruction_rule_ledger.py check [--migration]
  python scripts/instruction_rule_ledger.py links
  python scripts/instruction_rule_ledger.py report [--output <file>]
  python scripts/instruction_rule_ledger.py dispose --spec <file>

Exit status: 0 when the check passes, 1 when it finds a loss, a broken link, or
an invalid disposition, or when a spec entry does not hold, 2 when the history,
the budget, a registry, or the spec cannot be read.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import gzip
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
import zlib
from collections import OrderedDict
from collections.abc import Callable
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path

sys.dont_write_bytecode = True

import resolve_instruction_scope as resolver
from measure_instruction_budget import (
    BUDGET_PATH,
    BudgetError,
    enumerate_combinations,
    label,
    load_budget,
    parse_budget,
)
from repository_identity import REGISTRY_PATH, canonical_repository
from script_helpers import BoundedPipeProcess, run_bounded

NORMALIZATION = 1
DEFAULT_BASELINE = "docs/audits/instruction-context-budget/baseline-units.json"
DEFAULT_DISPOSITIONS = "docs/audits/instruction-context-budget/dispositions.json"
DEFAULT_REPORT = "docs/audits/instruction-context-budget/coverage-report.md"
ALIASES_PATH = ".agents/repository-aliases.json"
COVERAGE_KEYS = {"runtimeAliases", "guardUnits"}
MIGRATION_TRAILER = re.compile(r"^Instruction-Migration:[ \t]*\S", re.M)
DISPOSITION_KINDS = ("deduplicated", "project-scoped", "mode-scoped", "runtime-scoped", "runtime-loaded", "removed")
METADATA_KEYS = {"version", "last updated"}
METADATA_ENTRY = re.compile(r"^\**([A-Za-z][A-Za-z ]*?)\**:")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
FENCE_CLOSE = re.compile(r"^\s*(`{3,}|~{3,})\s*$")
HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*#*[ \t]*$")
LIST_ITEM = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])(?:[ \t]+|$)")
TABLE_ROW = re.compile(r"^\s*\|")
TABLE_SEPARATOR = re.compile(r"^\s*\|?(?:\s*:?-+:?\s*\|)+\s*(?::?-+:?\s*)?$")
QUOTE = re.compile(r"^\s*>")
LINK = re.compile(r"\[([^\]]*)\]\(([^)\s]+)((?:\s+\"[^\"]*\")?)\)")
CODE_SPAN = re.compile(r"`[^`]*`")
ANCHOR_TAG = re.compile(r"<a\s+(?:name|id)=\"([^\"]+)\"")
SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:", re.I)


class LedgerError(RuntimeError):
    """A history, budget, baseline, or registry that cannot be read."""


def unit_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def rewrite_target(path: str, target: str) -> str:
    """Return a relative link target as a repository-root path; leave other targets unchanged."""
    if SCHEME.match(target) or target.startswith(("<", "/")):
        return target
    relative, separator, anchor = target.partition("#")
    if not relative:
        return f"{path}{separator}{anchor}"
    return posixpath.normpath(posixpath.join(posixpath.dirname(path), relative)) + separator + anchor


def normalize(path: str, text: str) -> str:
    text = LINK.sub(lambda match: f"[{match[1]}]({rewrite_target(path, match[2])}{match[3]})", text)
    return " ".join(text.split())


def strip_quote(line: str) -> str:
    return re.sub(r"^\s*>[ \t]?", "", line)


def drop_metadata(lines: list[str]) -> list[str]:
    """Remove the metadata entries of a file's leading blockquote; an entry runs until the next `Key:` line."""
    kept, dropping = [], False
    for line in lines:
        content = strip_quote(line).strip()
        entry = METADATA_ENTRY.match(content)
        if entry is not None:
            dropping = entry[1].strip().lower() in METADATA_KEYS
        if not dropping:
            kept.append(line)
    return kept


def starts_block(line: str) -> bool:
    return bool(FENCE.match(line) or HEADING.match(line) or LIST_ITEM.match(line) or TABLE_ROW.match(line) or QUOTE.match(line))


def segment(path: str, data: bytes) -> list[dict]:
    """Split one governed file into units: `{"line", "text"}`, the text normalized."""
    text = resolver.canonical_bytes(data).decode("utf-8", "replace")
    if not path.endswith(".md"):
        whole = normalize(path, text)
        return [{"line": 1, "text": whole}] if whole else []
    lines = text.split("\n")
    units: list[dict] = []

    def add(start: int, body: str) -> None:
        normalized = normalize(path, body)
        if any(character.isalnum() for character in normalized):
            units.append({"line": start + 1, "text": normalized})

    position, leading = 0, True
    while position < len(lines):
        line = lines[position]
        if not line.strip() or HEADING.match(line):
            position += 1
            continue
        start = position
        fence = FENCE.match(line)
        if fence:
            marker = fence[1]
            position += 1
            while position < len(lines) and not lines[position].strip().startswith(marker[0] * len(marker)):
                position += 1
            position += 1
            add(start, "\n".join(lines[start:position]))
        elif QUOTE.match(line):
            while position < len(lines) and QUOTE.match(lines[position]):
                position += 1
            block = lines[start:position]
            if leading:
                block = drop_metadata(block)
            add(start, " ".join(strip_quote(item) for item in block))
        elif TABLE_ROW.match(line):
            position += 1
            if not TABLE_SEPARATOR.match(line):
                add(start, line)
        elif LIST_ITEM.match(line):
            body = [line[LIST_ITEM.match(line).end():]]
            position += 1
            while position < len(lines) and lines[position].strip() and not starts_block(lines[position]):
                body.append(lines[position])
                position += 1
            add(start, " ".join(body))
        else:
            while position < len(lines) and lines[position].strip() and not starts_block(lines[position]):
                position += 1
            add(start, " ".join(lines[start:position]))
        leading = False
    return units


def fence_after(line: str, opened: str | None) -> str | None:
    """The fence marker still open after `line`, given the one open before it.

    A fence closes only on a line of its own character, at least as long as its
    opening marker, with nothing after it, so a ```` fence may hold ``` lines.
    """
    if opened is None:
        match = FENCE.match(line)
        return match[1] if match else None
    match = FENCE_CLOSE.match(line)
    return None if match and match[1][0] == opened[0] and len(match[1]) >= len(opened) else opened


def linked_paths(path: str, data: bytes) -> set[str]:
    """Repository-root paths of the relative links of a Markdown file, outside fences and code spans."""
    found: set[str] = set()
    opened = None
    for line in resolver.canonical_bytes(data).decode("utf-8", "replace").split("\n"):
        before, opened = opened, fence_after(line, opened)
        if before or opened:
            continue
        for match in LINK.finditer(CODE_SPAN.sub("", line)):
            target = rewrite_target(path, match[2])
            if not SCHEME.match(target) and not target.startswith(("<", "/")):
                found.add(target.partition("#")[0])
    return found


class Recent(OrderedDict):
    """A cache of its `limit` most recently used entries, for values that can be built again."""

    def __init__(self, limit: int):
        super().__init__()
        self.limit = limit

    def __getitem__(self, key):
        value = super().__getitem__(key)
        self.move_to_end(key)
        return value

    def __setitem__(self, key, value) -> None:
        super().__setitem__(key, value)
        self.move_to_end(key)
        if len(self) > self.limit:
            self.popitem(last=False)


class Git:
    """Run git in one repository and read objects through one `cat-file --batch` process."""

    TREES = 4000
    LISTINGS = 1000

    def __init__(self, root: Path):
        self.root = root
        self.process: BoundedPipeProcess | None = None
        self.trees: Recent = Recent(self.TREES)  # tree SHA to its entries
        self.listings: Recent = Recent(self.LISTINGS)  # subtree SHA and prefix to its blobs by path
        self.identities: dict[str, str] = {}
        self.roots: dict[str, str] = {}

    def run(self, *arguments: str, input_data: str | None = None) -> str:
        try:
            completed = run_bounded(
                ["git", "-C", str(self.root), "-c", "core.quotePath=false", *arguments],
                input_data=input_data,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise LedgerError(f"git {' '.join(arguments)} failed: {exc}") from exc
        if completed.returncode != 0:
            raise LedgerError(f"git {' '.join(arguments)} failed: {completed.stderr.strip()}")
        return completed.stdout

    def merge_bases(self, first: str, second: str) -> list[str]:
        """The best common ancestors of two commits; none when their histories are unrelated."""
        try:
            completed = run_bounded(["git", "-C", str(self.root), "merge-base", "--all", first, second])
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise LedgerError(f"git merge-base --all {first} {second} failed: {exc}") from exc
        if completed.returncode == 1 and not completed.stderr.strip():
            return []
        if completed.returncode != 0:
            raise LedgerError(f"git merge-base --all {first} {second} failed: {completed.stderr.strip()}")
        return completed.stdout.split()

    def read_object(self, name: str, kind: str, missing_ok: bool = False) -> bytes | None:
        """Read an object of type `kind` by SHA or object name; None when it is missing and `missing_ok`."""
        if "\n" in name or "\r" in name:
            raise LedgerError("git cat-file object names cannot contain newlines")

        def read(process):
            process.stdin.write(f"{name}\n".encode("utf-8"))
            process.stdin.flush()
            header = process.stdout.readline().decode("utf-8", "replace").split()
            if missing_ok and header[-1:] == ["missing"]:
                return None
            if len(header) != 3 or header[1] != kind:
                raise LedgerError(f"git cat-file cannot read {kind} {name}")
            size = int(header[2])
            if size < 0:
                raise LedgerError(f"git cat-file returned an invalid size for {name}")
            data = process.stdout.read(size)
            if len(data) != size or process.stdout.read(1) != b"\n":
                raise LedgerError(f"git cat-file returned an incomplete object for {name}")
            return data

        try:
            if self.process is None:
                self.process = BoundedPipeProcess(["git", "-C", str(self.root), "cat-file", "--batch"])
            return self.process.call(read)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            raise LedgerError(f"git cat-file cannot read {kind} {name}: {exc}") from exc

    def blob(self, sha: str, missing_ok: bool = False) -> bytes | None:
        """Read a blob by SHA or object name, such as `<commit>:<path>`; None when it is missing and `missing_ok`."""
        return self.read_object(sha, "blob", missing_ok)

    def canonical_identity(self, sha: str) -> str:
        """The blob SHA of the canonical bytes of blob `sha`: itself unless the blob holds a CRLF, cached by SHA."""
        if sha not in self.identities:
            data = self.blob(sha)
            canonical = resolver.canonical_bytes(data)
            self.identities[sha] = sha if canonical == data else hashlib.sha1(b"blob %d\0" % len(canonical) + canonical).hexdigest()
        return self.identities[sha]

    def commit_root(self, commit: str) -> str:
        """The SHA of a commit's root tree, cached by commit SHA."""
        if commit not in self.roots:
            header = self.read_object(commit, "commit").split(b"\n", 1)[0].split()
            if len(header) != 2 or header[0] != b"tree":
                raise LedgerError(f"git cat-file cannot read the tree of commit {commit}")
            self.roots[commit] = header[1].decode("ascii")
        return self.roots[commit]

    def tree_entries(self, sha: str) -> list[tuple[str, str, bool]]:
        """The entries of one tree object, as `(name, sha, is_tree)` in stored order, cached by tree SHA.

        Submodule entries hold no blob and are left out, as `ls-tree -r` lists them as commits.
        """
        if sha not in self.trees:
            data, entries, position = self.read_object(sha, "tree"), [], 0
            while position < len(data):
                space = data.index(b" ", position)
                end = data.index(b"\0", space)
                mode = data[position:space]
                if mode != b"160000":
                    entries.append((data[space + 1 : end].decode("utf-8", "replace"), data[end + 1 : end + 21].hex(), mode == b"40000"))
                position = end + 21
            self.trees[sha] = entries
        return self.trees[sha]

    def tree_blobs(self, sha: str, prefix: str = "") -> dict[str, str]:
        """The blobs under a tree by path, in the order of `git ls-tree -r`; the listings of subtrees are cached."""
        if (sha, prefix) in self.listings:
            return self.listings[sha, prefix]
        found: dict[str, str] = {}
        for name, entry, is_tree in self.tree_entries(sha):
            if is_tree:
                found.update(self.tree_blobs(entry, f"{prefix}{name}/"))
            else:
                found[prefix + name] = entry
        if prefix:
            self.listings[sha, prefix] = found
        return found

    def close(self) -> None:
        if self.process is not None:
            process, self.process = self.process, None
            try:
                process.close()
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise LedgerError(f"git cat-file shutdown failed: {exc}") from exc


class CommitTree:
    """The files of one commit."""

    def __init__(self, git: Git, commit: str):
        self.git, self.name = git, commit[:12]
        self.blobs = git.tree_blobs(git.commit_root(commit))

    def paths(self) -> list[str]:
        return list(self.blobs)

    def identity(self, path: str) -> str | None:
        """The blob SHA of the path's canonical bytes, as `WorkingTree.identity` computes it."""
        sha = self.blobs.get(path)
        return None if sha is None else self.git.canonical_identity(sha)

    def read(self, path: str) -> bytes | None:
        sha = self.blobs.get(path)
        return None if sha is None else self.git.blob(sha)


class PathTree:
    """Some files of one commit, found path by path instead of listing its whole tree."""

    def __init__(self, git: Git, commit: str):
        self.git, self.name = git, commit[:12]
        self.root = git.commit_root(commit)

    def blob(self, path: str) -> str | None:
        sha, parts = self.root, path.split("/")
        for position, name in enumerate(parts):
            wanted_tree = position < len(parts) - 1
            sha = next((entry for entry_name, entry, is_tree in self.git.tree_entries(sha) if entry_name == name and is_tree == wanted_tree), None)
            if sha is None:
                return None
        return sha

    def identity(self, path: str) -> str | None:
        sha = self.blob(path)
        return None if sha is None else self.git.canonical_identity(sha)

    def read(self, path: str) -> bytes | None:
        sha = self.blob(path)
        return None if sha is None else self.git.blob(sha)


class WorkingTree:
    """The tracked and untracked, not ignored, files of the working tree."""

    def __init__(self, git: Git):
        self.root, self.name = git.root, "working tree"
        output = git.run("ls-files", "--cached", "--others", "--exclude-standard", "-z")
        self.files = sorted({path for path in output.split("\0") if path and (git.root / path).is_file()})
        self.cache: dict[str, bytes] = {}

    def paths(self) -> list[str]:
        return self.files

    def read(self, path: str) -> bytes | None:
        if path not in self.cache:
            file = self.root / path
            self.cache[path] = resolver.canonical_bytes(file.read_bytes()) if file.is_file() else None
        return self.cache[path]

    def identity(self, path: str) -> str | None:
        data = self.read(path)
        return None if data is None else hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


@lru_cache(maxsize=None)
def glob_match(path: str, pattern: str) -> bool:
    """Match one path against a glob whose `*` never crosses `/`, as `Path.glob` does."""
    if "**" in pattern:
        raise LedgerError(f"repository scope glob {pattern} uses **, which the ledger does not support")
    parts, pattern_parts = path.split("/"), pattern.split("/")
    return len(parts) == len(pattern_parts) and all(fnmatchcase(part, wanted) for part, wanted in zip(parts, pattern_parts))


class Universe:
    """Assign one bit to each resolution combination seen in any tree of a run.

    A repository scope is identified by its canonical name, so a scope whose
    repository moved keeps its combinations; each bit keeps the combination
    first seen, whose names the baseline digests and the messages use.
    """

    def __init__(self):
        self.bits: dict[tuple, int] = {}
        self.combinations: list[dict] = []

    def bit(self, combination: dict) -> int:
        repository = combination["repository"]
        repository = None if repository is None else canonical_repository(repository).casefold()
        key = (tuple(combination["modes"]), combination["project"], combination["runtimeProfile"], repository)
        if key not in self.bits:
            self.bits[key] = len(self.combinations)
            self.combinations.append(combination)
        return 1 << self.bits[key]

    def members(self, mask: int) -> list[dict]:
        return [combination for index, combination in enumerate(self.combinations) if mask >> index & 1]


class Ledger:
    """Build per-tree reach models, sharing caches across the trees of one run.

    A model holds a record for each unit, so keeping one per replayed commit
    takes close to 1 GB. The replay reads the models of a commit and of its
    parent, so `MODELS` covers it; an older one is built again.
    """

    MODELS = 24
    UNITS = 1500

    def __init__(self, root: Path):
        self.root = root
        self.git = Git(root)
        self.universe = Universe()
        self.units: Recent = Recent(self.UNITS)  # path and blob to the units of the file
        self.links: dict[tuple[str, str], set[str]] = {}
        self.indexes: dict[str, tuple[dict, str | None]] = {}
        self.registries: dict[tuple, dict] = {}
        self.texts: dict[str, str] = {}
        self.models: Recent = Recent(self.MODELS)  # commit to its model
        self.sources: dict[str, str] = {}
        self.recorded: dict[str, dict[str, dict]] = {}

    def close(self) -> None:
        self.git.close()

    def recorded_dispositions(self, commit: str) -> dict[str, dict]:
        """The valid `deduplicated` dispositions that a commit's tree records, by unit.

        The first entry of a unit wins, as in `check`. A missing file, or one
        that does not parse, records none, so a broken history never releases a
        loss; a path that holds no blob fails the check.
        """
        if commit not in self.recorded:
            found: dict[str, dict] = {}
            data = self.git.blob(f"{commit}:{DEFAULT_DISPOSITIONS}", missing_ok=True)
            try:
                document = json.loads(data.decode("utf-8")) if data is not None else {}
            except (UnicodeDecodeError, ValueError):
                document = {}
            entries = document.get("dispositions") if isinstance(document, dict) else None
            for position, disposition in enumerate(entries if isinstance(entries, list) else []):
                if not disposition_shape_errors(position, disposition):
                    found.setdefault(disposition["unit"], disposition)
            self.recorded[commit] = {unit: item for unit, item in found.items() if item["kind"] == "deduplicated"}
        return self.recorded[commit]

    def json_file(self, tree, path: str) -> object:
        data = tree.read(path)
        if data is None:
            raise LedgerError(f"{tree.name} has no {path}")
        try:
            return json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise LedgerError(f"{tree.name}: cannot parse {path}: {error}") from error

    def registry(self, tree, fallback_mode_sets: list[list[str]] | None) -> dict:
        """Index, scopes, and combination masks of a tree, cached by the bytes of the files that determine them."""
        index_identity = tree.identity(resolver.DEFAULT_INDEX)
        try:
            if index_identity not in self.indexes:
                index = resolver.parse_index(self.json_file(tree, resolver.DEFAULT_INDEX))
                self.indexes[index_identity] = index, resolver.repository_scope_glob(index)
            index, pattern = self.indexes[index_identity]
            scope_paths = sorted(path for path in tree.paths() if pattern and glob_match(path, pattern))
            key = (
                index_identity,
                tuple((path, tree.identity(path)) for path in scope_paths),
                tree.identity(BUDGET_PATH) or json.dumps(fallback_mode_sets),
            )
            if key in self.registries:
                return self.registries[key]
            scopes = resolver.parse_repository_scopes([(path, self.json_file(tree, path)) for path in scope_paths])
        except resolver.ScopeError as error:
            raise LedgerError(f"{tree.name}: {error}") from error
        if tree.read(BUDGET_PATH) is not None:
            try:
                mode_sets = parse_budget(self.json_file(tree, BUDGET_PATH))["modeSets"]
            except BudgetError as error:
                raise LedgerError(f"{tree.name}: {error}") from error
        elif fallback_mode_sets is not None:
            mode_sets = fallback_mode_sets
        else:
            raise LedgerError(f"{tree.name} has no {BUDGET_PATH}")
        universe = 0
        # Many combinations resolve to the same lists, so each distinct list is spread over its paths once.
        inline_lists: dict[tuple, int] = {}
        pointer_lists: dict[tuple, int] = {}
        selected: dict[str | None, list[dict]] = {}
        try:
            combinations = enumerate_combinations(index, scopes, {"modeSets": mode_sets})
            for combination in combinations:
                bit = self.universe.bit(combination)
                universe |= bit
                repository = combination["repository"]
                if repository not in selected:
                    scope = resolver.select_repository_scope(scopes, repository)[1]
                    selected[repository] = [] if scope is None else [scope]
                arguments = (index, combination["modes"], combination["project"], combination["runtimeProfile"], repository, selected[repository])
                paths = tuple(resolver.resolve(*arguments))
                inline_lists[paths] = inline_lists.get(paths, 0) | bit
                entries = tuple((entry["path"], resolver.pointer_owner(entry)) for entry in resolver.resolve_on_demand(*arguments, inline=paths))
                pointer_lists[entries] = pointer_lists.get(entries, 0) | bit
        except (resolver.ScopeError, BudgetError) as error:
            raise LedgerError(f"{tree.name}: {error}") from error
        inline: dict[str, int] = {}
        for paths, mask in inline_lists.items():
            for path in paths:
                inline[path] = inline.get(path, 0) | mask
        pointers: dict[tuple[str, str], int] = {}
        for entries, mask in pointer_lists.items():
            for entry in entries:
                pointers[entry] = pointers.get(entry, 0) | mask
        registry = {
            "index": index,
            "scopes": scopes,
            "modeSets": mode_sets,
            "universe": universe,
            "inline": inline,
            "pointers": pointers,
            "layers": file_layers(index, scopes),
        }
        self.registries[key] = registry
        return registry

    def file_units(self, tree, path: str) -> list[dict]:
        identity = tree.identity(path)
        if identity is None:
            return []
        key = (path, identity)
        if key not in self.units:
            units = segment(path, tree.read(path))
            for unit in units:
                unit["hash"] = sys.intern(unit_hash(unit["text"]))
                unit["text"] = self.texts.setdefault(unit["hash"], unit["text"])
            self.units[key] = units
        return self.units[key]

    def file_links(self, tree, path: str) -> set[str]:
        identity = tree.identity(path)
        if identity is None:
            return set()
        key = (path, identity)
        if key not in self.links:
            self.links[key] = linked_paths(path, tree.read(path))
        return self.links[key]

    def model(self, tree, fallback_mode_sets: list[list[str]] | None = None) -> dict:
        """Return each unit hash's reach in a tree, `[levels, path, line]`, with its registry.

        A file reaches the combinations that hold it inline and those that list
        it under a mandatory reference; any other reference reaches nothing.
        `levels[i]` is the mask of the combinations that more than `i` copies of
        the unit reach.
        """
        registry = self.registry(tree, fallback_mode_sets)
        inline, pointers = registry["inline"], registry["pointers"]
        files = dict(inline)
        skills = {path.split("/")[-2]: path for path in tree.paths() if path.startswith(".agents/skills/") and path.endswith("/SKILL.md")}
        staged = {path for path, owner in pointers if owner.startswith("stage:")}
        linking: dict[str, int] = {}
        if staged:
            for source, mask in inline.items():
                for path in staged & self.file_links(tree, source):
                    linking[path] = linking.get(path, 0) | mask
        for (path, owner), mask in pointers.items():
            if owner.startswith("skill:"):
                skill = skills.get(owner.removeprefix("skill:"))
                mandatory = mask if skill is not None and path in self.file_links(tree, skill) else 0
            elif owner.startswith("stage:"):
                mandatory = mask & linking.get(path, 0)
            else:
                mandatory = 0
            files[path] = files.get(path, 0) | mandatory
        reach: dict[str, list] = {}
        for path in sorted(files):
            for unit in self.file_units(tree, path):
                record = reach.setdefault(unit["hash"], [[], path, unit["line"]])
                add_copy(record[0], files[path])
        return {"registry": registry, "reach": reach, "files": files, "universe": registry["universe"]}

    def commit_model(self, commit: str, fallback_mode_sets: list[list[str]]) -> dict:
        """The model of a commit, built from its own tree unless `alias` gave it another commit's."""
        source = self.sources.setdefault(commit, commit)
        if source not in self.models:
            self.models[source] = self.model(CommitTree(self.git, source), fallback_mode_sets)
        return self.models[source]

    def alias(self, commit: str, parent: str) -> None:
        """Model `commit` with its parent's model, which a change outside every model input leaves as it is."""
        self.sources[commit] = self.sources.get(parent, parent)


def file_layers(index: dict, scopes: list[dict]) -> dict[str, list[str]]:
    """Name every layer that lists each governed path."""
    layers: dict[str, list[str]] = {}

    def add(path: str, name: str) -> None:
        layers.setdefault(resolver.normalize_paths([path])[0], []).append(name)

    for prefix, source in [("", index), *((f"{scope['repository']} ", scope) for scope in scopes)]:
        for path in source.get("always", []):
            add(path, f"{prefix}always")
        for section in ("modes", "projects", "runtimeProfiles"):
            for key, paths in source.get(section, {}).items():
                for path in paths:
                    add(path, f"{prefix}{section}.{key}")
        for entry in source.get("onDemand", []):
            add(entry["path"], f"{prefix}onDemand")
    return layers


def add_copy(levels: list[int], mask: int) -> None:
    """Count one more copy in the combinations of `mask`; `levels[i]` holds those with more than `i` copies."""
    carry = mask
    for position, level in enumerate(levels):
        if not carry:
            return
        levels[position] = level | carry
        carry &= level
    if carry:
        levels.append(carry)


def level_of(levels: list[int], position: int) -> int:
    return levels[position] if position < len(levels) else 0


def trimmed(levels: list[int]) -> list[int]:
    while levels and not levels[-1]:
        levels = levels[:-1]
    return levels


def reach_of(model: dict, unit: str) -> list[int]:
    record = model["reach"].get(unit)
    return [] if record is None else record[0]


def required_mask(levels: list[int]) -> int:
    """The combinations that need at least one copy."""
    mask = 0
    for level in levels:
        mask |= level
    return mask


def coverage_config(budget: dict) -> dict:
    """Validate the `coverage` section of the budget file and fill in its defaults.

    The baseline and dispositions paths are fixed: a configurable baseline path
    would let a change point the check at a regenerated baseline.
    """
    config = budget.get("coverage", {})
    unknown = sorted(set(config) - COVERAGE_KEYS)
    if unknown:
        raise LedgerError(f"{BUDGET_PATH} coverage.{unknown[0]} is not a coverage setting; the baseline and dispositions paths are fixed")
    result = {
        "baseline": DEFAULT_BASELINE,
        "dispositions": DEFAULT_DISPOSITIONS,
        "runtimeAliases": config.get("runtimeAliases", {}),
        "guardUnits": config.get("guardUnits", []),
    }
    aliases = result["runtimeAliases"]
    if not isinstance(aliases, dict) or any(
        not isinstance(names, list) or not names or any(not isinstance(name, str) or not name for name in names)
        for names in aliases.values()
    ):
        raise LedgerError(f"{BUDGET_PATH} coverage.runtimeAliases must map runtime profiles to non-empty name lists")
    guards = result["guardUnits"]
    if not isinstance(guards, list) or any(
        not isinstance(guard, dict) or any(not isinstance(guard.get(key), str) or not guard.get(key) for key in ("name", "path", "contains"))
        for guard in guards
    ):
        raise LedgerError(f"{BUDGET_PATH} coverage.guardUnits entries must name a name, path, and contains text")
    return result


def guard_units(ledger: Ledger, tree, guards: list[dict]) -> list[dict]:
    """Resolve each guard to the one unit of its file whose normalized text contains its text."""
    resolved = []
    for guard in guards:
        matches = [unit for unit in ledger.file_units(tree, guard["path"]) if " ".join(guard["contains"].split()) in unit["text"]]
        if len(matches) != 1:
            raise LedgerError(f"guard unit {guard['name']} matches {len(matches)} units of {guard['path']} in {tree.name}, not one")
        resolved.append({"name": guard["name"], "path": guard["path"], "hash": matches[0]["hash"]})
    return resolved


def reach_digest(universe: Universe, mask: int) -> str:
    """Hash the sorted combinations of a mask, so a baseline can pin a reach without bit positions."""
    keys = sorted(
        json.dumps([item["modes"], item["project"], item["runtimeProfile"], item["repository"]])
        for item in universe.members(mask)
    )
    return hashlib.sha256("\n".join(keys).encode("utf-8")).hexdigest()[:16]


def baseline_document(ledger: Ledger, tree, model: dict, guards: list[dict]) -> str:
    """Render the baseline deterministically: one line per unit, `[line, hash]`.

    The baseline also pins the combinations of the tree and, for each file, the
    combinations it reaches, so that code which resolves the tree differently
    no longer regenerates it.
    """
    registry = model["registry"]
    files = sorted(registry["layers"])
    unit_count = sum(len(ledger.file_units(tree, path)) for path in files)
    header = {
        "schemaVersion": 1,
        "normalization": NORMALIZATION,
        "modeSets": registry["modeSets"],
        "combinationCount": bin(model["universe"]).count("1"),
        "combinations": reach_digest(ledger.universe, model["universe"]),
        "fileCount": len(files),
        "unitCount": unit_count,
        "guardUnits": guard_units(ledger, tree, guards),
    }
    lines = ["{"]
    lines += [f"  {json.dumps(key)}: {json.dumps(value)}," for key, value in header.items()]
    lines.append('  "files": [')
    for position, path in enumerate(files):
        units = ledger.file_units(tree, path)
        rows = ",\n".join(f"        [{unit['line']}, \"{unit['hash']}\"]" for unit in units)
        lines.append("    {")
        lines.append(f"      \"path\": {json.dumps(path)},")
        lines.append(f"      \"layers\": {json.dumps(registry['layers'][path])},")
        lines.append(f"      \"reach\": {json.dumps(reach_digest(ledger.universe, model['files'].get(path, 0)))},")
        lines.append("      \"units\": [" + (f"\n{rows}\n      ]" if units else "]"))
        lines.append("    }" + ("," if position < len(files) - 1 else ""))
    lines += ["  ]", "}"]
    return "\n".join(lines) + "\n"


def write_baseline(root: Path) -> dict:
    budget = load_ledger_budget(root)
    config = coverage_config(budget)
    ledger = Ledger(root)
    try:
        tree = WorkingTree(ledger.git)
        model = ledger.model(tree)
        document = baseline_document(ledger, tree, model, config["guardUnits"])
    finally:
        ledger.close()
    path = root / config["baseline"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document, encoding="utf-8", newline="\n")
    summary = json.loads(document)
    return {key: summary[key] for key in ("fileCount", "unitCount", "combinationCount")} | {"path": config["baseline"]}


def load_ledger_budget(root: Path) -> dict:
    try:
        return load_budget(root)
    except BudgetError as error:
        raise LedgerError(str(error)) from error


def load_disposition_document(root: Path, path: str) -> dict:
    file = root / path
    if not file.is_file():
        raise LedgerError(f"{path} is missing")
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise LedgerError(f"cannot parse {path}: {error}") from error
    if not isinstance(data, dict) or data.get("schemaVersion") != 1 or not isinstance(data.get("dispositions"), list):
        raise LedgerError(f"{path} must be an object with schemaVersion 1 and a dispositions list")
    return data


def load_dispositions(root: Path, path: str) -> list[dict]:
    return load_disposition_document(root, path)["dispositions"]


def disposition_shape_errors(position: int, disposition: object) -> list[str]:
    where = f"disposition {position}"
    if not isinstance(disposition, dict):
        return [f"{where} must be an object"]
    errors = []
    if not isinstance(disposition.get("unit"), str) or re.fullmatch(r"[0-9a-f]{16}", disposition["unit"]) is None:
        errors.append(f"{where} unit must be a 16-digit unit hash")
    if disposition.get("kind") not in DISPOSITION_KINDS:
        errors.append(f"{where} kind must be one of {', '.join(DISPOSITION_KINDS)}")
    if not isinstance(disposition.get("justification"), str) or not disposition["justification"].strip():
        errors.append(f"{where} needs a justification")
    lists = {"project-scoped": "projects", "mode-scoped": "modes", "runtime-scoped": "runtimeProfiles", "runtime-loaded": "runtimeProfiles"}
    field = lists.get(disposition.get("kind"))
    if field is not None:
        values = disposition.get(field)
        if not isinstance(values, list) or not values or any(not isinstance(value, str) or not value for value in values):
            errors.append(f"{where} ({disposition['kind']}) needs a non-empty {field} list")
    if disposition.get("kind") == "deduplicated":
        if "survivor" in disposition and "survivors" in disposition:
            errors.append(f"{where} (deduplicated) names either a survivor or survivors, not both")
        elif "survivors" in disposition:
            survivors = disposition["survivors"]
            if (
                not isinstance(survivors, list)
                or not survivors
                or any(not isinstance(survivor, str) or re.fullmatch(r"[0-9a-f]{16}", survivor) is None for survivor in survivors)
                or len(set(survivors)) != len(survivors)
            ):
                errors.append(f"{where} (deduplicated) survivors must be a non-empty list of distinct unit hashes")
        elif not isinstance(disposition.get("survivor"), str) or re.fullmatch(r"[0-9a-f]{16}", disposition["survivor"]) is None:
            errors.append(f"{where} (deduplicated) needs the survivor unit hash")
    if disposition.get("kind") == "removed":
        approval = disposition.get("userApproval")
        if not isinstance(approval, dict) or any(not isinstance(approval.get(key), str) or not approval[key].strip() for key in ("date", "quote")):
            errors.append(f"{where} (removed) needs userApproval with the date and the user's words")
    return errors


def survivors_of(disposition: dict) -> list[str]:
    """The survivor units of a valid `deduplicated` disposition, in their recorded order."""
    return disposition["survivors"] if "survivors" in disposition else [disposition["survivor"]]


def describe_combinations(universe: Universe, mask: int, limit: int = 3) -> str:
    members = universe.members(mask)
    shown = "; ".join(label(combination) for combination in members[:limit])
    return shown + (f"; and {len(members) - limit} more" if len(members) > limit else "")


def judge(disposition: dict, unit: str, record: dict, lost: int, model: dict, ledger: Ledger, config: dict, guards: list[str], protected: dict) -> str | None:
    """Return why a disposition does not justify the loss, or None when it does."""
    kind = disposition["kind"]
    lost_combinations = ledger.universe.members(lost)
    registry = model["registry"]
    if kind == "deduplicated":
        for survivor in survivors_of(disposition):
            if survivor not in model["reach"]:
                return (
                    f"its survivor {survivor} is not a unit of the working tree; name the unit that now holds its text "
                    "with a repoint entry of `instruction_rule_ledger.py dispose --spec`"
                )
            missing = required_mask(record["levels"]) & ~level_of(reach_of(model, survivor), 0)
            if missing:
                return f"its survivor {survivor} does not reach {describe_combinations(ledger.universe, missing)}"
        return None
    if kind == "removed":
        return None
    if kind == "project-scoped":
        unknown = sorted(set(disposition["projects"]) - set(registry["index"].get("projects", {})))
        if unknown:
            return f"it names unknown project {unknown[0]}"
        outside = [item for item in lost_combinations if item["project"] in disposition["projects"]]
        return f"the unit is lost inside its projects: {label(outside[0])}" if outside else None
    if kind == "mode-scoped":
        unknown = sorted(set(disposition["modes"]) - resolver.VALID_MODES)
        if unknown:
            return f"it names unknown mode {unknown[0]}"
        outside = [item for item in lost_combinations if set(item["modes"]) & set(disposition["modes"])]
        if outside:
            return f"the unit is lost inside its modes: {label(outside[0])}"
        for guard in guards:
            guard_record = protected.get(guard)
            if guard_record is None or required_mask(guard_record["levels"]) & ~level_of(reach_of(model, guard), 0):
                return f"guard unit {guard} no longer reaches every combination it needs"
        return None
    profiles = disposition["runtimeProfiles"]
    unknown = sorted(set(profiles) - set(registry["index"].get("runtimeProfiles", {})))
    if unknown:
        return f"it names unknown runtime profile {unknown[0]}"
    if kind == "runtime-scoped":
        text = ledger.texts.get(unit, "").casefold()
        for profile in profiles:
            names = config["runtimeAliases"].get(profile, [profile])
            if not any(name.casefold() in text for name in names):
                return f"the unit text does not name runtime {profile}"
        outside = [item for item in lost_combinations if item["runtimeProfile"] in profiles]
        return f"the unit is lost inside its runtime profiles: {label(outside[0])}" if outside else None
    outside = [item for item in lost_combinations if item["runtimeProfile"] not in profiles]
    return f"the unit is lost where no listed runtime loads it: {label(outside[0])}" if outside else None


def follow_survivors(protected: dict, dispositions: dict[str, dict], before: dict, after: dict) -> None:
    """Hand a deduplicated loss over to its survivors where an upstream change drops one of them.

    `dispositions` are those recorded in the tree before the change. Where the
    unit is lost before the change, every survivor reaches it, and the change
    drops a survivor, the lost part of the unit's requirement moves to its
    survivors, one copy each; the copies the unit still has stay required.
    `apply_upstream` then releases a dropped survivor as it releases any unit
    the change removes, and the other survivors stay required. Without this,
    a later edit of a merged whole-file unit, such as a registry, would leave the
    disposition naming a survivor that no longer exists.
    """
    for unit, disposition in dispositions.items():
        record = protected.get(unit)
        if record is None:
            continue
        reach, survivors = reach_of(before, unit), survivors_of(disposition)
        held = 0
        for position, needed in enumerate(record["levels"]):
            held |= needed & ~level_of(reach, position)
        dropped = 0
        for survivor in survivors:
            present = level_of(reach_of(before, survivor), 0)
            held &= present
            dropped |= present & ~level_of(reach_of(after, survivor), 0)
        moved = held & dropped
        if not moved:
            continue
        record["levels"] = trimmed([level & ~(moved & ~level_of(reach, position)) for position, level in enumerate(record["levels"])])
        if not record["levels"]:
            del protected[unit]
        for survivor in survivors:
            target = protected.get(survivor)
            if target is None:
                source = before["reach"][survivor]
                protected[survivor] = {"levels": [moved], "path": source[1], "line": source[2]}
            else:
                target["levels"] = [level_of(target["levels"], 0) | moved, *target["levels"][1:]]


def apply_upstream(protected: dict, expected: int, before: dict, after: dict) -> int:
    """Apply one upstream change and return the expected combinations after it.

    The change drops the reach it removed from each unit and protects the reach
    it added, copy level by copy level: where it takes a unit below `i + 1`
    copies, `i + 1` copies are no longer required, and where it brings the unit
    to `i + 1` copies in an expected combination, they become required.
    Only combinations the change itself adds or removes can change what is
    expected. An edit from an older branch cannot revive a combination retired
    elsewhere, and an earlier migration's lost combinations remain expected.
    """
    dropped = before["universe"] & ~after["universe"]
    expected = (expected & ~dropped) | (after["universe"] & ~before["universe"])
    for unit in set(before["reach"]) | set(after["reach"]):
        old, new = reach_of(before, unit), reach_of(after, unit)
        if old == new:
            continue
        record = protected.get(unit)
        current = record["levels"] if record is not None else []
        levels = trimmed([
            (level_of(current, i) & ~(level_of(old, i) & ~level_of(new, i)))
            | (level_of(new, i) & ~level_of(old, i) & expected)
            for i in range(max(len(current), len(old), len(new)))
        ])
        if not levels:
            protected.pop(unit, None)
        elif record is not None:
            record["levels"] = levels
        else:
            source = after["reach"].get(unit) or before["reach"][unit]
            protected[unit] = {"levels": levels, "path": source[1], "line": source[2]}
    if dropped:
        for unit in list(protected):
            protected[unit]["levels"] = trimmed([level & ~dropped for level in protected[unit]["levels"]])
            if not protected[unit]["levels"]:
                del protected[unit]
    return expected


def coverage_settings(tree) -> object:
    """The `coverage` section of a tree's budget file, or its raw bytes when the file is not a JSON object."""
    data = tree.read(BUDGET_PATH)
    try:
        budget = json.loads(data)
    except (TypeError, ValueError):
        return data
    return budget.get("coverage") if isinstance(budget, dict) else data


def engine_path(path: str) -> bool:
    """Whether a path can change the code the check runs: any path under `scripts/` outside `scripts/tests/`, and the alias registry.

    The check runs with `scripts/` first on its import path, so a module added
    there, such as `scripts/fnmatch.py`, shadows a standard-library import. The
    prefix is compared case-insensitively because a case-insensitive checkout
    puts `Scripts/fnmatch.py` in `scripts/`. The working tree's alias registry
    decides which repository scopes of every tree are one combination.
    """
    folded = path.casefold()
    return folded == ALIASES_PATH or folded.startswith("scripts/") and not folded.startswith("scripts/tests/")


def changed_paths(before, after) -> list[str]:
    """The engine paths and the budget file whose content differs between two trees."""
    paths = {path for path in (*before.paths(), *after.paths()) if engine_path(path) or path == BUDGET_PATH}
    return sorted(path for path in paths if before.identity(path) != after.identity(path))


def migration_errors(where: str, paths: list[str], before, after) -> list[str]:
    """Report a migration that changes what decides reach: code the check can import, or its coverage settings.

    Every tree is modeled with the working tree's code, so a migration that
    changed it could redefine the reach of the baseline itself. `paths` are the
    paths the migration changes; `before` and `after` are read only to compare
    the coverage settings.
    """
    errors = [
        f"{where} changes {path}, which can change the code that decides reach; commit that change without the Instruction-Migration trailer"
        for path in sorted(paths)
        if engine_path(path)
    ]
    if BUDGET_PATH in paths and coverage_settings(before) != coverage_settings(after):
        errors.append(f"{where} changes the coverage settings of {BUDGET_PATH}; commit that change without the Instruction-Migration trailer")
    return errors


def touches_model(model: dict, paths: list[str]) -> bool:
    """Whether changing these paths can change a reach model: the registry, a governed file, or a skill."""
    registry = model["registry"]
    pattern = resolver.repository_scope_glob(registry["index"])
    return any(
        path in registry["layers"]
        or path in (resolver.DEFAULT_INDEX, BUDGET_PATH)
        or path.endswith("/SKILL.md")
        or (pattern is not None and glob_match(path, pattern))
        for path in paths
    )


def nul_records(output: str) -> list[str]:
    """The records of a `git log -z` output, each ended by NUL."""
    records = output.split("\0")
    return records[:-1] if records and records[-1] == "" else records


REWRITE_SIMILARITY = 0.3


def similar(old: str, new: str) -> bool:
    """Whether two unit texts share enough of their words, by Jaccard index, for the new one to rewrite the old one."""
    old_words, new_words = set(re.findall(r"\w+", old.lower())), set(re.findall(r"\w+", new.lower()))
    union = old_words | new_words
    return bool(union) and len(old_words & new_words) >= REWRITE_SIMILARITY * len(union)


def rewrite_pairs(ledger: Ledger, parent: str, commit: dict, before: dict, after: dict) -> list[list[str]]:
    """`[path, old, new]` for each Markdown unit that a commit rewrote in place.

    The pair is a hunk of the diff between the file's unit sequences before and
    after the commit that swaps one unit, which the commit removes, for one new
    unit that shares enough of its words; a hunk that also adds, drops or
    rewrites a neighbor, or puts an unrelated rule in its place, pairs nothing.
    """
    pairs: list[list[str]] = []
    if not before["reach"].keys() - after["reach"].keys():
        return pairs
    trees = None
    for path in commit["paths"]:
        if not path.endswith(".md"):
            continue
        if trees is None:
            trees = PathTree(ledger.git, parent), PathTree(ledger.git, commit["sha"])
        old = ledger.file_units(trees[0], path)
        new = ledger.file_units(trees[1], path)
        matcher = difflib.SequenceMatcher(None, [unit["hash"] for unit in old], [unit["hash"] for unit in new], autojunk=False)
        for tag, start, end, new_start, new_end in matcher.get_opcodes():
            if tag != "replace" or end - start != 1 or new_end - new_start != 1:
                continue
            removed, added = old[start], new[new_start]
            if not (removed["hash"] in before["reach"] and removed["hash"] not in after["reach"]):
                continue
            if not (added["hash"] in after["reach"] and added["hash"] not in before["reach"]):
                continue
            if similar(removed["text"], added["text"]):
                pairs.append([path, removed["hash"], added["hash"]])
    return pairs


def ancestry(commits: list[dict]) -> dict[str, int]:
    """Each commit's ancestors inside the replayed range, itself included, as a bitmask by position in `commits`."""
    masks: dict[str, int] = {}
    for position, commit in enumerate(commits):
        mask = 1 << position
        for parent in commit["parents"]:
            mask |= masks.get(parent, 0)
        masks[commit["sha"]] = mask
    return masks


def own_bit(masks: dict[str, int], sha: str) -> int:
    """The bit of `sha` itself in the masks of `ancestry`, its highest one since the history is topological."""
    return 1 << (masks[sha].bit_length() - 1)


def holds(ledger: Ledger, commit: str, path: str, unit: str) -> bool:
    """Whether the file `path` of a commit holds `unit`."""
    return any(item["hash"] == unit for item in ledger.file_units(PathTree(ledger.git, commit), path))


def resolve_merged_rewrites(ledger: Ledger, merge: dict, rewrites: dict[str, list[list[str]]], masks: dict[str, int], protected: dict, resolved: dict) -> None:
    """Record in `resolved` each protected rewrite that a merge dropped for a concurrent rewrite of the same unit.

    `rewrites` maps `path\\0unit`, the first unit of a chain of in-place
    rewrites, to the `[commit, new]` pairs of `rewrite_pairs` along it. A
    rewrite is resolved when the merge joins it with another commit's rewrite
    of the same chain: one parent has the rewrite's commit but not the other
    and its file holds the rewrite, another parent has the other commit but
    not the rewrite's and its file holds the other unit, the merge's file
    lacks the rewrite but holds the other unit, neither a common ancestor of
    the two commits nor a rewrite on the dropped side's history held the
    other unit, and neither unit is text that a rewrite on its own side's
    history replaced (so a revert, a cherry-pick or a superseded step is no
    rewrite). The record names the kept unit as the survivor of an implicit
    `deduplicated` disposition; the unit stays protected, and `run_coverage`
    judges the record against the working tree. The first record of a unit
    wins, `hand_over` marks it when a later change drops the kept unit, and
    `unresolve` drops it when a later commit holds the unit again.
    """
    parents = merge["parents"]
    masks_of = [masks.get(parent, 0) for parent in parents]
    for chain, entries in rewrites.items():
        if len(entries) < 2:
            continue
        path = chain.split("\0", 1)[0]

        def replaced(sha: str) -> set[str]:
            return {old for commit, _, old in entries if masks[sha] & own_bit(masks, commit)}

        for sha, unit, _ in entries:
            if unit not in protected or unit in resolved or unit in replaced(sha):
                continue
            mine = own_bit(masks, sha)
            earlier = replaced(sha) | {new for commit, new, _ in entries if masks[sha] & own_bit(masks, commit)}
            for other, kept, _ in entries:
                if other == sha or kept in earlier or kept in replaced(other):
                    continue
                theirs = own_bit(masks, other)
                holders = [parents[i] for i, mask in enumerate(masks_of) if mask & mine and not mask & theirs]
                keepers = [parents[i] for i, mask in enumerate(masks_of) if mask & theirs and not mask & mine]
                if not any(holds(ledger, holder, path, unit) for holder in holders):
                    continue
                if not any(holds(ledger, keeper, path, kept) for keeper in keepers):
                    continue
                if holds(ledger, merge["sha"], path, unit) or not holds(ledger, merge["sha"], path, kept):
                    continue
                bases = ledger.git.merge_bases(sha, other)
                if not bases:
                    continue  # the sides share no ancestor, so nothing shows the rewrites were concurrent: report the loss
                if any(holds(ledger, base, path, kept) for base in bases):
                    continue
                resolved[unit] = {"unit": unit, "kind": "deduplicated", "survivor": kept, "merge": merge["sha"], "keptBy": other, "chain": chain}
                break


def unresolve(ledger: Ledger, commit: dict, masks: dict[str, int], resolved: dict) -> None:
    """Drop each resolution whose unit a commit that descends from its merge holds again in its file, or newly holds in another Markdown file it changes.

    The merge's file lacks the unit, and so does the file of each later commit
    that kept the resolution, so a commit with one parent that leaves the file
    alone is not read.
    """
    sha = commit["sha"]
    parent = commit["parents"][0] if len(commit["parents"]) == 1 else None
    changed = [path for path in commit["paths"] if path.endswith(".md")] if parent else []
    for unit, record in list(resolved.items()):
        if sha != record["merge"] and masks[sha] & own_bit(masks, record["merge"]):
            home = record["chain"].split("\0", 1)[0]
            if (parent is None or home in commit["paths"]) and holds(ledger, sha, home, unit) or any(
                holds(ledger, sha, path, unit) and not holds(ledger, parent, path, unit) for path in changed if path != home
            ):
                del resolved[unit]


def resolution_survivors(record: dict, rewrites: dict[str, list[list[str]]], masks: dict[str, int]) -> list[str]:
    """The kept unit of a resolution, then the rewrites of it along its chain by commits that descend from the one that kept it."""
    kept_by = own_bit(masks, record["keptBy"])
    later = [new for commit, new, _ in rewrites.get(record["chain"], []) if commit != record["keptBy"] and masks[commit] & kept_by]
    return [record["survivor"], *later]


def hands_over(record: dict, unit: str, protected: dict, rewrites: dict[str, list[list[str]]], masks: dict[str, int], before: dict, after: dict) -> bool:
    """Whether a change drops a survivor of a resolution that reached, before it, every combination the dropped unit needs."""
    if unit not in protected:
        return False
    needed = required_mask(protected[unit]["levels"])
    return any(
        survivor in before["reach"] and survivor not in after["reach"] and not needed & ~level_of(reach_of(before, survivor), 0)
        for survivor in resolution_survivors(record, rewrites, masks)
    )


def hand_over(resolved: dict, rewrites: dict[str, list[list[str]]], masks: dict[str, int], protected: dict, commit: str, before: dict, after: dict) -> None:
    """Mark each resolution whose kept unit an upstream change that descends from its merge drops.

    As `follow_survivors` releases the part of a recorded disposition that a
    dropped survivor held, a change that drops a survivor reaching everything
    the dropped unit needs ends the need for it, so the dropped unit's loss
    stays excused; `unresolve` still ends the record when the unit comes back.
    """
    for unit, record in resolved.items():
        if "handedOver" in record or not masks[commit] & own_bit(masks, record["merge"]):
            continue
        if hands_over(record, unit, protected, rewrites, masks, before, after):
            record["handedOver"] = commit


def history_paths(git: Git, shas: list[str]) -> dict[str, list[str]]:
    """Read non-merge commit paths in bounded batches instead of spawning Git per commit.

    Raw diff records distinguish a commit header from a path even when the
    path is itself a commit SHA. --always retains empty commits and
    --no-renames gives exactly one path per raw record.
    """
    changed: dict[str, list[str]] = {}
    for start in range(0, len(shas), 256):
        batch = shas[start : start + 256]
        output = git.run(
            "diff-tree", "--stdin", "--always", "--raw", "-r", "-z",
            "--no-renames", "--root", "--format=%H",
            input_data="\n".join(batch) + "\n",
        )
        records = iter(nul_records(output))
        parsed: dict[str, list[str]] = {}
        paths = None
        for record in records:
            if record.removeprefix("\n").startswith(":"):
                path = next(records, None)
                if paths is None or not path:
                    raise LedgerError("incomplete git diff-tree path record")
                paths.append(path)
            else:
                if record in parsed:
                    raise LedgerError("duplicate git diff-tree commit header")
                paths = parsed[record] = []
        if list(parsed) != batch:
            raise LedgerError("git diff-tree did not return the requested commits in order")
        changed.update(parsed)
    return changed


def history(git: Git, base: str) -> tuple[list[dict], str]:
    """The commits of `base..HEAD`, oldest first, and HEAD.

    Each commit carries its parents, its migration trailer flag, and, for a
    non-merge commit, the paths it changes. `first_parent_order` sorts them, so
    HEAD, the only tip of the range, comes last; an empty range means HEAD is `base`.
    """
    # A free-form message can hold any byte except NUL, so each field is read by its own NUL-separated call, never delimited inside the message.
    selection = ("log", "--no-show-signature", "-z", "--reverse", "--topo-order", f"{base}..HEAD")
    headers = nul_records(git.run(*selection, "--format=%H %P"))
    messages = nul_records(git.run(*selection, "--format=%B"))
    identities_list = [header.split() for header in headers]
    changed = history_paths(git, [identities[0] for identities in identities_list if len(identities) <= 2])
    commits = []
    for identities, body in zip(identities_list, messages, strict=True):
        commits.append({
            "sha": identities[0],
            "parents": identities[1:],
            "migration": MIGRATION_TRAILER.search(body) is not None,
            "paths": changed.get(identities[0], []),
        })
    return first_parent_order(commits), commits[-1]["sha"] if commits else base


def first_parent_order(commits: list[dict]) -> list[dict]:
    """Sort a range whose last commit is its only tip: the history of a commit's first parent, then of its other parents, then the commit.

    Parents still come before their children, and the history of a commit starts
    with the whole history of its first parent. A merge into main or a pull
    request on it thus extends the list of main, where `git log --topo-order`
    can place the merged commits before older ones.
    """
    by_sha = {commit["sha"]: commit for commit in commits}
    ordered: dict[str, dict] = {}
    pending = [commits[-1]["sha"]] if commits else []
    while pending:
        sha = pending[-1]
        waiting = [parent for parent in by_sha[sha]["parents"] if parent in by_sha and parent not in ordered]
        if waiting:
            pending.append(waiting[0])
            continue
        ordered.setdefault(sha, by_sha[sha])
        pending.pop()
    return list(ordered.values())


def shared_positions(commits: list[dict]) -> set[int]:
    """How many commits precede and include each commit whose history later runs are likely to extend.

    These are the parents of HEAD when it is a merge: the base and the head of a
    pull request, whose checked merge commit is temporary. Otherwise it is the
    nearest merge on HEAD's first-parent line, the commit of main that a branch
    started from when main advances by merges.
    """
    position = {commit["sha"]: count for count, commit in enumerate(commits, 1)}
    commit = commits[-1] if commits else None
    if commit is None:
        return set()
    if len(commit["parents"]) > 1:
        return {position[parent] for parent in commit["parents"] if parent in position}
    while commit is not None and len(commit["parents"]) == 1:
        parent = commit["parents"][0]
        commit = commits[position[parent] - 1] if parent in position else None
    return {position[commit["sha"]]} if commit is not None and commit["parents"] else set()


def baseline_anchor(git: Git, path: str) -> tuple[str, list[str]]:
    """Return the commit that first added the baseline, and an error for each later delete or add.

    Every non-merge commit of HEAD's history that adds or deletes the path counts,
    so deleting the baseline and adding a regenerated one never moves the anchor.
    """
    output = git.run(
        "log", "--no-show-signature", "-z", "--root", "--reverse", "--topo-order", "--full-history", "--no-renames",
        "--diff-filter=AD", "--format=%x1e%H", "--name-status", "--", path,
    )
    events = []
    # With -z, a record is the SHA ended by NUL, a newline, then each status and its path, every field ended by NUL.
    for record in filter(None, output.split("\x1e")):
        sha, _, names = record.partition("\0")
        fields = names.removeprefix("\n").split("\0")
        for status, name in zip(fields[0::2], fields[1::2]):
            if name == path and status in ("A", "D"):
                events.append((status, sha.strip()))
    if not events or events[0][0] != "A":
        raise LedgerError(f"{path} is not in the history of HEAD; run `baseline` and commit it")
    anchor = events[0][1]
    errors = [
        f"{path} was {'deleted' if status == 'D' else 'added again'} by commit {sha[:12]} after commit {anchor[:12]} added it"
        for status, sha in events[1:]
    ]
    return anchor, errors


def regeneration_error(path: str, commit: str, committed: bytes, regenerated: str) -> str:
    """Explain why the anchor's tree does not regenerate the baseline: an edit, or code that resolves it differently.

    Different files or units come from a hand edit or from code that segments
    or normalizes the tree differently; when only the reach digests differ,
    the code resolves the same units differently.
    """

    def without_reach(document: dict) -> dict:
        files = [{key: value for key, value in item.items() if key != "reach"} for item in document["files"]]
        return {key: value for key, value in document.items() if key != "combinations"} | {"files": files}

    try:
        old, new = json.loads(committed), json.loads(regenerated)
        same_units = without_reach(old) == without_reach(new)
    except (ValueError, TypeError, KeyError, AttributeError):
        same_units = False
    if not same_units:
        return (
            f"{path} is not the baseline that commit {commit[:12]} regenerates: its files or units differ, either from a hand edit "
            "or from running code that segments or normalizes that tree differently; never edit it by hand, and no later change "
            "may alter how that tree resolves"
        )
    changed = ["the combinations"] if old.get("combinations") != new.get("combinations") else []
    changed += [f"the reach of {item['path']}" for item, fresh in zip(old["files"], new["files"]) if item.get("reach") != fresh.get("reach")]
    shown = ", ".join(changed[:3]) + (f", and {len(changed) - 3} more" if len(changed) > 3 else "")
    return (
        f"the running code resolves the tree of commit {commit[:12]} differently from the code that froze {path} ({shown}); "
        "no later change may alter how that tree resolves"
    )


def code_files(entry: Path) -> list[Path]:
    """`entry` and the files of its directory that it imports, directly or through one another, sorted."""
    found: set[Path] = set()
    pending = [entry]
    while pending:
        file = pending.pop()
        if file in found:
            continue
        found.add(file)
        for node in ast.walk(ast.parse(file.read_bytes())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            modules = [entry.parent / f"{name.split('.')[0]}.py" for name in names]
            pending += [module for module in modules if module.is_file()]
    return sorted(found)


class ReplayCache:
    """Replay checkpoints under `agent-context-checks/coverage-cache/` in the Git common directory, never versioned.

    A checkpoint holds the replay state after the commits of `anchor..HEAD`,
    merges included, since a merge can resolve a rewrite. Its name chains the
    SHA-256 of the cache schema, the Python version, the files of the running
    code (`code_files`), the alias registry, the baseline path and anchor, then
    each commit in turn, so a run restores the longest
    prefix of its own replay that an earlier run saved, and any change to the
    code or the history replays it again. A checkpoint that cannot be read is
    ignored; saving one that cannot be written is skipped. A replay longer than
    `SAVE_SECONDS` saves its progress at that interval, each checkpoint
    replacing its previous one, so a killed run is continued, not repeated.
    The checkpoints of `shared_positions` are kept beside the last one.
    """

    SCHEMA = 2
    KEEP = 20
    SAVE_SECONDS = 60
    FIELDS = ("protected", "expected", "errors", "replayed", "migrations", "rewrites", "roots", "resolved", "combinations", "sources", "texts")

    def __init__(self, git: Git, baseline_path: str, anchor: str):
        common = git.run("rev-parse", "--path-format=absolute", "--git-common-dir").strip()
        self.directory = Path(common) / "agent-context-checks" / "coverage-cache"
        digest = hashlib.sha256(f"{self.SCHEMA}\0{sys.version}\0{baseline_path}\0{anchor}\0".encode("utf-8"))
        for file in code_files(Path(__file__).resolve()):
            digest.update(file.name.encode("utf-8") + b"\0" + hashlib.sha256(file.read_bytes()).digest())
        aliases = REGISTRY_PATH.read_bytes() if REGISTRY_PATH.is_file() else b""
        digest.update(ALIASES_PATH.encode("utf-8") + b"\0" + hashlib.sha256(aliases).digest())
        self.seed = digest.digest()
        self.progress: Path | None = None  # the last checkpoint, when this run created it

    def names(self, commits: list[str]) -> list[str]:
        """The checkpoint name after each prefix of `commits`, the empty prefix first."""
        digest, names = self.seed, [self.seed.hex()]
        for sha in commits:
            digest = hashlib.sha256(digest + sha.encode("ascii")).digest()
            names.append(digest.hex())
        return names

    def load(self, names: list[str]) -> tuple[int, dict | None]:
        """The longest saved prefix, as its length and state, or `(0, None)`."""
        try:
            present = {path.name for path in self.directory.iterdir()}
        except OSError:
            return 0, None
        for count in range(len(names) - 1, 0, -1):
            path = self.directory / f"{names[count]}.json.gz"
            if path.name not in present:
                continue
            try:
                state = json.loads(gzip.decompress(path.read_bytes()))
            except (OSError, EOFError, ValueError, zlib.error):
                continue
            if isinstance(state, dict) and all(key in state for key in self.FIELDS):
                try:
                    os.utime(path)
                except OSError:
                    pass
                return count, state
        return 0, None

    def save(self, name: str, state: dict) -> None:
        """Write a checkpoint atomically, in place of this run's previous one, and keep the `KEEP` most recently used."""
        data = gzip.compress(json.dumps(state, separators=(",", ":")).encode("utf-8"), 6)
        target = self.directory / f"{name}.json.gz"
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.directory, suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(data)
            created = target == self.progress or not target.exists()
            try:
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
            previous, self.progress = self.progress, target if created else None
            if previous not in (None, target):
                previous.unlink(missing_ok=True)
            saved = sorted(self.directory.glob("*.json.gz"), key=lambda path: path.stat().st_mtime, reverse=True)
            for path in saved[self.KEEP :]:
                path.unlink(missing_ok=True)
        except OSError:
            pass


def coverage(root: Path, migration: bool = False, cache: bool = False, log: Callable[[str], None] | None = None) -> dict:
    """Verify the frozen baseline, replay upstream history, and report every unjustified loss.

    With `cache`, the replay resumes from the longest checkpoint of `ReplayCache` and saves new ones.
    `log` receives how many commits the replay has to read.
    """
    budget = load_ledger_budget(root)
    config = coverage_config(budget)
    ledger = Ledger(root)
    try:
        return run_coverage(root, ledger, config, migration, cache, log)
    finally:
        ledger.close()


def run_coverage(
    root: Path, ledger: Ledger, config: dict, migration: bool, cache: bool = False, log: Callable[[str], None] | None = None
) -> dict:
    git, baseline_path = ledger.git, config["baseline"]
    added, errors = baseline_anchor(git, baseline_path)
    commits, head = history(git, added)
    changed = [commit["sha"] for commit in commits if baseline_path in commit["paths"]]
    if changed and not errors:
        errors.append(f"{baseline_path} changed after commit {added[:12]} added it: {', '.join(sha[:12] for sha in changed)}")
    base_tree = CommitTree(git, added)
    committed = base_tree.read(baseline_path)
    working = root / baseline_path
    if not working.is_file() or resolver.canonical_bytes(working.read_bytes()) != committed:
        errors.append(f"{baseline_path} in the working tree differs from the copy commit {added[:12]} added")
    try:
        base_budget = parse_budget(ledger.json_file(base_tree, BUDGET_PATH))
    except BudgetError as error:
        raise LedgerError(f"{base_tree.name}: {error}") from error
    checkpoints = ReplayCache(git, baseline_path, added) if cache else None
    names = checkpoints.names([commit["sha"] for commit in commits]) if checkpoints else []
    restored, state = checkpoints.load(names) if checkpoints else (0, None)
    if log is not None:
        log(f"replaying {len(commits) - restored} of {len(commits)} commits since {added[:12]}")
    if state is not None:
        for combination in state["combinations"]:
            ledger.universe.bit(combination)
        ledger.sources.update(state["sources"])
        for unit, text in state["texts"].items():
            ledger.texts.setdefault(unit, text)
    base_model = ledger.commit_model(added, base_budget["modeSets"])
    regenerated = baseline_document(ledger, base_tree, base_model, coverage_config(base_budget)["guardUnits"])
    if regenerated.encode("utf-8") != committed:
        errors.append(regeneration_error(baseline_path, added, committed, regenerated))
    if errors:
        return {"baselineCommit": added, "unitCount": 0, "combinationCount": 0, "dispositionCount": 0, "errors": errors, "warnings": [], "details": []}
    baseline = json.loads(committed)
    guards = [guard["hash"] for guard in baseline["guardUnits"]]
    if state is not None:
        protected, expected, errors = state["protected"], state["expected"], state["errors"]
        replayed, migrations = state["replayed"], state["migrations"]
        rewrites, roots, resolved = state["rewrites"], state["roots"], state["resolved"]
    else:
        protected = {
            unit: {"levels": list(record[0]), "path": record[1], "line": record[2]}
            for unit, record in base_model["reach"].items()
            if record[0]
        }
        expected = base_model["universe"]
        replayed = migrations = 0
        rewrites, roots, resolved = {}, {}, {}

    def save_replay(count: int) -> None:
        checkpoints.save(names[count], {
            "protected": protected,
            "expected": expected,
            "errors": errors,
            "replayed": replayed,
            "migrations": migrations,
            "rewrites": rewrites,
            "roots": roots,
            "resolved": resolved,
            "combinations": ledger.universe.combinations,
            "sources": ledger.sources,
            "texts": ledger.texts,
        })

    masks = ancestry(commits)
    shared = shared_positions(commits) if checkpoints else set()
    saved_at = time.monotonic()
    for position, commit in enumerate(commits[restored:], restored):
        if checkpoints and position > restored and (position in shared or time.monotonic() - saved_at >= checkpoints.SAVE_SECONDS):
            save_replay(position)
            if position in shared:
                checkpoints.progress = None  # the next checkpoint does not replace this one
            saved_at = time.monotonic()
        if resolved:
            unresolve(ledger, commit, masks, resolved)
        if len(commit["parents"]) > 1:
            resolve_merged_rewrites(ledger, commit, rewrites, masks, protected, resolved)
            continue
        if not commit["parents"]:
            continue  # a root commit of an unrelated history holds no change to replay, as before merge-aware replay
        parent = commit["parents"][0]
        if commit["migration"]:
            migrations += 1
            if any(engine_path(path) or path == BUDGET_PATH for path in commit["paths"]):
                errors += migration_errors(
                    f"migration commit {commit['sha'][:12]}", commit["paths"], CommitTree(git, parent), CommitTree(git, commit["sha"])
                )
            continue
        if all(path.startswith("logs/") for path in commit["paths"]):
            if parent in ledger.sources:
                ledger.alias(commit["sha"], parent)
            continue
        before = ledger.commit_model(parent, base_budget["modeSets"])
        if not touches_model(before, commit["paths"]):
            ledger.alias(commit["sha"], parent)
            continue
        replayed += 1
        after = ledger.commit_model(commit["sha"], base_budget["modeSets"])
        for path, old, new in rewrite_pairs(ledger, parent, commit, before, after):
            chain = roots.get(f"{path}\0{old}", f"{path}\0{old}")
            roots[f"{path}\0{new}"] = chain
            rewrites.setdefault(chain, []).append([commit["sha"], new, old])
        if resolved:
            hand_over(resolved, rewrites, masks, protected, commit["sha"], before, after)
        follow_survivors(protected, ledger.recorded_dispositions(parent), before, after)
        expected = apply_upstream(protected, expected, before, after)
    if checkpoints and restored < len(commits):
        save_replay(len(commits))
    working_tree = WorkingTree(git)
    working_model = ledger.model(working_tree, base_budget["modeSets"])
    if migration:
        head_tree = CommitTree(git, head)
        errors += migration_errors("the uncommitted migration", changed_paths(head_tree, working_tree), head_tree, working_tree)
    else:
        head_model = ledger.commit_model(head, base_budget["modeSets"])
        follow_survivors(protected, ledger.recorded_dispositions(head), head_model, working_model)
        expected = apply_upstream(protected, expected, head_model, working_model)
        resolved = {unit: dict(record) for unit, record in resolved.items()}
        for unit, record in resolved.items():
            if "handedOver" not in record and hands_over(record, unit, protected, rewrites, masks, head_model, working_model):
                record["handedOver"] = "the working tree"
    unresolved = expected & ~working_model["universe"]
    if unresolved:
        errors.append(
            f"the working tree no longer resolves {bin(unresolved).count('1')} expected combinations, "
            f"e.g. {describe_combinations(ledger.universe, unresolved)}; only an upstream change may remove one"
        )

    dispositions = load_dispositions(root, config["dispositions"])
    by_unit: dict[str, dict] = {}
    warnings: list[str] = []
    for position, disposition in enumerate(dispositions):
        shape = disposition_shape_errors(position, disposition)
        errors += shape
        if shape:
            continue
        if disposition["unit"] in by_unit:
            errors.append(f"disposition {position} repeats unit {disposition['unit']}")
            continue
        by_unit[disposition["unit"]] = disposition

    details, used = [], set()
    live = expected | working_model["universe"]
    required = {}
    for unit, record in protected.items():
        levels = trimmed([level & live for level in record["levels"]])
        if levels:
            required[unit] = record | {"levels": levels}
    for unit in sorted(required, key=lambda key: (required[key]["path"], required[key]["line"], key)):
        record = required[unit]
        reach = reach_of(working_model, unit)
        lost = 0
        for position, needed in enumerate(record["levels"]):
            lost |= needed & ~level_of(reach, position)
        if not lost:
            continue
        where = f"{record['path']}:{record['line']} unit {unit}"
        disposition = by_unit.get(unit)
        resolution = resolved.get(unit) if disposition is None else None
        survivor = None
        if resolution is not None and "handedOver" in resolution:
            changed = resolution["handedOver"]
            survivor = changed if changed == "the working tree" else f"commit {changed[:12]}"
        elif resolution is not None:
            survivor = next((
                candidate for candidate in resolution_survivors(resolution, rewrites, masks)
                if judge({"kind": "deduplicated", "survivor": candidate}, unit, record, lost, working_model, ledger, config, guards, required) is None
            ), None)
        if survivor is not None:
            if "handedOver" in resolution:
                now = f", which {survivor} later changed"
            else:
                now = f", now {survivor}" if survivor != resolution["survivor"] else ""
            warnings.append(
                f"{where} was dropped by merge {resolution['merge'][:12]}, which kept {resolution['survivor']}, "
                f"a concurrent rewrite of the same unit{now}; review that the resolution lost no rule"
            )
            continue
        if disposition is None:
            verb = "is lost" if not lost & level_of(reach, 0) else "loses a copy"
            errors.append(
                f"{where} {verb} in {bin(lost).count('1')} of {bin(required_mask(record['levels'])).count('1')} combinations "
                f"it needs, e.g. {describe_combinations(ledger.universe, lost)}: {ledger.texts.get(unit, '')[:120]}"
            )
            continue
        used.add(unit)
        reason = judge(disposition, unit, record, lost, working_model, ledger, config, guards, required)
        if reason is not None:
            errors.append(f"{where}: the {disposition['kind']} disposition does not hold: {reason}")
        details.append({
            "disposition": disposition,
            "path": record["path"],
            "line": record["line"],
            "text": ledger.texts.get(unit, ""),
            "survivors": [[survivor, ledger.texts.get(survivor, "")] for survivor in survivors_of(disposition)] if disposition["kind"] == "deduplicated" else [],
            "lost": bin(lost).count("1"),
            "needed": bin(required_mask(record["levels"])).count("1"),
            "valid": reason is None,
        })
    warnings += [f"disposition for unit {unit} covers no current loss" for unit in sorted(set(by_unit) - used)]
    return {
        "baselineCommit": added,
        "unitCount": len(required),
        "combinationCount": bin(working_model["universe"]).count("1"),
        "dispositionCount": len(by_unit),
        "replayedCommits": replayed,
        "migrationCommits": migrations,
        "errors": errors,
        "warnings": warnings,
        "details": details,
    }


def slug(text: str) -> str:
    """The GitHub anchor of a heading text, before duplicate numbering."""
    text = CODE_SPAN.sub(lambda match: match[0].strip("`"), text)
    text = LINK.sub(lambda match: match[1], text)
    text = text.strip().lower()
    text = "".join(ch for ch in text if ch.isalnum() or ch in " -_" or unicodedata.category(ch).startswith("M"))
    return text.replace(" ", "-")


def heading_anchors(data: str) -> set[str]:
    anchors, seen, opened = set(), {}, None
    for line in data.split("\n"):
        before, opened = opened, fence_after(line, opened)
        if before or opened:
            continue
        match = HEADING.match(line)
        if match and match[2]:
            base = slug(match[2])
            count = seen.get(base, 0)
            seen[base] = count + 1
            anchors.add(base if count == 0 else f"{base}-{count}")
    anchors.update(ANCHOR_TAG.findall(data))
    return anchors


def link_findings(root: Path) -> dict:
    """Check every relative link and anchor of the Markdown files outside `logs/`."""
    git = Git(root)
    output = git.run("ls-files", "--cached", "--others", "--exclude-standard", "-z")
    files = {path for path in output.split("\0") if path and (root / path).is_file()}
    directories = {".", *(posixpath.dirname(path) for path in files)}
    for directory in list(directories):
        while directory:
            directory = posixpath.dirname(directory)
            directories.add(directory)
    markdown = sorted(path for path in files if path.endswith(".md") and not path.startswith("logs/"))
    texts: dict[str, str] = {}
    anchors: dict[str, set[str]] = {}

    def text_of(path: str) -> str:
        if path not in texts:
            texts[path] = resolver.canonical_bytes((root / path).read_bytes()).decode("utf-8", "replace")
        return texts[path]

    errors, count = [], 0
    for path in markdown:
        opened = None
        for number, line in enumerate(text_of(path).split("\n"), 1):
            before, opened = opened, fence_after(line, opened)
            if before or opened:
                continue
            for match in LINK.finditer(CODE_SPAN.sub("", line)):
                target = match[2]
                if SCHEME.match(target) or target.startswith(("<", "/")):
                    continue
                count += 1
                resolved, _, anchor = rewrite_target(path, target).partition("#")
                if resolved.startswith("../") or resolved == "..":
                    errors.append(f"{path}:{number} link {target} leaves the repository")
                elif resolved not in files and resolved not in directories:
                    errors.append(f"{path}:{number} link {target} names no file or directory")
                elif anchor and resolved.endswith(".md") and resolved in files:
                    if resolved not in anchors:
                        anchors[resolved] = heading_anchors(text_of(resolved))
                    if anchor not in anchors[resolved]:
                        errors.append(f"{path}:{number} link {target} names no heading of {resolved}")
    return {"fileCount": len(markdown), "linkCount": count, "errors": errors}


def relative_to_report(text: str, location: str) -> str:
    """Rewrite the repository-root link targets of normalized unit text so they resolve from the report."""
    def target(match: re.Match) -> str:
        link = match[2]
        if SCHEME.match(link) or link.startswith(("<", "/", "#")):
            return match[0]
        relative, separator, anchor = link.partition("#")
        moved = posixpath.relpath(relative, posixpath.dirname(location) or ".")
        return f"[{match[1]}]({moved}{separator}{anchor}{match[3]})"

    return LINK.sub(target, text)


def render_report(report: dict, location: str = DEFAULT_REPORT) -> str:
    lines = [
        "# Instruction coverage report",
        "",
        "Generated by `python scripts/instruction_rule_ledger.py report`. Each entry is a protected",
        "unit that no longer reaches every combination it needs and the disposition that justifies it.",
        "",
    ]
    if not report["details"]:
        lines += ["No disposition covers a current loss.", ""]
    for detail in report["details"]:
        disposition = detail["disposition"]
        lines += [
            f"## `{disposition['unit']}` — {disposition['kind']}{'' if detail['valid'] else ' (does not hold)'}",
            "",
            f"- Baseline location: `{detail['path']}` line {detail['line']}",
            f"- Lost in {detail['lost']} of {detail['needed']} combinations",
            f"- Justification: {disposition['justification']}",
        ]
        for field in ("projects", "modes", "runtimeProfiles"):
            if field in disposition:
                lines.append(f"- {field}: {', '.join(disposition[field])}")
        if disposition["kind"] == "removed":
            approval = disposition["userApproval"]
            lines.append(f"- User approval ({approval['date']}): {approval['quote']}")
        lines += ["", "Unit text:", "", f"> {relative_to_report(detail['text'], location)}", ""]
        for survivor, text in detail["survivors"]:
            lines += [f"Survivor `{survivor}`:", "", f"> {relative_to_report(text, location)}", ""]
    return "\n".join(lines)


def locate_survivor(root: Path, cache: dict, reference: object, where: str, errors: list[str]) -> str | None:
    """Return the hash of the one working-tree unit of `path` whose normalized text starts with `startsWith`."""
    if (
        not isinstance(reference, dict)
        or not isinstance(reference.get("path"), str)
        or not isinstance(reference.get("startsWith"), str)
        or not reference["startsWith"].strip()
    ):
        errors.append(f"{where} must name a path and a non-empty startsWith")
        return None
    path = reference["path"]
    if path not in cache:
        file = root / path
        cache[path] = segment(path, file.read_bytes()) if file.is_file() else None
    if cache[path] is None:
        errors.append(f"{where}: {path} is not a file")
        return None
    prefix = " ".join(reference["startsWith"].split())
    matches = [item for item in cache[path] if item["text"].startswith(prefix)]
    if len(matches) != 1:
        errors.append(f"{where}: {len(matches)} units of {path} start with {prefix!r}; name exactly one")
        return None
    return unit_hash(matches[0]["text"])


def set_survivors(disposition: dict, survivors: list[str], justification: str) -> None:
    """Rewrite a `deduplicated` disposition with its survivors in the form the check reads."""
    for key in ("survivor", "survivors", "justification"):
        disposition.pop(key, None)
    if len(survivors) == 1:
        disposition["survivor"] = survivors[0]
    else:
        disposition["survivors"] = survivors
    disposition["justification"] = justification


def dispose(root: Path, spec_path: Path) -> dict:
    """Add `deduplicated` dispositions and repoint survivors from a spec; write nothing unless every entry holds."""
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise LedgerError(f"cannot read the spec {spec_path}: {error}") from error
    if not isinstance(spec, dict) or set(spec) - {"add", "repoint"} or any(not isinstance(spec.get(key, []), list) for key in ("add", "repoint")):
        raise LedgerError(f"the spec {spec_path} must be an object with optional add and repoint lists")
    document = load_disposition_document(root, DEFAULT_DISPOSITIONS)
    dispositions = document["dispositions"]
    count = len(dispositions)
    by_unit = {item["unit"]: item for item in dispositions if isinstance(item, dict) and isinstance(item.get("unit"), str)}
    cache: dict = {}
    errors: list[str] = []
    repointed, added = [], []
    for position, entry in enumerate(spec.get("repoint", [])):
        where = f"repoint {position}"
        if not isinstance(entry, dict) or not isinstance(entry.get("replace"), list) or not entry["replace"] or not isinstance(entry.get("note"), str) or not entry["note"].strip():
            errors.append(f"{where} needs a unit, a non-empty replace list, and a note")
            continue
        if not isinstance(entry.get("unit"), str) or re.fullmatch(r"[0-9a-f]{16}", entry["unit"]) is None:
            errors.append(f"{where} unit must be a 16-digit unit hash")
            continue
        disposition = by_unit.get(entry["unit"])
        if disposition is None or disposition.get("kind") != "deduplicated" or disposition_shape_errors(position, disposition):
            errors.append(f"{where}: unit {entry.get('unit')} has no valid deduplicated disposition")
            continue
        survivors = list(survivors_of(disposition))
        for step, change in enumerate(entry["replace"]):
            if not isinstance(change, dict) or change.get("from") not in survivors:
                errors.append(f"{where} replace {step}: from must name a current survivor of unit {entry['unit']}")
                continue
            targets = change["to"] if isinstance(change.get("to"), list) else [change.get("to")]
            if not targets:
                errors.append(f"{where} replace {step} to must name a survivor")
                continue
            found = [locate_survivor(root, cache, target, f"{where} replace {step} to", errors) for target in targets]
            if None not in found:
                index = survivors.index(change["from"])
                survivors[index:index + 1] = found
                repointed.append({"unit": entry["unit"], "from": change["from"], "to": found})
        if len(set(survivors)) != len(survivors):
            errors.append(f"{where}: the survivors of unit {entry['unit']} repeat after repointing")
            continue
        set_survivors(disposition, survivors, f"{disposition['justification']} {entry['note'].strip()}")
    for position, entry in enumerate(spec.get("add", [])):
        where = f"add {position}"
        if not isinstance(entry, dict) or not isinstance(entry.get("survivors"), list) or not entry["survivors"] or not isinstance(entry.get("justification"), str) or not entry["justification"].strip():
            errors.append(f"{where} needs a unit, a non-empty survivors list, and a justification")
            continue
        unit = entry.get("unit")
        if not isinstance(unit, str) or re.fullmatch(r"[0-9a-f]{16}", unit) is None:
            errors.append(f"{where} unit must be a 16-digit unit hash")
            continue
        if unit in by_unit:
            errors.append(f"{where}: unit {unit} already has a disposition; repoint it instead")
            continue
        survivors = [locate_survivor(root, cache, reference, f"{where} survivor {step}", errors) for step, reference in enumerate(entry["survivors"])]
        if None in survivors:
            continue
        if len(set(survivors)) != len(survivors):
            errors.append(f"{where}: two survivors of unit {unit} name the same unit")
            continue
        disposition = {"unit": unit, "kind": "deduplicated"}
        set_survivors(disposition, survivors, entry["justification"].strip())
        dispositions.append(disposition)
        by_unit[unit] = disposition
        added.append({"unit": unit, "survivors": survivors})
    if not errors:
        target = root / DEFAULT_DISPOSITIONS
        temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    return {
        "path": DEFAULT_DISPOSITIONS,
        "written": not errors,
        "repointed": repointed,
        "added": added,
        "dispositionCount": count if errors else len(dispositions),
        "errors": errors,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository-root", default=".", help="Agent Context checkout")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("baseline", help="Write the frozen baseline from the working tree")
    check = commands.add_parser("check", help="Prove that no protected unit is lost")
    check.add_argument("--migration", action="store_true", help="Verify uncommitted edits as a migration")
    commands.add_parser("links", help="Check relative links and heading anchors")
    report = commands.add_parser("report", help="Write the disposition review packet")
    report.add_argument("--output", default=DEFAULT_REPORT)
    report.add_argument("--migration", action="store_true", help="Include uncommitted edits as a migration")
    dispose_command = commands.add_parser("dispose", help="Add deduplicated dispositions and repoint survivors from a spec")
    dispose_command.add_argument("--spec", required=True, help="JSON spec of the add and repoint entries")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.repository_root)
    try:
        if args.command == "baseline":
            print(json.dumps(write_baseline(root), indent=2))
            return 0
        if args.command == "links":
            result = link_findings(root)
        elif args.command == "dispose":
            result = dispose(root, Path(args.spec))
        else:
            result = coverage(root, args.migration)
            if args.command == "report":
                output = root / args.output
                output.parent.mkdir(parents=True, exist_ok=True)
                location = Path(os.path.relpath(output, root)).as_posix()
                output.write_text(render_report(result, location), encoding="utf-8", newline="\n")
            result = {key: value for key, value in result.items() if key != "details"}
    except (LedgerError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
