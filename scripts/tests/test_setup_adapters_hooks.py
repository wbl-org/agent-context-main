from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

from scripts.tests.test_setup_adapters import AdapterTestCase
from scripts.tests.test_setup_core import backups
from agent_context_setup import claude_hook
from agent_context_setup.native_config import CLAUDE_HELPER, load_helper


class SessionHookTests(AdapterTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.settings = self.claude / "settings.json"
        self.user_group = {"matcher": "startup", "hooks": [{"type": "command", "command": "echo user"}]}

    def hook_arguments(self, claude: Path | None = None) -> list[str]:
        return [
            "--repository-url",
            str(self.remote),
            "--branch",
            "main",
            "--agents-path",
            str(self.agents),
            "--claude-home",
            str(claude or self.claude),
        ]

    def expected_group(self, claude: Path | None = None) -> dict[str, object]:
        return {
            "matcher": "startup|resume|compact",
            "hooks": [
                {
                    "type": "command",
                    "command": os.path.abspath(sys.executable),
                    "args": [str(self.repo / "setup" / "agent_context_setup.py"), "sync", *self.hook_arguments(claude)],
                    "timeout": 90,
                    "statusMessage": "Syncing Agent Context skills",
                }
            ],
        }

    def groups(self, settings: Path | None = None) -> list[object]:
        data = json.loads((settings or self.settings).read_text(encoding="utf-8"))
        return data.get("hooks", {}).get("SessionStart", [])

    def test_enabling_registers_the_python_hook_beside_user_hooks(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps({"theme": "dark", "hooks": {"SessionStart": [self.user_group]}}, indent=2) + "\n", encoding="utf-8")

        result = self.install(claude_session_sync="enable")

        self.assert_passed(result)
        self.assertTrue(result["claudeSessionSyncEnabled"])
        self.assertEqual(self.groups(), [self.user_group, self.expected_group()])
        self.assertEqual(
            self.state()["claudeSessionSync"],
            {
                "enabled": True,
                "settingsPath": str(self.settings),
                "scriptPath": str(self.repo / "setup" / "agent_context_setup.py"),
                "interpreterPath": os.path.abspath(sys.executable),
                "hookArguments": self.hook_arguments(),
            },
        )
        self.assertTrue(any(w.startswith("Claude settings were backed up to '") for w in result["warnings"]))
        before = self.settings.read_bytes()

        self.assert_passed(self.install(clients=["Codex"]))

        self.assertEqual(self.settings.read_bytes(), before)
        self.assertEqual(len(backups(self.claude)), 1)

        result = self.install(claude_session_sync="disable")

        self.assert_passed(result)
        self.assertFalse(result["claudeSessionSyncEnabled"])
        self.assertEqual(self.groups(), [self.user_group])
        self.assertEqual(
            self.state()["claudeSessionSync"],
            {"enabled": False, "settingsPath": str(self.settings), "scriptPath": None, "interpreterPath": None, "hookArguments": []},
        )

    def test_a_powershell_hook_is_checked_then_replaced_by_the_python_hook(self):
        self.install(claude_session_sync="enable")
        helper = load_helper(str(self.repo), CLAUDE_HELPER, "Claude session sync helper")
        script = str(self.repo / "setup" / "claude-local" / "sync-claude-skills.ps1")
        arguments = ["-RepositoryUrl", str(self.remote), "-Branch", "main", "-AgentsPath", str(self.agents), "-ClaudeHome", str(self.claude)]
        powershell_group = helper.desired_hook_group(claude_hook.windows_powershell_path(), script, 90, arguments)
        self.settings.write_text(json.dumps({"hooks": {"SessionStart": [self.user_group, powershell_group]}}, indent=2) + "\n", encoding="utf-8")
        state = self.state()
        state["claudeSessionSync"] = {"enabled": True, "settingsPath": str(self.settings), "scriptPath": script, "hookArguments": arguments}
        self.write_state(state)

        self.assert_passed(self.validate())

        result = self.install()

        self.assert_passed(result)
        self.assertEqual(self.groups(), [self.user_group, self.expected_group()])
        self.assertEqual(self.state()["claudeSessionSync"]["scriptPath"], str(self.repo / "setup" / "agent_context_setup.py"))

    def test_a_missing_interpreter_fails_validation_until_setup_refreshes_it(self):
        self.install(claude_session_sync="enable")
        state = self.state()
        gone = str(self.base / "gone" / "python")
        state["claudeSessionSync"]["interpreterPath"] = gone
        self.write_state(state)

        self.assertIn(f"Claude session sync interpreter is missing: {gone}", self.validate()["errors"])
        del state["claudeSessionSync"]["interpreterPath"]
        self.write_state(state)
        self.assertIn("Claude session sync interpreter is missing: (not recorded)", self.validate()["errors"])

        self.assert_passed(self.install())
        self.assertEqual(self.state()["claudeSessionSync"]["interpreterPath"], os.path.abspath(sys.executable))

    def test_validation_reports_a_removed_or_changed_hook(self):
        self.install(claude_session_sync="enable")
        self.settings.write_text(json.dumps({"hooks": {"SessionStart": [self.user_group]}}) + "\n", encoding="utf-8")

        self.assertIn(f"Claude session sync hook is absent in '{self.settings}'.", self.validate()["errors"])

        changed = self.expected_group()
        changed["hooks"][0]["timeout"] = 30
        self.settings.write_text(json.dumps({"hooks": {"SessionStart": [changed]}}) + "\n", encoding="utf-8")
        self.assertIn(f"Claude session sync hook is different in '{self.settings}'.", self.validate()["errors"])
        self.assert_passed(self.install())

    def test_a_moved_claude_home_moves_the_hook(self):
        self.install(claude_session_sync="enable")
        moved = self.home / ".claude-moved"

        result = self.install(claude_home=str(moved))

        self.assert_passed(result)
        self.assertEqual(self.groups(), [])
        self.assertEqual(self.groups(moved / "settings.json"), [self.expected_group(moved)])
        self.assertTrue(any(w.startswith("Previous Claude settings were backed up to '") for w in result["warnings"]))
        self.assert_passed(self.validate(claude_home=str(moved)))

    def test_an_invalid_settings_file_fails_before_any_change(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_bytes(b'{"hooks": []}\n')

        self.assert_setup_error(
            f"Claude session hook check failed for '{self.settings}': claude skill sync failed: "
            f"Claude settings 'hooks' must be an object: {self.settings}",
            claude_session_sync="enable",
        )
        self.assertFalse(self.agents.exists())


if __name__ == "__main__":
    unittest.main()
