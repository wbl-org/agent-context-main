#!/usr/bin/env python3
"""Synchronize scoped plans/logs and publish explicit paths without losing concurrent writes.

Governance stays in the source checkout. Each sync creates a separate editable
snapshot with a receipt; publication compares selected paths with that receipt's
immutable base, rebuilds on the current remote tree, and never force-pushes.
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath

from repository_identity import LOGS_ROOT_VARIABLE, REPOSITORY_PATTERN, evidence_directory_name, same_repository
from scan_sensitive_content import decode_views, scan_lines, view_lines
from validate_commit_message import message_errors
from script_helpers import network_git_environment, run_bounded

CHECKOUT = Path(__file__).resolve().parents[1]
CONFIG = Path(".agents/evidence-store.json")
SHA = re.compile(r"[0-9a-f]{40}")
TRACKING_REF = "refs/remotes/evidence/main"
WINDOWS_PATH_LIMIT = 260
NETWORK_GIT_COMMANDS = ("fetch", "push", "ls-remote")
SUBAGENT_CLOSEOUT_SCOPE = "logs/Research/correction-miner"
SUBAGENT_CLOSEOUT_LOCK = f"{SUBAGENT_CLOSEOUT_SCOPE}/closeout-263.json"


class EvidenceError(RuntimeError):
    pass


PULL_REQUEST_TARGET = re.compile(r"pr-[1-9][0-9]*")


TARGET_SECTIONS = ("plans", "runs", "metrics")
PLAN_NAMES = frozenset({"implementation-plan.md", "review-plan.md", "delivery-plan.md"})
OUTSIDE_LAYOUT = "outside the pr-<number>, tasks/<jira-key>, or branches/<encoded-branch> target layout"


def _development_target(path: PurePosixPath) -> tuple[str | None, tuple[str, ...]]:
    """Why a `logs/Development` path breaks the target layout (or None), and its parts inside the target."""
    from urllib.parse import quote, unquote

    from branch_name import JIRA_KEY_PATTERN

    parts = path.parts
    owner = parts[2] if len(parts) > 2 else ""
    repository = owner.replace("__", "/", 1)
    if "__" not in owner or not REPOSITORY_PATTERN.fullmatch(repository):
        return "not under logs/Development/<owner>__<repository>", ()
    if evidence_directory_name(repository) != owner:
        return f"the evidence directory of {repository} is {evidence_directory_name(repository)}, not {owner}", ()
    if len(parts) > 4 and PULL_REQUEST_TARGET.fullmatch(parts[3]):
        inside = parts[4:]
    elif len(parts) > 5 and parts[3] == "tasks" and JIRA_KEY_PATTERN.fullmatch(parts[4]):
        inside = parts[5:]
    elif len(parts) > 5 and parts[3] == "branches" and quote(unquote(parts[4]), safe="") == parts[4]:
        inside = parts[5:]
    else:
        return OUTSIDE_LAYOUT, ()
    # A target holds its own files, and its plans/, runs/, and metrics/ directories.
    if len(inside) > 1 and inside[0] not in TARGET_SECTIONS:
        return OUTSIDE_LAYOUT, ()
    return None, inside


def development_layout_error(path: PurePosixPath) -> str | None:
    """Why a `logs/Development` path breaks the layout of `docs/evidence-store.md`, or None.

    It must sit in a target `pr-<number>`, `tasks/<jira-key>`, or `branches/<encoded-branch>` of the evidence
    directory that `.agents/repository-aliases.json` gives its repository. Other paths are not checked.
    """
    return _development_target(path)[0] if path.parts[:2] == ("logs", "Development") else None


def evidence_location(path: PurePosixPath) -> tuple[int, str, str] | None:
    """The index in `path.parts` of the section directory of a plan, run record, or metrics correction, the
    section (`plans`, `runs`, or `metrics`), and the run that owns it.

    A `logs/Development` path in the target layout is read from its position in the target, so a branch or task
    named like a section is no section; any other path, legacy evidence included, by the section names it holds.
    """
    parts = path.parts
    if parts[:2] == ("logs", "Development"):
        error, inside = _development_target(path)
        if error is None:
            if len(inside) > 1 and inside[0] in TARGET_SECTIONS:
                run_id = PurePosixPath(inside[1]).stem if inside[0] == "runs" else inside[1]
                return len(parts) - len(inside), inside[0], run_id
            return None
    if "plans" in parts[:-1]:
        index = parts.index("plans")
        return index, "plans", parts[index + 1]
    if "runs" in parts[:-1]:
        return parts.index("runs"), "runs", path.stem
    if "metrics" in parts[:-1]:
        return parts.index("metrics"), "metrics", path.parent.name
    return None


def evidence_section(path: PurePosixPath) -> tuple[str, str] | None:
    """The section and owning run of `evidence_location`, or None."""
    location = evidence_location(path)
    return location[1:] if location else None


def development_target(path: PurePosixPath) -> str | None:
    """The `pr-<number>`, `tasks/<jira-key>`, or `branches/<encoded-branch>` target directory that holds a
    `logs/Development` path in the target layout, or None for any other path."""
    if path.parts[:2] != ("logs", "Development"):
        return None
    error, inside = _development_target(path)
    return None if error else PurePosixPath(*path.parts[:len(path.parts) - len(inside)]).as_posix()


def outside_target_error(scope: str, selected: list[str], outside: list[str]) -> str:
    """Why `publish` refuses `outside`, the selected paths that the receipt's synchronized `scope` does not hold.

    The receipt only covers its target, whose entries the publication compares against concurrent writers, so the
    refusal names what a new `sync` must cover, and never a directory holding `logs/Development`, which would span
    every Development target, each published from a receipt of its own:
    - a `logs/Development` path outside every target layout gets its layout error instead, and so does a file directly
      in `logs`;
    - every other `logs/Development` path counts by its target, and the other paths by the directory they share, or,
      when that directory would hold `logs/Development`, by their own directories;
    - one directory left is the target to synchronize; several are listed as separate targets.
    A plan or run record is the usual case: `dev_run.py new` synchronizes only the run's plan directory, and
    `dev_run.py publish` or, at the close of a delivery, `delivery_plan.py close` synchronizes the whole target before
    it publishes them.
    """
    development = PurePosixPath("logs/Development")
    paths = [PurePosixPath(path) for path in selected]
    broken = {path: development_layout_error(path) for path in paths
              if path.is_relative_to(development) and development_target(path) is None}
    broken |= {path: "a file directly in logs" for path in paths if path.parent == PurePosixPath("logs")}
    directories = {development_target(path) for path in paths if path.is_relative_to(development)} - {None}
    others = [path for path in paths if not path.is_relative_to(development) and path not in broken]
    shared = PurePosixPath(*os.path.commonprefix([path.parent.parts for path in others]))
    if others and development.is_relative_to(shared):
        directories |= {path.parent.as_posix() for path in others}
    elif others:
        directories.add(shared.as_posix())
    reasons = [f"selected path is outside the synchronized target {scope}: {', '.join(outside)}"]
    if broken:
        reasons.append(", ".join(f"{path.as_posix()} is outside every target layout ({error})"
                                 for path, error in broken.items()))
    if len(directories) == 1:
        reasons.append(f"synchronize a target that holds every {'other ' if broken else ''}selected path with "
                       f"`evidence_store.py sync --target {next(iter(directories))}` and publish from the workspace "
                       "of its new receipt")
    elif directories:
        reasons.append(f"the selected paths belong to different targets ({', '.join(sorted(directories))}); "
                       "synchronize each target with `evidence_store.py sync --target <target>` and publish its paths "
                       "from the workspace of its own receipt")
    message = "; ".join(reasons)
    sections = {section[0] for section in map(evidence_section, map(PurePosixPath, outside)) if section}
    if sections:
        message += ("; a plan, run record, or metrics correction is published by `dev_run.py publish <files>`, which "
                    "moves the files of one run to a new snapshot of the parent of their `plans/`, `runs/`, or "
                    "`metrics/` directory")
    if "runs" in sections:
        message += (", and a task-delivery-controller run record at the close of its delivery by "
                    "`delivery_plan.py close --run-record <file>`")
    return message


def logical_path(value: str) -> str:
    """Require portable literal paths under logs, excluding derived projections."""
    path = PurePosixPath(value)
    if (
        not value or "\\" in value or str(path) != value or path.is_absolute()
        or any(part in {".", ".."} or part.endswith((".", " ")) or any(char in part for char in ':<>"|?*')
               or re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", part.split(".")[0], re.I) for part in path.parts)
        or any(ord(char) < 32 for char in value) or not path.parts or path.parts[0] != "logs"
        or path.name == "state.json"
    ):
        raise EvidenceError(f"invalid evidence path: {value!r} (expected a relative logs/... path)")
    return value


def load_config(root: Path) -> dict | None:
    """Only absent configuration selects legacy co-located storage; malformed input fails closed."""
    path = root / CONFIG
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        raise EvidenceError("invalid evidence-store schema")
    if not isinstance(data.get("repository"), str) or not REPOSITORY_PATTERN.fullmatch(data["repository"]):
        raise EvidenceError("evidence repository must be owner/name")
    if data.get("branch") != "main":
        raise EvidenceError("the canonical evidence branch must be main")
    return data


def blob_id(raw: bytes) -> str:
    """The Git object ID of a file's bytes, compared with tree entries without writing an object."""
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


