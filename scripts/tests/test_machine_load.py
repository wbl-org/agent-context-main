import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import machine_load

CLI = r"C:\Users\u\.local\bin\claude.exe"
CODEX = r"C:\Users\u\AppData\Local\Programs\OpenAI\Codex\bin\codex.exe"
DESKTOP = r"C:\Users\u\AppData\Local\AnthropicClaude\app-1.0\claude.exe"
PROCESSES = [
    (1, 0, "T3 Code.exe", ""),
    (10, 1, "claude.exe", CLI),
    (11, 10, "claude.exe", CLI),
    (12, 1, "claude.exe", CLI),
    (13, 12, "node.exe", ""),
    (20, 1, "codex.exe", CODEX),
    (21, 20, "codex-code-mode-host.exe", ""),
    (30, 0, "claude.exe", DESKTOP),
    (31, 30, "claude.exe", DESKTOP),
    (32, 30, "claude.exe", r"C:\Users\u\AppData\Roaming\Claude\claude-code\2.0\claude.exe"),
    (40, 0, "claude", ""),
    (41, 40, "claude", ""),
    (50, 0, "codex.exe", r"C:\Program Files\WindowsApps\OpenAI.Codex\app\codex.exe"),
]


class AgentSessionsTests(unittest.TestCase):
    def test_counts_top_level_agents_only(self):
        self.assertEqual(machine_load.agent_sessions(PROCESSES), {"claude": 4, "codex": 2})

    def test_parent_of_another_program_counts(self):
        self.assertEqual(machine_load.agent_sessions([(5, 4, "codex", ""), (4, 1, "claude", "")]), {"claude": 1, "codex": 1})

    def test_unreadable_process_list_is_unknown(self):
        with mock.patch.object(machine_load, "list_processes", side_effect=OSError(5, "denied")):
            running, programs, error = machine_load.running_sessions()
        self.assertEqual((running, programs), (None, None))
        self.assertIn("process list unreadable", error)

    def test_live_probes_return_numbers_or_none(self):
        running, _, _ = machine_load.running_sessions()
        self.assertTrue(running is None or running >= 0)
        free = machine_load.disk_free_gib(Path.home())
        self.assertTrue(free is None or free > 0)
        self.assertIsNone(machine_load.disk_free_gib(Path.home() / "no-such-folder-for-machine-load"))


class WindowsMemoryTests(unittest.TestCase):
    def memory(self, available, commit, succeeds=1, probe="memory_gib"):
        commits = list(commit) if isinstance(commit, list) else [commit]

        def fill(reference):
            status = reference._obj
            status.total, status.available, status.totalPage, status.availablePage = (
                int(value * machine_load.GIB) for value in (32, available, 60, commits.pop(0)))
            return succeeds

        self.windll = mock.Mock()
        self.windll.kernel32.GlobalMemoryStatusEx.side_effect = fill
        with mock.patch.object(machine_load.os, "name", "nt"), \
                mock.patch.object(machine_load.ctypes, "windll", self.windll, create=True):
            return getattr(machine_load, probe)()

    def test_commit_limit_caps_available_memory(self):
        self.assertEqual(self.memory(available=16, commit=2), (32.0, 2.0))

    def test_physical_memory_caps_available_memory(self):
        self.assertEqual(self.memory(available=3, commit=20), (32.0, 3.0))

    def test_failed_call_is_unknown(self):
        self.assertEqual(self.memory(available=16, commit=20, succeeds=0), (None, None))

    def test_memory_and_commit_come_from_one_reading(self):
        self.assertEqual(self.memory(available=16, commit=[2, 3], probe="memory_reading"), ((32.0, 2.0), (60.0, 2.0)))
        self.assertEqual(self.windll.kernel32.GlobalMemoryStatusEx.call_count, 1)

    def test_failed_reading_leaves_commit_unknown(self):
        self.assertEqual(self.memory(available=16, commit=2, succeeds=0, probe="memory_reading"), ((None, None), (None, None)))

    def test_no_commit_reading_off_windows(self):
        with mock.patch.object(machine_load.os, "name", "posix"):
            self.assertIsNone(machine_load.memory_reading()[1])


