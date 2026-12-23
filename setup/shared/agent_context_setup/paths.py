"""Path, link, and file helpers of the Agent Context setup.

Paths are compared through their resolved form, so a symbolic link or junction
in an ancestor directory (such as macOS `/var` or a linked home) is accepted,
while a link used as a managed root, a managed entry, or the checkout itself is
refused. Names are compared case-insensitively on every system.
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import stat
import sys
import uuid
from pathlib import Path


MARKER_NAME = ".agent-context-managed.json"
IS_WINDOWS = os.name == "nt"


class SetupError(Exception):
    """A setup precondition or operation failed; the message is user-facing."""


def default_paths() -> dict[str, str]:
    """Return the default checkout and client homes of the current user."""
    home = Path.home()
    codex_home = os.environ.get("CODEX_HOME") or str(home / ".codex")
    return {
        "repository": str(home / "agent-context"),
        "agents": str(home / ".agents"),
        "codex": codex_home,
        "claude": str(home / ".claude"),
        "copilot": str(home / ".copilot"),
        "antigravity": str(home / ".gemini" / "config"),
    }


def normalize(path: str | os.PathLike[str]) -> str:
    """Return the absolute path without trailing separators, like GetFullPath."""
    return os.path.abspath(os.fspath(path))


def fold(value: str) -> str:
    """Fold a name or path for an ordinal case-insensitive comparison."""
    return value.casefold()


def same_name(left: str, right: str) -> bool:
    return fold(left) == fold(right)


def _key(path: str | os.PathLike[str]) -> str:
    resolved = os.path.realpath(normalize(path))
    if IS_WINDOWS or sys.platform == "darwin":
        return fold(os.path.normcase(resolved))
    return resolved


def same_path(left: str | os.PathLike[str], right: str | os.PathLike[str]) -> bool:
    """Return whether both paths resolve to the same location."""
    return _key(left) == _key(right)


def same_lexical_path(left: str | os.PathLike[str], right: str | os.PathLike[str]) -> bool:
    """Return whether both normalized paths are equal without resolving links, ignoring case where the OS does."""
    if IS_WINDOWS or sys.platform == "darwin":
        return fold(normalize(left)) == fold(normalize(right))
    return normalize(left) == normalize(right)


def is_within(path: str | os.PathLike[str], parent: str | os.PathLike[str]) -> bool:
    """Return whether the resolved path lies strictly inside the resolved parent."""
    child = _key(path)
    base = _key(parent)
    prefix = base if base.endswith(os.sep) else base + os.sep
    return child.startswith(prefix)


def is_at_or_within(path: str | os.PathLike[str], parent: str | os.PathLike[str]) -> bool:
    return same_path(path, parent) or is_within(path, parent)


def overlaps(left: str | os.PathLike[str], right: str | os.PathLike[str]) -> bool:
    return is_at_or_within(left, right) or is_at_or_within(right, left)


def lexically_within(path: str, parent: str) -> bool:
    """Return whether a normalized path lies inside a parent without resolving links."""
    child = fold(normalize(path))
    base = fold(normalize(parent))
    prefix = base if base.endswith(os.sep) else base + os.sep
    return child.startswith(prefix)


def is_link(path: str | os.PathLike[str]) -> bool:
    """Return whether the path itself is a symbolic link, junction, or other reparse point."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def is_regular_dir(path: str | os.PathLike[str]) -> bool:
    return not is_link(path) and os.path.isdir(path)


def is_regular_file(path: str | os.PathLike[str]) -> bool:
    return not is_link(path) and os.path.isfile(path)


def link_target(path: str | os.PathLike[str]) -> str | None:
    """Return the normalized target of a symbolic link or junction, or None."""
    if not is_link(path):
        return None
    try:
        target = os.readlink(path)
    except (OSError, ValueError):
        return None
    if not target:
        return None
    if target.startswith("\\\\?\\UNC\\"):
        target = "\\\\" + target[8:]
    elif target.startswith("\\\\?\\") or target.startswith("\\??\\"):
        target = target[4:]
    if not os.path.isabs(target):
        target = os.path.join(os.path.dirname(normalize(path)), target)
    return normalize(target)


