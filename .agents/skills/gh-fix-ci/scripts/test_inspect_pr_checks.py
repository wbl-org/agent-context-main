from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import inspect_pr_checks
from inspect_pr_checks import GhResult

HEAD = "a" * 40
OLD = "b" * 40
RUN_URL = "https://github.com/owner/repo/actions/runs/{run}/job/{job}"


def check(name: str, state: str, bucket: str, run: int = 0, job: int = 0) -> dict:
    return {"name": name, "state": state, "bucket": bucket, "workflow": "CI", "link": RUN_URL.format(run=run, job=job) if run else "https://ci.example/build/1"}


class FakeGh:
    def __init__(self, checks: list[dict], head: str = HEAD):
        self.checks = checks
        self.head = head
        self.checks_exit = 0
        self.rejected_fields: list[str] = []
        self.auth_exit = 0
        self.pr_exit = 0
        self.jobs_supported = True
        self.metadata_error = ""
        self.url = "https://github.com/owner/repo/pull/12"
        self.runs = {
            101: {"headSha": HEAD, "jobs": [
                {"databaseId": 201, "name": "tests", "conclusion": "failure", "steps": [
                    {"name": "Set up job", "conclusion": "success"},
                    {"name": "Run unit tests", "conclusion": "failure"},
                ]},
                {"databaseId": 202, "name": "lint", "conclusion": "success", "steps": []},
            ]},
            102: {"headSha": OLD, "jobs": [{"databaseId": 203, "name": "build", "conclusion": "cancelled", "steps": []}]},
        }
        self.calls: list[list[str]] = []
        self.logs: dict[tuple[str | None, str], GhResult] = {}
        self.default_log = GhResult(0, "step 1\nAssertionError: expected 2, got 3\nstep 3\n", "")
        self.annotations = GhResult(0, "[]", "")

    def log_calls(self) -> list[list[str]]:
        return [call for call in self.calls if call[:2] == ["run", "view"] and "--json" not in call]

    def __call__(self, args, cwd):
        args = list(args)
        self.calls.append(args)
        if args[:2] == ["auth", "status"]:
            return GhResult(self.auth_exit, "", "" if not self.auth_exit else "You are not logged into any GitHub hosts.")
        if args[:2] == ["pr", "view"]:
            if self.pr_exit:
                return GhResult(1, "", "no pull requests found for branch \"work\"")
            return GhResult(0, json.dumps({"number": 12, "headRefOid": self.head, "url": self.url}), "")
        if args[:2] == ["pr", "checks"]:
            fields = args[args.index("--json") + 1].split(",")
            rejected = [field for field in fields if field in self.rejected_fields]
            if rejected:
                available = "\n".join(f"  {field}" for field in ("bucket", "completedAt", "link", "name", "startedAt", "state", "workflow") if field not in self.rejected_fields)
                return GhResult(1, "", f"Unknown JSON field: \"{rejected[0]}\"\nAvailable fields:\n{available}\n")
            if not self.checks:
                return GhResult(1, "", "no checks reported on the 'work' branch\n")
            return GhResult(self.checks_exit, json.dumps([{key: item[key] for key in item if key in fields} for item in self.checks]), "")
        if args[0] == "api" and "/annotations" in args[-1]:
            return self.annotations
        if args[:2] == ["run", "view"] and ("--log" in args or "--log-failed" in args):
            job = args[args.index("--job") + 1] if "--job" in args else None
            return self.logs.get((job, "--log-failed" if "--log-failed" in args else "--log"), self.default_log)
        if args[:2] == ["run", "view"]:
            if self.metadata_error:
                return GhResult(1, "", self.metadata_error)
            fields = args[args.index("--json") + 1].split(",")
            if not self.jobs_supported and "jobs" in fields:
                return GhResult(1, "", "Unknown JSON field: \"jobs\"")
            run = int(args[2])
            data = {"conclusion": "failure", "status": "completed", "workflowName": "CI", "headBranch": "work", "url": f"https://github.com/owner/repo/actions/runs/{run}", **self.runs[run]}
            return GhResult(0, json.dumps({key: value for key, value in data.items() if key in fields}), "")
        raise AssertionError(f"unexpected gh call {args}")


