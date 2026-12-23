from __future__ import annotations

import json
import unittest
from pathlib import Path

from scripts.tests.test_setup_core import backups
from scripts.tests.test_setup_adapters import (
    AdapterTestCase,
    CONFIG_FRAGMENT,
    HAS_TOMLLIB,
    MANAGED_SUFFIX,
    SETTINGS_FRAGMENT,
    sha256_bytes,
)


class NativeConfigTests(AdapterTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.publish(
            "use fixture native config fragments",
            {
                "setup/claude-local/settings.fragment.json": json.dumps(SETTINGS_FRAGMENT, indent=2) + "\n",
                "setup/codex-local/config.fragment.toml": CONFIG_FRAGMENT,
            },
        )
        self.settings = self.claude / "settings.json"
        self.config = self.codex / "config.toml"

    def write_json(self, path: Path, data: object, indent: int = 2) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=indent) + "\n", encoding="utf-8")

    def read_json(self, path: Path) -> object:
        return json.loads(path.read_text(encoding="utf-8"))

    def test_enabling_the_settings_fragment_merges_and_records_it(self):
        self.write_json(self.settings, {"theme": "dark", "permissions": {"allow": ["Read"]}}, indent=4)

        result = self.install(claude_settings_sync="enable")

        self.assert_passed(result)
        self.assertTrue(result["claudeSettingsSyncEnabled"])
        self.assertEqual(
            self.read_json(self.settings),
            {
                "theme": "dark",
                "permissions": {"allow": ["Read"], "defaultMode": "plan"},
                "autoCompactWindow": 300000,
                "deniedMcpServers": [{"serverName": "fixture"}],
                "env": {"AGENTS_ROOT": str(self.agents)},
            },
        )
        self.assertIn('\n    "theme"', self.settings.read_text(encoding="utf-8"))
        recorded = self.state()["claudeSettingsSync"]
        fragment = self.repo / "setup" / "claude-local" / "settings.fragment.json"
        self.assertEqual(
            (recorded["enabled"], recorded["targetPath"], recorded["fragmentPath"], recorded["fragmentSha256"]),
            (True, str(self.settings), str(fragment), sha256_bytes(fragment.read_bytes())),
        )
        self.assertEqual(sorted(recorded["owned"]), ["/autoCompactWindow", "/deniedMcpServers", "/env/AGENTS_ROOT", "/permissions/defaultMode"])
        self.assertTrue(any(w.startswith("Claude settings fragment target was backed up to '") for w in result["warnings"]))
        self.assertEqual(len(backups(self.claude)), 1)

        rerun = self.install()

        self.assert_passed(rerun)
        self.assertEqual(len(backups(self.claude)), 1)
        self.assertEqual(self.state()["claudeSettingsSync"], recorded)

    def test_the_settings_fragment_follows_the_repository_and_disable_keeps_user_values(self):
        self.write_json(self.settings, {"theme": "dark"})
        self.install(claude_settings_sync="enable")
        changed = {key: value for key, value in SETTINGS_FRAGMENT.items() if key != "autoCompactWindow"}
        changed["permissions"] = {"defaultMode": "acceptEdits"}
        self.publish("change the settings fragment", {"setup/claude-local/settings.fragment.json": json.dumps(changed) + "\n"})

        self.assert_passed(self.install())

        settings = self.read_json(self.settings)
        self.assertNotIn("autoCompactWindow", settings)
        self.assertEqual(settings["permissions"], {"defaultMode": "acceptEdits"})
        settings["env"]["AGENTS_ROOT"] = "mine"
        self.write_json(self.settings, settings)

        result = self.install(claude_settings_sync="disable")

        self.assert_passed(result)
        self.assertFalse(result["claudeSettingsSyncEnabled"])
        self.assertEqual(self.read_json(self.settings), {"theme": "dark", "env": {"AGENTS_ROOT": "mine"}})
        self.assertIn("Claude settings fragment left user-modified value(s) unchanged: /env/AGENTS_ROOT.", result["warnings"])
        self.assertEqual(
            self.state()["claudeSettingsSync"],
            {"enabled": False, "targetPath": str(self.settings), "fragmentPath": None, "fragmentSha256": None, "owned": {}},
        )

    def test_a_moved_claude_home_cleans_up_the_previous_settings_first(self):
        self.install(claude_settings_sync="enable")
        moved = self.home / ".claude-moved"

        result = self.install(claude_home=str(moved))

        self.assert_passed(result)
        self.assertEqual(self.read_json(self.settings), {})
        self.assertEqual(self.read_json(moved / "settings.json")["autoCompactWindow"], 300000)
        self.assertEqual(self.state()["claudeSettingsSync"]["targetPath"], str(moved / "settings.json"))
        self.assertTrue(any(w.startswith("Previous Claude settings fragment target was backed up to '") for w in result["warnings"]))
        self.assert_passed(self.validate(claude_home=str(moved)))

    def test_validation_reports_a_drifted_settings_target(self):
        self.install(claude_settings_sync="enable")
        self.settings.unlink()

        self.assertIn(f"Claude settings fragment is absent in '{self.settings}'.", self.validate()["errors"])

        self.write_json(self.settings, {"autoCompactWindow": 1})
        self.assertIn(f"Claude settings fragment is different in '{self.settings}'.", self.validate()["errors"])
        self.assert_passed(self.install())

    def test_an_invalid_settings_file_fails_before_any_change(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_bytes(b"{")

        self.assert_setup_error(
            f"Claude settings fragment check failed for '{self.settings}': claude skill sync failed: "
            f"Claude settings is invalid JSON and will not be rewritten: {self.settings}",
            claude_settings_sync="enable",
        )
        self.assertFalse(self.agents.exists())
        self.assertFalse(self.client_file("Claude").exists())

    @unittest.skipUnless(HAS_TOMLLIB, "The Codex config helper needs tomllib")
    def test_enabling_the_codex_fragment_marks_its_lines(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_bytes(b'approval_policy = "never"\n\n[features]\nother = 1\n')

        result = self.install(codex_config_sync="enable")

        self.assert_passed(result)
        self.assertTrue(result["codexConfigSyncEnabled"])
        text = self.config.read_text(encoding="utf-8")
        for line in ('model = "fixture-model"', 'model_reasoning_effort = "high"', "memories = true"):
            self.assertIn(line + MANAGED_SUFFIX, text)
        self.assertIn('approval_policy = "never"\n', text)
        self.assertIn("other = 1\n", text)
        recorded = self.state()["codexConfigSync"]
        self.assertEqual((recorded["enabled"], recorded["targetPath"], recorded["owned"]), (True, str(self.config), {}))
        self.assertTrue(any(w.startswith("Codex config fragment target was backed up to '") for w in result["warnings"]))

        self.publish("change the config fragment", {"setup/codex-local/config.fragment.toml": 'model = "other-model"\n'})
        self.assert_passed(self.install())
        text = self.config.read_text(encoding="utf-8")
        self.assertIn('model = "other-model"' + MANAGED_SUFFIX, text)
        self.assertNotIn("memories", text)

        result = self.install(codex_config_sync="disable")

        self.assert_passed(result)
        self.assertNotIn("agent-context:managed", self.config.read_text(encoding="utf-8"))
        self.assertFalse(self.state()["codexConfigSync"]["enabled"])

    @unittest.skipUnless(HAS_TOMLLIB, "The Codex config helper needs tomllib")
    def test_the_codex_stop_hook_is_merged_and_its_trust_step_is_a_warning(self):
        handler = {"type": "command", "command": "python3 \"{{repositoryPath}}/scripts/finisher_check.py\"",
                   "statusMessage": "Agent Context finisher check"}
        self.publish("add the hooks fragment",
                     {"setup/codex-local/hooks.fragment.json": json.dumps({"hooks": {"Stop": [{"hooks": [handler]}]}}) + "\n"})
        hooks = self.codex / "hooks.json"
        user_group = {"hooks": [{"type": "command", "command": "user-stop"}]}
        self.write_json(hooks, {"hooks": {"Stop": [user_group]}})

        result = self.install(codex_config_sync="enable")

        self.assert_passed(result)
        stop = self.read_json(hooks)["hooks"]["Stop"]
        self.assertEqual(stop[0], user_group)
        self.assertEqual(len(stop), 2)
        self.assertNotIn("{{repositoryPath}}", stop[1]["hooks"][0]["command"])
        self.assertEqual(sum("through /hooks" in w for w in result["warnings"]), 1)
        self.assertFalse(any("through /hooks" in w for w in self.install()["warnings"]))

        self.assert_passed(self.install(codex_config_sync="disable"))
        self.assertEqual(self.read_json(hooks)["hooks"]["Stop"], [user_group])

    @unittest.skipUnless(HAS_TOMLLIB, "The Codex config helper needs tomllib")
    def test_an_enabled_fragment_is_kept_when_its_client_is_not_selected(self):
        self.install(claude_settings_sync="enable", codex_config_sync="enable")
        recorded = self.state()

        claude_only = self.install(clients=["Claude"])
        codex_only = self.install(clients=["Codex"])

        for result in (claude_only, codex_only):
            self.assert_passed(result)
            self.assertTrue(result["claudeSettingsSyncEnabled"])
            self.assertTrue(result["codexConfigSyncEnabled"])
        self.assertEqual(self.state()["codexConfigSync"], recorded["codexConfigSync"])
        self.assertEqual(self.state()["claudeSettingsSync"], recorded["claudeSettingsSync"])
        self.config.write_bytes(self.config.read_bytes().replace(b"fixture-model", b"user-model"))
        self.assertIn(f"Codex config fragment is different in '{self.config}'.", self.validate()["errors"])

    @unittest.skipUnless(HAS_TOMLLIB, "The Codex config helper needs tomllib")
    def test_an_unselected_client_drift_is_a_warning_naming_its_setup_run(self):
        self.install(claude_settings_sync="enable", codex_config_sync="enable")
        self.config.write_bytes(self.config.read_bytes().replace(b"fixture-model", b"user-model"))
        drift = f"Codex config fragment is different in '{self.config}'."

        claude_only = self.validate(clients=["Claude"])
        selected = self.validate(clients=["Claude", "Codex"])
        claude_setup = self.install(clients=["Claude"], skip_client_instructions=True)

        for result in (claude_only, claude_setup):
            self.assert_passed(result)
            self.assertIn(f"{drift} Rerun setup for Codex.", result["warnings"])
        self.assertEqual(selected["status"], "failed")
        self.assertIn(drift, selected["errors"])

    @unittest.skipUnless(HAS_TOMLLIB, "The Codex config helper needs tomllib")
    def test_an_invalid_config_file_fails_before_any_change(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_bytes(b"model = \n")

        self.assert_setup_error(
            f"Codex config fragment check failed for '{self.config}': codex config sync failed: "
            f"Codex config is invalid TOML and will not be rewritten: {self.config}",
            codex_config_sync="enable",
        )

        self.assertFalse(self.agents.exists())


if __name__ == "__main__":
    unittest.main()
