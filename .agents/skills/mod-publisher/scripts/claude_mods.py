#!/usr/bin/env python3
"""Stage, check, install, and edit the Claude Code mods that Agent Context publishes.

Agent Context is a folder marketplace: ``.claude-plugin/marketplace.json`` at the
repository root lists each mod, whose files live in ``claude-mods/<mod>/``.
Claude Code reads a mod installed from a folder marketplace from that folder
itself, so registering the user's main checkout keeps every installed mod at the
commit that checkout holds, after ``/reload-plugins``.

The entry whose ``source`` is ``./`` is the skills plugin: the repository root,
with ``.claude-plugin/plugin.json``, delivers the Agent Context skills to people
who install it from the GitHub marketplace. A machine with the setup already
gets those skills, so ``install`` leaves that plugin alone.

Subcommands:

- ``stage <mod-folder>``: copy a mod into ``claude-mods/<name>/`` without the
  files the engine writes into a loaded mod, and add or update its marketplace
  entry.
- ``check``: the marketplace and ``claude-mods/`` agree, no generated file would
  be published, and ``claude plugin validate`` and ``claude plugin test`` pass.
  Mods without a test file are listed under ``untested``.
- ``install``: register the main checkout as the ``agent-context`` marketplace
  and install each listed mod, not the skills plugin, at the user scope. ``--repoint`` moves a
  marketplace of that name that points elsewhere. It never removes a marketplace,
  uninstalls a mod, or updates one: a mod loaded from another folder, or an
  installed copy at another version than the checkout's, is ``stale`` with the
  ``claude plugin update`` command that fixes it.
- ``edit <mod> --to <mods-folder>``: copy a published mod into a session's mods
  folder to change it with hot reloading.
- ``release-workflow <mod-repository>``: write the GitHub Actions workflow that
  releases a mod published from its own repository: a push to ``main`` that
  changes the ``version`` of ``.claude-plugin/plugin.json`` validates and tests
  the mod, then creates the tag ``v<version>`` and its GitHub Release.

The Claude Code CLI is ``--claude``, then ``CLAUDE_CLI``, then ``claude`` on
``PATH``, then the newest CLI the Windows desktop app bundles under
``%APPDATA%\\Claude\\claude-code\\<version>\\<build>\\claude.exe`` or, for its
Microsoft Store install,
``%LOCALAPPDATA%\\Claude-Data\\<profile>\\claude-code\\<version>\\<build>\\claude.exe``.

Every command prints one JSON report, without the credentials of any URL (an SSH
URL keeps its user name), since a Git marketplace URL can carry a token. Exit status: 0 on success, 1 when
the command found problems or refused, 2 on invalid arguments, a missing CLI, or
a failed Git or CLI call.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Mapping, Sequence

# The skill carries a generated copy of the canonical bounded runner.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_context_command_helpers import is_link_or_junction, run_captured  # noqa: E402


MARKETPLACE_NAME = "agent-context"
MARKETPLACE_FILE = Path(".claude-plugin") / "marketplace.json"
PLUGIN_MANIFEST = Path(".claude-plugin") / "plugin.json"
MODS_DIR = "claude-mods"
SKILLS_DIR = Path(".agents") / "skills"
SKILLS_PLUGIN_SOURCES = frozenset({"./", "."})
DEFAULT_OWNER = "WBLD4A"
NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
VERSION_RE = re.compile(r"\d+(?:\.\d+)*")
TEST_SUFFIXES = (".test.ts", ".test.tsx")
# Names never copied from a mod folder: version-control data, environment and secret files, dependency, cache, and OS litter.
IGNORED_NAMES = frozenset(
    {"node_modules", "__pycache__", ".DS_Store", "Thumbs.db", ".git", ".hg", ".svn", ".env", ".envrc"}
)
OUTPUT_TAIL_LINES = 40
# A failed test's details stand above its `(fail)` line, so a failed run keeps more lines,
# without the passed tests when it names a failed one.
FAILED_OUTPUT_TAIL_LINES = 200
PASSED_TEST = "(pass) "
FAILED_TEST = "(fail) "
# The ``userinfo@`` of a ``scheme://`` URL, up to the last ``@`` before the path: a
# Git source can carry a user name and a token or password there. The scheme is
# bounded, so a long dotted run is scanned in linear time, and it needs no word
# boundary, so a URL glued to a word, as in ``x_https://``, is redacted too; a
# ``://`` whose scheme the bound does not reach still loses the userinfo after it.
URL_USERINFO_RE = re.compile(r"(?i)((?:[a-z][a-z0-9+.-]{0,31})?://)([^/?#\s]*)@")
RELEASE_TEMPLATE = Path(__file__).resolve().parent.parent / "assets" / "release-workflow.yml"
RELEASE_WORKFLOW = Path(".github") / "workflows" / "release.yml"
RELEASE_CLI_VERSION = "2.1.319"
SEMVER_RE = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?")
REPOSITORY_RE = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
GITHUB_REMOTE_RE = re.compile(r"github\.com[:/]([A-Za-z0-9-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?$")
CREDENTIALS_NOTE = (
    "the previous source's URL carried credentials, left out of this report: revoke them, and if you register "
    "that source again, leave them out of the URL and sign in with `gh auth login` or a Git credential helper"
)

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess]


class CommandError(RuntimeError):
    """A tool, Git, or argument failure that leaves the command unable to decide (exit 2)."""


class Refused(RuntimeError):
    """A refusal or a precondition the command will not work around (exit 1)."""


def run_process(args: Sequence[str]) -> subprocess.CompletedProcess:
    """Run a command without a console prompt; the CLI must never wait for input."""
    try:
        return run_captured(
            list(args),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            check=False,
            # Publication can build and upload a release; allow a longer finite budget.
            timeout=900,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CommandError(f"cannot run {args[0]}: {error}") from error


def is_generated(relative: Path) -> bool:
    """Whether a path inside a mod folder is engine output or litter, never mod source.

    Loading a mod from a watched folder makes the engine write the mod's
    ``tsconfig.json`` and ``.claude-plugin/types/``; both are rebuilt on load.
    """
    parts = relative.parts
    if not parts or any(part in IGNORED_NAMES or part.startswith(".env.") for part in parts):
        return True
    return parts == ("tsconfig.json",) or parts[:2] == (".claude-plugin", "types")


def mod_files(folder: Path) -> list[Path]:
    """The mod's source files relative to its folder, sorted, without generated ones.

    A symbolic link or a Windows junction among the source is refused before the
    walk enters it: copying it would publish the file or folder it points to,
    which may lie outside the mod. A generated folder is not entered either.
    """
    files = []
    pending = [folder]
    while pending:
        current = pending.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                path = Path(entry.path)
                relative = path.relative_to(folder)
                if is_generated(relative):
                    continue
                if path.is_symlink() or is_link_or_junction(path):
                    raise Refused(f"{path} is a symbolic link or junction; replace it with the file or folder it points to before publishing")
                if entry.is_dir(follow_symlinks=False):
                    pending.append(path)
                elif entry.is_file(follow_symlinks=False):
                    files.append(relative)
    return sorted(files)


def read_json(path: Path) -> object:
    """Parse a UTF-8 JSON file, accepting a byte-order mark; a bad file is a refusal."""
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise Refused(f"cannot read {path}: {error}") from error


def write_json(path: Path, data: object) -> None:
    """Write JSON as the repository stores it: two-space indent, LF, final newline."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def read_plugin_name(folder: Path) -> tuple[str, dict]:
    """The validated ``name`` of the mod in ``folder`` and its whole manifest."""
    manifest_path = folder / PLUGIN_MANIFEST
    if not manifest_path.is_file():
        raise Refused(f"{folder} has no {PLUGIN_MANIFEST.as_posix()}")
    manifest = read_json(manifest_path)
    if not isinstance(manifest, dict):
        raise Refused(f"{manifest_path} is not a JSON object")
    name = manifest.get("name")
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise Refused(f"{manifest_path}: name {name!r} is not lowercase kebab-case")
    return name, manifest


