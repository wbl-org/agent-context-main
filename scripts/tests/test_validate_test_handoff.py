from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "validate_test_handoff.py"
sys.path.insert(0, str(ROOT / "scripts"))

import validate_test_handoff

HEAD = "a" * 40


def case(identifier: str, **overrides: object) -> dict:
    return {
        "id": identifier,
        "priority": "high",
        "layer": "API",
        "automation": "existing: orders.spec.ts",
        "requirement_or_risk": "orders keep their currency",
        "preconditions": ["an order in EUR"],
        "test_data": "seeded order 42 (available)",
        "steps": ["GET /orders/42"],
        "expected_result": "currency is EUR",
        "environment": [],
        "source_evidence": "PROJ-12 acceptance criterion 2",
        "status": "remaining",
        **overrides,
    }


def handoff(**overrides: object) -> dict:
    return {
        "run_id": "20260930T010000Z-orders",
        "target": {"repository": "owner/repo", "pullRequest": 12},
        "current_change_identity": HEAD,
        "planner_status": "ready",
        "remaining_test_ids": ["TP-001", "TP-002"],
        "cases": [case("TP-001"), case("TP-002", priority="critical", related_failure="E-409")],
        "environment_prerequisites": ["local API on port 8000"],
        "data_prerequisites": [],
        "known_failures": [{"error": "E-409 duplicate order", "case_ids": ["TP-002"]}],
        "interaction_groups": [{"case_ids": ["TP-001", "TP-002"]}],
        "already_verified_summary": [{"id": "TP-004", "evidence": "CI run on the same head"}],
        "blocked_cases": [{"id": "TP-003", "blocker": "no staging credentials"}],
        "freshness_requirements": ["pull request head", "seed data version"],
        **overrides,
    }