def assert_not_link(path: str, label: str) -> None:
    if is_link(path):
        raise SetupError(f"{label} is a symbolic link or junction: {path}")


def assert_no_links_below(path: str, base: str, label: str) -> None:
    """Refuse a link in any component of `path` below `base`, including `path` itself."""
    normalized = normalize(path)
    root = normalize(base)
    if not lexically_within(normalized, root):
        assert_not_link(normalized, label)
        return
    relative = os.path.relpath(normalized, root)
    current = root
    for part in relative.split(os.sep):
        current = os.path.join(current, part)
        if not os.path.lexists(current):
            return
        if is_link(current):
            raise SetupError(f"{label} contains or traverses a symbolic link or junction: {current}")


def find_entry(path: str | os.PathLike[str]) -> str | None:
    """Return the existing entry whose leaf matches case-insensitively, or None."""
    normalized = normalize(path)
    parent, leaf = os.path.split(normalized)
    if not parent or not os.path.isdir(parent):
        return None
    try:
        names = os.listdir(parent)
    except OSError:
        return None
    matches = [name for name in names if same_name(name, leaf)]
    if len(matches) > 1:
        raise SetupError(f"Multiple filesystem entries resolve to '{path}'.")
    if matches:
        return os.path.join(parent, matches[0])
    return None


def write_bytes_atomic(path: str, data: bytes) -> bool:
    """Replace a regular file through a sibling temporary file; return False when unchanged."""
    existing = find_entry(path)
    if existing is not None and (is_link(existing) or os.path.isdir(existing)):
        raise SetupError(f"Refusing to replace a non-regular file: {path}")
    target = existing or normalize(path)
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)
    if existing is not None:
        with open(existing, "rb") as handle:
            if handle.read() == data:
                return False
    temporary = os.path.join(parent, f".{os.path.basename(target)}.tmp-{uuid.uuid4().hex}")
    try:
        with open(temporary, "xb") as handle:
            handle.write(data)
        os.replace(temporary, target)
    finally:
        if os.path.isfile(temporary):
            os.remove(temporary)
    return True


def read_json_file(path: str) -> object:
    """Read a regular UTF-8 JSON file, accepting a byte-order mark."""
    found = find_entry(path)
    if found is None or not is_regular_file(found):
        raise SetupError(f"JSON state must be a regular file: {path}")
    with open(found, "rb") as handle:
        data = handle.read()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SetupError(f"Invalid JSON in '{path}': {exc}") from None


def json_bytes(value: object) -> bytes:
    """Serialize setup-owned JSON with two-space indentation and a final newline."""
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def backup_path(path: str) -> str:
    """Return a free `<path>.backup-<UTC yyyyMMdd-HHmmssfff>[-N]` sibling path."""
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S%f")[:-3]
    base = f"{normalize(path)}.backup-{stamp}"
    candidate = base
    index = 1
    while find_entry(candidate) is not None:
        candidate = f"{base}-{index}"
        index += 1
    return candidate


def move_to_backup(path: str) -> str:
    backup = backup_path(path)
    os.rename(path, backup)
    return backup


def remove_link(path: str) -> None:
    """Remove a symbolic link or junction itself, never its target."""
    if link_target(path) is None:
        raise SetupError(f"Refusing to remove a path that is not a verified link or junction: {path}")
    if IS_WINDOWS:
        try:
            os.rmdir(path)
        except OSError:
            os.unlink(path)
    else:
        os.unlink(path)


def _clear_read_only(function, path, _error) -> None:
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    function(path)


def remove_tree(path: str) -> None:
    """Remove a regular directory tree, clearing read-only files; refuse a link."""
    if is_link(path):
        raise SetupError(f"Refusing to remove a link or junction recursively: {path}")
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_clear_read_only)
    else:
        shutil.rmtree(path, onerror=_clear_read_only)