def entry_source(name: str) -> str:
    """The marketplace ``source`` of a mod: relative, so Claude Code reads the folder itself."""
    return f"./{MODS_DIR}/{name}"


def is_external_source(source: object) -> bool:
    """Whether a marketplace ``source`` names a GitHub repository that holds the mod itself.

    Such a mod is published and tested in its own repository, so it has no
    ``claude-mods/<mod>/`` folder here.
    """
    return isinstance(source, dict) and source.get("source") == "github" and isinstance(source.get("repo"), str)


def is_skills_plugin_source(source: object) -> bool:
    """Whether a marketplace ``source`` is the repository root, the plugin that carries the skills."""
    return isinstance(source, str) and source in SKILLS_PLUGIN_SOURCES


def refuse_external(marketplace: object, name: str) -> None:
    """Refuse to stage or edit ``name`` when its entry names its own GitHub repository or the skills plugin."""
    plugins = marketplace.get("plugins") if isinstance(marketplace, dict) else None
    for plugin in plugins if isinstance(plugins, list) else []:
        if not isinstance(plugin, dict) or plugin.get("name") != name:
            continue
        if is_external_source(plugin.get("source")):
            repo = plugin["source"]["repo"]
            raise Refused(
                f"{name} lives in the GitHub repository {repo}, not in {MODS_DIR}/{name}/; "
                f"change and test it in {repo}, whose marketplace entry here already points at it"
            )
        if is_skills_plugin_source(plugin.get("source")):
            raise Refused(
                f"{name} is the skills plugin at the repository root, not a mod; "
                f"change its skills under {SKILLS_DIR.as_posix()}/ and its manifest in {PLUGIN_MANIFEST.as_posix()}"
            )


