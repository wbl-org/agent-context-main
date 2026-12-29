from __future__ import annotations

import errno
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.tests.test_setup_core import IS_WINDOWS, MARKER_NAME, ROOT, SETTINGS_SYNC_OFF, SetupTestCase, run_git
from agent_context_setup.session_sync import (
    CONTENTION_ERRNOS,
    LOCK_FILE,
    REPORT_FILE,
    SyncLock,
    hook_payload,
    run_sync,
    skill_sync_mutex_name,
)
from agent_context_setup.paths import SetupError


CLI = ROOT / "setup" / "agent_context_setup.py"
HAS_YAML = importlib.util.find_spec("yaml") is not None
HAS_TOMLLIB = sys.version_info >= (3, 11)
TIME_FORMAT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{7}Z")
LOCK_HOLDER = (
    "import sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from agent_context_setup.session_sync import SyncLock\n"
    "lock = SyncLock(sys.argv[2], 0)\n"
    "print(lock.acquire(), flush=True)\n"
    "sys.stdin.read()\n"
    "lock.release()\n"
)
MUTEX_HOLDER = (
    "import ctypes, sys\n"
    "kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)\n"
    "kernel32.CreateMutexW.restype = ctypes.c_void_p\n"
    "kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]\n"
    "kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]\n"
    "handle = kernel32.CreateMutexW(None, 0, sys.argv[1])\n"
    "print(kernel32.WaitForSingleObject(handle, 0), flush=True)\n"
    "sys.stdin.read()\n"
)


