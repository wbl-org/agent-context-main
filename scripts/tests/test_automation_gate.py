from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

import yaml

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import automation_gate
from github_api import ApiError, GitHubApi

REPOSITORY = "wbl-org/agent-context"
HEAD = "a" * 40
OTHER = "b" * 40
CALLERS = {
    "daily-improvement-pr": ("improve", "agent-context-daily-improvement-pr"),
    "ci-red-fixer": ("repair", "agent-context-ci-red-fixer"),
    "daily-issue-fixer": ("fix", "daily-agent-context-issue-fixer"),
    "new-issue-fixer": ("fix", "agent-context-new-issue-fixer"),
    "dependabot-merge": ("dependencies", "agent-context-dependabot-merge"),
    "pr-review-merge": ("review", "agent-context-pr-review-merge"),
}


def issue(number, author="WBLD4A", labels=(), assignees=(), state="open", **extra):
    return {
        "number": number, "title": f"Issue {number}", "state": state, "html_url": f"https://example.invalid/{number}",
        "user": {"login": author}, "labels": [{"name": label} for label in labels],
        "assignees": [{"login": login} for login in assignees], **extra,
    }


def pull(number, ref="topic", author="WBLD4A", body="", sha=HEAD, draft=False, repository=REPOSITORY, base="main"):
    return {
        "number": number, "title": f"Pull {number}", "body": body, "draft": draft, "user": {"login": author},
        "base": {"ref": base}, "head": {"ref": ref, "sha": sha, "repo": repository and {"full_name": repository}},
    }


def check_run(number, conclusion="success", sha=HEAD, event="push"):
    return {"id": number, "conclusion": conclusion, "head_sha": sha, "event": event, "status": "completed"}


class FakeGitHub:
    def __init__(self):
        self.answers = {
            r"issues\?state=open&sort=created&direction=asc": [],
            r"pulls\?state=open": [],
            r"actions/workflows/new-issue-fixer\.yml/runs\?per_page=100": {"workflow_runs": []},
            r"actions/workflows/check-agent-context\.yml/runs\?branch=main.*": {"workflow_runs": [check_run(1)]},
            r"actions/runs/1/jobs": {"jobs": [{"id": 11}]},
            r"check-runs/11/annotations": [],
            r"commits/main": {"sha": HEAD, "commit": {"committer": {"date": "2026-12-22T10:00:00Z"}}},
        }
        self.calls = []

    def runner(self, arguments, data):
        assert arguments[:3] == ["api", "--method", "GET"] and data is None, arguments
        endpoint = re.sub(r"[?&]per_page=100$", "", arguments[3].removeprefix(f"repos/{REPOSITORY}/")) if "--paginate" in arguments \
            else arguments[3].removeprefix(f"repos/{REPOSITORY}/")
        self.calls.append(endpoint)
        for pattern, answer in self.answers.items():
            if re.fullmatch(pattern, endpoint):
                return json.dumps(answer).encode("utf-8")
        raise ApiError(f"{endpoint}: not found (HTTP 404)", 404)

    def attempts(self, workflow, *names, conclusion="success"):
        runs = [{"id": 900 + index, "conclusion": "success"} for index in range(len(names))]
        self.answers[rf"actions/workflows/{re.escape(workflow)}/runs\?created=.*"] = {"workflow_runs": runs}
        for run, name in zip(runs, names):
            jobs = [{"name": "gate / decide", "conclusion": "success"}, {"name": name, "conclusion": conclusion}]
            self.answers[rf"actions/runs/{run['id']}/jobs\?filter=all"] = {"jobs": jobs}


