from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import compute_test_verdict
from compute_test_verdict import LedgerError, compute

HEAD = "a" * 40


def case(identifier: str) -> dict:
    return {
        "id": identifier,
        "priority": "high",
        "layer": "API",
        "automation": "existing: orders.spec.ts",
        "requirement_or_risk": "orders keep their currency",
        "preconditions": [],
        "test_data": "seeded order 42",
        "steps": ["GET /orders/42"],
        "expected_result": "currency is EUR",
        "environment": [],
        "source_evidence": "acceptance criterion 2",
        "status": "remaining",
    }


def handoff(**overrides: object) -> dict:
    return {
        "run_id": "20260930T010000Z-orders",
        "target": "owner/repo#12",
        "current_change_identity": HEAD,
        "planner_status": "ready",
        "remaining_test_ids": ["TP-001", "TP-002"],
        "cases": [case("TP-001"), case("TP-002")],
        "environment_prerequisites": [],
        "data_prerequisites": [],
        "known_failures": [],
        "interaction_groups": [],
        "already_verified_summary": [{"id": "TP-004", "evidence": "CI run on the same head"}],
        "blocked_cases": [],
        "freshness_requirements": ["pull request head"],
        **overrides,
    }


def entry(identifier: str, outcome: str = "passed", evidence: object = "assertion log") -> dict:
    return {"id": identifier, "outcome": outcome, "evidence": evidence}


def ledger(*entries: dict, **overrides: object) -> dict:
    return {
        "tested_change_identity": HEAD,
        "final_change_identity": HEAD,
        "cleanup_status": "succeeded",
        "eslint": {"status": "passed", "evidence": "eslint 9.12.0 on 3 changed files, 0 errors"},
        "entries": list(entries) or [entry("TP-001"), entry("TP-002")],
        **overrides,
    }


