from __future__ import annotations

import argparse
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from scripts.tests.support import bound_module_run
from scripts.tests.test_setup_core import setup_files
from scripts.tests.test_setup_session_sync import CLI, HAS_YAML, SyncTestCase
from agent_context_setup.session_sync import REPORT_FILE, hook_payload
from agent_context_setup import session_sync
from agent_context_setup.state import STATE_FILE

setUpModule = bound_module_run


@unittest.skipUnless(HAS_YAML, "The claude.ai comparison needs PyYAML")
class ClaudeAiReportTests(SyncTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.publish("add the skill verifier", setup_files(("scripts/verify_skill_sync.py",)))
        self.assertEqual(self.sync(fetch_interval_minutes=0)["status"], "updated")
        self.plugin = self.base / "plugin"
        skills = {"alpha": True, "beta": True, "delta": False}
        manifest = {"lastUpdated": 5, "skills": [{"name": name, "enabled": enabled} for name, enabled in skills.items()]}
        (self.plugin / "skills").mkdir(parents=True)
        (self.plugin / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        for name in skills:
            shutil.copytree(self.repo / ".agents" / "skills" / name, self.plugin / "skills" / name)
        for name in ("beta", "delta"):
            (self.plugin / "skills" / name / "SKILL.md").write_bytes(b"Outdated.\n")

    def sync_with_report(self) -> dict[str, object]:
        return self.sync(fetch_interval_minutes=0, skip_claude_ai_report=False, claude_ai_plugin_roots=[str(self.plugin)])

    def test_outdated_copies_are_reported_once(self):
        first = self.sync_with_report()

        claude_ai = first["claudeAi"]
        self.assertEqual(first["errors"], [])
        self.assertEqual(
            (claude_ai["status"], claude_ai["drift"], claude_ai["disabled"], claude_ai["missing"]),
            ("drift", ["beta"], ["delta"], []),
        )
        self.assertEqual(claude_ai["packageErrors"], ["beta: skill-updater package_skill.py is unavailable"])
        self.assertEqual(claude_ai["uploadDirectory"], str(self.agents / "claude-ai-upload"))
        payload = hook_payload(first)
        self.assertTrue(payload["systemMessage"].endswith("; claude.ai: 1 outdated"))
        context = payload["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"Report: {first['notificationReportPath']}. ", context)
        self.assertNotIn("beta", context)
        snapshot = json.loads(Path(first["notificationReportPath"]).read_text(encoding="utf-8"))
        self.assertEqual(snapshot["claudeAi"]["drift"], ["beta"])
        self.assertEqual(snapshot["claudeAi"]["packageErrors"], claude_ai["packageErrors"])

        self.assertFalse(self.sync_with_report()["notify"])

        shutil.copyfile(self.repo / ".agents" / "skills" / "beta" / "SKILL.md", self.plugin / "skills" / "beta" / "SKILL.md")
        third = self.sync_with_report()

        self.assertEqual((third["claudeAi"]["status"], third["notify"]), ("match", True))
        self.assertIn(f"Report: {third['notificationReportPath']}. ", hook_payload(third)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(json.loads(Path(third["notificationReportPath"]).read_text(encoding="utf-8"))["claudeAi"]["status"], "match")

    def test_no_copy_turned_on_is_reported_as_absent(self):
        manifest = {"lastUpdated": 6, "skills": [{"name": name, "enabled": False} for name in ("alpha", "beta", "delta")]}
        (self.plugin / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        result = self.sync_with_report()

        self.assertEqual((result["claudeAi"]["status"], result["claudeAi"]["drift"]), ("absent", []))
        self.assertFalse(result["notify"])
        self.assertIsNone(result["notificationReportPath"])
        self.assertEqual(self.report()["claudeAi"]["status"], "absent")

        result = self.sync(fetch_interval_minutes=0, skip_claude_ai_report=False,
                           claude_ai_plugin_roots=[str(self.plugin)], always_report=True)
        self.assertIsNotNone(result["notificationReportPath"])
        context = hook_payload(result)["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"Report: {result['notificationReportPath']}. ", context)
        self.assertNotIn("claude.ai copy", context)
        self.assertEqual(json.loads(Path(result["notificationReportPath"]).read_text(encoding="utf-8"))["claudeAi"]["status"], "absent")

    def test_a_failed_comparison_is_a_warning(self):
        (self.plugin / "manifest.json").write_text("{", encoding="utf-8")

        result = self.sync_with_report()

        self.assertEqual((result["status"], result["claudeAi"]), ("current", None))
        self.assertTrue(any(w.startswith("The claude.ai skill comparison failed: ") for w in result["warnings"]))


class SkillsUploadTests(SyncTestCase):
    def result_file(self):
        return self.agents / session_sync.SKILLS_UPLOAD_RESULT_FILE

    def sync_with_upload(self, previous=None, start=None) -> tuple[dict[str, object], mock.Mock]:
        if previous is not None:
            self.result_file().write_text(json.dumps(previous), encoding="utf-8")
        with mock.patch.object(session_sync, "start_skills_upload", side_effect=start) as started:
            return self.sync(skip_skills_upload=False), started

    def packaged(self, output_dir):
        return {
            "status": "packaged",
            "uploadDirectory": str(output_dir),
            "skillCount": 3,
            "selectedSkills": ["alpha", "beta", "delta"],
            "packaged": ["alpha", "beta"],
            "current": ["delta"],
            "failed": [],
            "removed": ["gamma.zip"],
            "kept": [],
        }

    def test_packaging_starts_detached_and_is_not_waited_for(self):
        self.sync()

        result, started = self.sync_with_upload()

        started.assert_called_once()
        self.assertTrue(str(started.call_args.args[1]).endswith(session_sync.SKILLS_UPLOAD_RESULT_FILE))
        self.assertEqual(started.call_args.args[2], result["head"])
        self.assertEqual(
            (result["status"], result["actions"], result["notify"], result["skillsUpload"]),
            ("current", [], False, {"status": "started"}),
        )

    def test_the_detached_start_shares_no_stream_with_the_hook(self):
        with mock.patch.object(session_sync.subprocess, "Popen") as popen:
            session_sync.start_skills_upload(str(self.repo), str(self.result_file()), "abc123")

        command = popen.call_args.args[0]
        options = popen.call_args.kwargs
        self.assertEqual(command[0], sys.executable)
        self.assertEqual(command[2], "skills-upload")
        self.assertEqual(command[command.index("--result-file") + 1], str(self.result_file()))
        self.assertEqual(command[command.index("--head") + 1], "abc123")
        self.assertEqual(command[command.index("--timeout") + 1], "600")
        self.assertEqual(
            (options["stdin"], options["stdout"], options["stderr"]),
            (subprocess.DEVNULL, subprocess.DEVNULL, subprocess.DEVNULL),
        )
        popen.return_value.wait.assert_not_called()
        popen.return_value.communicate.assert_not_called()

    def test_packaged_archives_are_actions(self):
        head = self.sync()["head"]
        upload = self.repo / ".agents" / "skills-upload"
        result, started = self.sync_with_upload({**self.packaged(upload), "head": head})

        started.assert_called_once()
        self.assertFalse(self.result_file().exists(), "a background result is reported once")
        self.assertFalse(self.result_file().with_name(self.result_file().name + ".taken").exists())
        self.assertEqual((result["status"], result["skillsUpload"]["status"]), ("updated", "packaged"))
        self.assertIn(
            f"Packaged 2 skill archive(s) in {upload}: alpha, beta; import them in ChatGPT.",
            result["actions"],
        )
        self.assertIn("Removed the archives of undeclared skills: gamma.zip.", result["actions"])
        self.assertEqual(self.report()["skillsUpload"]["packaged"], ["alpha", "beta"])
        self.assertEqual(self.report()["skillsUpload"]["current"], ["delta"])

    def test_same_head_stale_catalog_is_not_reported_as_packaged(self):
        head = self.sync()["head"]
        upload = self.repo / ".agents" / "skills-upload"
        valid = {**self.packaged(upload), "head": head}
        for name, previous in (
            ("changed selection", {**valid, "selectedSkills": ["alpha", "beta"]}),
            ("undeclared offer", {**valid, "current": ["gamma"]}),
            ("legacy undeclared offer", {key: value for key, value in {**valid, "current": ["gamma"]}.items()
                                         if key != "selectedSkills"}),
        ):
            with self.subTest(name=name):
                result, started = self.sync_with_upload(previous)

                started.assert_called_once()
                self.assertEqual(result["skillsUpload"], {"status": "started"})
                self.assertEqual(result["actions"], [])
                self.assertEqual(self.report()["skillsUpload"], {"status": "started"})
                self.assertFalse(self.result_file().exists())

    def test_retained_obsolete_archive_warns_against_import_and_requests_retry(self):
        head = self.sync()["head"]
        upload = self.repo / ".agents" / "skills-upload"
        result, started = self.sync_with_upload({
            "status": "current",
            "head": head,
            "uploadDirectory": str(upload),
            "selectedSkills": ["alpha", "beta", "delta"],
            "packaged": [],
            "current": ["alpha", "beta", "delta"],
            "removed": [],
            "failed": [],
            "kept": ["gamma.zip"],
        })

        started.assert_called_once()
        warning = "Potentially obsolete skill archives could not be inspected or removed; do not import them and retry: gamma.zip"
        self.assertEqual(result["skillsUpload"]["kept"], ["gamma.zip"])
        self.assertIn(warning, result["warnings"])
        self.assertIn(warning, self.report()["warnings"])
        self.assertTrue(result["notify"])
        self.assertEqual(result["errors"], [])

    def test_a_result_of_another_commit_is_not_recorded_as_current(self):
        head = self.sync()["head"]
        self.assertEqual(self.report()["head"], head)
        current = {"status": "current", "packaged": [], "removed": []}

        earlier, _ = self.sync_with_upload({**current, "head": "0" * 40})
        unnamed, _ = self.sync_with_upload(current)
        packaged, _ = self.sync_with_upload({**self.packaged(self.repo / ".agents" / "skills-upload"), "head": "0" * 40})
        same, _ = self.sync_with_upload({**current, "head": head})

        self.assertEqual(
            [result["skillsUpload"]["status"] for result in (earlier, unnamed, packaged, same)],
            ["started", "started", "started", "current"],
        )
        self.assertEqual(packaged["skillsUpload"], {"status": "started"})
        self.assertEqual(packaged["actions"], [])
        self.assertEqual(same["skillsUpload"]["head"], head)

    def test_current_archives_are_silent(self):
        head = self.sync()["head"]

        result, started = self.sync_with_upload({"status": "current", "head": head, "packaged": [], "removed": []})

        started.assert_called_once()
        self.assertEqual((result["status"], result["actions"], result["notify"]), ("current", [], False))

    def test_a_failed_archive_is_a_warning_that_never_blocks(self):
        result, _ = self.sync_with_upload({"status": "failed", "packaged": ["alpha"], "error": "beta: broken skill"})

        self.assertEqual((result["status"], result["errors"]), ("updated", []))
        self.assertIn("Some skill archives could not be packaged: beta: broken skill", result["warnings"])

        raised, _ = self.sync_with_upload(start=OSError("boom"))

        self.assertEqual(
            raised["skillsUpload"],
            {"status": "failed", "error": "packaging could not start: boom", "lastError": "beta: broken skill"},
        )
        self.assertEqual(
            [w for w in raised["warnings"] if w.startswith("Some skill archives")],
            ["Some skill archives could not be packaged: packaging could not start: boom"],
        )
        self.assertEqual(raised["errors"], [])

    def test_an_unchanged_failure_is_announced_once(self):
        head = self.sync()["head"]
        failed = {"status": "failed", "packaged": [], "removed": [], "error": "beta: broken skill", "head": head}
        warning = "Some skill archives could not be packaged: beta: broken skill"

        first, _ = self.sync_with_upload(failed)
        waiting, _ = self.sync_with_upload()
        again, _ = self.sync_with_upload(failed)
        still_waiting, _ = self.sync_with_upload()

        self.assertEqual([r["notify"] for r in (first, waiting, again, still_waiting)], [True, False, False, False])
        self.assertEqual(waiting["skillsUpload"], {"status": "started", "lastError": "beta: broken skill"})
        self.assertEqual(still_waiting["skillsUpload"], waiting["skillsUpload"])
        self.assertTrue(all(warning in r["warnings"] for r in (first, waiting, again, still_waiting)))

        repaired, _ = self.sync_with_upload({"status": "current", "packaged": [], "removed": [], "head": head})
        after, _ = self.sync_with_upload()

        self.assertEqual((repaired["skillsUpload"]["status"], repaired["notify"]), ("current", True))
        self.assertNotIn("lastError", repaired["skillsUpload"])
        self.assertNotIn(warning, repaired["warnings"])
        self.assertEqual((after["skillsUpload"], after["notify"]), ({"status": "started"}, False))

    def test_a_failure_to_start_is_not_carried(self):
        self.sync()

        raised, _ = self.sync_with_upload(start=OSError("boom"))
        started, _ = self.sync_with_upload()

        self.assertEqual(raised["skillsUpload"], {"status": "failed", "error": "packaging could not start: boom"})
        self.assertEqual(started["skillsUpload"], {"status": "started"})
        self.assertEqual([w for w in started["warnings"] if w.startswith("Some skill archives")], [])

    def test_a_result_written_while_one_is_read_is_kept(self):
        head = self.sync()["head"]
        newer = {"status": "failed", "error": "written meanwhile", "head": head}
        read_json_file = session_sync.read_json_file

        def read(path):
            if str(path).endswith(".taken"):
                self.result_file().write_text(json.dumps(newer), encoding="utf-8")
            return read_json_file(path)

        with mock.patch.object(session_sync, "read_json_file", side_effect=read):
            result, _ = self.sync_with_upload({"status": "current", "packaged": [], "removed": [], "head": head})

        self.assertEqual(result["skillsUpload"]["status"], "current")
        self.assertEqual(json.loads(self.result_file().read_text(encoding="utf-8")), newer)

        following, _ = self.sync_with_upload()

        self.assertEqual(following["skillsUpload"], newer)

    def test_an_unreadable_background_result_is_dropped(self):
        self.sync()
        self.result_file().write_text("{", encoding="utf-8")

        result, started = self.sync_with_upload()

        started.assert_called_once()
        self.assertEqual((result["status"], result["skillsUpload"]), ("current", {"status": "started"}))

    def test_a_skipped_or_blocked_sync_does_not_package(self):
        with mock.patch.object(session_sync, "start_skills_upload") as load:
            skipped = self.sync()
            (self.agents / STATE_FILE).unlink()
            blocked = self.sync(skip_skills_upload=False)

        load.assert_not_called()
        self.assertEqual((skipped["skillsUpload"], blocked["status"], blocked["skillsUpload"]), (None, "blocked", None))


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


class LocalChecksReportTests(unittest.TestCase):
    def test_the_hook_reports_no_local_check_result(self):
        payload = hook_payload({"status": "current", "head": "a" * 40, "reportPath": "report.json"})
        self.assertNotIn("Checks", payload["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("local checks", payload["systemMessage"])


if __name__ == "__main__":
    unittest.main()
