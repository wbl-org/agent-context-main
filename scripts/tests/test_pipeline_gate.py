import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pipeline_gate

REGRESSION = "regression-finder a..b: REGRESSION: NONE"
REVIEW = "independent review of abc: VERDICT: APPROVE"
TESTS = "python -m unittest scripts.tests.test_x: 4 tests OK"


def record(validation=(REGRESSION, REVIEW, TESTS), **changes):
    base = {
        "repositoryStatus": "repository-complete",
        "commitsCreated": ["a" * 40],
        "sourceSnapshot": {"reviewIdentity": None},
        "validation": list(validation),
        "limitations": [],
    }
    base.update(changes)
    return base


def gates(value):
    return [error.split(" has")[0].removeprefix("pipeline gate ") for error in pipeline_gate.gate_errors(value)]


class GateTests(unittest.TestCase):
    def test_complete_record_passes(self):
        self.assertEqual(gates(record()), [])

    def test_out_of_scope_records_pass(self):
        for changes in ({"repositoryStatus": "partial"}, {"commitsCreated": []}, {"commitsCreated": None}):
            with self.subTest(changes=changes):
                self.assertEqual(gates(record(validation=(), **changes)), [])
        self.assertEqual(pipeline_gate.gate_errors("not a record"), [])

    def test_missing_regression_names_the_line_to_add(self):
        errors = pipeline_gate.gate_errors(record(validation=(REVIEW, TESTS)))
        self.assertEqual(len(errors), 1)
        self.assertIn("regression-finder <range>: REGRESSION: NONE", errors[0])
        self.assertIn("pipeline gate regression waived", errors[0])

    def test_regression_verdicts(self):
        cases = {
            "regression-finder: REGRESSION: INCOMPLETE": [],
            "regression-finder pass 1: REGRESSION: FOUND": ["regression"],
            "regression-finder: REGRESSION: FOUND (x) -> fixed in abc": [],
            "regression-finder: exempt (prose only, no executable consumer)": [],
            "regression-finder: exempt ()": ["regression"],
            "regression-finder (subagent) — passed — pass 1 FOUND, pass 2 NONE": [],
            "regression-finder: REGRESSION: none": [],
            "regression-finder: REGRESSION: found": ["regression"],
            "regression-finder: none of the callers changed": ["regression"],
            "regression-finder: exempt (<reason>)": ["regression"],
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(gates(record(validation=(line, REVIEW, TESTS))), expected)

    def test_an_unfixed_regression_is_not_fixed(self):
        for line in (
            "regression-finder: REGRESSION: FOUND, unfixed",
            "regression-finder: REGRESSION: FOUND, not fixed",
            "regression-finder: REGRESSION: FOUND, not yet fixed",
        ):
            with self.subTest(line=line):
                self.assertEqual(gates(record(validation=(line, REVIEW, TESTS))), ["regression"])

    def test_a_review_that_cannot_approve_is_no_review(self):
        for line in ("review: requests changes, cannot approve", "review: can't approve yet", "review: unable to approve"):
            with self.subTest(line=line):
                self.assertEqual(gates(record(validation=(REGRESSION, TESTS, line))), ["review"])

    def test_a_failure_next_to_a_pass_fails_the_tests(self):
        for line in ("pytest: 10 passed; test_x FAILED", "pytest FAILED, 5 passed", "pytest: 5 passed, failing test_a"):
            with self.subTest(line=line):
                self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, line))), ["tests"])
        self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, "pytest: 0 failed, 5 passed"))), [])

    def test_a_failure_before_the_fix_is_history(self):
        for line in (
            "tests passed; the failing-case tests were added and pass",
            "tests: 12 passed; earlier failures were fixed",
            "python -m unittest scripts.tests.test_x: passed (53 tests; the target test failed before the fix)",
        ):
            with self.subTest(line=line):
                self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, line))), [])
        for line in (
            "pytest: 5 passed, failing test_a; it failed before the fix too",
            "pytest: 3 failed before the fix, 2 failed after",
            "pytest: 5 passed; the previous failure persists",
            "pytest: 5 passed; failing-tests remain unresolved",
        ):
            with self.subTest(line=line):
                self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, line))), ["tests"])

    def test_latest_regression_line_decides(self):
        lines = ("regression-finder 1: REGRESSION: NONE", "regression-finder 2: REGRESSION: FOUND", REVIEW, TESTS)
        self.assertEqual(gates(record(validation=lines)), ["regression"])

    def test_review_from_identity_or_validation(self):
        self.assertEqual(gates(record(validation=(REGRESSION, TESTS))), ["review"])
        identity = record(validation=(REGRESSION, TESTS), sourceSnapshot={"reviewIdentity": "pr-reviewer iteration 1 Approved at abc"})
        self.assertEqual(gates(identity), [])
        self.assertEqual(gates(record(validation=(REGRESSION, TESTS, "review requested"))), ["review"])

    def test_a_refused_or_pending_approval_is_no_review(self):
        for line in (
            "review: VERDICT: REQUEST_CHANGES, not approved",
            "review: REQUEST_CHANGES; approval pending",
            "pr-reviewer: changes requested, approval withheld",
            "review: no approval needed",
            "review: approval not required",
            "review: approval withdrawn",
            "review: approval has been withdrawn",
            "review: disapproved",
        ):
            with self.subTest(line=line):
                self.assertEqual(gates(record(validation=(REGRESSION, TESTS, line))), ["review"])
        withheld = record(validation=(REGRESSION, TESTS), sourceSnapshot={"reviewIdentity": "pr-reviewer: approval withheld"})
        self.assertEqual(gates(withheld), ["review"])
        for later in (
            "pr-reviewer iteration 1: REQUEST_CHANGES; iteration 2: Approved",
            "independent review: REQUEST_CHANGES on abc, then VERDICT: APPROVE on def",
            "review: approved not blocking",
            "review: VERDICT: APPROVE not a blocker",
            "review: approved, pending merge",
            "review: VERDICT: APPROVE; unapproved drafts earlier",
            "review: VERDICT: APPROVE (approval not required for docs)",
        ):
            with self.subTest(later=later):
                self.assertEqual(gates(record(validation=(REGRESSION, TESTS, later))), [])

    def test_an_approval_revoked_later_in_the_same_line_still_counts(self):
        for line in (
            "review: VERDICT: APPROVE; approval was revoked",
            "review: approved, later approval revoked",
        ):
            with self.subTest(line=line):
                self.assertEqual(gates(record(validation=(REGRESSION, TESTS, line))), [])

    def test_a_request_for_changes_after_the_last_approval_withdraws_it(self):
        for line in (
            "review: approved at first, then requested changes",
            "review: VERDICT: APPROVE; later REQUEST_CHANGES",
            "review: APPROVE, then changes requested",
            "review: APPROVE, then REQUEST_CHANGES first for #9",
            "review: APPROVE, but round 1.0 REQUEST_CHANGES",
            "review: APPROVE; subsequently v1-0 REQUEST_CHANGES",
            "review: no longer approved",
            "review: approved, then changes were requested",
            "review: APPROVE, later REQUEST-CHANGES",
            "review: APPROVE, then REQUEST_CHANGES not fixed",
            "review: APPROVE, then REQUEST_CHANGES: not yet addressed",
            "review: APPROVE, then requested changes were not fixed",
            "review: APPROVE, then changes requested, none fixed",
            "review: APPROVE, then REQUEST_CHANGES: the author never addressed",
            "review: APPROVE, then REQUEST_CHANGES: nothing resolved",
            "review: APPROVE, then REQUEST_CHANGES: fixed? no",
            "review: APPROVE, then REQUEST_CHANGES fixed? no",
            "review: APPROVE, then REQUEST_CHANGES fixed: no",
            "review: APPROVE, then REQUEST_CHANGES was fixed not",
            "review: APPROVE, then REQUEST_CHANGES fixed in part",
            "review: APPROVE, then REQUEST_CHANGES fixed - no",
            "review: APPROVE, then REQUEST_CHANGES fixed; no",
            "review: APPROVE, then REQUEST_CHANGES fixed (no)",
            "review: APPROVE, then REQUEST_CHANGES fixed, in part",
            "review: APPROVE, then REQUEST_CHANGES (fixed)",
            "review: APPROVE; later requested changes were fixed",
        ):
            with self.subTest(line=line):
                self.assertEqual(gates(record(validation=(REGRESSION, TESTS, line))), ["review"])
        for line in (
            "review: APPROVE; prior review requested changes",
            "review: VERDICT: APPROVE after 2 REQUEST_CHANGES",
            "review: approved; the earlier reviewer at abc requested changes",
            "review: VERDICT: APPROVE for all ranges; REQUEST_CHANGES first for #172, fixed and re-reviewed",
            "review: VERDICT: APPROVE; no changes requested",
            "review: APPROVE, no requested changes",
            "review: APPROVE; 0 REQUEST_CHANGES",
            "review: APPROVE; REQUEST_CHANGES: none",
            "review: approved; without requested changes",
            "review: approved after two rounds of requested changes",
            "review: APPROVE; no further changes requested",
            "review: APPROVE; without any requested changes",
            "review: APPROVE; no one requested changes",
            "review: APPROVE; then no open or outstanding changes requested",
            "review: APPROVE, later REQUEST_CHANGES: none",
            "review: (Approved) at 3; previous 2 (Changes requested)",
            "review: APPROVE (the first, on 45fcc80c, REQUEST_CHANGES fixed)",
            "review: light Approved at a, full Changes requested at b",
            "review: APPROVE (review 13); reviews 1-12 REQUEST_CHANGES, each fixed",
            "review: REQUEST_CHANGES at 1, then fixed, then APPROVE at 2",
        ):
            with self.subTest(line=line):
                self.assertEqual(gates(record(validation=(REGRESSION, TESTS, line))), [])

    def test_one_line_can_carry_several_gates(self):
        self.assertEqual(gates(record(validation=("regression-finder: NONE; tests OK; review VERDICT: APPROVE",))), [])
        self.assertEqual(gates(record(validation=("regression-finder: NONE; needs-test cases: 2", REVIEW))), ["tests"])
        self.assertEqual(gates(record(validation=(REGRESSION, "review: APPROVE | pytest ok"))), [])
        self.assertEqual(gates(record(validation=(REGRESSION, "tests: ok", "review: approval pending"))), ["review"])
        self.assertEqual(gates(record(validation=("regression-finder: regression: found, fixed in abc", REVIEW, TESTS))), [])

    def test_tests_need_a_run_check_other_than_the_gate_lines(self):
        self.assertEqual(gates(record(validation=(REGRESSION, REVIEW))), ["tests"])
        self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, "npm test: not-run (no runner)"))), ["tests"])
        self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, "npm run check: failed"))), ["tests"])
        self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, "run_checks.py: valid, no failed check"))), [])
        self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, "tests: exempt (documentation only)"))), [])
        for line in (
            "no tests were run",
            "tests not executed",
            "Tests: 3 failed, 50 passed",
            "git diff --check clean",
            "tests: exempt (<reason>)",
            "tests: pending",
            "tests: TBD",
            "pytest — pending",
            "tests: pending (CI)",
            "tests - pending",
            "tests: exempt (reason)",
            "tests: passed (pending)",
            "pytest ok (TBD).",
        ):
            with self.subTest(line=line):
                self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, line))), ["tests"])
        for entry in (
            {"command": "npm test", "status": "pending"},
            {"status": "tbd", "command": "pytest"},
            {"command": "pytest", "status": "exempt"},
            {"command": "pytest", "status": "passed", "result": "pending"},
        ):
            with self.subTest(entry=entry):
                self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, entry))), ["tests"])
        for passing in (
            {"command": "pytest", "status": "passed", "details": "pending review"},
            {"command": "pytest", "status": "Passed", "note": "tests: pending docs"},
            {"command": "pytest", "details": "status: pending docs", "status": "passed"},
            "pytest passed; status pending review",
            "unit tests passed (pending CI)",
        ):
            with self.subTest(passing=passing):
                self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, passing))), [])
        for line in ("unittest 12 OK; 2 pending follow-ups", "pytest 40 passed (pending-state tests)"):
            with self.subTest(line=line):
                self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, line))), [])
        self.assertEqual(gates(record(validation=("regression-finder: ok; todo follow-ups", REVIEW, TESTS))), [])
        self.assertEqual(gates(record(validation=("regression-finder: passed - todo", REVIEW, TESTS))), ["regression"])

    def test_a_reported_failure_or_a_line_without_a_result_fails_the_tests(self):
        for entry in (
            "npm test · status: fail",
            "npm test: FAIL",
            "pytest: exit code 1",
            "tests: pytest",
            "npm test: fails",
            "FAIL src/table.test.tsx",
            "tests: not applicable",
            "tests: not applicable (<reason>)",
            "npm test · status: error",
            "pytest: error",
            "vitest exit status 2",
            {"command": "npm test", "exitCode": 1},
            {"command": "npm test", "status": "error"},
        ):
            with self.subTest(entry=entry):
                self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, entry))), ["tests"])

    def test_a_pass_needs_a_result_that_says_so(self):
        for entry in (
            "Node 14 webpack dev build: exit 0, no ERROR",
            "npm run lint:colors locally: exit 0 (palette up to date)",
            "searchEnterRowClick.test.tsx 9/9 at 0f0726033466; 5/9 fail with the old truthiness guard",
            "npx eslint tests/a.test.ts: 0 errors, 305 pre-existing style warnings",
            "CI on the head: checks (run 1) and tests (run 2) succeeded",
            "TypeScript e2e check clean",
            "Regression tests seen failing before the fix and passing after",
            "tSQLt UT_Collect_Setup on the local database: 22/22 at 62228af922",
            "npx tsc --noEmit tests/a.test.ts: no error reported for the file",
            "python -m unittest scripts.tests.test_x · 50 tests; the new test fails with the fix reverted · status: passed",
            "claude plugin test x: 4 pass 4 fail before; 8 pass 0 fail at 8657e39f",
            "tests: not applicable, documentation text only",
            "tests: not applicable (documentation only)",
            {"command": "npm test", "exitCode": 0},
            {"command": "npm test", "exitCode": 0, "failed": 0, "skipped": 0},
            "tSQLt: 12 PASS, 0 FAIL",
            "npm test: exit 0; FAIL: 0",
            "pytest: 40 passed (PASS/FAIL table)",
            "vitest: error, empty and loading states, 12 passed",
            "tests: fail, retry and success paths passed",
            "npm test: exit 0, 0 failed",
            "instruction_rule_ledger.py check: errors []",
            {"command": "validate-web-config.ps1", "details": "5 negative variants fail with exit 1", "status": "passed"},
            {"command": "validate-web-config.ps1", "details": "5 negative variants fail with exit 1", "status": "passed (5/5)"},
            "npm test: 12 passed, no FAIL lines",
            "npm test: exit 0.",
            "lint: errors: 0.",
            "npm test: 12 passed; FAIL: 0.",
            "npm run build exits 0",
            "jest: 12 passed; exited with code 0",
            "npm test: the base check did not pass before the fix; 9/9 now",
            "tsc --noEmit: exit 0 passed",
            "dotnet test: Failed:     0 Passed:    42",
            "pytest: skipped 0 passed 40",
            "unit tests: errors 0 passing",
            {"command": "plugin test", "details": "30 pass; the new tests failed before the fix (24 pass, 2 fail)", "status": "passed"},
            "python -m unittest: 27 tests OK; exactly 2 fail against the phase 6b checker",
            "test_mods.py: 54 tests OK; the new tests fail 7 and error 3 against the old implementation",
            "plugin test: 4 pass 4 fail at c7202c7d (reproduces #140), 8 pass 0 fail at 473ce040",
            "npm test: 12 passed, TP-3 fails closed on a missing file",
            "npm test: 42 passed; an expired token is not valid",
            "trigger eval test · passed: 197 · the first draft could not pass the pre-push gate",
            {"name": "tests: exempt (prose only)", "count": 1},
            "tests: exempt (docs · no code)",
            "pytest: 30 passed; before the fix, 2 fail",
            "tests: 40 passed; a record that does not pass validation is refused",
            "tests: 40 passed; a tree that is not clean is refused",
            "tests: 40 passed; the gate now refuses runs that never passed",
            "pytest: exit code: 0 passed",
            "tests: exit=0 passed",
            "pytest 12 passed; the CLI exits 2 on a missing file",
            "npm test: passed (exits 1 on a bad input, as expected)",
            {"command": "pytest", "passed": 12, "failed": 0},
            "npm test: 12 passed; the gate is fail-closed",
            "npm test: 12 passed; the FAIL-FAST option is covered",
            "npm test: 12 passed, exit-2-usage.test.ts included",
            {"name": "closure test: OK at the head, FAIL at the base", "status": "passed"},
            {"command": "npm test", "details": "the old code reports: fail; the new code passes", "status": "passed"},
            {"command": "plugin test", "status": "passed", "result": "30 pass; two tests failed before the fix (24 pass, 2 fail)"},
            {"command": "npm test", "details": "a bad input gives exit 1", "status": "passed", "result": "12 passed"},
            {"command": "npm test", "details": "a bad input gives exit 1", "result": "12 passed", "status": "passed"},
            {"command": "x.ps1 tests", "details": "5 variants fail with exit 1", "status": "passed", "result": "5/5"},
            "node --test: 0 pass 3 fail at the base; 3 pass 0 fail at the head",
            {"command": "npm test", "passing": 12, "failing": 0}, "tsc: clean.", "node --test: ℹ pass 8 ℹ fail 0",
            {"command": "npm test", "pass": 10, "fail": 0}, {"command": "npm test", "exitCode": "0"},
            "bun test: 10 pass 0 fail", "node --test: pass 8 fail 0", "node --test: pass 8, fail 0", "node --test: 0 fail, 10 pass", "node --test: 10 pass · 0 fail",
            "Reviewer targeted run: test_eslint_changed_files.py and test_x.py, 38 passed, 1 skipped",
        ):
            with self.subTest(entry=entry):
                self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, entry))), [])
        for line in (
            "tSQLt UT_Collect: 21/22", "Backend Vitest 604/605", "pytest: 3 errors", "tSQLt: 11 PASS, 1 FAIL", "npm test: 10 passed, exit 1",
            "tests: 10 pass, 2 fail", "node --test: # pass 8, # fail 2", "tests: 10 passed; jest exited with code 1",
            {"command": "npm test", "status": "error", "result": "12 passed"}, {"command": "npm test", "status": "fail", "result": "12 passed"},
            "npm test did not pass", "tests: not ok", "npm run build was not clean", "pytest: 0 passed", "npm run build: error 0x80070005",
            {"command": "npm test", "details": "passed (pending)", "durationMs": 5},
            {"command": "npm test", "exitCode": 1, "status": "passed"}, {"command": "npm test", "exit_code": -1, "status": "passed"},
            {"command": "npm test", "failed": 2, "status": "passed"}, {"command": "npm test", "status": "failed", "result": "passed"},
            "npm test: exit code 1 (expected 0)", "npm test: 12 passed; exit 1 on a clean checkout",
            "npm test: 12 passed before the rebase, exit code 1 now", "npm test: ran against staging, exit code 2",
            "implementation-tester verdict: partial, no failed case", "lint runs until-clean", "tests: not-ok",
            "e2e tests against localhost: 10 pass 2 fail", "vitest run before push: 10 pass 2 fail", "pytest · 0 passed",
            "npm test; 0 passed", {"command": "pytest", "summary": "0 passed"}, {"command": "pytest", "passed": 0},
            {"command": "plugin test", "status": "passed", "result": "failed before the fix (24 pass, 2 fail); now 25 pass, 1 fail"},
            {"command": "npm test", "status": "passed", "result": "exit 1"}, {"command": "npm test", "pass": 10, "fail": 2},
            {"command": "node --test", "result": "pass 8, fail 2"}, {"command": "npm test", "status": "passed, exit 1"},
            {"command": "npm test", "result": "ok; exited with code 1"}, {"command": "npm test", "status": "passed: 11, FAIL: 1"},
            {"command": "npm test", "status": "10 pass, 2 fail", "result": "10 pass, 0 fail"},
            "pytest: 0 passed, 0 failed", {"command": "npm test", "passed": 0, "failed": 0},
            "node --test: pass 0, fail 0", "bun test: 10 pass, 1 skip, 2 fail", "node --test: ℹ pass 8 ℹ fail 2",
            "npm test: 10 pass (2 fail)", "pytest on a clean checkout", "npm run build:clean",
            "node --test: pass 0 fail 3", "node --test: pass 8, fail 2", "node --test: 2 fail, 10 pass", "node --test: 10 pass · 2 fail",
            {"command": "npm test", "exitCode": "1", "status": "passed"},
            "npm test skipped: needs a clean database", "e2e tests skipped, the server did not start successfully",
            "e2e tests skipped: no errors", "integration tests skipped (exit 0)", "tests: 5/5 skipped",
            "tests: skipped until the build succeeds", "integration tests: 12 skipped, exit 0",
            "test_eslint_changed_files.py", "TEST_ACCOUNTS.md merged: passed", "test_x.py: 1 failed, 38 passed",
            "pytest exited with code 1", "npm test: the suite is not green; test_a fails as it did before this change",
        ):
            with self.subTest(line=line):
                self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, line))), ["tests"])

    def test_a_failing_status_or_result_value_is_refused_in_any_order(self):
        for value in ("pass 8, fail 2", "exit 1", "ok; exited with code 1", "passed: 11, FAIL: 1", "fail", "error", "skipped"):
            for entry in (
                {"command": "npm test", "result": value, "status": "passed"},
                {"command": "npm test", "status": "passed", "result": value},
                {"command": "npm test", "result": value},
                {"command": "npm test", "status": value},
            ):
                with self.subTest(entry=entry):
                    self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, entry))), ["tests"])

    def test_a_zero_count_is_no_approval_and_no_regression_result(self):
        review = pipeline_gate._lines([{"command": "review subagent", "approved": 0}])
        self.assertFalse(pipeline_gate.review_passed({}, review))
        regression = pipeline_gate._lines([{"command": "regression-finder", "passed": 0}])
        self.assertFalse(pipeline_gate.regression_passed(regression))

    def test_a_zero_count_written_any_way_is_no_result(self):
        for entry in ({"command": "review", "approval": 0}, {"command": "review", "approved": 0.0}):
            with self.subTest(entry=entry):
                self.assertFalse(pipeline_gate.review_passed({}, pipeline_gate._lines([entry])))
        regression = pipeline_gate._lines([{"command": "regression-finder", "passed": 0.0}])
        self.assertFalse(pipeline_gate.regression_passed(regression))

    def test_skipped_counts_and_full_dates_do_not_make_a_partial_pass(self):
        for entry in (
            {"command": "npm test", "result": "3/4 passed", "skipped": 1},
            "npm test: 3/4 passed, skipped 1",
            "npm test: 3/4 passed, 1 todo",
            "npm test: 2/4 passed, 1 skipped, 1 todo",
            "tests passed 12/25/2026",
        ):
            with self.subTest(entry=entry):
                self.assertTrue(pipeline_gate.tests_passed(pipeline_gate._lines([entry])))
        for entry in (
            {"command": "npm test", "result": "2/4 passed", "skipped": 1},
            "npm test: 2/4 passed, skipped 1",
            {"command": "npm test", "result": "0/4 passed", "skipped": 4},
            "npm test: 0/4 passed, 4 skipped",
            "npm test: passed 0/4, 4 todo",
            "npm test: 0/4 ok, 4 skipped",
            "npm test: 0 of 4 passed, 4 skipped",
            {"command": "npm test", "result": "0 of 4 tests passed", "skipped": 4},
            {"command": "npm test", "result": "2/4 passed, 1 skipped", "skipped": 1},
            "npm test: 2/4 passed, 1 skipped, skipped: 1",
            "npm test: 2/4 passed, 1 skipped (skipped 1)",
            {"command": "npm test", "result": "3/4 passed", "details": "e2e 3/4 passed", "skipped": 1},
            {"command": "npm test", "passed": 0.0},
        ):
            with self.subTest(entry=entry):
                self.assertFalse(pipeline_gate.tests_passed(pipeline_gate._lines([entry])))

    def test_no_passing_test_partial_counts_and_bare_fail_counts_fail_the_tests(self):
        for entry in (
            "pytest: 0 passed, 0 errors",
            {"command": "npm test", "passed": 0, "exitCode": 0},
            {"command": "npm test", "status": "passed", "result": "2 fail"},
            {"command": "npm test", "status": "passed", "result": "fail 2"},
            "npm test: 10 pass, 1 todo, 2 fail",
            "tSQLt: 21/22 passed",
            "pytest: 0 failed 0 passed",
            "pytest: 0 failures 0 passing",
            "pytest: 0 tests passed, 0 errors",
            "tSQLt: 21/22 tests passed",
            "tSQLt: passed 21/22",
            {"command": "npm test", "status": "passed", "result": "2 fail, 1 todo"},
        ):
            with self.subTest(entry=entry):
                self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, entry))), ["tests"])

    def test_complete_counts_still_pass_the_tests(self):
        for entry in (
            "tSQLt: 22/22 passed",
            "npm test: 10 pass, 1 todo, 0 fail",
            "pytest: 3 passed, 0 errors",
            "pytest: failed before the fix (21/22 passed), now 22/22 passed",
            "pytest: 21/22 passed before the fix, 22/22 passed after",
            "tSQLt: 3/4 passed, 1 skipped",
            "npm test shard 1/4 passed",
            "lint passed: 0 errors",
            "tests passed 0 failures",
            "npm test passed: 0 failures",
            "tests passed 0 mismatches",
            "tsc passed 0 type errors",
            "tests passed 21/22, 1 skipped",
            "tests passed 21/22 before the fix, 22/22 passed after",
            "npm test on Node 20/22 passed",
            "npm test step 1/3 passed",
            "dotnet build passed 0 errors",
        ):
            with self.subTest(entry=entry):
                self.assertEqual(gates(record(validation=(REGRESSION, REVIEW, entry))), [])

    def test_object_entries_are_read(self):
        lines = (
            {"command": "regression-finder (subagent)", "status": "passed", "details": "REGRESSION: NONE"},
            {"check": "independent review", "result": "passed", "evidence": "VERDICT: APPROVE"},
            {"command": "npx vitest run", "status": "passed", "head": "c" * 40},
        )
        self.assertEqual(gates(record(validation=lines)), [])
        failed = ({"command": "npx vitest run", "status": "failed"}, REGRESSION, REVIEW)
        self.assertEqual(gates(record(validation=failed)), ["tests"])

    def test_waiver_satisfies_its_gate_only(self):
        waived = record(validation=(), limitations=["pipeline gate review waived: reviewed in the PR by a person"])
        self.assertEqual(gates(waived), ["regression", "tests"])
        for reason in ("", "<reason>"):
            empty = record(validation=(), limitations=[f"pipeline gate review waived: {reason}"])
            self.assertEqual(gates(empty), ["regression", "review", "tests"])


class CliTests(unittest.TestCase):
    def run_cli(self, *paths):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            status = pipeline_gate.main([str(path) for path in paths])
        return status, output.getvalue()

    def test_exit_codes(self):
        with tempfile.TemporaryDirectory() as directory:
            good, bad = Path(directory, "good.json"), Path(directory, "bad.json")
            good.write_text(json.dumps(record()), encoding="utf-8")
            bad.write_text(json.dumps(record(validation=())), encoding="utf-8")
            self.assertEqual(self.run_cli(good)[0], 0)
            status, output = self.run_cli(good, bad)
            self.assertEqual(status, 1)
            self.assertEqual(len(json.loads(output)[1]["errors"]), 3)
            self.assertEqual(self.run_cli(Path(directory, "missing.json"))[0], 2)


if __name__ == "__main__":
    unittest.main()