class CheckTests(unittest.TestCase):
    def check(self, kind="session", memory=(32.0, 16.0), disks=None, running=2, cpus=12):
        return machine_load.check(kind, memory, disks if disks is not None else {"home": 50.0},
                                  (running, {"claude": running} if running is not None else None, None), cpus)

    def test_room(self):
        report = self.check()
        self.assertEqual((report["room"], report["low"], report["unknown"], report["machineCap"]), (True, [], [], 6))

    def test_low_memory(self):
        report = self.check(memory=(32.0, 3.9))
        self.assertFalse(report["room"])
        self.assertEqual(report["low"], ["available memory 3.9 GiB is under 4 GiB"])
        self.assertFalse(self.check("suite", memory=(32.0, 5.0))["room"])

    def test_low_disk(self):
        report = self.check(disks={"home": 3.5, "data": 80.0})
        self.assertEqual(report["low"], ["free disk 3.5 GiB of home is under 10 GiB"])

    def test_running_sessions_fill_the_cap(self):
        self.assertTrue(self.check(running=5)["room"])
        report = self.check(running=6)
        self.assertEqual(report["low"], ["6 running agent sessions fill the machine cap of 6"])
        self.assertTrue(self.check("suite", running=20)["room"], "a suite is bounded by memory and disk only")

    def test_unknown_values_never_block_alone(self):
        report = self.check(memory=(None, None), disks={"home": None}, running=None, cpus=None)
        self.assertTrue(report["room"])
        self.assertEqual(report["unknown"], ["available memory", "free disk of home", "running sessions"])

    def test_unknown_kind(self):
        with self.assertRaises(ValueError):
            self.check("build")

    def windows_check(self, available, commit, limit=62.4):
        return machine_load.check("session", (32.0, available), {"home": 50.0}, (2, {"claude": 2}, None), 12, (limit, commit))

    def test_low_memory_names_the_windows_commit_limit(self):
        report = self.windows_check(available=2.5, commit=2.5)
        self.assertEqual(report["low"], ["available memory 2.5 GiB is under 4 GiB: the Windows commit limit is nearly reached (62.4 GiB)"])
        self.assertEqual((report["commitLimitGiB"], report["commitAvailableGiB"]), (62.4, 2.5))

    def test_low_memory_names_physical_memory(self):
        report = self.windows_check(available=3.0, commit=30.0)
        self.assertEqual(report["low"], ["available memory 3.0 GiB is under 4 GiB: physical memory is nearly used up"])
        self.assertTrue(self.windows_check(available=16.0, commit=16.0)["room"])

    def test_unknown_commit_names_no_limit(self):
        report = self.windows_check(available=3.0, commit=None, limit=None)
        self.assertEqual((report["low"], report["unknown"]), (["available memory 3.0 GiB is under 4 GiB"], ["available commit"]))
        self.assertIn("  Windows commit unknown\n", machine_load.render(report))

    def test_no_commit_reading_adds_no_commit_values(self):
        report = self.check(memory=(32.0, 3.9))
        self.assertEqual(report["low"], ["available memory 3.9 GiB is under 4 GiB"])
        self.assertFalse({"commitLimitGiB", "commitAvailableGiB"} & set(report))
        self.assertNotIn("commit", machine_load.render(report))


class MainTests(unittest.TestCase):
    def run_main(self, *arguments, available=16.0, running=1, commit=None):
        out = io.StringIO()
        with mock.patch.object(machine_load, "memory_reading", return_value=((32.0, available), commit)), \
                mock.patch.object(machine_load, "disk_free_gib", return_value=50.0), \
                mock.patch.object(machine_load, "running_sessions", return_value=(running, {"claude": running}, None)), \
                mock.patch("os.cpu_count", return_value=12), redirect_stdout(out):
            code = machine_load.main(["check", *arguments])
        return code, out.getvalue()

    def test_exit_codes_and_text(self):
        code, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("Room for one more session"))
        code, out = self.run_main(available=2.0)
        self.assertEqual(code, 1)
        self.assertIn("low: available memory 2.0 GiB is under 4 GiB", out)
        self.assertIn("never stop a running session for load", out)

    def test_json_and_paths(self):
        code, out = self.run_main("--kind", "suite", "--path", "a", "--path", "b", "--json", running=9)
        report = json.loads(out)
        self.assertEqual((code, report["kind"], sorted(report["diskFreeGiB"]), report["runningSessions"]), (0, "suite", ["a", "b"], 9))

    def test_windows_commit_line_and_refusal(self):
        code, out = self.run_main(commit=(62.4, 30.0))
        self.assertEqual(code, 0)
        self.assertIn("Windows commit 30.0 of 62.4 GiB available (caps the available memory)", out)
        code, out = self.run_main("--kind", "suite", available=1.1, commit=(31.0, 1.1))
        self.assertEqual(code, 1)
        self.assertIn("low: available memory 1.1 GiB is under 6 GiB: the Windows commit limit is nearly reached (31.0 GiB)", out)
        self.assertIn("next: start it on the linked machine with the most room", out)


if __name__ == "__main__":
    unittest.main()