class GateTestCase(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()
        environment = {name: value for name, value in os.environ.items() if not name.startswith("GITHUB_")}
        patch = mock.patch.dict(os.environ, environment, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def run_gate(self, *arguments):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            status = automation_gate.main([*arguments, "--repository", REPOSITORY], GitHubApi(REPOSITORY, self.github.runner))
        return status, json.loads(output.getvalue()) if output.getvalue() else None

    def decide(self, task, *arguments):
        status, decision = self.run_gate("decide", task, *arguments)
        self.assertEqual(status, 0)
        return decision["start"], decision["candidate"], decision["reason"]

    def set(self, pattern, answer):
        self.github.answers[pattern] = answer


class CiRepairGateTests(GateTestCase):
    TASK = "agent-context-ci-red-fixer"

    def results(self, *runs):
        self.set(r"actions/workflows/check-agent-context\.yml/runs\?branch=main.*", {"workflow_runs": list(runs)})

    def test_a_green_main_starts_nothing(self):
        self.assertFalse(self.decide(self.TASK)[0])
        self.assertFalse(self.decide(self.TASK, "--manual")[0])

    def test_a_failed_current_head_starts_one_attempt(self):
        self.results(check_run(7, "failure"))
        self.github.attempts("ci-red-fixer.yml")
        self.assertEqual(self.decide(self.TASK)[:2], (True, f"main-{HEAD[:12]}"))
        self.assertTrue(any("created=>=2026-12-22T10:00:00Z" in unquote(call) for call in self.github.calls))
        self.github.attempts("ci-red-fixer.yml", f"repair main-{HEAD[:12]} / run", conclusion="failure")
        self.assertFalse(self.decide(self.TASK)[0])
        self.assertTrue(self.decide(self.TASK, "--manual")[0])
        self.assertTrue(self.decide(self.TASK, "--run-id", "900")[0])

    def test_a_skipped_agent_job_or_another_head_is_no_attempt(self):
        self.results(check_run(7, "failure"))
        self.github.attempts("ci-red-fixer.yml", f"repair main-{HEAD[:12]} / run", conclusion="skipped")
        self.assertTrue(self.decide(self.TASK)[0])
        self.github.attempts("ci-red-fixer.yml", f"repair main-{OTHER[:12]} / run")
        self.assertTrue(self.decide(self.TASK)[0])

    def test_a_running_attempt_counts(self):
        self.results(check_run(7, "failure"))
        self.github.attempts("ci-red-fixer.yml", f"repair main-{HEAD[:12]} / run", conclusion=None)
        self.assertFalse(self.decide(self.TASK)[0])

    def test_only_a_passed_or_failed_main_run_decides(self):
        self.github.attempts("ci-red-fixer.yml")
        self.results(check_run(9, "failure", event="pull_request"), check_run(8, "cancelled"), check_run(7, "failure"))
        self.assertTrue(self.decide(self.TASK)[0])
        self.results(check_run(8, "cancelled"), check_run(7, "success"), check_run(6, "failure"))
        self.assertFalse(self.decide(self.TASK)[0])

    def test_a_superseded_head_or_a_linked_pull_request_starts_nothing(self):
        self.results(check_run(7, "failure", sha=OTHER))
        self.assertIn("no longer has", self.decide(self.TASK)[2])
        self.results(check_run(7, "failure"))
        self.github.attempts("ci-red-fixer.yml")
        self.set(r"pulls\?state=open", [pull(3, body="https://github.com/o/r/actions/runs/71")])
        self.assertTrue(self.decide(self.TASK)[0])
        self.set(r"pulls\?state=open", [pull(3, body="https://github.com/o/r/actions/runs/7")])
        self.assertFalse(self.decide(self.TASK)[0])


class ImprovementGateTests(GateTestCase):
    TASK = "agent-context-daily-improvement-pr"

    def setUp(self):
        super().setUp()
        self.github.attempts("daily-improvement-pr.yml")

    def warn(self, message, title="knowledge-base: warning"):
        self.set(r"check-runs/11/annotations", [{"title": title, "message": message}])

    def test_without_a_measured_candidate_only_a_manual_run_starts(self):
        self.assertFalse(self.decide(self.TASK)[0])
        self.assertEqual(self.decide(self.TASK, "--manual")[:2], (True, "manual"))
        self.warn("Node.js 20 is deprecated", title="")
        self.assertFalse(self.decide(self.TASK)[0])

    def test_a_warning_starts_one_attempt_until_its_findings_change(self):
        self.warn("46 entries\nfinding a\nfinding b")
        start, candidate, _ = self.decide(self.TASK)
        self.assertTrue(start)
        self.assertRegex(candidate, r"^check-knowledge-base-[0-9a-f]{8}$")
        self.github.attempts("daily-improvement-pr.yml", f"improve {candidate} / run")
        self.warn("47 entries\nfinding b\nfinding a")
        self.assertFalse(self.decide(self.TASK)[0])
        self.assertEqual(self.decide(self.TASK, "--manual")[:2], (True, candidate))
        self.warn("47 entries\nfinding b\nfinding c")
        self.assertTrue(self.decide(self.TASK)[0])

    def test_an_eligible_backlog_issue_is_a_candidate(self):
        issues = [issue(4), issue(5, labels=["documentation", "user-input"]), issue(6, labels=["documentation"])]
        self.set(r"issues\?state=open&sort=created&direction=asc", issues)
        self.assertEqual(self.decide(self.TASK)[:2], (True, "issue-6"))
        self.github.attempts("daily-improvement-pr.yml", "improve issue-6 / run")
        self.assertFalse(self.decide(self.TASK)[0])

    def test_an_open_improvement_pull_request_starts_nothing(self):
        self.warn("46 entries\nfinding a")
        self.set(r"pulls\?state=open", [pull(3, body="x\n<!-- daily-improvement-task -->")])
        self.assertFalse(self.decide(self.TASK)[0])
        self.assertFalse(self.decide(self.TASK, "--manual")[0])


class IssueGateTests(GateTestCase):
    def test_eligibility_reads_only_metadata_and_keeps_the_oldest_first(self):
        self.set(r"issues\?state=open&sort=created&direction=asc", [
            issue(1), issue(2, author="someone"), issue(3, labels=["user-input"]), issue(4, labels=["local-agent-required"]),
            issue(5, assignees=["someone"]), issue(6, assignees=["WBLD4A"]), issue(7), issue(8), issue(9, pull_request={}), issue(70),
        ])
        self.set(r"pulls\?state=open", [pull(20, body="Fixes #7"), pull(21, body=None)])
        self.set(r"actions/workflows/new-issue-fixer\.yml/runs\?per_page=100", {"workflow_runs": [
            {"id": 50, "status": "queued", "display_title": "New issue fixer #8"},
            {"id": 51, "status": "completed", "display_title": "New issue fixer #1"},
        ]})
        status, report = self.run_gate("issues")
        self.assertEqual(status, 0)
        self.assertEqual([item["number"] for item in report["eligible"]], [1, 6, 70])
        self.assertEqual({item["number"]: item["reason"] for item in report["skipped"]}, {
            2: "its author is not WBLD4A", 3: "it is labelled user-input", 4: "it is labelled local-agent-required",
            5: "it is assigned to someone else", 7: "open pull request #20 references it", 8: "a New issue fixer run is handling it",
        })
        self.assertNotIn("Issue 2", json.dumps(report))

    def test_the_catch_up_judges_the_same_eligible_issues_once(self):
        task, listing = "daily-agent-context-issue-fixer", r"issues\?state=open&sort=created&direction=asc"
        self.set(listing, [issue(1), issue(6)])
        self.github.attempts("daily-issue-fixer.yml")
        start, candidate, _ = self.decide(task)
        self.assertTrue(start)
        self.github.attempts("daily-issue-fixer.yml", f"fix {candidate} / run")
        self.assertFalse(self.decide(task)[0])
        self.assertEqual(self.decide(task, "--manual")[:2], (True, candidate))
        for changed in ([issue(6)], [issue(1), issue(6), issue(7)]):
            self.set(listing, changed)
            self.assertTrue(self.decide(task)[0])

    def test_the_catch_up_starts_nothing_without_an_eligible_issue(self):
        self.set(r"issues\?state=open&sort=created&direction=asc", [issue(3, labels=["user-input"])])
        self.assertFalse(self.decide("daily-agent-context-issue-fixer")[0])

    def test_the_event_path_checks_only_its_issue(self):
        task = "agent-context-new-issue-fixer"
        self.set(r"actions/workflows/new-issue-fixer\.yml/runs\?per_page=100", {"workflow_runs": [
            {"id": 50, "status": "in_progress", "display_title": "New issue fixer #8"},
        ]})
        self.set(r"issues/8", issue(8))
        self.assertTrue(self.decide(task, "--issue", "8", "--run-id", "49")[0])
        for refused in (issue(8, state="closed"), issue(8, author="someone"), issue(8, pull_request={})):
            self.set(r"issues/8", refused)
            self.assertFalse(self.decide(task, "--issue", "8", "--run-id", "49")[0])
        for listing in ("issues?state=open&sort=created&direction=asc", "actions/workflows/new-issue-fixer.yml/runs?per_page=100"):
            self.assertNotIn(listing, self.github.calls)

    def test_the_event_path_needs_a_valid_number(self):
        for arguments in ((), ("--issue", ""), ("--issue", "8;x"), ("--issue", "0")):
            with self.subTest(arguments=arguments), self.assertRaises(SystemExit) as stop:
                self.run_gate("decide", "agent-context-new-issue-fixer", *arguments)
            self.assertEqual(stop.exception.code, 2)


class PullRequestGateTests(GateTestCase):
    def test_a_dependabot_update_needs_its_group_workflows_and_both_checks(self):
        task, ref = "agent-context-dependabot-merge", "dependabot/github_actions/actions-minor-patch-1a2b"
        ready = pull(30, ref=ref, author="dependabot[bot]")
        self.github.attempts("dependabot-merge.yml")
        self.set(r"pulls\?state=open", [ready])
        self.set(r"pulls/30/files", [{"filename": ".github/workflows/x.yml"}])
        for workflow in ("check", "test"):
            self.set(rf"actions/workflows/{workflow}-agent-context\.yml/runs\?head_sha=.*", {"workflow_runs": [check_run(1)]})
        self.assertEqual(self.decide(task)[:2], (True, f"pr-30-{HEAD[:12]}"))
        self.set(r"pulls\?state=open", [pull(31, ref=ref, author="dependabot[bot]"), ready])
        self.set(r"pulls/31/files", [{"filename": ".github/workflows/x.yml"}])
        self.assertEqual(self.decide(task)[1], f"pr-30-{HEAD[:12]}")
        self.set(r"pulls\?state=open", [ready])
        self.github.attempts("dependabot-merge.yml", f"dependencies pr-30-{HEAD[:12]} / run")
        self.assertFalse(self.decide(task)[0])
        self.assertTrue(self.decide(task, "--manual")[0])
        self.github.attempts("dependabot-merge.yml")
        self.set(r"actions/workflows/test-agent-context\.yml/runs\?head_sha=.*", {"workflow_runs": [check_run(1, "failure")]})
        self.assertFalse(self.decide(task)[0])
        self.set(r"actions/workflows/test-agent-context\.yml/runs\?head_sha=.*", {"workflow_runs": [check_run(1)]})
        self.set(r"pulls/30/files", [{"filename": ".github/workflows/x.yml"}, {"filename": "scripts/x.py"}])
        self.assertFalse(self.decide(task)[0])
        self.set(r"pulls/30/files", [{"filename": ".github/workflows/x.yml"}])
        for other in (pull(30, ref=ref), pull(30, ref="dependabot/pip/x", author="dependabot[bot]"),
                      pull(30, ref=ref, author="dependabot[bot]", repository="fork/agent-context")):
            self.set(r"pulls\?state=open", [other])
            self.assertFalse(self.decide(task)[0])

    def test_review_needs_an_authorized_open_pull_request(self):
        task = "agent-context-pr-review-merge"
        self.set(r"pulls\?state=open", [
            pull(1, ref="worktree-a", draft=True), pull(2, ref="topic"), pull(3, ref="claude/a", author="someone"),
            pull(4, ref="claude/a", repository="fork/agent-context"), pull(5, ref="claude/a", repository=None), pull(6, ref="claude/a", base="other"),
        ])
        self.assertFalse(self.decide(task)[0])
        self.set(r"pulls\?state=open", [pull(7, ref="worktree-a"), pull(8, ref="claude/a", author="claude[bot]")])
        self.assertEqual(self.decide(task), (True, "", "eligible pull requests: #7, #8"))


class GateOutputTests(GateTestCase):
    def test_unreadable_github_state_starts_no_agent(self):
        self.github.answers.clear()
        for task in automation_gate.TASKS:
            with self.subTest(task=task):
                self.assertEqual(self.run_gate("decide", task, "--issue", "8"), (2, None))
        self.set(r"pulls\?state=open", [{"number": 1}])
        self.assertEqual(self.run_gate("decide", "agent-context-pr-review-merge"), (2, None))

    def test_the_decision_reaches_the_workflow(self):
        with tempfile.TemporaryDirectory() as directory:
            output, summary = Path(directory) / "output", Path(directory) / "summary"
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(summary)}):
                self.decide("agent-context-pr-review-merge")
            self.assertEqual(
                output.read_text(encoding="utf-8"), "start=false\ncandidate=\nreason=no open pull request is eligible\n"
            )
            self.assertIn("**no**", summary.read_text(encoding="utf-8"))


