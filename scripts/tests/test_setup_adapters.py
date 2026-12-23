from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.render_bootstrap_fragments import BEGIN, CLIENTS, COMMON, END, expected_fragment
from scripts.tests.test_setup_core import CLIENT_FILES, ROOT, SetupTestCase, backups, make_dir_link
from agent_context_setup import adapters, claude_hook
from agent_context_setup.adapters import LEGACY_END, LEGACY_START, render_fragment
from agent_context_setup.native_config import CLAUDE_HELPER, load_helper
from agent_context_setup.state import STATE_FILE


NEWLINE = "\r\n" if os.name == "nt" else "\n"
HAS_TOMLLIB = sys.version_info >= (3, 11)
SETTINGS_FRAGMENT = {
    "autoCompactWindow": 300000,
    "permissions": {"defaultMode": "plan"},
    "deniedMcpServers": [{"serverName": "fixture"}],
    "env": {"AGENTS_ROOT": "{{agentsPath}}"},
}
CONFIG_FRAGMENT = 'model = "fixture-model"\nmodel_reasoning_effort = "high"\n\n[features]\nmemories = true\n'
MANAGED_SUFFIX = " # agent-context:managed"


def markers(label: str) -> tuple[str, str]:
    return f"<!-- BEGIN WBLD4A AGENT-CONTEXT {label} MANAGED BLOCK -->", f"<!-- END WBLD4A AGENT-CONTEXT {label} MANAGED BLOCK -->"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class AdapterTestCase(SetupTestCase):
    def definition(self, client: str, claude: Path | None = None) -> adapters.ClientDefinition:
        return adapters.client_definition(
            client,
            str(self.repo),
            str(self.agents),
            str(self.codex),
            str(claude or self.claude),
            str(self.copilot),
            str(self.antigravity),
        )

    def write_client(self, client: str, content: str | bytes) -> Path:
        path = self.client_file(client)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return path

    def client_text(self, client: str) -> str:
        return self.client_file(client).read_bytes().decode("utf-8")

    def write_state(self, state: dict[str, object]) -> None:
        (self.agents / STATE_FILE).write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


