from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import agent_context_health as health
from github_api import ApiError, GitHubApi

NOW = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
REFUSED_JOB = {"id": 7, "status": "completed", "conclusion": "failure", "steps": [], "runner_id": 0}
STARTED_JOB = {"id": 8, "status": "completed", "conclusion": "success", "steps": [{"name": "Set up job"}], "runner_id": 12}
BUDGET = {
    "budget": {"maxBundleBytes": 150000, "enforcement": "enforce"},
    "bundleBytes": {"min": 1, "median": 70000, "max": 100000},
    "overBudgetCount": 0,
    "largest": {"combination": "mutation / Task"},
}
TIP = "a" * 40
FULL_PASSED = {
    "schemaVersion": 1,
    "status": "passed",
    "tip": TIP,
    "startedAt": "2026-10-28T11:40:00Z",
    "finishedAt": "2026-10-28T12:00:00Z",
    "failure": None,
    "failed": [],
    "log": "C:/repo/.git/agent-context-checks/full.log",
}
CONTEXT_A = ".agents/repository/a/context.md"
CONTEXTS = {
    "contexts": [
        {"context": CONTEXT_A, "repository": "owner/a", "snapshotDate": "2026-10-13", "snapshotAgeDays": 19},
        {"context": ".agents/repository/b/context.md", "repository": "owner/b", "snapshotDate": "2026-10-20", "snapshotAgeDays": 12},
    ],
    "errors": [{"context": CONTEXT_A, "rule": "blob-stale", "message": "CLAUDE.md is now blob b, not c"}],
    "warnings": [
        {"context": CONTEXT_A, "rule": "cited-path-removed", "message": "AGENTS.md existed at the baseline and is gone"},
        {"context": CONTEXT_A, "rule": "cited-path-removed", "message": "docs existed at the baseline and is gone"},
    ],
    "valid": False,
}


def github(responses: dict[str, object]) -> tuple[GitHubApi, list[str]]:
    calls: list[str] = []

    def runner(arguments: list[str], data: bytes | None) -> bytes:
        endpoint = arguments[3].removeprefix("repos/owner/repo/")
        calls.append(arguments[2])
        if endpoint not in responses:
            raise ApiError(f"{endpoint}: Not Found (HTTP 404)", 404)
        return json.dumps(responses[endpoint]).encode("utf-8")

    return GitHubApi("owner/repo", runner), calls


def actions_responses(jobs_by_run: dict[int, list[dict]], states: dict[str, str] | None = None) -> dict[str, object]:
    states = states or {"Check": "active"}
    responses: dict[str, object] = {
        "actions/workflows?per_page=100": {"workflows": [{"name": name, "path": f".github/workflows/{name}.yml", "state": state} for name, state in states.items()]},
        f"actions/runs?per_page={health.RECENT_RUNS}&exclude_pull_requests=true": {
            "workflow_runs": [{"id": run, "name": "Check", "created_at": "2026-10-29T10:00:00Z", "conclusion": "failure"} for run in jobs_by_run]
        },
        "check-runs/7/annotations": [{"message": "The job was not started because recent account payments have failed"}],
    }
    for run, jobs in jobs_by_run.items():
        responses[f"actions/runs/{run}/jobs"] = {"jobs": jobs}
    return responses


def completed(stdout: str, returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class SkillSyncTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name) / "report.json"

    def tearDown(self):
        self.temporary.cleanup()

    def check(self, **report: object) -> dict:
        self.path.write_text(json.dumps(report), encoding="utf-8")
        return health.check_skill_sync(self.path, NOW)

    def test_missing_report_is_a_warning(self):
        self.assertEqual(health.check_skill_sync(self.path, NOW)["status"], "warn")

    def test_statuses_and_age(self):
        fresh = "2026-10-29T08:00:00Z"
        self.assertEqual(self.check(status="current", head="a" * 40, generatedAtUtc=fresh)["status"], "ok")
        self.assertEqual(self.check(status="updated", generatedAtUtc=fresh)["status"], "ok")
        self.assertEqual(self.check(status="skipped", generatedAtUtc=fresh)["status"], "warn")
        self.assertEqual(self.check(status="current", generatedAtUtc="2026-10-20T08:00:00Z")["status"], "warn")
        blocked = self.check(status="blocked", generatedAtUtc=fresh, errors=["fetch failed"])
        self.assertEqual((blocked["status"], blocked["errors"]), ("error", ["fetch failed"]))

    def test_unreadable_report_is_an_error(self):
        self.path.write_text("{", encoding="utf-8")
        self.assertEqual(health.check_skill_sync(self.path, NOW)["status"], "error")


