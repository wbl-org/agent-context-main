#!/usr/bin/env python3
"""Check the local environment a test, evidence or page-walk step needs, before it starts.

Each need gets one verdict: `ready`, `repaired`, `blocked`, or `unknown` when it
cannot be measured on this system (never blocking). A blocked need carries a
`repair` command for the user or the agent. The report's `blockedNeeds` lists every
need blocked at its first check as `{need, detail, resolution}`, with `resolution`
`repaired`, `waited` (ready again during `--wait-seconds`) or `unresolved`; the
caller copies it into the run record's `blockedNeeds` field so recurring causes can
be counted.

Needs:
- docker: `docker info` reaches the daemon; an engine that runs but answers an
  HTTP 5xx error is reported apart, with a restart as its `repair`;
- sqlserver: a TCP connection to `--sql-host`:`--sql-port` succeeds (default
  `localhost`, the `sql_server_port` (or `sql_port`) of the workspace's ports file
  (`--ports-file`, else the repository's `portsFile`), or 1433);
- node: `node` is on PATH and, when the workspace pins it in `.nvmrc` or
  `package.json` `engines.node`, its major version matches;
- playwright: a Playwright browsers folder holds at least one browser;
- disk: the workspace volume has at least `--min-disk-gb` free;
- memory: at least `--min-memory-gb` of memory is available (on Windows, never more than the commit limit allows);
- jira: `JIRA_BASE_URL`, `JIRA_EMAIL` and `JIRA_API_TOKEN` are set in the environment
  or the workspace `.env` (values never printed);
- access:<id>: the read-only probe `<id>` of `.agents/access-probes.json` finds the
  sign-in of an outside service (`access_probes.py`, all at once, output never
  printed). An expired or missing sign-in is `blocked` with the reconnection step in
  `repair`; a timeout, a missing command-line tool, a transient error (rate limit,
  network or server error) or an unrecognized answer is `unknown`. `--repair` never
  signs in.

`--repository <name>` adds the needs `.agents/environment-needs.json` lists for
that `.agents/repository/<name>` folder, and its optional `portsFile`. `--repair` applies the safe repairs only:
it starts a stopped Docker Desktop and waits for it, and on a blocked disk need it
evicts the files of this checkout's instruction-bundle cache
(`.cache/instruction-bundles`) not written or reused for `--cache-keep-days` days.
Every other repair is only printed: restarting a Docker engine that answers HTTP
5xx (it stops running containers), freeing other space, installing software or
changing a system or security setting needs the user.
`--wait-seconds` rechecks every blocked need until it is ready or the time runs
out. A caller that still has a blocked need tells the user its `repair`, runs the
preflight again with a bounded wait (in the background where the client
re-invokes the agent when a command ends) and resumes when it exits 0, instead of
ending its turn.

Usage:
  python scripts/env_preflight.py --repository <repository folder> --needs docker,sqlserver --workspace <checkout>
  python scripts/env_preflight.py --repository <repository folder> --needs jira --repair
  python scripts/env_preflight.py --repository <repository folder> --wait-seconds 1800
  python scripts/env_preflight.py --needs access:gh,access:tailscale

Exit status: 0 when every need is ready, repaired or unknown, 1 when one is
blocked, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Mapping

NEEDS = ("docker", "sqlserver", "node", "playwright", "disk", "memory", "jira")
JIRA_VARIABLES = ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN")
JIRA_TOKEN_CREDENTIAL = "agent-context/JIRA_API_TOKEN"
DOCKER_REPAIR_WAIT_SECONDS = 180
# The Docker client reports an engine that runs but fails as `request returned 500 Internal Server Error ...`.
DOCKER_SERVER_ERROR = re.compile(
    r"\b(?:request returned )?(5\d\d) ([^\r\n]*?) for API route(?: and version)?\s+(\S+)", re.I
)
DOCKER_HTTP_500 = re.compile(r"\b(500) (Internal Server Error)\b", re.I)
DOCKER_DESKTOP_PIPE = re.compile(
    r"(?:https?://%2f%2f\.%2fpipe%2f|(?:https?|npipe):////\./pipe/)"
    r"dockerDesktop(?:Linux|Windows)Engine(?=/|$)", re.I
)
DOCKER_LOCAL_SOCKET = re.compile(
    r"(?:https?://%2fvar%2frun%2f|unix:///var/run/)docker\.sock(?=/|$)", re.I
)
DOCKER_ENGINE_ERROR = "the Docker engine runs but answers"
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
NEEDS_FILE = REPOSITORY_ROOT / ".agents" / "environment-needs.json"
BUNDLE_CACHE = REPOSITORY_ROOT / ".cache" / "instruction-bundles"
ACCESS_FILE = REPOSITORY_ROOT / ".agents" / "access-probes.json"
ACCESS_PREFIX = "access:"


class System:
    """The machine the checks read; tests replace it with a fake."""

    platform = sys.platform

    def __init__(self) -> None:
        self.env = os.environ
        self.home = Path.home()

    def stored_secret(self, target: str) -> str:
        """The secret of a Windows Credential Manager entry, or an empty string."""
        from route_target import stored_secret

        return stored_secret(target)

    def which(self, name: str) -> str | None:
        return shutil.which(name)

    def run(self, args: list[str], timeout: float = 20) -> tuple[int, str]:
        """Run a command and return its exit code and standard output; 127 when it cannot start."""
        return self.run_capture(args, timeout)[:2]

    def run_capture(self, args: list[str], timeout: float = 20) -> tuple[int, str, str]:
        """Run a command and return its exit code, standard output and standard error."""
        try:
            done = subprocess.run(
                args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            return 127, "", ""
        return done.returncode, done.stdout, done.stderr

    def port_open(self, host: str, port: int, timeout: float = 3) -> bool:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    def disk_free_gb(self, path: Path) -> float:
        return shutil.disk_usage(path).free / 1024**3

    def memory_gb(self) -> tuple[float | None, float | None]:
        """(available memory capped by the Windows commit limit, available Windows commit) in GB from one reading.

        Each is None when unread; the commit is None when not on Windows.
        """
        from machine_load import memory_reading

        (_, available), commit = memory_reading()
        return available, commit[1] if commit else None

    def start_docker(self) -> bool:
        """Start Docker Desktop when it is installed; True when the launch was issued."""
        if self.platform == "win32":
            program = Path(self.env.get("ProgramFiles", r"C:\Program Files"), "Docker", "Docker", "Docker Desktop.exe")
            if not program.is_file():
                return False
            command = f"exit ({docker_start_command('win32')} -ErrorAction Stop).ReturnValue"
            if self.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command], timeout=60)[0] != 0:
                subprocess.Popen([str(program)], creationflags=getattr(subprocess, "DETACHED_PROCESS", 0), close_fds=True)
            return True
        if self.platform == "darwin":
            return self.run(["open", "-a", "Docker"])[0] == 0
        return False

    def access_states(self, probes: Mapping[str, dict], workspace: Path) -> dict[str, tuple[str, str]]:
        """The `(state, detail)` of each sign-in probe, run at once (`access_probes.run_probes`)."""
        from access_probes import run_probes

        return run_probes(probes, workspace, self.env, self.which)

    def monotonic(self) -> float:
        return time.monotonic()

    def now(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def verdict(need: str, status: str, detail: str, repair: str | None = None) -> dict:
    return {"need": need, "status": status, "detail": detail, "repair": repair}


def docker_start_command(platform: str) -> str:
    if platform == "win32":
        # WMI starts it outside the session's process tree, which the client may end with the session (#1034).
        return (
            "Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine = "
            "('\"{0}\"' -f \"$env:ProgramFiles\\Docker\\Docker\\Docker Desktop.exe\")}"
        )
    if platform == "darwin":
        return "open -a Docker"
    return "sudo systemctl start docker"


def docker_restart_command(platform: str) -> str:
    if platform in ("win32", "darwin"):
        return (
            "docker desktop restart (Docker Desktop 4.37 or later; otherwise Docker Desktop > Troubleshoot > "
            "Restart Docker Desktop; confirm no active work depends on it)"
        )
    return "sudo systemctl restart docker"


def check_docker(system: System, options: argparse.Namespace) -> dict:
    if not system.which("docker"):
        return verdict("docker", "blocked", "the docker CLI is not on PATH", "install Docker Desktop")
    code, output, errors = system.run_capture(["docker", "info", "--format", "{{.ServerVersion}}"])
    if code == 0 and output.strip():
        return verdict("docker", "ready", f"daemon {output.strip()}")
    diagnostic = f"{errors}\n{output}"
    routed_error = DOCKER_SERVER_ERROR.search(diagnostic) if code != 0 else None
    server_error = routed_error or (DOCKER_HTTP_500.search(diagnostic) if code != 0 else None)
    if server_error:
        detail = f"{DOCKER_ENGINE_ERROR} HTTP {server_error.group(1)} ({server_error.group(2)})"
        route = routed_error.group(3) if routed_error else ""
        if (
            (system.platform == "win32" and DOCKER_DESKTOP_PIPE.match(route))
            or (system.platform != "win32" and DOCKER_LOCAL_SOCKET.match(route))
        ):
            repair = docker_restart_command(system.platform)
        else:
            repair = "check the active Docker context and arrange a restart of the affected Docker engine"
        return verdict("docker", "blocked", detail, repair)
    return verdict("docker", "blocked", "the Docker daemon does not answer", docker_start_command(system.platform))


def ports_file(options: argparse.Namespace) -> str:
    """The workspace-relative ports file: `--ports-file`, else the repository's `portsFile`."""
    if options.ports_file:
        return options.ports_file
    if options.repository:
        return str(load_repository_entry(options.repository, Path(options.needs_file)).get("portsFile") or "")
    return ""