def skill_roots(root: Path) -> list[str]:
    """Every folder that directly holds skill folders, as a plugin ``skills`` path such as ``./.agents/skills/``.

    Skills live in ``.agents/skills/<skill>/`` or ``.agents/skills/repositories/<owner>__<repository>/<skill>/``;
    a ``SKILL.md`` deeper inside a skill is one of its files, not another skill.
    """
    skills = root / SKILLS_DIR
    containers = [skills, *sorted(path for path in (skills / "repositories").glob("*") if path.is_dir())]
    folders = [folder for folder in containers if any(folder.glob("*/SKILL.md"))]
    return sorted(f"./{folder.relative_to(root).as_posix()}/" for folder in folders)


def check_skills_plugin(root: Path, name: str) -> list[str]:
    """Problems of the root plugin: its manifest names ``name`` and its ``skills`` cover every skill folder."""
    try:
        manifest_name, manifest = read_plugin_name(root)
    except Refused as error:
        return [str(error)]
    problems = []
    if manifest_name != name:
        problems.append(f"{name}: {PLUGIN_MANIFEST.as_posix()} names {manifest_name}")
    declared = manifest.get("skills")
    declared = [declared] if isinstance(declared, str) else declared
    if not isinstance(declared, list) or not all(isinstance(path, str) for path in declared):
        return [*problems, f"{name}: {PLUGIN_MANIFEST.as_posix()} skills must list the skill folders"]
    normalized = {path.rstrip("/") + "/" for path in declared}
    problems.extend(
        f"{name}: skills path {path} does not exist" for path in sorted(normalized) if not (root / path).is_dir()
    )
    problems.extend(
        f"{name}: skills must list {path}, which holds skills" for path in skill_roots(root) if path not in normalized
    )
    if (root / MODS_DIR / name).exists():
        problems.append(f"{name}: is the repository root, so {MODS_DIR}/{name} must not exist")
    return problems


def replace_folder(source: Path, files: Sequence[Path], target: Path) -> None:
    """Make ``target`` hold exactly ``files`` of ``source``, keeping the old ``target`` when the copy fails.

    The files go to a hidden sibling folder first; only a complete copy is
    swapped into place, and the previous folder comes back when the swap fails.
    """
    staging = target.with_name(f".{target.name}.staging")
    previous = target.with_name(f".{target.name}.previous")
    for leftover in (staging, previous):
        if leftover.exists():
            shutil.rmtree(leftover)
    try:
        for relative in files:
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / relative, destination)
        staging.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        shutil.rmtree(staging, ignore_errors=True)
        raise CommandError(f"cannot copy {source} to {target}, which is left as it was: {error}") from error
    try:
        if target.exists():
            target.rename(previous)
        staging.rename(target)
    except OSError as error:
        if previous.exists() and not target.exists():
            previous.rename(target)
        shutil.rmtree(staging, ignore_errors=True)
        raise CommandError(f"cannot replace {target}, which is left as it was: {error}") from error
    shutil.rmtree(previous, ignore_errors=True)


def stage(source: Path, root: Path) -> dict:
    """Replace ``claude-mods/<name>/`` with the mod in ``source`` and upsert its entry.

    The target is replaced whole, so a file deleted from the mod disappears from
    the published copy too. The marketplace file is created on first use.
    """
    name, manifest = read_plugin_name(source)
    target = root / MODS_DIR / name
    if source.resolve() == target.resolve() or target.resolve() in source.resolve().parents:
        raise Refused(f"{source} is already the published folder of {name}, or lies inside it")
    marketplace_path = root / MARKETPLACE_FILE
    marketplace = (
        read_json(marketplace_path)
        if marketplace_path.is_file()
        else {"name": MARKETPLACE_NAME, "owner": {"name": DEFAULT_OWNER}, "plugins": []}
    )
    if not isinstance(marketplace, dict) or marketplace.get("name") != MARKETPLACE_NAME:
        raise Refused(f"{marketplace_path} is not the {MARKETPLACE_NAME} marketplace")
    plugins = marketplace.get("plugins")
    if not isinstance(plugins, list):
        raise Refused(f"{marketplace_path}: plugins is not a list")
    refuse_external(marketplace, name)

    files = mod_files(source)
    replace_folder(source, files, target)

    entry = {"name": name, "source": entry_source(name)}
    description = manifest.get("description")
    if isinstance(description, str) and description:
        entry["description"] = description
    index = next((i for i, plugin in enumerate(plugins) if isinstance(plugin, dict) and plugin.get("name") == name), None)
    if index is None:
        plugins.append(entry)
        state = "added"
    elif plugins[index] == {**plugins[index], **entry}:
        state = "unchanged"
    else:
        plugins[index] = {**plugins[index], **entry}
        state = "updated"
    if state != "unchanged" or not marketplace_path.is_file():
        plugins.sort(key=lambda plugin: str(plugin.get("name", "")) if isinstance(plugin, dict) else "")
        write_json(marketplace_path, marketplace)
    return {
        "mod": name,
        "version": manifest.get("version"),
        "target": target.relative_to(root).as_posix(),
        "files": [relative.as_posix() for relative in files],
        "marketplaceEntry": state,
    }