PUSH_REF_STATUS = re.compile(rb"^!\t[^\t\r\n]*\t(\[[A-Za-z ]{1,40}\](?: \([A-Za-z0-9 ,.'-]{1,80}\))?)\r?$", re.M)


def push_ref_status(output: bytes) -> str | None:
    """Git's own status of a refused ref in `git push --porcelain` output, such as `[remote rejected] (hook declined)`.

    Only a short status without URL characters is returned: the rest of a push's
    output can hold a credential-helper diagnostic, a URL or a private payload.
    """
    match = PUSH_REF_STATUS.search(output)
    return match.group(1).decode("ascii") if match else None


def remember_path(seen: dict[str, str], path: str) -> None:
    """Reject directory/file aliases that collapse on case-insensitive filesystems."""
    parts = PurePosixPath(path).parts
    for end in range(1, len(parts) + 1):
        prefix = "/".join(parts[:end])
        previous = seen.setdefault(prefix.casefold(), prefix)
        if previous != prefix:
            raise EvidenceError(f"case-colliding evidence paths: {previous}, {prefix}")


class CacheLock:
    """An OS lock is automatically released on process exit, including crashes."""

    def __init__(self, path: Path, timeout: float = 15):
        self.path, self.timeout, self.handle = path, timeout, None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+b")
        if self.handle.seek(0, os.SEEK_END) == 0:
            self.handle.write(b"\0")
            self.handle.flush()
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self.handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.monotonic() >= deadline:
                    self.handle.close()
                    raise EvidenceError("evidence cache busy; retry after the active synchronization") from None
                time.sleep(0.05)

    def __exit__(self, *_):
        if self.handle is not None:
            self.handle.close()