def run_cli(*arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


class HandoffTests(unittest.TestCase):
    def test_complete_handoff_is_executable(self):
        result = validate_test_handoff.validate(handoff(), HEAD)
        self.assertEqual(result["errors"], [])
        self.assertTrue(result["executable"])
        self.assertFalse(result["stale"])
        self.assertEqual(result["executionOrder"], ["TP-001", "TP-002"])
        self.assertEqual(
            result["counts"],
            {"scheduled": 2, "blocked": 1, "alreadyVerified": 1, "interactionGroups": 1, "knownFailures": 1},
        )

    def test_missing_and_malformed_fields(self):
        data = handoff(planner_status="done", remaining_test_ids="TP-001", cases={}, freshness_requirements=[], run_id=" ")
        del data["target"]
        errors = validate_test_handoff.validate(data)["errors"]
        for expected in (
            "missing field: target",
            "run_id must be a non-empty string",
            "planner_status must be one of ready, partial, blocked",
            "remaining_test_ids must be a list of case IDs",
            "cases must be a list of objects",
            "freshness_requirements must name at least one identity to revalidate",
        ):
            self.assertIn(expected, errors)

    def test_case_fields(self):
        incomplete = case("TP-001", priority="urgent", status="blocked", steps=[], layer="")
        del incomplete["expected_result"]
        del incomplete["environment"]
        data = handoff(cases=[incomplete, case("TP-002")])
        errors = validate_test_handoff.validate(data)["errors"]
        self.assertEqual(
            sorted(errors),
            sorted([
                "case TP-001 has no layer",
                "case TP-001 has no expected_result",
                "case TP-001 has no environment",
                "case TP-001 has no steps",
                "case TP-001 priority urgent is not one of critical, high, normal, low",
                "case TP-001 status blocked is not remaining",
            ]),
        )

    def test_automation_field(self):
        for value in ("existing: orders.spec.ts", "missing: e2e", "missing: unit", "manual"):
            with self.subTest(value=value):
                data = handoff(cases=[case("TP-001", automation=value), case("TP-002")])
                self.assertEqual(validate_test_handoff.validate(data)["errors"], [])
        bad = case("TP-001", automation="missing: ui")
        none = case("TP-002")
        del none["automation"]
        errors = validate_test_handoff.validate(handoff(cases=[bad, none]))["errors"]
        self.assertIn("case TP-001 automation missing: ui is not existing: <test>, missing: unit|integration|e2e, or manual", errors)
        self.assertIn("case TP-002 has no automation", errors)

    def test_scheduled_ids_map_to_exactly_one_case(self):
        data = handoff(
            remaining_test_ids=["TP-001", "TP-001", "TP-009"],
            cases=[case("TP-001"), case("TP-002"), case("TP-002")],
            known_failures=[],
            interaction_groups=[],
        )
        errors = validate_test_handoff.validate(data)["errors"]
        self.assertEqual(
            sorted(errors),
            sorted([
                "case ID TP-002 is defined 2 times",
                "remaining_test_ids lists TP-001 2 times",
                "remaining test TP-009 has no case definition",
                "case TP-002 is not in remaining_test_ids",
            ]),
        )

    def test_groups_failures_and_excluded_cases(self):
        data = handoff(
            interaction_groups=[{"case_ids": ["TP-001", "TP-007"]}, {"case_ids": ["TP-001"]}, {"case_ids": ["TP-001", "TP-003"]}],
            known_failures=[{"error": "E-500", "case_ids": ["TP-008"]}, {"case_ids": ["TP-002"]}, {"error": "E-1", "case_ids": []}],
            blocked_cases=[{"id": "TP-003", "blocker": "no credentials"}, {"id": "TP-003", "blocker": "again"}, {"blocker": ""}],
            already_verified_summary=[{"id": "TP-001", "evidence": "old run"}, {"id": "TP-005"}],
        )
        errors = validate_test_handoff.validate(data)["errors"]
        self.assertEqual(
            sorted(errors),
            sorted([
                "interaction group #1 names unknown case TP-007",
                "interaction group #2 must list at least 2 case IDs in case_ids",
                "known failure #1 names unknown case TP-008",
                "known failure #2 has no error code or message",
                "known failure #3 must list at least 1 case ID in case_ids",
                "blocked case #3 has no id",
                "blocked case #3 has no blocker",
                "blocked case TP-003 is listed 2 times",
                "already-verified case TP-005 has no evidence",
                "case TP-001 is both scheduled and already verified",
            ]),
        )

    def test_blocked_or_stale_handoff_is_not_executable(self):
        blocked = validate_test_handoff.validate(handoff(planner_status="blocked"))
        self.assertTrue(blocked["valid"])
        self.assertFalse(blocked["executable"])
        self.assertIn("the planner reported blocked", blocked["notes"][0])
        partial = validate_test_handoff.validate(handoff(planner_status="partial"), HEAD)
        self.assertTrue(partial["executable"])
        stale = validate_test_handoff.validate(handoff(), "b" * 40)
        self.assertTrue(stale["valid"])
        self.assertTrue(stale["stale"])
        self.assertFalse(stale["executable"])
        base = "d" * 40
        compared = base + "..." + HEAD
        nested = handoff(current_change_identity={"branch": "feature", "base": base, "head": HEAD, "range": compared})
        self.assertTrue(validate_test_handoff.validate(nested)["valid"])
        self.assertFalse(validate_test_handoff.validate(nested, compared)["stale"])
        self.assertFalse(validate_test_handoff.validate(nested, HEAD)["stale"])
        self.assertTrue(validate_test_handoff.validate(nested, base)["stale"])
        self.assertTrue(validate_test_handoff.validate(nested, "c" * 40)["stale"])
        self.assertTrue(validate_test_handoff.validate(handoff(current_change_identity={"head": HEAD[:12]}), HEAD)["stale"])
        self.assertTrue(validate_test_handoff.validate(handoff(current_change_identity="e" * 64), "e" * 64)["executable"])
        headless = validate_test_handoff.validate(handoff(current_change_identity={"branch": "feature", "base": base}))
        self.assertIn("current_change_identity as an object must name a head or a range", headless["errors"])

    def test_only_a_full_sha_or_sha_range_is_a_current_identity(self):
        for current in ("feature", "cafe1234", "main...feature", "HEAD", "A" * 40, "a" * 39, "a" * 41, "a" * 12 + ".." + "b" * 40, "a" * 40 + "...." + "b" * 40):
            with self.subTest(current=current):
                with self.assertRaises(validate_test_handoff.HandoffError):
                    validate_test_handoff.validate(handoff(current_change_identity={"head": current}), current)
        self.assertTrue(validate_test_handoff.validate(handoff(current_change_identity="main"), "c" * 40)["stale"])

    def test_a_byte_order_mark_is_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "handoff.json"
            path.write_text(json.dumps(handoff()), encoding="utf-8-sig")
            completed = run_cli(str(path), "--current-identity", HEAD)
            self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_freshness_is_reported_as_unchecked_without_a_current_identity(self):
        unchecked = validate_test_handoff.validate(handoff())
        self.assertTrue(unchecked["valid"])
        self.assertFalse(unchecked["executable"])
        self.assertIsNone(unchecked["stale"])
        self.assertEqual(unchecked["notes"], ["freshness was not checked: no current head SHA or SHA range was given"])
        self.assertEqual(validate_test_handoff.validate(handoff(), HEAD)["notes"], [])

    def test_handoff_without_a_scheduled_case_is_not_executable(self):
        empty = validate_test_handoff.validate(handoff(cases=[], remaining_test_ids=[], blocked_cases=[]), HEAD)
        self.assertFalse(empty["executable"])

    def test_case_both_blocked_and_scheduled_is_flagged(self):
        data = handoff()
        data["blocked_cases"] = [{"id": "TP-001", "blocker": "no environment"}]
        result = validate_test_handoff.validate(data, HEAD)
        self.assertIn("case TP-001 is both blocked and scheduled", result["errors"])
        self.assertFalse(result["executable"])

    def test_input_is_not_modified(self):
        data = handoff()
        before = copy.deepcopy(data)
        validate_test_handoff.validate(data, HEAD)
        self.assertEqual(data, before)

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            valid = folder / "handoff.json"
            valid.write_text(json.dumps(handoff()), encoding="utf-8")
            completed = run_cli(str(valid), "--current-identity", HEAD)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertTrue(json.loads(completed.stdout)["executable"])
            self.assertEqual(run_cli(str(valid), "--current-identity", "b" * 40).returncode, 1)
            branch = run_cli(str(valid), "--current-identity", "feature")
            self.assertEqual((branch.returncode, branch.stdout), (2, ""))
            self.assertIn("must be a full commit SHA or a range of two full SHAs", branch.stderr)
            invalid = folder / "invalid.json"
            invalid.write_text(json.dumps(handoff(cases=[])), encoding="utf-8")
            self.assertEqual(run_cli(str(invalid)).returncode, 1)
            for name, content in (("list.json", "[]"), ("broken.json", "{")):
                (folder / name).write_text(content, encoding="utf-8")
                completed = run_cli(str(folder / name))
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(completed.stdout, "")
            self.assertEqual(run_cli(str(folder / "missing.json")).returncode, 2)


if __name__ == "__main__":
    unittest.main()
