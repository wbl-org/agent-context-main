from __future__ import annotations

import argparse
import importlib.util
import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from scripts.tests.support import bound_module_run
from scripts.tests.test_setup_session_sync import CLI, SyncTestCase
from agent_context_setup import session_sync
from agent_context_setup.session_sync import REPORT_FILE, hook_payload

setUpModule = bound_module_run


class SyncCommandLineTests(SyncTestCase):
    def load_cli(self):
        spec = importlib.util.spec_from_file_location("agent_context_setup_cli", CLI)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module

    def arguments(self, *extra: str) -> list[str]:
        return [
            "sync",
            "--repository-url",
            str(self.remote),
            "--repository-path",
            str(self.repo),
            "--agents-path",
            str(self.agents),
            "--claude-home",
            str(self.claude),
            "--skip-claude-ai-report",
            "--skip-skills-upload",
            *extra,
        ]

    def run_cli(self, cli, *extra: str) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.main(self.arguments(*extra))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_the_hook_prints_only_notable_results(self):
        cli = self.load_cli()
        head = self.head()

        code, output, _ = self.run_cli(cli)

        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertEqual(payload["systemMessage"], f"Agent Context skills current ({head[:12]})")
        self.assertEqual(payload["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertTrue(
            payload["hookSpecificOutput"]["additionalContext"].startswith(
                f"Agent Context skill sync: current at {head[:12]}. Report: {self.report()['notificationReportPath']}. "
            )
        )
        self.assertNotIn("\n", output)
        self.assertEqual(self.run_cli(cli), (0, "", ""))
        code, output, _ = self.run_cli(cli, "--always")
        self.assertEqual((code, json.loads(output)["systemMessage"]), (0, f"Agent Context skills current ({head[:12]})"))

    def test_the_hook_prints_the_shell_guard_lesson_at_every_start(self):
        cli = self.load_cli()
        head = self.head()
        lesson = self.agents / "shell-guard.lesson.txt"
        lesson.parent.mkdir(parents=True, exist_ok=True)
        lesson.write_text("﻿Use the Write tool for long files.\n", encoding="utf-8")

        code, output, _ = self.run_cli(cli)

        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertEqual(payload["systemMessage"], f"Agent Context skills current ({head[:12]})")
        self.assertTrue(payload["hookSpecificOutput"]["additionalContext"].endswith("\nUse the Write tool for long files."))
        code, output, _ = self.run_cli(cli)
        self.assertEqual(
            (code, json.loads(output)),
            (0, {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "Use the Write tool for long files."}}),
        )
        lesson.write_text(" \n", encoding="utf-8")
        self.assertEqual(self.run_cli(cli), (0, "", ""))
        lesson.unlink()
        self.assertEqual(self.run_cli(cli), (0, "", ""))

    def test_an_internal_error_still_exits_zero(self):
        cli = self.load_cli()

        with mock.patch.object(cli, "run_sync", side_effect=RuntimeError("boom")):
            code, output, error = self.run_cli(cli)

        self.assertEqual((code, error), (0, ""))
        payload = json.loads(output)
        self.assertEqual(payload["systemMessage"], "Agent Context skills blocked (unknown): Agent Context skill sync could not run: boom; no fresh report available")
        self.assertIn("retry session sync", payload["hookSpecificOutput"]["additionalContext"])

    def test_large_sync_details_stay_out_of_context(self):
        detail = "large detail " * 1000
        result = {
            "status": "updated",
            "head": "a" * 40,
            "reportPath": "report.json",
            "notificationReportPath": "report.json.notification-fixture.json",
            "actions": [detail],
            "warnings": [detail],
            "claudeAi": {"drift": [detail], "packageErrors": [detail]},
            "scheduledTasks": {"pending": [{"taskId": "one"}], "lines": [detail]},
        }
        payload = hook_payload(result, "lesson")
        context = payload["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(len(context.splitlines()), 2)
        self.assertLess(len(context), 550)
        self.assertIn("session with the Claude desktop scheduled-tasks tools must read scheduledTasks and register/update/pause and confirm", context)
        self.assertIn("scheduled-task sessions defer", context)
        self.assertIn("sessions without these tools leave it pending and do not report it as open work", context)
        self.assertNotIn(detail, context)
        for notice in ("1 warning(s)", "1 outdated", "1 scheduled task change(s)"):
            self.assertIn(notice, payload["systemMessage"])
            self.assertIn(notice, context)
        self.assertEqual(context.splitlines()[-1], "lesson")

    def test_report_write_failure_does_not_point_to_stale_report(self):
        result = {
            "status": "updated",
            "head": "a" * 40,
            "reportPath": "report.json",
            "errors": ["first error", "second error"],
            "warnings": ["Codex config warning", "another warning",
                         "The sync report could not be written: " + "x" * 1000,
                         "The notification report could not be written: disk full"],
            "scheduledTasks": {"pending": [{"taskId": "one"}], "lines": ["task detail"]},
        }
        payload = hook_payload(result)
        context = payload["hookSpecificOutput"]["additionalContext"]
        for notice in ("no fresh report available", "first error", "second error",
                       "Codex config warning", "another warning", "disk full",
                       "retry session sync", "retry to recover scheduledTasks",
                       "session with the Claude desktop scheduled-tasks tools must", "register/update/pause and confirm",
                       "scheduled-task sessions defer", "sessions without these tools leave it pending"):
            self.assertIn(notice, context)
        self.assertNotIn("report.json", context)
        self.assertLess(len(context), 1200)

    def test_latest_report_failure_still_preserves_notification(self):
        real_write = session_sync.write_bytes_atomic

        def fail_latest(path, data):
            if path == str(self.agents / REPORT_FILE):
                raise OSError("latest report unavailable")
            return real_write(path, data)

        with mock.patch.object(session_sync, "write_bytes_atomic", side_effect=fail_latest):
            result = self.sync()
        snapshot = result["notificationReportPath"]
        self.assertTrue(result["notify"])
        self.assertIn("latest report unavailable", str(result["warnings"]))
        self.assertEqual(json.loads((self.agents / snapshot).read_text(encoding="utf-8")), result)
        self.assertIn(f"Report: {snapshot}.", hook_payload(result)["hookSpecificOutput"]["additionalContext"])

    def test_snapshot_failure_replays_original_actions_after_next_sync(self):
        self.sync()
        self.publish("change beta", {".agents/skills/beta/SKILL.md": "---\nname: beta\ndescription: Changed beta.\n---\n"})
        real_write = session_sync.write_bytes_atomic
        report_path = str(self.agents / REPORT_FILE)

        def fail_snapshot(path, data):
            if str(path).startswith(report_path + ".notification-"):
                self.assertTrue(self.report()["notificationPending"])
                raise OSError("snapshot unavailable")
            return real_write(path, data)

        with mock.patch.object(session_sync, "write_bytes_atomic", side_effect=fail_snapshot):
            failed = self.sync(fetch_interval_minutes=0)
        self.assertTrue(failed["actions"])
        self.assertTrue(failed["notificationPending"])
        self.assertIsNone(failed["notificationReportPath"])
        self.assertEqual(self.report(), failed)
        self.assertIn("Fast-forwarded main", hook_payload(failed)["hookSpecificOutput"]["additionalContext"])

        with mock.patch.object(session_sync, "write_bytes_atomic", side_effect=fail_snapshot):
            quiet = self.sync()
            for _ in range(4):
                repeat = self.sync()
                self.assertEqual(repeat["recoveredNotifications"], quiet["recoveredNotifications"])
                self.assertEqual(repeat["recoveredNotificationsOmitted"], 0)
            self.publish("change alpha", {".agents/skills/alpha/SKILL.md": "---\nname: alpha\ndescription: Changed alpha.\n---\n"})
            new = self.sync(fetch_interval_minutes=0)
            self.assertTrue(new["actions"])
            fallback = hook_payload(new)["hookSpecificOutput"]["additionalContext"]
            for action in new["actions"]:
                self.assertIn(action[:120], fallback)
            self.assertIn("historical action(s); sample:", fallback)
            self.assertLess(len(fallback), 1200)

        retried = self.sync()
        self.assertTrue(retried["notify"])
        self.assertFalse(retried["notificationPending"])
        self.assertEqual(retried["actions"], [])
        self.assertEqual([item["actions"] for item in retried["recoveredNotifications"]], [failed["actions"], new["actions"]])
        snapshot = retried["notificationReportPath"]
        self.assertEqual(json.loads((self.agents / snapshot).read_text(encoding="utf-8")), retried)
        self.assertEqual(self.report(), retried)
        self.assertIn("Read recoveredNotifications", hook_payload(retried)["hookSpecificOutput"]["additionalContext"])
        self.assertFalse(self.sync()["notify"])

    def test_recovery_journal_limit_reports_omitted_notifications(self):
        report_path = str(self.agents / REPORT_FILE)
        real_write = session_sync.write_bytes_atomic

        def fail_snapshot(path, data):
            if str(path).startswith(report_path + ".notification-"):
                raise OSError("snapshot unavailable")
            return real_write(path, data)

        def report(action, attempt=0):
            return {"notify": bool(action), "head": "a" * 40, "status": "current",
                    "generatedAtUtc": f"2026-12-08T00:00:{attempt:02d}Z",
                    "actions": [action] if action else [], "warnings": [], "errors": [],
                    "skillsUpload": {"status": "current", "attempt": attempt}}

        with mock.patch.object(session_sync, "RECOVERED_NOTIFICATION_LIMIT", 2):
            previous = {}
            with mock.patch.object(session_sync, "write_bytes_atomic", side_effect=fail_snapshot):
                for attempt, action in enumerate(("recurring", "older", "recurring", "newest", None)):
                    previous = session_sync.persist_sync_report(report(action, attempt), report_path, False, previous)
                self.assertEqual(previous["recoveredNotificationsOmitted"], 1)
                self.assertIn("1 older recovery notification(s) omitted", hook_payload(previous)["hookSpecificOutput"]["additionalContext"])
            recovered = session_sync.persist_sync_report(report(None), report_path, False, previous)
            notifications = recovered["recoveredNotifications"]
            self.assertEqual([item["actions"] for item in notifications], [["recurring"], ["newest"]])
            self.assertEqual(notifications[0]["generatedAtUtc"], "2026-12-08T00:00:02Z")
            self.assertEqual(notifications[0]["skillsUpload"]["attempt"], 2)
            self.assertEqual(recovered["recoveredNotificationsOmitted"], 1)
            self.assertFalse(recovered["notificationPending"])
            snapshot = json.loads((self.agents / recovered["notificationReportPath"]).read_text(encoding="utf-8"))
            self.assertEqual(snapshot, recovered)
            self.assertIn("1 older recovery notification(s) omitted", hook_payload(recovered)["hookSpecificOutput"]["additionalContext"])

    def test_both_report_writes_fail_with_actionable_change(self):
        self.sync()
        self.publish("change beta", {".agents/skills/beta/SKILL.md": "---\nname: beta\ndescription: Changed beta.\n---\n"})
        real_write = session_sync.write_bytes_atomic
        report_path = str(self.agents / REPORT_FILE)

        def fail_reports(path, data):
            if str(path).startswith(report_path):
                raise OSError("disk full")
            return real_write(path, data)

        with mock.patch.object(session_sync, "write_bytes_atomic", side_effect=fail_reports):
            result = self.sync(fetch_interval_minutes=0)
        self.assertIsNone(result["notificationReportPath"])
        context = hook_payload(result)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Fast-forwarded main", context)
        self.assertIn("Reconciled installed skills", context)
        self.assertIn("disk full", context)
        self.assertNotIn("Report:", context)
        self.assertLess(len(context), 1200)

    def test_notification_history_keeps_only_recent_notified_runs(self):
        first = self.sync()
        quiet = self.sync()
        self.assertIsNone(quiet["notificationReportPath"])
        self.assertTrue((self.agents / first["notificationReportPath"]).is_file())
        with mock.patch.object(session_sync, "NOTIFICATION_REPORT_LIMIT", 2):
            second = self.sync(always_report=True)
            third = self.sync(always_report=True)
        self.assertFalse((self.agents / first["notificationReportPath"]).exists())
        for result in (second, third):
            self.assertTrue((self.agents / result["notificationReportPath"]).is_file())

    def test_the_fetch_interval_is_bounded(self):
        cli = self.load_cli()

        self.assertEqual((cli._fetch_interval("0"), cli._fetch_interval("1440")), (0, 1440))
        for value in ("-1", "1441", "ten"):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                cli._fetch_interval(value)

    def test_the_script_writes_utf8_json_and_exits_zero(self):
        completed = subprocess.run(
            [sys.executable, "-B", str(CLI), *self.arguments("--always")],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout.decode("utf-8"))
        self.assertTrue(payload["systemMessage"].startswith("Agent Context skills current ("))


if __name__ == "__main__":
    unittest.main()
