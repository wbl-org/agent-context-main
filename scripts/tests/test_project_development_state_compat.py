from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import project_development_state as state_projection


class ProjectDevelopmentStateCompatibilityTests(unittest.TestCase):
    def load_run(self, data: dict) -> list[tuple]:
        with tempfile.TemporaryDirectory() as temporary:
            runs = Path(temporary) / "runs"
            runs.mkdir()
            (runs / "run.json").write_text(json.dumps(data) + "\n", encoding="utf-8")
            return state_projection.load_runs(runs)

    def test_local_agent_uncommitted_repository_status_projects_partial(self):
        for profile in ("chatgpt-local", "codex-local", "claude-local", "copilot-local", "antigravity-local", "claude-app"):
            with self.subTest(profile=profile):
                runs = self.load_run(
                    {
                        "schemaVersion": 3,
                        "runId": "20260909T141603Z-pr101-sample-regression",
                        "completedAt": "2026-09-09T14:23:10Z",
                        "runtimeProfile": profile,
                        "result": "blocked-live-regressions",
                        "repositoryStatus": "local-uncommitted",
                        "target": {"repository": "owner/repo", "branch": "main"},
                    }
                )
                self.assertEqual(
                    state_projection.build_projection(runs)["latest"]["repositoryStatus"], "partial"
                )

    def test_non_local_uncommitted_repository_status_is_rejected(self):
        with self.assertRaises(state_projection.ProjectionError):
            self.load_run(
                {
                    "schemaVersion": 3,
                    "runId": "20260909T141604Z-v3",
                    "completedAt": "2026-09-09T14:23:11Z",
                    "runtimeProfile": "chatgpt-connector",
                    "result": "partial",
                    "repositoryStatus": "local-uncommitted",
                    "target": {"repository": "owner/repo", "branch": "main"},
                }
            )

    def test_run_id_grammar_accepts_ref_safe_ids(self):
        for run_id in (
            "20260929T194328Z-phase3-development-record-scripts",
            "019714e0-d587-4678-aae1-6fc65ac9e7b2",
            "2026-07-30T20-27-00Z-proj101-sample-feature",
            "run.v2_final",
            "a" * 128,
        ):
            with self.subTest(run_id=run_id):
                self.assertEqual(state_projection.validate_run_id(run_id, Path("run.json")), run_id)

    def test_run_id_grammar_rejects_git_invalid_refs(self):
        for run_id in ("a..b", "run.lock", "run.", "-run", ".run", "run/child", "run+1", "run id", "a" * 129, "", None):
            with self.subTest(run_id=run_id):
                with self.assertRaises(state_projection.ProjectionError):
                    state_projection.validate_run_id(run_id, Path("run.json"))

    def test_non_object_run_record_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            runs = Path(temporary) / "runs"
            runs.mkdir()
            (runs / "run.json").write_text("[]\n", encoding="utf-8")
            with self.assertRaisesRegex(state_projection.ProjectionError, "not a JSON object"):
                state_projection.load_runs(runs)

    def test_non_object_target_or_snapshot_is_rejected(self):
        moment = datetime(2026, 10, 23, tzinfo=timezone.utc)
        for field in ("target", "sourceSnapshot"):
            with self.subTest(field):
                with self.assertRaisesRegex(state_projection.ProjectionError, f"{field} must be an object"):
                    state_projection.build_projection([(moment, Path("run.json"), {"runId": "run", field: "owner/repo"})])

    def test_run_id_offset_timestamps_order_runs(self):
        runs = self.load_run(
            {"schemaVersion": 2, "runId": "20260909T101500-0400-offset", "result": "completed", "target": {}}
        )
        self.assertEqual(runs[0][0].isoformat(), "2026-09-09T10:15:00-04:00")

    def test_run_id_time_reads_the_four_forms(self):
        for run_id, expected in (
            ("20261029T202117Z-compact", "2026-10-29T20:21:17+00:00"),
            ("20261029T202117Z", "2026-10-29T20:21:17+00:00"),
            ("20260909T101500-0400-compact-offset", "2026-09-09T10:15:00-04:00"),
            ("2026-07-30T202700Z-dashed", "2026-07-30T20:27:00+00:00"),
            ("2026-07-30T20-27-00-0400-dashed-offset", "2026-07-30T20:27:00-04:00"),
        ):
            with self.subTest(run_id=run_id):
                self.assertEqual(state_projection.run_id_time(run_id).isoformat(), expected)

    def test_run_id_time_is_none_for_a_malformed_or_untimed_run_id(self):
        for run_id in ("20261399T250000Z-bad", "2026-02-30T100000Z-bad", "20261029T202117Zsuffix", "run-without-time", ""):
            with self.subTest(run_id=run_id):
                self.assertIsNone(state_projection.run_id_time(run_id))

    def test_projection_still_rejects_an_untimed_record_without_a_run_id_time(self):
        for run_id, message in (
            ("20261399T250000Z-bad", "invalid runId timestamp"),
            ("run-without-time", "no verified temporal identity for run"),
        ):
            with self.subTest(run_id=run_id):
                with self.assertRaisesRegex(state_projection.ProjectionError, message):
                    self.load_run({"schemaVersion": 3, "runId": run_id, "repositoryStatus": "partial", "target": {}})

    def test_follow_up_ref_grammar(self):
        self.assertEqual(
            state_projection.parse_follow_up_ref("20261029T202117Z-observability#followup-ref-grammar"),
            ("20261029T202117Z-observability", "followup-ref-grammar"),
        )
        for ref in ("20261029T202117Z-run#Retry-Note", "a..b#note", "-run#note", "run-without-hash", "run#note#again", "run #note", "#note", "run#", None, 12):
            with self.subTest(ref=ref):
                self.assertIsNone(state_projection.parse_follow_up_ref(ref))

    def test_a_record_that_closes_plans_projects_like_any_record(self):
        runs = self.load_run(
            {
                "schemaVersion": 3,
                "runId": "20261101T161833Z-close-plans",
                "completedAt": "2026-11-01T18:00:00Z",
                "result": "completed",
                "repositoryStatus": "repository-complete",
                "target": {"repository": "owner/repo", "branch": "main"},
                "closesPlans": [
                    {"planPath": "plans/20261001T100000Z-old/implementation-plan.md", "resolution": "abandoned", "reason": "Dropped"}
                ],
            }
        )
        latest = state_projection.build_projection(runs)["latest"]
        self.assertEqual((latest["runId"], latest["repositoryStatus"]), ("20261101T161833Z-close-plans", "repository-complete"))

    def test_a_record_without_a_plan_projects_no_plan_path(self):
        runs = self.load_run(
            {
                "schemaVersion": 3,
                "runId": "20261102T100000Z-read-only-analysis",
                "completedAt": "2026-11-02T11:00:00Z",
                "result": "completed",
                "repositoryStatus": "repository-complete",
                "planPath": None,
                "target": {"repository": "owner/repo", "branch": "main"},
            }
        )
        self.assertIsNone(state_projection.build_projection(runs)["latest"]["planPath"])


if __name__ == "__main__":
    unittest.main()
