from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock
from scripts.tests.support import load_module

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "setup" / "codex-local" / "codex_config_sync.py"
FRAGMENT_FILE = ROOT / "setup" / "codex-local" / "config.fragment.toml"
HOOKS_FRAGMENT_FILE = ROOT / "setup" / "codex-local" / "hooks.fragment.json"
MARKER = "# agent-context:managed"
REPOSITORY = {"repositoryPath": "D:/checkout/agent-context"}


codex_sync = load_module("codex_config_sync_under_test", HELPER)

SMALL_FRAGMENT = """\
model = "gpt-6-sol"
approval_policy = "on-request"

[agents]
max_concurrent_threads_per_session = 3

[features]
memories = true
goals = true
"""

REALISTIC_CONFIG = """\
model = "gpt-6-sol"
model_reasoning_effort = "high"
approval_policy = "never"

notify = [ "C:\\\\tools\\\\codex-notify.exe", "turn-ended" ]

[windows]
sandbox = "unelevated"

[projects."c:\\\\work\\\\repo"]
trust_level = "trusted"

[agents]
default_subagent_model = "gpt-5.6-luna"

[features]
memories = true

[features.context_management]
experimental_mode = true

[memories]
use_memories = true
"""


def run_helper(*arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(HELPER), *arguments], capture_output=True, text=True, check=False,
        env={**os.environ, "AGENT_CONTEXT_CODEX": "none"},
    )


class CodexConfigTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.base = Path(self._temporary.name)
        self.config = self.base / ".codex" / "config.toml"
        self.fragment = self.base / "config.fragment.toml"
        self.fragment.write_text(SMALL_FRAGMENT, encoding="utf-8")

    def write_config(self, content: bytes | str) -> None:
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))

    def apply(self, action: str = "install", fragment: Path | None = None, placeholders=None):
        return codex_sync.config_fragment(action, self.config, fragment or self.fragment, placeholders or {})

    def text(self) -> str:
        return self.config.read_bytes().decode("utf-8")

    def backups(self) -> list[Path]:
        return sorted(self.config.parent.glob("config.toml.backup-*"))

    def managed_lines(self) -> list[str]:
        return [line for line in self.text().splitlines() if line.endswith(MARKER)]


