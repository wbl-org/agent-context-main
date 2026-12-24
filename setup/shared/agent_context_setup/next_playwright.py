"""Provide the pinned Playwright that a skill's Next handoff script (`next-task.mjs`) loads, and check its sign-in profile.

The script is found by pattern (`.agents/skills/*/scripts/next-task.mjs`) and its skill names the folders under the
agents path. `playwright-core` downloads no browser: the script drives the Chrome or Edge already installed. The
sign-in stays a user step (`node next-task.mjs login`); this module never opens it and never reads the profile's content.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Mapping

from .paths import SetupError, is_link, write_bytes_atomic

PACKAGE = "playwright-core"
VERSION = "1.66.1"
SCRIPT_PATTERN = "*/scripts/next-task.mjs"
INSTALL_TIMEOUT_SECONDS = 180
GLOBAL_LOOKUP_TIMEOUT_SECONDS = 30
POLL_SECONDS = 1.0
LOADED_NAMES = ("playwright", "@playwright/test", "playwright-core")


def handoff_skills(repository_path: str) -> list[str]:
    """The skills that ship the handoff script; only such a checkout needs Playwright."""
    try:
        return sorted(path.parents[1].name for path in Path(repository_path, ".agents", "skills").glob(SCRIPT_PATTERN)
                      if path.is_file())
    except OSError:
        return []


def _several(skills: list[str]) -> str:
    return (f"Several skills ship next-task.mjs ({', '.join(skills)}), so setup did not choose which one gets the "
            "pinned Playwright; keep the script in one skill and rerun setup for Claude.")


def login_hint(skill: str) -> str:
    return f"sign in once yourself with `node scripts/next-task.mjs login` from the {skill} skill folder"


def playwright_folder(agents_path: str, skill: str) -> Path:
    return Path(agents_path, skill, "playwright")


def profile_folder(agents_path: str, skill: str, environ: Mapping[str, str]) -> Path:
    return Path(environ.get("NEXT_PROFILE_DIR") or Path(agents_path, skill, "profile"))


def _version(path: Path, *keys: str) -> str | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        for key in keys:
            value = value[key]
        version = value["version"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return version if isinstance(version, str) else None


def installed_version(folder: Path) -> str | None:
    """The package version, only once npm finished: it writes the hidden lockfile after extracting every package."""
    modules = folder / "node_modules"
    version = _version(modules / PACKAGE / "package.json")
    if version is None or _version(modules / ".package-lock.json", "packages", f"node_modules/{PACKAGE}") != version:
        return None
    return version


def _kill_tree(process: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, timeout=30, check=False)
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        process.kill()
    except OSError:
        pass


def _run_tree(arguments: list[str], environment: Mapping[str, str], timeout: float) -> tuple[int, str, str]:
    """Run a command in its own process group and stop its whole tree on a timeout or an interrupt.

    npm.cmd's children hold its pipes after cmd.exe ends, and before Python 3.14 a Windows Ctrl+C does not
    interrupt one long `communicate` wait, so the wait polls in short steps until the deadline.
    """
    group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    process = subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, encoding="utf-8", errors="replace", env=dict(environment), **group)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                stdout, stderr = process.communicate(timeout=max(0.0, min(POLL_SECONDS, deadline - time.monotonic())))
                return process.returncode, stdout, stderr
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(arguments, timeout) from None
    except BaseException:
        _kill_tree(process)
        try:
            process.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            pass
        raise


def _run_npm(arguments: list[str], environment: Mapping[str, str]) -> tuple[int, str]:
    returncode, _, stderr = _run_tree(arguments, environment, INSTALL_TIMEOUT_SECONDS)
    return returncode, stderr


def _manifest() -> bytes:
    body = {"name": "agent-context-next-playwright", "private": True, "dependencies": {PACKAGE: VERSION}}
    return (json.dumps(body, indent=2) + "\n").encode("utf-8")


def _last_line(text: str) -> str:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return lines[-1][:300] if lines else ""


def install(repository_path: str, agents_path: str, npm: str | None = None, run_npm: bool = True) -> dict[str, object]:
    """Install the pinned package once; every problem is a warning, so setup goes on without it.

    The session-start sync passes run_npm=False: its hook has a short time limit that a download could exceed.
    """
    result: dict[str, object] = {"status": "passed", "outcome": "skipped", "path": None, "version": VERSION,
                                 "warnings": []}
    skills = handoff_skills(repository_path)
    if len(skills) != 1:
        result["warnings"] = [_several(skills)] if skills else []
        return result
    folder = playwright_folder(agents_path, skills[0])
    result["path"] = str(folder)
    if installed_version(folder) == VERSION:
        result["outcome"] = "unchanged"
        return result
    unavailable = "so the Next handoff (next-task.mjs) cannot run until it is provided"
    if not run_npm:
        result["outcome"] = "deferred"
        result["warnings"] = [f"Playwright {VERSION} is missing from {folder}; the session-start sync does not run npm, "
                              "so next-task.mjs needs a global, NODE_PATH or nearby node_modules Playwright until you "
                              "run setup for Claude."]
        return result
    command = npm or shutil.which("npm")
    if not command:
        result["warnings"] = [f"npm is not on PATH, {unavailable}; install Node.js 20 or later and rerun setup for Claude."]
        return result
    if any(is_link(path) for path in (folder, folder.parent) if os.path.lexists(path)):
        result["warnings"] = [f"Setup did not install Playwright into {folder}, a symbolic link or junction, {unavailable}."]
        return result
    environment = {**os.environ, "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1"}
    arguments = [command, "install", "--no-audit", "--no-fund", "--ignore-scripts", "--save-exact",
                 "--prefix", str(folder), f"{PACKAGE}@{VERSION}"]
    try:
        folder.mkdir(parents=True, exist_ok=True)
        write_bytes_atomic(str(folder / "package.json"), _manifest())
        returncode, stderr = _run_npm(arguments, environment)
        detail = _last_line(stderr) or f"exit code {returncode}"
    except subprocess.TimeoutExpired:
        detail = f"npm did not finish within {INSTALL_TIMEOUT_SECONDS} seconds and was stopped"
    except (OSError, SetupError, subprocess.SubprocessError) as exc:
        detail = str(exc)[:300]
    if installed_version(folder) != VERSION:
        result["outcome"] = "failed"
        result["warnings"] = [f"npm could not install {PACKAGE} {VERSION} into {folder} ({detail}), {unavailable}; rerun setup for Claude."]
        return result
    result["outcome"] = "installed"
    return result


def _global_playwright(environ: Mapping[str, str]) -> bool:
    """Whether the global npm folder holds a package that next-task.mjs loads from there."""
    search_path = environ.get("PATH")
    npm = shutil.which("npm", path=search_path) if search_path else None
    if not npm:
        return False
    try:
        returncode, stdout, _ = _run_tree([npm, "root", "-g"], environ, GLOBAL_LOOKUP_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return False
    root = stdout.strip() if returncode == 0 else ""
    return bool(root) and any(Path(root, *name.split("/"), "package.json").is_file() for name in LOADED_NAMES)


def check(repository_path: str, agents_path: str, environ: Mapping[str, str] | None = None) -> dict[str, object]:
    """Report a missing Playwright or sign-in profile as warnings; a passing check never proves the sign-in is valid."""
    environ = os.environ if environ is None else environ
    result: dict[str, object] = {"status": "skipped", "path": None, "profile": None, "warnings": []}
    skills = handoff_skills(repository_path)
    if len(skills) > 1:
        result.update(status="passed", warnings=[_several(skills)])
    if len(skills) != 1:
        return result
    folder = playwright_folder(agents_path, skills[0])
    profile = profile_folder(agents_path, skills[0], environ)
    result.update(path=str(folder), profile=str(profile))
    warnings: list[str] = []
    custom = environ.get("NEXT_PLAYWRIGHT_MODULE")
    if installed_version(folder) != VERSION and not (custom and os.path.exists(custom)) and not _global_playwright(environ):
        warnings.append(f"Playwright {VERSION} is missing from {folder} and no playwright package is in the global npm "
                        "folder, so the Next handoff (next-task.mjs) finds none unless NODE_PATH or a "
                        "node_modules folder above it or the current folder holds one; rerun setup for Claude.")
    try:
        signed_in = profile.is_dir() and any(profile.iterdir())
    except OSError:
        signed_in = False
    if not signed_in:
        warnings.append(f"The Next sign-in profile {profile} is missing or empty, so the Next handoff "
                        f"cannot run unattended; {login_hint(skills[0])}.")
    result["status"] = "passed"
    result["warnings"] = warnings
    return result


def action(name: str, repository_path: str, agents_path: str, npm: str | None = None,
           run_npm: bool = True) -> dict[str, object]:
    if name == "install":
        return install(repository_path, agents_path, npm, run_npm)
    return check(repository_path, agents_path)
