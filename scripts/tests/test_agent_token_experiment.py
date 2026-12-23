from __future__ import annotations

import copy
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_token_experiment as experiment


def spec():
    return {"campaign": "synthetic-only", "provider": "openai", "model": "synthetic-model",
            "sourceSha256": "a" * 64, "cases": ["case-1"], "repetitions": 1,
            "variants": {"baseline": {"contextSha256": "b" * 64, "boundary": "fresh"},
                         "candidate": {"contextSha256": "c" * 64, "boundary": "continued"}},
            "budget": {"tokens": 10000}}


def evidence(changes=None):
    manifest = experiment.prepare(spec() | (changes or {}))
    ledger = {"schemaVersion": 1, "manifestSha256": manifest["manifestSha256"], "attempts": []}
    for index, cell in enumerate(manifest["cells"]):
        arm = cell["arm"]
        variant = manifest["spec"]["variants"][arm]
        size = 100 if arm == "baseline" else 50
        ledger["attempts"].append({"id": f"attempt-{index}", "cellId": cell["id"], "ordinal": 1,
                                   "status": "complete", "provider": manifest["spec"]["provider"],
                                   "model": manifest["spec"]["model"], "sourceSha256": "a" * 64, **variant,
                                   "calls": [{"id": f"call-{index}", "role": "parent",
                                              "usage": {"input_tokens": size, "output_tokens": 20}, "seconds": "0.5"}]})
    return manifest, ledger


def grades(manifest, ledger):
    packet = experiment.blind(manifest, ledger)
    return {"schemaVersion": 1, "manifestSha256": packet["manifestSha256"], "ledgerSha256": packet["ledgerSha256"],
            "reviewer": "synthetic-independent-reviewer", "independent": True, "blind": True,
            "samples": [{"id": sample["id"], "correctness": True, "evidence": True, "preservedBehavior": True}
                        for sample in packet["samples"]]}