class InstallTests(CodexConfigTestCase):
    def test_a_missing_file_is_created_and_the_install_is_idempotent(self):
        result, code = self.apply()
        self.assertEqual((result["status"], code), ("installed", 0))
        self.assertIsNone(result["backup"])
        self.assertEqual(result["inserted"], 5)
        written = self.config.read_bytes()
        self.assertEqual(
            tomllib.loads(self.text()),
            {
                "model": "gpt-6-sol",
                "approval_policy": "on-request",
                "agents": {"max_concurrent_threads_per_session": 3},
                "features": {"memories": True, "goals": True},
            },
        )
        self.assertEqual(
            self.text().splitlines(),
            [
                f'model = "gpt-6-sol" {MARKER}',
                f'approval_policy = "on-request" {MARKER}',
                "",
                f"[agents] {MARKER}",
                f"max_concurrent_threads_per_session = 3 {MARKER}",
                "",
                f"[features] {MARKER}",
                f"memories = true {MARKER}",
                f"goals = true {MARKER}",
            ],
        )
        self.assertTrue(written.endswith(b"\n") and not written.endswith(b"\n\n"))

        again, code = self.apply()
        self.assertEqual((again["status"], again["backup"], code), ("unchanged", None, 0))
        self.assertEqual(self.config.read_bytes(), written)
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.apply("check")[0]["status"], "present")

    def test_existing_keys_are_adopted_replaced_and_missing_keys_land_in_their_own_table(self):
        self.write_config(REALISTIC_CONFIG)
        original = self.text()
        result, _ = self.apply()
        self.assertEqual(result["status"], "installed")
        self.assertEqual((result["adopted"], result["replaced"], result["inserted"]), (2, 1, 2))
        backup = Path(result["backup"])
        self.assertEqual(backup.read_text(encoding="utf-8"), original)

        data = tomllib.loads(self.text())
        self.assertEqual(data["approval_policy"], "on-request")
        self.assertEqual(data["agents"]["max_concurrent_threads_per_session"], 3)
        self.assertEqual(data["features"], {"memories": True, "goals": True, "context_management": {"experimental_mode": True}})
        self.assertEqual(data["notify"], ["C:\\tools\\codex-notify.exe", "turn-ended"])
        self.assertEqual(data["projects"], {"c:\\work\\repo": {"trust_level": "trusted"}})
        self.assertEqual(data["windows"], {"sandbox": "unelevated"})
        self.assertEqual(data["memories"], {"use_memories": True})
        unmanaged = [line for line in self.text().splitlines() if not line.endswith(MARKER)]
        expected_unmanaged = [
            line
            for line in original.splitlines()
            if line not in ('model = "gpt-6-sol"', 'approval_policy = "never"', "memories = true")
        ]
        self.assertEqual(unmanaged, expected_unmanaged)
        lines = self.text().splitlines()
        agents = lines.index("[agents]")
        self.assertEqual(lines[agents + 1], 'default_subagent_model = "gpt-5.6-luna"')
        self.assertTrue(lines[agents + 2].startswith("max_concurrent_threads_per_session = 3"))
        features = lines.index("[features]")
        self.assertTrue(lines[features + 1].startswith("memories = true"))
        self.assertTrue(lines[features + 2].startswith("goals = true"))
        self.assertEqual(lines[features + 3], "")
        self.assertEqual(lines[features + 4], "[features.context_management]")

        self.assertEqual(self.apply()[0]["status"], "unchanged")

    def test_root_keys_are_inserted_before_the_first_table(self):
        self.write_config('[projects."x"]\ntrust_level = "trusted"\n')
        self.apply()
        lines = self.text().splitlines()
        self.assertEqual(lines[0], f'model = "gpt-6-sol" {MARKER}')
        self.assertEqual(lines[1], f'approval_policy = "on-request" {MARKER}')
        self.assertEqual(lines[2], "")
        self.assertEqual(lines[3], '[projects."x"]')
        self.assertEqual(tomllib.loads(self.text())["projects"], {"x": {"trust_level": "trusted"}})

    def test_root_keys_follow_existing_root_keys_not_trailing_comments(self):
        self.write_config('# Codex settings\nmodel_verbosity = "low"\n# tail comment\n\n[windows]\nsandbox = "x"\n')
        self.apply()
        lines = self.text().splitlines()
        self.assertEqual(lines[:2], ["# Codex settings", 'model_verbosity = "low"'])
        self.assertEqual(lines[2], f'model = "gpt-6-sol" {MARKER}')
        self.assertEqual(lines[4], "# tail comment")

    def test_new_tables_are_appended_and_removal_drops_adopted_lines_too(self):
        self.write_config('model = "gpt-6-sol"\napproval_policy = "on-request"\n\n[windows]\nsandbox = "x"\n')
        self.apply()
        self.assertIn(f"[agents] {MARKER}", self.text())
        removed, _ = self.apply("remove")
        self.assertEqual(removed["status"], "removed")
        self.assertEqual(self.text(), '[windows]\nsandbox = "x"\n')
        self.assertEqual(self.apply("remove")[0]["status"], "absent")

    def test_removal_of_inserted_content_is_exact(self):
        original = '[windows]\nsandbox = "x"\n'
        self.write_config(original)
        self.apply()
        self.assertNotEqual(self.text(), original)
        self.apply("remove")
        self.assertEqual(self.text(), original)

    def test_managed_and_unmanaged_lines_with_other_values_are_replaced(self):
        self.write_config(f'model = "old" {MARKER}\napproval_policy = "never" # note\n')
        result, _ = self.apply()
        self.assertEqual(result["replaced"], 2)
        lines = self.text().splitlines()
        self.assertEqual(lines[0], f'model = "gpt-6-sol" {MARKER}')
        self.assertEqual(lines[1], f'approval_policy = "on-request" {MARKER}')

    def test_an_int_is_not_treated_as_a_bool(self):
        self.write_config("[features]\nmemories = 1\n")
        result, _ = self.apply()
        self.assertEqual(result["replaced"], 1)
        self.assertIs(tomllib.loads(self.text())["features"]["memories"], True)

    def test_crlf_bom_and_a_missing_trailing_newline_are_preserved(self):
        self.write_config(b'\xef\xbb\xbfmodel = "old"\r\n\r\n[windows]\r\nsandbox = "x"')
        self.apply()
        raw = self.config.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        text = raw[3:].decode("utf-8")
        self.assertNotIn("\n\n", text.replace("\r\n", ""))
        self.assertEqual(text.count("\n"), text.count("\r\n"))
        self.assertTrue(text.endswith("\n"))
        self.assertEqual(tomllib.loads(text)["agents"], {"max_concurrent_threads_per_session": 3})
        self.assertEqual(self.apply()[0]["status"], "unchanged")
        self.apply("remove")
        self.assertEqual(self.config.read_bytes().decode("utf-8-sig").replace("\r\n", "\n").strip(), '[windows]\nsandbox = "x"')

    def test_values_that_look_like_headers_are_not_headers(self):
        original = (
            'notes = """\n[agents]\nmodel = "not a key"\n"""\n'
            "matrix = [\n  [1, 2],\n  [3, 4],\n]\n"
            "inline = { a = [1, 2] }  # trailing\n"
            "[windows]\nsandbox = \"x\"\n"
        )
        self.write_config(original)
        self.apply()
        data = tomllib.loads(self.text())
        self.assertEqual(data["notes"], '[agents]\nmodel = "not a key"\n')
        self.assertEqual(data["matrix"], [[1, 2], [3, 4]])
        self.assertEqual(data["agents"], {"max_concurrent_threads_per_session": 3})
        self.assertEqual(data["model"], "gpt-6-sol")
        self.apply("remove")
        self.assertEqual(self.text(), original)

    def test_a_stale_managed_line_and_its_empty_created_table_are_removed(self):
        self.apply()
        shrunk = self.base / "shrunk.toml"
        shrunk.write_text('model = "gpt-6-sol"\n', encoding="utf-8")
        result, _ = self.apply(fragment=shrunk)
        self.assertEqual(result["removed"], 4)
        self.assertEqual(self.text(), f'model = "gpt-6-sol" {MARKER}\n')

    def test_a_table_the_user_filled_survives_removal_without_its_marker(self):
        self.apply()
        self.write_config(self.text().replace(f"[agents] {MARKER}\n", f"[agents] {MARKER}\nmine = 1\n"))
        self.apply("remove")
        data = tomllib.loads(self.text())
        self.assertEqual(data, {"agents": {"mine": 1}})
        self.assertNotIn("agent-context", self.text())

    def test_quoted_and_dotted_keys_are_matched_by_their_full_path(self):
        self.write_config('"model" = "old"\n[agents]\n"max_concurrent_threads_per_session" = 9\n')
        self.apply()
        data = tomllib.loads(self.text())
        self.assertEqual(data["model"], "gpt-6-sol")
        self.assertEqual(data["agents"]["max_concurrent_threads_per_session"], 3)
        self.assertIn(f'"model" = "gpt-6-sol" {MARKER}', self.text())

    def test_placeholders_are_resolved_and_escaped_in_values_only(self):
        self.fragment.write_text(
            "# {{unknownButInAComment}} is fine here\n"
            'sqlite_home = "{{codexHome}}"\nnote = "{{agentsPath}}/skills"\n',
            encoding="utf-8",
        )
        placeholders = {"codexHome": 'D:\\Users\\me\\.codex "x"', "agentsPath": "D:\\Users\\me\\.agents"}
        self.apply(placeholders=placeholders)
        data = tomllib.loads(self.text())
        self.assertEqual(data["sqlite_home"], placeholders["codexHome"])
        self.assertEqual(data["note"], "D:\\Users\\me\\.agents/skills")
        self.assertEqual(self.apply(placeholders=placeholders)[0]["status"], "unchanged")

        with self.assertRaisesRegex(codex_sync.SyncError, "Unknown placeholder '{{agentsPath}}'"):
            self.apply(placeholders={"codexHome": "x"})


