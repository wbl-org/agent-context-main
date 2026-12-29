from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from scripts.tests.support import bound_module_run
from scripts.tests.test_setup_core import setup_files
from scripts.tests.test_setup_session_sync import HAS_YAML, SyncTestCase
from agent_context_setup.session_sync import hook_payload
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


class LocalChecksReportTests(unittest.TestCase):
    def test_the_hook_reports_no_local_check_result(self):
        payload = hook_payload({"status": "current", "head": "a" * 40, "reportPath": "report.json"})
        self.assertNotIn("Checks", payload["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("local checks", payload["systemMessage"])


if __name__ == "__main__":
    unittest.main()
