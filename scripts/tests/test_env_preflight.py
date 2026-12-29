import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import access_probes
import env_preflight


ENGINE_500 = (
    "request returned 500 Internal Server Error for API route and version"
    " http://%2F%2F.%2Fpipe%2FdockerDesktopLinuxEngine/v1.47/info,"
    " check if the server supports the requested API version\n"
)


class StartDockerTest(unittest.TestCase):
    def start(self, exit_code):
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder, "Docker", "Docker", "Docker Desktop.exe")
            program.parent.mkdir(parents=True)
            program.write_bytes(b"")
            system = env_preflight.System()
            system.platform, system.env = "win32", {"ProgramFiles": folder}
            with mock.patch.object(system, "run", return_value=(exit_code, "")) as run, \
                    mock.patch.object(env_preflight.subprocess, "Popen") as popen:
                self.assertTrue(system.start_docker())
        self.assertIn("Win32_Process -MethodName Create", run.call_args.args[0][-1])
        return popen.call_count

    def test_windows_starts_docker_outside_the_session_and_falls_back_to_a_direct_start(self):
        self.assertEqual(self.start(0), 0)
        self.assertEqual(self.start(1), 1)


class FakeSystem(env_preflight.System):
    def __init__(self, home, **state):
        self.platform = state.get("platform", "win32")
        self.env = dict(state.get("env", {}))
        self.home = Path(home)
        self.tools = set(state.get("tools", {"docker", "node"}))
        self.docker_up = list(state.get("docker_up", [True]))
        error = state.get("docker_error", "")
        self.docker_error = list(error) if isinstance(error, (list, tuple)) else [error]
        self.port_up = list(state.get("port_up", [True]))
        self.node_version = state.get("node_version", "v24.1.0")
        free = state.get("free_gb", 50.0)
        self.free_gb = list(free) if isinstance(free, (list, tuple)) else [free]
        memory = state.get("memory_gb", 8.0)
        self.memory_values = list(memory) if isinstance(memory, (list, tuple)) else [memory]
        commit = state.get("commit_gb")
        self.commit_gb = list(commit) if isinstance(commit, (list, tuple)) else [commit]
        self.can_start_docker = state.get("can_start_docker", True)
        self.stored = dict(state.get("stored", {}))
        self.access = dict(state.get("access", {}))
        self.probed = []
        self.started = 0
        self.clock = 0.0
        self.ports = []

    def access_states(self, probes, workspace):
        self.probed.append(sorted(probes))
        return {name: (self._next(self.access[name]), "detail") for name in probes}

    def stored_secret(self, target):
        return self.stored.get(target, "")

    def which(self, name):
        return f"/bin/{name}" if name in self.tools else None

    def _next(self, values):
        return values.pop(0) if len(values) > 1 else values[0]

    def run_capture(self, args, timeout=20):
        if args[0] == "docker":
            state = self._next(self.docker_up)
            error = self._next(self.docker_error)
            if state == "engine-500":
                return 1, "", ENGINE_500
            if state == "engine-500-stdout":
                return 1, f"Server:\nERROR: {ENGINE_500}", ""
            return (0, "27.1.0\n", "") if state else (1, "", error)
        return (*self.run(args, timeout), "")

    def run(self, args, timeout=20):
        if args[0] == "docker":
            return self.run_capture(args, timeout)[:2]
        if args[0] == "node":
            return 0, self.node_version + "\n"
        return 127, ""

    def port_open(self, host, port, timeout=3):
        self.ports.append((host, port))
        return self._next(self.port_up)

    def disk_free_gb(self, path):
        return self._next(self.free_gb)

    def memory_gb(self):
        return self._next(self.memory_values), self._next(self.commit_gb)

    def start_docker(self):
        self.started += 1
        return self.can_start_docker

    def monotonic(self):
        return self.clock

    def sleep(self, seconds):
        self.clock += seconds


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        browsers = self.root / "local" / "ms-playwright" / "chromium-1100"
        browsers.mkdir(parents=True)
        self.env = {
            "LOCALAPPDATA": str(self.root / "local"),
            "JIRA_BASE_URL": "https://example.invalid",
            "JIRA_EMAIL": "agent@example.invalid",
            "JIRA_API_TOKEN": "secret-token-value",
        }

    def tearDown(self):
        self.directory.cleanup()

    def system(self, **state):
        state.setdefault("env", self.env)
        return FakeSystem(self.root / "home", **state)

    def call(self, system, *args):
        output = io.StringIO()
        defaults = ["--workspace", str(self.workspace), "--bundle-cache", str(self.root / "bundles")]
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            status = env_preflight.main([*defaults, *args], system)
        return status, json.loads(output.getvalue()) if output.getvalue().strip() else None

    def statuses(self, report):
        return {item["need"]: item["status"] for item in report["needs"]}

    def test_all_ready(self):
        status, report = self.call(self.system(), "--needs", ",".join(env_preflight.NEEDS))
        self.assertEqual(status, 0)
        self.assertTrue(report["ready"])
        self.assertEqual(set(self.statuses(report).values()), {"ready"})
        self.assertEqual(report["blockedNeeds"], [])
        self.assertNotIn("secret-token-value", json.dumps(report))

    def test_docker_down_is_blocked_with_repair_and_record_entry(self):
        status, report = self.call(self.system(docker_up=[False]), "--needs", "docker")
        self.assertEqual(status, 1)
        need = report["needs"][0]
        self.assertEqual(need["status"], "blocked")
        self.assertIn("Docker Desktop.exe", need["repair"])
        self.assertNotIn("recordLine", need)
        self.assertEqual(
            report["blockedNeeds"],
            [{"need": "docker", "detail": "the Docker daemon does not answer", "resolution": "unresolved"}],
        )

    def test_docker_cli_missing(self):
        status, report = self.call(self.system(tools={"node"}), "--needs", "docker", "--repair")
        self.assertEqual(status, 1)
        self.assertIn("not on PATH", report["needs"][0]["detail"])

    def test_repair_starts_docker_and_waits(self):
        system = self.system(docker_up=[False, False, True])
        status, report = self.call(system, "--needs", "docker", "--repair", "--interval", "5")
        self.assertEqual(status, 0)
        self.assertEqual(report["needs"][0]["status"], "repaired")
        self.assertEqual(report["blockedNeeds"][0]["resolution"], "repaired")
        self.assertEqual(system.started, 1)
        self.assertEqual(system.clock, 10)

    def test_repair_gives_up_after_the_bound(self):
        system = self.system(docker_up=[False])
        status, report = self.call(system, "--needs", "docker", "--repair", "--interval", "60")
        self.assertEqual(status, 1)
        self.assertEqual(
            report["needs"][0]["detail"],
            "the Docker daemon does not answer (started Docker Desktop; still blocked after waiting 180 s)",
        )
        self.assertEqual(system.clock, 180)

    def test_repair_without_docker_desktop_installed(self):
        system = self.system(docker_up=[False], can_start_docker=False)
        status, report = self.call(system, "--needs", "docker", "--repair")
        self.assertEqual(status, 1)
        self.assertEqual(report["needs"][0]["detail"], "the Docker daemon does not answer")

    def test_engine_answering_500_is_told_apart_with_a_restart_repair(self):
        status, report = self.call(self.system(docker_up=["engine-500"]), "--needs", "docker")
        self.assertEqual(status, 1)
        need = report["needs"][0]
        self.assertEqual(need["status"], "blocked")
        self.assertIn("HTTP 500", need["detail"])
        self.assertIn("docker desktop restart", need["repair"])
        self.assertIn("Troubleshoot > Restart Docker Desktop", need["repair"])
        self.assertEqual(report["blockedNeeds"][0]["detail"], need["detail"])

    def test_repair_does_not_start_a_running_engine_that_answers_500(self):
        system = self.system(docker_up=["engine-500"])
        status, report = self.call(system, "--needs", "docker", "--repair", "--wait-seconds", "30", "--interval", "10")
        self.assertEqual(status, 1)
        need = report["needs"][0]
        self.assertEqual(system.started, 0)
        self.assertEqual(system.clock, 30)
        self.assertIn("not started again", need["detail"])
        self.assertIn("still blocked after waiting 30 s", need["detail"])
        self.assertIn("docker desktop restart", need["repair"])

    def test_started_docker_ends_with_an_engine_error(self):
        system = self.system(docker_up=[False, "engine-500"])
        status, report = self.call(system, "--needs", "docker", "--repair", "--interval", "60")
        self.assertEqual(status, 1)
        need = report["needs"][0]
        self.assertEqual(need["status"], "blocked")
        self.assertEqual(
            need["detail"],
            "the Docker engine runs but answers HTTP 500 (Internal Server Error)"
            " (started Docker Desktop; still blocked after waiting 180 s)",
        )
        self.assertEqual(need["repair"], env_preflight.docker_restart_command("win32"))
        self.assertEqual(system.started, 1)
        self.assertEqual(system.clock, 180)
        self.assertEqual(
            report["blockedNeeds"],
            [{"need": "docker", "detail": "the Docker daemon does not answer", "resolution": "unresolved"}],
        )

    def test_engine_error_ends_with_an_unreachable_daemon(self):
        system = self.system(docker_up=["engine-500", False])
        status, report = self.call(system, "--needs", "docker", "--repair", "--wait-seconds", "30", "--interval", "10")
        self.assertEqual(status, 1)
        need = report["needs"][0]
        self.assertEqual(need["status"], "blocked")
        self.assertEqual(
            need["detail"],
            "the Docker daemon does not answer (the Docker engine was already running at the first check,"
            " so it was not started again; still blocked after waiting 30 s)",
        )
        self.assertEqual(need["repair"], env_preflight.docker_start_command("win32"))
        self.assertEqual(system.started, 0)
        self.assertEqual(system.clock, 30)
        self.assertEqual(
            report["blockedNeeds"],
            [{
                "need": "docker",
                "detail": "the Docker engine runs but answers HTTP 500 (Internal Server Error)",
                "resolution": "unresolved",
            }],
        )

    def test_docker_http_errors_from_real_capture(self):
        system = env_preflight.System()
        system.platform = "win32"
        args = ["docker", "info", "--format", "{{.ServerVersion}}"]
        cases = (
            ("503 Service Unavailable", "the Docker engine runs but answers HTTP 503 (Service Unavailable)",
             env_preflight.docker_restart_command(system.platform)),
            ("404 Not Found", "the Docker daemon does not answer", env_preflight.docker_start_command(system.platform)),
        )
        for error, detail, repair in cases:
            with self.subTest(error=error):
                stderr = ENGINE_500.replace("500 Internal Server Error", error)
                completed = subprocess.CompletedProcess(args, 1, "", stderr)
                with mock.patch.object(system, "which", return_value="docker"), mock.patch.object(
                    env_preflight.subprocess, "run", return_value=completed
                ) as run:
                    status, report = self.call(system, "--needs", "docker")
                self.assertEqual(status, 1)
                self.assertEqual(report["needs"][0], {"need": "docker", "status": "blocked", "detail": detail, "repair": repair})
                run.assert_called_once_with(
                    args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, check=False
                )

    def test_engine_answering_500_recovers_during_the_wait(self):
        system = self.system(docker_up=["engine-500", "engine-500", True])
        status, report = self.call(system, "--needs", "docker", "--repair", "--wait-seconds", "60", "--interval", "10")
        self.assertEqual(status, 0)
        self.assertEqual(system.started, 0)
        self.assertEqual(report["needs"][0]["status"], "ready")
        self.assertEqual(report["blockedNeeds"][0]["resolution"], "waited")

    def test_engine_500_printed_on_standard_output_is_recognized(self):
        status, report = self.call(self.system(docker_up=["engine-500-stdout"]), "--needs", "docker")
        self.assertEqual(status, 1)
        self.assertIn("HTTP 500", report["needs"][0]["detail"])

    def test_engine_restart_command_on_linux(self):
        error = "request returned 503 Service Unavailable for API route http://%2Fvar%2Frun%2Fdocker.sock/v1.47/info"
        status, report = self.call(
            self.system(docker_up=[False], docker_error=error, platform="linux"), "--needs", "docker"
        )
        self.assertEqual(status, 1)
        self.assertEqual(report["needs"][0]["repair"], "sudo systemctl restart docker")

    def test_remote_docker_http_error_does_not_suggest_local_restart(self):
        for platform in ("win32", "linux", "darwin"):
            for route in (
                "tcp://remote:2376/info",
                "tcp://dockerDesktopLinuxEngine.example.com:2376/info",
                "http://remote/info?pipe=http://%2F%2F.%2Fpipe%2FdockerDesktopLinuxEngine/v1.51/info",
                "http://%2F%2F.%2Fpipe%2FdockerDesktopLinuxEngineOther/v1.51/info",
            ):
                with self.subTest(platform=platform, route=route):
                    error = f"request returned 503 Service Unavailable for API route {route}"
                    system = self.system(docker_up=[False], docker_error=error, platform=platform)
                    status, report = self.call(system, "--needs", "docker", "--repair")
                    self.assertEqual(status, 1)
                    self.assertIn("HTTP 503", report["needs"][0]["detail"])
                    self.assertIn("active Docker context", report["needs"][0]["repair"])
                    self.assertEqual(system.started, 0)

    def test_local_windows_engine_pipe_reports_manual_restart(self):
        error = "500 Internal Server Error for API route and version npipe:////./pipe/dockerDesktopWindowsEngine/info"
        system = self.system(docker_up=[False], docker_error=error)
        status, report = self.call(system, "--needs", "docker", "--repair")
        self.assertEqual(status, 1)
        self.assertIn("Troubleshoot > Restart Docker Desktop", report["needs"][0]["repair"])
        self.assertEqual(system.started, 0)

    def test_bare_http_500_recovers_without_launching_docker(self):
        system = self.system(docker_up=[False, True], docker_error="500 Internal Server Error")
        status, report = self.call(system, "--needs", "docker", "--repair", "--wait-seconds", "30", "--interval", "10")
        self.assertEqual(status, 0)
        self.assertEqual(report["needs"][0]["status"], "ready")
        self.assertEqual(report["blockedNeeds"], [{
            "need": "docker",
            "detail": "the Docker engine runs but answers HTTP 500 (Internal Server Error)",
            "resolution": "waited",
        }])
        self.assertEqual(system.started, 0)
        self.assertEqual(system.clock, 10)

    def test_sqlserver_wait_until_ready_or_bound(self):
        system = self.system(port_up=[False, False, True])
        status, report = self.call(system, "--needs", "sqlserver", "--wait-seconds", "30", "--interval", "10")
        self.assertEqual(status, 0)
        self.assertEqual(system.clock, 20)
        self.assertEqual(report["blockedNeeds"][0]["resolution"], "waited")
        system = self.system(port_up=[False])
        status, report = self.call(system, "--needs", "sqlserver", "--wait-seconds", "25", "--interval", "10")
        self.assertEqual(status, 1)
        self.assertEqual(system.clock, 25)
        self.assertEqual(report["needs"][0]["detail"], "nothing listens on localhost:1433 (still blocked after waiting 25 s)")
        self.assertEqual(
            report["blockedNeeds"],
            [{"need": "sqlserver", "detail": "nothing listens on localhost:1433", "resolution": "unresolved"}],
        )

    def test_every_need_waits_and_resumes(self):
        system = self.system(memory_gb=[1.0, 1.0, 4.0], free_gb=[2.0, 9.0])
        status, report = self.call(system, "--needs", "memory,disk", "--wait-seconds", "60", "--interval", "10")
        self.assertEqual(status, 0)
        self.assertEqual(self.statuses(report), {"memory": "ready", "disk": "ready"})
        self.assertEqual([item["resolution"] for item in report["blockedNeeds"]], ["waited", "waited"])
        self.assertEqual(system.clock, 30)

    def write_cache(self, name, age_days, size=1024):
        cache = self.root / "bundles"
        cache.mkdir(exist_ok=True)
        path = cache / name
        path.write_bytes(b"x" * size)
        stamp = time.time() - age_days * 86400
        os.utime(path, (stamp, stamp))
        return path

    def test_disk_repair_evicts_only_old_bundle_cache_files(self):
        old = [self.write_cache(name, 10) for name in ("a.md", "a.json", ".b.md.123.tmp")]
        recent = self.write_cache("c.md", 1)
        other = self.write_cache("notes.txt", 30)
        (self.root / "bundles" / "nested.md").mkdir()
        system = self.system(free_gb=[2.0, 8.0])
        status, report = self.call(system, "--needs", "disk", "--repair")
        self.assertEqual(status, 0)
        need = report["needs"][0]
        self.assertEqual(need["status"], "repaired")
        self.assertTrue(need["detail"].startswith("evicted 3 instruction-bundle cache file(s), 0.0 MB, unused for 7 days; 8.0 GB free"))
        self.assertEqual(report["blockedNeeds"], [{"need": "disk", "detail": "2.0 GB free, under 5.0 GB", "resolution": "repaired"}])
        self.assertFalse(any(path.exists() for path in old))
        self.assertTrue(recent.exists() and other.exists() and (self.root / "bundles" / "nested.md").is_dir())

    def test_disk_repair_not_enough_then_waits(self):
        self.write_cache("a.md", 10)
        system = self.system(free_gb=[2.0, 3.0])
        status, report = self.call(system, "--needs", "disk", "--repair", "--cache-keep-days", "14")
        self.assertEqual(status, 1)
        self.assertTrue((self.root / "bundles" / "a.md").exists())
        self.assertEqual(
            report["needs"][0]["detail"],
            "3.0 GB free, under 5.0 GB (evicted 0 instruction-bundle cache file(s), 0.0 MB, unused for 14 days)",
        )
        system = self.system(free_gb=[2.0, 3.0, 6.0])
        status, report = self.call(system, "--needs", "disk", "--repair", "--wait-seconds", "20", "--interval", "10")
        self.assertEqual((status, report["blockedNeeds"][0]["resolution"]), (0, "waited"))
        self.assertFalse((self.root / "bundles" / "a.md").exists())

    def test_disk_without_repair_deletes_nothing(self):
        path = self.write_cache("a.md", 30)
        status, report = self.call(self.system(free_gb=[2.0]), "--needs", "disk")
        self.assertEqual(status, 1)
        self.assertTrue(path.exists())

    def test_prune_without_cache_folder(self):
        self.assertEqual(env_preflight.prune_bundle_cache(self.root / "missing", 7, time.time()), (0, 0))

    def test_prune_leaves_a_linked_cache_folder_alone(self):
        target = self.write_cache("a.md", 30).parent
        link = self.root / "linked"
        try:
            link.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("this system cannot create a directory link")
        self.assertEqual(env_preflight.prune_bundle_cache(link, 7, time.time()), (0, 0))
        self.assertTrue((target / "a.md").exists())

    def test_sqlserver_port_from_the_repository_ports_file_or_option(self):
        (self.workspace / ".stack").mkdir()
        (self.workspace / ".stack" / "ports.json").write_text(json.dumps({"sql_port": 14330}), encoding="utf-8")
        needs_file = self.root / "needs.json"
        needs_file.write_text(json.dumps({"repositories": {
            "app": {"needs": ["disk"], "portsFile": ".stack/ports.json"},
            "bare": {"needs": ["disk"]},
        }}), encoding="utf-8")
        system = self.system()
        app = ("--needs-file", str(needs_file), "--repository", "app", "--needs", "sqlserver")
        self.call(system, *app)
        self.call(system, *app, "--sql-port", "1500", "--sql-host", "db")
        self.call(system, "--needs-file", str(needs_file), "--repository", "bare", "--needs", "sqlserver")
        self.call(system, "--needs", "sqlserver")
        (self.workspace / ".stack" / "other.json").write_text(json.dumps({"sql_port": 14331}), encoding="utf-8")
        self.call(system, *app, "--ports-file", ".stack/other.json")
        self.assertEqual(system.ports, [
            ("localhost", 14330), ("db", 1500), ("localhost", 1433), ("localhost", 1433), ("localhost", 14331),
        ])

    def test_sqlserver_port_from_the_ports_file_option_keys(self):
        (self.workspace / ".stack").mkdir()
        lock = self.workspace / ".stack" / "ports.json"
        lock.write_text(json.dumps({"sql_server_port": 41345, "api_port": 42168}), encoding="utf-8")
        sql = ("--needs", "sqlserver", "--ports-file", ".stack/ports.json")
        system = self.system()
        self.call(system, *sql)
        self.assertEqual(system.ports, [("localhost", 41345)])
        lock.write_text(json.dumps({"sql_server_port": 41345, "sql_port": 14330}), encoding="utf-8")
        system = self.system()
        self.call(system, *sql)
        self.assertEqual(system.ports, [("localhost", 41345)])
        lock.write_text(json.dumps({"sql_server_port": 31346}), encoding="utf-8-sig")
        system = self.system()
        self.call(system, *sql)
        self.assertEqual(system.ports, [("localhost", 31346)])
        lock.write_text("{}", encoding="utf-8")
        system = self.system()
        self.call(system, *sql)
        self.assertEqual(system.ports, [("localhost", 1433)])

    def test_node_pins(self):
        cases = (
            (".nvmrc", "24\n", "v24.1.0", "ready"),
            (".nvmrc", "v14.21.3\n", "v24.1.0", "blocked"),
            (".nvmrc", "﻿14\n", "v24.1.0", "blocked"),
            ("package.json", json.dumps({"engines": {"node": ">=20"}}), "v24.1.0", "ready"),
            ("package.json", json.dumps({"engines": {"node": "14.x"}}), "v24.1.0", "blocked"),
            ("package.json", json.dumps({"engines": {"node": "^20 || ^22"}}), "v24.1.0", "ready"),
        )
        for name, content, version, expected in cases:
            with self.subTest(name=name, content=content):
                for stale in (".nvmrc", "package.json"):
                    (self.workspace / stale).unlink(missing_ok=True)
                (self.workspace / name).write_text(content, encoding="utf-8")
                status, report = self.call(self.system(node_version=version), "--needs", "node")
                self.assertEqual(report["needs"][0]["status"], expected)
                if expected == "blocked":
                    self.assertTrue(report["needs"][0]["repair"].startswith("nvm use "))

    def test_command_output_is_decoded_as_utf8_with_replacement(self):
        code = "import sys; sys.stdout.buffer.write('caf\\u00e9 '.encode('utf-8') + bytes([0x81]))"
        with mock.patch("locale.getpreferredencoding", return_value="cp1252"):
            status, output = env_preflight.System().run([sys.executable, "-c", code])
        self.assertEqual(status, 0)
        self.assertEqual(output, "café �")

    def test_failed_command_preserves_stderr_for_docker_diagnosis(self):
        code = "import sys; sys.stderr.write('500 Internal Server Error'); sys.exit(1)"
        system = env_preflight.System()
        status, output, errors = system.run_capture([sys.executable, "-c", code])
        self.assertEqual((status, output, errors), (1, "", "500 Internal Server Error"))
        self.assertEqual(system.run([sys.executable, "-c", code]), (1, ""))

    def test_node_missing(self):
        status, report = self.call(self.system(tools={"docker"}), "--needs", "node")
        self.assertEqual((status, report["needs"][0]["status"]), (1, "blocked"))

    def test_playwright(self):
        env = {**self.env, "LOCALAPPDATA": str(self.root / "empty")}
        status, report = self.call(self.system(env=env), "--needs", "playwright")
        self.assertEqual(status, 1)
        self.assertIn("npx playwright install", report["needs"][0]["repair"])
        custom = {**env, "PLAYWRIGHT_BROWSERS_PATH": str(self.root / "local" / "ms-playwright")}
        self.assertEqual(self.call(self.system(env=custom), "--needs", "playwright")[0], 0)
        bundled = {**env, "PLAYWRIGHT_BROWSERS_PATH": "0"}
        status, report = self.call(self.system(env=bundled), "--needs", "playwright")
        self.assertEqual((status, report["needs"][0]["status"]), (0, "unknown"))

    def test_disk_and_memory_thresholds(self):
        status, report = self.call(self.system(free_gb=2.0, memory_gb=1.0), "--needs", "disk,memory")
        self.assertEqual(status, 1)
        self.assertEqual(self.statuses(report), {"disk": "blocked", "memory": "blocked"})
        self.assertEqual(report["needs"][0]["repair"], "free space now as the `cleanup` skill's Low disk space section says, then rerun this check")
        status, _ = self.call(self.system(free_gb=2.0, memory_gb=1.0), "--needs", "disk,memory", "--min-disk-gb", "1", "--min-memory-gb", "0.5")
        self.assertEqual(status, 0)
        status, report = self.call(self.system(memory_gb=None), "--needs", "memory")
        self.assertEqual((status, report["needs"][0]["status"]), (0, "unknown"))

    def test_memory_names_the_limit_reached(self):
        status, report = self.call(self.system(memory_gb=1.1, commit_gb=1.1), "--needs", "memory")
        self.assertEqual((status, report["needs"][0]["status"]), (1, "blocked"))
        self.assertEqual(report["needs"][0]["detail"], "1.1 GB available, under 2.0 GB: the Windows commit limit is nearly reached")
        self.assertIn("run the work on another machine", report["needs"][0]["repair"])
        status, report = self.call(self.system(memory_gb=1.0, commit_gb=30.0), "--needs", "memory")
        self.assertEqual(report["needs"][0]["detail"], "1.0 GB available, under 2.0 GB: physical memory is nearly used up")
        status, report = self.call(self.system(memory_gb=1.0), "--needs", "memory")
        self.assertEqual(report["needs"][0], {"need": "memory", "status": "blocked", "detail": "1.0 GB available, under 2.0 GB",
                                              "repair": "close idle applications or stop an unused Docker stack (cleanup skill)"})
        status, report = self.call(self.system(memory_gb=8.0, commit_gb=8.0), "--needs", "memory")
        self.assertEqual((status, report["needs"][0]["detail"]), (0, "8.0 GB available"))

    def test_real_system_memory_reuses_one_machine_load_reading(self):
        system = env_preflight.System()
        with mock.patch("machine_load.memory_reading", return_value=((32.0, 1.5), (62.0, 1.5))) as reading:
            self.assertEqual(system.memory_gb(), (1.5, 1.5))
        self.assertEqual(reading.call_count, 1)
        with mock.patch("machine_load.memory_reading", return_value=((32.0, 9.5), None)):
            self.assertEqual(system.memory_gb(), (9.5, None))

    def test_jira_names_missing_variables_without_values(self):
        env = {**self.env, "JIRA_API_TOKEN": " "}
        del env["JIRA_EMAIL"]
        status, report = self.call(self.system(env=env), "--needs", "jira")
        self.assertEqual(status, 1)
        self.assertEqual(report["needs"][0]["detail"], "unset in the environment and the workspace .env: JIRA_EMAIL, JIRA_API_TOKEN")
        self.assertNotIn("example.invalid", json.dumps(report))

    def test_jira_reads_the_workspace_dotenv(self):
        (self.workspace / ".env").write_text(
            "# local\nexport JIRA_EMAIL=agent@example.invalid\nJIRA_API_TOKEN='dotenv-secret'\nJIRA_BASE_URL=\n",
            encoding="utf-8",
        )
        env = {"LOCALAPPDATA": self.env["LOCALAPPDATA"]}
        status, report = self.call(self.system(env=env), "--needs", "jira")
        self.assertEqual(status, 1)
        self.assertTrue(report["needs"][0]["detail"].endswith(": JIRA_BASE_URL"))
        env["JIRA_BASE_URL"] = "https://example.invalid"
        status, report = self.call(self.system(env=env), "--needs", "jira")
        self.assertEqual((status, report["needs"][0]["status"]), (0, "ready"))
        self.assertNotIn("dotenv-secret", json.dumps(report))
        self.assertNotIn("example.invalid", json.dumps(report))

    def test_jira_token_may_come_from_the_credential_store(self):
        env = dict(self.env)
        del env["JIRA_API_TOKEN"]
        stored = {env_preflight.JIRA_TOKEN_CREDENTIAL: "stored-secret"}
        status, report = self.call(self.system(env=env, stored=stored), "--needs", "jira")
        self.assertEqual((status, report["needs"][0]["status"]), (0, "ready"))
        self.assertNotIn("stored-secret", json.dumps(report))
        status, report = self.call(self.system(env=env), "--needs", "jira")
        self.assertEqual(status, 1)
        self.assertTrue(report["needs"][0]["detail"].endswith(": JIRA_API_TOKEN"))
        blank = {**env, "JIRA_API_TOKEN": " "}
        status, _ = self.call(self.system(env=blank, stored=stored), "--needs", "jira")
        self.assertEqual(status, 1)

    def test_dotenv_follows_the_evidence_loader(self):
        (self.workspace / ".env").write_text(
            "JIRA_BASE_URL=# note\nJIRA_EMAIL=\nJIRA_EMAIL=later@example.invalid\nJIRA_API_TOKEN=\"# quoted\"\n",
            encoding="utf-8",
        )
        self.assertEqual(env_preflight.dotenv_names(self.workspace / ".env"), {"JIRA_API_TOKEN"})
        env = {"JIRA_BASE_URL": "https://example.invalid", "JIRA_EMAIL": "agent@example.invalid", "JIRA_API_TOKEN": ""}
        status, report = self.call(self.system(env=env), "--needs", "jira")
        self.assertEqual(status, 1)
        self.assertTrue(report["needs"][0]["detail"].endswith(": JIRA_API_TOKEN"))

    def test_dotenv_comments_and_backticks_read_as_the_evidence_loader(self):
        (self.workspace / ".env").write_text(
            'EMPTY_QUOTED="" # note\nEMPTY_BACKTICK=``\nEMPTY_SPACES="   "\nSET_BACKTICK=`fixture-value`\n'
            "SET_AFTER_COMMENT=fixture-value # note\nSET_COLON: fixture-value\nSET_SINGLE='fixture-value'\n",
            encoding="utf-8",
        )
        self.assertEqual(
            env_preflight.dotenv_names(self.workspace / ".env"),
            {"SET_BACKTICK", "SET_AFTER_COMMENT", "SET_COLON", "SET_SINGLE"},
        )

    def test_a_dotenv_with_a_byte_order_mark_keeps_its_first_name(self):
        (self.workspace / ".env").write_text("FIRST_NAME=fixture-value\n", encoding="utf-8-sig")
        self.assertEqual(env_preflight.dotenv_names(self.workspace / ".env"), {"FIRST_NAME"})

    def test_repository_needs_merge_with_named_needs(self):
        needs_file = self.root / "needs.json"
        needs_file.write_text(json.dumps({"repositories": {"app": {"needs": ["docker", "disk", "node"]}}}), encoding="utf-8")
        status, report = self.call(self.system(), "--needs-file", str(needs_file), "--repository", "app", "--needs", "jira,disk")
        self.assertEqual(status, 0)
        self.assertEqual([item["need"] for item in report["needs"]], ["docker", "disk", "node", "jira"])
        self.assertEqual(self.call(self.system(), "--needs-file", str(needs_file), "--repository", "other")[0], 2)

    def test_needs_file_lists_known_repositories_and_needs(self):
        if not env_preflight.NEEDS_FILE.is_file():
            self.skipTest("the needs file is private")
        data = json.loads(env_preflight.NEEDS_FILE.read_text(encoding="utf-8"))
        folders = {path.name for path in (env_preflight.REPOSITORY_ROOT / ".agents" / "repository").iterdir() if path.is_dir()}
        for name, entry in data["repositories"].items():
            with self.subTest(name=name):
                self.assertIn(name, folders)
                access = {"access:" + probe for probe in access_probes.load_probes()}
                self.assertLessEqual(set(entry["needs"]), set(env_preflight.NEEDS) | access)

    def access_call(self, system, *args):
        probes = {name: {"command": ["tool"], "repair": f"sign in to {name}"} for name in ("one", "two")}
        config = self.root / "access.json"
        config.write_text(json.dumps({"probes": probes}), encoding="utf-8")
        return self.call(system, "--access-file", str(config), *args)

    def test_expired_and_missing_sign_ins_are_blocked_with_the_step(self):
        for state in ("expired", "missing"):
            with self.subTest(state=state):
                system = self.system(access={"one": [state], "two": ["signed-in"]})
                status, report = self.access_call(system, "--needs", "access:one,access:two")
                self.assertEqual(status, 1)
                one, two = report["needs"]
                self.assertEqual((one["status"], one["repair"]), ("blocked", "sign in to one"))
                self.assertEqual(two["status"], "ready")
                self.assertEqual(report["blockedNeeds"][0]["need"], "access:one")
                self.assertEqual(system.probed, [["one", "two"]], "the probes run in one parallel batch")

    def test_an_unknown_sign_in_state_does_not_block(self):
        status, report = self.access_call(self.system(access={"one": ["unknown"]}), "--needs", "access:one")
        self.assertEqual((status, report["needs"][0]["status"]), (0, "unknown"))
        self.assertIsNone(report["needs"][0]["repair"])

    def test_the_wait_resumes_after_a_reconnection(self):
        system = self.system(access={"one": ["expired", "expired", "signed-in"]})
        status, report = self.access_call(system, "--needs", "access:one", "--wait-seconds", "60")
        self.assertEqual((status, report["blockedNeeds"][0]["resolution"]), (0, "waited"))

    def test_an_unknown_answer_during_the_wait_does_not_lift_a_block(self):
        system = self.system(access={"one": ["expired", "unknown"]})
        status, report = self.access_call(system, "--needs", "access:one", "--wait-seconds", "60")
        self.assertEqual((status, report["needs"][0]["status"]), (1, "blocked"))
        self.assertEqual(report["blockedNeeds"][0]["resolution"], "unresolved")

    def test_the_wait_goes_on_past_an_unknown_answer_to_the_sign_in(self):
        system = self.system(access={"one": ["expired", "unknown", "signed-in"]})
        status, report = self.access_call(system, "--needs", "access:one", "--wait-seconds", "60")
        self.assertEqual((status, report["needs"][0]["status"]), (0, "ready"))

    def test_an_unknown_access_id_is_an_error(self):
        status, report = self.access_call(self.system(), "--needs", "access:nope")
        self.assertEqual(status, 2)
        self.assertIn("access:nope", report["error"])

    def test_usage_errors(self):
        for args in (("--needs", "docker,gpu"), ("--repository", "nope"), (), ("--sql-port", "x", "--needs", "docker")):
            with self.subTest(args=args):
                self.assertEqual(self.call(self.system(), *args)[0], 2)


if __name__ == "__main__":
    unittest.main()