class CheckTests(CodexConfigTestCase):
    def test_check_statuses(self):
        result, code = self.apply("check")
        self.assertEqual((result["status"], code), ("absent", 3))
        self.assertFalse(self.config.exists())

        self.write_config(REALISTIC_CONFIG)
        self.assertEqual(self.apply("check")[0]["status"], "absent")

        self.apply()
        self.assertEqual(self.apply("check"), ({"status": "present", "config": str(self.config)}, 0))

        self.write_config(self.text().replace('"gpt-6-sol"', '"other"', 1))
        result, code = self.apply("check")
        self.assertEqual((result["status"], code), ("different", 3))


class FailClosedTests(CodexConfigTestCase):
    def assert_refused(self, content: bytes | str, pattern: str, action: str = "install") -> None:
        self.write_config(content)
        before = self.config.read_bytes()
        with self.assertRaisesRegex(codex_sync.SyncError, pattern):
            self.apply(action)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(self.backups(), [])

    def test_invalid_toml_is_never_rewritten(self):
        self.assert_refused('model = "unterminated\n', "invalid TOML")
        self.assert_refused("model = \n", "invalid TOML")

    def test_non_utf8_config_is_never_rewritten(self):
        self.assert_refused(b"\xff\xfemodel = 1\n", "not UTF-8")

    def test_stray_and_malformed_markers_fail_closed(self):
        self.assert_refused(f'{MARKER}\nmodel = "x"\n', "stray managed marker")
        self.assert_refused(f'model = "x" {MARKER} and more\n', "malformed managed marker")

    def test_a_scalar_that_clashes_with_a_fragment_table_fails_closed(self):
        self.assert_refused('agents = "text"\n', "failed verification|clashes|invalid TOML|expected content")

    def test_dotted_key_tables_cannot_be_reopened(self):
        self.assert_refused("features.memories = false\n", "failed verification|expected content")

    def test_array_of_tables_targets_fail_closed(self):
        self.assert_refused("[[agents]]\nname = 'x'\n", "failed verification|clashes|expected content")

    def test_the_target_must_be_a_regular_file(self):
        self.config.mkdir(parents=True)
        with self.assertRaisesRegex(codex_sync.SyncError, "not a regular file"):
            self.apply()

    def test_removal_ignores_content_without_markers(self):
        self.write_config(REALISTIC_CONFIG)
        before = self.config.read_bytes()
        result, _ = self.apply("remove")
        self.assertEqual(result["status"], "absent")
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(self.backups(), [])

    def test_removal_does_not_need_the_fragment_file(self):
        self.apply()
        result, _ = self.apply("remove", fragment=self.base / "gone.toml")
        self.assertEqual(result["status"], "removed")
        self.assertEqual(self.text().strip(), "")


