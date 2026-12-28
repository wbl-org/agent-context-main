#!/usr/bin/env python3
"""Link a task worktree's dependency folders to the shared dependency store, installing each set of dependencies once.

Applies the dependency rules of `docs/runtime-profiles/local-agent-worktrees.md`
(## Dependencies) to one linked worktree. Each directory holding a tracked
`package.json` (outside `node_modules`) is a package with one dependency
folder, its `node_modules`. Every worktree whose package has the same
fingerprint links that folder to one store entry, so a set of dependencies is
installed once per machine instead of once per worktree.

Store: `--store-root`, else the `AGENT_DEPS_ROOT` environment variable, else
`%USERPROFILE%\\.agent-deps`. An entry is
`<store>/<repository>/<package>-<fingerprint>`, where `<repository>` is the
origin remote's name (else the main checkout's folder name), `<package>` the
package directory with `/` as `__` (`root` for the root) and `<fingerprint>`
16 hex digits of a SHA-256 over the install command, `node --version`, and the
name and bytes of each manifest the worktree tracks in that package:
`package.json`, `package-lock.json`, `npm-shrinkwrap.json`, `yarn.lock`,
`pnpm-lock.yaml`. An untracked (ignored) lock file never counts. A pnpm install
also counts and copies the nearest tracked `pnpm-workspace.yaml` at or above the
package, and is blocked when that file names, or may name, local files or patches. An entry holds
copies of those manifests, its `node_modules`, and `.agent-deps.json` once its
install completed; `.agent-deps.lock` exists while one process installs it.
Each directory holding a tracked `.sln` whose listed projects have a tracked
`packages.<project>.config` or `packages.config` is a NuGet solution with one
dependency folder, its `packages` (NuGet's default repositoryPath; a
NuGet.Config `repositoryPath` is not followed); a packages.config of a project
no solution lists is left out, as a solution restore leaves it. Its entry is
`<store>/<repository>/nuget.<solution dir>-<fingerprint>`, the fingerprint
taken over the `<id>.<version>` names those files list, case ignored, so every
worktree with the same package set shares it. The entry holds a `packages`
folder with exactly those package folders, copied from the main checkout's
`packages` folder; when that folder lacks one, the decision is `blocked` and
names them with the restore to run: restore them in the main checkout, or name
a restore with `--only <solution dir> --restore-command "nuget restore <sln>"`,
which runs in the worktree's solution folder like an npm install;
`--install-command` is npm's and never reaches a NuGet folder, and `--only` on
a directory that is also an npm package names that package only unless a
restore command is given. A `packages` folder that Git tracks files in is the
repository's own content and is skipped.
A lock older than three hours was left by a dead run: one process replaces it
while it holds `.agent-deps.lock.takeover`, so two never take it over together.
The repository store also holds an OS lock during an apply or purge. It keeps
cleanup's link inspection and deletion separate from the creation of links.

Decisions, one per dependency folder:

- `link`: the entry is complete and the worktree has no folder; `apply`
  creates a junction (a symbolic link outside Windows) to the entry's folder.
- `install-store-then-link`: the entry is missing or incomplete; `apply` takes
  the entry's lock first, clears what an interrupted install left there, runs
  the install command in the worktree's package folder (its lifecycle scripts,
  such as `prepare`, need the repository's files), moves the new
  `node_modules` into the entry, copies the manifests, marks it complete,
  then links. When another process completed the entry meanwhile, it only
  links. When the leftovers cannot be deleted, such as a file a running
  process holds open, it installs into the sibling entry `<entry>+1` (up to
  `+9`) instead; every decision uses the first complete one of these
  entries. A package is
  installed only when it is needed: `--only` names it, the worktree already
  holds or links its folder, or the main checkout holds its folder.
- `relink`: the folder links elsewhere, such as the main checkout or another
  entry after a manifest change; `apply` deletes the link alone (`os.rmdir`,
  never recursively), installs the entry when needed, then links.
- `replace-own-folder`: the worktree holds its own installed folder; `apply`
  renames it aside (nothing changes when a running process holds it),
  installs the entry when needed, links, then deletes the renamed folder; on
  a failure it deletes a partial install and renames the folder back.
- `already-linked`: the folder links to the complete entry.
- `skip`: the `package.json` declares no dependency, or nothing shows the
  package is needed (name it with `--only`).
- `blocked`: a `package.json` of the worktree declares `workspaces`, or a
  tracked `pnpm-workspace.yaml` declares `packages` (an install there writes
  outside the package), the package takes a dependency from a
  local path such as `file:` or `link:` (npm links it to the installing
  worktree's folder), the pnpm settings it reads name, or may name, local files or patches,
  or another process installs the entry
  (its lock is younger than three hours); nothing is changed.

Every deletion and install refuses a path that is, or lies under, a link. The install command is `npm ci` when
the worktree tracks `package-lock.json` or `npm-shrinkwrap.json`, `yarn install
--frozen-lockfile` or `pnpm install --frozen-lockfile` for their lock files,
else `npm install --no-audit --no-fund --no-package-lock`, which never reads an
ignored lock; `--install-command` replaces it and runs through the shell in the
worktree's package folder. An install whose top-level or scoped packages link
into another store entry, of any repository, fails and never completes its entry.

`store` lists the entries of each `--repository` checkout's repository and the
folders that link to them, tracked or ignored, in every worktree of every
checkout that shares the store folder: the given ones and each main checkout
that `apply` recorded in the folder's `.agent-deps-checkouts.txt`, so a clone
left out still counts. With `--apply`, it deletes each entry that no worktree
links to, whose completion or lock is older than `--min-age-hours` (default 1);
when a recorded checkout's worktrees cannot be listed, it purges nothing there.
A failed `relink` restores the worktree's previous link.

Usage:
  python scripts/link_worktree_dependencies.py plan --worktree <path> [--only <package dir>]
  python scripts/link_worktree_dependencies.py apply --worktree <path> [--only <package dir>] [--install-command "<command>"] [--restore-command "<command>"] [--install-timeout-minutes <minutes>]
  python scripts/link_worktree_dependencies.py store --repository <checkout>... [--apply] [--min-age-hours 1]

Exit status: 0 when every folder is linked, installed, skipped or already
linked (or, for `plan`, has such a decision) and every purge succeeded; 1 when
one is blocked, refused or failed; 2 when the path is not a linked worktree or
Git fails.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import time
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path

from script_helpers import run_bounded

sys.dont_write_bytecode = True

DEPENDENCY_FOLDER = "node_modules"
# A packages.config restore extracts `<id>.<version>` folders into `<solution dir>/packages`, NuGet's default repositoryPath.
NUGET_FOLDER = "packages"
NUGET_MANIFEST = "packages.config"
SOLUTION_SUFFIX = ".sln"
# A `.sln` project line: Project("{type}") = "Name", "relative\path.csproj", "{id}"; solution folders have no project extension.
SOLUTION_PROJECT = re.compile(r'^\s*Project\("[^"]*"\)\s*=\s*"[^"]*"\s*,\s*"([^"]+)"', re.MULTILINE)
NUGET_ENTRY_PREFIX = "nuget."
# ASCII only: NuGet and NTFS ignore the case of other letters by rules Python's case mapping does not follow.
NUGET_IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]+")
NUGET_VERSION = re.compile(r"[A-Za-z0-9_.+-]+")
DEPENDENCY_FOLDERS = (DEPENDENCY_FOLDER, NUGET_FOLDER)
PACKAGE_MANIFEST = "package.json"
LOCK_FILES = ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml")
MANIFESTS = (PACKAGE_MANIFEST, *LOCK_FILES)
DEPENDENCY_KEYS = (
    "dependencies",
    "devDependencies",
    "optionalDependencies",
    "peerDependencies",
    "bundledDependencies",
    "bundleDependencies",
    "workspaces",
)
LOCAL_SPEC = re.compile(
    # npm reads a spec starting with `.`, a bare tarball name, a name ending with `/` and a path of two or more slashes
    # as local, but `user/repo` as a GitHub repository.
    r"(?:file|link|portal):|\.|~[/\\]|[/\\]|[A-Za-z]:[/\\]"
    r"|[^\s/\\:@#]+\.(?:tgz|tar\.gz|tar)$|[^\s/\\:@#]+/$|[^\s/\\:@#]+/[^\s/\\:#]+/",
    re.IGNORECASE,
)
# The first lock file the worktree tracks selects the install command; without one
# the lock file is ignored or absent, so a frozen install cannot run.
INSTALL_COMMANDS = (
    ("package-lock.json", "npm ci"),
    ("npm-shrinkwrap.json", "npm ci"),
    ("yarn.lock", "yarn install --frozen-lockfile"),
    ("pnpm-lock.yaml", "pnpm install --frozen-lockfile"),
)
# npm would read an ignored lock left in the worktree and leave out what it places elsewhere.
DEFAULT_INSTALL_COMMAND = "npm install --no-audit --no-fund --no-package-lock"
STORE_ENVIRONMENT = "AGENT_DEPS_ROOT"
MARKER = ".agent-deps.json"
CONTENTS_MARKER = ".agent-deps-complete"
STORE_LOCK = ".agent-deps-store.lock"
# One line per main checkout that linked a worktree to this store folder; `store` counts every clone listed there.
CHECKOUTS = ".agent-deps-checkouts.txt"
LOCK = ".agent-deps.lock"
STALE_LOCK_SECONDS = 3 * 3600
TAKEOVER = LOCK + ".takeover"
STALE_TAKEOVER_SECONDS = 600
GUARD_DELETE_ATTEMPTS = 5
GUARD_DELETE_PAUSE_SECONDS = 0.05
FINGERPRINT_LENGTH = 16
ENTRY_NAME = re.compile(rf"[A-Za-z0-9._-]+-[0-9a-f]{{{FINGERPRINT_LENGTH}}}(?:\+[0-9]+)?")
# Siblings `<entry>+1` to `+9` of an entry whose leftovers cannot be deleted; `entry_name` never yields a `+`.
MAX_ALTERNATE_ENTRIES = 9
FAILED_RESULTS = frozenset({"blocked", "refused", "failed"})
OUTPUT_TAIL_LINES = 20
# Cold network restores and package lifecycle builds need more time than Git probes.
# Still stop an install after 30 minutes, or after `--install-timeout-minutes`, well before the stale-store lock interval.
INSTALL_TIMEOUT_SECONDS = 30 * 60
MAX_INSTALL_TIMEOUT_MINUTES = (STALE_LOCK_SECONDS - 30 * 60) // 60
IS_WINDOWS = os.name == "nt"


class LinkError(RuntimeError):
    """The worktree, its main checkout, the store, or Git cannot be used."""


class StoreBusy(LinkError):
    """Another process holds the store's write lock."""


