from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "report_development_retention.py"
sys.path.insert(0, str(ROOT / "scripts"))

import report_development_retention as retention


def write_run(directory: Path, run_id: str, status: str = "repository-complete", **fields: object) -> None:
    (directory / "plans" / run_id).mkdir(parents=True, exist_ok=True)
    (directory / "plans" / run_id / "implementation-plan.md").write_text("# Plan\n", encoding="utf-8")
    (directory / "runs").mkdir(exist_ok=True)
    record = {"schemaVersion": 3, "runId": run_id, "completedAt": "2026-09-01T10:00:00Z", "repositoryStatus": status, **fields}
    (directory / "runs" / f"{run_id}.json").write_text(json.dumps(record), encoding="utf-8")


class RetentionReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        development = self.root / "logs" / "Development"
        self.app = development / "example__app"
        write_run(self.app / "pr-12", "20260901T100000Z-first")
        write_run(self.app / "pr-12", "20260902T110000Z-second")
        write_run(self.app / "pr-13", "20260903T120000Z-open", status="partial")
        write_run(self.app / "tasks" / "PROJ-4", "20260904T130000Z-task")
        write_run(self.app / "branches" / "feature%2Fgrid", "20260905T140000Z-branch")
        write_run(self.app / "branches" / "main", "20260906T150000Z-main")
        (self.app / "tasks" / "not-a-key").mkdir()
        (self.app / "notes").mkdir()
        write_run(development / "example__other" / "pr-1", "20260907T160000Z-other")
        (development / "README.md").write_text("# Logs\n", encoding="utf-8")
        self.original = retention.run_gh

    def tearDown(self):
        retention.run_gh = self.original
        self.temporary.cleanup()

    def by_path(self, result: dict) -> dict:
        return {target["path"].split("example__app/", 1)[-1]: target for target in result["targets"]}

    def test_targets_are_listed_with_their_runs_and_pending_plans(self):
        (self.app / "INDEX.md").write_text("# example/app", encoding="utf-8")
        result = retention.report(self.root, ["example/app"], github=False)
        targets = self.by_path(result)
        self.assertEqual(sorted(targets), ["branches/feature%2Fgrid", "branches/main", "pr-12", "pr-13", "tasks/PROJ-4"])
        self.assertEqual(
            {key: targets["pr-12"][key] for key in ("repository", "kind", "identifier", "runCount", "planCount", "lastRunAt", "fileCount", "pendingPlans")},
            {
                "repository": "example/app",
                "kind": "pull-request",
                "identifier": 12,
                "runCount": 2,
                "planCount": 2,
                "lastRunAt": "2026-09-02T11:00:00Z",
                "fileCount": 4,
                "pendingPlans": [],
            },
        )
        self.assertEqual(targets["branches/feature%2Fgrid"]["identifier"], "feature/grid")
        self.assertEqual((targets["pr-13"]["verdict"], targets["pr-13"]["pendingPlans"]), ("keep", ["20260903T120000Z-open"]))
        self.assertEqual(targets["tasks/PROJ-4"]["verdict"], "manual")
        self.assertEqual(targets["pr-12"]["verdict"], "unknown")
        self.assertEqual(result["unrecognized"], ["logs/Development/example__app/notes", "logs/Development/example__app/tasks/not-a-key"])
        self.assertEqual(result["summary"], {"candidate": 0, "keep": 1, "manual": 1, "unknown": 3})
        self.assertEqual(retention.report(self.root, None, github=False)["targetCount"], 6)

    def test_a_plan_closed_by_a_later_record_is_not_pending(self):
        closure = {"planPath": "plans/20260903T120000Z-open/implementation-plan.md", "resolution": "abandoned", "reason": "Dropped"}
        write_run(self.app / "pr-13", "20260910T120000Z-close", closesPlans=[closure])
        self.assertEqual(self.by_path(retention.report(self.root, ["example/app"], github=False))["pr-13"]["pendingPlans"], [])

    def test_last_run_time_reads_every_run_id_form_in_utc(self):
        runs = [
            Path(f"{run_id}.json")
            for run_id in (
                "20260901T100000Z-compact",
                "20260901T080000-0400-compact-offset",
                "2026-09-01T120000Z-dashed",
                "2026-09-01T09-30-00-0400-dashed-offset",
                "20261399T000000Z-impossible",
                "run-without-time",
            )
        ]
        self.assertEqual(retention.last_run_time(runs), "2026-09-01T13:30:00Z")
        self.assertIsNone(retention.last_run_time(runs[-2:]))

    def test_a_run_whose_time_cannot_be_expressed_in_utc_is_skipped(self):
        overflow = Path("99991231T235959-0100-x.json")
        self.assertIsNone(retention.last_run_time([overflow]))
        self.assertEqual(retention.last_run_time([overflow, Path("20261102T101500Z-y.json")]), "2026-11-02T10:15:00Z")

    def test_github_states_select_the_candidates(self):
        calls = []

        def fake(*arguments):
            calls.append(arguments)
            if arguments[:2] == ("pr", "view"):
                state = {"12": "MERGED", "1": "OPEN"}.get(arguments[2])
                if state is None:
                    return subprocess.CompletedProcess(arguments, 1, "", "HTTP 502: bad gateway")
                return subprocess.CompletedProcess(arguments, 0, json.dumps({"state": state}), "")
            if arguments[1].endswith("/branches/feature%2Fgrid"):
                return subprocess.CompletedProcess(arguments, 1, "", "gh: Branch not found (HTTP 404)")
            return subprocess.CompletedProcess(arguments, 0, "", "")

        retention.run_gh = fake
        result = retention.report(self.root, None, github=True)
        targets = self.by_path(result)
        self.assertEqual((targets["pr-12"]["verdict"], targets["pr-12"]["reason"]), ("candidate", "the pull request is merged"))
        self.assertEqual(targets["branches/feature%2Fgrid"]["live"], {"branchExists": False})
        self.assertEqual(targets["branches/feature%2Fgrid"]["verdict"], "candidate")
        self.assertEqual(targets["branches/main"]["verdict"], "keep")
        other = next(target for target in result["targets"] if target["repository"] == "example/other")
        self.assertEqual(other["verdict"], "keep")
        self.assertNotIn(("pr", "view", "13", "--repo", "example/app", "--json", "state"), calls)
        self.assertEqual(result["summary"], {"candidate": 2, "keep": 3, "manual": 1, "unknown": 0})
        retention.run_gh = lambda *arguments: subprocess.CompletedProcess(arguments, 1, "", "HTTP 502: bad gateway")
        failed = self.by_path(retention.report(self.root, ["example/app"], github=True))
        self.assertEqual((failed["pr-12"]["verdict"], failed["pr-12"]["liveError"]), ("unknown", "HTTP 502: bad gateway"))
        retention.run_gh = lambda *arguments: subprocess.CompletedProcess(arguments, 1, "", "gh: Not Found (HTTP 404)")
        gone = self.by_path(retention.report(self.root, ["example/app"], github=True))["branches/feature%2Fgrid"]
        self.assertEqual((gone["verdict"], gone["live"], gone["liveError"]), ("unknown", None, "gh: Not Found (HTTP 404)"))

    def test_unreadable_records_keep_the_target_and_missing_logs_exit_2(self):
        (self.app / "pr-12" / "runs" / "20260901T100000Z-first.json").write_text("{", encoding="utf-8")
        target = self.by_path(retention.report(self.root, ["example/app"], github=False))["pr-12"]
        self.assertEqual((target["pendingPlans"], target["verdict"]), (None, "keep"))
        self.assertIn("Invalid run JSON", target["pendingPlansError"])
        write_run(self.app / "pr-14", "20261399T000000Z-impossible")
        write_run(self.app / "pr-14", "20260908T170000Z-possible")
        self.assertEqual(self.by_path(retention.report(self.root, ["example/app"], github=False))["pr-14"]["lastRunAt"], "2026-09-08T17:00:00Z")
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--repository-root", str(self.root / "missing")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual((completed.returncode, completed.stdout), (2, ""))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(retention.main(["--repository-root", str(self.root), "--repository", "example/other"]), 0)
        self.assertEqual(json.loads(output.getvalue())["targetCount"], 1)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(retention.main(["--repository-root", str(self.root / "missing"), "--logs-root", str(self.root), "--repository", "example/other"]), 0)
        self.assertEqual(json.loads(output.getvalue())["targetCount"], 1)


if __name__ == "__main__":
    unittest.main()