class ActionsTests(unittest.TestCase):
    def test_jobs_that_never_start_are_an_error_with_the_reason(self):
        api, calls = github(actions_responses({1: [REFUSED_JOB], 2: [REFUSED_JOB]}, {"Check": "active", "Release": "disabled_manually"}))
        result = health.check_actions(api)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["refusedRuns"], 2)
        self.assertIn("recent account payments have failed", result["refusalReason"])
        self.assertEqual([item["name"] for item in result["disabledWorkflows"]], ["Release"])
        self.assertIn("disabled: Release", result["summary"])
        self.assertEqual(set(calls), {"GET"})

    def test_skipped_or_cancelled_jobs_are_not_refused(self):
        for conclusion in ("skipped", "cancelled"):
            with self.subTest(conclusion):
                api, _ = github(actions_responses({1: [REFUSED_JOB | {"conclusion": conclusion}]}, {"Check": "active"}))
                result = health.check_actions(api)
                self.assertEqual(result["refusedRuns"], 0)
                self.assertTrue(result["recentRuns"][0]["jobsStarted"])

    def test_started_jobs_with_a_disabled_workflow_are_a_warning(self):
        api, _ = github(actions_responses({1: [STARTED_JOB]}, {"Check": "active", "Release": "disabled_manually"}))
        result = health.check_actions(api)
        self.assertEqual(result["status"], "warn")
        self.assertTrue(result["recentRuns"][0]["jobsStarted"])

    def test_some_refused_runs_are_a_warning_and_all_started_is_ok(self):
        api, _ = github(actions_responses({1: [STARTED_JOB], 2: [REFUSED_JOB], 3: []}))
        self.assertEqual(health.check_actions(api)["status"], "warn")
        api, _ = github(actions_responses({1: [STARTED_JOB], 3: []}))
        self.assertEqual(health.check_actions(api)["status"], "ok")


class ReleaseTests(unittest.TestCase):
    def test_gap_between_main_and_the_latest_release(self):
        latest = {"tag_name": "v1.2.3", "published_at": "2026-10-19T15:00:00Z"}
        api, _ = github({"releases/latest": latest, "compare/v1.2.3...main": {"ahead_by": 12, "behind_by": 0}})
        result = health.check_release(api)
        self.assertEqual((result["status"], result["aheadBy"]), ("warn", 12))
        self.assertIn("12 commits ahead of release v1.2.3", result["summary"])
        api, _ = github({"releases/latest": latest, "compare/v1.2.3...main": {"ahead_by": 0, "behind_by": 0}})
        self.assertEqual(health.check_release(api)["status"], "ok")

    def test_no_release(self):
        api, _ = github({})
        self.assertEqual(health.check_release(api)["status"], "warn")


class BudgetTests(unittest.TestCase):
    def test_largest_bundle_against_the_ceiling(self):
        result = health.check_budget(lambda argv, timeout: completed(json.dumps(BUDGET)), ROOT)
        self.assertEqual((result["status"], result["headroomBytes"]), ("ok", 50000))
        near = {**BUDGET, "bundleBytes": {"median": 1, "max": 140000}}
        self.assertEqual(health.check_budget(lambda argv, timeout: completed(json.dumps(near)), ROOT)["status"], "warn")
        over = {**BUDGET, "overBudgetCount": 3}
        self.assertEqual(health.check_budget(lambda argv, timeout: completed(json.dumps(over)), ROOT)["status"], "error")

    def test_failed_measurement_is_unknown(self):
        result = health.check_budget(lambda argv, timeout: completed("", 2, "index missing"), ROOT)
        self.assertEqual((result["status"], result["problems"]), ("unknown", ["index missing"]))


