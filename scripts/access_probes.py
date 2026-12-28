#!/usr/bin/env python3
"""Read-only probes of the sign-ins that a project needs on outside services.

`env_preflight.py` runs them for its `access:<id>` needs. `.agents/access-probes.json`
describes each probe: its `command`, the `repair` step that reconnects, and optional
regular expressions `ok`, `expired` and `missing`, a `timeout` in seconds, `isolatedCwd`
(run in an empty temporary folder), `env` (variables added for the command) and `log`
(a file the command writes there, matched with its output). An answer that matches
`transient` (default `TRANSIENT`: rate limit, network or server error) is never
`expired`, since some tools report a failed request as a refused sign-in; a probe that
only reads local state sets it to "". In `command`, `{workspace}`, `{python}` and
`{scripts}` are replaced.

A probe's output can hold account names or tokens: it is matched and discarded, never
returned or printed. Each probe ends `signed-in`, `expired`, `missing` (no sign-in is
set) or `unknown` (timeout, transient error, missing command-line tool or unrecognized
answer).

`python scripts/access_probes.py --jira <workspace>` is the Jira probe: it prints only
`HTTP <status>`, `MISSING` or `UNREACHABLE`.
"""

from __future__ import annotations

import base64
import http.client
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Mapping

from script_helpers import CommandExecutableNotFound, run_bounded

SCRIPTS = Path(__file__).resolve().parent
PROBES_FILE = SCRIPTS.parent / ".agents" / "access-probes.json"
DEFAULT_TIMEOUT = 20.0
PATTERNS = ("ok", "expired", "missing", "transient")
TRANSIENT = (
    r"(?i)rate.?limit|abuse detection|too many requests|HTTP(?: Error:)? (?:429|5\d\d)\b|timed? ?out"
    r"|ENOTFOUND|EAI_AGAIN|ECONN(?:REFUSED|RESET|ABORTED)|ETIMEDOUT|ENETUNREACH|socket hang up"
    r"|FetchError|fetch failed|error connecting to|proxyconnect|dial tcp|no such host|could not resolve"
    r"|\[apiv2\]\[status\] \S+ \S+ (?:429|5\d\d)\b|Failed to fetch auth token: (?:429|5\d\d)\b"
    r"|status(?: code|:) (?:429|5\d\d)\b|bot challenge"
)
# No prompt and no browser: a probe must answer or fail, never wait for the user.
QUIET_ENVIRONMENT = {
    "BROWSER": "false",
    "CI": "1",
    "GH_PROMPT_DISABLED": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "NO_COLOR": "1",
}


def load_probes(path: Path = PROBES_FILE) -> dict[str, dict]:
    probes = json.loads(path.read_text(encoding="utf-8")).get("probes")
    if not isinstance(probes, dict) or not probes:
        raise ValueError(f"{path.name} lists no probe")
    for name, probe in probes.items():
        command = probe.get("command")
        if not command or not isinstance(command, list) or not all(isinstance(part, str) for part in command):
            raise ValueError(f"probe {name!r} needs a command list")
        if not str(probe.get("repair", "")).strip():
            raise ValueError(f"probe {name!r} needs a repair step")
        variables = probe.get("env", {})
        if not isinstance(variables, dict) or not all(isinstance(value, str) for value in variables.values()):
            raise ValueError(f"probe {name!r} needs env values that are text")
        for key in PATTERNS:
            try:
                re.compile(probe.get(key, ""))
            except re.error as error:
                raise ValueError(f"probe {name!r} has an invalid {key} pattern: {error}") from None
    return probes


def classify(probe: dict, code: int, text: str) -> tuple[str, str]:
    if probe.get("missing") and re.search(probe["missing"], text):
        return "missing", "no sign-in is set"
    if code == 0 and (not probe.get("ok") or re.search(probe["ok"], text)):
        return "signed-in", "signed in"
    transient = probe.get("transient", TRANSIENT)
    if transient and re.search(transient, text):
        return "unknown", f"rate limit, network or server error (exit {code})"
    if probe.get("expired") and re.search(probe["expired"], text):
        return "expired", f"the sign-in is refused, expired or absent (exit {code})"
    return "unknown", f"unrecognized answer (exit {code})"


def run_probe(probe: dict, workspace: Path, env: Mapping[str, str], which: Callable[[str], str | None]) -> tuple[str, str]:
    values = {"{workspace}": str(workspace), "{python}": sys.executable, "{scripts}": str(SCRIPTS)}
    command = []
    for part in probe["command"]:
        for placeholder, value in values.items():
            part = part.replace(placeholder, value)
        command.append(part)
    program = which(command[0])
    if not program:
        return "unknown", f"`{Path(command[0]).name}` is not installed or not on PATH"
    timeout = float(probe.get("timeout", DEFAULT_TIMEOUT))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
        try:
            done = run_bounded(
                [program, *command[1:]],
                timeout=timeout,
                stdin=subprocess.DEVNULL,
                merge_output=True,
                env={**env, **QUIET_ENVIRONMENT, **probe.get("env", {})},
                cwd=scratch if probe.get("isolatedCwd") else workspace,
            )
        except subprocess.TimeoutExpired:
            return "unknown", f"no answer in {timeout:g} s"
        except CommandExecutableNotFound:
            return "unknown", f"`{Path(command[0]).name}` cannot be started"
        text = done.stdout
        log = probe.get("log") and Path(scratch, probe["log"])
        if log and log.is_file():
            text += log.read_text(encoding="utf-8", errors="replace")
    return classify(probe, done.returncode, text)


def run_probes(
    probes: Mapping[str, dict],
    workspace: Path,
    env: Mapping[str, str],
    which: Callable[[str], str | None] = shutil.which,
) -> dict[str, tuple[str, str]]:
    """Run every probe at once; a probe that fails to run is `unknown` and hides no other."""

    def guarded(probe: dict) -> tuple[str, str]:
        try:
            return run_probe(probe, workspace.resolve(), env, which)
        except Exception as error:  # the message could quote the output, so only the type is kept
            return "unknown", f"the probe failed to run ({type(error).__name__})"

    if not probes:
        return {}
    with ThreadPoolExecutor(len(probes)) as pool:
        return dict(zip(probes, pool.map(guarded, probes.values())))


def probe_jira(workspace: Path) -> str:
    """One authenticated read of the signed-in Jira user; the answer's body is not read."""
    import os

    from env_preflight import JIRA_VARIABLES, jira_values
    from route_target import stored_secret

    values = jira_values(os.environ, workspace, stored_secret)
    if len(values) < len(JIRA_VARIABLES):
        return "MISSING"
    url, email, token = (values[name] for name in JIRA_VARIABLES)
    if not url.startswith("https://"):
        return "UNREACHABLE"
    request = urllib.request.Request(url.rstrip("/") + "/rest/api/3/myself")
    basic = base64.b64encode(f"{email}:{token}".encode()).decode()
    request.add_unredirected_header("Authorization", "Basic " + basic)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return f"HTTP {response.status}"
    except urllib.error.HTTPError as error:
        return f"HTTP {error.code}"
    except (OSError, ValueError, http.client.HTTPException):
        return "UNREACHABLE"


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--jira":
        sys.exit("usage: access_probes.py --jira <workspace>")
    status = probe_jira(Path(sys.argv[2]))
    print(status)
    sys.exit(0 if status == "HTTP 200" else 1)