def safe_file(root: Path, relative: str) -> Path:
    """Reject symlinks/junctions at every boundary before reading or materializing evidence."""
    candidate = root
    for part in PurePosixPath(logical_path(relative)).parts:
        candidate = candidate / part
        if candidate.is_symlink() or (hasattr(candidate, "is_junction") and candidate.is_junction()):
            raise EvidenceError(f"linked evidence path refused: {relative}")
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise EvidenceError(f"evidence path escapes its workspace: {relative}")
    return candidate


def archive_files(archive: bytes) -> Iterator[tuple[str, tarfile.TarInfo, tarfile.TarFile]]:
    """The regular evidence files of a Git archive, each path checked; any other entry than a file or directory is refused."""
    seen = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as handle:
        for member in handle:
            relative = member.name.rstrip("/")
            logical_path(relative)
            remember_path(seen, relative)
            if member.isdir():
                continue
            if not member.isfile():
                raise EvidenceError(f"non-regular evidence entry: {relative}")
            yield relative, member, handle


def member_bytes(relative: str, member: tarfile.TarInfo, handle: tarfile.TarFile) -> bytes:
    stream = handle.extractfile(member)
    if stream is None:
        raise EvidenceError(f"unreadable archive entry: {relative}")
    return stream.read()


def unpack(archive: bytes, root: Path) -> None:
    """Extract only regular evidence files; Git tar metadata never becomes executable content."""
    for relative, member, handle in archive_files(archive):
        path = safe_file(root, relative)
        content = member_bytes(relative, member, handle)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        except OSError:
            if os.name == "nt" and len(str(path.absolute())) >= WINDOWS_PATH_LIMIT:
                raise EvidenceError(
                    f"{relative} exceeds the Windows path limit in {root}; enable Windows long paths (LongPathsEnabled) and retry"
                ) from None
            raise