class ComputeTestVerdictTests(unittest.TestCase):
    def test_every_case_passed_gives_passed(self):
        for cleanup in ("succeeded", "not-required"):
            with self.subTest(cleanup=cleanup):
                result = compute(handoff(), ledger(cleanup_status=cleanup))
                self.assertEqual((result["verdict"], result["reasons"]), ("passed", []))
                self.assertEqual(result["cases"]["passed"], ["TP-001", "TP-002"])

    def test_a_failed_case_wins_over_missing_ones(self):
        result = compute(handoff(blocked_cases=[{"id": "TP-003", "blocker": "no credentials"}]), ledger(entry("TP-002", "failed")))
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual(result["reasons"][0], "failed: TP-002")
        self.assertIn("no ledger entry: TP-001", result["reasons"])
        self.assertIn("blocked by the planner: TP-003", result["reasons"])

    def test_incomplete_coverage_gives_partial(self):
        cases = (
            (handoff(), ledger(entry("TP-001")), "no ledger entry: TP-002"),
            (handoff(), ledger(entry("TP-001"), entry("TP-002", "not-executed")), "not executed: TP-002"),
            (handoff(), ledger(entry("TP-001"), entry("TP-002", "blocked")), "blocked during testing: TP-002"),
            (handoff(), ledger(entry("TP-001"), entry("TP-002", "insufficient")), "insufficient evidence: TP-002"),
            (handoff(), ledger(entry("TP-001"), entry("TP-002", evidence="")), "insufficient evidence: TP-002"),
            (handoff(), ledger(entry("TP-001"), entry("TP-002", evidence="  ")), "insufficient evidence: TP-002"),
            (handoff(), ledger(entry("TP-001"), entry("TP-002", evidence=[])), "insufficient evidence: TP-002"),
            (handoff(), ledger(entry("TP-001"), entry("TP-002", evidence=True)), "insufficient evidence: TP-002"),
            (handoff(), ledger(entry("TP-001"), entry("TP-002", evidence=["", " "])), "insufficient evidence: TP-002"),
            (handoff(), ledger(entry("TP-001"), entry("TP-002", evidence={"log": "", "runs": [None]})), "insufficient evidence: TP-002"),
            (handoff(), ledger(entry("TP-001", "insufficient"), entry("TP-002", "blocked")), "blocked during testing: TP-002"),
            (handoff(planner_status="partial"), ledger(), "the planner status is partial"),
            (handoff(blocked_cases=[{"id": "TP-003", "blocker": "no credentials"}]), ledger(), "blocked by the planner: TP-003"),
            (handoff(), ledger(cleanup_status="failed"), "cleanup failed"),
            (handoff(), ledger(cleanup_status="incomplete"), "cleanup incomplete"),
        )
        for plan, record, reason in cases:
            with self.subTest(reason=reason):
                result = compute(plan, record)
                self.assertEqual(result["verdict"], "partial")
                self.assertIn(reason, result["reasons"])

    def test_unusable_handoff_or_moved_identity_gives_blocked(self):
        other = "b" * 40
        cases = (
            (handoff(planner_status="blocked"), ledger(), None, "the planner reported blocked"),
            (handoff(current_change_identity=other), ledger(), None, "the handoff was planned for another change identity"),
            (handoff(), ledger(), other, "the handoff was planned for another change identity"),
            (handoff(), ledger(final_change_identity=other), other, "the change identity moved after testing; a new planner handoff is needed"),
            (handoff(current_change_identity=other), ledger(), other, "the current change identity is not the tested one; a new planner handoff is needed"),
            (handoff(remaining_test_ids=["TP-001"]), ledger(entry("TP-001"), entry("TP-002", "failed")), None, "the handoff is invalid: case TP-002 is not in remaining_test_ids"),
        )
        for plan, record, current, reason in cases:
            with self.subTest(reason=reason):
                result = compute(plan, record, current)
                self.assertEqual(result["verdict"], "blocked")
                self.assertIn(reason, result["reasons"])

    def test_no_executed_case_gives_blocked(self):
        planner_blocked = handoff(remaining_test_ids=[], cases=[], blocked_cases=[{"id": "TP-003", "blocker": "no SQL executor"}])
        cases = (
            (handoff(), ledger(entry("TP-001", "blocked"), entry("TP-002", "blocked")), "blocked during testing: TP-001, TP-002"),
            (handoff(), ledger(entry("TP-001", "not-executed"), entry("TP-002", "not-executed")), "not executed: TP-001, TP-002"),
            (handoff(), ledger(entries=[]), "no ledger entry: TP-001, TP-002"),
            (planner_blocked, ledger(entries=[]), "blocked by the planner: TP-003"),
        )
        for plan, record, reason in cases:
            with self.subTest(reason=reason):
                result = compute(plan, record)
                self.assertEqual(result["verdict"], "blocked")
                self.assertEqual(result["reasons"][0], "no required case was executed")
                self.assertIn(reason, result["reasons"])
        result = compute(handoff(remaining_test_ids=[], cases=[]), ledger(entries=[]))
        self.assertEqual(result["verdict"], "passed")
        result = compute(handoff(blocked_cases=5), ledger())
        self.assertEqual(result["verdict"], "blocked")

    def test_eslint_check(self):
        for status in ("passed", "already-verified", "not-available", "no-files"):
            with self.subTest(status=status):
                result = compute(handoff(), ledger(eslint={"status": status, "evidence": "eslint run"}))
                self.assertEqual((result["verdict"], result["eslint"], result["nonBlocking"]), ("passed", status, []))
        result = compute(handoff(), ledger(eslint={"status": "formatting-only", "evidence": "87 formatting errors on changed lines"}))
        self.assertEqual((result["verdict"], result["reasons"], result["eslint"]), ("passed", [], "formatting-only"))
        self.assertEqual(result["nonBlocking"], ["ESLint reported only formatting errors on lines the task changed; report them, never fix them"])
        result = compute(handoff(), ledger(entry("TP-001", "failed"), entry("TP-002"), eslint={"status": "formatting-only", "evidence": "1 formatting error"}))
        self.assertEqual((result["verdict"], result["reasons"], len(result["nonBlocking"])), ("failed", ["failed: TP-001"], 1))
        for status in ("not-available", "no-files"):
            with self.subTest(status=status, evidence=None):
                self.assertEqual(compute(handoff(), ledger(eslint={"status": status}))["verdict"], "passed")
        result = compute(handoff(), ledger(eslint={"status": "failed", "evidence": "src/a.ts:1 no-undef"}))
        self.assertEqual((result["verdict"], result["reasons"], result["nonBlocking"]), ("failed", ["ESLint reported errors on lines the task changed"], []))
        result = compute(handoff(), ledger(entry("TP-001", "failed"), entry("TP-002", "blocked"), eslint={"status": "failed"}))
        self.assertEqual(result["reasons"][:2], ["failed: TP-001", "ESLint reported errors on lines the task changed"])
        self.assertIn("blocked during testing: TP-002", result["reasons"])
        result = compute(handoff(), ledger(entry("TP-001", "blocked"), entry("TP-002", "blocked"), eslint={"status": "failed"}))
        self.assertEqual(result["verdict"], "failed")
        result = compute(handoff(current_change_identity="b" * 40), ledger(eslint={"status": "failed"}))
        self.assertEqual(result["verdict"], "blocked")
        cases = (
            ({"status": "error", "evidence": "configuration error"}, "the changed-file ESLint check did not complete"),
            ({"status": "passed"}, "the changed-file ESLint check has no evidence"),
            ({"status": "formatting-only"}, "the changed-file ESLint check has no evidence"),
            ({"status": "already-verified", "evidence": " "}, "the changed-file ESLint check has no evidence"),
            (None, "the changed-file ESLint check is not recorded"),
        )
        for eslint, reason in cases:
            with self.subTest(reason=reason):
                record = ledger(eslint=eslint)
                if eslint is None:
                    del record["eslint"]
                result = compute(handoff(), record)
                self.assertEqual((result["verdict"], result["reasons"]), ("partial", [reason]))

    def test_ledger_errors(self):
        cases = (
            ([], "the ledger must be a JSON object"),
            (ledger(tested_change_identity=""), "tested_change_identity must be a non-empty string"),
            (ledger(final_change_identity="feature"), "final_change_identity must be a full commit SHA or a range of two full SHAs"),
            (ledger(cleanup_status="done"), "cleanup_status must be one of"),
            (ledger(entries={"TP-001": "passed"}), "entries must be a list of objects"),
            (ledger(entry("TP-001", "skipped")), "entry TP-001 outcome must be one of"),
            (ledger(entry("TP-009")), "entry TP-009 is not a remaining case of the handoff"),
            (ledger({"outcome": "passed"}), "entry #1 has no id"),
            (ledger(entry("TP-001"), entry("TP-001", "failed")), "entry TP-001 is recorded 2 times"),
            (ledger(eslint="passed"), "eslint must be an object whose status is one of"),
            (ledger(eslint={"status": "skipped"}), "eslint must be an object whose status is one of"),
        )
        for record, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(LedgerError, message):
                    compute(handoff(), record)

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as folder:
            plan, record = Path(folder) / "handoff.json", Path(folder) / "ledger.json"
            plan.write_text(json.dumps(handoff()), encoding="utf-8")
            record.write_text(json.dumps(ledger()), encoding="utf-8")
            arguments = ["--handoff", str(plan), "--ledger", str(record)]
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                self.assertEqual(compute_test_verdict.main(arguments), 0)
                self.assertEqual(compute_test_verdict.main([*arguments, "--current-identity", HEAD]), 0)
                self.assertEqual(compute_test_verdict.main([*arguments, "--current-identity", "c" * 40]), 1)
                record.write_text(json.dumps(ledger(entry("TP-001", evidence=["log", "screenshot"]), entry("TP-002"))), encoding="utf-8-sig")
                self.assertEqual(compute_test_verdict.main(arguments), 0)
                self.assertEqual(compute_test_verdict.main([*arguments, "--current-identity", "feature"]), 2)
                record.write_text("{", encoding="utf-8")
                self.assertEqual(compute_test_verdict.main(arguments), 2)
                record.write_text(json.dumps(ledger()), encoding="utf-8")
                plan.write_text("[]", encoding="utf-8")
                self.assertEqual(compute_test_verdict.main(arguments), 2)
            self.assertEqual(json.loads(stdout.getvalue().split("\n}\n")[0] + "\n}")["verdict"], "passed")
            self.assertIn("cannot read", stderr.getvalue())
            self.assertIn("the handoff must be a JSON object", stderr.getvalue())
            self.assertIn("must be a full commit SHA or a range of two full SHAs", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