class InstructionTests(AdapterTestCase):
    def test_antigravity_preserves_user_skills_and_validates_discovery(self):
        skills_path = self.antigravity / "skills.json"
        skills_path.parent.mkdir(parents=True)
        shared = self.agents / "skills"
        user_config = {
            "inherits": [{"path": "personal.json"}],
            "entries": [{"path": "other", "exclude": ["private"]}, {"path": str(shared), "include_only": ["alpha"]}],
        }
        original = json.dumps(user_config).encode("utf-8")
        skills_path.write_bytes(original)
        rules = self.write_client("Antigravity", "# Personal rules\n")

        self.assert_passed(self.install(clients=["Antigravity"]))
        self.assertTrue(rules.read_text(encoding="utf-8").startswith("# Personal rules\n"))
        self.assertEqual(
            json.loads(skills_path.read_bytes()),
            {**user_config, "entries": [*user_config["entries"], {"path": str(shared)}]},
        )
        discovery_backups = [self.antigravity / name for name in backups(self.antigravity) if name.startswith("skills.json")]
        self.assertEqual([path.read_bytes() for path in discovery_backups], [original])
        self.assert_passed(self.validate())

        skills_path.write_bytes(original)
        self.assertIn("Missing unrestricted Antigravity skills entry", " ".join(self.validate()["errors"]))

    def test_antigravity_malformed_skills_config_blocks_setup_before_writes(self):
        rules = self.write_client("Antigravity", "# Personal rules\n")
        skills_path = self.antigravity / "skills.json"
        skills_path.write_bytes(b'{"entries":')

        self.assert_setup_error("Invalid Antigravity skills manifest", clients=["Antigravity"])

        self.assertEqual(rules.read_bytes(), b"# Personal rules\n")
        self.assertEqual(skills_path.read_bytes(), b'{"entries":')
        self.assertFalse((self.agents / STATE_FILE).exists())

    def test_each_client_block_is_rendered_from_its_fragment(self):
        result = self.install()

        self.assert_passed(result)
        recorded = {adapter["client"]: adapter for adapter in self.state()["adapters"]}
        for client in CLIENT_FILES:
            with self.subTest(client=client):
                definition = self.definition(client)
                text = self.client_text(client)
                block = adapters.managed_block(definition, NEWLINE)
                self.assertNotIn("{{", text)
                self.assertIn(str(self.repo), text)
                self.assertTrue(text.endswith(block + NEWLINE))
                self.assertEqual(recorded[client]["fragmentSha256"], sha256_bytes(definition.rendered_fragment.encode("utf-8")))
        self.assertEqual(self.client_text("Codex"), adapters.managed_block(self.definition("Codex"), NEWLINE) + NEWLINE)
        self.assertTrue(self.client_text("Copilot").startswith(f"---{NEWLINE}applyTo: '**'{NEWLINE}---{NEWLINE}{NEWLINE}"))

    def test_existing_files_keep_their_encoding_newlines_and_text(self):
        user = "User line one.\nUser line two.\n"
        original = b"\xff\xfe" + user.encode("utf-16-le")
        self.write_client("Codex", original)
        self.write_client("Claude", b"\xef\xbb\xbf" + user.replace("\n", "\r\n").encode("utf-8"))
        start, end = markers("CODEX")

        result = self.install()

        self.assert_passed(result)
        codex = self.client_file("Codex").read_bytes()
        self.assertTrue(codex.startswith(b"\xff\xfe"))
        codex_text = codex[2:].decode("utf-16-le")
        self.assertTrue(codex_text.startswith(f"User line one.\nUser line two.\n\n{start}\n"))
        self.assertTrue(codex_text.endswith(f"{end}\n"))
        self.assertNotIn("\r\n", codex_text)
        claude = self.client_file("Claude").read_bytes()
        self.assertTrue(claude.startswith(b"\xef\xbb\xbfUser line one.\r\nUser line two.\r\n\r\n<!-- BEGIN WBLD4A AGENT-CONTEXT CLAUDE"))
        self.assertEqual(claude.count(b"\n"), claude.count(b"\r\n"))
        [codex_backup] = backups(self.codex)
        self.assertEqual((self.codex / codex_backup).read_bytes(), original)
        self.assertEqual(len(backups(self.claude)), 1)

    def test_legacy_and_stale_client_blocks_are_replaced(self):
        self.write_client("Codex", f"Intro.\n{LEGACY_START}\nold\n{LEGACY_END}\nOutro.\n")
        copilot_start, copilot_end = markers("COPILOT")
        self.write_client("Copilot", f"---\napplyTo: '**'\n---\n\n{copilot_start}\nStale Copilot block body.\n{copilot_end}\n\nTail.\n")

        result = self.install()

        self.assert_passed(result)
        codex_start, codex_end = markers("CODEX")
        codex = self.client_text("Codex")
        self.assertTrue(codex.startswith(f"Intro.\n{codex_start}\n"))
        self.assertTrue(codex.endswith(f"{codex_end}\nOutro.\n"))
        self.assertNotIn(LEGACY_START, codex)
        copilot = self.client_text("Copilot")
        self.assertNotIn("Stale Copilot block body.", copilot)
        self.assertTrue(copilot.startswith(f"---\napplyTo: '**'\n---\n\n{copilot_start}\n"))
        self.assertTrue(copilot.endswith(f"{copilot_end}\n\nTail.\n"))

    def test_malformed_markers_fail_before_any_change(self):
        start, end = markers("CLAUDE")
        cases = {
            f"{start}\n{start}\n": "Malformed or duplicate Claude managed instruction markers.",
            f"{end}\nbody\n{start}\n": "Malformed Claude managed instruction block.",
            f"{LEGACY_START}\nx\n{LEGACY_END}\n{start}\ny\n{end}\n": "Both generic legacy and client-qualified managed instruction blocks exist in",
            f"{LEGACY_START}\n{LEGACY_START}\n": "Malformed or duplicate legacy managed instruction markers.",
        }
        for text, message in cases.items():
            with self.subTest(message=message):
                self.write_client("Claude", text)
                self.assert_setup_error(message)
                self.assertFalse(self.agents.exists())
                self.assertFalse(self.client_file("Codex").exists())
                self.assertEqual(self.client_text("Claude"), text)

    def test_copilot_frontmatter_gets_a_global_apply_to(self):
        self.write_client("Copilot", "---\nname: mine\n---\nBody.\n")

        self.assert_passed(self.install(clients=["Copilot"]))

        self.assertTrue(
            self.client_text("Copilot").startswith(f"---\nname: mine\napplyTo: '**'\n---\nBody.\n\n{markers('COPILOT')[0]}\n")
        )
        cases = {
            "---\napplyTo: 'src/**'\n---\n": "Copilot personal instructions use a restrictive applyTo value.",
            "---\nscope:\n  applyTo: '**'\n---\n": "Copilot personal instructions contain applyTo only as a nested field;",
            "---\napplyTo: '**'\napplyTo: \"**\"\n---\n": "Copilot personal instructions contain duplicate applyTo fields.",
            "---\nname: open\n": "Copilot personal instructions contain malformed YAML frontmatter.",
        }
        for text, message in cases.items():
            with self.subTest(message=message):
                self.write_client("Copilot", text)
                self.assert_setup_error(message, clients=["Copilot"])
                self.assertEqual(self.client_text("Copilot"), text)

    def test_validation_reports_edited_missing_and_inactive_blocks(self):
        self.install()
        start = markers("CODEX")[0]
        codex = self.client_file("Codex")
        codex.write_bytes(codex.read_bytes().replace((start + NEWLINE).encode(), (start + NEWLINE + "Edited." + NEWLINE).encode()))
        self.client_file("Claude").unlink()
        copilot = self.client_text("Copilot")
        self.write_client("Copilot", copilot[copilot.index("<!-- BEGIN"):])

        errors = self.validate()["errors"]

        self.assertIn("Codex managed instruction block does not match the current repository fragment.", errors)
        self.assertIn(f"Missing Claude instruction bootstrap: {self.client_file('Claude')}", errors)
        self.assertIn("Copilot personal instructions are missing globally applicable applyTo metadata.", errors)
        self.write_client("Codex", f"{LEGACY_START}\nold\n{LEGACY_END}\n")
        self.assertIn(
            "Legacy managed instruction block remains beside or instead of the Codex managed block.", self.validate()["errors"]
        )
        self.assertEqual(self.validate(clients=["Claude"])["clients"], ["Claude"])

        self.assert_passed(self.install())

    def test_a_codex_override_is_reported(self):
        override = self.codex / "AGENTS.override.md"
        override.parent.mkdir(parents=True)
        override.write_bytes(b"Override.\n")

        result = self.install()

        self.assert_passed(result)
        self.assertIn(f"Codex override takes precedence over the managed AGENTS.md bootstrap: {override}", result["warnings"])
        self.assertFalse(any("Codex override" in warning for warning in self.validate(clients=["Claude"])["warnings"]))

    def test_unusable_targets_are_refused_before_any_change(self):
        self.client_file("Codex").mkdir(parents=True)
        self.assert_setup_error(f"Client instruction target is not a regular file: {self.client_file('Codex')}")
        self.client_file("Codex").rmdir()
        self.write_client("Codex", b"Caf\xe9\n")
        self.assert_setup_error(f"Cannot decode '{self.client_file('Codex')}' as utf8-no-bom:")
        self.client_file("Codex").unlink()
        real = self.base / "real-instructions"
        real.mkdir()
        self.copilot.mkdir(parents=True)
        make_dir_link(self.copilot / "instructions", real)
        self.assert_setup_error(
            f"Copilot instruction target contains or traverses a symbolic link or junction: {self.copilot / 'instructions'}"
        )
        self.assertFalse(self.agents.exists())

    def test_a_missing_fragment_fails_before_any_change(self):
        self.publish("remove the Copilot fragment", removed=("setup/copilot-local/copilot-instructions.md",))

        self.assert_setup_error(
            f"Client bootstrap fragment is missing: {self.repo / 'setup' / 'copilot-local' / 'copilot-instructions.md'}"
        )

        self.assertFalse(self.agents.exists())
        self.assert_passed(self.install(clients=["Codex", "Claude"]))