class EvidenceStore:
    """A reusable bare object cache plus run-private editable snapshots, never a shared index.

    ``remote`` is injectable for local bare-remote tests. The production CLI
    always derives the HTTPS URL from the committed repository identity.
    """

    def __init__(self, root: Path, config: dict, *, remote: str | None = None):
        self.root = root.resolve()
        self.repository = config["repository"]
        self.branch = config["branch"]
        self.remote = remote or f"https://github.com/{self.repository}.git"
        self.cache = self.root / ".cache/evidence-store"
        self.database = self.cache / "objects.git"
        for path in (self.root / ".cache", self.cache, self.database, self.cache / "workspaces"):
            if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
                raise EvidenceError("linked evidence cache refused")

    def git(self, *args: str, data: bytes | None = None, env: dict | None = None, check: bool = True):
        environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GIT_LITERAL_PATHSPECS": "1"}
        for name in ("GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_DIR", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
            environment.pop(name, None)
        if args and args[0] in NETWORK_GIT_COMMANDS:
            environment = network_git_environment(self.root, environment)
        environment.update(env or {})
        try:
            result = run_bounded(
                ["git", "--git-dir", str(self.database), "-c", "core.autocrlf=false", *args],
                input_data=data, env=environment, binary=True,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise EvidenceError(f"evidence Git {args[0]} unavailable: {type(error).__name__}") from None
        if check and result.returncode:
            # Do not echo a credential-helper diagnostic, URL or private payload.
            raise EvidenceError(f"evidence Git {args[0]} failed (exit {result.returncode}); verify repository access and network")
        return result

    def fetch(self) -> str:
        """Fetch every time: a cache is an optimization, never freshness evidence by itself."""
        if not self.database.exists():
            self.git("init", "--bare", str(self.database))
        self.git("fetch", "--quiet", "--no-tags", "--", self.remote, f"refs/heads/{self.branch}:{TRACKING_REF}")
        return self.git("rev-parse", TRACKING_REF).stdout.decode().strip()

    def entries(self, head: str, scope: str) -> dict[str, tuple[str, str]]:
        output = self.git("ls-tree", "-rz", "--full-tree", head, "--", logical_path(scope)).stdout
        entries = {}
        folded = {}
        for row in output.split(b"\0"):
            if not row:
                continue
            metadata, raw_path = row.split(b"\t", 1)
            mode, kind, blob = metadata.decode().split()
            path = logical_path(raw_path.decode("utf-8"))
            if kind != "blob" or mode != "100644":
                raise EvidenceError(f"unsafe evidence tree entry: {path}")
            remember_path(folded, path)
            entries[path] = (mode, blob)
        return entries

    def route(self, target: str) -> dict:
        target = logical_path(target)
        return {"repository": self.repository, "branch": self.branch, "target": target,
                "url": f"https://github.com/{self.repository}/tree/{self.branch}/{target}"}

    def children(self, scope: str) -> list[str]:
        """Name the entries directly under `scope` at a freshly fetched head, without materializing a snapshot."""
        scope = logical_path(scope)
        with CacheLock(self.cache / "cache.lock"):
            head = self.fetch()
        output = self.git("ls-tree", "-z", "--name-only", "--full-tree", head, "--", scope + "/").stdout
        return sorted(PurePosixPath(name).name for name in output.decode("utf-8").split("\0") if name)

    def read_files(self, target: str, keep: Callable[[str], bool]) -> dict[str, bytes]:
        """The files of `target` at a freshly fetched head whose logical path `keep` accepts, without writing a snapshot."""
        target = logical_path(target)
        with CacheLock(self.cache / "cache.lock"):
            head = self.fetch()
        if not self.entries(head, target):
            return {}
        archive = self.git("archive", "--format=tar", head, "--", target).stdout
        return {relative: member_bytes(relative, member, handle) for relative, member, handle in archive_files(archive) if keep(relative)}

    def sync(self, target: str) -> dict:
        """Materialize only this caller's target, returning a compact receipt instead of history.

        Writing the files takes most of the time, so it happens outside the lock: the archive already holds a fetched
        commit, which never changes.
        """
        target = logical_path(target)
        with CacheLock(self.cache / "cache.lock"):
            head = self.fetch()
            entries = self.entries(head, target)
            workspaces = self.cache / "workspaces"
            workspaces.mkdir(parents=True, exist_ok=True)
            workspace = Path(tempfile.mkdtemp(prefix="snapshot-", dir=workspaces))
            archive = self.git("archive", "--format=tar", head, "--", target).stdout if entries else None
        if archive is not None:
            unpack(archive, workspace)
        if not safe_file(workspace, target).exists():
            safe_file(workspace, target).mkdir(parents=True, exist_ok=True)
        receipt = {"schemaVersion": 1, **self.route(target), "head": head, "root": str(workspace), "fileCount": len(entries)}
        receipt_path = workspace / "receipt.json"
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        return {**receipt, "receipt": str(receipt_path)}

    def changed_files(self, receipt_path: Path) -> list[str]:
        """Paths of a snapshot's target that are new or differ from its receipt head; nothing is fetched."""
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        if not same_repository(str(receipt.get("repository")), self.repository) or not SHA.fullmatch(str(receipt.get("head", ""))):
            raise EvidenceError("receipt does not match this evidence repository")
        workspace = receipt_path.parent
        scope = logical_path(receipt["target"])
        base = self.entries(receipt["head"], scope)
        changed = []
        for path in sorted(safe_file(workspace, scope).rglob("*")):
            relative = path.relative_to(workspace).as_posix()
            if path.is_file() and base.get(relative, ("", ""))[1] != blob_id(path.read_bytes()):
                changed.append(relative)
        return changed

    def validate_candidates(
        self, workspace: Path, paths: list[str], run_id: str | None, existing: frozenset[str] = frozenset()
    ) -> dict[str, str]:
        """Validate selected bytes before any remote write; imports retain legacy schema compatibility.

        `existing` holds the paths of the synchronized base: a path there, or a file beside one there, is earlier
        evidence that keeps its place, so the target layout is checked only for new directories.
        """
        from project_development_state import RUN_ID_RE

        if run_id is not None and not RUN_ID_RE.fullmatch(run_id):
            raise EvidenceError("invalid publication run ID")
        hashes = {}
        for relative in paths:
            path = safe_file(workspace, relative)
            raw = path.read_bytes()
            # The scanner's views read UTF-16 and UTF-32, NUL-bearing text and, with their NULs dropped, the
            # bytes it takes for binary, like the other scans do; historical bytes that are not UTF-8 are
            # scanned as lenient UTF-8 with their ASCII secret shapes, never skipped. Newly authored plans, run
            # records, metrics corrections and JSON must be valid UTF-8; other evidence, such as a deck or an
            # image, may be binary.
            hashes[relative] = blob_id(raw)
            findings = scan_lines(relative, view_lines(decode_views(raw)))
            if findings:
                raise EvidenceError(f"sensitive-content findings: {json.dumps(findings)}")
            logical = PurePosixPath(relative)
            if run_id is None:
                continue
            section, owner = evidence_section(logical) or (None, None)
            if section is not None or path.suffix == ".json" or path.name in PLAN_NAMES:
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError as error:
                    raise EvidenceError(f"evidence is not valid UTF-8: {relative}") from error
            directory = logical.parent.as_posix()
            layout = development_layout_error(logical)
            if layout and relative not in existing and not any(known.rpartition("/")[0] == directory for known in existing):
                raise EvidenceError(f"{layout}: {relative}")
            if section is not None and owner != run_id:
                kind = {"plans": "plan", "runs": "record", "metrics": "metrics correction"}[section]
                raise EvidenceError(f"another run owns this {kind}: {relative}")
            if path.name in PLAN_NAMES:
                from validate_plan import validate
                with tempfile.TemporaryDirectory(dir=self.cache, prefix="validate-") as temporary:
                    frozen = Path(temporary) / relative
                    frozen.parent.mkdir(parents=True, exist_ok=True)
                    frozen.write_bytes(raw)
                    # A delivery plan needs its run's implementation plan next to it.
                    sibling = path.parent / "implementation-plan.md"
                    if path.name == "delivery-plan.md" and sibling.is_file():
                        (frozen.parent / sibling.name).write_bytes(sibling.read_bytes())
                    errors = validate(frozen)["errors"]
                if errors:
                    raise EvidenceError(f"invalid plan {relative}: {errors}")
            elif section == "runs":
                from dev_run import load_index, record_errors
                from pipeline_gate import gate_errors
                record = json.loads(text)
                errors = record_errors(record, path, load_index(self.root))
                if not errors and relative not in existing:
                    errors = gate_errors(record)
                if errors:
                    raise EvidenceError(f"invalid run {relative}: {errors}")
            elif section == "metrics":
                from dev_run import correction_errors
                errors = correction_errors(json.loads(text), path)
                if errors:
                    raise EvidenceError(f"invalid metrics correction {relative}: {errors}")
            elif path.suffix == ".json":
                json.loads(text)
        return hashes

    def push(self, commit: str):
        """Push `commit`; a push that timed out or could not report reads as failed, since it may still have landed.

        `publish` refetches after every push and checks the remote bytes, so an
        uncertain push is verified there instead of aborting the publication.
        """
        try:
            return self.git("push", "--porcelain", "--", self.remote, f"{commit}:refs/heads/{self.branch}", check=False)
        except EvidenceError as error:
            return subprocess.CompletedProcess(["git", "push"], 1, b"", str(error).encode())

    def publish(self, receipt_path: Path, paths: list[str], message: str, *, run_id: str | None, attempts: int = 4,
                restore_import: bool = False) -> dict:
        """CAS selected paths, preserving the entire current remote tree and immutable records.

        Failed/uncertain pushes are refetched and checked against desired bytes.
        A failed push is retried only when the remote moved meanwhile; one that
        left the remote unchanged is reported at once as a refusal.
        Only unrelated changes can be retried; a same-path divergence is never
        merged automatically. Imports may only add missing files, except the
        explicit repair of an exact LF-to-CRLF conversion of committed bytes.
        """
        errors = message_errors(message)
        if errors:
            raise EvidenceError(f"invalid commit subject: {errors}")
        if restore_import and run_id is not None:
            raise EvidenceError("line-ending restoration is only available for historical imports")
        if not 1 <= attempts <= 10 or not paths:
            raise EvidenceError("publication requires paths and 1-10 attempts")
        receipt_path = receipt_path.resolve()
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        workspace = receipt_path.parent
        if (
            receipt.get("schemaVersion") != 1 or not same_repository(str(receipt.get("repository")), self.repository)
            or receipt.get("branch") != self.branch or receipt.get("root") != str(workspace)
            or not workspace.is_relative_to(self.cache / "workspaces")
            or not SHA.fullmatch(str(receipt.get("head", "")))
        ):
            raise EvidenceError("receipt does not match this evidence repository/workspace")
        scope = logical_path(receipt["target"])
        selected = sorted(set(logical_path(path) for path in paths))
        outside = [path for path in selected if not (path == scope or path.startswith(scope + "/"))]
        if outside:
            raise EvidenceError(outside_target_error(scope, selected, outside))
        existing = frozenset(self.entries(receipt["head"], scope)) if run_id is not None else frozenset()
        hashes = self.validate_candidates(workspace, selected, run_id, existing)
        restored_from = {}
        if restore_import:
            for path in selected:
                raw = safe_file(workspace, path).read_bytes()
                if blob_id(raw) != hashes[path]:
                    raise EvidenceError("candidate bytes changed after validation; synchronize and retry")
                if b"\r" not in raw:
                    restored_from[path] = blob_id(raw.replace(b"\n", b"\r\n"))
        with CacheLock(self.cache / "cache.lock"), tempfile.TemporaryDirectory(dir=self.cache, prefix="transaction-") as temporary:
            base = receipt["head"]
            expected = self.entries(base, scope)
            # A path this snapshot already published expects those bytes, not the receipt head's, so that it can be
            # republished; a different remote blob there is still a concurrent write.
            published = receipt.get("published", {})
            expected.update((path, ("100644", blob)) for path, blob in published.items())
            email = self.local_git("config", "user.email", check=False).stdout.decode().strip()
            if not email:
                raise EvidenceError("configure user.email in the governance checkout before publishing")
            env = {"GIT_INDEX_FILE": str(Path(temporary) / "index"), "GIT_WORK_TREE": str(workspace),
                   "GIT_AUTHOR_NAME": "WBLD4A", "GIT_COMMITTER_NAME": "WBLD4A",
                   "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_EMAIL": email}
            self.git("read-tree", base, env=env)
            # `--force` stages evidence that an ignore rule of the machine covers, such as a global `logs/` exclude.
            self.git("add", "--force", "--pathspec-from-file=-", "--pathspec-file-nul", data=b"".join(path.encode() + b"\0" for path in selected), env=env)
            desired_tree = self.git("write-tree", env=env).stdout.decode().strip()
            desired = {path: entry for path, entry in self.entries(desired_tree, scope).items() if path in selected}
            if len(desired) != len(selected):
                raise EvidenceError("deleting evidence through publication is forbidden")
            if any(desired[path][1] != hashes[path] for path in selected):
                raise EvidenceError("candidate bytes changed after validation; synchronize and retry")
            # Once the remote holds the candidate, the receipt remembers its blobs for the next publication.
            receipt["published"] = {**published, **{path: desired[path][1] for path in selected}}
            for attempt in range(1, attempts + 1):
                parent = self.fetch()
                if self.git("merge-base", "--is-ancestor", base, parent, check=False).returncode:
                    raise EvidenceError("remote history no longer descends from the synchronized base")
                current = self.entries(parent, scope)
                changed = [path for path in selected if current.get(path) != desired[path]]
                for path in changed:
                    if current.get(path) != expected.get(path):
                        raise EvidenceError(f"concurrent evidence conflict: {path}; local candidate preserved")
                    section = (evidence_section(PurePosixPath(path)) or (None,))[0]
                    # The first published correction-miner measurement for a date is immutable.
                    daily_report = re.fullmatch(r"logs/Research/correction-miner/(?:weekly/)?\d{4}-\d{2}-\d{2}\.json", path)
                    if current.get(path) is not None and (run_id is None or section in ("runs", "metrics") or daily_report):
                        if not (restore_import and current[path][1] == restored_from.get(path)):
                            raise EvidenceError(f"immutable evidence cannot be replaced: {path}")
                if not changed:
                    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
                    return {"status": "current", "head": parent, "repository": self.repository, "changedCount": 0, "attempts": attempt}
                self.git("read-tree", parent, env=env)
                index_info = b"".join(f"{desired[path][0]} {desired[path][1]}\t{path}\0".encode() for path in changed)
                self.git("update-index", "-z", "--index-info", data=index_info, env=env)
                tree = self.git("write-tree", env=env).stdout.decode().strip()
                commit = self.git("commit-tree", tree, "-p", parent, data=(message + "\n").encode(), env=env).stdout.decode().strip()
                result = self.push(commit)
                verified = self.fetch()
                observed = self.entries(verified, scope)
                if all(observed.get(path) == desired[path] for path in selected):
                    included = self.git("merge-base", "--is-ancestor", commit, verified, check=False).returncode == 0
                    result = {"status": "published" if included else "current", "head": verified,
                              "repository": self.repository, "changedCount": len(changed) if included else 0, "attempts": attempt}
                    if included:
                        result["commit"] = commit
                    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
                    return result
                if result.returncode == 0:
                    raise EvidenceError("published paths changed before verification; local candidate preserved")
                if verified == parent:
                    # Nobody else published: the remote refused the push itself, and a retry would be refused again.
                    # Without a ref status, a timeout or a network failure is as likely as a refusal.
                    status = push_ref_status(result.stdout)
                    outcome = "was refused" if status else "failed or was refused"
                    raise EvidenceError(
                        f"evidence Git push {outcome} while the remote did not move ({status or 'no ref status reported'}); this is not a concurrent "
                        "publication: verify repository access, permissions, branch protection and the network; "
                        "local candidate preserved"
                    )
            raise EvidenceError("concurrent publication retry limit reached; local candidate preserved")

    def local_git(self, *arguments: str, check: bool = True) -> subprocess.CompletedProcess:
        try:
            result = run_bounded(["git", "-C", str(self.root), *arguments], binary=True)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise EvidenceError(f"local evidence Git {arguments[0]} unavailable: {type(error).__name__}") from None
        if check and result.returncode != 0:
            raise EvidenceError(f"local evidence Git {arguments[0]} failed (exit {result.returncode})")
        return result

    def subagent_closeout_lock(self, action: str, owner: str | None = None) -> dict:
        """Reserve the #263 mutation phase across independent checkouts.

        No time-based expiry: a slow or interrupted holder must not be
        replaced while its external GitHub or release actions can still run.
        A fresh unique owner per acquisition prevents ABA on released records.
        """
        if self.repository != "wbl-org/agent-context-logs" or self.branch != "main":
            raise EvidenceError("the #263 reservation requires the canonical evidence store")
        if action not in ("acquire", "release", "status"):
            raise EvidenceError("invalid #263 reservation action")
        if action == "release" and (not isinstance(owner, str) or not re.fullmatch(
            r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", owner
        )):
            raise EvidenceError("release requires the exact reservation owner")
        snapshot = self.sync(SUBAGENT_CLOSEOUT_SCOPE)
        path = safe_file(Path(snapshot["root"]), SUBAGENT_CLOSEOUT_LOCK)

        def read_state(file: Path) -> dict:
            if not file.exists():
                return {"state": "free", "owner": None}
            value = json.loads(file.read_text(encoding="utf-8"))
            if (not isinstance(value, dict) or value.get("state") not in ("held", "released")
                    or not isinstance(value.get("owner"), str)
                    or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value["owner"])):
                raise EvidenceError("invalid #263 reservation record; refusing mutation")
            return value

        current = read_state(path)
        if action == "status":
            return {"status": current["state"], "owner": current["owner"]}
        if action == "acquire":
            if current["state"] == "held":
                return {"status": "held", "owner": current["owner"]}
            candidate = {"state": "held", "owner": str(uuid.uuid4())}
        else:
            if current["state"] != "held" or current["owner"] != owner:
                return {"status": "not-owner", "owner": current["owner"]}
            candidate = {"state": "released", "owner": owner}

        path.write_text(json.dumps(candidate) + "\n", encoding="utf-8")
        try:
            self.publish(Path(snapshot["receipt"]), [SUBAGENT_CLOSEOUT_LOCK],
                         "docs(logs): update subagent closeout reservation", run_id="correction-miner-closeout")
        except EvidenceError:
            # A losing CAS never retries with a new owner or a newer base.
            # A failure with uncertain outcome also grants no mutation authority.
            fresh = self.sync(SUBAGENT_CLOSEOUT_SCOPE)
            observed = read_state(safe_file(Path(fresh["root"]), SUBAGENT_CLOSEOUT_LOCK))
            if action == "acquire" and observed["state"] == "held" and observed["owner"] != candidate["owner"]:
                return {"status": "held", "owner": observed["owner"]}
            raise
        return {"status": "acquired" if action == "acquire" else "released", "owner": candidate["owner"]}

    def migrate(self, source_ref: str, *, preserve_readmes: bool = False) -> dict:
        """Import committed legacy logs without deleting originals or replacing destination bytes."""
        resolved = self.local_git("rev-parse", "--verify", "--end-of-options", f"{source_ref}^{{commit}}").stdout.decode().strip()
        # Without core.autocrlf=false, a Windows checkout would archive CRLF copies of LF files.
        archive = self.local_git("-c", "core.autocrlf=false", "archive", "--format=tar", resolved, "logs").stdout
        receipt = self.sync("logs")
        workspace = Path(receipt["root"])
        with tempfile.TemporaryDirectory(dir=self.cache, prefix="import-") as temporary:
            incoming = Path(temporary)
            unpack(archive, incoming)
            selected = []
            preserved = []
            for path in sorted((incoming / "logs").rglob("*")):
                if not path.is_file():
                    continue
                relative = path.relative_to(incoming).as_posix()
                destination = safe_file(workspace, relative)
                if destination.exists() and destination.read_bytes() != path.read_bytes():
                    if preserve_readmes and path.name.casefold() in {"readme", "readme.md"}:
                        preserved.append(relative)
                        continue
                    raise EvidenceError(f"legacy import conflict: {relative}")
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(path.read_bytes())
                selected.append(relative)
            result = self.publish(Path(receipt["receipt"]), selected, "docs(logs): import existing agent context evidence", run_id=None)
            return {**result, "sourceHead": resolved, "verifiedFileCount": len(selected),
                    "preservedReadmes": preserved, "receipt": receipt["receipt"]}

    def restore_import(self, source_ref: str, *, apply: bool = False) -> dict:
        """Preview or restore only exact CRLF conversions of committed historical LF files.

        Newer canonical content, missing files and original CRLF/binary bytes
        remain untouched. Publication rechecks each selected blob against the
        fetched base and retains the normal non-force retry/conflict rules.
        """
        resolved = self.local_git("rev-parse", "--verify", "--end-of-options", f"{source_ref}^{{commit}}").stdout.decode().strip()
        archive = self.local_git("-c", "core.autocrlf=false", "archive", "--format=tar", resolved, "logs").stdout
        receipt = self.sync("logs")
        workspace = Path(receipt["root"])
        selected, preserved, missing = [], [], []
        with tempfile.TemporaryDirectory(dir=self.cache, prefix="restore-") as temporary:
            incoming = Path(temporary)
            unpack(archive, incoming)
            for path in sorted((incoming / "logs").rglob("*")):
                if not path.is_file():
                    continue
                relative = path.relative_to(incoming).as_posix()
                destination = safe_file(workspace, relative)
                if not destination.is_file():
                    missing.append(relative)
                    continue
                original, current = path.read_bytes(), destination.read_bytes()
                if current == original:
                    continue
                if b"\r" in original or current != original.replace(b"\n", b"\r\n"):
                    preserved.append(relative)
                    continue
                destination.write_bytes(original)
                selected.append(relative)
        result = {"status": "preview", "head": receipt["head"], "repository": self.repository, "changedCount": 0}
        if apply and selected:
            result = self.publish(Path(receipt["receipt"]), selected, "fix(logs): restore committed historical line endings",
                                  run_id=None, restore_import=True)
        elif apply:
            result["status"] = "current"
        return {**result, "sourceHead": resolved, "selectedCount": len(selected), "preservedPaths": preserved,
                "missingPaths": missing, "receipt": receipt["receipt"]}


def configured_store(root: Path) -> EvidenceStore | None:
    config = load_config(root)
    return EvidenceStore(root, config) if config is not None else None


def snapshot_store_root(snapshot: Path) -> Path | None:
    """The checkout whose evidence cache holds `snapshot`, or None when it is outside any cache.

    A snapshot lives at `<checkout>/.cache/evidence-store/workspaces/<name>`, so
    the checkout that synchronized it is known from its path alone.
    """
    parts = snapshot.resolve().parts
    for index in range(len(parts) - 3, 0, -1):
        if parts[index : index + 3] == (".cache", "evidence-store", "workspaces"):
            return Path(*parts[:index])
    return None


def reader_root(root: Path, explicit: Path | str | None = None, scope: str = "logs/Development") -> Path:
    """The directory holding the logical `logs/` tree that a reader of development state reads.

    `explicit` (a reader's `--logs-root`), else `AGENT_CONTEXT_LOGS`, names a
    synchronized snapshot root or a clone of the evidence repository. Otherwise
    a configured store synchronizes `scope` afresh into a snapshot removed when
    the reading process exits, and a checkout without the configuration reads
    its own co-located `logs/`.
    """
    chosen = explicit or os.environ.get(LOGS_ROOT_VARIABLE)
    if chosen:
        return Path(chosen)
    store = configured_store(root)
    if store is None:
        return root
    snapshot = Path(store.sync(scope)["root"])
    atexit.register(shutil.rmtree, snapshot, ignore_errors=True)
    return snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository-root", default=str(CHECKOUT))
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("route", "sync"):
        command = commands.add_parser(name)
        command.add_argument("--target", required=True)
    publish = commands.add_parser("publish")
    publish.add_argument("--receipt", type=Path, required=True)
    publish.add_argument("--path", dest="paths", action="append", required=True)
    publish.add_argument("--run-id", required=True)
    publish.add_argument("--message", required=True)
    publish.add_argument("--attempts", type=int, default=4)
    reservation = commands.add_parser("subagent-closeout-lock", help="Reserve the #263 mutation phase in the shared evidence store")
    reservation.add_argument("action", choices=("acquire", "release", "status"))
    reservation.add_argument("--owner", help="exact owner returned by acquire; required for release")
    migrate = commands.add_parser("migrate")
    migrate.add_argument("--source-ref", default="HEAD")
    migrate.add_argument("--preserve-readmes", action="store_true", help="Keep divergent destination READMEs; source originals stay in governance")
    restore = commands.add_parser("restore-import", help="Preview repair of exact LF-to-CRLF import damage")
    restore.add_argument("--source-ref", required=True, help="Committed governance history whose original bytes must be restored")
    restore.add_argument("--apply", action="store_true", help="Publish the selected byte restoration; otherwise preview only")
    args = parser.parse_args(argv)
    try:
        store = configured_store(Path(args.repository_root))
        if store is None:
            raise EvidenceError("no evidence-store configuration; this checkout uses legacy co-located storage")
        if args.command == "route":
            result = store.route(args.target)
        elif args.command == "sync":
            result = store.sync(args.target)
        elif args.command == "subagent-closeout-lock":
            result = store.subagent_closeout_lock(args.action, args.owner)
        elif args.command == "migrate":
            result = store.migrate(args.source_ref, preserve_readmes=args.preserve_readmes)
        elif args.command == "restore-import":
            result = store.restore_import(args.source_ref, apply=args.apply)
        else:
            result = store.publish(args.receipt, args.paths, args.message, run_id=args.run_id, attempts=args.attempts)
        print(json.dumps(result))
        if args.command == "subagent-closeout-lock" and result["status"] in ("held", "not-owner") and args.action != "status":
            return 1
        return 0
    except (EvidenceError, OSError, ValueError, KeyError, subprocess.SubprocessError, tarfile.TarError) as error:
        print(json.dumps({"status": "blocked", "error": str(error)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