class FragmentValidationTests(CodexConfigTestCase):
    def assert_fragment_refused(self, content: str, pattern: str) -> None:
        self.fragment.write_text(content, encoding="utf-8")
        with self.assertRaisesRegex(codex_sync.SyncError, pattern):
            self.apply()
        self.assertFalse(self.config.exists())

    def test_invalid_fragments_are_refused(self):
        self.assert_fragment_refused('model = "x\n', "unterminated string")
        self.assert_fragment_refused("[[agents]]\nname = 'x'\n", "array-of-tables")
        self.assert_fragment_refused(f'model = "x" {MARKER}\n', "must not carry the managed marker")
        self.assert_fragment_refused('model = "x"\nmodel = "y"\n', "not valid TOML")

    def test_a_missing_fragment_is_refused(self):
        with self.assertRaisesRegex(codex_sync.SyncError, "Cannot read the Codex config fragment"):
            self.apply(fragment=self.base / "absent.toml")

    def test_the_shipped_fragment_is_portable_and_contains_no_secrets(self):
        text = FRAGMENT_FILE.read_text(encoding="utf-8")
        data = tomllib.loads(text)
        self.assertNotIn("notify", data)
        self.assertNotIn("projects", data)
        content = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotRegex(content, r"[A-Za-z]:[\\/]|/Users/|/home/", "no absolute machine path")
        for secret in ("token", "secret", "password", "api_key", "apikey", "credential", "auth"):
            self.assertNotIn(secret, content.lower())
        self.assertNotIn("agent-context:managed", text)

    def test_the_shipped_fragment_applies_cleanly_to_a_realistic_file(self):
        self.write_config(REALISTIC_CONFIG)
        result, _ = codex_sync.config_fragment("install", self.config, FRAGMENT_FILE, REPOSITORY)
        self.assertEqual(result["status"], "installed")
        self.assertEqual(result["hooks"], "installed")
        data = tomllib.loads(self.text())
        self.assertEqual(data["projects"], {"c:\\work\\repo": {"trust_level": "trusted"}})
        self.assertEqual(data["features"]["goals"], True)
        self.assertEqual(codex_sync.config_fragment("check", self.config, FRAGMENT_FILE, REPOSITORY)[1], 0)
        codex_sync.config_fragment("remove", self.config, FRAGMENT_FILE, {})
        self.assertNotIn("agent-context", self.text())
        self.assertEqual(tomllib.loads(self.text())["projects"], data["projects"])
        self.assertFalse((self.config.parent / "hooks.json").exists())


