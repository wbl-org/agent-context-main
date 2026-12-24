from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SETUP_SHARED = ROOT / "setup" / "shared"
if str(SETUP_SHARED) not in sys.path:
    sys.path.insert(0, str(SETUP_SHARED))

from agent_context_setup import next_playwright

REAL_TIME_NPM_DEADLINE = 2
REAL_TIME_HANGING_NPM = 120
REAL_TIME_KILL_BOUND = 20
REAL_TIME_NODE_LIMIT = 60
SKILL = "example-handoff"
HANDOFF_SCRIPTS = sorted((ROOT / ".agents" / "skills").glob(next_playwright.SCRIPT_PATTERN))


def write_package(prefix: Path, version: str, finished: bool = True) -> None:
    modules = prefix / "node_modules"
    manifest = modules / next_playwright.PACKAGE / "package.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"name": next_playwright.PACKAGE, "version": version}), encoding="utf-8")
    if finished:
        lock = {"packages": {f"node_modules/{next_playwright.PACKAGE}": {"version": version}}}
        (modules / ".package-lock.json").write_text(json.dumps(lock), encoding="utf-8")


class FakeNpm:
    def __init__(self, version: str | None = next_playwright.VERSION, stderr: str = "") -> None:
        self.version = version
        self.stderr = stderr
        self.calls: list[tuple[list[str], dict[str, str]]] = []

    def __call__(self, arguments, environment):
        self.calls.append((list(arguments), dict(environment)))
        if self.version is not None:
            write_package(Path(arguments[arguments.index("--prefix") + 1]), self.version)
        return (0 if self.version else 1), self.stderr


class NextPlaywrightTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.repository = base / "checkout"
        self.script = self.add_script(SKILL)
        self.agents = base / "agents"
        self.folder = self.agents / SKILL / "playwright"
        self.profile = self.agents / SKILL / "profile"

    def add_script(self, skill: str) -> Path:
        script = self.repository / ".agents" / "skills" / skill / "scripts" / "next-task.mjs"
        script.parent.mkdir(parents=True)
        script.write_text("export {};\n", encoding="utf-8")
        return script

    def install(self, npm: FakeNpm, command: str | None = "npm-example", run_npm: bool = True):
        with mock.patch.object(next_playwright, "_run_npm", npm):
            return next_playwright.install(str(self.repository), str(self.agents), command, run_npm)

    def test_a_fresh_install_pins_playwright_core_without_a_browser_download(self) -> None:
        npm = FakeNpm()
        result = self.install(npm)
        self.assertEqual(("installed", []), (result["outcome"], result["warnings"]))
        arguments, environment = npm.calls[0]
        self.assertEqual("npm-example", arguments[0])
        self.assertIn(f"{next_playwright.PACKAGE}@{next_playwright.VERSION}", arguments)
        self.assertIn("--ignore-scripts", arguments)
        self.assertEqual(str(self.folder), arguments[arguments.index("--prefix") + 1])
        self.assertEqual("1", environment["PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD"])
        pinned = json.loads((self.folder / "package.json").read_text(encoding="utf-8"))["dependencies"]
        self.assertEqual({next_playwright.PACKAGE: next_playwright.VERSION}, pinned)

    def test_a_rerun_with_the_pinned_version_runs_no_npm(self) -> None:
        write_package(self.folder, next_playwright.VERSION)
        npm = FakeNpm()
        self.assertEqual("unchanged", self.install(npm)["outcome"])
        self.assertEqual([], npm.calls)

    def test_another_installed_version_is_replaced_by_the_pin(self) -> None:
        write_package(self.folder, "0.0.1")
        npm = FakeNpm()
        self.assertEqual("installed", self.install(npm)["outcome"])
        self.assertEqual(1, len(npm.calls))
        self.assertEqual(next_playwright.VERSION, next_playwright.installed_version(self.folder))

    def test_an_interrupted_install_is_not_taken_as_installed(self) -> None:
        write_package(self.folder, next_playwright.VERSION, finished=False)
        self.assertIsNone(next_playwright.installed_version(self.folder))
        npm = FakeNpm()
        self.assertEqual("installed", self.install(npm)["outcome"])
        self.assertEqual(1, len(npm.calls))

    def test_the_session_sync_mode_reports_a_missing_install_without_running_npm(self) -> None:
        npm = FakeNpm()
        result = self.install(npm, run_npm=False)
        self.assertEqual("deferred", result["outcome"])
        self.assertIn("run setup for Claude", result["warnings"][0])
        self.assertEqual([], npm.calls)
        write_package(self.folder, next_playwright.VERSION)
        self.assertEqual(("unchanged", []), (self.install(npm, run_npm=False)["outcome"], npm.calls))

    def test_a_timeout_stops_npm_and_the_children_holding_its_output(self) -> None:
        child = f"import time; time.sleep({REAL_TIME_HANGING_NPM})"
        parent = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep({REAL_TIME_HANGING_NPM})"
        with mock.patch.object(next_playwright, "INSTALL_TIMEOUT_SECONDS", REAL_TIME_NPM_DEADLINE):
            started = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                next_playwright._run_npm([sys.executable, "-c", parent], dict(os.environ))
        self.assertLess(time.monotonic() - started, REAL_TIME_KILL_BOUND)

    def test_a_missing_npm_is_a_warning_and_installs_nothing(self) -> None:
        npm = FakeNpm()
        with mock.patch.object(next_playwright.shutil, "which", return_value=None):
            result = self.install(npm, None)
        self.assertEqual("skipped", result["outcome"])
        self.assertEqual(1, len(result["warnings"]))
        self.assertIn("npm is not on PATH", result["warnings"][0])
        self.assertEqual([], npm.calls)

    def test_a_failed_npm_is_a_warning_naming_its_last_error_line(self) -> None:
        result = self.install(FakeNpm(version=None, stderr="npm warn something\nnpm error code E404\n"))
        self.assertEqual("failed", result["outcome"])
        self.assertIn("npm error code E404", result["warnings"][0])

    def test_an_npm_that_cannot_start_is_a_warning(self) -> None:
        def unavailable(arguments, environment):
            raise FileNotFoundError("example-npm not found")
        with mock.patch.object(next_playwright, "_run_npm", unavailable):
            result = next_playwright.install(str(self.repository), str(self.agents), "example-npm")
        self.assertEqual("failed", result["outcome"])
        self.assertIn("example-npm not found", result["warnings"][0])

    def test_a_manifest_that_cannot_be_written_is_a_warning(self) -> None:
        (self.folder / "package.json").mkdir(parents=True)
        npm = FakeNpm()
        result = self.install(npm)
        self.assertEqual("failed", result["outcome"])
        self.assertEqual(1, len(result["warnings"]))
        self.assertEqual([], npm.calls)

    def test_a_linked_folder_is_refused(self) -> None:
        target = self.agents / "elsewhere"
        target.mkdir(parents=True)
        self.folder.parent.mkdir(parents=True)
        try:
            os.symlink(target, self.folder, target_is_directory=True)
        except (OSError, NotImplementedError):
            if os.name != "nt":
                self.skipTest("symbolic links are not available")
            import _winapi
            _winapi.CreateJunction(str(target), str(self.folder))
        npm = FakeNpm()
        result = self.install(npm)
        self.assertEqual("skipped", result["outcome"])
        self.assertIn("symbolic link or junction", result["warnings"][0])
        self.assertEqual([], npm.calls)

    def test_a_checkout_without_the_handoff_script_is_out_of_scope(self) -> None:
        self.script.unlink()
        npm = FakeNpm()
        self.assertEqual(("skipped", []), (self.install(npm)["outcome"], self.install(npm)["warnings"]))
        self.assertEqual([], npm.calls)
        checked = next_playwright.check(str(self.repository), str(self.agents), {})
        self.assertEqual(("skipped", []), (checked["status"], checked["warnings"]))
        shutil.rmtree(self.repository / ".agents")
        self.assertEqual(("skipped", []), (self.install(npm)["outcome"], self.install(npm)["warnings"]))
        self.assertEqual("skipped", next_playwright.check(str(self.repository), str(self.agents), {})["status"])
        self.assertEqual([], npm.calls)

    def test_the_skill_of_the_one_handoff_script_names_the_folders(self) -> None:
        self.repository.joinpath(".agents", "skills", "other-example", "scripts").mkdir(parents=True)
        self.assertEqual([SKILL], next_playwright.handoff_skills(str(self.repository)))
        npm = FakeNpm()
        self.assertEqual(("installed", str(self.folder)), (self.install(npm)["outcome"], self.install(npm)["path"]))
        warnings = next_playwright.check(str(self.repository), str(self.agents), {})["warnings"]
        self.assertIn(f"from the {SKILL} skill folder", warnings[0])

    def test_several_handoff_scripts_are_a_warning_and_install_nothing(self) -> None:
        self.add_script("second-example")
        npm = FakeNpm()
        result = self.install(npm)
        self.assertEqual(("passed", "skipped", None), (result["status"], result["outcome"], result["path"]))
        self.assertEqual(1, len(result["warnings"]))
        self.assertIn(f"Several skills ship next-task.mjs ({SKILL}, second-example)", result["warnings"][0])
        self.assertEqual([], npm.calls)
        self.assertFalse(self.agents.exists())
        checked = next_playwright.check(str(self.repository), str(self.agents), {})
        self.assertEqual(("passed", result["warnings"]), (checked["status"], checked["warnings"]))

    def test_check_reports_a_missing_playwright_and_a_missing_or_empty_profile(self) -> None:
        warnings = next_playwright.check(str(self.repository), str(self.agents), {})["warnings"]
        self.assertEqual(2, len(warnings))
        self.assertIn(f"Playwright {next_playwright.VERSION} is missing", warnings[0])
        self.assertIn("sign-in profile", warnings[1])
        self.assertIn("next-task.mjs login", warnings[1])
        self.profile.mkdir(parents=True)
        warnings = next_playwright.check(str(self.repository), str(self.agents), {})["warnings"]
        self.assertTrue(any("sign-in profile" in warning for warning in warnings))

    def test_check_passes_with_the_pin_and_a_profile(self) -> None:
        write_package(self.folder, next_playwright.VERSION)
        (self.profile / "Default").mkdir(parents=True)
        self.assertEqual([], next_playwright.check(str(self.repository), str(self.agents), {})["warnings"])

    def test_check_follows_the_script_variables(self) -> None:
        custom_profile = self.agents / "custom-profile"
        (custom_profile / "Default").mkdir(parents=True)
        custom_module = self.agents / "custom" / "node_modules" / "playwright"
        custom_module.mkdir(parents=True)
        environ = {"NEXT_PROFILE_DIR": str(custom_profile), "NEXT_PLAYWRIGHT_MODULE": str(custom_module)}
        self.assertEqual([], next_playwright.check(str(self.repository), str(self.agents), environ)["warnings"])
        environ["NEXT_PLAYWRIGHT_MODULE"] = str(self.agents / "absent")
        warnings = next_playwright.check(str(self.repository), str(self.agents), environ)["warnings"]
        self.assertEqual(1, len(warnings))
        self.assertIn("Playwright", warnings[0])

    def global_check(self, root: Path | None, returncode: int = 0) -> list[str]:
        self.profile.joinpath("Default").mkdir(parents=True, exist_ok=True)
        completed = (returncode, f"{root}\n" if root else "", "")
        with mock.patch.object(next_playwright.shutil, "which", return_value="npm-example"), \
                mock.patch.object(next_playwright, "_run_tree", return_value=completed):
            return next_playwright.check(str(self.repository), str(self.agents), {"PATH": "example"})["warnings"]

    def test_check_accepts_a_playwright_package_of_the_global_npm_folder(self) -> None:
        root = self.agents / "global" / "node_modules"
        for name in ("playwright", "@playwright/test", "playwright-core"):
            package = root.joinpath(*name.split("/"))
            package.mkdir(parents=True)
            package.joinpath("package.json").write_text("{}", encoding="utf-8")
            self.assertEqual([], self.global_check(root), name)
            shutil.rmtree(package)

    def test_check_still_warns_when_the_global_npm_folder_has_no_playwright(self) -> None:
        root = self.agents / "global" / "node_modules"
        (root / "other").mkdir(parents=True)
        (root / "other" / "package.json").write_text("{}", encoding="utf-8")
        for warnings in (self.global_check(root), self.global_check(None, 1), self.global_check(self.agents / "absent")):
            self.assertEqual(1, len(warnings))
            self.assertIn("no playwright package is in the global npm folder", warnings[0])

    def test_check_without_npm_on_the_search_path_does_not_look_for_a_global_package(self) -> None:
        self.profile.joinpath("Default").mkdir(parents=True)
        with mock.patch.object(next_playwright, "_run_tree", side_effect=AssertionError("npm must not run")):
            warnings = next_playwright.check(str(self.repository), str(self.agents), {})["warnings"]
        self.assertEqual(1, len(warnings))

    def test_a_timeout_is_a_warning_naming_the_limit(self) -> None:
        def hanging(arguments, environment):
            raise subprocess.TimeoutExpired(arguments, next_playwright.INSTALL_TIMEOUT_SECONDS)
        with mock.patch.object(next_playwright, "_run_npm", hanging):
            result = next_playwright.install(str(self.repository), str(self.agents), "npm-example")
        self.assertEqual("failed", result["outcome"])
        self.assertIn(f"did not finish within {next_playwright.INSTALL_TIMEOUT_SECONDS} seconds and was stopped", result["warnings"][0])
        self.assertIn("rerun setup for Claude", result["warnings"][0])

    def test_an_interrupt_stops_npm_and_is_not_swallowed(self) -> None:
        process = mock.Mock()
        waits = [subprocess.TimeoutExpired("npm-example", 1), subprocess.TimeoutExpired("npm-example", 1),
                 KeyboardInterrupt, ("", "")]
        process.communicate.side_effect = waits
        with mock.patch.object(next_playwright.subprocess, "Popen", return_value=process), \
                mock.patch.object(next_playwright, "_kill_tree") as kill:
            with self.assertRaises(KeyboardInterrupt):
                next_playwright._run_npm(["npm-example"], {})
        kill.assert_called_once_with(process)
        self.assertEqual(4, process.communicate.call_count)
        for call in process.communicate.call_args_list[:3]:
            self.assertLessEqual(call.kwargs["timeout"], next_playwright.POLL_SECONDS)

    def test_the_global_lookup_stops_the_npm_tree_at_its_own_limit(self) -> None:
        self.profile.joinpath("Default").mkdir(parents=True)
        with mock.patch.object(next_playwright.shutil, "which", return_value="npm-example"), \
                mock.patch.object(next_playwright, "_run_tree",
                                  side_effect=subprocess.TimeoutExpired("npm-example", 30)) as run:
            warnings = next_playwright.check(str(self.repository), str(self.agents), {"PATH": "example"})["warnings"]
        self.assertEqual(({"PATH": "example"}, next_playwright.GLOBAL_LOOKUP_TIMEOUT_SECONDS), run.call_args.args[1:])
        self.assertEqual(1, len(warnings))
        self.assertIn("no playwright package is in the global npm folder", warnings[0])

    def test_the_setup_command_reports_the_check_as_json(self) -> None:
        environment = {key: value for key, value in os.environ.items() if not key.startswith("NEXT_")}
        environment["npm_config_prefix"] = str(self.agents / "global-npm")
        completed = subprocess.run(
            [sys.executable, str(ROOT / "setup" / "agent_context_setup.py"), "next-playwright", "check",
             "--repository-path", str(self.repository), "--agents-path", str(self.agents)],
            capture_output=True, text=True, env=environment, check=False,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual("passed", result["status"])
        self.assertEqual(2, len(result["warnings"]))

    def test_the_setup_command_without_npm_only_reports_the_missing_install(self) -> None:
        completed = subprocess.run(
            [sys.executable, str(ROOT / "setup" / "agent_context_setup.py"), "next-playwright", "install", "--no-npm",
             "--npm", str(self.agents / "absent-npm"),
             "--repository-path", str(self.repository), "--agents-path", str(self.agents)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(("passed", "deferred"), (result["status"], result["outcome"]))
        self.assertFalse(self.folder.exists())


FAKE_PLAYWRIGHT = """
const fs = require('fs');
const path = require('path');
const log = path.join(__dirname, 'channels.log');
const missing = (process.env.EXAMPLE_MISSING_CHANNELS || '').split(',');
exports.chromium = {
  async launchPersistentContext(profile, options) {
    const channel = String(options.channel);
    fs.appendFileSync(log, channel + '\\n');
    if (missing.includes(channel)) throw new Error("Chromium distribution '" + channel + "' is not found at /example");
    throw new Error('example-launch-' + channel);
  },
};
"""


def write_fake(module: Path) -> None:
    module.mkdir(parents=True)
    (module / "package.json").write_text(json.dumps({"name": module.name, "main": "index.js"}), encoding="utf-8")
    (module / "index.js").write_text(FAKE_PLAYWRIGHT, encoding="utf-8")


@unittest.skipUnless(shutil.which("node") and shutil.which("npm"), "node or npm is not on PATH")
@unittest.skipUnless(len(HANDOFF_SCRIPTS) == 1, "the checkout does not ship exactly one next-task.mjs")
class ScriptLoaderTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        skill = HANDOFF_SCRIPTS[0].parents[1].name
        self.setup_module = self.home / ".agents" / skill / "playwright" / "node_modules" / "playwright-core"
        write_fake(self.setup_module)
        self.environment = {key: value for key, value in os.environ.items()
                            if not key.startswith("NEXT_") and key.lower() != "npm_config_prefix"}
        self.environment.update({"HOME": str(self.home), "USERPROFILE": str(self.home),
                                 "npm_config_prefix": str(self.home / "global")})
        self.global_root = Path(subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, env=self.environment,
                                               shell=os.name == "nt", timeout=REAL_TIME_NODE_LIMIT, check=True).stdout.strip())

    def run_script(self, missing: str) -> str:
        completed = subprocess.run(
            ["node", str(HANDOFF_SCRIPTS[0]), "find", "--jira", "EXAMPLE-1", "--summary", "Example"],
            capture_output=True, text=True, env={**self.environment, "EXAMPLE_MISSING_CHANNELS": missing},
            cwd=self.home, timeout=REAL_TIME_NODE_LIMIT, check=False,
        )
        return completed.stdout + completed.stderr

    def test_the_script_loads_the_setup_playwright_and_moves_on_only_from_a_missing_browser(self) -> None:
        self.assertIn("example-launch-undefined", self.run_script("chrome,msedge"))
        self.assertEqual(["chrome", "msedge", "undefined"], (self.setup_module / "channels.log").read_text(encoding="utf-8").split())

    def test_another_launch_failure_does_not_open_the_profile_in_a_second_browser(self) -> None:
        self.assertIn("example-launch-chrome", self.run_script(""))
        self.assertEqual(["chrome"], (self.setup_module / "channels.log").read_text(encoding="utf-8").split())

    def test_a_global_playwright_comes_before_the_setup_one(self) -> None:
        global_module = self.global_root / "playwright"
        write_fake(global_module)
        self.run_script("")
        self.assertEqual(["chrome"], (global_module / "channels.log").read_text(encoding="utf-8").split())
        self.assertFalse((self.setup_module / "channels.log").exists())


if __name__ == "__main__":
    unittest.main()