class GateWorkflowTests(unittest.TestCase):
    @staticmethod
    def workflow(name):
        return yaml.safe_load((ROOT / ".github/workflows" / f"{name}.yml").read_text(encoding="utf-8"))

    def test_every_caller_gates_its_agent_job(self):
        self.assertEqual({task for _, task in CALLERS.values()}, set(automation_gate.TASKS))
        gate_permissions = self.workflow("automation-gate")["permissions"]
        self.assertEqual(set(gate_permissions.values()), {"read"})
        for name, (job, task) in CALLERS.items():
            with self.subTest(workflow=name):
                jobs = self.workflow(name)["jobs"]
                self.assertEqual(set(jobs), {"gate", job})
                self.assertEqual(jobs["gate"]["uses"], "./.github/workflows/automation-gate.yml")
                self.assertEqual(jobs["gate"]["permissions"], gate_permissions)
                self.assertNotIn("secrets", jobs["gate"])
                self.assertEqual((jobs["gate"]["with"]["task"], jobs[job]["with"]["task"]), (task, task))
                self.assertEqual((jobs[job]["needs"], jobs[job]["if"]), ("gate", "needs.gate.outputs.start == 'true'"))

    def test_callers_with_bounded_attempts_name_their_candidate(self):
        for name in ("daily-improvement-pr", "ci-red-fixer", "daily-issue-fixer", "dependabot-merge"):
            job = CALLERS[name][0]
            self.assertEqual(self.workflow(name)["jobs"][job]["name"], f"{job} ${{{{ needs.gate.outputs.candidate }}}}")

    def test_the_gate_is_disabled_exactly_while_the_agent_runner_is(self):
        gate = self.workflow("automation-gate")["jobs"]["decide"]
        agent = self.workflow("run-agent-task")["jobs"]["run"]
        self.assertEqual(gate["if"].split()[-1] == "false", agent["if"].split()[-1] == "false")
        self.assertEqual(gate["runs-on"], ["self-hosted", "Linux", "ci"])
        for step in gate["steps"]:
            self.assertNotIn("${{", step.get("run", ""))


if __name__ == "__main__":
    unittest.main()