class StopHookTests(CodexConfigTestCase):
    USER_HOOKS = {
        "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": "notify-me", "timeout": 5}]}],
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard"}]}],
        },
        "note": "kept",
    }

    def setUp(self) -> None:
        super().setUp()
        (self.base / "hooks.fragment.json").write_bytes(HOOKS_FRAGMENT_FILE.read_bytes())
        self.hooks = self.config.parent / "hooks.json"

    def write_hooks(self, data: object) -> None:
        self.hooks.parent.mkdir(parents=True, exist_ok=True)
        self.hooks.write_text(json.dumps(data), encoding="utf-8")

    def read_hooks(self) -> dict:
        return json.loads(self.hooks.read_text(encoding="utf-8"))

    def managed(self, data: dict) -> list[dict]:
        return [handler for group in data["hooks"].get("Stop", []) for handler in group["hooks"]
                if handler.get("statusMessage") == codex_sync.HOOK_MARKER]

    def test_install_keeps_the_users_hooks_and_asks_for_trust(self):
        self.write_hooks(self.USER_HOOKS)
        result, code = self.apply(placeholders=REPOSITORY)
        self.assertEqual((result["status"], result["hooks"], code), ("installed", "installed", 0))
        self.assertTrue(any("/hooks" in notice for notice in result["notices"]))
        self.assertTrue(any("backed up" in notice for notice in result["notices"]))
        data = self.read_hooks()
        self.assertEqual(data["note"], "kept")
        self.assertEqual(data["hooks"]["PreToolUse"], self.USER_HOOKS["hooks"]["PreToolUse"])
        self.assertEqual(data["hooks"]["Stop"][0], self.USER_HOOKS["hooks"]["Stop"][0])
        [handler] = self.managed(data)
        self.assertEqual(handler["commandWindows"], 'python "D:/checkout/agent-context/scripts/run_optional_hook.py" finisher_check.py --client codex')
        self.assertEqual(handler["command"], 'python3 "D:/checkout/agent-context/scripts/run_optional_hook.py" finisher_check.py --client codex')

        written = self.hooks.read_bytes()
        again, _ = self.apply(placeholders=REPOSITORY)
        self.assertEqual((again["status"], again["hooks"], again["notices"]), ("unchanged", "unchanged", []))
        self.assertEqual(self.hooks.read_bytes(), written)
        self.assertEqual(self.apply("check", placeholders=REPOSITORY)[0]["status"], "present")

    def test_a_changed_hook_is_different_and_reinstalled_once(self):
        self.apply(placeholders=REPOSITORY)
        data = self.read_hooks()
        self.managed(data)[0]["timeout"] = 1
        data["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": "mine"}]})
        self.write_hooks(data)
        result, code = self.apply("check", placeholders=REPOSITORY)
        self.assertEqual((result["status"], code), ("different", 3))
        self.assertEqual(self.apply("check", placeholders={"repositoryPath": "E:/elsewhere"})[1], 3)
        self.assertEqual(self.apply(placeholders=REPOSITORY)[0]["hooks"], "installed")
        repaired = self.read_hooks()
        self.assertEqual(len(self.managed(repaired)), 1)
        self.assertEqual(self.managed(repaired)[0]["timeout"], 30)
        self.assertIn({"hooks": [{"type": "command", "command": "mine"}]}, repaired["hooks"]["Stop"])

    def test_remove_drops_only_the_managed_handler(self):
        self.write_hooks(self.USER_HOOKS)
        self.apply(placeholders=REPOSITORY)
        data = self.read_hooks()
        data["hooks"]["Stop"][-1]["hooks"].append({"type": "command", "command": "shared-group"})
        self.write_hooks(data)
        result, _ = self.apply("remove")
        self.assertEqual(result["hooks"], "removed")
        left = self.read_hooks()
        self.assertEqual(self.managed(left), [])
        self.assertEqual(left["hooks"]["PreToolUse"], self.USER_HOOKS["hooks"]["PreToolUse"])
        self.assertEqual(
            left["hooks"]["Stop"],
            [self.USER_HOOKS["hooks"]["Stop"][0], {"hooks": [{"type": "command", "command": "shared-group"}]}],
        )
        self.assertEqual(self.apply("remove")[0]["hooks"], "preserved")

    def test_a_file_holding_only_the_hook_is_deleted_on_removal(self):
        self.assertEqual(self.apply(placeholders=REPOSITORY)[0]["notices"][:1], [
            f"Codex Stop hook (Agent Context finisher check) installed or changed in '{self.hooks}': Codex skips it "
            "until you trust it through /hooks, and again after each change."
        ])
        self.assertEqual(self.apply("remove")[0]["hooks"], "removed")
        self.assertFalse(self.hooks.exists())
        self.assertEqual(self.apply("remove")[0]["hooks"], "absent")

    def test_an_unreadable_hooks_file_is_never_rewritten(self):
        for content in (b"{not json", b"[]", b'{"hooks": {"Stop": {}}}', b"\xff\xfe"):
            with self.subTest(content=content):
                self.hooks.parent.mkdir(parents=True, exist_ok=True)
                self.hooks.write_bytes(content)
                installed = self.apply(placeholders=REPOSITORY)[0]
                self.assertIn("not installed", installed["notices"][0])
                self.assertEqual(self.apply("check", placeholders=REPOSITORY)[1], 0)
                before = self.config.read_bytes()
                with self.assertRaises(codex_sync.SyncError):
                    self.apply("remove", placeholders=REPOSITORY)
                self.assertEqual(self.hooks.read_bytes(), content)
                self.assertEqual(self.config.read_bytes(), before)

    def test_a_group_without_a_handler_list_is_kept_as_is(self):
        odd = {"hooks": 5}
        self.write_hooks({"hooks": {"Stop": [odd]}})
        result, code = self.apply(placeholders=REPOSITORY)
        self.assertEqual((result["hooks"], code), ("installed", 0))
        self.assertEqual(self.read_hooks()["hooks"]["Stop"][0], odd)
        self.assertEqual(self.apply("remove", placeholders=REPOSITORY)[1], 0)
        self.assertEqual(self.read_hooks()["hooks"]["Stop"], [odd])

    def test_a_placeholder_that_breaks_the_command_quoting_is_refused(self):
        with self.assertRaises(codex_sync.SyncError):
            self.apply(placeholders={"repositoryPath": 'D:/a"b'})
        with self.assertRaises(codex_sync.SyncError):
            self.apply()
        self.assertFalse(self.hooks.exists())

    def test_the_shipped_hook_runs_the_finisher_check_and_is_portable(self):
        text = HOOKS_FRAGMENT_FILE.read_text(encoding="utf-8")
        self.assertNotRegex(text, r"[A-Za-z]:[\\/]|/Users/|/home/", "no absolute machine path")
        hooks = codex_sync.load_hooks_fragment(FRAGMENT_FILE, REPOSITORY)
        [group] = hooks["Stop"]
        [handler] = group["hooks"]
        self.assertTrue(handler["command"].endswith('/scripts/run_optional_hook.py" finisher_check.py --client codex'))
        self.assertTrue((ROOT / "scripts" / "run_optional_hook.py").is_file())
        self.assertEqual(set(hooks), {"Stop"})


