from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.tests import support

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import run_checks

REAL_TIME_BOUND = 1
BLOCKED_MODULE = f"""
import threading
import unittest

from scripts.tests.support import bound_module_run


def setUpModule():
    bound_module_run({REAL_TIME_BOUND})


class BlockedTests(unittest.TestCase):
    def setUp(self):
        self.block_in("setUp")

    def block_in(self, step):
        if step == "{{step}}":
            threading.Event().wait()

    def test_that_never_ends(self):
        self.block_in("test")
"""
STUCK_WATCHDOG = f"""

from scripts.tests import support

support.end_blocked_run = threading.Event().wait
support.REAL_TIME_WATCHDOG_GRACE = {REAL_TIME_BOUND}
"""

setUpModule = support.bound_module_run


class ModuleRunBoundTests(unittest.TestCase):
    def run_blocked(self, source: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "blocked.py").write_text(source, encoding="utf-8")
            return subprocess.run(
                [sys.executable, "-B", "-m", "unittest", "--buffer", "blocked"],
                cwd=directory,
                env={**os.environ, "PYTHONPATH": str(ROOT)},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )

    def test_a_blocked_test_fails_the_run_and_is_named(self):
        for step in ("setUp", "test"):
            with self.subTest(step):
                completed = self.run_blocked(BLOCKED_MODULE.replace("{step}", step))
                self.assertEqual(completed.returncode, 1, completed.stderr)
                self.assertIn("blocked in: blocked.BlockedTests.test_that_never_ends\n", completed.stderr)
                self.assertIn("in block_in", completed.stderr)

    def test_a_run_whose_watchdog_is_stuck_still_ends_with_its_stacks(self):
        completed = self.run_blocked(BLOCKED_MODULE.replace("{step}", "test") + STUCK_WATCHDOG)
        self.assertEqual(completed.returncode, 1, completed.stderr)
        self.assertIn("in test_that_never_ends", completed.stderr)

    def test_the_bound_ends_with_the_module(self):
        with (
            mock.patch.object(support.threading, "Timer") as timer,
            mock.patch.object(support, "faulthandler") as faulthandler,
            mock.patch.object(support.unittest, "addModuleCleanup") as cleanup,
        ):
            support.bound_module_run()
        timer.return_value.start.assert_called_once_with()
        faulthandler.dump_traceback_later.assert_called_once()
        self.assertEqual(
            [mock.call(timer.return_value.cancel), mock.call(faulthandler.cancel_dump_traceback_later)],
            cleanup.call_args_list,
        )

    def test_the_bound_comes_before_the_runners_own_limit(self):
        self.assertLess(support.REAL_TIME_MODULE_RUN + support.REAL_TIME_WATCHDOG_GRACE, run_checks.UNIT_TIMEOUT_SECONDS)


if __name__ == "__main__":
    unittest.main()