def sql_port(options: argparse.Namespace) -> int:
    if options.sql_port:
        return options.sql_port
    relative = ports_file(options)
    lock = Path(options.workspace, relative)
    if relative and lock.is_file():
        try:
            data = json.loads(lock.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            for key in ("sql_server_port", "sql_port"):
                port = data.get(key)
                if isinstance(port, int) and port > 0:
                    return port
    return 1433


def check_sqlserver(system: System, options: argparse.Namespace) -> dict:
    port = sql_port(options)
    target = f"{options.sql_host}:{port}"
    if system.port_open(options.sql_host, port):
        return verdict("sqlserver", "ready", f"{target} accepts connections")
    return verdict(
        "sqlserver",
        "blocked",
        f"nothing listens on {target}",
        "start the workspace's database with the repository's own flow (its .agents/repository context names it)",
    )


def pinned_node_major(workspace: Path) -> tuple[int | None, str, str]:
    """The pinned major version, the comparison (`==` or `>=`), and where it was read."""
    nvmrc = workspace / ".nvmrc"
    if nvmrc.is_file():
        match = re.match(r"\s*v?(\d+)(?:[.\s]|$)", nvmrc.read_text(encoding="utf-8-sig"))
        if match:
            return int(match.group(1)), "==", ".nvmrc"
    package = workspace / "package.json"
    if package.is_file():
        try:
            spec = str(json.loads(package.read_text(encoding="utf-8")).get("engines", {}).get("node", ""))
        except (OSError, ValueError, AttributeError):
            spec = ""
        exact = re.fullmatch(r"\s*v?(\d+)(?:\.x|\.\d+(?:\.\d+)?)?\s*", spec)
        if exact:
            return int(exact.group(1)), "==", "package.json engines.node"
        minimum = re.fullmatch(r"\s*>=\s*v?(\d+)(?:\.\d+)*\s*", spec)
        if minimum:
            return int(minimum.group(1)), ">=", "package.json engines.node"
    return None, "", ""


def check_node(system: System, options: argparse.Namespace) -> dict:
    if not system.which("node"):
        return verdict("node", "blocked", "node is not on PATH", "install Node.js or select it with nvm")
    code, output = system.run(["node", "--version"])
    match = re.match(r"v?(\d+)", output.strip())
    if code != 0 or not match:
        return verdict("node", "blocked", "node --version failed", "reinstall Node.js")
    major = int(match.group(1))
    wanted, comparison, source = pinned_node_major(Path(options.workspace))
    if wanted is None:
        return verdict("node", "ready", f"node {output.strip()}")
    fits = major == wanted if comparison == "==" else major >= wanted
    if fits:
        return verdict("node", "ready", f"node {output.strip()} fits {source} ({comparison} {wanted})")
    return verdict(
        "node",
        "blocked",
        f"node {output.strip()} does not fit {source} ({comparison} {wanted})",
        f"nvm use {wanted}",
    )


def playwright_folders(system: System) -> list[Path]:
    folders = []
    custom = system.env.get("PLAYWRIGHT_BROWSERS_PATH")
    if custom and custom != "0":
        folders.append(Path(custom))
    if system.env.get("LOCALAPPDATA"):
        folders.append(Path(system.env["LOCALAPPDATA"], "ms-playwright"))
    folders.append(system.home / "Library" / "Caches" / "ms-playwright")
    folders.append(system.home / ".cache" / "ms-playwright")
    return folders


def check_playwright(system: System, options: argparse.Namespace) -> dict:
    if system.env.get("PLAYWRIGHT_BROWSERS_PATH") == "0":
        return verdict("playwright", "unknown", "PLAYWRIGHT_BROWSERS_PATH=0 keeps the browsers in node_modules")
    for folder in playwright_folders(system):
        if folder.is_dir():
            browsers = sorted(child.name for child in folder.iterdir() if child.is_dir() and not child.name.startswith("."))
            if browsers:
                return verdict("playwright", "ready", f"{len(browsers)} browser folder(s) in {folder}")
    return verdict(
        "playwright",
        "blocked",
        "no Playwright browser is installed",
        "npx playwright install chromium (in the workspace)",
    )


def check_disk(system: System, options: argparse.Namespace) -> dict:
    free = system.disk_free_gb(Path(options.workspace))
    if free >= options.min_disk_gb:
        return verdict("disk", "ready", f"{free:.1f} GB free")
    return verdict(
        "disk",
        "blocked",
        f"{free:.1f} GB free, under {options.min_disk_gb} GB",
        "free space now as the `cleanup` skill's Low disk space section says, then rerun this check",
    )


def check_memory(system: System, options: argparse.Namespace) -> dict:
    """The available memory, capped by the Windows commit limit, must reach the floor; a block names the limit reached."""
    available, commit = system.memory_gb()
    if available is None:
        return verdict("memory", "unknown", "available memory is not measured on this platform")
    if available >= options.min_memory_gb:
        return verdict("memory", "ready", f"{available:.1f} GB available")
    detail = f"{available:.1f} GB available, under {options.min_memory_gb} GB"
    repair = "close idle applications or stop an unused Docker stack (cleanup skill)"
    if commit is not None:
        detail += ": the Windows commit limit is nearly reached" if commit <= available else ": physical memory is nearly used up"
        repair += ", or run the work on another machine"
    return verdict("memory", "blocked", detail, repair)


DOTENV_LINE = re.compile(
    r"^\s*(?:export\s+)?([\w.-]+)(?:\s*=\s*?|:\s+?)"
    r"(\s*'(?:\\'|[^'])*'|\s*\"(?:\\\"|[^\"])*\"|\s*`(?:\\`|[^`])*`|[^#\r\n]+)?\s*(?:#.*)?$",
    re.MULTILINE | re.ASCII,
)


def dotenv_values(path: Path) -> dict[str, str]:
    """The names a `.env` file sets to a non-empty value, with that value; never print it.

    It reads the file as the evidence script's `parseEnv` does (`DOTENV_LINE`): the first
    definition of a name wins, a `#` outside quotes starts a comment, so `KEY="" # note`
    and an unquoted `# note` are empty, and one pair of matching quotes or backticks is removed;
    a value of only spaces is empty, as the evidence script trims the values it uses.
    """
    seen: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    except OSError:
        return {}
    for match in DOTENV_LINE.finditer(text):
        if match.group(1) in seen:
            continue
        value = (match.group(2) or "").strip()
        if len(value) >= 2 and value[0] in "'\"`" and value[-1] == value[0]:
            value = value[1:-1]
        seen[match.group(1)] = value.strip()
    return {name: value for name, value in seen.items() if value}


def dotenv_names(path: Path) -> set[str]:
    """The names `dotenv_values` finds, without the values."""
    return set(dotenv_values(path))


def jira_values(env: Mapping[str, str], workspace: Path, stored_secret: Callable[[str], str]) -> dict[str, str]:
    """The set Jira variables, read as the evidence script reads them; never print a value.

    Each comes from the environment or, when the environment lacks it, from the
    workspace `.env`; the API token may also sit in the Credential Manager.
    """
    from_file = dotenv_values(workspace / ".env")
    values = {name: env[name].strip() if name in env else from_file.get(name, "") for name in JIRA_VARIABLES}
    if not values["JIRA_API_TOKEN"] and "JIRA_API_TOKEN" not in env:
        values["JIRA_API_TOKEN"] = stored_secret(JIRA_TOKEN_CREDENTIAL)
    return {name: value for name, value in values.items() if value}


def check_jira(system: System, options: argparse.Namespace) -> dict:
    """Ready when `jira_values` finds each variable."""
    values = jira_values(system.env, Path(options.workspace), system.stored_secret)
    from_file = dotenv_names(Path(options.workspace, ".env"))
    missing = [name for name in JIRA_VARIABLES if name not in values]
    if not missing:
        source = "the environment" if not from_file & set(JIRA_VARIABLES) else "the environment or the workspace .env"
        return verdict("jira", "ready", f"JIRA_BASE_URL, JIRA_EMAIL and JIRA_API_TOKEN are set in {source}")
    return verdict(
        "jira",
        "blocked",
        f"unset in the environment and the workspace .env: {', '.join(missing)}",
        "set them in the e2e checkout's .env or with setup/required/set-user-environment.ps1, then start a new session",
    )


# Every check takes `(system, options)`, also `check_docker` and `check_playwright`, which read no
# option: one signature lets `check_need` and `wait_until_ready` call `CHECKS[need](system, options)`.
CHECKS: dict[str, Callable[[System, argparse.Namespace], dict]] = {
    "docker": check_docker,
    "sqlserver": check_sqlserver,
    "node": check_node,
    "playwright": check_playwright,
    "disk": check_disk,
    "memory": check_memory,
    "jira": check_jira,
}


def access_verdicts(system: System, options: argparse.Namespace, needs: list[str]) -> dict[str, dict]:
    """The verdict of each `access:<id>` need, its probes run at once."""
    if not needs:
        return {}
    from access_probes import load_probes

    probes = load_probes(Path(options.access_file))
    wanted = {need.removeprefix(ACCESS_PREFIX): probes[need.removeprefix(ACCESS_PREFIX)] for need in needs}
    verdicts = {}
    for name, (state, detail) in system.access_states(wanted, Path(options.workspace)).items():
        need = ACCESS_PREFIX + name
        if state in ("expired", "missing"):
            verdicts[need] = verdict(need, "blocked", detail, wanted[name]["repair"])
        else:
            verdicts[need] = verdict(need, "ready" if state == "signed-in" else "unknown", detail)
    return verdicts


def check(system: System, options: argparse.Namespace, need: str) -> dict:
    if need.startswith(ACCESS_PREFIX):
        return access_verdicts(system, options, [need])[need]
    return CHECKS[need](system, options)


def wait_until_ready(system: System, options: argparse.Namespace, result: dict, seconds: float) -> dict:
    """Recheck a blocked need every `--interval` seconds until it is ready or `seconds` pass.

    A sign-in that was refused stays blocked while a recheck only answers `unknown`.
    """
    need = result["need"]
    deadline = system.monotonic() + seconds
    while result["status"] == "blocked" and system.monotonic() < deadline:
        system.sleep(max(0.0, min(options.interval, deadline - system.monotonic())))
        latest = check(system, options, need)
        if not (need.startswith(ACCESS_PREFIX) and latest["status"] == "unknown"):
            result = latest
    return result


def is_bundle_cache_file(path: Path) -> bool:
    """A bundle, its resolver JSON, or a temporary file `write_bundle` left behind."""
    name = path.name
    return name.endswith((".md", ".json")) or (name.startswith(".") and name.endswith(".tmp"))


def is_link(path: Path) -> bool:
    """A symbolic link or, on Windows, a junction (`Path.is_junction` exists from Python 3.12)."""
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def prune_bundle_cache(directory: Path, keep_days: float, now: float) -> tuple[int, int]:
    """Delete the cache files not written or reused for `keep_days` days; return (files, bytes).

    Only regular files directly in `directory` that `is_bundle_cache_file` accepts
    are deleted; folders, links and other files stay. A file that another process
    removes first, or that cannot be deleted, is skipped. A cache folder that is
    itself a link or a junction is left alone, since it points elsewhere.
    """
    if is_link(directory) or not directory.is_dir():
        return 0, 0
    cutoff = now - keep_days * 86400
    files = size = 0
    for path in directory.iterdir():
        try:
            if path.is_symlink() or not path.is_file() or not is_bundle_cache_file(path):
                continue
            stat = path.stat()
            if stat.st_mtime >= cutoff:
                continue
            path.unlink()
        except OSError:
            continue
        files += 1
        size += stat.st_size
    return files, size


def repair_disk(system: System, options: argparse.Namespace) -> tuple[dict, str]:
    """Evict old bundle-cache files, recheck the disk, and return the verdict and what was done."""
    files, size = prune_bundle_cache(Path(options.bundle_cache), options.cache_keep_days, system.now())
    action = (
        f"evicted {files} instruction-bundle cache file(s), {size / 1024**2:.1f} MB,"
        f" unused for {options.cache_keep_days:g} days"
    )
    checked = check_disk(system, options)
    if checked["status"] == "ready":
        return {**checked, "status": "repaired", "detail": f"{action}; {checked['detail']}"}, action
    return checked, action


def check_need(
    system: System, options: argparse.Namespace, need: str, first: dict | None = None
) -> tuple[dict, dict]:
    """The first verdict of a need and its final one, after the safe repair and the bounded wait."""
    first = first or check(system, options, need)
    if first["status"] != "blocked":
        return first, first
    result = first
    notes = []
    engine_error = need == "docker" and first["detail"].startswith(DOCKER_ENGINE_ERROR)
    if engine_error and options.repair:
        notes.append("the Docker engine was already running at the first check, so it was not started again")
    elif need == "docker" and options.repair and first["repair"] == docker_start_command(system.platform):
        if system.start_docker():
            seconds = max(options.wait_seconds, DOCKER_REPAIR_WAIT_SECONDS)
            waited = wait_until_ready(system, options, result, seconds)
            if waited["status"] == "ready":
                return first, {**waited, "status": "repaired", "detail": f"started Docker Desktop; {waited['detail']}"}
            return first, {**waited, "detail": f"{waited['detail']} (started Docker Desktop; still blocked after waiting {seconds:g} s)"}
    if need == "disk" and options.repair:
        result, action = repair_disk(system, options)
        if result["status"] == "repaired":
            return first, result
        notes.append(action)
    if options.wait_seconds > 0:
        result = wait_until_ready(system, options, result, options.wait_seconds)
        if result["status"] != "blocked":
            return first, result
        notes.append(f"still blocked after waiting {options.wait_seconds:g} s")
    if notes:
        result = {**result, "detail": f"{result['detail']} ({'; '.join(notes)})"}
    return first, result


def load_repository_entry(name: str, path: Path = NEEDS_FILE) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    repositories = data.get("repositories", {})
    if name not in repositories:
        raise ValueError(f"unknown repository {name!r}; known: {', '.join(sorted(repositories))}")
    return repositories[name]


def load_repository_needs(name: str, path: Path = NEEDS_FILE) -> list[str]:
    return list(load_repository_entry(name, path)["needs"])


def resolve_needs(options: argparse.Namespace) -> list[str]:
    needs: list[str] = []
    if options.repository:
        needs.extend(load_repository_needs(options.repository, Path(options.needs_file)))
    if options.needs:
        needs.extend(part.strip() for part in options.needs.split(",") if part.strip())
    known = list(NEEDS)
    if any(need.startswith(ACCESS_PREFIX) for need in needs):
        from access_probes import load_probes

        known += [ACCESS_PREFIX + name for name in load_probes(Path(options.access_file))]
    unknown = sorted(set(needs) - set(known))
    if unknown:
        raise ValueError(f"unknown need(s) {', '.join(unknown)}; known: {', '.join(known)}")
    if not needs:
        raise ValueError("name at least one need with --needs or --repository")
    return list(dict.fromkeys(needs))


def resolution(final: dict) -> str:
    """How a need blocked at its first check ended: `repaired`, `waited` or `unresolved`."""
    if final["status"] == "repaired":
        return "repaired"
    return "unresolved" if final["status"] == "blocked" else "waited"


def run(system: System, options: argparse.Namespace) -> dict:
    results = []
    blocked = []
    needs = resolve_needs(options)
    probed = access_verdicts(system, options, [need for need in needs if need.startswith(ACCESS_PREFIX)])
    for need in needs:
        first, final = check_need(system, options, need, probed.get(need))
        if first["status"] == "blocked":
            blocked.append({"need": need, "detail": first["detail"], "resolution": resolution(final)})
        results.append(final)
    return {
        "ready": all(item["status"] != "blocked" for item in results),
        "needs": results,
        "blockedNeeds": blocked,
    }


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--needs", help=f"comma-separated needs among {','.join(NEEDS)},access:<id>")
    parser.add_argument("--repository", help="add the needs .agents/environment-needs.json lists for this repository")
    parser.add_argument("--needs-file", default=str(NEEDS_FILE), help=argparse.SUPPRESS)
    parser.add_argument("--access-file", default=str(ACCESS_FILE), help=argparse.SUPPRESS)
    parser.add_argument("--workspace", default=".", help="checkout whose Node pin, ports file and volume are checked")
    parser.add_argument("--sql-host", default="localhost")
    parser.add_argument("--sql-port", type=int, default=0)
    parser.add_argument(
        "--ports-file",
        default="",
        help="workspace-relative JSON file holding sql_server_port or sql_port (default: the repository's portsFile)",
    )
    parser.add_argument("--min-disk-gb", type=float, default=5.0)
    parser.add_argument("--min-memory-gb", type=float, default=2.0)
    parser.add_argument(
        "--repair",
        action="store_true",
        help="start a stopped Docker Desktop and wait for it; on low disk, evict old instruction-bundle cache files",
    )
    parser.add_argument("--cache-keep-days", type=float, default=7.0, help="keep cache files written or reused this recently")
    parser.add_argument("--bundle-cache", default=str(BUNDLE_CACHE), help=argparse.SUPPRESS)
    parser.add_argument("--wait-seconds", type=float, default=0.0, help="recheck every blocked need this long")
    parser.add_argument("--interval", type=float, default=10.0)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, system: System | None = None) -> int:
    try:
        options = parse_args(argv)
    except SystemExit as error:
        return 2 if error.code else 0
    try:
        report = run(system or System(), options)
    except (ValueError, OSError, KeyError, TypeError) as error:
        print(json.dumps({"ready": False, "error": str(error)}, indent=2))
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
