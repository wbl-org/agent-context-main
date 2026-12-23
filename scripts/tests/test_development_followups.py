from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import development_followups

OPENER = "20261001T100000Z-open-notes"
CLOSER = "20261002T100000Z-apply-notes"
LATER = "20261003T100000Z-close-again"


class FollowUpReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.development = self.root / "logs" / "Development"

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, target: str, run_id: str, **fields: object) -> None:
        runs = self.development / target / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        record = {"runId": run_id, "completedAt": f"{run_id[:4]}-{run_id[4:6]}-{run_id[6:8]}T10:00:00Z", **fields}
        (runs / f"{run_id}.json").write_text(json.dumps(record), encoding="utf-8")

    def report(self, *repositories: str) -> dict:
        return development_followups.collect(self.development, list(repositories))

    def test_an_opened_follow_up_stays_open(self):
        self.write("owner__repo/pr-1", OPENER, followUps=[{"id": "retry-note", "summary": "Apply the retry note"}])
        report = self.report()
        self.assertEqual(report["summary"]["open"], 1)
        entry = report["followUps"][0]
        self.assertEqual(entry["ref"], f"{OPENER}#retry-note")
        self.assertEqual(entry["status"], "open")
        self.assertEqual(entry["repository"], "owner/repo")
        self.assertEqual(entry["target"], "owner__repo/pr-1")
        self.assertEqual(entry["openedBy"], OPENER)
        self.assertIsNone(entry["closedBy"])

    def test_a_configured_store_reports_the_same_follow_ups_as_a_directory(self):
        self.write("owner__repo/pr-1", OPENER, followUps=[{"id": "retry-note", "summary": "Apply the retry note"}])
        self.write("owner__repo/pr-1", CLOSER, closesFollowUps=[{"ref": f"{OPENER}#retry-note", "resolution": "Applied"}])
        self.write("other__repo/pr-2", LATER, followUps=[{"id": "other", "summary": "Other"}])
        contents = {path.relative_to(self.root).as_posix(): path.read_bytes() for path in self.development.rglob("*.json")}
        contents["logs/Development/owner__repo/pr-1/plans/x/delivery.json"] = b"{}"

        class Store:
            def route(self, target):
                return {"url": f"https://example.invalid/{target}"}

            def read_files(self, target, keep):
                return {path: content for path, content in contents.items() if keep(path)}

        output = io.StringIO()
        arguments = ["--repository", "owner/repo", "--status", "all", "--json"]
        with mock.patch.dict(os.environ), mock.patch.object(development_followups, "configured_store", return_value=Store()):
            os.environ.pop(development_followups.LOGS_ROOT_VARIABLE, None)
            with contextlib.redirect_stdout(output):
                self.assertEqual(development_followups.main(arguments), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report.pop("logsRoot"), "https://example.invalid/logs/Development")
        self.assertEqual(report, development_followups.select(self.report("owner/repo"), "all", False))

    def test_a_later_run_closes_it_by_reference_and_the_earliest_closer_wins(self):
        self.write("owner__repo/pr-1", OPENER, followUps=[{"id": "retry-note", "summary": "Apply the retry note"}])
        self.write("owner__repo/pr-1", LATER, closesFollowUps=[{"ref": f"{OPENER}#retry-note", "resolution": "Again"}])
        self.write("owner__repo/pr-1", CLOSER, closesFollowUps=[{"ref": f"{OPENER}#retry-note", "resolution": "Applied"}])
        report = self.report()
        entry = report["followUps"][0]
        self.assertEqual((entry["status"], entry["closedBy"], entry["resolution"]), ("closed", CLOSER, "Applied"))
        self.assertEqual(report["summary"], {**report["summary"], "open": 0, "closed": 1, "unmatchedCloses": 0})

    def test_a_close_applies_across_targets_but_not_before_the_opening(self):
        self.write("owner__repo/pr-1", OPENER, followUps=[{"id": "note", "summary": "Note"}])
        self.write("owner__repo/branches/main", CLOSER, closesFollowUps=[{"ref": f"{OPENER}#note", "resolution": "Elsewhere"}])
        self.write("owner__repo/pr-3", "20260901T100000Z-early", followUps=[{"id": "late", "summary": "Late"}])
        self.write("owner__repo/pr-3", "20260801T100000Z-before", closesFollowUps=[{"ref": "20260901T100000Z-early#late", "resolution": "Too early"}])
        report = self.report()
        self.assertEqual([(entry["id"], entry["status"]) for entry in report["followUps"]], [("late", "open"), ("note", "closed")])
        self.assertEqual([entry["closedBy"] for entry in report["unmatchedCloses"]], ["20260801T100000Z-before"])

    def test_runs_are_ordered_by_their_run_id_time_not_by_their_recorded_times(self):
        self.write("owner__repo/pr-1", OPENER, followUps=[{"id": "note", "summary": "Note"}], completedAt="2099-01-01T00:00:00Z")
        self.write("owner__repo/branches/main", CLOSER, closesFollowUps=[{"ref": f"{OPENER}#note", "resolution": "Applied"}], completedAt="2000-01-01T00:00:00Z")
        self.write("owner__repo/pr-2", LATER, closesFollowUps=[{"ref": f"{OPENER}#note", "resolution": "Again"}], completedAt="1999-01-01T00:00:00Z")
        report = self.report()
        self.assertEqual((report["followUps"][0]["status"], report["summary"]["unmatchedCloses"]), ("closed", 0))
        self.assertEqual(report["followUps"][0]["closedBy"], CLOSER)

    def test_unreadable_records_and_an_empty_root_make_the_report_incomplete(self):
        self.development.mkdir(parents=True)
        self.assertFalse(self.report()["summary"]["complete"])
        self.assertEqual(self.run_main("--count")[0], 1)
        self.write("owner__repo/pr-1", OPENER, followUps=[{"id": "note", "summary": "Note"}])
        self.assertTrue(self.report()["summary"]["complete"])
        self.assertEqual(self.run_main()[0], 0)
        (self.development / "owner__repo" / "pr-1" / "runs" / "broken.json").write_text("{", encoding="utf-8")
        report = self.report()
        self.assertEqual((report["summary"]["unreadable"], report["summary"]["complete"]), (1, False))
        status, text = self.run_main()
        self.assertEqual(status, 1)
        self.assertIn("INCOMPLETE: 1 unreadable records", text)

    def test_a_close_that_matches_nothing_is_reported_as_unmatched(self):
        self.write("owner__repo/pr-1", CLOSER, closesFollowUps=[{"ref": f"{OPENER}#missing", "resolution": "x"}])
        report = self.report()
        self.assertEqual(report["unmatchedCloses"], [{"ref": f"{OPENER}#missing", "closedBy": CLOSER, "target": "owner__repo/pr-1"}])

    def test_a_close_outside_the_shared_ref_grammar_is_a_warning_not_a_match(self):
        self.write("owner__repo/pr-1", OPENER, followUps=[{"id": "Retry-Note", "summary": "Opened outside the grammar"}])
        self.write("owner__repo/pr-1", CLOSER, closesFollowUps=[{"ref": f"{OPENER}#Retry-Note", "resolution": "Applied"}])
        report = self.report()
        self.assertEqual(report["followUps"][0]["status"], "open")
        self.assertEqual(report["unmatchedCloses"], [])
        self.assertEqual(report["warnings"], [f"owner__repo/pr-1/runs/{CLOSER}.json: a closing entry has no valid ref"])

    def test_a_malformed_run_id_without_times_orders_first_at_the_epoch(self):
        self.write("owner__repo/pr-1", OPENER, followUps=[{"id": "timed", "summary": "Timed"}])
        self.write("owner__repo/pr-1", "20261399T250000Z-bad", completedAt=None, followUps=[{"id": "untimed", "summary": "Untimed"}])
        report = self.report()
        self.assertEqual([(entry["id"], entry["openedAt"]) for entry in report["followUps"]], [("untimed", None), ("timed", "2026-10-01T10:00:00+00:00")])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = development_followups.main(["--logs-root", str(self.root), "--json"])
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output.getvalue())["summary"]["open"], 2)

    def test_dashed_and_offset_run_ids_without_times_order_by_their_time(self):
        for run_id in ("2026-10-03T08-00-00-0400-dashed-offset", "2026-10-02T100000Z-dashed", "20261001T100000-0400-compact-offset"):
            self.write("owner__repo/pr-1", run_id, completedAt=None, followUps=[{"id": "note", "summary": run_id}])
        self.assertEqual(
            [(entry["openedBy"], entry["openedAt"]) for entry in self.report()["followUps"]],
            [
                ("20261001T100000-0400-compact-offset", "2026-10-01T10:00:00-04:00"),
                ("2026-10-02T100000Z-dashed", "2026-10-02T10:00:00+00:00"),
                ("2026-10-03T08-00-00-0400-dashed-offset", "2026-10-03T08:00:00-04:00"),
            ],
        )

    def test_older_and_malformed_records_are_read_leniently(self):
        self.write("owner__repo/pr-1", OPENER, remainingItems=["Old free-text item", " "])
        self.write("owner__repo/pr-2", CLOSER, followUps="not a list", closesFollowUps=[{"ref": "no-hash"}, "text"])
        self.write("owner__repo/pr-3", LATER, followUps=[{"summary": "no id"}, 3])
        broken = self.development / "owner__repo" / "pr-4" / "runs"
        broken.mkdir(parents=True)
        (broken / "broken.json").write_text("{", encoding="utf-8")
        report = self.report()
        self.assertEqual(report["summary"]["records"], 3)
        self.assertEqual(report["summary"]["open"], 0)
        self.assertEqual(len(report["warnings"]), 6)
        self.assertEqual(report["legacy"], [{"target": "owner__repo/pr-1", "runId": OPENER, "items": ["Old free-text item"]}])
        self.assertEqual(report["summary"]["legacyRemainingItems"], 1)

    def test_legacy_items_come_only_from_a_latest_run_without_follow_up_fields(self):
        self.write("owner__repo/pr-1", OPENER, remainingItems=["Superseded"])
        self.write("owner__repo/pr-1", CLOSER, remainingItems=["Kept as text"], followUps=[])
        self.assertEqual(self.report()["legacy"], [])

    def test_repository_filter_and_status_selection(self):
        self.write("owner__repo/pr-1", OPENER, followUps=[{"id": "a", "summary": "A"}, {"id": "b", "summary": "B"}])
        self.write("owner__repo/pr-1", CLOSER, closesFollowUps=[{"ref": f"{OPENER}#a", "resolution": "done"}])
        self.write("other__repo/pr-1", LATER, followUps=[{"id": "c", "summary": "C"}])
        report = self.report("Owner/Repo")
        self.assertEqual([entry["id"] for entry in report["followUps"]], ["a", "b"])
        self.assertEqual([entry["id"] for entry in development_followups.select(report, "open", False)["followUps"]], ["b"])
        self.assertEqual([entry["id"] for entry in development_followups.select(report, "closed", False)["followUps"]], ["a"])
        self.assertEqual(len(development_followups.select(report, "all", False)["followUps"]), 2)

    def test_a_run_of_another_repository_closes_a_listed_follow_up(self):
        self.write("owner__repo/pr-1", OPENER, followUps=[{"id": "a", "summary": "A"}])
        self.write("other__repo/pr-2", CLOSER, closesFollowUps=[{"ref": f"{OPENER}#a", "resolution": "done"}, {"ref": "20260901T100000Z-gone#x"}])
        (self.development / "other__repo" / "pr-3" / "runs").mkdir(parents=True)
        (self.development / "other__repo" / "pr-3" / "runs" / f"{LATER}.json").write_text("{", encoding="utf-8")
        report = self.report("owner/repo")
        self.assertEqual([(entry["id"], entry["status"], entry["closedBy"]) for entry in report["followUps"]], [("a", "closed", CLOSER)])
        self.assertNotIn("selected", report["followUps"][0])
        self.assertEqual((report["summary"]["records"], report["unmatchedCloses"], report["warnings"]), (1, [], []))
        self.assertTrue(report["summary"]["complete"])
        other = self.report("other/repo")
        self.assertEqual((other["followUps"], other["summary"]["records"], other["summary"]["unreadable"]), ([], 1, 1))
        self.assertEqual([entry["ref"] for entry in other["unmatchedCloses"]], ["20260901T100000Z-gone#x"])

    def test_a_listed_follow_up_wins_over_the_same_ref_of_another_repository(self):
        self.write("another__repo/pr-1", OPENER, followUps=[{"id": "a", "summary": "Theirs"}])
        self.write("owner__repo/pr-1", OPENER, followUps=[{"id": "a", "summary": "Ours"}])
        report = self.report("owner/repo")
        self.assertEqual([(entry["summary"], entry["repository"]) for entry in report["followUps"]], [("Ours", "owner/repo")])
        self.assertEqual(report["warnings"], [])

    def test_command_line_prints_json_and_text(self):
        self.write("owner__repo/pr-1", OPENER, followUps=[{"id": "a", "summary": "Apply A"}], remainingItems=["Legacy"])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = development_followups.main(["--logs-root", str(self.root), "--json"])
        self.assertEqual(status, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["summary"]["open"], 1)
        self.assertEqual(report["legacy"], [])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            development_followups.main(["--logs-root", str(self.root), "--status", "all", "--legacy"])
        text = output.getvalue()
        self.assertIn("Follow-ups: 1 open, 0 closed", text)
        self.assertIn(f"- [open] {OPENER}#a: Apply A", text)

    def seed_filters(self) -> None:
        self.write(
            "owner__repo/branches/main",
            OPENER,
            followUps=[{"id": "retry-note", "summary": "Apply the Retry note"}, {"id": "docs", "summary": "Refresh docs"}],
        )
        self.write("owner__repo/branches/claude%2Fwork-1a2b3c", CLOSER, followUps=[{"id": "work-note", "summary": "Finish the work"}])
        self.write("owner__repo/pr-7", LATER, followUps=[{"id": "pr-note", "summary": "Answer the retry review"}])
        self.write("owner__repo/pr-8", "20261005T100000Z-legacy", remainingItems=["Legacy retry text"])
        self.write("owner__repo/branches/main", "20261004T100000Z-closer", closesFollowUps=[{"ref": f"{OPENER}#docs", "resolution": "Done"}, {"ref": f"{OPENER}#gone", "resolution": "x"}])

    def run_main(self, *arguments: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = development_followups.main(["--logs-root", str(self.root), *arguments])
        return status, output.getvalue()

    def refs(self, *arguments: str) -> list[str]:
        status, text = self.run_main("--json", "--status", "all", *arguments)
        self.assertEqual(status, 0)
        return [entry["id"] for entry in json.loads(text)["followUps"]]

    def test_without_the_new_options_the_output_is_unchanged(self):
        self.seed_filters()
        report = development_followups.collect(self.development)
        expected = development_followups.render_text(development_followups.select(report, "open", False))
        self.assertEqual(self.run_main()[1], expected + "\n")
        self.assertIs(development_followups.narrow(report, None, None), report)
        self.assertIn("  owner__repo/branches/main, opened by", expected)

    def test_target_keeps_one_directory_with_or_without_the_repository_directory(self):
        self.seed_filters()
        self.assertEqual(self.refs("--target", "branches/main"), ["retry-note", "docs"])
        self.assertEqual(self.refs("--target", "Owner__Repo/Branches/Main/"), ["retry-note", "docs"])
        self.assertEqual(self.refs("--target", "pr-7"), ["pr-note"])
        self.assertEqual(self.refs("--target", "pr"), [])

    def test_branch_names_are_encoded_like_the_target_directory(self):
        self.seed_filters()
        self.assertEqual(self.refs("--branch", "claude/work-1a2b3c"), ["work-note"])
        self.assertEqual(self.refs("--branch", "main"), ["retry-note", "docs"])
        self.assertEqual(self.refs("--branch", "claude"), [])

    def test_target_and_branch_exclude_each_other(self):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as raised:
            development_followups.main(["--logs-root", str(self.root), "--target", "pr-7", "--branch", "main"])
        self.assertEqual(raised.exception.code, 2)

    def test_an_empty_filter_is_refused(self):
        for option in ("--target", "--branch", "--grep"):
            for value in ("", "  "):
                errors = io.StringIO()
                with self.subTest(option=option, value=value), contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as raised:
                    development_followups.main(["--logs-root", str(self.root), option, value])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn(f"{option} needs a non-empty value", errors.getvalue())

    def test_grep_matches_id_and_summary_case_insensitively(self):
        self.seed_filters()
        self.assertEqual(self.refs("--grep", "RETRY"), ["retry-note", "pr-note"])
        self.assertEqual(self.refs("--grep", "work-note"), ["work-note"])
        self.assertEqual(self.refs("--grep", "absent"), [])
        status, text = self.run_main("--grep", "absent")
        self.assertEqual(status, 0)
        self.assertIn("Follow-ups: 0 open, 0 closed", text)
        self.assertNotIn("- [", text)

    def test_filters_combine_and_recount_the_matches(self):
        self.seed_filters()
        self.assertEqual(self.refs("--branch", "main", "--grep", "retry"), ["retry-note"])
        status, text = self.run_main("--status", "all", "--grep", "retry", "--legacy")
        self.assertEqual(status, 0)
        summary = text.splitlines()[0]
        self.assertIn("2 open, 0 closed, 0 unmatched closes", summary)
        self.assertIn("1 legacy remaining items", summary)
        self.assertIn("- [legacy] owner__repo/pr-8", text)
        self.assertNotIn("[unmatched]", text)
        unfiltered = self.run_main("--status", "all")[1].splitlines()[0]
        self.assertIn("3 open, 1 closed, 1 unmatched closes", unfiltered)
        self.assertEqual(self.run_main("--target", "branches/main")[1].count("[unmatched]"), 1)
        self.assertEqual(self.run_main("--target", "pr-7")[1].count("[unmatched]"), 0)

    def test_brief_prints_one_line_per_follow_up(self):
        self.seed_filters()
        status, text = self.run_main("--status", "all", "--brief")
        self.assertEqual(status, 0)
        lines = text.splitlines()
        self.assertEqual(lines[1], f"- [open] {OPENER}#retry-note: Apply the Retry note")
        self.assertEqual(lines[2], f"- [closed] {OPENER}#docs: Refresh docs (closed by 20261004T100000Z-closer)")
        self.assertFalse(any(line.startswith("  ") for line in lines))
        status, text = self.run_main("--status", "all", "--brief", "--json")
        entries = json.loads(text)["followUps"]
        self.assertEqual(set(entries[0]), {"ref", "status", "summary"})
        self.assertEqual(len(entries), 4)

    def test_count_prints_only_the_summary(self):
        self.seed_filters()
        status, text = self.run_main("--count", "--branch", "main")
        self.assertEqual(status, 0)
        self.assertEqual(len(text.splitlines()), 1)
        self.assertIn("1 open, 1 closed, 1 unmatched closes", text)
        status, text = self.run_main("--count", "--json", "--grep", "work")
        payload = json.loads(text)
        self.assertEqual(set(payload), {"logsRoot", "summary"})
        self.assertEqual((payload["summary"]["open"], payload["summary"]["closed"]), (1, 0))

    def test_older_than_keeps_the_follow_ups_opened_before_the_cutoff(self):
        self.seed_filters()
        report = development_followups.collect(self.development)
        now = datetime(2026, 10, 4, 10, tzinfo=timezone.utc)
        kept = development_followups.older_than(report, 2, now)
        self.assertEqual([entry["id"] for entry in kept["followUps"]], ["retry-note", "docs", "work-note"])
        self.assertEqual((kept["summary"]["open"], kept["summary"]["closed"]), (2, 1))
        self.assertEqual((kept["unmatchedCloses"], kept["legacy"], kept["summary"]["unmatchedCloses"]), ([], [], 0))
        self.assertEqual([entry["id"] for entry in development_followups.older_than(report, 3, now)["followUps"]], ["retry-note", "docs"])
        self.assertIs(development_followups.older_than(report, None), report)

    def test_older_than_on_the_command_line(self):
        self.seed_filters()
        self.assertEqual(self.refs("--older-than", "0"), ["retry-note", "docs", "work-note", "pr-note"])
        self.assertEqual(self.refs("--older-than", "100000"), [])
        status, text = self.run_main("--count", "--older-than", "0", "--branch", "main")
        self.assertEqual(status, 0)
        self.assertIn("1 open, 1 closed, 0 unmatched closes", text)
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as raised:
            development_followups.main(["--logs-root", str(self.root), "--older-than", "-1"])
        self.assertEqual(raised.exception.code, 2)

    def test_a_missing_log_root_stays_blocked_with_the_new_options(self):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            status = development_followups.main(["--logs-root", str(self.root / "missing"), "--branch", "main", "--grep", "x", "--count"])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(errors.getvalue())["status"], "blocked")

    def test_a_missing_log_root_is_blocked(self):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            status = development_followups.main(["--logs-root", str(self.root / "missing")])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(errors.getvalue())["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