class GateTests(unittest.TestCase):
    def processes(self, rows: list[dict]):
        return mock.patch.object(health, "list_processes", return_value=rows)

    def test_running_gate_scripts_are_listed_except_this_process(self):
        rows = [
            {"pid": 10, "parent": 1, "command": "python scripts/run_checks.py --base origin/main"},
            {"pid": 11, "parent": 1, "command": "sh C:\\repo\\setup\\git-hooks\\pre-push origin"},
            {"pid": 12, "parent": 1, "command": "python scripts/agent_context_health.py --json"},
            {"pid": 99, "parent": 1, "command": "python scripts/local_checks.py status"},
            {"pid": 100, "parent": 99, "command": "python scripts/local_checks.py --repository C:/repo status"},
        ]
        with self.processes(rows):
            result = health.check_gates(lambda argv, timeout: completed(""), 99)
        self.assertEqual(result["status"], "warn")
        self.assertEqual([item["script"] for item in result["processes"]], ["run_checks.py", "git-hooks/pre-push"])

    def test_scripts_run_by_a_launcher_child_of_this_process_are_excluded(self):
        rows = [
            {"pid": 99, "parent": 1, "command": "python scripts/agent_context_health.py --json"},
            {"pid": 100, "parent": 99, "command": "C:\\venv\\Scripts\\python.exe scripts/local_checks.py status"},
            {"pid": 101, "parent": 100, "command": "C:\\Python\\python.exe scripts/local_checks.py status"},
            {"pid": 102, "parent": 1, "command": "python scripts/local_checks.py full"},
            {"pid": 103, "parent": 103, "command": "python scripts/run_checks.py"},
        ]
        with self.processes(rows):
            result = health.check_gates(lambda argv, timeout: completed(""), 99)
        self.assertEqual([item["pid"] for item in result["processes"]], [102, 103])

    def test_a_gate_script_name_inside_another_argument_is_not_a_gate(self):
        rows = [
            {"pid": 10, "parent": 1, "command": "python scripts/edit_run_checks.py.bak"},
            {"pid": 11, "parent": 1, "command": "git log --grep=local_checks.py"},
            {"pid": 12, "parent": 1, "command": "python scripts/not_run_checks.py"},
            {"pid": 13, "parent": 1, "command": '"C:\\Program Files\\Python\\python.exe" "C:\\my repo\\scripts\\run_checks.py" --full'},
        ]
        with self.processes(rows):
            result = health.check_gates(lambda argv, timeout: completed(""), 99)
        self.assertEqual([(item["pid"], item["script"]) for item in result["processes"]], [(13, "run_checks.py")])

    def test_no_gate_running(self):
        with self.processes([{"pid": 1, "parent": 0, "command": "explorer.exe"}]):
            self.assertEqual(health.check_gates(lambda argv, timeout: completed(""), 5)["status"], "ok")

    def test_process_listing_parses_both_platforms(self):
        windows = json.dumps([{"ProcessId": 4, "ParentProcessId": 1, "CommandLine": "python run_checks.py"}, {"ProcessId": 5, "ParentProcessId": 1, "CommandLine": None}])
        with mock.patch.object(health.platform, "system", return_value="Windows"):
            rows = health.list_processes(lambda argv, timeout: completed(windows))
        self.assertEqual(rows[0], {"pid": 4, "parent": 1, "command": "python run_checks.py"})
        self.assertEqual(rows[1]["command"], "")
        with mock.patch.object(health.platform, "system", return_value="Linux"):
            rows = health.list_processes(lambda argv, timeout: completed("  7   1 python run_checks.py --base x\nbad line\n"))
        self.assertEqual(rows, [{"pid": 7, "parent": 1, "command": "python run_checks.py --base x"}])

    def test_a_failed_listing_makes_the_gate_check_unknown_instead_of_ok(self):
        for system in ("Windows", "Linux"):
            with mock.patch.object(health.platform, "system", return_value=system):
                result = health.guarded(lambda: health.check_gates(lambda argv, timeout: completed("", 1, "Access denied\n"), 5))
            self.assertEqual(result["status"], "unknown", system)
            self.assertIn("process listing failed (exit 1): Access denied", result["problems"][0])


class ShellGuardTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name) / "shell-guard.counts.json"

    def tearDown(self):
        self.temporary.cleanup()

    def test_counts_are_listed_most_frequent_first(self):
        counts = {"b.md": 3, "a.md": 3, "c.md": 9, "zero.md": 0, "bad.md": "x", "flag.md": True}
        self.path.write_text(json.dumps({"schemaVersion": 1, "counts": counts}), encoding="utf-8")
        result = health.check_shell_guard(self.path)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["rules"], [{"entry": "c.md", "count": 9}, {"entry": "a.md", "count": 3}, {"entry": "b.md", "count": 3}])
        self.assertEqual(result["total"], 15)
        self.assertEqual(result["summary"], "15 shell-guard findings across 3 rules; most frequent: c.md (9)")

    def test_a_missing_file_is_not_a_problem(self):
        result = health.check_shell_guard(self.path)
        self.assertEqual((result["status"], result["rules"]), ("ok", []))

    def test_an_unreadable_file_is_a_warning(self):
        self.path.write_text("{", encoding="utf-8")
        self.assertEqual(health.check_shell_guard(self.path)["status"], "warn")
        self.path.write_text("[]", encoding="utf-8")
        self.assertEqual(health.check_shell_guard(self.path)["status"], "warn")