class InspectPrChecksTests(unittest.TestCase):
    def test_find_git_root_reads_utf8_and_survives_an_undecodable_path(self) -> None:
        completed = mock.Mock(returncode=0, stdout="C:/d\u00e9p\u00f4t\n")
        with mock.patch.object(inspect_pr_checks, "run_captured", return_value=completed) as run:
            self.assertEqual(inspect_pr_checks.find_git_root(Path(".")), Path("C:/d\u00e9p\u00f4t"))
        self.assertEqual(run.call_args.kwargs["encoding"], "utf-8")
        error = UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid start byte")
        with mock.patch.object(inspect_pr_checks, "run_captured", side_effect=error):
            self.assertIsNone(inspect_pr_checks.find_git_root(Path(".")))

    def run_main(self, fake: FakeGh, *arguments: str, gh_installed: bool = True) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(inspect_pr_checks, "run_gh_command", fake), \
                mock.patch.object(inspect_pr_checks, "find_git_root", return_value=Path(".")), \
                mock.patch.object(inspect_pr_checks, "which", return_value="gh" if gh_installed else None), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = inspect_pr_checks.main(["--json", *arguments])
        return code, stdout.getvalue(), stderr.getvalue()

    def report(self, fake: FakeGh, *arguments: str) -> tuple[int, dict]:
        code, stdout, _ = self.run_main(fake, *arguments)
        return code, json.loads(stdout)

    def test_a_pr_value_that_could_be_a_gh_option_is_refused(self):
        fake = FakeGh([check("tests", "SUCCESS", "pass")])
        for value in ("--web", "-R", "--repo=other/repo", "12 --web", ""):
            with self.subTest(value=value):
                code, stdout, stderr = self.run_main(fake, f"--pr={value}")
                self.assertEqual((code, stdout), (2, ""))
                self.assertIn("--pr must be", stderr)
        for value in ("12", "https://github.com/owner/repo/pull/12", "feature/x", "owner:feature"):
            with self.subTest(value=value):
                self.assertEqual(self.run_main(fake, "--pr", value)[0], 0)

    def test_checks_are_classified_by_state_and_bucket(self):
        classify = inspect_pr_checks.classify
        cases = (
            ({"state": "FAILURE", "bucket": "fail"}, "failing"),
            ({"state": "CANCELLED", "bucket": "cancel"}, "failing"),
            ({"bucket": "cancel"}, "failing"),
            ({"conclusion": "timed_out", "state": "COMPLETED"}, "failing"),
            ({"state": "STARTUP_FAILURE"}, "failing"),
            ({"state": "PENDING", "bucket": "pending"}, "pending"),
            ({"state": "QUEUED"}, "pending"),
            ({"state": "IN_PROGRESS"}, "pending"),
            ({"bucket": "pending"}, "pending"),
            ({"state": "SUCCESS", "bucket": "pass"}, "passing"),
            ({"state": "SKIPPED", "bucket": "skipping"}, "skipped"),
            ({"state": "NEUTRAL"}, "skipped"),
            ({"conclusion": "neutral", "state": "COMPLETED"}, "skipped"),
            ({"conclusion": "success", "state": "COMPLETED"}, "passing"),
            ({"state": "SUCCESS"}, "passing"),
            ({"state": "STALE"}, "pending"),
            ({"state": "COMPLETED"}, "pending"),
            ({}, "pending"),
        )
        for fields, expected in cases:
            with self.subTest(fields=fields):
                self.assertEqual(classify(fields), expected)

    def test_checks_are_read_whatever_the_exit_status(self):
        for exit_code in (0, 1, 8):
            with self.subTest(exit_code=exit_code):
                fake = FakeGh([check("tests", "FAILURE", "fail", 101, 201)])
                fake.checks_exit = exit_code
                code, report = self.report(fake)
                self.assertEqual((code, report["counts"]["failing"]), (1, 1))
        fake = FakeGh([check("tests", "SUCCESS", "pass")])
        fake.rejected_fields = ["workflow"]
        code, report = self.report(fake)
        self.assertEqual((code, report["counts"]["passing"]), (0, 1))
        self.assertEqual(fake.calls[-1], ["pr", "checks", "12", "--json", "name,state,bucket,link,startedAt,completedAt", "-R", "owner/repo"])
        self.assertEqual(inspect_pr_checks.repo_from_url("https://github.com/owner/repo/pull/12"), "owner/repo")
        self.assertIsNone(inspect_pr_checks.repo_from_url(None))
        fake = FakeGh([check("tests", "SUCCESS", "pass")])
        fake.checks_exit = 4
        self.assertEqual(self.run_main(fake)[0], 2)
        fake = FakeGh([])
        fake.rejected_fields = ["workflow"]
        code, report = self.report(fake)
        self.assertEqual((code, sum(report["counts"].values())), (1, 0))
        self.assertEqual(len([call for call in fake.calls if call[:2] == ["pr", "checks"]]), 2)

    def test_stale_runs_and_a_moved_head_are_reported(self):
        fake = FakeGh([check("tests", "FAILURE", "fail", 101, 201), check("build", "CANCELLED", "cancel", 102, 203)])
        code, report = self.report(fake, "--expected-head", HEAD)
        self.assertEqual(code, 1)
        self.assertTrue(report["headMatchesExpected"])
        self.assertEqual([(item["name"], item["stale"], item["runHeadSha"]) for item in report["results"]], [("tests", False, HEAD), ("build", True, OLD)])
        fake = FakeGh([check("tests", "SUCCESS", "pass")])
        self.assertEqual(self.report(fake, "--expected-head", HEAD[:12])[0], 0)
        for value in (HEAD[:6], "main", HEAD + "\n", ""):
            with self.subTest(value=value):
                code, stdout, stderr = self.run_main(fake, "--expected-head", value)
                self.assertEqual((code, stdout), (2, ""))
                self.assertIn("7 to 40 hexadecimal", stderr)
        code, report = self.report(fake, "--expected-head", OLD)
        self.assertEqual((code, report["headMatchesExpected"]), (1, False))
        with mock.patch.object(inspect_pr_checks, "run_gh_command", fake), \
                mock.patch.object(inspect_pr_checks, "find_git_root", return_value=Path(".")), \
                mock.patch.object(inspect_pr_checks, "which", return_value="gh"), \
                contextlib.redirect_stdout(io.StringIO()) as text:
            self.assertEqual(inspect_pr_checks.main(["--expected-head", OLD]), 1)
        self.assertIn("no longer the expected commit", text.getvalue())

    def test_failed_jobs_and_steps_are_named(self):
        fake = FakeGh([check("tests", "FAILURE", "fail", 101, 201)])
        _, report = self.report(fake)
        result = report["results"][0]
        self.assertEqual(result["failedJobs"], [{"name": "tests", "id": 201, "failedSteps": ["Run unit tests"]}])
        self.assertNotIn("jobs", result["run"])
        self.assertEqual(fake.log_calls(), [["run", "view", "101", "--job", "201", "--log-failed", "-R", "owner/repo"]])
        self.assertIn("AssertionError", result["logSnippet"])
        self.assertEqual(inspect_pr_checks.failed_jobs(fake.runs[101]["jobs"], None), [{"name": "tests", "id": 201, "failedSteps": ["Run unit tests"]}])
        self.assertEqual(inspect_pr_checks.failed_jobs(fake.runs[101]["jobs"], "202"), [])
        self.assertEqual(inspect_pr_checks.failed_jobs(None, None), [])
        fake = FakeGh([check("tests", "FAILURE", "fail", 102, 203)])
        fake.jobs_supported = False
        _, report = self.report(fake)
        result = report["results"][0]
        self.assertEqual((result["runHeadSha"], result["stale"], result["failedJobs"]), (OLD, True, []))

    def test_a_run_metadata_failure_is_reported_not_dropped(self):
        fake = FakeGh([check("tests", "FAILURE", "fail", 101, 201)])
        fake.metadata_error = "HTTP 403: Resource not accessible by integration"
        _, report = self.report(fake)
        result = report["results"][0]
        self.assertIn("HTTP 403", result["runMetadataError"])
        self.assertNotIn("stale", result)
        self.assertNotIn("failedJobs", result)
        with mock.patch.object(inspect_pr_checks, "run_gh_command", fake), \
                mock.patch.object(inspect_pr_checks, "find_git_root", return_value=Path(".")), \
                mock.patch.object(inspect_pr_checks, "which", return_value="gh"), \
                contextlib.redirect_stdout(io.StringIO()) as text:
            self.assertEqual(inspect_pr_checks.main([]), 1)
        self.assertIn("Error fetching run metadata (staleness and failed jobs unknown): gh run view 101 failed: HTTP 403", text.getvalue())

    def test_logs_come_from_the_failing_job_when_another_job_ends_the_run_log(self):
        other_job = "lint\tUNKNOWN STEP\tfatal: unrelated error in a job that succeeded\n"
        failing_job = "tests\tRun unit tests\tAssertionError: expected 2, got 3\n"
        fake = FakeGh([check("tests", "FAILURE", "fail", 101, 201)])
        fake.default_log = GhResult(0, failing_job + other_job, "")
        fake.logs[("201", "--log-failed")] = GhResult(0, failing_job, "")
        _, report = self.report(fake)
        result = report["results"][0]
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["failedJobs"][0]["id"], 201)
        for field in ("logSnippet", "logTail"):
            with self.subTest(field=field):
                self.assertIn("AssertionError", result[field])
                self.assertNotIn("unrelated error", result[field])
        self.assertEqual(len(fake.log_calls()), 1)

    def test_an_empty_failed_log_falls_back_to_the_full_log_of_the_same_scope(self):
        fake = FakeGh([check("build", "CANCELLED", "cancel", 102, 203)])
        fake.logs[("203", "--log-failed")] = GhResult(0, "\n", "")
        fake.logs[("203", "--log")] = GhResult(0, "build\tcompile\tThe operation was canceled.\n", "")
        _, report = self.report(fake)
        self.assertIn("operation was canceled", report["results"][0]["logTail"])
        self.assertEqual(fake.log_calls(), [
            ["run", "view", "102", "--job", "203", "--log-failed", "-R", "owner/repo"],
            ["run", "view", "102", "--job", "203", "--log", "-R", "owner/repo"],
        ])

    def test_a_check_without_a_job_reads_the_failed_log_of_the_run_and_no_annotations(self):
        fake = FakeGh([{"name": "tests", "state": "FAILURE", "bucket": "fail", "link": "https://github.com/owner/repo/actions/runs/101"}])
        _, report = self.report(fake)
        result = report["results"][0]
        self.assertEqual(fake.log_calls(), [["run", "view", "101", "--log-failed", "-R", "owner/repo"]])
        self.assertNotIn("annotations", result)
        self.assertFalse([call for call in fake.calls if call[0] == "api"])

    def test_a_pending_log_is_read_from_the_job_api_or_reported_pending(self):
        pending = GhResult(1, "", "run 101 is still in progress; logs will be available when it is complete")
        fake = FakeGh([check("tests", "FAILURE", "fail", 101, 201)])
        fake.logs[("201", "--log-failed")] = pending
        with mock.patch.object(inspect_pr_checks, "run_gh_command_raw", return_value=(0, b"tests\tAssertionError: from the job api\n", "")):
            _, report = self.report(fake)
        self.assertIn("from the job api", report["results"][0]["logTail"])
        with mock.patch.object(inspect_pr_checks, "run_gh_command_raw", return_value=(1, b"", "still in progress")):
            _, report = self.report(fake)
        self.assertEqual(report["results"][0]["status"], "log_pending")

    def test_annotations_are_reported_even_without_a_log(self):
        lost_runner = "The self-hosted runner lost communication with the server."
        fake = FakeGh([check("tests", "FAILURE", "fail", 101, 201)])
        fake.annotations = GhResult(0, json.dumps([{"path": ".github", "start_line": 1, "annotation_level": "failure", "title": "", "message": lost_runner, "raw_details": ""}]), "")
        fake.logs[("201", "--log-failed")] = GhResult(1, "", "log not found")
        _, report = self.report(fake)
        result = report["results"][0]
        self.assertEqual(result["status"], "log_unavailable")
        self.assertEqual(result["annotations"], [{"level": "failure", "path": ".github", "line": 1, "title": "", "message": lost_runner}])
        self.assertNotIn("annotationsError", result)
        self.assertIn(["api", "--paginate", "/repos/owner/repo/check-runs/201/annotations?per_page=100"], fake.calls)
        with mock.patch.object(inspect_pr_checks, "run_gh_command", fake), \
                mock.patch.object(inspect_pr_checks, "find_git_root", return_value=Path(".")), \
                mock.patch.object(inspect_pr_checks, "which", return_value="gh"), \
                contextlib.redirect_stdout(io.StringIO()) as text:
            inspect_pr_checks.main([])
        self.assertIn(f"Annotation (failure) .github: {lost_runner}", text.getvalue())

    def test_an_unreadable_annotation_list_is_reported_and_keeps_the_log(self):
        cases = (
            (GhResult(1, "", "HTTP 404: Not Found"), "HTTP 404: Not Found"),
            (GhResult(0, "not json", ""), "Unable to parse annotations JSON."),
            (GhResult(0, "{}", ""), "Unexpected annotations payload."),
            (GhResult(0, '[{"path": "a.py"}]\n{"message": "rate limited"}\n', ""), "Unexpected annotations payload."),
            (GhResult(0, '[{"path": "a.py"}]\n[{"path": "b.py"}] trailing', ""), "Unable to parse annotations JSON."),
        )
        for response, expected in cases:
            with self.subTest(expected=expected):
                fake = FakeGh([check("tests", "FAILURE", "fail", 101, 201)])
                fake.annotations = response
                _, report = self.report(fake)
                result = report["results"][0]
                self.assertEqual((result["annotations"], result["annotationsError"], result["status"]), ([], expected, "ok"))
        calls = []
        response = GhResult(0, "[]", "")
        with mock.patch.object(inspect_pr_checks, "run_gh_command", lambda args, cwd: calls.append(list(args)) or response):
            self.assertEqual(inspect_pr_checks.fetch_annotations("5", Path("."), "ghe.example.com/owner/repo"), ([], ""))
        self.assertEqual(calls, [["api", "--hostname", "ghe.example.com", "--paginate", "/repos/owner/repo/check-runs/5/annotations?per_page=100"]])

    def test_every_page_of_annotations_is_reported(self):
        pages = [
            [{"path": f"src/file{number}.py", "start_line": number, "annotation_level": "failure", "title": "", "message": f"error {number}"} for number in numbers]
            for numbers in (range(100), range(100, 130))
        ]
        expected = [{"level": "failure", "path": f"src/file{number}.py", "line": number, "title": "", "message": f"error {number}"} for number in range(130)]
        for label, output in (("one array", json.dumps(pages[0] + pages[1])), ("one array per page", json.dumps(pages[0]) + "\n" + json.dumps(pages[1]) + "\n")):
            with self.subTest(label):
                calls = []
                response = GhResult(0, output, "")
                with mock.patch.object(inspect_pr_checks, "run_gh_command", lambda args, cwd: calls.append(list(args)) or response):
                    self.assertEqual(inspect_pr_checks.fetch_annotations("5", Path("."), "owner/repo"), (expected, ""))
                self.assertEqual(calls, [["api", "--paginate", "/repos/owner/repo/check-runs/5/annotations?per_page=100"]])

    def test_job_log_with_escape_sequences_is_fetched_again_and_cleaned(self):
        refusal = "the response contains terminal escape sequences; pass --allow-escape-sequences"

        def run(args, cwd):
            if "--allow-escape-sequences" in args:
                return 0, b"\x1b[31mFAIL\x1b[0m suite", ""
            return 1, b"", refusal

        with mock.patch.object(inspect_pr_checks, "run_gh_command_raw", run):
            self.assertEqual(inspect_pr_checks.fetch_job_log("5", Path("."), "owner/repo"), ("FAIL suite", ""))

    def test_every_terminal_escape_form_is_removed_from_a_job_log(self):
        cases = {
            "color": (b"\x1b[1;31mFAIL\x1b[0m suite", b"FAIL suite"),
            "title ended by BEL": (b"\x1b]0;title\x07FAIL", b"FAIL"),
            "hyperlink ended by ST": (b"\x1b]8;;https://example.com\x1b\\link\x1b]8;;\x1b\\ end", b"link end"),
            "unterminated title": (b"\x1b]0;title\nFAIL", b"0;title\nFAIL"),
            "device control": (b"\x1bPpayload\x1b\\FAIL", b"FAIL"),
            "charset and reset": (b"\x1b(B\x1bcFAIL", b"FAIL"),
            "lone escape": (b"FAIL\x1b", b"FAIL"),
        }
        for name, (raw, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(inspect_pr_checks.TERMINAL_ESCAPE.sub(b"", raw), expected)

    def test_a_job_log_retry_that_fails_reports_its_own_error(self):
        answers = [(1, b"", "pass --allow-escape-sequences"), (1, b"", "HTTP 502")]
        with mock.patch.object(inspect_pr_checks, "run_gh_command_raw", side_effect=answers):
            self.assertEqual(inspect_pr_checks.fetch_job_log("5", Path("."), "owner/repo"), ("", "HTTP 502"))

    def test_an_unrelated_job_log_failure_is_not_retried(self):
        with mock.patch.object(inspect_pr_checks, "run_gh_command_raw", return_value=(1, b"", "HTTP 404")) as run:
            self.assertEqual(inspect_pr_checks.fetch_job_log("5", Path("."), "owner/repo"), ("", "HTTP 404"))
        run.assert_called_once()

    def test_an_enterprise_host_is_kept_for_gh(self):
        self.assertEqual(inspect_pr_checks.repo_from_url("https://GitHub.com/owner/repo/pull/12"), "owner/repo")
        self.assertEqual(inspect_pr_checks.repo_from_url("https://ghe.example.com/owner/repo/pull/12"), "ghe.example.com/owner/repo")
        fake = FakeGh([check("tests", "SUCCESS", "pass")])
        fake.url = "https://ghe.example.com/owner/repo/pull/12"
        code, report = self.report(fake)
        self.assertEqual((code, report["repository"]), (0, "ghe.example.com/owner/repo"))
        self.assertEqual(fake.calls[-1][-2:], ["-R", "ghe.example.com/owner/repo"])
        calls = []
        with mock.patch.object(inspect_pr_checks, "run_gh_command_raw", lambda args, cwd: calls.append(list(args)) or (0, b"log", "")):
            self.assertEqual(inspect_pr_checks.fetch_job_log("5", Path("."), "ghe.example.com/owner/repo"), ("log", ""))
            self.assertEqual(inspect_pr_checks.fetch_job_log("5", Path("."), "owner/repo"), ("log", ""))
        self.assertEqual(calls, [
            ["api", "--hostname", "ghe.example.com", "/repos/owner/repo/actions/jobs/5/logs"],
            ["api", "/repos/owner/repo/actions/jobs/5/logs"],
        ])

    def test_exit_codes_and_json_output(self):
        cases = (
            ([check("tests", "SUCCESS", "pass"), check("docs", "SKIPPED", "skipping")], 0, {"failing": 0, "pending": 0, "passing": 1, "skipped": 1}),
            ([check("tests", "FAILURE", "fail", 101, 201), check("deploy", "FAILURE", "fail")], 1, {"failing": 2, "pending": 0, "passing": 0, "skipped": 0}),
            ([check("tests", "IN_PROGRESS", "pending", 101, 201)], 1, {"failing": 0, "pending": 1, "passing": 0, "skipped": 0}),
            ([], 1, {"failing": 0, "pending": 0, "passing": 0, "skipped": 0}),
            ([check("docs", "SKIPPED", "skipping"), check("deploy", "NEUTRAL", "skipping")], 1, {"failing": 0, "pending": 0, "passing": 0, "skipped": 2}),
        )
        for checks, expected, counts in cases:
            with self.subTest(counts=counts):
                code, report = self.report(FakeGh(checks))
                self.assertEqual((code, report["counts"]), (expected, counts))
                self.assertEqual((report["pr"], report["head"]), ("12", HEAD))
        _, report = self.report(FakeGh([check("tests", "IN_PROGRESS", "pending", 101, 201), check("deploy", "FAILURE", "fail")]))
        self.assertEqual(report["pending"], [{"name": "tests", "state": "IN_PROGRESS", "workflow": "CI", "detailsUrl": RUN_URL.format(run=101, job=201)}])
        self.assertEqual(report["results"][0]["status"], "external")
        fake = FakeGh([])
        fake.auth_exit = 1
        self.assertEqual(self.run_main(fake)[0], 2)
        fake = FakeGh([])
        fake.pr_exit = 1
        code, _, stderr = self.run_main(fake)
        self.assertEqual(code, 2)
        self.assertIn("no pull requests found", stderr)
        self.assertEqual(self.run_main(FakeGh([]), gh_installed=False)[0], 2)
        with mock.patch.object(inspect_pr_checks, "find_git_root", return_value=None), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(inspect_pr_checks.main([]), 2)
        with mock.patch.object(inspect_pr_checks, "run_gh_command", FakeGh([check("docs", "SKIPPED", "skipping")])), \
                mock.patch.object(inspect_pr_checks, "find_git_root", return_value=Path(".")), \
                mock.patch.object(inspect_pr_checks, "which", return_value="gh"), \
                contextlib.redirect_stdout(io.StringIO()) as text:
            self.assertEqual(inspect_pr_checks.main([]), 1)
        self.assertIn("Every check was skipped", text.getvalue())


if __name__ == "__main__":
    unittest.main()
