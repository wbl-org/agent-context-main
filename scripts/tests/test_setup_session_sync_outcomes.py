from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

from scripts.tests.test_setup_core import SETUP_SHARED
from scripts.tests.test_setup_session_sync import HAS_TOMLLIB, LOCK_HOLDER, SyncTestCase
from agent_context_setup.session_sync import (
    LOCK_BUSY_WARNING,
    LOCK_FILE,
    REPORT_FILE,
    SyncLock,
    format_time,
    hook_payload,
    parse_time,
)
from agent_context_setup.state import STATE_FILE


class SessionSyncOutcomeTests(SyncTestCase):
    def test_another_client_fragment_change_is_only_reported(self):
        self.assert_passed(self.install(clients=["Codex", "Claude"]))
        installed = self.client_file("Codex").read_bytes()
        self.publish("change the Codex fragment", {"setup/codex-local/AGENTS.fragment.md": "Changed Codex bootstrap.\n"})

        result = self.sync(fetch_interval_minutes=0)

        self.assertIn(
            "The Codex instruction fragment changed; the Claude session sync does not update it. Rerun setup for Codex.",
            result["warnings"],
        )
        self.assertEqual(self.client_file("Codex").read_bytes(), installed)
        self.assertEqual(self.head(), self.remote_head())

    @unittest.skipUnless(HAS_TOMLLIB, "The Codex config helper needs tomllib")
    def test_a_codex_config_fragment_change_is_only_reported(self):
        self.assert_passed(self.install(clients=["Codex", "Claude"], codex_config_sync="enable"))
        config = (self.codex / "config.toml").read_bytes()
        self.publish("change the Codex config fragment", {"setup/codex-local/config.fragment.toml": 'model = "other"\n'})

        result = self.sync(fetch_interval_minutes=0)

        self.assertIn(
            "The Codex config fragment changed; the Claude session sync does not update it. Rerun setup for Codex.",
            result["warnings"],
        )
        self.assertEqual((self.codex / "config.toml").read_bytes(), config)

    def test_an_unreachable_remote_is_retried_after_the_interval(self):
        moved = self.base / "moved.git"
        os.rename(self.remote, moved)
        warning = "Fetching origin/main failed; installed skills follow the local commit."

        first = self.sync()

        self.assertEqual((first["status"], first["fetched"], first["notify"]), ("current", False, True))
        self.assertEqual(first["fetchWarnings"], [warning])
        self.assertIn(warning, first["warnings"])
        self.assertIsNone(first["lastFetchUtc"])

        second = self.sync()

        self.assertEqual((second["notify"], second["fetchWarnings"]), (False, [warning]))
        self.assertEqual(second["lastFetchAttemptUtc"], first["lastFetchAttemptUtc"])

        os.rename(moved, self.remote)
        third = self.sync(fetch_interval_minutes=0)

        self.assertEqual((third["fetched"], third["fetchWarnings"], third["notify"]), (True, [], True))
        self.assertNotIn(warning, third["warnings"])

    def test_a_protected_change_blocks_until_it_is_resolved(self):
        source = self.repo / ".agents" / "skills" / "alpha" / "SKILL.md"
        original = source.read_bytes()
        source.write_bytes(b"Changed.\n")

        first = self.sync()
        second = self.sync()

        for result in (first, second):
            self.assertEqual((result["status"], result["notify"], result["head"]), ("blocked", True, self.head()))
            self.assertTrue(result["errors"][0].startswith("Protected Agent Context installation inputs have local changes (1)"))
        payload = hook_payload(first)
        self.assertTrue(payload["systemMessage"].startswith(f"Agent Context skills blocked ({self.head()[:12]}): Protected"))
        self.assertIn(f"Report: {first['notificationReportPath']}. ", payload["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("Protected", payload["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.report()["errors"], first["errors"])

        source.write_bytes(original)
        self.assertEqual(self.sync()["status"], "current")

    def test_unrelated_local_changes_are_noted(self):
        (self.repo / "notes.txt").write_bytes(b"Local.\n")

        result = self.sync()

        self.assertEqual(result["status"], "current")
        self.assertIn("The checkout has 1 unrelated local change(s); installed inputs remain commit-identified.", result["notes"])

    def test_a_state_of_another_repository_blocks(self):
        state_file = self.agents / STATE_FILE
        state = json.loads(state_file.read_text(encoding="utf-8"))
        own_identity = state["repositoryIdentity"]
        state["repositoryIdentity"] = "example.invalid/other-owner/other-repository"
        state_file.write_text(json.dumps(state), encoding="utf-8")

        result = self.sync()

        self.assertEqual(result["status"], "blocked")
        self.assertIn(
            "Setup state belongs to an unexpected repository identity: example.invalid/other-owner/other-repository",
            result["errors"],
        )
        state["repositoryIdentity"] = own_identity
        state_file.write_text(json.dumps(state), encoding="utf-8")
        self.assertEqual(self.sync()["status"], "current")

    def test_a_missing_setup_state_blocks(self):
        (self.agents / STATE_FILE).unlink()

        result = self.sync()

        self.assertEqual(result["status"], "blocked")
        self.assertTrue(result["errors"][0].startswith("Agent Context local setup has not run on this machine. Run "))

    def test_a_held_lock_skips_the_sync(self):
        lock = SyncLock(str(self.agents / LOCK_FILE), 0)
        self.assertTrue(lock.acquire())
        self.addCleanup(lock.release)

        result = self.sync(lock_timeout_seconds=0.3)

        self.assertEqual(
            result,
            {"status": "skipped", "notify": False, "reportPath": str(self.agents / REPORT_FILE), "warnings": [LOCK_BUSY_WARNING]},
        )
        self.assertFalse((self.agents / REPORT_FILE).exists())
        lock.release()
        self.assertEqual(self.sync()["status"], "current")

    def test_a_lock_held_by_another_process_skips_the_sync(self):
        holder = subprocess.Popen(
            [sys.executable, "-B", "-c", LOCK_HOLDER, str(SETUP_SHARED), str(self.agents / LOCK_FILE)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "True")

        self.assertEqual(self.sync(lock_timeout_seconds=0.3)["status"], "skipped")

        holder.stdin.close()
        self.assertEqual(holder.wait(timeout=60), 0)
        holder.stdout.close()
        self.assertEqual(self.sync()["status"], "current")

    def test_times_round_trip_in_the_report_format(self):
        parsed = parse_time("2026-10-09T13:57:47.1234567Z")

        self.assertEqual(format_time(parsed), "2026-10-09T13:57:47.1234560Z")
        self.assertEqual(parse_time("2026-10-09T15:57:47+02:00"), parse_time("2026-10-09T13:57:47Z"))
        self.assertIsNone(parse_time("yesterday"))
        self.assertIsNone(parse_time(None))


if __name__ == "__main__":
    unittest.main()
