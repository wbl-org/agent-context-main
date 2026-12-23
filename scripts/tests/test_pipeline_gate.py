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