class CommandLineTests(CodexConfigTestCase):
    def test_exit_codes_and_ascii_json(self):
        args = ("--config", str(self.config), "--fragment", str(self.fragment))
        check = run_helper("config-fragment", "check", *args)
        self.assertEqual(check.returncode, 3)
        self.assertEqual(json.loads(check.stdout)["status"], "absent")
        install = run_helper("config-fragment", "install", *args)
        self.assertEqual(install.returncode, 0, install.stderr)
        self.assertTrue(install.stdout.isascii())
        self.assertEqual(run_helper("config-fragment", "check", *args).returncode, 0)

        self.write_config('model = "unterminated\n')
        failed = run_helper("config-fragment", "install", *args)
        self.assertEqual(failed.returncode, 1)
        self.assertIn("codex config sync failed", failed.stderr)

        bad = run_helper("config-fragment", "check", *args, "--placeholder=broken")
        self.assertEqual(bad.returncode, 1)
        self.assertIn("--placeholder must look like name=value", bad.stderr)

        placeholder = run_helper(
            "config-fragment", "check", *args, r"--placeholder=codexHome=D:\Users\me\.codex"
        )
        self.assertEqual(placeholder.returncode, 1)


class HookTrustTests(unittest.TestCase):
    wanted = {"Stop": [{"hooks": [{"type": "command", "command": "check", "commandWindows": "check"}]}]}

    def run_trust(self, hooks: list[dict], records: bool = True) -> tuple[list[str], list[dict]]:
        writes: list[dict] = []
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config.toml"
            source = str(codex_sync.hooks_path(config))
            ours = {"command": "check", "sourcePath": source, "currentHash": "sha256:a", "eventName": "stop",
                    "statusMessage": codex_sync.HOOK_MARKER}
            listed = [{**ours, **h} for h in hooks]

            class Server:
                def __init__(self, *args: object) -> None:
                    pass

                def send(self, message: dict) -> None:
                    pass

                def close(self) -> None:
                    pass

                def request(self, method: str, params: dict) -> dict:
                    if method == "hooks/list":
                        return {"data": [{"hooks": listed}]}
                    if method == "config/batchWrite":
                        writes.append(params["edits"][0]["value"])
                        for hook in listed:
                            if records and hook["key"] in writes[-1]:
                                hook["trustStatus"] = "trusted"
                    return {}

            with mock.patch.object(codex_sync, "_AppServer", Server):
                return codex_sync._trust_notices("codex", config, self.wanted), writes

    def test_only_the_managed_hook_of_the_managed_file_is_trusted(self) -> None:
        notices, writes = self.run_trust([
            {"key": "ours", "trustStatus": "untrusted"},
            {"key": "other-command", "command": "other", "trustStatus": "untrusted"},
            {"key": "other-file", "sourcePath": "elsewhere/hooks.json", "trustStatus": "modified"},
            {"key": "unmarked", "statusMessage": "user hook", "trustStatus": "untrusted"},
            {"key": "other-event", "eventName": "preToolUse", "trustStatus": "untrusted"},
        ])
        self.assertEqual(writes, [{"ours": {"trusted_hash": "sha256:a"}}])
        self.assertEqual(notices, [], "success is not listed as a warning")

    def test_a_trusted_hook_is_left_alone(self) -> None:
        notices, writes = self.run_trust([{"key": "ours", "trustStatus": "trusted"}])
        self.assertEqual((notices, writes), ([], []))

    def test_a_refused_or_missing_trust_asks_for_the_manual_review(self) -> None:
        for hooks, records in (([{"key": "ours", "trustStatus": "untrusted"}], False), ([], True)):
            notices, _ = self.run_trust(hooks, records)
            self.assertIn("/hooks", notices[0])



class SkippedSyncStateTests(unittest.TestCase):
    def test_a_skipped_sync_is_recorded_off_with_its_notice(self) -> None:
        importlib.import_module("scripts.tests.test_setup_core")
        native_config = importlib.import_module("agent_context_setup.native_config")
        plan = native_config.NativeConfigPlan(
            "Codex", "install", mock.Mock(label="Codex config", target_path="t"), None, None, None, "t"
        )
        warnings: list[str] = []
        result = {"status": "skipped", "notices": ["skipped"]}
        with mock.patch.object(native_config, "native_config_action", return_value=result):
            state = native_config.apply_plan("repository", plan, warnings)
        self.assertFalse(state["enabled"])
        self.assertEqual(warnings, ["skipped"])

if __name__ == "__main__":
    unittest.main()
