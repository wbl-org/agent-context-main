from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import measure_instruction_budget as budget
import resolve_instruction_scope as resolver

INDEX = {
    "schemaVersion": 3,
    "always": ["docs/core.md"],
    "modes": {"read-only": [], "mutation": ["docs/mutation.md"]},
    "projects": {"Alpha": ["docs/alpha.md"]},
    "runtimeProfiles": {"codex-local": ["docs/local.md"]},
    "repositoryScopeDiscovery": {"glob": ".agents/repository/*/scope.json"},
    "onDemand": [{"path": "docs/extra.md", "skill": "editor", "when": "When editing"}],
}
SCOPE = {"schemaVersion": 2, "repository": "owner/app", "always": ["docs/app.md"]}
BUDGET = {
    "schemaVersion": 1,
    "enforcement": "warn",
    "maxBundleBytes": 100000,
    "bytesPerTokenEstimate": 4,
    "modeSets": [["read-only"], ["mutation"]],
    "layerTargets": {"always": 300},
}
SIZES = {"docs/core.md": 400, "docs/mutation.md": 300, "docs/alpha.md": 200, "docs/local.md": 100, "docs/app.md": 50, "docs/extra.md": 700}
FULL = {"modes": ["mutation"], "project": "Alpha", "runtimeProfile": "codex-local", "repository": "owner/app"}


def run(*arguments: str) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = budget.main(list(arguments))
    return code, stdout.getvalue(), stderr.getvalue()


class MeasureTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        for path, size in SIZES.items():
            heading = f"# {path}\n\n"
            self.write(path, heading + "x" * (size - len(heading) - 1) + "\n")
        self.write_json(".agents/instruction-index.json", INDEX)
        self.write_json(".agents/repository/app/scope.json", SCOPE)
        self.write_json(budget.BUDGET_PATH, BUDGET)

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")

    def write_json(self, path: str, data: object) -> None:
        self.write(path, json.dumps(data, indent=2) + "\n")

    def measure(self, *arguments: str) -> tuple[int, str, str]:
        return run("--repository-root", str(self.root), *arguments)

    def combination(self, report: dict, wanted: dict) -> dict:
        return next(item for item in report["combinations"] if all(item[key] == value for key, value in wanted.items()))

    def test_enumerates_every_mode_set_project_profile_and_repository(self):
        report = budget.measure(self.root)
        self.assertEqual(16, report["combinationCount"])
        self.assertEqual("read-only / - / - / owner/app", budget.label(report["combinations"][0]))
        self.assertEqual("read-only / - / - / generic/unregistered", budget.label(report["combinations"][1]))
        self.assertEqual({"read-only", "mutation"}, set(report["byModeSet"]))
        self.assertEqual({"none", "codex-local"}, set(report["byRuntimeProfile"]))

    def test_default_scope_adds_resolutions_without_a_source_repository(self):
        self.write_json(".agents/repository/app/scope.json", SCOPE | {"default": True})
        report = budget.measure(self.root)
        self.assertEqual(24, report["combinationCount"])
        unnamed = self.combination(report, FULL | {"repository": None})
        self.assertEqual("mutation / Alpha / codex-local / -", budget.label(unnamed))
        self.assertEqual(self.combination(report, FULL)["bundleBytes"], unnamed["bundleBytes"])

    def test_attributes_layers_and_on_demand_bytes(self):
        measured = self.combination(budget.measure(self.root), FULL)
        self.assertEqual({"always": 400, "modes": 300, "projects": 200, "runtimeProfiles": 100, "repository": 50}, measured["layers"])
        self.assertEqual((5, 700), (measured["fileCount"], measured["onDemandBytes"]))
        self.assertEqual(measured["bundleBytes"] + 700, measured["withOnDemandBytes"])
        self.assertEqual(round(measured["bundleBytes"] / 4), measured["estimatedTokens"])
        report = budget.measure(self.root)
        self.assertEqual({"maxBytes": 400, "target": 300, "overTarget": True}, report["layers"]["always"])
        self.assertEqual({"maxBytes": 300, "target": None}, report["layers"]["modes"])

    def test_bundle_size_equals_the_resolver_bundle(self):
        measured = self.combination(budget.measure(self.root), {**FULL, "project": None})
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = resolver.main([
                "--repository-root", str(self.root), "--mode", "mutation",
                "--runtime-profile", "codex-local", "--source-repository", "owner/app",
                "--bundle-dir", str(self.root / "bundles"),
            ])
        self.assertEqual(0, code)
        bundle = Path(json.loads(stdout.getvalue())["bundle"]["path"])
        self.assertEqual(bundle.stat().st_size, measured["bundleBytes"])
        self.assertIn(resolver.POINTER_HEADING, bundle.read_text(encoding="utf-8"))

    def test_ceiling_boundary_warns_or_fails_by_enforcement(self):
        largest = budget.measure(self.root)["bundleBytes"]["max"]
        self.write_json(budget.BUDGET_PATH, BUDGET | {"maxBundleBytes": largest, "enforcement": "enforce"})
        code, output, stderr = self.measure()
        self.assertEqual((0, ""), (code, stderr))
        self.assertEqual(0, json.loads(output)["overBudgetCount"])
        self.assertTrue(json.loads(output)["fitsBudget"])
        self.assertNotIn("combinations", json.loads(output))
        self.write_json(budget.BUDGET_PATH, BUDGET | {"maxBundleBytes": largest - 1})
        code, output, stderr = self.measure()
        self.assertEqual(0, code)
        self.assertEqual(1, json.loads(output)["overBudgetCount"])
        self.assertFalse(json.loads(output)["fitsBudget"])
        self.assertEqual(
            f"mutation: 1 of 8 combinations exceed {largest - 1} bytes; largest {largest} bytes (mutation / Alpha / codex-local / owner/app)\n",
            stderr,
        )
        self.write_json(budget.BUDGET_PATH, BUDGET | {"maxBundleBytes": largest - 1, "enforcement": "enforce"})
        code, _, stderr = self.measure()
        self.assertEqual(1, code)
        self.assertIn("mutation: 1 of 8 combinations exceed", stderr)

    def test_require_fit_fails_warn_overage_without_changing_configuration(self):
        largest = budget.measure(self.root)["bundleBytes"]["max"]
        self.write_json(budget.BUDGET_PATH, BUDGET | {"maxBundleBytes": largest - 1})
        original = (self.root / budget.BUDGET_PATH).read_bytes()
        output = self.root / "strict.json"
        code, stdout, stderr = self.measure("--require-fit", "--all", "--output", str(output))
        self.assertEqual((1, ""), (code, stdout))
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual((False, 16, "warn"), (report["fitsBudget"], len(report["combinations"]), report["budget"]["enforcement"]))
        self.assertIn("1 of 8 combinations exceed", stderr)
        self.assertEqual(original, (self.root / budget.BUDGET_PATH).read_bytes())
        self.write_json(budget.BUDGET_PATH, BUDGET | {"maxBundleBytes": largest})
        code, stdout, stderr = self.measure("--require-fit")
        self.assertEqual((0, ""), (code, stderr))
        self.assertTrue(json.loads(stdout)["fitsBudget"])
        self.assertTrue(json.loads(stdout)["layers"]["always"]["overTarget"])
        self.assertIn("Fits byte ceiling: true (size only)", self.measure("--require-fit", "--format", "text")[1])

    def test_text_and_file_output(self):
        output = self.root / "report.json"
        code, stdout, _ = self.measure("--all", "--output", str(output))
        self.assertEqual((0, ""), (code, stdout))
        self.assertEqual(16, len(json.loads(output.read_text(encoding="utf-8"))["combinations"]))
        code, text, _ = self.measure("--format", "text")
        self.assertEqual(0, code)
        self.assertTrue(text.startswith("Instruction budget: 100000 bytes per bundle, warn\nCombinations: 16 "))
        self.assertIn("  always: 400 (target 300)", text)

    def test_invalid_budget_and_registry_exit_2(self):
        cases = [
            ({"modeSets": [["writing"]]}, "modeSets entry ['writing'] must list known modes"),
            ({"modeSets": [["mutation"], ["mutation"]]}, "modeSets entry ['mutation'] is repeated"),
            ({"enforcement": "block"}, "enforcement must be one of warn, enforce"),
            ({"maxBundleBytes": True}, "maxBundleBytes must be a positive integer"),
            ({"bytesPerTokenEstimate": 0}, "bytesPerTokenEstimate must be a positive number"),
            ({"layerTargets": {"skills": 1}}, "layerTargets must map layer kinds"),
            ({"coverage": []}, "coverage must be an object"),
        ]
        for change, message in cases:
            with self.subTest(message=message):
                self.write_json(budget.BUDGET_PATH, BUDGET | change)
                code, stdout, stderr = self.measure()
                self.assertEqual((2, ""), (code, stdout))
                self.assertIn(message, stderr)
                self.assertEqual(2, self.measure("--require-fit")[0])
        self.write_json(budget.BUDGET_PATH, {key: value for key, value in BUDGET.items() if key != "maxBundleBytes"})
        self.assertIn("maxBundleBytes must be a positive integer", self.measure()[2])
        (self.root / budget.BUDGET_PATH).unlink()
        self.assertEqual((2, "", f"{budget.BUDGET_PATH} is missing\n"), self.measure())
        self.write_json(budget.BUDGET_PATH, BUDGET)
        self.write_json(".agents/repository/app/scope.json", SCOPE | {"repository": "generic/unregistered"})
        code, _, stderr = self.measure()
        self.assertEqual(2, code)
        self.assertIn("reserved name generic/unregistered", stderr)

    def test_repository_budget_file_is_valid(self):
        loaded = budget.load_budget(ROOT)
        self.assertIn(["mutation", "skill-maintenance"], loaded["modeSets"])
        self.assertIn(["skill-maintenance"], loaded["modeSets"])
        self.assertEqual(118000, loaded["maxBundleBytes"])
        self.assertEqual("enforce", loaded["enforcement"])


if __name__ == "__main__":
    unittest.main()
