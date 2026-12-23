from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("verify_codex_instructions", ROOT / "scripts" / "verify_codex_instructions.py")
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


class CodexInstructionsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.repository = Path(self.temporary.name) / "repository"
        fragment = self.repository / "setup" / "codex-local" / "AGENTS.fragment.md"
        fragment.parent.mkdir(parents=True)
        fragment.write_text("Use {{REPOSITORY_PATH}} and {{AGENTS_PATH}}.\n", encoding="utf-8")
        self.agents = Path(self.temporary.name) / "agents"
        self.agents.mkdir()
        self.home = Path(self.temporary.name) / "custom-codex"
        self.home.mkdir()
        self.definition = checker.client_definition("Codex", str(self.repository), str(self.agents), str(self.home), "", "")
        from agent_context_setup.adapters import install_instruction
        install_instruction(self.definition)
        self.state = {"repositoryPath": str(self.repository), "head": "old-log-only-head", "adapters": [{"client": "Codex", "path": str(self.home / "AGENTS.md")}]}
        self.write_state()
        self.environment = patch.dict(os.environ, {"CODEX_HOME": ""})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def write_state(self):
        (self.agents / "agent-context.setup-state.json").write_text(json.dumps(self.state), encoding="utf-8")

    def test_recorded_custom_home_matches_despite_old_setup_head(self):
        result = checker.verify(self.repository, self.agents)
        self.assertEqual("match", result["status"])
        self.assertEqual(str(self.home / "AGENTS.md"), result["path"])

    def test_changed_fragment_is_drift_without_writing_native_content(self):
        target = self.home / "AGENTS.md"
        before = target.read_bytes()
        (self.repository / "setup" / "codex-local" / "AGENTS.fragment.md").write_text("New instruction.\n", encoding="utf-8")
        self.assertEqual("drift", checker.verify(self.repository, self.agents)["status"])
        self.assertEqual(before, target.read_bytes())

    def test_missing_and_malformed_blocks_are_drift(self):
        target = self.home / "AGENTS.md"
        for text in ("User instructions only.\n", self.definition.start_marker + "\nIncomplete"):
            with self.subTest(text=text):
                target.write_text(text, encoding="utf-8")
                self.assertEqual("drift", checker.verify(self.repository, self.agents)["status"])
        target.unlink()
        self.assertEqual("drift", checker.verify(self.repository, self.agents)["status"])

    def test_unrelated_native_text_is_preserved_and_ignored(self):
        target = self.home / "AGENTS.md"
        target.write_text("User prefix.\n" + target.read_text(encoding="utf-8") + "User suffix.\n", encoding="utf-8")
        self.assertEqual("match", checker.verify(self.repository, self.agents)["status"])

    def test_explicit_and_active_homes_take_precedence_over_recorded_home(self):
        alternative = Path(self.temporary.name) / "other-home"
        with patch.dict(os.environ, {"CODEX_HOME": str(alternative)}):
            self.assertEqual("drift", checker.verify(self.repository, self.agents)["status"])
            self.assertEqual("match", checker.verify(self.repository, self.agents, self.home)["status"])

    def test_foreign_or_malformed_setup_state_fails_closed(self):
        self.state["repositoryPath"] = str(self.repository / "another-checkout")
        self.write_state()
        with self.assertRaises(checker.SetupError):
            checker.verify(self.repository, self.agents)
        (self.agents / "agent-context.setup-state.json").write_text("[]", encoding="utf-8")
        with self.assertRaises(checker.SetupError):
            checker.verify(self.repository, self.agents)

    def test_cli_exit_codes_distinguish_match_drift_and_invalid_inputs(self):
        args = ["--repository-root", str(self.repository), "--agents-path", str(self.agents)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, checker.main(args))
            (self.home / "AGENTS.md").unlink()
            self.assertEqual(2, checker.main(args))
            (self.agents / "agent-context.setup-state.json").write_text("{", encoding="utf-8")
            self.assertEqual(1, checker.main(args))


if __name__ == "__main__":
    unittest.main()
