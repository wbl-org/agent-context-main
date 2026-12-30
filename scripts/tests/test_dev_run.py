from __future__ import annotations

import contextlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "dev_run.py"
sys.path.insert(0, str(ROOT / "scripts"))

import dev_run

NOW = datetime(2026, 9, 29, 19, 43, 28, tzinfo=timezone.utc)
RUN_ID = "20260929T194328Z-phase3-scripts"
TARGET = Path("logs/Development/owner__repo/pr-12")


def run_cli(*arguments: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=cwd,
        check=False,
    )


def valid_record(**changes: object) -> dict:
    record = json.loads((ROOT / "templates" / "development" / "run.json").read_text(encoding="utf-8"))
    record.update(
        {
            "runId": RUN_ID,
            "startedAt": "2026-09-29T19:43:28Z",
            "completedAt": "2026-09-29T20:10:00Z",
            "workflow": "implementation-planner",
            "runtimeProfile": "claude-local",
            "planPath": f"plans/{RUN_ID}/implementation-plan.md",
            "repositoryStatus": "repository-complete",
            "result": "completed",
            "commitsCreated": ["a" * 40, {"sha": "b" * 40, "message": "fix: x"}],
            "validation": [
                "regression-finder: REGRESSION: NONE",
                "independent review: VERDICT: APPROVE",
                "python -m unittest: OK",
            ],
        }
    )
    record["target"] = {**record["target"], "repository": "owner/repo", "pullRequest": 12, "branch": "feature/x"}
    record["sourceSnapshot"] = {
        **record["sourceSnapshot"],
        "processedHead": "c" * 40,
        "instructionFingerprint": "sha256:" + "d" * 64,
    }
    record.update(changes)
    return record


class RunIdentityTests(unittest.TestCase):
    def test_new_run_id_uses_utc(self):
        self.assertEqual(dev_run.new_run_id("phase3-scripts", NOW), RUN_ID)
        local = NOW.astimezone(timezone(timedelta(hours=-4)))
        self.assertEqual(dev_run.new_run_id("phase3-scripts", local), RUN_ID)

    def test_new_run_id_rejects_bad_slugs(self):
        for slug in ("Phase3", "phase_3", "-phase", "phase-", "phase--3", "", "a" * 120):
            with self.subTest(slug=slug):
                with self.assertRaises(dev_run.DevRunError):
                    dev_run.new_run_id(slug, NOW)

    def test_target_directory_precedence(self):
        base = PurePosixPath("logs/Development/owner__repo")
        self.assertEqual(dev_run.target_directory("owner/repo", 12, "PROJ-4", "feature/x"), base / "pr-12")
        self.assertEqual(dev_run.target_directory("owner/repo", None, "PROJ-4", "feature/x"), base / "tasks" / "PROJ-4")
        self.assertEqual(
            dev_run.target_directory("owner/repo", None, None, "agent/project-navigation"),
            base / "branches" / "agent%2Fproject-navigation",
        )

    def test_transferred_repository_keeps_its_evidence_directory(self):
        base = PurePosixPath("logs/Development/WBLD4A__agent-context/branches/main")
        for repository in ("wbl-org/agent-context", "WBLD4A/agent-context"):
            with self.subTest(repository=repository):
                self.assertEqual(dev_run.target_directory(repository, None, None, "main"), base)

    def test_target_directory_rejects_bad_inputs(self):
        for arguments in (
            ("owner/repo", None, None, None),
            ("owner/repo", 0, None, None),
            ("owner/repo", None, "proj-4", None),
            ("owner", None, None, "main"),
            ("owner/repo/extra", None, None, "main"),
        ):
            with self.subTest(arguments=arguments):
                with self.assertRaises(dev_run.DevRunError):
                    dev_run.target_directory(*arguments)

    def test_render_plan_fills_identity_fields(self):
        template = (ROOT / "templates" / "development" / "implementation-plan.md").read_text(encoding="utf-8")
        plan = dev_run.render_plan(template, RUN_ID, "owner/repo", "2026-09-29T19:43:28Z")
        self.assertIn(f"- Run ID: `{RUN_ID}`", plan)
        self.assertIn("- Repository: `owner/repo`", plan)
        self.assertIn("- Created at: `2026-09-29T19:43:28Z`", plan)
        self.assertNotIn("Selected project", plan)
        self.assertIn("<concise target title>", plan)

    def test_render_plan_detects_template_drift(self):
        with self.assertRaises(dev_run.DevRunError):
            dev_run.render_plan("# Plan\n", RUN_ID, "owner/repo", "2026-09-29T19:43:28Z")


class RecordValidationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.target = Path(self.temporary.name) / TARGET
        (self.target / "plans" / RUN_ID).mkdir(parents=True)
        (self.target / "plans" / RUN_ID / "implementation-plan.md").write_text("# Plan\n", encoding="utf-8")
        (self.target / "runs").mkdir()
        self.index = dev_run.load_index(ROOT)

    def tearDown(self):
        self.temporary.cleanup()

    def errors(self, record: dict, name: str = RUN_ID) -> list[str]:
        return dev_run.record_errors(record, self.target / "runs" / f"{name}.json", self.index)

    def test_valid_record(self):
        self.assertEqual(self.errors(valid_record()), [])

    def test_a_read_only_record_with_no_change_needs_no_plan(self):
        record = valid_record(mode="read-only", planPath=None, filesModified=[], commitsCreated=[])
        self.assertEqual(self.errors(record), [])
        self.assertEqual(dev_run.run_gate_errors(record, self.target / "runs" / f"{RUN_ID}.json"), [])

    def test_a_record_that_changed_something_still_needs_its_plan(self):
        error = "planPath must be plans/<run-id>/implementation-plan.md or review-plan.md"
        unchanged = {"mode": "read-only", "planPath": None, "filesModified": [], "commitsCreated": []}
        for changes in ({"mode": "mutation"}, {"filesModified": ["a.py"]}, {"commitsCreated": ["a" * 40]}):
            with self.subTest(changes=changes):
                self.assertIn(error, self.errors(valid_record(**{**unchanged, **changes})))
        absent = valid_record(**unchanged)
        del absent["planPath"]
        self.assertIn(error, self.errors(absent))

    def test_each_broken_field_is_reported(self):
        for changes, error in (
            ({"schemaVersion": 2}, "schemaVersion must be 3"),
            ({"runId": "a..b"}, "runId does not match the run-ID grammar"),
            ({"startedAt": "2026-09-29T19:43:28"}, "startedAt must be an ISO-8601 time with a timezone"),
            ({"completedAt": "2026-09-29T19:00:00Z"}, "completedAt is before startedAt"),
            ({"workflow": " "}, "workflow must be a non-empty string"),
            ({"repositoryStatus": "done"}, "repositoryStatus must be one of repository-complete, partial, blocked, local-uncommitted"),
            ({"planPath": "implementation-plan.md"}, "planPath must be plans/<run-id>/implementation-plan.md or review-plan.md"),
            ({"planPath": "plans/other-run/implementation-plan.md"}, "planPath does not exist: plans/other-run/implementation-plan.md"),
            ({"validation": None}, "validation must be a list"),
            ({"commitsCreated": ["main"]}, "commitsCreated entries must be full commit SHAs or objects with a full sha"),
        ):
            with self.subTest(changes=changes):
                self.assertIn(error, self.errors(valid_record(**changes)))

    def test_workflow_starts_with_a_known_skill(self):
        for workflow in ("bug-fixer -> regression-finder", "review-follow-up/pr-reviewer", "task-resolver→pr-reviewer", "regression-finder, pr-reviewer"):
            with self.subTest(workflow=workflow):
                self.assertEqual(self.errors(valid_record(workflow=workflow)), [])
        error = "workflow must start with a route owner or skill of .agents/routing.json or .agents/skills, not 'repo-test-writer'"
        self.assertIn(error, self.errors(valid_record(workflow="repo-test-writer -> yeet")))

    def test_a_root_without_routing_skips_the_workflow_check(self):
        root = Path(self.temporary.name) / "checkout"
        (root / ".agents").mkdir(parents=True)
        shutil.copy(ROOT / ".agents" / "instruction-index.json", root / ".agents" / "instruction-index.json")
        index = dev_run.load_index(root)
        self.assertNotIn("skills", index)
        self.assertEqual(dev_run.record_errors(valid_record(workflow="repo-test-writer"), self.target / "runs" / f"{RUN_ID}.json", index), [])

    def test_responsible_skill_is_the_leading_skill_name(self):
        for workflow, skill in (
            ("bug-fixer->regression-finder", "bug-fixer"),
            ("review-follow-up/pr-reviewer", "review-follow-up"),
            (" task-resolver → yeet", "task-resolver"),
            ("yeet + pr-reviewer", "yeet"),
            ("anthropic-skills:docx, yeet", "anthropic-skills:docx"),
            ("-> yeet", None),
            (None, None),
        ):
            with self.subTest(workflow=workflow):
                self.assertEqual(dev_run.responsible_skill(workflow), skill)

    def test_session_is_optional_and_checked_when_present(self):
        self.assertEqual(self.errors(valid_record(session={"client": "claude-desktop", "id": "local_1b2c3d4e-5f60-4a7b-8c9d-0e1f2a3b4c5d"})), [])
        record = valid_record()
        del record["session"]
        self.assertEqual(self.errors(record), [])
        for session, error in (
            ("local_1", "session must be null or an object with client and id"),
            ({"id": "local_1"}, "session.client must be a non-empty string"),
            ({"client": "claude-desktop", "id": "local 1"}, "session.id must be a session identifier"),
            ({"client": "claude-desktop"}, "session.id must be a session identifier"),
        ):
            with self.subTest(session=session):
                self.assertIn(error, self.errors(valid_record(session=session)))

    def test_modes_and_profiles_come_from_the_instruction_index(self):
        index = json.loads((ROOT / ".agents" / "instruction-index.json").read_text(encoding="utf-8"))
        self.assertEqual(self.index["runtimeProfiles"], set(index["runtimeProfiles"]))
        self.assertIn("mutation", self.index["modes"])
        errors = self.errors(valid_record(mode="bug-fix", runtimeProfile="laptop"))
        self.assertTrue(any(error.startswith("mode must be one of") for error in errors))
        self.assertTrue(any(error.startswith("runtimeProfile must be one of") for error in errors))

    def test_local_uncommitted_requires_a_local_profile(self):
        self.assertEqual(self.errors(valid_record(repositoryStatus="local-uncommitted")), [])
        self.assertIn(
            "repositoryStatus local-uncommitted requires a local-agent runtime profile",
            self.errors(valid_record(repositoryStatus="local-uncommitted", runtimeProfile="chatgpt-connector")),
        )

    def test_file_name_and_location_must_match(self):
        self.assertIn(f"the file name must be {RUN_ID}.json", self.errors(valid_record(), "other"))
        record = valid_record()
        record["target"] = {**record["target"], "pullRequest": 13}
        self.assertIn("target.pullRequest must be 12 in pr-12", self.errors(record))
        record["target"] = {**record["target"], "pullRequest": 12, "repository": "owner/other"}
        self.assertIn("target.repository owner/other does not match the directory owner__repo", self.errors(record))

    def test_branch_named_like_a_pull_request_directory(self):
        branch = Path(self.temporary.name) / "logs/Development/owner__repo/branches/pr-12"
        (branch / "plans" / RUN_ID).mkdir(parents=True)
        (branch / "plans" / RUN_ID / "implementation-plan.md").write_text("# Plan\n", encoding="utf-8")
        record = valid_record()
        record["target"] = {**record["target"], "branch": "pr-12"}
        self.assertEqual(dev_run.record_errors(record, branch / "runs" / f"{RUN_ID}.json", self.index), [])

    def test_branch_and_task_directories(self):
        branch = Path(self.temporary.name) / "logs/Development/owner__repo/branches/feature%2Fx"
        (branch / "plans" / RUN_ID).mkdir(parents=True)
        (branch / "plans" / RUN_ID / "implementation-plan.md").write_text("# Plan\n", encoding="utf-8")
        record = valid_record()
        self.assertEqual(dev_run.record_errors(record, branch / "runs" / f"{RUN_ID}.json", self.index), [])
        record["target"] = {**record["target"], "branch": "main"}
        self.assertIn(
            "target.branch does not encode to the directory feature%2Fx",
            dev_run.record_errors(record, branch / "runs" / f"{RUN_ID}.json", self.index),
        )
        task = Path(self.temporary.name) / "logs/Development/owner__repo/tasks/PROJ-4"
        self.assertIn(
            "target.jiraKey must be 'PROJ-4' in PROJ-4",
            dev_run.record_errors(valid_record(), task / "runs" / f"{RUN_ID}.json", self.index),
        )

    def test_preserved_evidence_directory_accepts_either_repository_name(self):
        branch = Path(self.temporary.name) / "logs/Development/WBLD4A__agent-context/branches/feature%2Fx"
        (branch / "plans" / RUN_ID).mkdir(parents=True)
        (branch / "plans" / RUN_ID / "implementation-plan.md").write_text("# Plan\n", encoding="utf-8")
        for repository in ("wbl-org/agent-context", "WBLD4A/agent-context"):
            with self.subTest(repository=repository):
                record = valid_record()
                record["target"] = {**record["target"], "repository": repository}
                self.assertEqual(dev_run.record_errors(record, branch / "runs" / f"{RUN_ID}.json", self.index), [])

    def test_snapshot_identities(self):
        record = valid_record()
        record["sourceSnapshot"] = {**record["sourceSnapshot"], "baseSha": "main", "instructionFingerprint": None}
        errors = self.errors(record)
        self.assertIn("sourceSnapshot.baseSha must be null or a full commit SHA", errors)
        self.assertIn("sourceSnapshot.instructionFingerprint must be sha256:<64 hex digits>", errors)

    def test_follow_ups_are_optional_and_checked_when_present(self):
        record = valid_record()
        del record["followUps"], record["closesFollowUps"]
        self.assertEqual(self.errors(record), [])
        valid = valid_record(
            followUps=[{"id": "apply-reviewer-note", "summary": "Apply the reviewer note on retries"}],
            closesFollowUps=[{"ref": "20260901T000000Z-earlier#flaky-test", "resolution": "Fixed the test"}],
        )
        self.assertEqual(self.errors(valid), [])
        for changes, error in (
            ({"followUps": {}}, "followUps must be a list"),
            ({"followUps": [{"id": "Bad Id", "summary": "x"}]}, "followUps[0].id must be a lowercase kebab-case slug of at most 64 characters"),
            ({"followUps": [{"id": "a" * 65, "summary": "x"}]}, "followUps[0].id must be a lowercase kebab-case slug of at most 64 characters"),
            ({"followUps": [{"id": "a", "summary": "x"}, {"id": "a", "summary": "y"}]}, "followUps[1].id a is not unique"),
            ({"followUps": [{"id": "a", "summary": " "}]}, "followUps[0].summary must be a non-empty string"),
            ({"followUps": ["a"]}, "followUps[0].summary must be a non-empty string"),
            ({"closesFollowUps": "a#b"}, "closesFollowUps must be a list"),
            ({"closesFollowUps": [{"ref": "flaky-test", "resolution": "x"}]}, "closesFollowUps[0].ref must be <run-id>#<follow-up id>"),
            ({"closesFollowUps": [{"ref": "a..b#flaky-test", "resolution": "x"}]}, "closesFollowUps[0].ref must be <run-id>#<follow-up id>"),
            ({"closesFollowUps": [{"ref": f"{RUN_ID}#flaky-test", "resolution": "x"}]}, "closesFollowUps[0].ref cannot close a follow-up of the same run"),
            ({"closesFollowUps": [{"ref": "20260901T000000Z-earlier#flaky-test"}]}, "closesFollowUps[0].resolution must be a non-empty string"),
        ):
            with self.subTest(changes=changes):
                self.assertIn(error, self.errors(valid_record(**changes)))

    def test_blocked_needs_are_optional_and_checked_when_present(self):
        record = valid_record()
        record.pop("blockedNeeds", None)
        self.assertEqual(self.errors(record), [])
        valid = valid_record(
            blockedNeeds=[
                {"need": "docker", "detail": "the Docker daemon does not answer", "resolution": "repaired"},
                {"need": "disk", "detail": "2.0 GB free, under 5.0 GB", "resolution": "unresolved"},
                {"need": "access:gh", "detail": "signed out", "resolution": "waited"},
            ]
        )
        self.assertEqual(self.errors(valid), [])
        for changes, error in (
            ({"blockedNeeds": {}}, "blockedNeeds must be a list"),
            ({"blockedNeeds": ["docker"]}, "blockedNeeds[0] must be an object"),
            ({"blockedNeeds": [{"need": "gpu", "detail": "x", "resolution": "waited"}]}, "blockedNeeds[0].need must be one of docker, sqlserver, node, playwright, disk, memory, jira or access:<id>"),
            ({"blockedNeeds": [{"need": "access:", "detail": "x", "resolution": "waited"}]}, "blockedNeeds[0].need must be one of docker, sqlserver, node, playwright, disk, memory, jira or access:<id>"),
            ({"blockedNeeds": [{"need": ["access:gh"], "detail": "x", "resolution": "waited"}]}, "blockedNeeds[0].need must be one of docker, sqlserver, node, playwright, disk, memory, jira or access:<id>"),
            ({"blockedNeeds": [{"need": "jira", "detail": " ", "resolution": "waited"}]}, "blockedNeeds[0].detail must be a non-empty string"),
            ({"blockedNeeds": [{"need": "jira", "detail": "x", "resolution": "fixed"}]}, "blockedNeeds[0].resolution must be one of repaired, waited, unresolved"),
        ):
            with self.subTest(changes=changes):
                self.assertIn(error, self.errors(valid_record(**changes)))

    def test_a_follow_up_ref_outside_the_shared_grammar_keeps_its_message(self):
        self.assertIn(
            "closesFollowUps[0].ref must be <run-id>#<follow-up id>",
            self.errors(valid_record(closesFollowUps=[{"ref": "20260901T000000Z-earlier#Flaky-Test", "resolution": "x"}])),
        )

    def other_plan(self, run_id: str) -> str:
        (self.target / "plans" / run_id).mkdir(parents=True, exist_ok=True)
        (self.target / "plans" / run_id / "implementation-plan.md").write_text("# Plan\n", encoding="utf-8")
        return f"plans/{run_id}/implementation-plan.md"

    def test_closes_plans_is_optional_and_accepts_each_resolution(self):
        record = valid_record()
        del record["closesPlans"]
        self.assertEqual(self.errors(record), [])
        replacement = "20260920T000000Z-replacement"
        (self.target / "runs" / f"{replacement}.json").write_text("{}", encoding="utf-8")
        closures = [
            {"planPath": self.other_plan("20260901T000000Z-replaced-here"), "resolution": "superseded", "supersededBy": RUN_ID, "reason": "This run replaced it"},
            {"planPath": self.other_plan("20260902T000000Z-replaced-before"), "resolution": "superseded", "supersededBy": replacement, "reason": "An earlier run replaced it"},
            {"planPath": self.other_plan("20260903T000000Z-done"), "resolution": "completed", "reason": "Commit 1f73f6c3 landed it"},
            {"planPath": self.other_plan("20260904T000000Z-dropped"), "resolution": "abandoned", "supersededBy": None, "reason": "No longer wanted"},
        ]
        self.assertEqual(self.errors(valid_record(closesPlans=closures)), [])

    def test_each_broken_plan_closure_is_reported(self):
        other = self.other_plan("20260901T000000Z-other")
        (self.target / "runs" / "20260920T000000Z-replacement.json").write_text("{}", encoding="utf-8")

        def closure(**changes: object) -> dict:
            return {"planPath": other, "resolution": "abandoned", "reason": "Dropped", **changes}

        for closures, error in (
            ({"planPath": other}, "closesPlans must be a list"),
            (["text"], "closesPlans[0] must be an object"),
            ([closure(planPath=f"plans/{RUN_ID}/implementation-plan.md")], "closesPlans[0].planPath cannot close this run's own plan"),
            ([closure(planPath="plans/20260901T000000Z-other/review-plan.md")], "closesPlans[0].planPath must be plans/<run-id>/implementation-plan.md"),
            ([closure(planPath="plans/a..b/implementation-plan.md")], "closesPlans[0].planPath must be plans/<run-id>/implementation-plan.md"),
            ([closure(planPath="plans/20260905T000000Z-missing/implementation-plan.md")], "closesPlans[0].planPath does not exist: plans/20260905T000000Z-missing/implementation-plan.md"),
            ([closure(), closure()], f"closesPlans[1].planPath {other} is listed twice"),
            ([closure(resolution="done")], "closesPlans[0].resolution must be one of superseded, completed, abandoned"),
            ([closure(supersededBy="20260920T000000Z-replacement")], "closesPlans[0].supersededBy is only allowed with the resolution superseded"),
            ([closure(resolution="superseded")], "closesPlans[0].supersededBy must be the run ID that replaced the plan"),
            ([closure(resolution="superseded", supersededBy="a..b")], "closesPlans[0].supersededBy must be the run ID that replaced the plan"),
            ([closure(resolution="superseded", supersededBy="20260901T000000Z-other")], "closesPlans[0].supersededBy cannot be the closed plan's own run"),
            ([closure(resolution="superseded", supersededBy="20260921T000000Z-unknown")], "closesPlans[0].supersededBy names no run record of this target: 20260921T000000Z-unknown"),
            ([closure(reason=" ")], "closesPlans[0].reason must be a non-empty string"),
            ([closure(reason=None)], "closesPlans[0].reason must be a non-empty string"),
        ):
            with self.subTest(closures=closures):
                self.assertIn(error, self.errors(valid_record(closesPlans=closures)))
        continued = valid_record(planPath=other, closesPlans=[closure()])
        self.assertIn("closesPlans[0].planPath cannot close this run's own plan", self.errors(continued))
        listed = valid_record(planPath=[other], closesPlans=[closure()])
        self.assertIn("planPath must be plans/<run-id>/implementation-plan.md or review-plan.md", self.errors(listed))


class PendingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.target = Path(self.temporary.name) / TARGET
        (self.target / "runs").mkdir(parents=True)

    def tearDown(self):
        self.temporary.cleanup()

    def plan(self, run_id: str) -> None:
        path = self.target / "plans" / run_id / "implementation-plan.md"
        path.parent.mkdir(parents=True)
        path.write_text("# Plan\n", encoding="utf-8")

    def run_record(self, run_id: str, status: str, plan_run_id: str | None = None, **changes: object) -> None:
        record = valid_record(runId=run_id, repositoryStatus=status, planPath=f"plans/{plan_run_id or run_id}/implementation-plan.md", **changes)
        (self.target / "runs" / f"{run_id}.json").write_text(json.dumps(record), encoding="utf-8")

    def test_plans_without_a_complete_record_are_pending(self):
        self.plan("20260929T100000Z-missing")
        self.plan("20260929T110000Z-partial")
        self.plan("20260929T120000Z-complete")
        self.plan("20260929T130000Z-continued")
        self.run_record("20260929T110000Z-partial", "partial")
        self.run_record("20260929T120000Z-complete", "repository-complete")
        self.run_record("20260929T130000Z-continued", "blocked")
        self.run_record("20260929T140000Z-follow-up", "repository-complete", "20260929T130000Z-continued")
        pending = dev_run.pending_plans(self.target)
        self.assertEqual(
            [(item["runId"], item["status"], item["latestRunPath"]) for item in pending],
            [
                ("20260929T100000Z-missing", "no-run-record", None),
                ("20260929T110000Z-partial", "partial", "runs/20260929T110000Z-partial.json"),
            ],
        )
        self.assertEqual(len(dev_run.pending_plans(self.target, "20260929T110000Z-partial")), 1)

    def test_empty_runs_directory(self):
        self.plan("20260929T100000Z-missing")
        self.assertEqual(dev_run.pending_plans(self.target)[0]["status"], "no-run-record")

    def test_a_closed_plan_is_listed_as_closed_by_its_earliest_closer(self):
        for run_id in ("20260929T100000Z-missing", "20260929T110000Z-partial", "20260929T120000Z-complete", "20260929T130000Z-open"):
            self.plan(run_id)
        self.run_record("20260929T110000Z-partial", "partial")
        self.run_record("20260929T120000Z-complete", "repository-complete")
        missing, partial, complete = (f"plans/{run_id}/implementation-plan.md" for run_id in ("20260929T100000Z-missing", "20260929T110000Z-partial", "20260929T120000Z-complete"))
        self.run_record(
            "20260929T140000Z-late-closer",
            "repository-complete",
            completedAt="2026-09-29T23:00:00Z",
            closesPlans=[{"planPath": missing, "resolution": "completed", "reason": "Later"}],
        )
        self.run_record(
            "20260929T150000Z-early-closer",
            "partial",
            completedAt="2026-09-29T21:00:00Z",
            closesPlans=[
                {"planPath": missing, "resolution": "abandoned", "reason": " Dropped "},
                {"planPath": partial, "resolution": "superseded", "supersededBy": "20260929T150000Z-early-closer", "reason": "Replaced"},
                {"planPath": complete, "resolution": "abandoned", "reason": "Covered anyway"},
            ],
        )
        self.assertEqual([(item["runId"], item["status"]) for item in dev_run.pending_plans(self.target)], [("20260929T130000Z-open", "no-run-record")])
        self.assertEqual(
            dev_run.plan_states(self.target)[1],
            [
                {"runId": "20260929T100000Z-missing", "planPath": missing, "resolution": "abandoned", "supersededBy": None, "reason": "Dropped", "closedBy": "20260929T150000Z-early-closer"},
                {"runId": "20260929T110000Z-partial", "planPath": partial, "resolution": "superseded", "supersededBy": "20260929T150000Z-early-closer", "reason": "Replaced", "closedBy": "20260929T150000Z-early-closer"},
            ],
        )
        self.assertEqual(dev_run.pending_plans(self.target, "20260929T110000Z-partial"), [])
        self.assertEqual([item["runId"] for item in dev_run.plan_states(self.target, "20260929T110000Z-partial")[1]], ["20260929T110000Z-partial"])

    def test_closures_that_validation_rejects_leave_the_plan_pending(self):
        self.plan("20260929T100000Z-continued")
        self.plan("20260929T110000Z-own")
        self.plan("20260929T120000Z-unresolved")
        continued, own, unresolved = (f"plans/{run_id}/implementation-plan.md" for run_id in ("20260929T100000Z-continued", "20260929T110000Z-own", "20260929T120000Z-unresolved"))
        self.run_record("20260929T110000Z-own", "partial", closesPlans=[{"planPath": own, "resolution": "abandoned", "reason": "Own plan"}])
        self.run_record(
            "20260929T130000Z-follow-up",
            "partial",
            "20260929T100000Z-continued",
            closesPlans=["text", {"planPath": continued, "resolution": "abandoned", "reason": "Continued plan"}, {"planPath": unresolved, "resolution": "done", "reason": "Unknown"}],
        )
        self.run_record("20260929T140000Z-not-a-list", "partial", closesPlans={"planPath": unresolved})
        self.assertEqual(
            [item["runId"] for item in dev_run.pending_plans(self.target)],
            ["20260929T100000Z-continued", "20260929T110000Z-own", "20260929T120000Z-unresolved"],
        )
        self.assertEqual(dev_run.plan_states(self.target)[1], [])

    def test_a_malformed_plan_path_does_not_stop_the_reader(self):
        self.plan("20260929T100000Z-dropped")
        closure = {"planPath": "plans/20260929T100000Z-dropped/implementation-plan.md", "resolution": "abandoned", "reason": "Dropped"}
        record = valid_record(runId="20260929T110000Z-closer", repositoryStatus="partial", planPath=["not", "a", "path"], closesPlans=[closure])
        (self.target / "runs" / "20260929T110000Z-closer.json").write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual([item["closedBy"] for item in dev_run.plan_states(self.target)[1]], ["20260929T110000Z-closer"])


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        (self.root / "templates" / "development").mkdir(parents=True)
        for name in ("implementation-plan.md", "compact-receipt.md", "delivery-plan.md"):
            shutil.copy(ROOT / "templates" / "development" / name, self.root / "templates" / "development")

    def tearDown(self):
        self.temporary.cleanup()

    def test_new_prints_paths_and_writes_the_plan_once(self):
        arguments = ("new", "--repository", "owner/repo", "--branch", "main", "--slug", "fix-grid", "--write-plan")
        completed = run_cli(*arguments, "--repository-root", str(self.root))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertRegex(report["runId"], r"^\d{8}T\d{6}Z-fix-grid$")
        self.assertEqual(report["targetDirectory"], "logs/Development/owner__repo/branches/main")
        plan = (self.root / report["planPath"]).read_text(encoding="utf-8")
        self.assertIn(f"- Run ID: `{report['runId']}`", plan)
        created = re.search(r"- Created at: `([^`]+)`", plan).group(1)
        self.assertEqual(datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ").strftime("%Y%m%dT%H%M%SZ"), report["runId"][:16])
        (self.root / report["planPath"]).write_text("kept\n", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            dev_run.write_plan(self.root, report, "replaced\n")
        self.assertEqual((self.root / report["planPath"]).read_text(encoding="utf-8"), "kept\n")

    def test_new_writes_a_compact_receipt_only_for_agent_context(self):
        arguments = ("new", "--branch", "main", "--slug", "fix-wording", "--compact", "--repository-root", str(self.root))
        completed = run_cli(*arguments, "--repository", "wbl-org/agent-context", "--write-plan")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        text = (self.root / report["planPath"]).read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Compact receipt:"))
        self.assertIn(f"- Run ID: `{report['runId']}`", text)
        self.assertEqual(run_cli(*arguments, "--repository", "wbl-org/agent-context").returncode, 2)
        self.assertEqual(run_cli(*arguments, "--repository", "owner/repo", "--write-plan").returncode, 2)

    def test_new_writes_the_delivery_plan_next_to_the_implementation_plan(self):
        arguments = ("new", "--repository", "owner/repo", "--jira-key", "PROJ-4", "--slug", "deliver")
        completed = run_cli(*arguments, "--write-plan", "--write-delivery-plan", "--repository-root", str(self.root))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertEqual((report["planWritten"], report["deliveryPlanWritten"]), (True, True))
        delivery = self.root / report["deliveryPlanPath"]
        self.assertEqual(delivery.parent, (self.root / report["planPath"]).parent)
        text = delivery.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Delivery plan:"))
        for line in (f"- Run ID: `{report['runId']}`", "- Repository: `owner/repo`"):
            self.assertIn(line, text)
        (self.root / "templates" / "development" / "delivery-plan.md").write_text("# Drifted\n", encoding="utf-8")
        completed = run_cli(*arguments, "--write-plan", "--write-delivery-plan", "--repository-root", str(self.root))
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(len(list((self.root / "logs").rglob("*-plan.md"))), 2)

    def test_new_rejects_missing_target(self):
        completed = run_cli("new", "--repository", "owner/repo", "--slug", "fix-grid")
        self.assertEqual(completed.returncode, 2)

    def test_validate_and_pending(self):
        target = self.root / TARGET
        (target / "plans" / RUN_ID).mkdir(parents=True)
        (target / "plans" / RUN_ID / "implementation-plan.md").write_text("# Plan\n", encoding="utf-8")
        (target / "runs").mkdir()
        record = target / "runs" / f"{RUN_ID}.json"
        record.write_text(json.dumps(valid_record(repositoryStatus="partial")), encoding="utf-8")
        completed = run_cli("validate", str(record), "--repository-root", str(ROOT))
        self.assertEqual(completed.returncode, 0, completed.stdout)
        completed = run_cli("validate", f"runs/{RUN_ID}.json", "--repository-root", str(ROOT), cwd=target)
        self.assertEqual(completed.returncode, 0, completed.stdout)
        record.write_text(json.dumps(valid_record(schemaVersion=2)), encoding="utf-8")
        completed = run_cli("validate", str(record), "--repository-root", str(ROOT))
        self.assertEqual(completed.returncode, 1)
        completed = run_cli("validate", str(record), "--repository-root", str(self.root))
        self.assertEqual(completed.returncode, 2)
        record.write_text(json.dumps(valid_record(repositoryStatus="blocked")), encoding="utf-8")
        completed = run_cli("pending", str(target), "--repository-root", str(self.root))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertEqual((report["pending"][0]["status"], report["closed"]), ("blocked", []))
        closer = "20260930T000000Z-closer"
        closure = {"planPath": f"plans/{RUN_ID}/implementation-plan.md", "resolution": "abandoned", "reason": "Dropped"}
        record = valid_record(runId=closer, completedAt="2026-09-30T00:10:00Z", planPath=f"plans/{closer}/implementation-plan.md", closesPlans=[closure])
        (target / "runs" / f"{closer}.json").write_text(json.dumps(record), encoding="utf-8")
        completed = run_cli("pending", str(target), "--repository-root", str(self.root))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertEqual((report["pending"], [(item["runId"], item["closedBy"]) for item in report["closed"]]), ([], [(RUN_ID, closer)]))
        self.assertEqual(run_cli("pending", str(target / "missing"), "--repository-root", str(self.root)).returncode, 2)

    def test_pending_finds_a_checkout_under_a_folder_named_logs(self):
        import evidence_store

        checkout = (self.root / "logs" / "work" / "agent-context").resolve()
        target = checkout / "logs" / "Development" / "owner__repo" / "branches" / "main"
        target.mkdir(parents=True)
        roots = []

        def no_store(root):
            roots.append(Path(root))
            return None

        with mock.patch.object(evidence_store, "configured_store", side_effect=no_store), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(dev_run.main(["pending", str(target)]), 0)
        self.assertEqual(roots, [dev_run.CHECKOUT.resolve(), checkout])
        other = (self.root / "logs" / "QA" / "x" / "logs" / "y").resolve()
        other.mkdir(parents=True)
        roots.clear()
        with mock.patch.object(evidence_store, "configured_store", side_effect=no_store), \
                contextlib.redirect_stdout(io.StringIO()):
            dev_run.main(["pending", str(other)])
        self.assertEqual(roots, [dev_run.CHECKOUT.resolve(), other.parent.parent])


class FakeStore:
    def __init__(self, base: Path):
        self.base = base
        self.published: list[tuple] = []
        self.synced: list[str] = []
        self.remote: dict[str, str] = {}

    def entries(self, head: str, scope: str) -> dict[str, tuple[str, str]]:
        return {}

    def sync(self, target: str) -> dict:
        self.synced.append(target)
        root = self.base / "resynced"
        root.mkdir()
        (root / "receipt.json").write_text(json.dumps({"target": target, "head": "f" * 40}), encoding="utf-8")
        for logical, text in self.remote.items():
            published = root.joinpath(*logical.split("/"))
            published.parent.mkdir(parents=True, exist_ok=True)
            published.write_text(text, encoding="utf-8")
        return {"receipt": str(root / "receipt.json"), "root": str(root)}

    def publish(self, receipt: Path, paths: list[str], message: str, *, run_id: str) -> dict:
        self.published.append((Path(receipt), paths, message, run_id))
        return {"status": "published", "commit": "e" * 40}


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name).resolve()
        self.snapshot = self.base / "snapshot"
        self.target = TARGET.as_posix()
        self.plan = self.snapshot / TARGET / "plans" / RUN_ID / "implementation-plan.md"
        self.plan.parent.mkdir(parents=True)
        self.plan.write_text("plan\n", encoding="utf-8")
        self.record = self.snapshot / TARGET / "runs" / f"{RUN_ID}.json"
        self.record.parent.mkdir(parents=True)
        self.write_receipt(f"{self.target}/plans/{RUN_ID}")
        self.store = FakeStore(self.base)
        self.store.remote[f"{self.target}/plans/{RUN_ID}/implementation-plan.md"] = "plan\n"
        patcher = mock.patch("evidence_store.configured_store", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        no_target_checkout = mock.patch.object(dev_run, "target_checkout", return_value=None)
        no_target_checkout.start()
        self.addCleanup(no_target_checkout.stop)
        self.addCleanup(self.temporary.cleanup)

    def write_receipt(self, target: str) -> None:
        (self.snapshot / "receipt.json").write_text(json.dumps({"target": target, "head": "f" * 40}), encoding="utf-8")

    def publish(self, *arguments: str) -> tuple[int, dict]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = dev_run.main(["publish", *arguments, "--repository-root", str(ROOT)])
        return status, json.loads(output.getvalue())

    def test_a_plan_inside_the_receipt_target_publishes_from_its_snapshot(self):
        status, report = self.publish(str(self.plan))
        self.assertEqual(status, 0)
        self.assertEqual(report["publication"]["status"], "published")
        logical = f"{self.target}/plans/{RUN_ID}/implementation-plan.md"
        self.assertEqual(self.store.published, [(self.snapshot / "receipt.json", [logical], dev_run.PUBLISH_MESSAGE, RUN_ID)])
        self.assertEqual(self.store.synced, [])

    def test_a_run_record_outside_the_receipt_target_moves_to_a_new_snapshot(self):
        self.record.write_text(json.dumps(valid_record()), encoding="utf-8")
        status, report = self.publish(str(self.record), "--no-handoff", "--message", "docs(logs): close the run")
        self.assertEqual(status, 0, report)
        self.assertEqual(self.store.synced, [self.target])
        receipt, paths, message, run_id = self.store.published[0]
        self.assertEqual((paths, message, run_id), ([f"{self.target}/runs/{RUN_ID}.json"], "docs(logs): close the run", RUN_ID))
        self.assertEqual(receipt.parent.joinpath(*paths[0].split("/")).read_bytes(), self.record.read_bytes())

    def test_a_record_closing_an_earlier_published_plan_is_checked_in_the_target_snapshot(self):
        earlier = "plans/20260901T000000Z-earlier/implementation-plan.md"
        self.store.remote[f"{self.target}/{earlier}"] = "plan\n"
        closure = {"planPath": earlier, "resolution": "completed", "reason": "Commit 1f73f6c3 landed it"}
        self.record.write_text(json.dumps(valid_record(closesPlans=[closure])), encoding="utf-8")
        status, report = self.publish(str(self.record), "--no-handoff")
        self.assertEqual(status, 0, report)
        self.assertEqual(self.store.synced, [self.target])
        self.assertEqual(self.store.published[0][1], [f"{self.target}/runs/{RUN_ID}.json"])

    def test_a_moved_record_closing_a_superseded_plan_is_checked_in_the_target_snapshot(self):
        earlier = "plans/20260901T000000Z-earlier/implementation-plan.md"
        self.store.remote[f"{self.target}/{earlier}"] = "plan\n"
        self.store.remote[f"{self.target}/runs/20260915T000000Z-replacement.json"] = "{}\n"
        closure = {"planPath": earlier, "resolution": "superseded", "supersededBy": "20260915T000000Z-replacement", "reason": "Replaced"}
        self.record.write_text(json.dumps(valid_record(closesPlans=[closure])), encoding="utf-8")
        status, report = self.publish(str(self.record), "--no-handoff")
        self.assertEqual(status, 0, report)
        self.assertEqual(self.store.synced, [self.target])
        self.assertEqual(self.store.published[0][1], [f"{self.target}/runs/{RUN_ID}.json"])

    def test_the_checks_of_a_moved_record_name_the_file_given(self):
        earlier = "plans/20260901T000000Z-earlier/implementation-plan.md"
        self.store.remote[f"{self.target}/{earlier}"] = "plan\n"
        closure = {"planPath": earlier, "resolution": "superseded", "supersededBy": "20260915T000000Z-unknown", "reason": "Replaced"}
        self.record.write_text(json.dumps(valid_record(closesPlans=[closure])), encoding="utf-8")
        status, report = self.publish(str(self.record), "--no-handoff")
        self.assertEqual(status, 1, report)
        self.assertEqual(self.store.synced, [self.target])
        self.assertEqual(report["checks"][0]["path"], self.record.as_posix())
        self.assertIn("closesPlans[0].supersededBy names no run record of this target: 20260915T000000Z-unknown", report["checks"][0]["errors"])
        self.assertEqual(self.store.published, [])

    def test_files_of_two_snapshots_are_refused_with_both_named(self):
        other_snapshot = self.base / "other-snapshot"
        other = other_snapshot / TARGET / "plans" / RUN_ID / "review-plan.md"
        other.parent.mkdir(parents=True)
        other.write_text("plan\n", encoding="utf-8")
        (other_snapshot / "receipt.json").write_text(json.dumps({"target": self.target}), encoding="utf-8")
        error = io.StringIO()
        with contextlib.redirect_stderr(error):
            self.assertEqual(dev_run.main(["publish", str(self.plan), str(other)]), 2)
        self.assertIn(f"files outside one evidence snapshot: {other} is not in {self.snapshot}", error.getvalue())
        self.assertEqual(self.store.published, [])

    def test_an_invalid_record_publishes_nothing(self):
        self.record.write_text(json.dumps(valid_record(runId="other")), encoding="utf-8")
        status, report = self.publish(str(self.record), "--no-handoff")
        self.assertEqual(status, 1)
        self.assertEqual(report["publication"], {"status": "not-attempted"})
        self.assertEqual(self.store.published, [])
        self.assertEqual(self.store.synced, [self.target])

    def test_a_record_missing_a_pipeline_gate_publishes_nothing(self):
        self.record.write_text(json.dumps(valid_record(validation=["python -m unittest: OK"])), encoding="utf-8")
        status, report = self.publish(str(self.record), "--no-handoff")
        self.assertEqual(status, 1)
        self.assertEqual(report["publication"], {"status": "not-attempted"})
        errors = report["checks"][0]["errors"]
        self.assertEqual([error.split(" has")[0] for error in errors], ["pipeline gate regression", "pipeline gate review"])
        self.assertEqual(self.store.published, [])

    def test_a_waived_pipeline_gate_publishes(self):
        record = valid_record(
            validation=["regression-finder: REGRESSION: NONE", "python -m unittest: OK"],
            limitations=["pipeline gate review waived: reviewed by a person in the pull request"],
        )
        self.record.write_text(json.dumps(record), encoding="utf-8")
        status, report = self.publish(str(self.record), "--no-handoff")
        self.assertEqual(status, 0, report)

    def test_a_run_record_without_base_or_no_handoff_is_refused(self):
        self.record.write_text(json.dumps(valid_record()), encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            status = dev_run.main(["publish", str(self.record), "--repository-root", str(ROOT)])
            conflict = dev_run.main(["publish", str(self.record), "--base", "abc123", "--no-handoff"])
        self.assertEqual((status, conflict), (2, 2))
        self.assertIn("needs --base", stderr.getvalue())
        self.assertEqual(self.store.published, [])
        self.assertEqual(self.store.synced, [])

    def test_a_failed_handoff_check_publishes_nothing(self):
        self.record.write_text(json.dumps(valid_record()), encoding="utf-8")
        failed = subprocess.CompletedProcess([], 1, stdout="not handed off", stderr="")
        with mock.patch.object(dev_run, "run_bounded", return_value=failed) as run:
            status, report = self.publish(str(self.record), "--base", "abc123")
        self.assertEqual(status, 1)
        self.assertIn("--base", run.call_args.args[0])
        self.assertIn("resynced", run.call_args.args[0][2])
        self.assertIn("not handed off", report["checks"][0]["errors"][0])
        self.assertEqual(self.store.published, [])

    def test_the_handoff_check_gets_its_own_timeout_for_a_whole_validation(self):
        self.record.write_text(json.dumps(valid_record()), encoding="utf-8")
        passed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with mock.patch.object(dev_run, "run_bounded", return_value=passed) as run:
            status, report = self.publish(str(self.record), "--base", "abc123")
        self.assertEqual(status, 0, report)
        self.assertEqual(run.call_args.kwargs["timeout"], 600)

    def test_handoff_timeout_sets_the_handoff_check_timeout(self):
        self.record.write_text(json.dumps(valid_record()), encoding="utf-8")
        passed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with mock.patch.object(dev_run, "run_bounded", return_value=passed) as run:
            status, report = self.publish(str(self.record), "--base", "abc123", "--handoff-timeout", "900")
        self.assertEqual(status, 0, report)
        self.assertEqual(run.call_args.kwargs["timeout"], 900.0)

    def test_a_handoff_timeout_that_is_not_positive_is_refused(self):
        self.record.write_text(json.dumps(valid_record()), encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit) as refused:
            dev_run.main(["publish", str(self.record), "--base", "abc123", "--handoff-timeout", "0"])
        self.assertEqual(refused.exception.code, 2)
        self.assertIn("--handoff-timeout", stderr.getvalue())
        self.assertEqual(self.store.published, [])

    def test_the_handoff_check_receives_the_scope_options(self):
        self.record.write_text(json.dumps(valid_record()), encoding="utf-8")
        passed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with mock.patch.object(dev_run, "run_bounded", return_value=passed) as run:
            status, report = self.publish(
                str(self.record), "--base", "abc123", "--allow-unrelated", "--include", "a.md", "--include", "b.md"
            )
        self.assertEqual(status, 0, report)
        command = run.call_args.args[0]
        self.assertEqual(command[-5:], ["--include", "a.md", "--include", "b.md", "--allow-unrelated"])

    def test_the_handoff_check_receives_the_target_root(self):
        self.record.write_text(json.dumps(valid_record()), encoding="utf-8")
        passed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        app = self.base / "app"
        with mock.patch.object(dev_run, "target_checkout", return_value=app) as resolve, mock.patch.object(dev_run, "run_bounded", return_value=passed) as run:
            status, report = self.publish(str(self.record), "--base", "abc123", "--target-root", str(app))
        self.assertEqual(status, 0, report)
        self.assertEqual(resolve.call_args.args[1], str(app))
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--target-root") + 1], str(app))
        self.assertEqual(command[command.index("--repository-root") + 1], str(dev_run.handoff_checkout(str(ROOT))))

    def test_the_handoff_check_accepts_a_target_without_a_remote(self):
        self.record.write_text(json.dumps(valid_record()), encoding="utf-8")
        passed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        app = self.base / "app"
        with mock.patch.object(dev_run, "target_checkout", return_value=app), mock.patch.object(dev_run, "run_bounded", return_value=passed) as run:
            status, report = self.publish(str(self.record), "--base", "abc123", "--target-root", str(app), "--target-without-remote")
        self.assertEqual(status, 0, report)
        self.assertIn("--target-without-remote", run.call_args.args[0])

    def test_a_target_without_remote_needs_its_target_root(self):
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            status = dev_run.main(["publish", str(self.record), "--base", "abc123", "--target-without-remote"])
        self.assertEqual(status, 2)
        self.assertIn("--target-without-remote needs --target-root", stderr.getvalue())
        self.assertEqual(self.store.published, [])

    def test_a_target_root_needs_a_base(self):
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            status = dev_run.main(["publish", str(self.record), "--no-handoff", "--target-root", str(self.base)])
        self.assertEqual(status, 2)
        self.assertIn("--target-root needs --base", stderr.getvalue())
        self.assertEqual(self.store.published, [])

    def test_an_application_run_without_its_checkout_is_refused_with_the_way_out(self):
        self.record.write_text(json.dumps(valid_record()), encoding="utf-8")
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        with (
            mock.patch.object(dev_run, "target_checkout", REAL_TARGET_CHECKOUT),
            mock.patch.object(dev_run, "run_bounded") as run,
            contextlib.chdir(elsewhere),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status = dev_run.main(["publish", str(self.record), "--base", "abc123", "--repository-root", str(ROOT)])
        self.assertEqual(status, 2)
        message = stderr.getvalue()
        self.assertIn("owner/repo", message)
        self.assertIn("--target-root", message)
        self.assertIn("--no-handoff", message)
        self.assertFalse(any("validate_local_handoff.py" in " ".join(call.args[0]) for call in run.call_args_list))
        self.assertEqual(self.store.published, [])

    def test_an_application_run_publishes_unchecked_with_no_handoff(self):
        self.record.write_text(json.dumps(valid_record()), encoding="utf-8")
        with mock.patch.object(dev_run, "target_checkout", REAL_TARGET_CHECKOUT), mock.patch.object(dev_run, "run_bounded") as run:
            status, report = self.publish(str(self.record), "--no-handoff")
        self.assertEqual(status, 0, report)
        self.assertFalse(any("validate_local_handoff.py" in " ".join(call.args[0]) for call in run.call_args_list))

    def test_files_of_two_runs_or_outside_a_snapshot_are_refused(self):
        other = self.snapshot / TARGET / "plans" / "20260929T194329Z-other" / "review-plan.md"
        other.parent.mkdir(parents=True)
        other.write_text("plan\n", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(dev_run.main(["publish", str(self.plan), str(other)]), 2)
            self.assertEqual(dev_run.main(["publish", str(self.base / "elsewhere.md")]), 2)
        self.assertEqual(self.store.published, [])

    def test_without_a_repository_root_the_handoff_checks_the_resolved_checkout(self):
        self.record.write_text(json.dumps(valid_record()), encoding="utf-8")
        passed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        worktree = self.base / "worktree"
        with (
            mock.patch.object(dev_run, "handoff_checkout", return_value=worktree) as resolve,
            mock.patch.object(dev_run, "run_bounded", return_value=passed) as run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            status = dev_run.main(["publish", str(self.record), "--base", "abc123"])
        self.assertEqual(status, 0)
        resolve.assert_called_once_with(None)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--repository-root") + 1], str(worktree))
        self.assertEqual(command[command.index("--evidence-root") + 1], str(dev_run.CHECKOUT))


REAL_TARGET_CHECKOUT = dev_run.target_checkout


def git(directory: Path, *arguments: str) -> None:
    subprocess.run(["git", "-C", str(directory), *arguments], capture_output=True, check=True)


class HandoffCheckoutTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.main = self.base / "main"
        self.main.mkdir()
        git(self.main, "init", "--quiet")
        git(self.main, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "--quiet", "--allow-empty", "-m", "init")
        self.worktree = self.base / "task"
        git(self.main, "worktree", "add", "--quiet", "--detach", str(self.worktree))
        patcher = mock.patch.object(dev_run, "CHECKOUT", self.main)
        patcher.start()
        self.addCleanup(patcher.stop)

    def resolve_from(self, directory: Path, repository_root: str | None = None) -> Path:
        with contextlib.chdir(directory):
            return dev_run.handoff_checkout(repository_root)

    def test_a_worktree_of_the_checkout_as_working_directory_is_checked(self):
        self.assertTrue(self.resolve_from(self.worktree).samefile(self.worktree))
        self.assertTrue(self.resolve_from(self.worktree / ".").samefile(self.worktree))

    def test_a_directory_outside_the_repository_falls_back_to_the_script_checkout(self):
        other = self.base / "other"
        other.mkdir()
        git(other, "init", "--quiet")
        self.assertEqual(self.resolve_from(other), self.main)
        self.assertEqual(self.resolve_from(self.base), self.main)

    def test_an_explicit_repository_root_wins(self):
        self.assertEqual(self.resolve_from(self.worktree, str(self.base / "chosen")), self.base / "chosen")


class TargetCheckoutTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.app = self.base / "app"
        self.app.mkdir()
        git(self.app, "init", "--quiet")
        git(self.app, "remote", "add", "origin", "git@github.com:Owner/App.git")
        self.record = self.base / "runs" / "run.json"
        self.record.parent.mkdir()

    def resolve(self, repository: str, directory: Path, explicit: str | None = None) -> Path | None:
        self.record.write_text(json.dumps({"target": {"repository": repository}}), encoding="utf-8")
        with contextlib.chdir(directory):
            return REAL_TARGET_CHECKOUT([self.record], explicit)

    def test_an_agent_context_run_needs_no_target_checkout(self):
        self.assertIsNone(self.resolve("wbl-org/agent-context", self.app))
        self.assertIsNone(self.resolve("WBLD4A/agent-context", self.base))

    def test_an_application_run_uses_the_working_checkout_that_names_its_repository(self):
        self.assertTrue(self.resolve("owner/app", self.app).samefile(self.app))
        (self.app / "src").mkdir()
        self.assertTrue(self.resolve("owner/app", self.app / "src").samefile(self.app))

    def test_an_explicit_target_root_wins(self):
        self.assertEqual(self.resolve("owner/app", self.base, str(self.base / "chosen")), self.base / "chosen")

    def test_a_working_checkout_of_another_repository_is_refused(self):
        for directory in (self.base, self.app):
            with self.subTest(directory=directory.name):
                with self.assertRaisesRegex(ValueError, "owner/other.*--target-root.*--no-handoff"):
                    self.resolve("owner/other", directory)

    def test_a_record_that_cannot_be_read_names_no_target_checkout(self):
        self.record.write_text("not json", encoding="utf-8")
        self.assertIsNone(REAL_TARGET_CHECKOUT([self.record], None))


class CheckoutDefaultTests(unittest.TestCase):
    def test_lifecycle_scripts_find_their_checkout_from_any_directory(self):
        with tempfile.TemporaryDirectory() as elsewhere:
            for name, arguments in (
                ("dev_run.py", ("validate", "absent.json")),
                ("development_followups.py", ("--status", "open", "--logs-root", str(Path(elsewhere) / "absent"))),
            ):
                completed = subprocess.run(
                    [sys.executable, str(ROOT / "scripts" / name), *arguments],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    cwd=elsewhere,
                    check=False,
                )
                self.assertNotIn("instruction-index", completed.stderr + completed.stdout, name)
                self.assertNotIn("Traceback", completed.stderr, name)


def sample_metrics(**changes: object) -> dict:
    metrics = {
        "source": {"kind": "claude-transcript", "transcriptSession": "s"},
        "tokens": {"total": 10, "weighted": 12, "bySkill": {"bug-fixer": 10}},
        "humanMessages": 2,
        "interrupts": 0,
        "reviews": {"verdicts": 2, "revise": 1},
        "gateRefusals": 0,
        "minutesFirstCommitToPush": 4.5,
        "requiredActions": {"blocking": [], "nonBlocking": ["Rerun setup"]},
    }
    metrics.update(changes)
    return metrics


class MetricsTests(unittest.TestCase):
    SESSION = "11111111-2222-3333-4444-555555555555"

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        base = Path(self.temporary.name)
        self.target = base / TARGET
        (self.target / "plans" / RUN_ID).mkdir(parents=True)
        (self.target / "plans" / RUN_ID / "implementation-plan.md").write_text("# Plan\n", encoding="utf-8")
        (self.target / "runs").mkdir()
        self.record = self.target / "runs" / f"{RUN_ID}.json"
        self.record.write_text(json.dumps(valid_record(), indent=2) + "\n", encoding="utf-8")
        self.projects = base / "projects"
        (self.projects / "C--work").mkdir(parents=True)
        self.index = dev_run.load_index(ROOT)

    def tearDown(self):
        self.temporary.cleanup()

    def test_metrics_are_optional_and_checked_when_present(self):
        path = self.target / "runs" / f"{RUN_ID}.json"
        self.assertEqual(dev_run.record_errors(valid_record(metrics=sample_metrics()), path, self.index), [])
        self.assertEqual(dev_run.record_errors(valid_record(metrics=None), path, self.index), [])
        with_counts = sample_metrics(recoveries=1, defectsAfterReview=0)
        self.assertEqual(dev_run.record_errors(valid_record(metrics=with_counts), path, self.index), [])
        for metrics, error in (
            (sample_metrics(recoveries=-1), "metrics.recoveries must be a non-negative integer when present"),
            (sample_metrics(defectsAfterReview=None), "metrics.defectsAfterReview must be a non-negative integer when present"),
            ("x", "metrics must be null or an object"),
            (sample_metrics(source={}), "metrics.source.kind must be a non-empty string"),
            (sample_metrics(tokens={"total": -1, "weighted": 0, "bySkill": {}}), "metrics.tokens must hold non-negative integers total and weighted"),
            (sample_metrics(tokens={"total": 1, "weighted": 1, "bySkill": {"x": "1"}}), "metrics.tokens.bySkill must map skill names to non-negative integers"),
            (sample_metrics(humanMessages=True), "metrics.humanMessages must be a non-negative integer"),
            (sample_metrics(reviews={"verdicts": 1, "revise": 2}), "metrics.reviews.revise cannot exceed metrics.reviews.verdicts"),
            (sample_metrics(minutesFirstCommitToPush=-1), "metrics.minutesFirstCommitToPush must be null or a non-negative number"),
            (sample_metrics(requiredActions={"blocking": [""], "nonBlocking": []}), "metrics.requiredActions must hold blocking and nonBlocking lists of non-empty strings"),
        ):
            with self.subTest(error=error):
                self.assertIn(error, dev_run.record_errors(valid_record(metrics=metrics), path, self.index))

    def test_command_writes_a_valid_block(self):
        events = [
            {"type": "user", "timestamp": "2026-09-29T19:50:00Z", "message": {"role": "user", "content": "go"}},
            {
                "type": "assistant",
                "timestamp": "2026-09-29T19:51:00Z",
                "requestId": "r",
                "message": {"id": "m", "model": "claude-test", "content": [], "usage": {"input_tokens": 3, "output_tokens": 2}},
            },
        ]
        (self.projects / "C--work" / f"{self.SESSION}.jsonl").write_text("\n".join(map(json.dumps, events)) + "\n", encoding="utf-8")
        completed = run_cli(
            "metrics", str(self.record), "--session-id", self.SESSION, "--projects-root", str(self.projects), "--non-blocking", "Rerun setup"
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        metrics = json.loads(self.record.read_text(encoding="utf-8"))["metrics"]
        self.assertEqual((metrics["humanMessages"], metrics["tokens"]["total"]), (1, 5))
        self.assertEqual(metrics["requiredActions"], {"blocking": [], "nonBlocking": ["Rerun setup"]})
        self.assertEqual(run_cli("validate", str(self.record)).returncode, 0)

    def test_missing_transcript_leaves_the_record_unchanged(self):
        before = self.record.read_text(encoding="utf-8")
        completed = run_cli("metrics", str(self.record), "--session-id", "absent", "--projects-root", str(self.projects))
        self.assertEqual(completed.returncode, 2)
        self.assertIn("no transcript of session absent", completed.stderr)
        self.assertEqual(self.record.read_text(encoding="utf-8"), before)
        completed = run_cli("metrics", str(self.record), "--session-id", "../*", "--projects-root", str(self.projects))
        self.assertEqual(completed.returncode, 2)
        self.assertIn("invalid session id", completed.stderr)
        self.assertEqual(self.record.read_text(encoding="utf-8"), before)

    def write_transcript(self) -> None:
        events = [
            {"type": "user", "timestamp": "2026-09-29T19:50:00Z", "message": {"role": "user", "content": "go"}},
            {"type": "user", "timestamp": "2026-09-29T19:52:00Z", "message": {"role": "user", "content": "again"}},
        ]
        (self.projects / "C--work" / f"{self.SESSION}.jsonl").write_text("\n".join(map(json.dumps, events)) + "\n", encoding="utf-8")

    def test_a_correction_leaves_the_published_record_unchanged(self):
        self.record.write_text(json.dumps(valid_record(metrics=sample_metrics()), indent=2) + "\n", encoding="utf-8")
        before = self.record.read_text(encoding="utf-8")
        self.write_transcript()
        completed = run_cli(
            "metrics", str(self.record), "--session-id", self.SESSION, "--projects-root", str(self.projects), "--correction", "count subagent verdicts"
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(self.record.read_text(encoding="utf-8"), before)
        written = Path(json.loads(completed.stdout)["correction"])
        self.assertEqual((written.parent.name, written.parent.parent), (RUN_ID, self.target / "metrics"))
        correction = json.loads(written.read_text(encoding="utf-8"))
        self.assertEqual((correction["runId"], correction["reason"], correction["metrics"]["humanMessages"]), (RUN_ID, "count subagent verdicts", 2))
        self.assertEqual(correction["metrics"]["requiredActions"], sample_metrics()["requiredActions"])
        self.assertEqual(dev_run.check_fields([written], ROOT), [{"path": written.as_posix(), "valid": True, "errors": []}])
        self.assertEqual((dev_run.run_id_of(PurePosixPath(TARGET.as_posix(), "metrics", RUN_ID, written.name)), dev_run.target_of(PurePosixPath(TARGET.as_posix(), "metrics", RUN_ID, written.name))), (RUN_ID, PurePosixPath(TARGET.as_posix())))

    def test_a_correction_can_state_no_required_action(self):
        mistaken = sample_metrics(requiredActions={"blocking": ["0"], "nonBlocking": ["0"]})
        self.record.write_text(json.dumps(valid_record(metrics=mistaken), indent=2) + "\n", encoding="utf-8")
        self.assertEqual(dev_run.record_errors(valid_record(metrics=mistaken), self.record, self.index), [])
        before = self.record.read_text(encoding="utf-8")
        self.write_transcript()
        completed = run_cli(
            "metrics", str(self.record), "--session-id", self.SESSION, "--projects-root", str(self.projects),
            "--correction", "no required action", "--no-required-actions",
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(self.record.read_text(encoding="utf-8"), before)
        correction = json.loads(Path(json.loads(completed.stdout)["correction"]).read_text(encoding="utf-8"))
        self.assertEqual(correction["metrics"]["requiredActions"], {"blocking": [], "nonBlocking": []})

    def test_the_measure_can_state_no_required_action(self):
        self.write_transcript()
        completed = run_cli(
            "metrics", str(self.record), "--session-id", self.SESSION, "--projects-root", str(self.projects), "--no-required-actions"
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        metrics = json.loads(self.record.read_text(encoding="utf-8"))["metrics"]
        self.assertEqual(metrics["requiredActions"], {"blocking": [], "nonBlocking": []})

    def test_digit_only_or_conflicting_required_actions_are_refused(self):
        self.write_transcript()
        before = self.record.read_text(encoding="utf-8")
        common = ("metrics", str(self.record), "--session-id", self.SESSION, "--projects-root", str(self.projects))
        for extra, error in (
            (("--blocking", "0"), "a required action cannot be only digits: '0'"),
            (("--correction", "fix", "--non-blocking", " 12 "), "a required action cannot be only digits: ' 12 '"),
            (("--no-required-actions", "--blocking", "Rerun setup"), "--no-required-actions excludes --blocking and --non-blocking"),
            (("--correction", "fix", "--no-required-actions", "--non-blocking", "Rerun setup"), "--no-required-actions excludes --blocking and --non-blocking"),
        ):
            with self.subTest(extra=extra):
                completed = run_cli(*common, *extra)
                self.assertEqual(completed.returncode, 2)
                self.assertIn(error, completed.stderr)
                self.assertEqual(self.record.read_text(encoding="utf-8"), before)
                self.assertFalse((self.target / "metrics").exists())

    def test_a_correction_needs_a_reason_and_its_record(self):
        self.write_transcript()
        completed = run_cli("metrics", str(self.record), "--session-id", self.SESSION, "--projects-root", str(self.projects), "--correction", " ")
        self.assertEqual(completed.returncode, 2)
        self.assertIn("needs a non-empty --reason", completed.stderr)
        stray = self.target / "metrics" / RUN_ID / "20260930T000000Z.json"
        correction = {"schemaVersion": 1, "runId": "other-run", "correctedAt": "2026-09-30T00:00:00Z", "reason": "x", "metrics": sample_metrics()}
        self.assertIn("the correction must sit in metrics/other-run/", dev_run.correction_errors(correction, stray))
        correction["runId"] = RUN_ID
        self.assertEqual(dev_run.correction_errors(correction, stray), [])
        self.assertIn("the file name must be the UTC stamp of correctedAt, YYYYMMDDTHHMMSSZ.json", dev_run.correction_errors(correction, stray.with_name("x.json")))
        self.assertIn("metrics must be an object", dev_run.correction_errors({**correction, "metrics": None}, stray))
        self.record.unlink()
        self.assertIn(f"the corrected run record does not exist: runs/{RUN_ID}.json", dev_run.correction_errors(correction, stray))

    def test_a_run_record_of_a_branch_named_metrics_is_not_a_correction(self):
        record = PurePosixPath("logs/Development/o__r/branches/metrics/runs", f"{RUN_ID}.json")
        correction = PurePosixPath("logs/Development/o__r/branches/metrics/metrics", RUN_ID, "20260930T000000Z.json")
        self.assertEqual((dev_run.is_correction(record), dev_run.is_correction(correction)), (False, True))
        self.assertFalse(dev_run.is_correction(PurePosixPath("logs/Development/o__r/branches/x/metrics/not..a.run/20260930T000000Z.json")))
        self.assertEqual((dev_run.run_id_of(record), dev_run.target_of(record)), (RUN_ID, PurePosixPath("logs/Development/o__r/branches/metrics")))
        self.assertEqual((dev_run.run_id_of(correction), dev_run.target_of(correction)), (RUN_ID, PurePosixPath("logs/Development/o__r/branches/metrics")))

    def test_a_plan_of_a_branch_named_plans_is_read_from_its_position(self):
        target = PurePosixPath("logs/Development/o__r/branches/plans")
        plan = target / "plans" / RUN_ID / "implementation-plan.md"
        self.assertEqual((dev_run.run_id_of(plan), dev_run.target_of(plan)), (RUN_ID, target))
        task = PurePosixPath("logs/Development/o__r/tasks/PROJ-4")
        self.assertEqual(dev_run.target_of(task / "plans" / RUN_ID / "plans" / "notes.md"), task)
        with self.assertRaises(ValueError):
            dev_run.run_id_of(target / "notes.md")


if __name__ == "__main__":
    unittest.main()
