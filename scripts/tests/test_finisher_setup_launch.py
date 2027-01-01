from __future__ import annotations

import ctypes
import importlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

setup_launch = importlib.import_module("finisher_setup_launch")
script_helpers = importlib.import_module("script_helpers")

COMMAND = ["powershell", "-NoProfile", "-Command", "& { 'run' }"]
OPTIONS = {"cwd": "C:\\work", "creationflags": 512}
REAL_TIME_ANSWER_SECONDS = 60

FAKE_SETUP = """
[CmdletBinding()] param([Parameter(ValueFromRemainingArguments)]$Rest)
Write-Host 'before the session ends'
$client = New-Object System.Net.Sockets.TcpClient('127.0.0.1', __PORT__)
$stream = $client.GetStream()
$reader = New-Object System.IO.StreamReader($stream)
$writer = New-Object System.IO.StreamWriter($stream)
$writer.AutoFlush = $true
$writer.WriteLine((@{ pid = $PID; codexHome = $env:CODEX_HOME; secret = $env:FAKE_TOKEN; cwd = "$PWD" } | ConvertTo-Json -Compress))
[void]$reader.ReadLine()
Write-Host 'after the session ended'
$writer.WriteLine('finished')
$client.Close()
"""

PARENT = """
import sys
from pathlib import Path
from unittest import mock
sys.path.insert(0, sys.argv[1])
import finisher_check
import finisher_setup_launch as launcher
if sys.argv[5] == "child":
    launcher._start_outside_job = lambda command, cwd: False
print(launcher.launch_setups(*map(Path, sys.argv[2:5])), flush=True)
sys.stdin.read()
"""


class StartDetachedTests(unittest.TestCase):
    def _start(self, name: str, outcome, environment: dict[str, str] | None = None) -> tuple[mock.Mock, mock.Mock]:
        with mock.patch.object(setup_launch.os, "name", name), \
                mock.patch.dict(setup_launch.os.environ, environment or {}), \
                mock.patch.object(setup_launch.subprocess, "run", side_effect=[outcome]) as run, \
                mock.patch.object(setup_launch.subprocess, "Popen") as popen:
            setup_launch._start_detached(COMMAND, **OPTIONS)
        return run, popen

    def test_windows_creates_the_process_through_wmi_only(self) -> None:
        run, popen = self._start("nt", subprocess.CompletedProcess([], 0))
        popen.assert_not_called()
        self.assertIn("Win32_Process", run.call_args.args[0][-1])
        environment = run.call_args.kwargs["env"]
        self.assertEqual(environment["AGENT_CONTEXT_SETUP_FOLDER"], OPTIONS["cwd"])
        self.assertTrue(environment["AGENT_CONTEXT_SETUP_COMMAND"].startswith("powershell -NoProfile -Command "))
        self.assertIn("& { 'run' }", environment["AGENT_CONTEXT_SETUP_COMMAND"])
        self.assertLess(run.call_args.kwargs["timeout"], 15)

    def test_a_failed_wmi_creation_starts_a_child_process(self) -> None:
        failures = {
            "refused": subprocess.CompletedProcess([], 8),
            "helper-error": subprocess.CompletedProcess([], 1),
            "timeout": subprocess.TimeoutExpired("powershell", 5),
            "not-started": OSError("no memory"),
            "too-long": ValueError("the environment variable is longer than 32767 characters"),
        }
        for name, outcome in failures.items():
            with self.subTest(name):
                _, popen = self._start("nt", outcome)
                popen.assert_called_once_with(COMMAND, **OPTIONS)

    def test_other_systems_start_a_child_process(self) -> None:
        run, popen = self._start("posix", AssertionError("WMI must not be used"))
        run.assert_not_called()
        popen.assert_called_once_with(COMMAND, **OPTIONS)

    def test_only_the_listed_variables_reach_the_command_line(self) -> None:
        run, _ = self._start(
            "nt", subprocess.CompletedProcess([], 0), {"CODEX_HOME": "C:\\o'brien\\codex", "FAKE_TOKEN": "hidden-value"}
        )
        line = run.call_args.kwargs["env"]["AGENT_CONTEXT_SETUP_COMMAND"]
        self.assertIn("$env:CODEX_HOME = 'C:\\o''brien\\codex'; ", line)
        self.assertNotIn("FAKE_TOKEN", line)
        self.assertNotIn("hidden-value", line)

    def test_the_helper_does_not_inherit_the_module_path(self) -> None:
        run, _ = self._start("nt", subprocess.CompletedProcess([], 0), {"PSModulePath": "C:\\pwsh7\\Modules"})
        self.assertNotIn("PSMODULEPATH", {name.upper() for name in run.call_args.kwargs["env"]})