def published_paths(root: Path) -> list[Path] | None:
    """Files under ``claude-mods/`` that Git would publish, or ``None`` outside a Git checkout.

    Tracked plus untracked-but-not-ignored files: an engine-written file that
    ``.gitignore`` covers is not a problem in the main checkout, where the
    installed mods load from.
    """
    try:
        result = run_captured(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", MODS_DIR],
            capture_output=True,
            check=False,
            timeout=120,
        )
    except subprocess.TimeoutExpired as error:
        raise CommandError(f"cannot list published paths: {error}") from error
    if result.returncode != 0:
        return None
    names = result.stdout.decode("utf-8", errors="replace").split("\0")
    return sorted({Path(name) for name in names if name})


def without_userinfo(match: re.Match) -> str:
    """One URL start of :data:`URL_USERINFO_RE` without its credentials.

    An SSH URL keeps its user name, which the connection needs and which is no
    secret, and loses any password. Every other scheme loses the whole user
    information, since an HTTPS user name can itself be a token; Git then asks
    its credential helper for the account.
    """
    scheme, userinfo = match.group(1), match.group(2)
    if "ssh" in scheme.lower():
        user = userinfo.split(":", 1)[0]
        return f"{scheme}{user}@" if user else scheme
    return scheme


def redact_credentials(text: str) -> str:
    """``text`` with the credentials of every URL it holds removed, so no report shows a token."""
    return URL_USERINFO_RE.sub(without_userinfo, text)