class InstallRefused(RuntimeError):
    """An install or a deletion would write through a link."""


def git(repository: Path, *arguments: str) -> str:
    try:
        completed = run_bounded(["git", "-C", str(repository), *arguments])
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LinkError(f"git {' '.join(arguments)} failed in {repository}: {exc}") from exc
    if completed.returncode != 0:
        raise LinkError(f"git {' '.join(arguments)} failed in {repository}: {completed.stderr.strip()}")
    return completed.stdout


def main_checkout(worktree: Path) -> Path:
    """The main checkout of `worktree`; a main checkout, a bare repository or a subfolder is refused."""
    # Paths are paired from each root, so a subfolder would pair files of different packages.
    top_level = Path(git(worktree, "rev-parse", "--show-toplevel").strip())
    if os.path.normcase(top_level.resolve()) != os.path.normcase(worktree.resolve()):
        raise LinkError(f"{worktree} is a folder inside the worktree {top_level}; name the worktree root")
    git_dir = Path(git(worktree, "rev-parse", "--path-format=absolute", "--git-dir").strip())
    common_dir = Path(git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    if os.path.normcase(git_dir.resolve()) == os.path.normcase(common_dir.resolve()):
        raise LinkError(f"{worktree} is a main checkout, not a linked worktree")
    main = common_dir.parent
    if not (main / ".git").is_dir():
        raise LinkError(f"the main checkout of {worktree} has no working tree at {main}")
    return main


def repository_name(checkout: Path) -> str:
    """The origin remote's repository name, else the main checkout's folder name."""
    try:
        url = git(checkout, "remote", "get-url", "origin").strip()
    except LinkError:
        url = ""
    if url:
        name = re.sub(r"\.git$", "", url.rstrip("/").replace("\\", "/").split("/")[-1].split(":")[-1])
    else:
        name = Path(git(checkout, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()).parent.name
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name) or "repository"


def store_root(override: Path | None) -> Path:
    if override:
        return override.resolve()
    configured = os.environ.get(STORE_ENVIRONMENT)
    return (Path(configured) if configured else Path.home() / ".agent-deps").resolve()


PNPM_WORKSPACE = "pnpm-workspace.yaml"
# The top-level `packages` key that makes the file a workspace; without it the file only holds pnpm settings.
PNPM_PACKAGES_RE = re.compile(r"""(?m)^(?:\{.*?)?["']?packages["']?[ \t]*:""")
# Settings that name files the store fingerprint does not cover, whatever their value.
PNPM_FILE_KEYS_RE = re.compile(r"patchedDependencies|pnpmfile", re.IGNORECASE)
# What separates the words of a YAML line: spaces, quotes, `=` and flow punctuation.
PNPM_SEPARATOR_RE = re.compile(r"""[\s"'{}\[\],=]+""")
PNPM_VALUE_RE = re.compile(r":(?:\s|$)|\s+")


def pnpm_names_local_files(settings: str) -> bool:
    """Whether the pnpm settings may make an install read local files: they name a patch or a pnpmfile, or hold a word
    that reads as a local path (`LOCAL_SPEC` or a tarball name).

    Every word of every line is tested, whatever its key, comments, URLs and `//host/:` registry keys aside, so a setting such as
    an absolute `storeDir` blocks too. Limit: a path the YAML spells indirectly, with escapes or across lines, is
    not seen.
    """
    for line in settings.splitlines():
        line = re.sub(r"(?:^|\s)#.*", "", line)
        if PNPM_FILE_KEYS_RE.search(line):
            return True
        # Cutting at every separator splits a path holding a quote or `=`, so whole values are tested too.
        for word in [*PNPM_SEPARATOR_RE.split(line), *(value.strip("\"'") for value in PNPM_VALUE_RE.split(line))]:
            local = LOCAL_SPEC.match(word) or word.lower().endswith((".tgz", ".tar.gz", ".tar"))
            remote = (word.startswith("//") and "/:" in word) or ("://" in word and not word.lower().startswith("file:"))
            if local and not remote:
                return True
    return False


def tracked_paths(repository: Path) -> set[str]:
    """The tracked manifests and solution files of `repository`, as paths relative to its root."""
    patterns = [f":(glob)**/{name}" for name in (*MANIFESTS, PNPM_WORKSPACE)]
    # Visual Studio and NuGet treat these names without regard to case.
    patterns += [f":(glob,icase)**/{name}" for name in ("packages.*config", f"*{SOLUTION_SUFFIX}")]
    output = git(repository, "ls-files", "-z", "--", *patterns)
    return {path for path in output.split("\0") if path and f"/{DEPENDENCY_FOLDER}/" not in f"/{path}"}


def package_directories(tracked: set[str]) -> list[str]:
    """Directories, relative and POSIX, holding a tracked `package.json`; the root is `.`."""
    directories = set()
    for path in tracked:
        parent, _, name = path.rpartition("/")
        if name == PACKAGE_MANIFEST:
            directories.add(parent or ".")
    return sorted(directories)


def nuget_solutions(worktree: Path, tracked: set[str]) -> dict[str, list[str]]:
    """Solution directories mapped to the tracked packages.config files of the projects their tracked `.sln` files list.

    NuGet restores a solution's packages.config projects into
    `<solution dir>/packages`; a project the solution does not list is not
    restored there, so its packages.config is left out, as is a project
    outside the repository. `packages.<project name>.config` wins over
    `packages.config`, as in NuGet. Paths are matched ignoring case, as
    Visual Studio writes them.
    """
    by_lower = {path.lower(): path for path in tracked}
    configs: dict[str, set[str]] = {}
    for path in sorted(tracked):
        parent, _, name = path.rpartition("/")
        if not name.lower().endswith(SOLUTION_SUFFIX):
            continue
        try:
            text = (worktree / path).read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        for project in SOLUTION_PROJECT.findall(text):
            if not project.lower().endswith("proj"):
                continue
            joined = posixpath.normpath(posixpath.join(parent, project.replace("\\", "/")))
            if joined == ".." or joined.startswith("../"):
                continue
            project_directory, _, project_file = joined.rpartition("/")
            stem = project_file.rsplit(".", 1)[0]
            for candidate in (f"packages.{stem}.config", NUGET_MANIFEST):
                config = by_lower.get(relative(project_directory or ".", candidate).lower())
                if config:
                    configs.setdefault(parent or ".", set()).add(config)
                    break
    return {directory: sorted(paths) for directory, paths in sorted(configs.items())}


def nuget_packages(worktree: Path, configs: list[str]) -> list[str]:
    """The `<id>.<version>` folder names that `configs` list, once each, ignoring case like NuGet.

    Raises ValueError naming a file that cannot be parsed, or that lists a package without id or
    version or whose id or version is not a plain ASCII folder name part (such as `..` or `Été`).
    """
    names: dict[str, str] = {}
    for config in configs:
        try:
            root = ElementTree.parse(worktree / config).getroot()
        except (OSError, ElementTree.ParseError) as exc:
            raise ValueError(f"{config} cannot be read: {exc}") from None
        for package in root.iter("package"):
            identifier, version = package.get("id"), package.get("version")
            if not identifier or not version:
                raise ValueError(f"{config} lists a package without an id or a version")
            # Windows strips trailing dots, so a version made only of dots or ending with one makes the
            # `<id>.<version>` name point at the packages folder itself or at another package's folder;
            # NuGet also forbids an id made only of dots or ending with one, so both parts are refused.
            plain = all(part.strip(".") and not part.endswith(".") for part in (identifier, version))
            if not NUGET_IDENTIFIER.fullmatch(identifier) or not NUGET_VERSION.fullmatch(version) or not plain:
                raise ValueError(f"{config} lists a package whose id or version is not a plain ASCII name: {identifier} {version}")
            name = f"{identifier}.{version}"
            names.setdefault(name.lower(), name)
    return sorted(names.values(), key=str.lower)


def package_folders(parent: Path) -> Callable[[str], Path | None]:
    """A lookup of the `<id>.<version>` folders of `parent` that ignores case like NuGet ids.

    It returns the folder under its real name, or None when `parent` has none. An exact name
    wins over another folder that differs from it only in case.
    """
    exact: set[str] = set()
    folded: dict[str, str] = {}
    if parent.is_dir():
        for child in sorted(parent.iterdir()):
            if child.is_dir():
                exact.add(child.name)
                folded.setdefault(child.name.lower(), child.name)

    def find(name: str) -> Path | None:
        real = name if name in exact else folded.get(name.lower())
        return parent / real if real else None

    return find


def relative(directory: str, name: str) -> str:
    return name if directory == "." else f"{directory}/{name}"


def is_link(path: Path) -> bool:
    """Whether `path` itself is a symbolic link or a junction, dangling or not."""
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return False
    junction_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    return stat.S_ISLNK(status.st_mode) or (junction_tag is not None and getattr(status, "st_reparse_tag", 0) == junction_tag)


def declares_dependencies(manifest: Path) -> bool:
    """Whether `manifest` names a dependency or workspaces; an unreadable one is assumed to."""
    try:
        content = json.loads(manifest.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return True
    return not isinstance(content, dict) or any(content.get(key) for key in DEPENDENCY_KEYS)


def local_dependencies(manifest: Path) -> list[str]:
    """The dependencies of `manifest` taken from a local path, such as `file:../shared` or `link:./lib`, in its
    dependency sections or in its `overrides`, `resolutions` or `pnpm.overrides`, however nested.

    npm links a local folder to the worktree that installs it, so a store entry
    shared with the other worktrees would hand them that worktree's source; a
    local tarball is blocked too, since the store fingerprint covers only the
    manifests, not the tarball's content.
    """
    try:
        content = json.loads(manifest.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if not isinstance(content, dict):
        return []
    names: list[str] = []

    def collect(section: object, depth: int = 0) -> None:
        if not isinstance(section, dict) or depth > 20:
            return
        for name, spec in section.items():
            if isinstance(spec, str) and LOCAL_SPEC.match(spec.strip()):
                names.append(name)
            collect(spec, depth + 1)

    pnpm = content.get("pnpm")
    for section in [*(content.get(key) for key in (*DEPENDENCY_KEYS, "overrides", "resolutions")), pnpm.get("overrides") if isinstance(pnpm, dict) else None]:
        collect(section)
    return sorted(set(names))


def install_command(directory: str, tracked: set[str], override: str | None) -> str:
    if override:
        return override
    for name, command in INSTALL_COMMANDS:
        if relative(directory, name) in tracked:
            return command
    return DEFAULT_INSTALL_COMMAND


def node_version() -> str:
    try:
        completed = run_bounded(["node", "--version"], timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return "none"
    return completed.stdout.strip() if completed.returncode == 0 else "none"


def package_manifests(directory: str, tracked: set[str]) -> list[str]:
    return [name for name in MANIFESTS if relative(directory, name) in tracked]


def pnpm_settings(directory: str, tracked: set[str]) -> str | None:
    """The tracked pnpm workspace file an install in `directory` reads: the nearest one there or above it."""
    parts = [] if directory == "." else directory.split("/")
    for depth in range(len(parts), -1, -1):
        path = relative("/".join(parts[:depth]) or ".", PNPM_WORKSPACE)
        if path in tracked:
            return path
    return None


def fingerprint(package: Path, manifests: list[str], command: str, node: str, settings: Path | None = None) -> str:
    digest = hashlib.sha256()
    for part in (f"command={command}", f"node={node}"):
        digest.update(part.encode("utf-8") + b"\0")
    for name in manifests:
        digest.update(name.encode("utf-8") + b"\0")
        digest.update((package / name).read_bytes() + b"\0")
    if settings:
        digest.update(PNPM_WORKSPACE.encode("utf-8") + b"\0")
        digest.update(settings.read_bytes() + b"\0")
    return digest.hexdigest()[:FINGERPRINT_LENGTH]


def nuget_fingerprint(packages: list[str]) -> str:
    """Fingerprint of a NuGet package set: the folder's content depends only on the packages, whatever fills it."""
    digest = hashlib.sha256(b"kind=nuget-packages\0")
    for name in packages:
        digest.update(name.lower().encode("utf-8") + b"\0")
    return digest.hexdigest()[:FINGERPRINT_LENGTH]


def entry_name(directory: str, print_: str, prefix: str = "") -> str:
    slug = "root" if directory == "." else re.sub(r"[^A-Za-z0-9._-]+", "-", directory.replace("/", "__"))
    return f"{prefix}{slug}-{print_}"


def points_to(link: Path, target: Path) -> bool:
    return target.exists() and os.path.normcase(os.path.realpath(link)) == os.path.normcase(os.path.realpath(target))


def lock_age(entry: Path) -> float | None:
    """Seconds since the entry's lock was taken, or None without a lock."""
    try:
        return max(0.0, time.time() - os.stat(entry / LOCK).st_mtime)
    except FileNotFoundError:
        return None


def entry_folder(entry: Path) -> str:
    """The dependency folder an entry holds: its marker's `folder`, else the one present, else `node_modules`."""
    try:
        metadata = json.loads((entry / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        metadata = None
    name = metadata.get("folder") if isinstance(metadata, dict) else None
    if name in DEPENDENCY_FOLDERS:
        return name
    return next((folder for folder in DEPENDENCY_FOLDERS if os.path.lexists(entry / folder)), DEPENDENCY_FOLDER)


def entry_complete(entry: Path, folder_name: str = DEPENDENCY_FOLDER) -> bool:
    folder = entry / folder_name
    marker = entry / MARKER
    if not marker.is_file() or is_link(folder) or not folder.is_dir():
        return False
    try:
        metadata = json.loads(marker.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return False
    if not isinstance(metadata, dict):
        return False
    if metadata.get("contentsMarker"):
        return (folder / CONTENTS_MARKER).is_file()
    return next(folder.iterdir(), None) is not None


def entry_candidates(store_entry: Path) -> list[Path]:
    """The entry, then its siblings, in the order an install tries them."""
    return [store_entry] + [store_entry.with_name(f"{store_entry.name}+{number}") for number in range(1, MAX_ALTERNATE_ENTRIES + 1)]


def resolve_entry(store_entry: Path, folder_name: str) -> Path:
    """The first complete one of the entry and its siblings, else the entry itself."""
    return next((candidate for candidate in entry_candidates(store_entry) if entry_complete(candidate, folder_name)), store_entry)


def workspace_packages(root: Path, tracked: set[str]) -> set[str]:
    """The tracked files of `root` that declare a workspace: a `package.json` with `workspaces`, a pnpm
    workspace file with `packages`. An unreadable pnpm workspace file is taken to declare one."""
    packages = set()
    for path in tracked:
        if path.rpartition("/")[2] != PNPM_WORKSPACE:
            continue
        try:
            text = (root / path).read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            packages.add(path)
            continue
        if PNPM_PACKAGES_RE.search(text):
            packages.add(path)
    for directory in package_directories(tracked):
        try:
            content = json.loads((root / directory / PACKAGE_MANIFEST).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(content, dict) and content.get("workspaces"):
            packages.add(relative(directory, PACKAGE_MANIFEST))
    return packages


def decided(entry: dict, decision: str, reason: str) -> dict:
    entry.update(decision=decision, reason=reason)
    return entry


def decide(worktree: Path, main: Path, store: Path, directory: str, tracked: set[str], override: str | None, named: bool, workspaces: list[str], node: str) -> dict:
    """The decision for the dependency folder of package directory `directory`."""
    package = worktree / directory
    entry = {"kind": "npm", "package": directory, "folder": relative(directory, DEPENDENCY_FOLDER)}
    if not declares_dependencies(package / PACKAGE_MANIFEST):
        return decided(entry, "skip", "the package.json declares no dependency")
    if workspaces:
        return decided(entry, "blocked", f"{', '.join(workspaces)}: declares workspaces; an install there writes outside the package, so this script never installs or links")
    if local := local_dependencies(package / PACKAGE_MANIFEST):
        return decided(entry, "blocked", f"the package.json takes {', '.join(local)} from a local path; npm links or unpacks it from the installing worktree's folder, so a shared store entry would hand other worktrees that copy, and this script never installs or links")
    command = install_command(directory, tracked, override)
    manifests = package_manifests(directory, tracked)
    pnpm = "pnpm" in command or "pnpm-lock.yaml" in manifests
    settings = pnpm_settings(directory, tracked) if pnpm else None
    if settings and not (worktree / settings).is_file():
        settings = None
    if settings:
        if pnpm_names_local_files((worktree / settings).read_text(encoding="utf-8-sig")):
            return decided(entry, "blocked", f"{settings} names local files, such as a `file:` override or a patch; the store fingerprint does not cover them, so this script never installs or links")
        entry["pnpmSettings"] = settings
    store_entry = store / entry_name(directory, fingerprint(package, manifests, command, node, worktree / settings if settings else None))
    entry.update(installCommand=command, manifests=manifests, storeEntry=str(store_entry))
    return decide_link(entry, worktree, main, store_entry, named)


def decide_nuget(worktree: Path, main: Path, store: Path, directory: str, configs: list[str], restore: str | None, named: bool) -> dict:
    """The decision for the NuGet `packages` folder of solution directory `directory`.

    Without `restore`, the entry is filled by copying the listed package
    folders from the main checkout's `packages` folder, so the decision is
    `blocked` when that folder lacks one of them: no NuGet restore runs unless
    `--restore-command` names it. When the main checkout lacks one of them but
    the worktree's own real folder holds every listed package and the store
    entry is incomplete, that folder is kept instead. A `packages` folder
    holding a tracked file is the repository's own content, never a restore
    folder, so it is skipped, as is a folder nothing shows is needed, before
    its configs are read.
    """
    entry = {"kind": "nuget", "package": directory, "folder": relative(directory, NUGET_FOLDER), "packagesConfigs": configs}
    if git(worktree, "ls-files", "-z", "--", entry["folder"]).strip("\0"):
        return decided(entry, "skip", "Git tracks files in this packages folder; it is not a restore folder")
    folder = worktree / entry["folder"]
    # Settled before the configs are read, so an unreadable config of an unneeded solution never blocks the run.
    if not (named or os.path.lexists(folder) or (main / entry["folder"]).is_dir()):
        return decided(entry, "skip", "nothing shows the package is needed; name it with --only")
    try:
        packages = nuget_packages(worktree, configs)
    except ValueError as exc:
        return decided(entry, "blocked", f"{exc}; fix the file, then rerun")
    if not packages:
        return decided(entry, "skip", "the packages.config files list no package")
    store_entry = store / entry_name(directory, nuget_fingerprint(packages), NUGET_ENTRY_PREFIX)
    entry.update(packages=packages, storeEntry=str(store_entry))
    blocker = None
    if restore:
        entry["installCommand"] = restore
    else:
        source = main / entry["folder"]
        entry["copySource"] = str(source)
        in_source, in_own = package_folders(source), package_folders(folder)
        missing = [name for name in packages if not in_source(name)]
        own_complete = folder.is_dir() and not is_link(folder) and all(in_own(name) for name in packages)
        if missing and own_complete and not entry_complete(resolve_entry(store_entry, NUGET_FOLDER), NUGET_FOLDER):
            return decided(entry, "skip", f"the worktree's own {entry['folder']} holds every listed package, which the main checkout lacks; it is kept")
        if missing:
            solution = next(iter(sorted(path.name for path in (worktree / directory).glob(f"*{SOLUTION_SUFFIX}"))), f"<solution>{SOLUTION_SUFFIX}")
            blocker = (
                f"the main checkout's {entry['folder']} lacks {', '.join(missing)}; restore them there, "
                f'or rerun with --only {directory} --restore-command "nuget restore {solution}"'
            )
    return decide_link(entry, worktree, main, store_entry, named, blocker)


def decide_link(entry: dict, worktree: Path, main: Path, store_entry: Path, named: bool, install_blocker: str | None = None) -> dict:
    """Decide how the folder of `entry` reaches `store_entry`; `install_blocker` blocks only a decision that must fill the entry."""
    folder = worktree / entry["folder"]
    name = folder.name
    store_entry = resolve_entry(store_entry, name)
    entry["storeEntry"] = str(store_entry)
    complete = entry_complete(store_entry, name)
    age = lock_age(store_entry)
    if not complete and age is not None and age < STALE_LOCK_SECONDS:
        return decided(entry, "blocked", "another process is installing this store entry; rerun once it finishes")
    linked = is_link(folder)
    if linked and complete and points_to(folder, store_entry / name):
        return decided(entry, "already-linked", "the folder already links to the store entry")
    own = os.path.lexists(folder) and not linked
    needed = named or linked or own or (main / entry["folder"]).is_dir()
    if not needed:
        return decided(entry, "skip", "nothing shows the package is needed; name it with --only")
    if not complete and install_blocker:
        return decided(entry, "blocked", install_blocker)
    entry["installEntry"] = not complete
    if linked:
        return decided(entry, "relink", "the folder links elsewhere; the link alone is deleted, then linked to the store entry")
    if own:
        return decided(entry, "replace-own-folder", "the worktree holds its own installed folder; it is replaced by a link to the store entry")
    if complete:
        return decided(entry, "link", "the store entry for these manifests is complete")
    return decided(entry, "install-store-then-link", "no complete store entry for these manifests")


def ensure_no_link(root: Path, folder: Path) -> None:
    """Refuse when `folder` or a directory between `root` and it is a link."""
    current = folder
    while True:
        if is_link(current):
            raise InstallRefused(f"{current} is a link; writing or deleting there would reach another folder")
        if current == root or current.parent == current:
            return
        current = current.parent


@contextmanager
def store_write_lock(root: Path, store: Path) -> Iterator[None]:
    """Keep the link scan, purge and install/link operations mutually exclusive for one repository store."""
    ensure_no_link(root, store)
    store.mkdir(parents=True, exist_ok=True)
    path = store / STORE_LOCK
    ensure_no_link(root, path)
    with path.open("a+b") as lock:
        try:
            lock.seek(0)
            if IS_WINDOWS:
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            contention = (errno.EACCES, errno.EDEADLK) if IS_WINDOWS else (errno.EAGAIN, errno.EWOULDBLOCK)
            if exc.errno not in contention:
                raise
            raise StoreBusy(f"{store} is busy; retry after the running dependency operation") from None
        yield


def delete_tree(path: Path, root: Path) -> None:
    """Delete the real folder `path` under `root`; links inside are deleted, never followed."""
    ensure_no_link(root, path)

    def retry_writable(function, target, _info):
        os.chmod(target, stat.S_IWRITE)
        function(target)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry_writable)
    else:
        shutil.rmtree(path, onerror=retry_writable)


def run_install(root: Path, package: Path, command: str, folder_name: str = DEPENDENCY_FOLDER, timeout: int = INSTALL_TIMEOUT_SECONDS) -> None:
    """Run `command` in `package` for at most `timeout` seconds, never through a link."""
    ensure_no_link(root, package / folder_name)
    try:
        completed = run_bounded(command, shell=True, cwd=package, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise LinkError(
            f"`{command}` failed in {package}: it did not finish within {timeout // 60} minutes; on a busy machine, rerun before starting a"
            f" Docker stack or tests, with `--install-timeout-minutes` up to {MAX_INSTALL_TIMEOUT_MINUTES}"
        ) from exc
    except OSError as exc:
        raise LinkError(f"`{command}` failed in {package}: {exc}") from exc
    if completed.returncode != 0:
        tail = "\n".join((completed.stdout + completed.stderr).splitlines()[-OUTPUT_TAIL_LINES:])
        raise LinkError(f"`{command}` exited with {completed.returncode} in {package}:\n{tail}")


def create_link(link: Path, target: Path) -> None:
    if IS_WINDOWS:
        import _winapi

        try:
            _winapi.CreateJunction(str(target), str(link))
        except OSError as error:
            raise LinkError(f"junction {link} failed: {error}") from error
    else:
        os.symlink(target, link, target_is_directory=True)
    if not points_to(link, target):
        raise LinkError(f"{link} does not link to {target} after its creation")


def remove_link(link: Path) -> None:
    """Delete the link itself, never its target's content."""
    if not is_link(link):
        raise InstallRefused(f"{link} is not a link; refusing to delete it")
    if IS_WINDOWS:
        try:
            os.rmdir(link)
        except OSError:
            pass
    else:
        os.unlink(link)
    if os.path.lexists(link):
        raise LinkError(f"{link} still exists after deleting the link")


def guard_token(guard: Path) -> str | None:
    """The token a takeover guard holds; None when it is gone or cannot be opened."""
    try:
        return guard.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return None


def guard_age(guard: Path) -> float | None:
    """Seconds since the takeover guard was written; None when it is gone."""
    try:
        return time.time() - os.stat(guard).st_mtime
    except FileNotFoundError:
        return None


def delete_guard(guard: Path, token: str) -> None:
    """Delete the takeover guard only while it still holds `token`: another process may have replaced it.

    On Windows another process using the guard keeps it from being read or
    deleted for a moment: a few short retries follow, and a guard still held is
    left to turn stale rather than failing the install.
    """
    for _attempt in range(GUARD_DELETE_ATTEMPTS):
        current = guard_token(guard)
        try:
            if current == token:
                guard.unlink(missing_ok=True)
                return
            if current is not None or not guard.exists():
                return
        except PermissionError:
            pass
        time.sleep(GUARD_DELETE_PAUSE_SECONDS)


def replace_stale_lock(store_entry: Path) -> bool:
    """Delete a stale lock while holding the takeover guard; False when another process holds the guard.

    The age is read again under the guard: a process that saw the old lock
    before another one replaced it finds the fresh lock and keeps it. The guard
    holds a token of its creator, and a guard is deleted only while it holds
    the token its deleter created or read, so a process deletes a guard that
    another one took meanwhile only if that happens between its read and its
    deletion, or if both are empty, as one an older version or a crash before
    the write leaves. Only a guard that is stale both before and after its read is read
    and deleted.
    """
    guard = store_entry / TAKEOVER
    token = os.urandom(16).hex()
    try:
        descriptor = os.open(guard, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        age = guard_age(guard)
        if age is None:
            return True
        if age < STALE_TAKEOVER_SECONDS:
            return False
        stale_token = guard_token(guard)
        age = guard_age(guard)
        if age is None:
            return True
        if stale_token is None or age < STALE_TAKEOVER_SECONDS:
            return False
        # A process died while holding the guard; the next attempt takes it.
        delete_guard(guard, stale_token)
        return True
    try:
        os.write(descriptor, token.encode("ascii"))
        age = lock_age(store_entry)
        if age is not None and age >= STALE_LOCK_SECONDS:
            (store_entry / LOCK).unlink(missing_ok=True)
        return True
    finally:
        os.close(descriptor)
        delete_guard(guard, token)


def take_lock(store_entry: Path) -> None:
    """Create the entry's lock; a lock older than three hours is left by a dead run and replaced."""
    # A stale guard and a stale lock take one attempt each before the lock can be created, and a
    # stale guard whose deletion another process held off one more.
    for _attempt in range(4):
        try:
            descriptor = os.open(store_entry / LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            age = lock_age(store_entry)
            if age is None or (age >= STALE_LOCK_SECONDS and replace_stale_lock(store_entry)):
                continue
            raise LinkError("another process is installing this store entry; rerun once it finishes") from None
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"pid": os.getpid(), "startedAt": datetime.now(timezone.utc).isoformat()}))
        return
    raise LinkError("the store entry's lock could not be taken")


def clear_entry(store: Path, store_entry: Path) -> None:
    """Delete what an interrupted install left in the entry, except the lock."""
    for child in store_entry.iterdir():
        if child.name in (LOCK, TAKEOVER):
            continue
        if is_link(child):
            remove_link(child)
        elif child.is_dir():
            delete_tree(child, store)
        else:
            child.unlink()


def copy_packages(source: Path, target: Path, packages: list[str]) -> None:
    """Copy the listed `<id>.<version>` folders of the main checkout's packages folder into `target`, links inside copied as links.

    Each copy keeps the casing of its source folder, which the projects' hint paths name.
    """
    target.mkdir()
    find = package_folders(source)
    for name in packages:
        origin = find(name)
        if not origin:
            raise LinkError(f"{source / name} is missing; restore it in the main checkout or rerun with --restore-command")
        shutil.copytree(origin, target / origin.name, symlinks=True)


def install_entry(store: Path, worktree: Path, entry: dict) -> bool:
    """Fill the store entry of `entry`, then mark it complete.

    An install command runs in the worktree's package folder, where its
    lifecycle scripts find the repository's files, and its result moves into
    the entry; a NuGet entry without a command copies its packages from the
    main checkout instead. The lock is taken before anything is read or
    deleted, so two processes never fill the same entry. When the leftovers of
    an interrupted install cannot be deleted, the next sibling entry is used,
    and `entry["storeEntry"]` names the entry used. Returns False when another
    process completed the entry meanwhile and nothing was installed.
    """
    package = worktree / entry["package"]
    name = Path(entry["folder"]).name
    busy = []
    for store_entry in entry_candidates(Path(entry["storeEntry"])):
        store_entry.mkdir(parents=True, exist_ok=True)
        ensure_no_link(store, store_entry)
        try:
            take_lock(store_entry)
        except LinkError as exc:
            # A sibling locked by another run, possibly a dead one, is left alone; the next sibling is tried.
            busy.append(f"{store_entry}: {exc}")
            continue
        try:
            if entry_complete(store_entry, name):
                entry["storeEntry"] = str(store_entry)
                return False
            try:
                clear_entry(store, store_entry)
            except OSError as exc:
                # A running process holds a leftover file, so this entry stays incomplete; the next sibling is tried.
                busy.append(f"{store_entry}: {exc}")
                continue
            entry["storeEntry"] = str(store_entry)
            fill_entry(store_entry, worktree, package, name, entry)
            return True
        finally:
            (store_entry / LOCK).unlink(missing_ok=True)
    raise LinkError("no store entry for these manifests can be locked and cleared; stop the processes holding their files, then rerun: " + "; ".join(busy))


def refuse_links_to_other_entries(store_entry: Path, folder: Path) -> None:
    """Refuse an installed `folder` whose packages link into the store outside their own entry."""
    store = Path(os.path.realpath(store_entry.parent.parent))
    own = Path(os.path.realpath(store_entry))
    for child in folder.iterdir():
        for package in child.iterdir() if child.name.startswith("@") and not is_link(child) else (child,):
            target = Path(os.path.realpath(package))
            if is_link(package) and target.is_relative_to(store) and not target.is_relative_to(own):
                raise LinkError(f"{package} links to {target}, outside its store entry")


def fill_entry(store_entry: Path, worktree: Path, package: Path, name: str, entry: dict) -> None:
    """Install or copy the dependency folder into the cleared, locked `store_entry`, then mark it complete."""
    if entry.get("copySource"):
        copy_packages(Path(entry["copySource"]), store_entry / name, entry["packages"])
    else:
        command = entry["installCommand"]
        folder = package / name
        if os.path.lexists(folder):
            raise LinkError(f"{folder} exists; the install needs it absent")
        run_install(worktree, package, command, name, entry.get("installTimeoutSeconds", INSTALL_TIMEOUT_SECONDS))
        if is_link(folder) or not folder.is_dir():
            raise LinkError(f"`{command}` did not create {folder}")
        shutil.move(str(folder), str(store_entry / name))
        refuse_links_to_other_entries(store_entry, store_entry / name)
    for manifest in entry.get("manifests", []):
        shutil.copyfile(package / manifest, store_entry / manifest)
    if entry.get("pnpmSettings"):
        shutil.copyfile(worktree / entry["pnpmSettings"], store_entry / PNPM_WORKSPACE)
    (store_entry / name / CONTENTS_MARKER).touch()
    marker = {
        "folder": name,
        "command": entry.get("installCommand"),
        "manifests": entry.get("manifests", []),
        "source": entry.get("copySource") or str(package),
        "completedAt": datetime.now(timezone.utc).isoformat(),
        "contentsMarker": True,
    }
    if "packages" in entry:
        marker["packages"] = entry["packages"]
    (store_entry / MARKER).write_text(json.dumps(marker, indent=2), encoding="utf-8")


def apply_entry(worktree: Path, store: Path, entry: dict) -> None:
    """Carry out the decision of `entry` and record its `result`."""
    decision = entry["decision"]
    if decision in ("skip", "already-linked", "blocked"):
        entry["result"] = {"skip": "skipped", "already-linked": "unchanged", "blocked": "blocked"}[decision]
        return
    folder = worktree / entry["folder"]
    aside = None
    previous = None
    try:
        ensure_no_link(worktree, folder.parent)
        if decision == "relink":
            previous = Path(os.path.realpath(folder))
            remove_link(folder)
        elif decision == "replace-own-folder":
            ensure_no_link(worktree, folder)
            aside = folder.with_name(f"{folder.name}.agent-deps-old-{os.getpid()}")
            # A rename fails at once, changing nothing, when a running process holds a file of the folder.
            os.rename(folder, aside)
        installed = install_entry(store, worktree, entry) if entry.get("installEntry") else False
        # The install may have used a sibling entry.
        create_link(folder, Path(entry["storeEntry"]) / folder.name)
        previous = None
        if aside is not None:
            delete_tree(aside, worktree)
            aside = None
        entry["result"] = {"relink": "relinked", "replace-own-folder": "replaced-and-linked"}.get(decision, "linked")
        if installed:
            entry["result"] = "installed-store-and-" + entry["result"]
    except InstallRefused as exc:
        entry.update(result="refused", error=str(exc))
    except (LinkError, OSError) as exc:
        entry.update(result="failed", error=str(exc))
    finally:
        try:
            restore = previous if previous is not None and previous.is_dir() else None
            if restore is not None or (aside is not None and os.path.lexists(aside)):
                # A partial install left in the folder's place is deleted first.
                if os.path.lexists(folder) and not is_link(folder):
                    delete_tree(folder, worktree)
                if not os.path.lexists(folder):
                    if restore is not None:
                        # A failed relink keeps the worktree's working link.
                        create_link(folder, restore)
                    else:
                        # Give the worktree its own folder back.
                        os.rename(aside, folder)
        except (InstallRefused, LinkError, OSError) as exc:
            entry.update(result="failed", error=f"{entry.get('error', '')}; restoring the folder failed: {exc}".lstrip("; "))


def same_path(first: Path | str, second: Path | str) -> bool:
    return os.path.normcase(os.path.realpath(first)) == os.path.normcase(os.path.realpath(second))


def recorded_checkouts(store: Path) -> list[Path]:
    file = store / CHECKOUTS
    if not file.is_file():
        return []
    return [Path(line) for line in file.read_text(encoding="utf-8").splitlines() if line.strip()]


def record_checkout(store: Path, main: Path) -> None:
    """List `main` in the store folder, so a purge from another clone still sees its worktrees' links."""
    store.mkdir(parents=True, exist_ok=True)
    ensure_no_link(store.parent, store)
    if any(same_path(known, main) for known in recorded_checkouts(store)):
        return
    with open(store / CHECKOUTS, "a", encoding="utf-8") as handle:
        handle.write(f"{main}\n")


def build_report(command: str, worktree: Path, only: list[str], override: str | None, root: Path, restore: str | None = None, install_timeout: int = INSTALL_TIMEOUT_SECONDS) -> dict:
    main = main_checkout(worktree)
    store = root / repository_name(main)
    tracked = tracked_paths(worktree)
    directories = package_directories(tracked)
    npm_directories = set(directories)
    solutions = nuget_solutions(worktree, tracked)
    wanted = {path.replace("\\", "/").strip("/") or "." for path in only}
    if wanted:
        unknown = sorted(wanted - set(directories) - set(solutions))
        if unknown:
            raise LinkError(f"no tracked package.json, or solution with a tracked packages.config, in: {', '.join(unknown)}")
        directories = [directory for directory in directories if directory in wanted]
        solutions = {directory: configs for directory, configs in solutions.items() if directory in wanted}
    workspaces = sorted(workspace_packages(worktree, tracked))
    node = node_version()
    with store_write_lock(root, store) if command == "apply" else nullcontext():
        folders = [decide(worktree, main, store, directory, tracked, override, directory in wanted, workspaces, node) for directory in directories]
        # `--install-command` is npm's and never reaches a NuGet folder; `--restore-command` is NuGet's. A directory that is
        # both an npm package and a solution, named by `--only` without a restore command, names its npm package only.
        folders += [
            decide_nuget(worktree, main, store, directory, configs, restore, directory in wanted and (bool(restore) or directory not in npm_directories))
            for directory, configs in solutions.items()
        ]
        if command == "apply":
            record_checkout(store, main)
            for entry in folders:
                entry["installTimeoutSeconds"] = install_timeout
                apply_entry(worktree, root, entry)
    outcome_key = "result" if command == "apply" else "decision"
    return {
        "command": command,
        "worktree": str(worktree),
        "mainCheckout": str(main),
        "store": str(store),
        "node": node,
        "ok": all(entry[outcome_key] not in FAILED_RESULTS for entry in folders),
        "folders": folders,
    }


def worktree_paths(checkout: Path) -> list[Path]:
    listed = git(checkout, "worktree", "list", "--porcelain", "-z")
    return [Path(field[len("worktree "):]) for field in listed.split("\0") if field.startswith("worktree ")]


def nested_dependency_links(folder: Path) -> Iterator[Path]:
    """Find dependency links inside a directory Git listed as one ignored or untracked path."""
    if is_link(folder):
        return
    with os.scandir(folder) as entries:
        for entry in entries:
            path = Path(entry.path)
            if entry.name in DEPENDENCY_FOLDERS and is_link(path):
                yield path
            # A real `packages` folder can be a monorepo's package parent, so only a real `node_modules` is not entered.
            elif entry.name != DEPENDENCY_FOLDER and entry.is_dir(follow_symlinks=False):
                yield from nested_dependency_links(path)


def linked_targets(worktree: Path) -> dict[str, str] | None:
    """Real paths of every dependency-folder link of `worktree`, mapped to the link.

    Count tracked package folders and ignored or untracked paths, including
    children of directories Git reports as a single path. None when the
    worktree cannot be inspected.
    """
    candidates = set()
    try:
        tracked = tracked_paths(worktree)
        candidates.update(worktree / directory / DEPENDENCY_FOLDER for directory in package_directories(tracked))
        candidates.update(worktree / directory / NUGET_FOLDER for directory in nuget_solutions(worktree, tracked))
        ignored = git(worktree, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory")
        untracked = git(worktree, "ls-files", "-z", "--others", "--exclude-standard", "--directory")
        for name in set(ignored.split("\0") + untracked.split("\0")) - {""}:
            path = worktree / name.rstrip("/")
            if path.name in DEPENDENCY_FOLDERS and is_link(path):
                candidates.add(path)
            elif path.name != DEPENDENCY_FOLDER and name.endswith("/"):
                candidates.update(nested_dependency_links(path))
        return {os.path.normcase(os.path.realpath(folder)): str(folder) for folder in sorted(candidates) if is_link(folder)}
    except (LinkError, OSError):
        return None


def store_entries(store: Path, checkouts: list[Path], root: Path, apply: bool, min_age_hours: float) -> list[dict]:
    """Inspect every clone of this store before purging an unreferenced entry."""
    now, rows = time.time(), []
    # Clones that linked a worktree here count even when the caller did not name them.
    unreadable = []
    for known in recorded_checkouts(store):
        if any(same_path(known, checkout) for checkout in checkouts):
            continue
        if known.is_dir():
            checkouts.append(known)
        elif not Path(known.anchor or ".").exists():
            # A clone on a drive that is not mounted now may still link to entries.
            unreadable.append(str(known))
    references: dict[str, list[str]] = {}
    for checkout in checkouts:
        try:
            worktrees = worktree_paths(checkout)
        except LinkError:
            unreadable.append(str(checkout))
            continue
        for worktree in worktrees:
            if not worktree.is_dir():
                unreadable.append(str(worktree))
                continue
            found = linked_targets(worktree)
            if found is None:
                unreadable.append(str(worktree))
                continue
            for real, link in found.items():
                references.setdefault(real, []).append(link)
    entries = sorted(
        path for path in store.iterdir() if ENTRY_NAME.fullmatch(path.name) and not is_link(path) and path.is_dir()
    )
    for store_entry in entries:
        folder_name = entry_folder(store_entry)
        real = os.path.normcase(os.path.realpath(store_entry / folder_name))
        users = references.get(real, [])
        complete = entry_complete(store_entry, folder_name)
        stamp = store_entry / (MARKER if complete else LOCK)
        age_hours = (now - (stamp if stamp.exists() else store_entry).stat().st_mtime) / 3600
        lock_seconds = lock_age(store_entry)
        locked = lock_seconds is not None and lock_seconds < STALE_LOCK_SECONDS
        row = {"entry": str(store_entry), "complete": complete, "linkedBy": users, "ageHours": round(age_hours, 2)}
        if users:
            row["decision"] = "keep"
        elif unreadable:
            # A clone whose worktrees cannot be listed may link to any entry.
            row.update(decision="keep-unverified", unreadable=unreadable)
        elif locked:
            row["decision"] = "keep-installing"
        elif age_hours < min_age_hours:
            row["decision"] = "keep-recent"
        else:
            row["decision"] = "purge"
            if apply:
                try:
                    delete_tree(store_entry, root)
                    row["result"] = "purged"
                except (InstallRefused, OSError) as exc:
                    row.update(result="failed", error=str(exc))
        rows.append(row)
    return rows


def build_store_report(repositories: list[Path], root: Path, apply: bool, min_age_hours: float) -> dict:
    """Collect the links of every worktree of every checkout that shares a store folder before purging any entry of it."""
    rows = []
    groups: dict[Path, list[Path]] = {}
    for checkout in repositories:
        groups.setdefault(root / repository_name(checkout), []).append(checkout)
    for store, checkouts in groups.items():
        if not store.is_dir():
            continue
        with store_write_lock(root, store) if apply else nullcontext():
            rows.extend(store_entries(store, checkouts, root, apply, min_age_hours))
    checked = [str(checkout) for checkouts in groups.values() for checkout in checkouts]
    ok = all(row.get("result") != "failed" for row in rows)
    return {"command": "store", "store": str(root), "apply": apply, "ok": ok, "checkouts": checked, "entries": rows}


def install_minutes(text: str) -> int:
    minutes = int(text)
    if not 1 <= minutes <= MAX_INSTALL_TIMEOUT_MINUTES:
        raise argparse.ArgumentTypeError(f"must be 1 to {MAX_INSTALL_TIMEOUT_MINUTES} minutes, below the age at which a lock counts as abandoned")
    return minutes


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, text in (("plan", "report the decisions without changing anything"), ("apply", "carry out the decisions")):
        subparser = subparsers.add_parser(name, help=text)
        subparser.add_argument("--worktree", type=Path, required=True, help="the linked task worktree")
        subparser.add_argument("--only", action="append", default=[], help="a package directory relative to the worktree root (repeatable; `.` for the root)")
        subparser.add_argument("--install-command", help="replaces the npm install command chosen from the tracked lock file")
        subparser.add_argument("--restore-command", help="fills each selected solution's NuGet packages folder by running this command in the worktree's solution folder instead of copying from the main checkout")
        subparser.add_argument(
            "--install-timeout-minutes", type=install_minutes, default=INSTALL_TIMEOUT_SECONDS // 60, metavar="MINUTES",
            help=f"stops each install after this long (default {INSTALL_TIMEOUT_SECONDS // 60}, at most {MAX_INSTALL_TIMEOUT_MINUTES}); raise it on a busy machine; until it ends, other runs that write to the same repository's store stop as busy",
        )
        subparser.add_argument("--store-root", type=Path, help=f"dependency store (default ${STORE_ENVIRONMENT}, else %%USERPROFILE%%\\.agent-deps)")
    store = subparsers.add_parser("store", help="list the store entries of repositories and purge the unreferenced ones")
    store.add_argument("--repository", action="append", type=Path, required=True, help="a checkout of the repository (repeatable)")
    store.add_argument("--apply", action="store_true", help="delete the entries that no worktree links to")
    store.add_argument("--min-age-hours", type=float, default=1.0, help="keep entries completed or locked more recently (default 1)")
    store.add_argument("--store-root", type=Path, help=f"dependency store (default ${STORE_ENVIRONMENT}, else %%USERPROFILE%%\\.agent-deps)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = store_root(args.store_root)
    try:
        if args.command == "store":
            report = build_store_report([path.resolve() for path in args.repository], root, args.apply, args.min_age_hours)
        else:
            report = build_report(args.command, args.worktree.resolve(), args.only, args.install_command, root, args.restore_command, args.install_timeout_minutes * 60)
    except StoreBusy as exc:
        print(f"link_worktree_dependencies: {exc}", file=sys.stderr)
        return 1
    except (LinkError, InstallRefused, OSError) as exc:
        print(f"link_worktree_dependencies: {exc}", file=sys.stderr)
        return 2
    # ASCII escapes keep the report printable on a console code page that lacks a path's characters.
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