class LaunchRecordTests(unittest.TestCase):
    def test_typographic_apostrophes_are_doubled(self) -> None:
        for mark in "'\u2018\u2019\u201a\u201b":
            with self.subTest(ascii(mark)):
                self.assertEqual(setup_launch._ps_quote(f"l{mark}autre"), f"'l{mark}{mark}autre'")

    def test_the_attempt_is_recorded_before_the_launch(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            base = Path(name).resolve()
            (base / ".agents").mkdir()
            state = {"repositoryPath": str(base), "head": "old", "adapters": [{"client": "Claude"}]}
            (base / ".agents" / "agent-context.setup-state.json").write_text(json.dumps(state), encoding="utf-8")
            attempts = base / "launches" / "setup-attempts.json"
            seen = []

            def launch(command, **options) -> None:
                seen.append(json.loads(attempts.read_text(encoding="utf-8"))["Claude"]["head"])

            answers = {"rev-parse": "new", "diff": ".agents/routing.json"}
            with mock.patch.object(setup_launch, "_run_git", side_effect=lambda root, *args: answers[args[0]]), \
                    mock.patch.object(setup_launch.shutil, "which", return_value="powershell"):
                self.assertEqual(setup_launch.launch_setups(base, base, base / "launches", launch), ["Claude"])
            self.assertEqual(seen, ["new"])


@unittest.skipUnless(os.name == "nt" and shutil.which("powershell"), "needs Windows PowerShell")
class SessionJobTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(dir=os.path.realpath(tempfile.gettempdir()), ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name) / "Zoé O'Brien"
        self.root, self.home, self.folder = (self.base / name for name in ("repo", "home", "launches"))
        self.server = socket.create_server(("127.0.0.1", 0))
        self.server.settimeout(REAL_TIME_ANSWER_SECONDS)
        self.addCleanup(self.server.close)
        setup = self.root / "setup" / "claude-local" / "setup-claude-agent-context.ps1"
        setup.parent.mkdir(parents=True)
        (self.home / ".agents").mkdir(parents=True)
        self._git("init", "-q")
        self._git("commit", "-q", "--allow-empty", "-m", "one")
        state = {"repositoryPath": str(self.root), "head": self._git("rev-parse", "HEAD"), "adapters": [{"client": "Claude"}]}
        (self.home / ".agents" / "agent-context.setup-state.json").write_text(json.dumps(state), encoding="utf-8")
        setup.write_text(FAKE_SETUP.replace("__PORT__", str(self.server.getsockname()[1])), encoding="utf-8")
        (self.root / "setup" / "validate-local-agent-setup.ps1").write_text("Write-Output 'validated'\n", encoding="utf-8")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "two")

    def _git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.hooksPath=", *args],
            capture_output=True, text=True, check=True,
        ).stdout.strip()

    def _end_session_during_setup(self, launch: str) -> tuple[dict, str, str]:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
        command = [sys.executable, "-c", PARENT, str(SCRIPTS), str(self.root), str(self.home), str(self.folder), launch]
        environment = {**os.environ, "CODEX_HOME": str(self.base / "l’autre codex"), "FAKE_TOKEN": "hidden-value"}
        with script_helpers._WindowsJob() as job:
            parent = job.launch(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=environment,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            with parent:
                connection, _ = self.server.accept()
                with connection, connection.makefile(encoding="utf-8") as stream:
                    connection.settimeout(REAL_TIME_ANSWER_SECONDS)
                    started = json.loads(stream.readline())
                    setup = kernel.OpenProcess(0x00100000, False, started["pid"])
                    self.addCleanup(kernel.CloseHandle, setup)
                    self.assertTrue(job.terminate(job.handle, 1))
                    parent.wait(REAL_TIME_ANSWER_SECONDS)
                    try:
                        connection.sendall(b"go\n")
                        answer = stream.readline().strip()
                    except ConnectionError:
                        answer = ""
                self.assertEqual(kernel.WaitForSingleObject(setup, REAL_TIME_ANSWER_SECONDS * 1000), 0)
        (log,) = self.folder.glob("setups-*.log")
        return started, answer, log.read_text(encoding="utf-8-sig")

    def test_the_setup_runs_to_its_end_after_the_session_job_ends(self) -> None:
        started, answer, log = self._end_session_during_setup("default")
        self.assertEqual(answer, "finished")
        lines = log.splitlines()
        self.assertRegex(lines[0], r"^Setup launch started .*, process \d+, outside the session job: True$")
        self.assertEqual(lines[1:4], ["before the session ends", "after the session ended", "validated"])
        self.assertRegex(lines[-1], r"^Setup launch ended ")
        self.assertEqual(started["codexHome"], str(self.base / "l’autre codex"))
        self.assertIsNone(started["secret"])
        self.assertEqual(started["cwd"], str(self.root))
        self.assertEqual((self.folder / "setup-Claude.head").read_text(encoding="utf-8"), self._git("rev-parse", "HEAD"))

    def test_an_interrupted_child_process_leaves_a_log_without_an_end(self) -> None:
        _, answer, log = self._end_session_during_setup("child")
        self.assertEqual(answer, "")
        self.assertRegex(log, r"^Setup launch started .*, outside the session job: False\n")
        self.assertNotIn("Setup launch ended", log)
        self.assertFalse((self.folder / "setup-Claude.head").exists())


if __name__ == "__main__":
    unittest.main()
