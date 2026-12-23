from __future__ import annotations

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import resolve_lifecycle_mode

LOCAL_PROFILES = {"chatgpt-local", "codex-local", "claude-local", "copilot-local", "antigravity-local", "claude-app"}


def run(*arguments: str) -> tuple[int, dict | None, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = resolve_lifecycle_mode.main(list(arguments))
        except SystemExit as exit:
            code = exit.code
    output = stdout.getvalue()
    return code, json.loads(output) if output else None, stderr.getvalue()


class RepositoryLifecycleTests(unittest.TestCase):
    def test_repository_file_is_consistent(self):
        code, result, _ = run("--check", "--repository-root", str(ROOT))
        self.assertEqual(0, code, result)
        self.assertEqual({"consistent": True, "errors": []}, result)

    def test_profiles_map_to_the_documented_modes(self):
        expected = {profile: "local-agent-handoff" for profile in LOCAL_PROFILES}
        for profile, mode in expected.items():
            code, result, _ = run("--runtime-profile", profile, "--repository-root", str(ROOT))
            self.assertEqual(0, code)
            self.assertEqual(mode, result["lifecycleMode"])
            self.assertEqual("derived", result["stateProjection"]["mode"])
            self.assertNotIn("planStaging", result)

    def test_canonical_labels_resolve_to_themselves(self):
        for label in ("local-agent-handoff",):
            code, result, _ = run("--label", label, "--repository-root", str(ROOT))
            self.assertEqual(0, code)
            self.assertEqual({"label": label, "lifecycleMode": label}, result)

    def test_unknown_profile_and_label_fail(self):
        code, result, error = run("--runtime-profile", "gemini-local", "--repository-root", str(ROOT))
        self.assertEqual((2, None), (code, result))
        self.assertIn("unknown runtime profile", error)
        for label in ("claude-local-handoff", "codex-local-handoff", "chatgpt-finalization"):
            code, _, error = run("--label", label, "--repository-root", str(ROOT))
            self.assertEqual(2, code, label)
            self.assertIn("unknown lifecycle label", error)

    def test_one_action_is_required(self):
        code, _, _ = run("--repository-root", str(ROOT))
        self.assertEqual(2, code)


class FixtureLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        for relative in (
            ".agents/lifecycle.json",
            ".agents/instruction-index.json",
            ".gitignore",
            "scripts/project_development_state.py",
        ):
            (self.root / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, self.root / relative)
        self.config = json.loads((self.root / ".agents/lifecycle.json").read_text(encoding="utf-8"))

    def tearDown(self):
        self.temporary.cleanup()

    def save(self):
        (self.root / ".agents/lifecycle.json").write_text(json.dumps(self.config), encoding="utf-8")

    def errors(self):
        config = resolve_lifecycle_mode.load_lifecycle(self.root)
        return resolve_lifecycle_mode.consistency_errors(self.root, config, LOCAL_PROFILES)

    def test_copied_repository_files_are_consistent(self):
        self.assertEqual([], self.errors())

    def test_profile_missing_from_index_or_file(self):
        del self.config["runtimeProfiles"]["copilot-local"]
        self.config["runtimeProfiles"]["gemini-local"] = "local-agent-handoff"
        self.save()
        errors = self.errors()
        self.assertIn("runtime profile copilot-local of .agents/instruction-index.json has no lifecycle mode", errors)
        self.assertIn("runtime profile gemini-local is not in .agents/instruction-index.json", errors)

    def test_handoff_profiles_must_match_the_projector(self):
        self.config["modes"]["other-mode"] = {}
        self.config["runtimeProfiles"]["claude-app"] = "other-mode"
        self.save()
        self.assertTrue(any("LOCAL_AGENT_PROFILES" in error for error in self.errors()))

    def test_derived_state_requires_the_gitignore_rule(self):
        path = self.root / ".gitignore"
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line != "logs/Development/**/state.json"]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertIn(
            ".gitignore lacks logs/Development/**/state.json for the derived state projection",
            self.errors(),
        )

    def test_missing_owner_file(self):
        (self.root / "scripts/project_development_state.py").unlink()
        self.assertIn("named owner file does not exist: scripts/project_development_state.py", self.errors())

    def test_check_exits_one_on_disagreement(self):
        del self.config["runtimeProfiles"]["copilot-local"]
        self.save()
        code, result, _ = run("--check", "--repository-root", str(self.root))
        self.assertEqual(1, code)
        self.assertFalse(result["consistent"])

    def test_malformed_file_fails_to_load(self):
        cases = [
            ("unknown mode", lambda config: config["runtimeProfiles"].update({"claude-local": "handoff"})),
            ("list as mode", lambda config: config["runtimeProfiles"].update({"claude-local": ["local-agent-handoff"]})),
            ("legacy labels", lambda config: config["modes"]["local-agent-handoff"].update({"legacyLabels": ["codex-local-handoff"]})),
            ("tracked projection", lambda config: config["stateProjection"].update({"mode": "tracked"})),
            ("projection mode", lambda config: config["stateProjection"].update({"mode": "mixed"})),
            ("schema", lambda config: config.update({"schemaVersion": 2})),
        ]
        original = json.loads(json.dumps(self.config))
        for name, change in cases:
            with self.subTest(name):
                self.config = json.loads(json.dumps(original))
                change(self.config)
                self.save()
                code, result, error = run("--runtime-profile", "claude-local", "--repository-root", str(self.root))
                self.assertEqual((2, None), (code, result))
                self.assertIn("is malformed", error)

    def test_missing_file_fails_to_load(self):
        (self.root / ".agents/lifecycle.json").unlink()
        code, _, error = run("--check", "--repository-root", str(self.root))
        self.assertEqual(2, code)
        self.assertIn("cannot read .agents/lifecycle.json", error)


if __name__ == "__main__":
    unittest.main()