class RenderingTests(unittest.TestCase):
    TEXT = 'Run `{{PYTHON}} "{{REPOSITORY_PATH}}\\scripts\\x.py" --root "{{AGENTS_PATH}}\\skills\\<skill>\\SKILL.md"` in {{REPOSITORY_PATH}}; keep a\\b.\n'

    def test_windows_keeps_the_fragment_separators(self):
        self.assertEqual(
            render_fragment(self.TEXT, "C:\\Repo", "C:\\Agents", windows=True),
            'Run `python "C:\\Repo\\scripts\\x.py" --root "C:\\Agents\\skills\\<skill>\\SKILL.md"` in C:\\Repo; keep a\\b.',
        )

    def test_posix_turns_only_the_fragment_separators(self):
        self.assertEqual(
            render_fragment(self.TEXT, "/home/u/odd\\name", "/home/u/.agents", windows=False),
            'Run `python3 "/home/u/odd\\name/scripts/x.py" --root "/home/u/.agents/skills/<skill>/SKILL.md"` in /home/u/odd\\name; keep a\\b.',
        )

    def test_shared_bootstrap_blocks_match_their_source(self):
        common = (ROOT / COMMON).read_text(encoding="utf-8")
        for relative, profile, python in CLIENTS:
            with self.subTest(fragment=relative):
                text = (ROOT / relative).read_text(encoding="utf-8")
                self.assertEqual(text, expected_fragment(text, common, profile, python))

    def test_shared_bootstrap_regeneration_preserves_client_specific_text(self):
        source = "Run {{PYTHON_COMMAND}} for {{RUNTIME_PROFILE}}.\n"
        fragment = f"Client-specific prefix\n{BEGIN}\nstale\n{END}\nClient-specific suffix\n"
        expected = f"Client-specific prefix\n{BEGIN}\nRun python for claude-local.\n{END}\nClient-specific suffix\n"
        self.assertEqual(expected_fragment(fragment, source, "claude-local", "python"), expected)
        with self.assertRaises(ValueError):
            expected_fragment(fragment.replace(END, ""), source, "claude-local", "python")

    def test_every_client_fragment_renders_posix_paths(self):
        for relative in (
            "setup/codex-local/AGENTS.fragment.md",
            "setup/claude-local/CLAUDE.fragment.md",
            "setup/copilot-local/copilot-instructions.md",
        ):
            with self.subTest(fragment=relative):
                text = adapters.read_text_file(str(ROOT / relative)).text
                rendered = render_fragment(text, "/r", "/a", windows=False, permission_profile="trusted")
                self.assertNotIn("{{", rendered)
                self.assertIn("`trusted`", rendered)
                self.assertNotIn("/r\\", rendered)
                self.assertNotIn("/a\\", rendered)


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


class LoadHelperTests(unittest.TestCase):
    def test_a_loaded_helper_leaves_no_bytecode_in_the_checkout(self):
        with tempfile.TemporaryDirectory() as checkout:
            Path(checkout, "scripts").mkdir()
            Path(checkout, "scripts", "bytecode_fixture_helper.py").write_text("VALUE = 1\n", encoding="utf-8")

            with mock.patch.object(sys, "dont_write_bytecode", False):
                helper = load_helper(checkout, ("scripts", "bytecode_fixture_helper.py"), "Fixture helper")

            self.assertEqual(helper.VALUE, 1)
            self.assertFalse(Path(checkout, "scripts", "__pycache__").exists())


if __name__ == "__main__":
    unittest.main()
