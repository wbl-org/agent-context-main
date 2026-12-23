from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import check_cache
import machine_lock
import run_checks

PASSING_MODULE = "import unittest\n\nclass Passing(unittest.TestCase):\n    def test_ok(self):\n        pass\n"
FAILING_MODULE = "import unittest\n\nclass Failing(unittest.TestCase):\n    def test_broken(self):\n        self.fail('broken')\n"
STATE_PROBE_MODULE = (
    "import os\nimport unittest\nfrom pathlib import Path\n\nclass Probe(unittest.TestCase):\n"
    "    def test_state(self):\n"
    "        Path(os.environ['PROBE_OUTPUT']).write_text(os.environ.get('AGENT_CONTEXT_MACHINE_STATE', ''), encoding='utf-8')\n"
)
EDITING_MODULE = (
    "import unittest\nfrom pathlib import Path\n\nclass Editing(unittest.TestCase):\n"
    "    def test_edit(self):\n"
    "        Path(__file__).with_name('notes.txt').write_text('edited\\n', encoding='utf-8')\n"
)


def git(root: Path, *arguments: str) -> str:
    return subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, text=True, check=True).stdout


class UnitCacheTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)

    def test_a_recorded_pass_is_found_for_the_same_tree_and_unit_only(self):
        cache = check_cache.UnitCache(self.directory, "tree-a")
        cache.put("scripts/tests/test_x.py", {"tests": 4, "skipped": 1, "durationSeconds": 12.5})
        hit = cache.get("scripts/tests/test_x.py")
        self.assertEqual((hit["tests"], hit["skipped"], hit["durationSeconds"]), (4, 1, 12.5))
        self.assertIsNone(cache.get("scripts/tests/test_y.py"))
        self.assertIsNone(check_cache.UnitCache(self.directory, "tree-b").get("scripts/tests/test_x.py"))

    def test_another_interpreter_does_not_reuse_a_pass(self):
        cache = check_cache.UnitCache(self.directory, "tree-a")
        cache.put("unit", {"tests": 1})
        with mock.patch.object(check_cache, "interpreter_key", return_value="another python"):
            self.assertIsNone(cache.get("unit"))

    def installed(self, version: str):
        check_cache.distributions_key.cache_clear()
        distribution = mock.Mock(metadata={"Name": "fastapi", "Version": version})
        return mock.patch.object(check_cache.importlib.metadata, "distributions", return_value=[distribution])

    def test_another_version_of_an_installed_distribution_does_not_reuse_a_pass(self):
        self.addCleanup(check_cache.distributions_key.cache_clear)
        cache = check_cache.UnitCache(self.directory, "tree-a")
        with self.installed("1.0"):
            cache.put("unit", {"tests": 1})
        with self.installed("2.0"):
            self.assertIsNone(cache.get("unit"))
        with self.installed("1.0"):
            self.assertIsNotNone(cache.get("unit"))

    def test_prune_removes_entries_older_than_the_retention(self):
        cache = check_cache.UnitCache(self.directory, "tree-a")
        cache.put("old", {"tests": 1})
        cache.put("new", {"tests": 1})
        entry = next(path for path in self.directory.glob("*/*.json") if json.loads(path.read_text(encoding="utf-8"))["label"] == "old")
        stale = time.time() - (check_cache.CACHE_DAYS + 1) * 24 * 60 * 60
        os.utime(entry, (stale, stale))
        cache.prune()
        self.assertIsNone(cache.get("old"))
        self.assertIsNotNone(cache.get("new"))

    def test_an_unreadable_entry_is_a_miss(self):
        cache = check_cache.UnitCache(self.directory, "tree-a")
        cache.put("unit", {"tests": 1})
        next(self.directory.glob("*/*.json")).write_text("{", encoding="utf-8")
        self.assertIsNone(cache.get("unit"))


class DurationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / check_cache.DURATIONS_FILE

    def run_of(self, label: str, seconds: float, limit: float = 800, timed_out: bool = False) -> dict:
        return {"label": label, "durationSeconds": seconds, "limitSeconds": limit, "timeoutSeconds": limit if timed_out else None}

    def test_history_keeps_the_last_samples_and_marks_timeouts(self):
        for seconds in range(1, 8):
            check_cache.record_durations(self.path, [self.run_of("unit", seconds)])
        history = check_cache.record_durations(self.path, [self.run_of("unit", 800, timed_out=True)])
        samples = history["unit"]["samples"]
        self.assertEqual(len(samples), check_cache.SAMPLES_KEPT)
        self.assertEqual([sample["seconds"] for sample in samples], [4, 5, 6, 7, 800])
        self.assertTrue(samples[-1]["timedOut"])
        self.assertEqual(check_cache.read_durations(self.path), history)

    def test_malformed_history_entries_are_dropped_with_a_warning_and_never_fail(self):
        self.path.write_text(json.dumps({"schemaVersion": 1, "units": {
            "listed": [1, 2],
            "samples-text": {"samples": "slow"},
            "mixed": {"samples": [{"seconds": 5, "at": "x"}, {"seconds": "6"}, {"seconds": True}, 7], "limitSeconds": 800},
        }}), encoding="utf-8")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            history = check_cache.record_durations(self.path, [self.run_of("listed", 3)])
            warnings = check_cache.duration_warnings(history, {"listed": 800, "samples-text": 800, "mixed": 6})
        self.assertNotIn("samples-text", history)
        self.assertEqual([sample["seconds"] for sample in history["listed"]["samples"]], [3])
        self.assertEqual(history["mixed"]["samples"], [{"seconds": 5, "at": "x"}])
        self.assertEqual(len(warnings), 1)
        self.assertIn("ignored malformed entries", stderr.getvalue())
        with contextlib.redirect_stderr(io.StringIO()) as again:
            self.assertEqual(check_cache.read_durations(self.path), history)
        self.assertEqual(again.getvalue(), "")

    def test_a_module_above_sixty_percent_of_its_timeout_is_flagged_with_the_split_rule(self):
        history = check_cache.record_durations(self.path, [self.run_of("scripts/tests/test_slow.py", 520)])
        warnings = check_cache.duration_warnings(history, {"scripts/tests/test_slow.py": 800})
        self.assertEqual(len(warnings), 1)
        self.assertIn("scripts/tests/test_slow.py took 520 s, 65% of its 800 s timeout", warnings[0])
        self.assertIn("split it by test class", warnings[0])
        self.assertIn("SLOW_TEST_MODULES", warnings[0])

    def test_a_module_below_the_threshold_is_not_flagged(self):
        history = check_cache.record_durations(self.path, [self.run_of("scripts/tests/test_fast.py", 470)])
        self.assertEqual(check_cache.duration_warnings(history, {"scripts/tests/test_fast.py": 800}), [])

    def test_a_slow_recent_run_is_flagged_even_when_the_latest_was_fast(self):
        check_cache.record_durations(self.path, [self.run_of("scripts/tests/test_varies.py", 600)])
        history = check_cache.record_durations(self.path, [self.run_of("scripts/tests/test_varies.py", 200)])
        warnings = check_cache.duration_warnings(history, {"scripts/tests/test_varies.py": 800})
        self.assertEqual(len(warnings), 1)
        self.assertIn("took up to 600 s in its last 2 runs", warnings[0])

    def test_a_directory_unit_is_told_to_split_its_slowest_module(self):
        history = check_cache.record_durations(self.path, [self.run_of(".agents/skills/cleanup/scripts", 1500, limit=1600)])
        warnings = check_cache.duration_warnings(history, {".agents/skills/cleanup/scripts": 1600})
        self.assertIn("split its slowest module by test class", warnings[0])

    def test_units_not_checked_now_are_not_reported(self):
        history = check_cache.record_durations(self.path, [self.run_of("scripts/tests/test_other.py", 700)])
        self.assertEqual(check_cache.duration_warnings(history, {"scripts/tests/test_now.py": 800}), [])


class UnitTestCheckTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        base = Path(self.temporary.name)
        self.root = base / "repository"
        self.tests = self.root / "scripts" / "tests"
        self.tests.mkdir(parents=True)
        git(self.root, "init", "-q")
        git(self.root, "config", "user.name", "Fixture")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        (self.tests / "test_alpha.py").write_text(PASSING_MODULE, encoding="utf-8")
        self.state = base / "state"
        self.cache = self.commit()
        patcher = mock.patch.object(run_checks, "log")
        patcher.start()
        self.addCleanup(patcher.stop)

    def commit(self) -> check_cache.UnitCache:
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "chore: fixture")
        return check_cache.UnitCache(self.state / check_cache.CACHE_DIRECTORY, git(self.root, "rev-parse", "HEAD^{tree}").strip())

    def test_a_unit_that_passed_on_the_same_tree_is_reused_without_running(self):
        first = run_checks.check_unit_tests(self.root, 1, cache=self.cache)
        self.assertEqual(first["status"], "passed")
        self.assertEqual(first["cachedUnits"], [])
        (self.tests / "test_alpha.py").write_text(FAILING_MODULE, encoding="utf-8")
        second = run_checks.check_unit_tests(self.root, 1, cache=self.cache)
        self.assertEqual(second["status"], "passed")
        self.assertEqual(second["cachedUnits"], ["scripts/tests"])
        self.assertEqual(second["suites"][0]["tests"], 1)
        self.assertIn("1 passed before on this tree and were reused", second["summary"])

    def test_a_failing_unit_is_not_cached(self):
        (self.tests / "test_alpha.py").write_text(FAILING_MODULE, encoding="utf-8")
        cache = self.commit()
        self.assertEqual(run_checks.check_unit_tests(self.root, 1, cache=cache)["status"], "failed")
        self.assertEqual(run_checks.check_unit_tests(self.root, 1, cache=cache)["status"], "failed")
        self.assertIsNone(cache.get("scripts/tests"))

    def test_a_pass_is_not_cached_when_the_checkout_changes_during_the_run(self):
        (self.tests / "test_alpha.py").write_text(EDITING_MODULE, encoding="utf-8")
        (self.tests / "notes.txt").write_text("original\n", encoding="utf-8")
        cache = self.commit()
        report = run_checks.check_unit_tests(self.root, 1, cache=cache)
        self.assertEqual(report["status"], "passed", report)
        self.assertIsNone(cache.get("scripts/tests"))

    def test_without_a_cache_every_unit_runs_and_no_reuse_is_reported(self):
        report = run_checks.check_unit_tests(self.root, 1)
        self.assertNotIn("cachedUnits", report)

    def test_units_take_a_machine_slot_and_free_it(self):
        report = run_checks.check_unit_tests(self.root, 2, slots=self.state / "cpu-slots", slot_count=1)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(list((self.state / "cpu-slots").glob("*.lock")), [])

    def test_durations_are_recorded_and_a_unit_near_its_timeout_warns(self):
        durations = self.state / check_cache.DURATIONS_FILE
        slow = {"label": "scripts/tests/test_alpha.py", "durationSeconds": 600, "limitSeconds": 800, "timeoutSeconds": None}
        check_cache.record_durations(durations, [slow])
        report = run_checks.check_unit_tests(self.root, 2, durations=durations)
        self.assertEqual(report["status"], "warning", report)
        self.assertIn("scripts/tests/test_alpha.py took up to 600 s in its last 2 runs, 75% of its 800 s timeout", report["warnings"][0])
        self.assertEqual(len(check_cache.read_durations(durations)["scripts/tests/test_alpha.py"]["samples"]), 2)

    def test_a_directory_at_the_durations_lock_records_nothing_and_fails_nothing(self):
        durations = self.state / check_cache.DURATIONS_FILE
        (self.state / check_cache.DURATIONS_LOCK).mkdir(parents=True)
        report = run_checks.check_unit_tests(self.root, 1, durations=durations)
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(check_cache.read_durations(durations), {})

    def test_a_value_error_from_the_cache_or_the_durations_only_loses_the_reuse(self):
        durations = self.state / check_cache.DURATIONS_FILE
        with mock.patch.object(check_cache, "_write_json", side_effect=ValueError("embedded null byte")):
            self.cache.put("scripts/tests", {"tests": 1})
            history = check_cache.record_durations(durations, [{"label": "unit", "durationSeconds": 1, "limitSeconds": 800, "timeoutSeconds": None}])
        self.assertIsNone(self.cache.get("scripts/tests"))
        self.assertEqual(history["unit"]["limitSeconds"], 800)

    def test_a_value_error_from_the_durations_lock_records_nothing_and_fails_nothing(self):
        durations = self.state / check_cache.DURATIONS_FILE
        with mock.patch.object(check_cache.machine_lock, "acquire", side_effect=ValueError("embedded null byte")):
            history = check_cache.record_durations(durations, [{"label": "unit", "durationSeconds": 1, "limitSeconds": 800, "timeoutSeconds": None}])
        self.assertEqual(history, {})

    def test_a_cached_unit_records_no_duration(self):
        durations = self.state / check_cache.DURATIONS_FILE
        self.cache.put("scripts/tests", {"tests": 1})
        run_checks.check_unit_tests(self.root, 1, cache=self.cache, durations=durations)
        self.assertEqual(check_cache.read_durations(durations), {})

    def test_each_unit_process_gets_its_own_machine_state(self):
        (self.tests / "test_alpha.py").write_text(STATE_PROBE_MODULE, encoding="utf-8")
        output = Path(self.temporary.name) / "probe.txt"
        with mock.patch.dict(os.environ, {"PROBE_OUTPUT": str(output), machine_lock.STATE_VARIABLE: str(self.state)}):
            report = run_checks.check_unit_tests(self.root, 1)
        self.assertEqual(report["status"], "passed", report)
        seen = output.read_text(encoding="utf-8")
        self.assertTrue(seen)
        self.assertNotEqual(Path(seen), self.state)
        self.assertFalse(Path(seen).exists())


class MachineOptionsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "repository"
        self.root.mkdir()
        git(self.root, "init", "-q")
        git(self.root, "config", "user.name", "Fixture")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        (self.root / "file.txt").write_text("content\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "chore: fixture")
        self.state = Path(self.temporary.name) / "state"
        patcher = mock.patch.dict(os.environ, {machine_lock.STATE_VARIABLE: str(self.state), machine_lock.SLOTS_VARIABLE: "3"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_clean_checkout_uses_the_cache_of_its_tree(self):
        options = run_checks.machine_options(self.root, cache=True)
        self.assertEqual(options["cache"].tree, git(self.root, "rev-parse", "HEAD^{tree}").strip())
        self.assertEqual(options["slot_count"], 3)
        self.assertEqual(options["slots"], self.state / "cpu-slots")
        self.assertEqual(options["durations"], self.state / check_cache.DURATIONS_FILE)

    def test_a_changed_or_untracked_file_disables_the_cache(self):
        (self.root / "new.txt").write_text("new\n", encoding="utf-8")
        self.assertNotIn("cache", run_checks.machine_options(self.root, cache=True))

    def test_no_cache_keeps_the_budget_and_durations(self):
        options = run_checks.machine_options(self.root, cache=False)
        self.assertNotIn("cache", options)
        self.assertIn("slots", options)


if __name__ == "__main__":
    unittest.main()