class SyncTestCase(SetupTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.assert_passed(self.install(clients=["Claude"], claude_native_skills="enable"))

    def sync(self, **overrides: object) -> dict[str, object]:
        values: dict[str, object] = {
            "repository_url": str(self.remote),
            "branch": "main",
            "repository_path": str(self.repo),
            "agents_path": str(self.agents),
            "codex_home": str(self.codex),
            "claude_home": str(self.claude),
            "copilot_home": str(self.copilot),
            "git_user_name": "Fixture",
            "skip_claude_ai_report": True,
            "skip_skills_upload": True,
        }
        values.update(overrides)
        return run_sync(**values)

    def report(self) -> dict[str, object]:
        return json.loads((self.agents / REPORT_FILE).read_text(encoding="utf-8"))

    def head(self) -> str:
        return str(self.state()["head"])

    def remote_head(self) -> str:
        return run_git("-C", str(self.remote), "rev-parse", "refs/heads/main")


class SessionSyncTests(SyncTestCase):
    def test_managed_claude_agents_reconcile_and_reject_conflicts(self):
        source = ROOT / "setup" / "claude-local" / "agents"
        self.publish("add bounded Claude agents", {
            f"setup/claude-local/agents/{name}": (source / name).read_bytes()
            for name in ("ac-reviewer.md", "ac-tester.md")
        })
        self.assert_passed(self.install(clients=["Claude"]))
        head = self.head()
        target = self.claude / "agents"
        unrelated = target / "user.md"
        user_content = b'---\n  "name": >-\n    user-agent\n  "description": User agent\n---\n'
        unrelated.write_bytes(user_content)
        self.assert_passed(self.install(clients=["Claude"]))
        managed = target / "ac-reviewer.md"
        original = managed.read_bytes()
        managed.unlink()
        self.assertIn("missing or stale", " ".join(self.validate()["errors"]))
        self.assertEqual(self.sync()["status"], "updated")
        self.assertEqual(self.head(), head)
        self.assertEqual(managed.read_bytes(), original)
        self.assert_passed(self.validate())
        conflict = target / "custom" / "other.md"
        conflict.parent.mkdir()
        conflict_content = br'---' + b'\n' + br'"name": "ac\u002dreviewer"' + b'\n---\n'
        conflict.write_bytes(conflict_content)
        self.assertIn("Conflicting Claude agent identity", " ".join(self.validate()["errors"]))
        blocked = self.sync()
        self.assertEqual(blocked["status"], "blocked")
        self.assertIn("Conflicting Claude agent identity", " ".join(blocked["errors"]))
        self.assertEqual(conflict.read_bytes(), conflict_content)
        conflict.write_bytes(b'---\nname: user-agent\n"name": ac-reviewer\n---\n')
        self.assertIn("Cannot establish Claude agent identity", " ".join(self.validate()["errors"]))
        self.assertEqual(self.sync()["status"], "blocked")
        self.assertEqual(unrelated.read_bytes(), user_content)

    def test_a_current_installation_is_reported_once(self):
        first = self.sync()

        self.assertEqual((first["status"], first["fetched"], first["notify"]), ("current", True, True))
        self.assertEqual((first["actions"], first["errors"], first["head"]), ([], [], self.head()))
        self.assertRegex(first["lastFetchUtc"], TIME_FORMAT)
        self.assertRegex(first["generatedAtUtc"], TIME_FORMAT)
        self.assertEqual(self.report(), first)

        second = self.sync()

        self.assertEqual((second["status"], second["fetched"], second["notify"]), ("current", False, False))
        self.assertEqual(second["lastFetchAttemptUtc"], first["lastFetchAttemptUtc"])
        self.assertEqual(second["notificationFingerprint"], first["notificationFingerprint"])

    def test_an_agents_path_inside_the_checkout_is_refused_before_anything_is_created(self):
        inside = self.repo / "x"
        before = sorted(os.listdir(self.repo))

        with self.assertRaises(SetupError) as raised:
            self.sync(agents_path=str(inside))

        self.assertIn(f"Managed root 'AgentsPath' overlaps the Agent Context checkout: {inside}", str(raised.exception))
        self.assertFalse(inside.exists())
        self.assertEqual(sorted(os.listdir(self.repo)), before)
        self.assertEqual(run_git("-C", str(self.repo), "status", "--porcelain"), "")

    def test_a_new_commit_is_fast_forwarded_and_reconciled(self):
        old = self.head()
        self.publish("change beta", {".agents/skills/beta/SKILL.md": "---\nname: beta\ndescription: Changed beta.\n---\n"})
        new = self.remote_head()

        result = self.sync(fetch_interval_minutes=0)

        self.assertEqual((result["status"], result["notify"], result["errors"]), ("updated", True, []))
        self.assertEqual(
            result["actions"],
            [
                f"Fast-forwarded main from {old[:12]} to {new[:12]}.",
                f"Reconciled installed skills at {new[:12]}: 3/3 shared, 3 Claude-native.",
            ],
        )
        self.assertIn(b"Changed beta.", (self.native("beta") / "SKILL.md").read_bytes())
        self.assertEqual(self.head(), new)
        self.assert_passed(self.validate())
        payload = hook_payload(result)
        self.assertEqual(result["warnings"], [SETTINGS_SYNC_OFF])
        self.assertEqual(payload["systemMessage"], f"Agent Context skills updated ({new[:12]}): 2 change(s) applied; 1 warning(s)")
        context = payload["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("Fast-forwarded main", context)
        self.assertEqual(self.report()["actions"], result["actions"])
        snapshot = result["notificationReportPath"]
        self.assertIn(f"Report: {snapshot}.", context)
        later = self.sync()
        self.assertEqual(later["actions"], [])
        self.assertEqual(json.loads(Path(snapshot).read_text(encoding="utf-8"))["actions"], result["actions"])

    def test_a_commit_without_installed_inputs_only_records_the_head(self):
        old = self.head()
        marker = self.shared("alpha") / MARKER_NAME
        before = marker.stat().st_mtime_ns
        self.publish("add notes", {"notes.txt": "Notes.\n"})
        new = self.remote_head()

        result = self.sync(fetch_interval_minutes=0)

        self.assertEqual(result["actions"], [f"Fast-forwarded main from {old[:12]} to {new[:12]}."])
        self.assertIn(
            f"Recorded {new[:12]} as the installed commit; no installed input changed since {old[:12]}.", result["notes"]
        )
        self.assertEqual(self.head(), new)
        self.assertEqual(marker.stat().st_mtime_ns, before)
        self.assert_passed(self.validate())

    def test_a_changed_claude_fragment_is_reconciled(self):
        self.publish("change the Claude fragment", {"setup/claude-local/CLAUDE.fragment.md": "Changed Claude bootstrap.\n"})

        result = self.sync(fetch_interval_minutes=0)

        self.assertEqual(result["status"], "updated")
        self.assertTrue(result["actions"][-1].startswith("Reconciled installed skills at "))
        self.assertIn(b"Changed Claude bootstrap.", self.client_file("Claude").read_bytes())
        self.assert_passed(self.validate())

    def test_the_reconciliation_never_runs_npm_for_the_next_handoff_playwright(self):
        self.publish("change the Claude fragment", {"setup/claude-local/CLAUDE.fragment.md": "Changed Claude bootstrap.\n"})
        with mock.patch("agent_context_setup.install.next_playwright.install", return_value={"warnings": []}) as install:
            self.assertEqual("updated", self.sync(fetch_interval_minutes=0)["status"])
        self.assertEqual([False], [call.kwargs["run_npm"] for call in install.call_args_list])
        with mock.patch("agent_context_setup.install.next_playwright.install", return_value={"warnings": []}) as install:
            self.assert_passed(self.install(clients=["Claude"]))
        self.assertEqual([True], [call.kwargs["run_npm"] for call in install.call_args_list])


class SyncLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="acs-lock-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.lock_path = os.path.join(self.directory, LOCK_FILE)

    def test_an_error_that_is_not_contention_is_raised_at_once(self):
        lock = SyncLock(self.lock_path, 60)

        with mock.patch.object(SyncLock, "_try_lock", side_effect=OSError(errno.ENOLCK, "No locks available")) as try_lock:
            with self.assertRaises(OSError) as raised:
                lock.acquire()

        self.assertEqual(raised.exception.errno, errno.ENOLCK)
        self.assertEqual(try_lock.call_count, 1)
        retaken = SyncLock(self.lock_path, 0)
        self.assertTrue(retaken.acquire())
        retaken.release()

    def test_contention_is_retried_until_the_lock_is_free(self):
        contention = OSError(min(CONTENTION_ERRNOS), "held")
        lock = SyncLock(self.lock_path, 30)
        real_try_lock = SyncLock._try_lock
        attempts = []

        def try_lock(self_lock):
            attempts.append(1)
            if len(attempts) < 3:
                raise contention
            real_try_lock(self_lock)

        with mock.patch.object(SyncLock, "_try_lock", try_lock):
            self.assertTrue(lock.acquire())

        self.assertEqual(len(attempts), 3)
        lock.release()

    def test_contention_past_the_timeout_reports_the_lock_as_busy(self):
        lock = SyncLock(self.lock_path, 0.2)

        with mock.patch.object(SyncLock, "_try_lock", side_effect=OSError(min(CONTENTION_ERRNOS), "held")):
            self.assertFalse(lock.acquire())

        self.assertIsNone(lock._handle)

    def test_a_second_lock_of_the_same_file_is_busy_until_the_first_is_released(self):
        first = SyncLock(self.lock_path, 0)
        self.assertTrue(first.acquire())
        second = SyncLock(self.lock_path, 0.2)

        self.assertFalse(second.acquire())
        first.release()

        self.assertTrue(second.acquire())
        second.release()

    @unittest.skipUnless(IS_WINDOWS, "the named mutex is a Windows object")
    def test_the_mutex_name_matches_the_powershell_derivation(self):
        expected = "Local\\WBLD4A-AgentContext-SkillSync-0c8233f3253ca731"

        self.assertEqual(skill_sync_mutex_name("C:\\Users\\Example\\.agents"), expected)
        self.assertEqual(skill_sync_mutex_name("c:/users/example/.agents/"), expected)

    @unittest.skipUnless(IS_WINDOWS, "the named mutex is a Windows object")
    def test_a_mutex_held_by_another_process_blocks_the_lock(self):
        holder = subprocess.Popen(
            [sys.executable, "-B", "-c", MUTEX_HOLDER, skill_sync_mutex_name(self.directory)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "0")
        lock = SyncLock(self.lock_path, 0.3)

        self.assertFalse(lock.acquire())
        self.assertIsNone(lock._handle)

        holder.stdin.close()
        self.assertEqual(holder.wait(timeout=60), 0)
        holder.stdout.close()
        self.assertTrue(lock.acquire())
        lock.release()


if __name__ == "__main__":
    unittest.main()