class LeaseTests(unittest.TestCase):
    def setUp(self):
        import session_lease

        self.lease = session_lease
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        patcher = mock.patch.dict(health.os.environ, {session_lease.SESSION_STORE_VARIABLE: ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_live_leases_are_listed_and_dead_ones_counted(self):
        self.lease.acquire("branch", "o/r:feature", "session-a", note="deliver", pid=health.os.getpid(), root=self.root)
        ended = subprocess.Popen([sys.executable, "-c", "pass"])
        ended.wait()
        self.lease.acquire("docker", "stack", "session-b", pid=ended.pid, root=self.root)
        result = health.check_leases(self.root)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["summary"], "1 live session leases, 1 dead")
        self.assertEqual([(item["kind"], item["name"], item["session"], item["note"]) for item in result["leases"]], [("branch", "o/r:feature", "session-a", "deliver")])

    def test_an_unreadable_lease_is_a_warning(self):
        path = self.root / "leases" / "e2e" / "broken.json"
        path.parent.mkdir(parents=True)
        path.write_text("{", encoding="utf-8")
        result = health.check_leases(self.root)
        self.assertEqual((result["status"], len(result["unreadable"])), ("warn", 1))


class ModTests(unittest.TestCase):
    def check(self, report: object, returncode: int = 0) -> dict:
        self.calls: list[list[str]] = []

        def runner(argv: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
            self.calls.append(argv)
            return completed(report if isinstance(report, str) else json.dumps(report), returncode)

        return health.check_mods(runner, ROOT)

    def test_a_mod_that_is_not_as_published_is_a_warning_with_its_fix(self):
        result = self.check({
            "ok": True,
            "checkout": "C:/repo",
            "mods": [
                {"id": "a@agent-context", "state": "current"},
                {"id": "b@agent-context", "state": "stale", "reason": "version 0.1.1 installed, the checkout holds 0.1.3", "updateWith": "claude plugin update b"},
                {"id": "c@agent-context", "state": "planned"},
                {"id": "d@agent-context", "state": "duplicate", "disableWith": "claude plugin disable d"},
                {"id": "e@agent-context", "state": "disabled"},
            ],
            "unlisted": ["old@agent-context"],
        })
        self.assertEqual((result["status"], result["summary"]), ("warn", "mods loaded as published: 1; not as published: 3; disabled: 1; installed but no longer listed: old@agent-context"))
        self.assertEqual(
            [(item["id"], item["state"], item["fixWith"]) for item in result["drift"]],
            [
                ("b@agent-context", "stale", "claude plugin update b"),
                ("c@agent-context", "not installed", "claude plugin install c@agent-context --scope user"),
                ("d@agent-context", "listed twice", "claude plugin disable d"),
            ],
        )
        self.assertEqual(result["unlisted"], ["old@agent-context"])

    def test_current_and_disabled_mods_are_fine_and_nothing_is_installed(self):
        result = self.check({"ok": True, "mods": [{"id": "a@agent-context", "state": "current"}, {"id": "e@agent-context", "state": "disabled"}], "unlisted": []})
        self.assertEqual((result["status"], result["summary"], result["drift"]), ("ok", "mods loaded as published: 1; disabled: 1", []))
        self.assertEqual(self.calls[0][-2:], ["install", "--dry-run"])

    def test_an_unregistered_marketplace_is_fixed_by_the_installer(self):
        result = self.check({"ok": True, "marketplace": "planned", "mods": [{"id": "a@agent-context", "state": "planned"}], "unlisted": []})
        self.assertEqual((result["status"], len(result["drift"])), ("warn", 1))
        self.assertEqual(result["drift"][0]["fixWith"], f'python "{ROOT / health.MODS_SCRIPT}" --repository-root "{ROOT}" install')

    def test_a_marketplace_elsewhere_is_a_warning_and_a_failed_listing_is_unknown(self):
        conflict = self.check({"ok": False, "marketplace": "conflict", "problems": ["marketplace points to X"]}, 1)
        self.assertEqual((conflict["status"], conflict["summary"]), ("warn", "mods not checked: the agent-context marketplace points elsewhere"))
        self.assertEqual(conflict["problems"], ["marketplace points to X"])
        for report, problem in (({"ok": False, "error": "no claude"}, "no claude"), ({"ok": False, "refused": "no marketplace"}, "no marketplace")):
            result = self.check(report, 2)
            self.assertEqual((result["status"], result["summary"], result["problems"]), ("unknown", "mods not checked", [problem]))
        for report in ("", "boom"):
            self.assertEqual(self.check(report, 2)["status"], "unknown")


class FullCheckTests(unittest.TestCase):
    def check(self, result: object, behind: str = "10\n", returncode: int = 0, git_code: int = 0) -> tuple[dict, list[list[str]]]:
        calls: list[list[str]] = []

        def runner(argv: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
            calls.append(argv)
            if argv[0] == "git":
                return completed(behind, git_code)
            return completed(result if isinstance(result, str) else json.dumps(result), returncode)

        return health.check_full_checks(runner, ROOT, NOW), calls

    def test_a_recent_passed_check_is_ok(self):
        result, calls = self.check(FULL_PASSED)
        self.assertEqual((result["status"], result["commitsBehind"], result["ageDays"]), ("ok", 10, 1))
        self.assertEqual(result["summary"], "full check passed at aaaaaaaaaaaa 1 day ago, 10 commits behind origin/main")
        self.assertEqual(calls[0], [sys.executable, str(health.SCRIPTS / "local_checks.py"), "--repository", str(ROOT), "status"])
        self.assertEqual(calls[1], ["git", "-C", str(ROOT), "rev-list", "--count", f"{TIP}..refs/remotes/origin/main"])

    def test_a_passed_check_warns_from_either_threshold(self):
        self.assertEqual(self.check(FULL_PASSED, "50\n")[0]["status"], "warn")
        self.assertEqual(self.check(FULL_PASSED, "49\n")[0]["status"], "ok")
        self.assertEqual(self.check({**FULL_PASSED, "finishedAt": "2026-10-26T12:00:00Z"}, "0\n")[0]["status"], "warn")
        self.assertEqual(self.check({**FULL_PASSED, "finishedAt": "2026-10-26T12:00:01Z"}, "0\n")[0]["status"], "ok")

    def test_a_failed_or_unfinished_check_is_an_error_with_its_details(self):
        lines = ["[failed] unit-tests: 1 failure", "- no such file: C:/Users/someone/x.py", "[error] authoring-rules: C:/Users/someone/y.py", "- [failed] nested: worker exited 1"]
        failed, _ = self.check({**FULL_PASSED, "status": "failed", "failed": lines}, returncode=1)
        self.assertEqual((failed["status"], failed["failed"], failed["log"]), ("error", ["unit-tests", "authoring-rules"], FULL_PASSED["log"]))
        self.assertIn("unit-tests, authoring-rules", failed["summary"])
        self.assertNotIn("someone", failed["summary"])
        self.assertEqual(failed["problems"], [lines[0], "no such file: C:/Users/someone/x.py", lines[2]])
        unnamed, _ = self.check({**FULL_PASSED, "status": "failed", "failure": "failed: exit 1"}, returncode=1)
        self.assertEqual(unnamed["problems"], ["failed: exit 1"])
        broken, _ = self.check({**FULL_PASSED, "status": "error", "failure": "git fetch failed"}, returncode=1)
        self.assertEqual((broken["status"], broken["failure"], broken["problems"]), ("error", "git fetch failed", ["git fetch failed"]))
        self.assertNotIn("git fetch failed", broken["summary"])

    def test_a_check_never_run_or_still_running(self):
        never, calls = self.check({"status": "never-run"})
        self.assertEqual((never["status"], len(calls)), ("ok", 1))
        self.assertIn("Check and Test Agent Context run every check nightly", never["summary"])
        running = {"status": "running", "tip": TIP, "startedAt": "2026-10-29T10:00:00Z"}
        self.assertEqual(self.check(running)[0]["status"], "ok")
        self.assertEqual(self.check({**running, "startedAt": "2026-10-25T10:00:00Z"})[0]["status"], "warn")

    def test_an_unreadable_status_is_unknown_and_an_unknown_lag_leaves_the_age_to_decide(self):
        unreadable, _ = self.check("Traceback", returncode=1)
        self.assertEqual(unreadable["status"], "unknown")
        recent, _ = self.check(FULL_PASSED, "", git_code=128)
        self.assertEqual((recent["status"], recent["commitsBehind"]), ("ok", None))
        old, _ = self.check({**FULL_PASSED, "finishedAt": "2026-10-20T12:00:00Z"}, "", git_code=128)
        self.assertEqual(old["status"], "warn")


class RepositoryContextTests(unittest.TestCase):
    def check(self, stdout: str, returncode: int = 0, stderr: str = "") -> tuple[dict, list[list[str]]]:
        calls: list[list[str]] = []

        def runner(argv: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
            calls.append(argv)
            return completed(stdout, returncode, stderr)

        return health.check_repository_contexts(runner, ROOT), calls

    def test_out_of_date_contexts_are_a_warning_with_counts_per_context(self):
        result, calls = self.check(json.dumps(CONTEXTS), 1)
        self.assertEqual(calls, [[sys.executable, str(health.SCRIPTS / "check_repository_context.py"), "--repository-root", str(ROOT)]])
        self.assertEqual(result["status"], "warn")
        self.assertEqual(result["summary"], "1 of 2 repository contexts out of date (1 errors, 2 warnings)")
        self.assertEqual(
            result["contexts"][0],
            {"context": CONTEXT_A, "repository": "owner/a", "errors": 1, "warnings": 2, "rules": ["blob-stale", "cited-path-removed"],
             "snapshotDate": "2026-10-13", "snapshotAgeDays": 19},
        )
        self.assertEqual((result["contexts"][1]["errors"], result["contexts"][1]["warnings"]), (0, 0))

    def test_current_contexts_are_ok_and_an_unchecked_run_is_unknown(self):
        current, _ = self.check(json.dumps({**CONTEXTS, "errors": [], "warnings": [], "valid": True}))
        self.assertEqual((current["status"], current["summary"]), ("ok", "2 repository contexts current"))
        unchecked, _ = self.check("", 2, "gh: authentication required\n")
        self.assertEqual((unchecked["status"], unchecked["problems"]), ("unknown", ["gh: authentication required"]))


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        runs = self.root / "logs" / "Development" / "owner__repo" / "pr-1" / "runs"
        runs.mkdir(parents=True)
        record = {"runId": "20261001T100000Z-x", "followUps": [{"id": "note", "summary": "Apply note"}]}
        (runs / "20261001T100000Z-x.json").write_text(json.dumps(record), encoding="utf-8")
        self.scripts: list[str] = []

    def tearDown(self):
        self.temporary.cleanup()

    def runner(self, argv: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
        if argv[0] == "git":
            return completed("10\n")
        script = Path(argv[1]).name
        self.scripts.append(script)
        if script == "local_checks.py":
            return completed(json.dumps(FULL_PASSED))
        if script == "claude_mods.py":
            return completed(json.dumps({"ok": True, "mods": [], "unlisted": []}))
        if script == "check_repository_context.py":
            return completed(json.dumps(CONTEXTS), 1)
        return completed(json.dumps(BUDGET))

    def test_offline_report_reads_no_github_and_counts_follow_ups_from_the_logs_root(self):
        api, calls = github({})
        with mock.patch.object(health, "list_processes", return_value=[]):
            report = health.collect(
                ROOT, "owner/repo", True, self.root, self.root / "missing.json", self.runner, api, NOW, self.root / "counts.json", self.root / "state"
            )
        self.assertEqual(calls, [])
        self.assertEqual(
            list(report["sections"]),
            [
                "skillSync",
                "actions",
                "release",
                "instructionBudget",
                "gates",
                "fullChecks",
                "repositoryContexts",
                "followUps",
                "shellGuard",
                "deliveryScorecard",
                "mods",
                "leases",
            ],
        )
        self.assertEqual(report["sections"]["deliveryScorecard"]["totals"]["runs"], 0)
        self.assertEqual(report["sections"]["leases"]["summary"], "0 live session leases")
        self.assertEqual(report["sections"]["shellGuard"]["status"], "ok")
        self.assertEqual(report["sections"]["actions"]["status"], "unknown")
        self.assertEqual(report["sections"]["fullChecks"]["status"], "ok")
        self.assertEqual(report["sections"]["repositoryContexts"]["status"], "unknown")
        self.assertNotIn("check_repository_context.py", self.scripts)
        follow_ups = report["sections"]["followUps"]
        self.assertEqual((follow_ups["status"], follow_ups["counts"]["open"]), ("warn", 1))
        self.assertEqual(follow_ups["open"][0]["ref"], "20261001T100000Z-x#note")
        self.assertNotIn("triage", follow_ups["summary"])
        self.assertEqual(report["status"], "warn")

    def test_follow_ups_of_agent_context_open_14_days_point_to_triage(self):
        runs = self.root / "logs" / "Development" / "wbl-org__agent-context" / "branches" / "main" / "runs"
        runs.mkdir(parents=True)
        record = {"runId": "20261002T100000Z-y", "followUps": [{"id": "old", "summary": "Old note"}]}
        (runs / "20261002T100000Z-y.json").write_text(json.dumps(record), encoding="utf-8")
        result = health.check_follow_ups(ROOT, self.root, True)
        self.assertIn("; 1 of wbl-org/agent-context open for 14 days or more wait for triage (docs/follow-up-triage.md)", result["summary"])
        (runs / "broken.json").write_text("{", encoding="utf-8")
        incomplete = health.check_follow_ups(ROOT, self.root, True)
        self.assertEqual(incomplete["status"], "error")
        self.assertIn("wait for triage (docs/follow-up-triage.md)", incomplete["summary"])

    def test_follow_ups_report_unreadable_records_and_a_logs_root_without_records(self):
        runs = self.root / "logs" / "Development" / "owner__repo" / "pr-1" / "runs"
        (runs / "broken.json").write_text("{", encoding="utf-8")
        unreadable = health.check_follow_ups(ROOT, self.root, True)
        self.assertEqual(unreadable["status"], "error")
        self.assertIn("1 unreadable run records", unreadable["summary"])
        self.assertEqual(len(unreadable["warnings"]), 1)
        empty = self.root / "empty"
        (empty / "logs" / "Development").mkdir(parents=True)
        missing = health.check_follow_ups(ROOT, empty, True)
        self.assertEqual(missing["status"], "error")
        self.assertIn("no run record", missing["summary"])
        self.assertIn(self.root.name, missing["problems"][0])
        self.assertNotIn(self.root.name, missing["summary"])

    def test_offline_without_a_logs_root_does_not_synchronize(self):
        with mock.patch.dict(health.os.environ, {"AGENT_CONTEXT_LOGS": ""}):
            result = health.check_follow_ups(ROOT, None, True)
        self.assertEqual(result["status"], "unknown")

    def test_delivery_scorecard_covers_the_last_30_days(self):
        runs = self.root / "logs" / "Development" / "owner__repo" / "pr-2" / "runs"
        runs.mkdir(parents=True)
        metrics = {
            "source": {"kind": "claude-transcript"},
            "tokens": {"total": 10, "weighted": 10, "bySkill": {}},
            "humanMessages": 3,
            "interrupts": 0,
            "reviews": {"verdicts": 2, "revise": 1},
            "gateRefusals": 0,
            "minutesFirstCommitToPush": None,
            "requiredActions": {"blocking": [], "nonBlocking": []},
        }
        for run_id, completed_at in (("20261028T100000Z-a", "2026-10-28T10:00:00Z"), ("20260901T100000Z-b", "2026-09-01T10:00:00Z")):
            record = {
                "schemaVersion": 3,
                "runId": run_id,
                "completedAt": completed_at,
                "workflow": "bug-fixer",
                "repositoryStatus": "repository-complete",
                "target": {"repository": "owner/repo"},
                "commitsCreated": ["a" * 40],
                "metrics": metrics,
            }
            (runs / f"{run_id}.json").write_text(json.dumps(record), encoding="utf-8")
        result = health.check_delivery_scorecard(ROOT, self.root, True, NOW)
        self.assertEqual(result["status"], "ok")
        self.assertEqual((result["totals"]["runs"], result["totals"]["deliveries"]), (1, 1))
        self.assertEqual(result["bySkill"][0]["key"], "bug-fixer")
        self.assertIn("1 runs, 1 deliveries in 30 days, 0% partial; 1 measured: 3.0 human messages and 2.0 review cycles per delivery", result["summary"])
        with mock.patch.dict(health.os.environ, {"AGENT_CONTEXT_LOGS": ""}):
            self.assertEqual(health.check_delivery_scorecard(ROOT, None, True, NOW)["status"], "unknown")
        with mock.patch("delivery_scorecard.release_tags", return_value=[]):
            self.assertEqual(health.check_delivery_scorecard(ROOT, self.root, True, NOW)["byRelease"], [])
        tags = [(datetime(2026, 10, day, tzinfo=timezone.utc), f"v1.{day}.0") for day in (1, 2, 3, 4)]
        for day in (1, 2, 3, 4):
            run_id = f"202610{20 + day}T100000Z-r{day}"
            record = {"runId": run_id, "completedAt": f"2026-10-{20 + day}T10:00:00Z", "sourceSnapshot": {"releaseTag": f"v1.{day}.0"}}
            (runs / f"{run_id}.json").write_text(json.dumps(record), encoding="utf-8")
        with mock.patch("delivery_scorecard.release_tags", return_value=tags):
            releases = health.check_delivery_scorecard(ROOT, self.root, True, NOW)["byRelease"]
        self.assertEqual([group["key"] for group in releases], ["v1.2.0", "v1.3.0", "v1.4.0"])

    def test_development_log_checks_share_one_synchronization(self):
        calls = []

        def reader_root(root, explicit=None):
            calls.append(explicit)
            return self.root

        with mock.patch.dict(health.os.environ, {"AGENT_CONTEXT_LOGS": ""}), mock.patch("evidence_store.reader_root", reader_root):
            shared = health.shared_logs_root(ROOT, None, False)
            self.assertEqual([shared(), shared()], [self.root.resolve(), self.root.resolve()])
            self.assertEqual(calls, [None])
            self.assertIsNone(health.shared_logs_root(ROOT, None, True)())
            self.assertEqual(health.shared_logs_root(ROOT, self.root, False)(), self.root)
        self.assertEqual(calls, [None])

    def test_a_failing_check_becomes_unknown_and_the_worst_status_wins(self):
        api, _ = github(actions_responses({1: [REFUSED_JOB]}))
        with mock.patch.object(health, "list_processes", side_effect=OSError("no ps")):
            report = health.collect(ROOT, "owner/repo", False, self.root, self.root / "missing.json", self.runner, api, NOW, self.root / "counts.json")
        self.assertEqual(report["sections"]["gates"]["status"], "unknown")
        self.assertIn("no ps", report["sections"]["gates"]["problems"][0])
        self.assertEqual(report["sections"]["release"]["status"], "warn")
        self.assertEqual(report["sections"]["repositoryContexts"]["status"], "warn")
        self.assertEqual(report["status"], "error")
        text = health.render_text(report)
        self.assertIn("[ok] Full checks: full check passed at aaaaaaaaaaaa 1 day ago", text)
        self.assertIn("[warn] Repository contexts: 1 of 2 repository contexts out of date", text)

    def test_a_failed_check_keeps_its_error_text_out_of_the_summary(self):
        def fail() -> dict:
            raise OSError("no access:\n  C:/Users/someone/repo/x.py")

        result = health.guarded(fail)
        self.assertEqual((result["status"], result["summary"]), ("unknown", "check failed: OSError"))
        self.assertEqual(result["problems"], ["no access: C:/Users/someone/repo/x.py"])
        text = health.render_text({"status": "unknown", "repository": "owner/repo", "generatedAt": "now", "sections": {"mods": result}})
        self.assertEqual(text.splitlines()[1:], ["[unknown] Claude Code mods: check failed: OSError", "  - no access: C:/Users/someone/repo/x.py"])

    def test_command_line_prints_text_and_json(self):
        fake = {"schemaVersion": 1, "generatedAt": "2026-10-29T12:00:00Z", "repository": "owner/repo", "status": "ok",
                "sections": {"gates": {"status": "ok", "summary": "no gate or check running"}}}
        output = io.StringIO()
        with mock.patch.object(health, "collect", return_value=fake), contextlib.redirect_stdout(output):
            self.assertEqual(health.main(["--offline"]), 0)
        self.assertEqual(output.getvalue().splitlines(), ["Agent Context health: ok (owner/repo, 2026-10-29T12:00:00Z)", "[ok] Running gates: no gate or check running"])
        output = io.StringIO()
        with mock.patch.object(health, "collect", return_value=fake), contextlib.redirect_stdout(output):
            health.main(["--json", "--offline"])
        self.assertEqual(json.loads(output.getvalue()), fake)


if __name__ == "__main__":
    unittest.main()