def scrubbed(value: object) -> object:
    """``value`` with :func:`redact_credentials` applied to every string it holds, keys included."""
    if isinstance(value, str):
        return redact_credentials(value)
    if isinstance(value, dict):
        return {scrubbed(key): scrubbed(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrubbed(item) for item in value]
    return value


def tail(text: str, lines: int = OUTPUT_TAIL_LINES) -> str:
    """The last lines of a CLI's output, enough to show why it failed, without URL credentials."""
    return redact_credentials("\n".join(text.strip().splitlines()[-lines:]))


def run_cli(runner: Runner, cli: str, args: Sequence[str]) -> dict:
    """Run one Claude Code CLI command and record it as the report shows it, with ``failedTests`` when tests failed."""
    result = runner([cli, *args])
    text = (result.stdout or "") + "\n" + (result.stderr or "")
    record = {"command": " ".join(["claude", *args]), "exitCode": result.returncode, "output": tail(text)}
    if result.returncode != 0:
        failed = [redact_credentials(line.removeprefix(FAILED_TEST)) for line in text.splitlines() if line.startswith(FAILED_TEST)]
        if failed:
            record["failedTests"] = list(dict.fromkeys(failed))
            text = "\n".join(line for line in text.splitlines() if not line.startswith(PASSED_TEST))
        record["output"] = tail(text, FAILED_OUTPUT_TAIL_LINES)
    return record


def check(root: Path, names: Sequence[str], cli: str | None, runner: Runner) -> tuple[dict, bool]:
    """Check the marketplace against ``claude-mods/``, then let the CLI read every mod."""
    problems: list[str] = []
    listed: dict[str, Path] = {}
    external: list[str] = []
    skills_plugin: list[str] = []
    marketplace_path = root / MARKETPLACE_FILE
    if not marketplace_path.is_file():
        problems.append(f"missing {MARKETPLACE_FILE.as_posix()}")
    else:
        marketplace = read_json(marketplace_path)
        if not isinstance(marketplace, dict) or marketplace.get("name") != MARKETPLACE_NAME:
            problems.append(f"{MARKETPLACE_FILE.as_posix()} is not named {MARKETPLACE_NAME}")
        entries = marketplace.get("plugins") if isinstance(marketplace, dict) else None
        if not isinstance(entries, list):
            problems.append(f"{MARKETPLACE_FILE.as_posix()}: plugins is not a list")
            entries = []
        for entry in entries:
            name = entry.get("name") if isinstance(entry, dict) else None
            if not isinstance(name, str) or not NAME_RE.fullmatch(name):
                problems.append(f"marketplace entry {entry!r} has no kebab-case name")
                continue
            if name in listed or name in external or name in skills_plugin:
                problems.append(f"{name} is listed twice")
                continue
            source = entry.get("source")
            if is_skills_plugin_source(source):
                if skills_plugin:
                    problems.append(f"{name}: {skills_plugin[0]} already has the repository root as its source")
                skills_plugin.append(name)
                problems.extend(check_skills_plugin(root, name))
                continue
            if is_external_source(source):
                external.append(name)
                if (root / MODS_DIR / name).exists():
                    problems.append(f"{name}: lives in {source['repo']}, so {MODS_DIR}/{name} must not exist")
                continue
            folder = root / MODS_DIR / name
            listed[name] = folder
            if source != entry_source(name):
                problems.append(f"{name}: source must be {entry_source(name)}")
            try:
                manifest_name, _ = read_plugin_name(folder)
            except Refused as error:
                problems.append(str(error))
                continue
            if manifest_name != name:
                problems.append(f"{name}: plugin.json names {manifest_name}")

    mods_root = root / MODS_DIR
    folders = sorted(path.name for path in mods_root.iterdir() if path.is_dir()) if mods_root.is_dir() else []
    problems.extend(
        f"{MODS_DIR}/{folder} is not listed in the marketplace"
        for folder in folders
        if folder not in listed and folder not in external
    )

    paths = published_paths(root)
    if paths is None:
        paths = [path.relative_to(root) for path in sorted(mods_root.rglob("*")) if path.is_file()] if mods_root.is_dir() else []
    for path in paths:
        if len(path.parts) > 2 and is_generated(Path(*path.parts[2:])):
            problems.append(f"{path.as_posix()} is generated and must not be published")

    unknown = [name for name in names if name not in listed and name not in external and name not in skills_plugin]
    problems.extend(f"{name} is not a listed mod" for name in unknown)
    selected = [name for name in (names or sorted(listed)) if name in listed]

    tested = [
        name
        for name in selected
        if listed[name].is_dir() and any(path.name.endswith(TEST_SUFFIXES) for path in listed[name].rglob("*"))
    ]
    runs: list[dict] = []
    if cli is not None and marketplace_path.is_file():
        runs.append(run_cli(runner, cli, ["plugin", "validate", str(root)]))
        runs.extend(run_cli(runner, cli, ["plugin", "test", str(listed[name])]) for name in tested)
    problems.extend(
        f"`{run['command']}` exited {run['exitCode']}" + "".join(f"\n  failed: {name}" for name in run.get("failedTests", []))
        for run in runs
        if run["exitCode"] != 0
    )
    report = {
        "mods": selected,
        "problems": problems,
        "untested": [name for name in selected if name not in tested],
        "external": external,
        "skillsPlugin": skills_plugin[0] if skills_plugin else None,
        "cli": runs if cli is not None else "skipped",
    }
    return report, not problems


def main_checkout(root: Path) -> Path:
    """The main working tree of the repository holding ``root``, never a linked worktree.

    Publication runs in temporary worktrees that are removed afterwards; the
    marketplace must point at the checkout the session sync fast-forwards.
    """
    try:
        result = run_captured(
            ["git", "-C", str(root), "worktree", "list", "--porcelain"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=120,
        )
    except subprocess.TimeoutExpired as error:
        raise CommandError(f"cannot list the Git worktrees of {root}: {error}") from error
    for line in result.stdout.splitlines() if result.returncode == 0 else []:
        if line.startswith("worktree "):
            return Path(line[len("worktree "):])
    raise CommandError(f"cannot list the Git worktrees of {root}: {result.stderr.strip()}")


def checkout_head(checkout: Path) -> str | None:
    """The short commit the checkout holds, for the report; ``None`` when Git cannot tell."""
    try:
        result = run_captured(
            ["git", "-C", str(checkout), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def same_path(first: object, second: Path) -> bool:
    """Path equality as Windows sees it: case-insensitive, separators and links resolved."""
    if not isinstance(first, str) or not first:
        return False
    return os.path.normcase(os.path.realpath(first)) == os.path.normcase(os.path.realpath(second))


def cli_json(runner: Runner, cli: str, args: Sequence[str]) -> object:
    """Run a CLI listing with ``--json`` and parse it; anything else is a CLI failure."""
    result = runner([cli, *args, "--json"])
    text = (result.stdout or "").strip()
    if result.returncode != 0:
        raise CommandError(f"`claude {' '.join(args)} --json` exited {result.returncode}: {tail(result.stderr or text)}")
    start = min((index for index in (text.find("["), text.find("{")) if index >= 0), default=-1)
    try:
        return json.loads(text[start:] if start >= 0 else text)
    except ValueError as error:
        raise CommandError(f"`claude {' '.join(args)} --json` printed no JSON: {tail(text)}") from error


def published_version(folder: Path) -> str | None:
    """The ``version`` of the mod's ``plugin.json`` in ``folder``, or ``None`` when it cannot be read."""
    try:
        manifest = read_json(folder / PLUGIN_MANIFEST)
    except Refused:
        return None
    version = manifest.get("version") if isinstance(manifest, dict) else None
    return version if isinstance(version, str) and version else None


def mod_freshness(plugin_id: str, item: dict, published: Path) -> dict:
    """Whether Claude Code loads the mod the checkout publishes in ``published``.

    A mod read from a folder is ``current`` only when that folder is
    ``published``; an installed copy is ``current`` only at the version of the
    checkout's ``plugin.json``, and also when that version cannot be read, since
    nothing then proves the copy old. Anything else is ``stale``, with the update
    command that replaces the copy and keeps the mod's data; ``install`` never
    runs it, because an update also changes what open sessions load.
    """
    read_from = item.get("readFromFolder")
    if read_from:
        if same_path(read_from, published):
            return {"id": plugin_id, "state": "current", "readFrom": read_from}
        reason = f"read from {read_from}, not from {published}"
    else:
        expected = published_version(published)
        installed_version = str(item.get("version") or "unknown")
        if expected is None or installed_version == expected:
            return {"id": plugin_id, "state": "current", "readFrom": None}
        reason = f"version {installed_version} installed, the checkout holds {expected}"
    return {
        "id": plugin_id,
        "state": "stale",
        "reason": reason,
        "updateWith": f"claude plugin update {plugin_id} --scope {item.get('scope') or 'user'}",
    }


def install(
    root: Path, checkout: Path | None, dry_run: bool, cli: str, runner: Runner, *, repoint: bool = False
) -> tuple[dict, bool]:
    """Register the main checkout as the marketplace and install the mods it lists.

    Idempotent: a registered marketplace and an installed mod are left alone. A
    marketplace of the same name that points elsewhere is a refusal unless
    ``repoint`` is set, because every installed mod would then load from the
    checkout. Re-pointing adds the checkout under the same name, which keeps the
    installed mods and their data; adding the previous source again undoes it.
    Removing the marketplace instead would uninstall its mods and delete their
    data, so this never does it. The previous source is reported without the
    credentials its URL may carry, and ``credentials`` then says they must be
    revoked. An installed mod that is not the checkout's is reported ``stale``
    with its update command, which this never runs.
    """
    folder = checkout if checkout is not None else main_checkout(root)
    head = checkout_head(folder)
    marketplace_path = folder / MARKETPLACE_FILE
    if not marketplace_path.is_file():
        raise Refused(
            f"{folder} (HEAD {head}) has no {MARKETPLACE_FILE.as_posix()} yet; "
            "update that checkout to a commit that publishes the marketplace, then rerun install"
        )
    marketplace = read_json(marketplace_path)
    if not isinstance(marketplace, dict) or marketplace.get("name") != MARKETPLACE_NAME:
        raise Refused(
            f"{marketplace_path} is not the {MARKETPLACE_NAME} marketplace; run install from an Agent Context checkout"
        )
    entries = marketplace.get("plugins")
    external = {
        entry["name"]: entry["source"]["repo"]
        for entry in entries or []
        if isinstance(entry, dict) and isinstance(entry.get("name"), str) and is_external_source(entry.get("source"))
    }
    names = [entry["name"] for entry in entries or [] if isinstance(entry, dict) and isinstance(entry.get("name"), str)]
    skills_plugin = {
        entry["name"]
        for entry in entries or []
        if isinstance(entry, dict) and isinstance(entry.get("name"), str) and is_skills_plugin_source(entry.get("source"))
    }

    known = cli_json(runner, cli, ["plugin", "marketplace", "list"])
    current = next((item for item in known or [] if isinstance(item, dict) and item.get("name") == MARKETPLACE_NAME), None)
    commands: list[dict] = []
    previous = None
    credentials = False
    if current is None:
        state = "planned" if dry_run else "added"
    elif current.get("source") == "directory" and same_path(current.get("path"), folder):
        state = "current"
    else:
        source = current.get("path") or current.get("repo") or current.get("url") or current.get("source")
        previous = scrubbed(source)
        credentials = previous != source
        if not repoint:
            report = {
                "checkout": str(folder),
                "head": head,
                "marketplace": "conflict",
                "previous": previous,
                **({"credentials": CREDENTIALS_NOTE} if credentials else {}),
                "problems": [
                    f"marketplace {MARKETPLACE_NAME} points to {previous}; rerun install with --repoint once the user "
                    f"agrees to load its installed mods from {folder}. Re-pointing keeps them and their data, and "
                    f"`claude plugin marketplace add {previous}` undoes it. Never remove the marketplace instead: "
                    "that uninstalls its mods and deletes their saved options, secrets, and data"
                ],
            }
            return report, False
        state = "planned" if dry_run else "repointed"
    if state in ("added", "repointed"):
        commands.append(run_cli(runner, cli, ["plugin", "marketplace", "add", str(folder)]))
    failed = [run for run in commands if run["exitCode"] != 0]
    if failed:
        return {"checkout": str(folder), "head": head, "marketplace": "failed", "commands": commands}, False

    installed = {
        item.get("id"): item
        for item in cli_json(runner, cli, ["plugin", "list"]) or []
        if isinstance(item, dict)
    }
    mods = []
    for name in names:
        plugin_id = f"{name}@{MARKETPLACE_NAME}"
        item = installed.get(plugin_id)
        if item is None and name in skills_plugin:
            mods.append({
                "id": plugin_id,
                "state": "skipped",
                "reason": "the skills plugin is for machines without the Agent Context setup, whose skills it would list twice",
            })
            continue
        if item is None:
            if dry_run:
                mods.append({"id": plugin_id, "state": "planned"})
                continue
            run = run_cli(runner, cli, ["plugin", "install", plugin_id, "--scope", "user"])
            commands.append(run)
            mods.append({"id": plugin_id, "state": "installed" if run["exitCode"] == 0 else "failed"})
        elif name in skills_plugin and item.get("enabled") is False:
            mods.append({"id": plugin_id, "state": "skipped", "reason": "disabled, as a machine with the setup needs"})
        elif item.get("enabled") is False:
            mods.append({"id": plugin_id, "state": "disabled", "enableWith": f"claude plugin enable {plugin_id}"})
        elif name in skills_plugin:
            mods.append({
                "id": plugin_id,
                "state": "duplicate",
                "reason": "the setup already provides these skills, so each one is listed twice",
                "disableWith": f"claude plugin disable {plugin_id}",
            })
        elif name in external:
            mods.append({"id": plugin_id, "state": "current", "external": True, "source": f"github:{external[name]}"})
        else:
            mods.append(mod_freshness(plugin_id, item, folder / MODS_DIR / name))
    unlisted = sorted(
        plugin_id
        for plugin_id in installed
        if isinstance(plugin_id, str) and plugin_id.endswith(f"@{MARKETPLACE_NAME}") and plugin_id.split("@")[0] not in names
    )
    updates = [mod["updateWith"] for mod in mods if mod["state"] == "stale"]
    report = {
        "checkout": str(folder),
        "head": head,
        "marketplace": state,
        **({"previous": previous, "undo": f"claude plugin marketplace add {previous}"} if previous is not None else {}),
        **({"credentials": CREDENTIALS_NOTE} if credentials else {}),
        "mods": mods,
        "unlisted": unlisted,
        "commands": commands,
        "next": (f"run {'; '.join(updates)}; then " if updates else "")
        + "run /reload-plugins in open sessions; new sessions load the mods by themselves",
    }
    return report, all(mod["state"] != "failed" for mod in mods)


def edit(root: Path, name: str, destination_root: Path) -> dict:
    """Copy the published mod ``name`` into a session's mods folder, never over existing work."""
    marketplace_path = root / MARKETPLACE_FILE
    if marketplace_path.is_file():
        refuse_external(read_json(marketplace_path), name)
    source = root / MODS_DIR / name
    published_name, _ = read_plugin_name(source)
    if published_name != name:
        raise Refused(f"{source} holds {published_name}, not {name}")
    destination = destination_root / name
    if destination.exists():
        raise Refused(f"{destination} already exists; publish or move that copy first")
    files = mod_files(source)
    for relative in files:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / relative, target)
    return {
        "mod": name,
        "copiedTo": str(destination),
        "files": [relative.as_posix() for relative in files],
        "next": f"while this copy loads, disable the installed one: claude plugin disable {name}@{MARKETPLACE_NAME}",
    }


def github_repository(folder: Path, runner: Runner) -> str:
    """The ``<owner>/<repo>`` of the ``origin`` remote of ``folder``, which must be on GitHub."""
    result = runner(["git", "-C", str(folder), "remote", "get-url", "origin"])
    match = GITHUB_REMOTE_RE.search(result.stdout.strip()) if result.returncode == 0 else None
    if match is None:
        raise Refused(f"{folder} has no GitHub origin remote; pass --repo <owner>/<repo>")
    return match.group(1)


def release_workflow(folder: Path, repository: str | None, cli_version: str, runner: Runner) -> dict:
    """Write the release workflow of a mod published from its own repository, never over other work."""
    name, manifest = read_plugin_name(folder)
    version = manifest.get("version")
    if not isinstance(version, str) or not SEMVER_RE.fullmatch(version):
        raise Refused(f"{folder / PLUGIN_MANIFEST}: version {version!r} is not MAJOR.MINOR.PATCH[-PRERELEASE]")
    if repository is None:
        repository = github_repository(folder, runner)
    if not REPOSITORY_RE.fullmatch(repository):
        raise Refused(f"repository {repository!r} is not <owner>/<repo>")
    if not VERSION_RE.fullmatch(cli_version):
        raise Refused(f"Claude Code version {cli_version!r} is not numeric")
    text = (
        RELEASE_TEMPLATE.read_text(encoding="utf-8")
        .replace("__REPOSITORY__", repository)
        .replace("__TITLE__", name)
        .replace("__CLAUDE_CODE_VERSION__", cli_version)
    )
    target = folder / RELEASE_WORKFLOW
    if target.is_file():
        if target.read_text(encoding="utf-8").replace("\r\n", "\n") != text:
            raise Refused(f"{target} already exists with other content; compare it with {RELEASE_TEMPLATE} by hand")
        state = "unchanged"
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
        state = "written"
    return {
        "mod": name,
        "version": version,
        "repository": repository,
        "workflow": RELEASE_WORKFLOW.as_posix(),
        "state": state,
        "next": f"commit and push it to main; raising the version of {PLUGIN_MANIFEST.as_posix()} "
        f"then releases v<version>, and a manual run releases v{version} while its tag is missing",
    }


def version_key(path: Path) -> tuple[int, ...] | None:
    """The numeric version a desktop CLI folder is named after, or ``None`` for other folders."""
    if not VERSION_RE.fullmatch(path.name):
        return None
    return tuple(int(part) for part in path.name.split("."))


def newest_bundled_cli(*roots: Path) -> Path | None:
    """The newest ``claude.exe`` under any ``<root>/<version>/<build>/``, the desktop app's layout."""
    candidates = []
    for root in roots:
        if not root.is_dir():
            continue
        for version_dir in root.iterdir():
            key = version_key(version_dir)
            if key is None or not version_dir.is_dir():
                continue
            candidates.extend((key, exe) for exe in sorted(version_dir.glob("*/claude.exe")) if exe.is_file())
    return max(candidates)[1] if candidates else None


def bundled_cli_roots(environ: Mapping[str, str]) -> list[Path]:
    """The folders the desktop app keeps its CLI versions in: ``%APPDATA%/Claude/claude-code``,
    and ``%LOCALAPPDATA%/Claude-Data/<profile>/claude-code`` for its Microsoft Store install."""
    roots = []
    appdata = environ.get("APPDATA")
    if appdata:
        roots.append(Path(appdata) / "Claude" / "claude-code")
    local = environ.get("LOCALAPPDATA")
    if local:
        roots.extend(sorted((Path(local) / "Claude-Data").glob("*/claude-code")))
    return roots


def find_claude(explicit: str | None) -> str:
    """Resolve the Claude Code CLI; the desktop app does not put ``claude`` on ``PATH``."""
    for candidate in (explicit, os.environ.get("CLAUDE_CLI")):
        if candidate:
            return candidate
    found = shutil.which("claude")
    if found:
        return found
    bundled = newest_bundled_cli(*bundled_cli_roots(os.environ))
    if bundled is not None:
        return str(bundled)
    raise CommandError("Claude Code CLI not found: pass --claude or set CLAUDE_CLI")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository-root", type=Path, default=Path("."), help="Agent Context checkout or worktree")
    parser.add_argument("--claude", help="Claude Code CLI to run")
    commands = parser.add_subparsers(dest="command", required=True)

    stage_parser = commands.add_parser("stage", help="copy a mod into claude-mods/ and list it")
    stage_parser.add_argument("source", type=Path, help="the mod folder, usually in ~/.claude/dev-mods/<session>/")

    check_parser = commands.add_parser("check", help="check the marketplace and the mods")
    check_parser.add_argument("--mod", action="append", default=[], help="limit the CLI runs to this mod (repeatable)")
    check_parser.add_argument("--skip-cli", action="store_true", help="only the structural checks")

    install_parser = commands.add_parser("install", help="register the marketplace and install its mods")
    install_parser.add_argument("--checkout", type=Path, help="marketplace folder (default: the main checkout)")
    install_parser.add_argument("--dry-run", action="store_true", help="report without changing Claude Code")
    install_parser.add_argument(
        "--repoint", action="store_true", help="move a marketplace of the same name that points elsewhere to the checkout"
    )

    edit_parser = commands.add_parser("edit", help="copy a published mod into a session's mods folder")
    edit_parser.add_argument("mod", help="the mod's name")
    edit_parser.add_argument("--to", type=Path, required=True, help="the session's mods folder")

    release_parser = commands.add_parser("release-workflow", help="add the release workflow to a mod's own repository")
    release_parser.add_argument("mod_repository", type=Path, help="checkout of the mod's own GitHub repository")
    release_parser.add_argument("--repo", help="<owner>/<repo> (default: the origin remote)")
    release_parser.add_argument(
        "--cli-version", default=RELEASE_CLI_VERSION, help="Claude Code version the workflow installs"
    )
    return parser


def dispatch(args: argparse.Namespace, runner: Runner) -> tuple[dict, bool]:
    """Run the selected subcommand; a refusal becomes a failed report."""
    root = args.repository_root.resolve()
    try:
        if args.command == "stage":
            return stage(args.source.resolve(), root), True
        if args.command == "check":
            cli = None if args.skip_cli else find_claude(args.claude)
            return check(root, args.mod, cli, runner)
        if args.command == "install":
            checkout = args.checkout.resolve() if args.checkout is not None else None
            return install(root, checkout, args.dry_run, find_claude(args.claude), runner, repoint=args.repoint)
        if args.command == "release-workflow":
            return release_workflow(args.mod_repository.resolve(), args.repo, args.cli_version, runner), True
        return edit(root, args.mod, args.to.resolve()), True
    except Refused as error:
        return {"refused": str(error)}, False


def main(argv: Sequence[str] | None = None, runner: Runner = run_process) -> int:
    args = build_parser().parse_args(argv)
    try:
        report, ok = dispatch(args, runner)
    except (CommandError, OSError) as error:
        print(json.dumps({"ok": False, "error": redact_credentials(str(error))}, indent=2))
        return 2
    print(json.dumps(scrubbed({"ok": ok, **report}), indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