class ExperimentTests(unittest.TestCase):
    def test_deterministic_matrix_preserves_declared_controls_without_execution_grant(self):
        source = spec() | {"cases": ["case-1", "case-2"], "repetitions": 2}
        original = copy.deepcopy(source)
        prepared = experiment.prepare(source)
        self.assertEqual(prepared, experiment.prepare(copy.deepcopy(source)))
        self.assertEqual(8, len(prepared["cells"]))
        self.assertEqual(8, len({cell["id"] for cell in prepared["cells"]}))
        self.assertFalse(prepared["executionSupported"])
        self.assertEqual(original, source)

    def test_budget_is_explicit_positive_or_unset_and_never_an_execution_grant(self):
        for tokens in (None, 1):
            with self.subTest(tokens=tokens):
                manifest, ledger = evidence({"budget": {"tokens": tokens}})
                report = experiment.compare(manifest, ledger, grades(manifest, ledger))
                self.assertEqual("unset" if tokens is None else "exceeded", report["budgetStatus"])
                self.assertFalse(report["comparisonEligible"])
                self.assertIsNone(report["tokenSavingPercent"])
                self.assertFalse(manifest["executionSupported"])
        for tokens in (True, -1, 0, 1.5, "100"):
            with self.subTest(tokens=tokens), self.assertRaises(experiment.ExperimentError):
                experiment.prepare(spec() | {"budget": {"tokens": tokens}})

    def test_openai_counts_inclusive_cache_and_reasoning_once(self):
        usage = {"input_tokens": 12000, "output_tokens": 500, "total_tokens": 12500,
                 "input_tokens_details": {"cached_tokens": 4000, "cache_write_tokens": 7000},
                 "output_tokens_details": {"reasoning_tokens": 300}}
        normalized = experiment.normalize_usage("openai", usage)
        self.assertEqual((12000, 500, 12500, 4000, 7000, 300), tuple(normalized[key] for key in
                         ("inputTokens", "outputTokens", "totalTokens", "cacheReadTokens", "cacheWriteTokens", "reasoningTokens")))
        partial = experiment.normalize_usage("openai", {"input_tokens": 10, "output_tokens": 2})
        self.assertEqual(12, partial["totalTokens"])
        self.assertIsNone(partial["cacheWriteTokens"])
        self.assertIsNone(experiment.normalize_usage("openai", {})["totalTokens"])
        for change in ({"input_tokens": True}, {"input_tokens": -1}, {"output_tokens": 1.5},
                       {"total_tokens": 1}, {"input_tokens_details": {"cached_tokens": 12001}},
                       {"input_tokens_details": {"cached_tokens": 6000, "cache_write_tokens": 7000}},
                       {"output_tokens_details": {"reasoning_tokens": 501}}, {"input_tokens_details": []}):
            with self.subTest(change=change), self.assertRaises(experiment.ExperimentError):
                experiment.normalize_usage("openai", usage | change)

    def test_claude_adds_disjoint_categories_but_not_lifetime_details(self):
        usage = {"input_tokens": 1000, "cache_read_input_tokens": 4000, "cache_creation_input_tokens": 7000,
                 "output_tokens": 500, "cache_creation": {"ephemeral_5m_input_tokens": 2000, "ephemeral_1h_input_tokens": 5000}}
        normalized = experiment.normalize_usage("claude", usage)
        self.assertEqual((12000, 12500), (normalized["inputTokens"], normalized["totalTokens"]))
        self.assertEqual(usage["cache_creation"], normalized["cacheWriteByLifetime"])
        for field in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"):
            missing = {key: value for key, value in usage.items() if key != field}
            self.assertIsNone(experiment.normalize_usage("claude", missing)["totalTokens"])
        for change in ({"cache_creation_input_tokens": False}, {"cache_read_input_tokens": -2},
                       {"cache_creation": {"ephemeral_5m_input_tokens": 8000}},
                       {"cache_creation": {"ephemeral_5m_input_tokens": 2000, "ephemeral_1h_input_tokens": 4999}}):
            with self.subTest(change=change), self.assertRaises(experiment.ExperimentError):
                experiment.normalize_usage("claude", usage | change)

    def test_failed_retry_child_and_complete_retry_are_all_accounted_once(self):
        manifest, ledger = evidence()
        first = ledger["attempts"][0]
        first["status"] = "failed"
        first["calls"].append({"id": "child", "role": "child", "usage": {"input_tokens": 30, "output_tokens": 10}, "seconds": 2})
        retry = copy.deepcopy(first)
        retry.update(id="retry", ordinal=2, status="complete", calls=[{"id": "retry-call", "role": "parent", "usage": {"input_tokens": 10, "output_tokens": 10}, "seconds": 1}])
        ledger["attempts"].append(retry)
        report = experiment.compare(manifest, ledger, grades(manifest, ledger))
        self.assertEqual(250, report["allAttempts"]["tokens"]["totalTokens"]["total"])
        self.assertEqual(180, report["arms"]["baseline"]["tokens"]["totalTokens"]["total"])
        self.assertEqual((3, 4, "4.0"), tuple(report["allAttempts"][key] for key in ("attemptCount", "callCount", "sumCallSeconds")))
        self.assertAlmostEqual(61.111111, report["tokenSavingPercent"])
        first["calls"][0]["usage"] = {}
        report = experiment.compare(manifest, ledger, grades(manifest, ledger))
        self.assertEqual(130, report["allAttempts"]["tokens"]["totalTokens"]["knownSubtotal"])
        self.assertIsNone(report["allAttempts"]["tokens"]["totalTokens"]["total"])
        self.assertEqual("unknown", report["budgetStatus"])
        self.assertFalse(report["comparisonEligible"])

    def test_duplicate_attempt_call_and_retry_gaps_are_refused(self):
        for kind in ("attempt", "call", "gap", "same-order"):
            manifest, ledger = evidence()
            first = ledger["attempts"][0]
            if kind == "attempt":
                ledger["attempts"].append(copy.deepcopy(first))
            elif kind == "call":
                ledger["attempts"][1]["calls"][0]["id"] = first["calls"][0]["id"]
            elif kind == "gap":
                first["ordinal"] = 2
            else:
                retry = copy.deepcopy(first)
                retry.update(id="retry", calls=[])
                ledger["attempts"].append(retry)
            with self.subTest(kind=kind), self.assertRaises(experiment.ExperimentError):
                experiment.compare(manifest, ledger)

    def test_tool_manifest_and_actual_control_drift_are_refused(self):
        for key, value in (("provider", "claude"), ("model", "other"), ("sourceSha256", "d" * 64),
                           ("contextSha256", "e" * 64), ("boundary", "compacted")):
            manifest, ledger = evidence()
            ledger["attempts"][0][key] = value
            with self.subTest(key=key), self.assertRaises(experiment.ExperimentError):
                experiment.compare(manifest, ledger)
        for key, value in (("toolSha256", "0" * 64), ("schemaVersion", True), ("executionSupported", True)):
            manifest, ledger = evidence()
            manifest[key] = value
            with self.subTest(key=key), self.assertRaises(experiment.ExperimentError):
                experiment.compare(manifest, ledger)
        manifest, ledger = evidence()
        ledger["manifestSha256"] = "0" * 64
        with self.assertRaises(experiment.ExperimentError):
            experiment.compare(manifest, ledger)

    def test_missing_failed_and_empty_interrupted_cells_cannot_claim_savings(self):
        for kind in ("missing", "failed", "interrupted", "empty-retry"):
            manifest, ledger = evidence()
            if kind == "missing":
                ledger["attempts"].pop()
            elif kind == "empty-retry":
                ledger["attempts"][0]["calls"] = []
            else:
                ledger["attempts"][0].update(status=kind, calls=[])
            report = experiment.compare(manifest, ledger, grades(manifest, ledger))
            self.assertFalse(report["matchedComplete"])
            self.assertFalse(report["comparisonEligible"])
            self.assertIsNone(report["tokenSavingPercent"])
            self.assertEqual("unknown", report["budgetStatus"])

    def test_blind_packet_has_opaque_samples_and_no_arm_usage_or_answers(self):
        manifest, ledger = evidence()
        packet = experiment.blind(manifest, ledger)
        self.assertEqual(packet, experiment.blind(manifest, copy.deepcopy(ledger)))
        self.assertEqual(2, len(packet["samples"]))
        self.assertEqual(2, len({sample["id"] for sample in packet["samples"]}))
        self.assertEqual({"schemaVersion", "manifestSha256", "ledgerSha256", "samples"}, set(packet))
        for sample in packet["samples"]:
            self.assertEqual({"id", "case", "repetition", "criteria"}, set(sample))
        encoded = json.dumps(packet)
        for private in ("baseline", "candidate", "synthetic-model", "input_tokens", "attempt-0", "answer"):
            self.assertNotIn(private, encoded)

    def test_quality_is_bound_complete_and_declared_independent_before_savings(self):
        manifest, ledger = evidence()
        self.assertEqual("missing", experiment.compare(manifest, ledger)["qualityStatus"])
        for kind in ("failed", "partial", "not-independent", "not-blind"):
            receipt = grades(manifest, ledger)
            if kind == "failed":
                receipt["samples"][0]["evidence"] = False
            elif kind == "partial":
                receipt["samples"].pop()
            else:
                receipt["independent" if kind == "not-independent" else "blind"] = False
            report = experiment.compare(manifest, ledger, receipt)
            self.assertFalse(report["comparisonEligible"])
            self.assertIsNone(report["tokenSavingPercent"])
        for kind in ("stale", "unknown", "duplicate", "non-boolean"):
            receipt = grades(manifest, ledger)
            if kind == "stale":
                receipt["ledgerSha256"] = "0" * 64
            elif kind == "unknown":
                receipt["samples"][0]["id"] = "0" * 64
            elif kind == "duplicate":
                receipt["samples"].append(receipt["samples"][0])
            else:
                receipt["samples"][0]["correctness"] = 1
            with self.subTest(kind=kind), self.assertRaises(experiment.ExperimentError):
                experiment.compare(manifest, ledger, receipt)

    def test_matched_success_zero_baseline_and_separate_cost_bases(self):
        manifest, ledger = evidence()
        report = experiment.compare(manifest, ledger, grades(manifest, ledger))
        self.assertTrue(report["comparisonEligible"])
        self.assertAlmostEqual(41.666667, report["tokenSavingPercent"])
        self.assertFalse(report["allAttempts"]["costComplete"])
        self.assertEqual({}, report["allAttempts"]["costSubtotals"])
        ledger["attempts"][0]["calls"][0]["usage"] = {"input_tokens": 0, "output_tokens": 0}
        self.assertIsNone(experiment.compare(manifest, ledger, grades(manifest, ledger))["tokenSavingPercent"])
        manifest, ledger = evidence({"budget": {"tokens": 10000, "cost": {"amount": "0.3", "currency": "USD"}}})
        self.assertEqual("unknown-cost", experiment.compare(manifest, ledger, grades(manifest, ledger))["budgetStatus"])
        for index, attempt in enumerate(ledger["attempts"]):
            attempt["calls"][0]["cost"] = {"amount": "0.1", "currency": "USD", "basis": "reported"}
        report = experiment.compare(manifest, ledger, grades(manifest, ledger))
        self.assertEqual(("within", {"USD:reported": "0.2"}), (report["budgetStatus"], report["allAttempts"]["costSubtotals"]))
        ledger["attempts"][0]["calls"][0]["cost"]["amount"] = "0.4"
        self.assertEqual("exceeded", experiment.compare(manifest, ledger, grades(manifest, ledger))["budgetStatus"])
        ledger["attempts"][0]["calls"][0]["cost"]["amount"] = "0.1"
        ledger["attempts"][0]["calls"][0]["cost"]["basis"] = "estimate"
        report = experiment.compare(manifest, ledger, grades(manifest, ledger))
        self.assertEqual("unknown-cost", report["budgetStatus"])
        self.assertEqual({"USD:estimate": "0.1", "USD:reported": "0.1"}, report["allAttempts"]["costSubtotals"])
        for invalid in (True, -1, "NaN", "Infinity"):
            ledger["attempts"][0]["calls"][0]["cost"]["amount"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(experiment.ExperimentError):
                experiment.compare(manifest, ledger)

    def test_cli_creates_only_new_files_refuses_execution_and_does_not_echo_raw_input(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / "spec.json", Path(directory) / "manifest.json"
            source.write_text(json.dumps(spec()), encoding="utf-8")
            with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                self.assertEqual(0, experiment.main(["prepare", "--spec", str(source), "--output", str(target)]))
                original = target.read_bytes()
                self.assertEqual(2, experiment.main(["prepare", "--spec", str(source), "--output", str(target)]))
                self.assertEqual(original, target.read_bytes())
                self.assertEqual(2, experiment.main(["prepare", "--spec", str(source), "--output", str(source)]))
                self.assertEqual(spec(), json.loads(source.read_text()))
                for operation in ("run", "execute"):
                    with self.assertRaises(SystemExit) as failure:
                        experiment.main([operation])
                    self.assertEqual(2, failure.exception.code)
            source.write_text('{"secret-answer": "PRIVATE_VALUE",', encoding="utf-8")
            stderr = io.StringIO()
            with redirect_stderr(stderr), redirect_stdout(io.StringIO()):
                self.assertEqual(2, experiment.main(["prepare", "--spec", str(source)]))
            self.assertNotIn("PRIVATE_VALUE", stderr.getvalue())
            self.assertNotIn("secret-answer", stderr.getvalue())
            source.write_text('{"campaign": "x", "campaign": "y"}', encoding="utf-8")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(2, experiment.main(["prepare", "--spec", str(source)]))


if __name__ == "__main__":
    unittest.main()
