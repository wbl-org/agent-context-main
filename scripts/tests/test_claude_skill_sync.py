from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from scripts.tests.support import load_module

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "setup" / "claude-local" / "claude_skill_sync.py"
SCRIPT = r"C:\agent-context\setup\claude-local\sync-claude-skills.ps1"
PYTHON_SCRIPT = r"C:\agent-context\setup\agent_context_setup.py"
INTERPRETER = "/opt/python/bin/python3"
POWERSHELL = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"


claude_sync = load_module("claude_skill_sync_under_test", HELPER)


def run_helper(*arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(HELPER), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )


def write_skill(root: Path, name: str, body: str) -> Path:
    skill = root / name
    (skill / "agents").mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Fixture skill {name} for sync tests.\n---\n\n{body}\n",
        encoding="utf-8",
    )
    (skill / "agents" / "openai.yaml").write_text(
        f"interface:\n  display_name: {name}\n", encoding="utf-8"
    )
    return skill


class SettingsHookTests(unittest.TestCase):
    def test_install_into_missing_settings_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / ".claude" / "settings.json"
            first = run_helper("settings-hook", "install", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(json.loads(first.stdout)["status"], "installed")
            self.assertIsNone(json.loads(first.stdout)["backup"])
            written = settings.read_bytes()

            second = run_helper("settings-hook", "install", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(json.loads(second.stdout)["status"], "unchanged")
            self.assertEqual(settings.read_bytes(), written)
            self.assertEqual(list(settings.parent.glob("settings.json.backup-*")), [])

            check = run_helper("settings-hook", "check", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(check.returncode, 0)
            self.assertEqual(json.loads(check.stdout)["status"], "present")

            data = json.loads(written)
            group = data["hooks"]["SessionStart"][0]
            self.assertEqual(group["matcher"], "startup|resume|compact")
            self.assertEqual(group["hooks"][0]["args"][-1], SCRIPT)
            self.assertEqual(group["hooks"][0]["timeout"], 90)

    def test_install_preserves_unrelated_settings_and_formatting(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            original = (
                '{\r\n'
                '    "model": "opus",\r\n'
                '    "permissions": {\r\n'
                '        "allow": ["Bash(git *)"]\r\n'
                '    },\r\n'
                '    "hooks": {\r\n'
                '        "Stop": [{"hooks": [{"type": "command", "command": "echo stop"}]}],\r\n'
                '        "SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}]\r\n'
                '    }\r\n'
                '}\r\n'
            ).encode("utf-8")
            settings.write_bytes(original)

            installed = run_helper("settings-hook", "install", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            backup = Path(json.loads(installed.stdout)["backup"])
            self.assertEqual(backup.read_bytes(), original)

            text = settings.read_bytes().decode("utf-8")
            self.assertIn('\r\n        "SessionStart": [', text)
            self.assertTrue(text.endswith("}\r\n"))
            data = json.loads(text)
            self.assertEqual(list(data), ["model", "permissions", "hooks"])
            self.assertEqual(data["permissions"], {"allow": ["Bash(git *)"]})
            self.assertEqual(data["hooks"]["Stop"][0]["hooks"][0]["command"], "echo stop")
            self.assertEqual(data["hooks"]["SessionStart"][0]["hooks"][0]["command"], "echo hi")
            self.assertEqual(len(data["hooks"]["SessionStart"]), 2)

    def test_install_replaces_an_outdated_managed_group(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            old_script = r"D:\old\agent-context\setup\claude-local\sync-claude-skills.ps1"
            run_helper("settings-hook", "install", "--settings", str(settings), "--script", old_script)

            check = run_helper("settings-hook", "check", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(check.returncode, 3)
            self.assertEqual(json.loads(check.stdout)["status"], "different")

            run_helper("settings-hook", "install", "--settings", str(settings), "--script", SCRIPT)
            groups = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
            self.assertEqual(len(groups), 1)
            self.assertEqual(groups[0]["hooks"][0]["args"][-1], SCRIPT)

    def test_a_timeout_of_another_json_type_is_not_mistaken_for_the_managed_one(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            run_helper("settings-hook", "install", "--settings", str(settings), "--script", SCRIPT)
            data = json.loads(settings.read_text(encoding="utf-8"))
            data["hooks"]["SessionStart"][0]["hooks"][0]["timeout"] = 90.0
            settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

            check = run_helper("settings-hook", "check", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(check.returncode, 3)
            self.assertEqual(json.loads(check.stdout)["status"], "different")

            installed = run_helper("settings-hook", "install", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            self.assertEqual(json.loads(installed.stdout)["status"], "installed")
            self.assertIsNotNone(json.loads(installed.stdout)["backup"])
            groups = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
            self.assertEqual(len(groups), 1)
            self.assertEqual(json.dumps(groups[0]["hooks"][0]["timeout"]), "90")

            again = run_helper("settings-hook", "check", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(again.returncode, 0)
            self.assertEqual(json.loads(again.stdout)["status"], "present")

    def test_hook_arguments_are_part_of_the_managed_definition(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            installed = run_helper(
                "settings-hook", "install", "--settings", str(settings), "--script", SCRIPT,
                "--hook-arg=-AgentsPath", r"--hook-arg=D:\custom\.agents",
            )
            self.assertEqual(installed.returncode, 0, installed.stderr)
            hook = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"][0]["hooks"][0]
            self.assertEqual(hook["args"][-3:], [SCRIPT, "-AgentsPath", r"D:\custom\.agents"])

            same = run_helper(
                "settings-hook", "check", "--settings", str(settings), "--script", SCRIPT,
                "--hook-arg=-AgentsPath", r"--hook-arg=D:\custom\.agents",
            )
            self.assertEqual(json.loads(same.stdout)["status"], "present")
            moved = run_helper(
                "settings-hook", "check", "--settings", str(settings), "--script", SCRIPT,
                "--hook-arg=-AgentsPath", r"--hook-arg=E:\other\.agents",
            )
            self.assertEqual(moved.returncode, 3)
            self.assertEqual(json.loads(moved.stdout)["status"], "different")

    def test_a_python_script_runs_the_sync_command_with_this_interpreter_by_default(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            installed = run_helper(
                "settings-hook", "install", "--settings", str(settings), "--script", PYTHON_SCRIPT,
                "--hook-arg=--branch", "--hook-arg=main",
            )
            self.assertEqual(installed.returncode, 0, installed.stderr)
            hook = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"][0]["hooks"][0]
            self.assertEqual(hook["command"], sys.executable)
            self.assertEqual(hook["args"], [PYTHON_SCRIPT, "sync", "--branch", "main"])
            self.assertEqual(claude_sync.default_interpreter(PYTHON_SCRIPT), sys.executable)
            self.assertEqual(claude_sync.default_interpreter(r"C:\x\SYNC.PS1"), "powershell.exe")

    def test_the_python_and_powershell_forms_replace_each_other(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            run_helper("settings-hook", "install", "--settings", str(settings), "--script", SCRIPT)
            python_form = ("--script", PYTHON_SCRIPT, "--interpreter", INTERPRETER)

            check = run_helper("settings-hook", "check", "--settings", str(settings), *python_form)
            self.assertEqual((check.returncode, json.loads(check.stdout)["status"]), (3, "different"))
            run_helper("settings-hook", "install", "--settings", str(settings), *python_form)
            groups = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
            self.assertEqual(len(groups), 1)
            self.assertEqual((groups[0]["hooks"][0]["command"], groups[0]["hooks"][0]["args"]), (INTERPRETER, [PYTHON_SCRIPT, "sync"]))

            run_helper("settings-hook", "install", "--settings", str(settings), "--script", SCRIPT)
            groups = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
            self.assertEqual(len(groups), 1)
            self.assertEqual(groups[0]["hooks"][0]["command"], "powershell.exe")
            self.assertEqual(groups[0]["hooks"][0]["args"], ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", SCRIPT])

            removed = run_helper("settings-hook", "remove", "--settings", str(settings), *python_form)
            self.assertEqual(json.loads(removed.stdout)["status"], "removed")
            self.assertNotIn("hooks", json.loads(settings.read_text(encoding="utf-8")))

    def test_the_powershell_option_is_an_alias_of_the_interpreter_option(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            installed = run_helper("settings-hook", "install", "--settings", str(settings), "--script", SCRIPT, "--powershell", POWERSHELL)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            hook = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"][0]["hooks"][0]
            self.assertEqual(hook["command"], POWERSHELL)

            check = run_helper("settings-hook", "check", "--settings", str(settings), "--script", SCRIPT, "--interpreter", POWERSHELL)
            self.assertEqual((check.returncode, json.loads(check.stdout)["status"]), (0, "present"))
            default = run_helper("settings-hook", "check", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(json.loads(default.stdout)["status"], "different")

    def test_user_hooks_sharing_the_managed_group_survive(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            run_helper("settings-hook", "install", "--settings", str(settings), "--script", SCRIPT)
            data = json.loads(settings.read_text(encoding="utf-8"))
            data["hooks"]["SessionStart"][0]["hooks"].append({"type": "command", "command": "echo mine"})
            settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

            check = run_helper("settings-hook", "check", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(json.loads(check.stdout)["status"], "different")

            reinstalled = run_helper("settings-hook", "install", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(json.loads(reinstalled.stdout)["status"], "installed")
            groups = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
            self.assertEqual(groups[0]["hooks"], [{"type": "command", "command": "echo mine"}])
            self.assertEqual(groups[1]["hooks"][0]["args"][-1], SCRIPT)
            present = run_helper("settings-hook", "check", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(json.loads(present.stdout)["status"], "present")

            run_helper("settings-hook", "remove", "--settings", str(settings), "--script", SCRIPT)
            remaining = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
            self.assertEqual(remaining, [{"hooks": [{"type": "command", "command": "echo mine"}], "matcher": "startup|resume|compact"}])

    def test_remove_restores_the_original_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            original = b'{\n  "theme": "dark"\n}'
            settings.write_bytes(original)
            run_helper("settings-hook", "install", "--settings", str(settings), "--script", SCRIPT)

            removed = run_helper("settings-hook", "remove", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(json.loads(removed.stdout)["status"], "removed")
            self.assertEqual(settings.read_bytes(), original)

            absent = run_helper("settings-hook", "remove", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(json.loads(absent.stdout)["status"], "absent")

    def test_invalid_settings_are_never_rewritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            settings.write_bytes(b'{"model": "opus",}')
            completed = run_helper("settings-hook", "install", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(completed.returncode, 1)
            self.assertIn("invalid JSON", completed.stderr)
            self.assertEqual(settings.read_bytes(), b'{"model": "opus",}')
            self.assertEqual(list(Path(temporary).glob("settings.json.backup-*")), [])

    def test_non_array_session_start_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            settings.write_text('{"hooks": {"SessionStart": {}}}', encoding="utf-8")
            completed = run_helper("settings-hook", "check", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(completed.returncode, 1)
            self.assertIn("must be an array", completed.stderr)


FRAGMENT_FILE = ROOT / "setup" / "claude-local" / "settings.fragment.json"


def write_fragment(directory: Path, data: object, name: str = "settings.fragment.json") -> Path:
    path = directory / name
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def owned_arguments(owned: dict[str, str]) -> list[str]:
    return [f"--owned={pointer}={digest}" for pointer, digest in owned.items()]


class SettingsFragmentTests(unittest.TestCase):
    def fragment(self, action: str, settings: Path, fragment: Path, *extra: str):
        return run_helper(
            "settings-fragment", action, "--settings", str(settings), "--fragment", str(fragment), *extra
        )

    def test_install_into_missing_settings_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fragment = write_fragment(base, {"autoCompactWindow": 300000, "deniedMcpServers": [{"serverName": "x"}]})
            settings = base / ".claude" / "settings.json"

            first = self.fragment("install", settings, fragment)
            self.assertEqual(first.returncode, 0, first.stderr)
            report = json.loads(first.stdout)
            self.assertEqual(report["status"], "installed")
            self.assertIsNone(report["backup"])
            self.assertEqual(sorted(report["owned"]), ["/autoCompactWindow", "/deniedMcpServers"])
            written = settings.read_bytes()
            self.assertEqual(
                json.loads(written), {"autoCompactWindow": 300000, "deniedMcpServers": [{"serverName": "x"}]}
            )

            second = self.fragment("install", settings, fragment)
            self.assertEqual(json.loads(second.stdout)["status"], "unchanged")
            self.assertIsNone(json.loads(second.stdout)["backup"])
            self.assertEqual(settings.read_bytes(), written)
            self.assertEqual(list(settings.parent.glob("settings.json.backup-*")), [])

            check = self.fragment("check", settings, fragment)
            self.assertEqual(check.returncode, 0)
            self.assertEqual(json.loads(check.stdout)["status"], "present")

    def test_check_reports_absent_and_different(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fragment = write_fragment(base, {"a": 1, "b": 2})
            settings = base / "settings.json"
            missing = self.fragment("check", settings, fragment)
            self.assertEqual(missing.returncode, 3)
            self.assertEqual(json.loads(missing.stdout)["status"], "absent")
            self.assertFalse(settings.exists())

            settings.write_text('{"a": 1}\n', encoding="utf-8")
            partial = self.fragment("check", settings, fragment)
            self.assertEqual(partial.returncode, 3)
            self.assertEqual(json.loads(partial.stdout)["status"], "different")

    def test_install_preserves_unrelated_settings_order_and_formatting(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fragment = write_fragment(base, {"autoCompactWindow": 300000, "newKey": True})
            settings = base / "settings.json"
            original = (
                b"\xef\xbb\xbf{\r\n"
                b'    "model": "opus",\r\n'
                b'    "autoCompactWindow": 1,\r\n'
                b'    "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo stop"}]}]}\r\n'
                b"}\r\n"
            )
            settings.write_bytes(original)

            installed = self.fragment("install", settings, fragment)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            backup = Path(json.loads(installed.stdout)["backup"])
            self.assertEqual(backup.read_bytes(), original)

            raw = settings.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            text = raw[3:].decode("utf-8")
            self.assertIn('\r\n    "autoCompactWindow": 300000,\r\n', text)
            self.assertTrue(text.endswith("}\r\n"))
            data = json.loads(text)
            self.assertEqual(list(data), ["model", "autoCompactWindow", "hooks", "newKey"])
            self.assertEqual(data["model"], "opus")
            self.assertEqual(data["hooks"]["Stop"][0]["hooks"][0]["command"], "echo stop")

    def test_the_repository_wins_over_a_user_edited_leaf(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fragment = write_fragment(base, {"autoCompactWindow": 300000})
            settings = base / "settings.json"
            self.fragment("install", settings, fragment)
            settings.write_text('{"autoCompactWindow": 10}\n', encoding="utf-8")

            self.assertEqual(json.loads(self.fragment("check", settings, fragment).stdout)["status"], "different")
            restored = self.fragment("install", settings, fragment)
            self.assertEqual(json.loads(restored.stdout)["status"], "installed")
            self.assertIsNotNone(json.loads(restored.stdout)["backup"])
            self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"autoCompactWindow": 300000})

    def test_a_value_of_another_json_type_is_not_mistaken_for_the_managed_one(self):
        cases = [
            ({"agentPushNotifEnabled": True}, {"agentPushNotifEnabled": 1}),
            ({"agentPushNotifEnabled": False}, {"agentPushNotifEnabled": 0}),
            ({"autoCompactWindow": 300000}, {"autoCompactWindow": 300000.0}),
        ]
        for desired, native in cases:
            with self.subTest(desired=desired, native=native), tempfile.TemporaryDirectory() as temporary:
                base = Path(temporary)
                fragment = write_fragment(base, desired)
                settings = base / "settings.json"
                settings.write_text(json.dumps(native) + "\n", encoding="utf-8")

                check = self.fragment("check", settings, fragment)
                self.assertEqual(check.returncode, 3)
                self.assertEqual(json.loads(check.stdout)["status"], "different")

                installed = self.fragment("install", settings, fragment)
                self.assertEqual(installed.returncode, 0, installed.stderr)
                self.assertEqual(json.loads(installed.stdout)["status"], "installed")
                self.assertIsNotNone(json.loads(installed.stdout)["backup"])
                self.assertEqual(json.dumps(json.loads(settings.read_text(encoding="utf-8"))), json.dumps(desired))
                self.assertEqual(self.fragment("check", settings, fragment).returncode, 0)

    def test_nested_objects_merge_and_removal_prunes_only_emptied_objects(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fragment = write_fragment(base, {"env": {"MANAGED": "1"}, "permissions": {"defaultMode": "plan"}})
            settings = base / "settings.json"
            settings.write_text('{"env": {"MINE": "2"}}\n', encoding="utf-8")

            installed = self.fragment("install", settings, fragment)
            self.assertEqual(json.loads(installed.stdout)["status"], "installed")
            self.assertEqual(
                json.loads(settings.read_text(encoding="utf-8")),
                {"env": {"MINE": "2", "MANAGED": "1"}, "permissions": {"defaultMode": "plan"}},
            )

            owned = json.loads(installed.stdout)["owned"]
            removed = self.fragment("remove", settings, fragment, *owned_arguments(owned))
            self.assertEqual(json.loads(removed.stdout)["status"], "removed")
            self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"env": {"MINE": "2"}})

    def test_remove_restores_the_original_bytes_and_keeps_user_edited_leaves(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fragment = write_fragment(base, {"a": 1, "b": 2})
            settings = base / "settings.json"
            original = b'{\n  "theme": "dark"\n}'
            settings.write_bytes(original)
            installed = self.fragment("install", settings, fragment)
            owned = json.loads(installed.stdout)["owned"]

            removed = self.fragment("remove", settings, fragment, *owned_arguments(owned))
            self.assertEqual(json.loads(removed.stdout)["status"], "removed")
            self.assertEqual(settings.read_bytes(), original)
            absent = self.fragment("remove", settings, fragment, *owned_arguments(owned))
            self.assertEqual(json.loads(absent.stdout)["status"], "absent")

            self.fragment("install", settings, fragment)
            settings.write_text('{"theme": "dark", "a": 1, "b": 99}\n', encoding="utf-8")
            partial = self.fragment("remove", settings, fragment, *owned_arguments(owned))
            report = json.loads(partial.stdout)
            self.assertEqual(report["removed"], ["/a"])
            self.assertEqual(report["preserved"], ["/b"])
            self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"theme": "dark", "b": 99})

    def test_remove_works_without_recorded_ownership(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fragment = write_fragment(base, {"a": 1})
            settings = base / "settings.json"
            self.fragment("install", settings, fragment)
            removed = self.fragment("remove", settings, fragment)
            self.assertEqual(json.loads(removed.stdout)["status"], "removed")
            self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {})

    def test_leaves_dropped_from_the_fragment_are_removed_only_when_unchanged(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            settings = base / "settings.json"
            wide = write_fragment(base, {"keep": 1, "dropped": 2, "edited": 3}, "wide.json")
            narrow = write_fragment(base, {"keep": 1}, "narrow.json")
            owned = json.loads(self.fragment("install", settings, wide).stdout)["owned"]
            settings.write_text('{"keep": 1, "dropped": 2, "edited": 30}\n', encoding="utf-8")

            shrunk = self.fragment("install", settings, narrow, *owned_arguments(owned))
            report = json.loads(shrunk.stdout)
            self.assertEqual(report["removed"], ["/dropped"])
            self.assertEqual(report["preserved"], ["/edited"])
            self.assertEqual(sorted(report["owned"]), ["/keep"])
            self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"keep": 1, "edited": 30})

    def test_pointer_escapes_round_trip(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fragment = write_fragment(base, {"a/b": {"c~d": 1}})
            settings = base / "settings.json"
            installed = self.fragment("install", settings, fragment)
            owned = json.loads(installed.stdout)["owned"]
            self.assertEqual(list(owned), ["/a~1b/c~0d"])
            removed = self.fragment("remove", settings, base / "missing.json", *owned_arguments(owned))
            self.assertEqual(removed.returncode, 1, "the fragment file is still required to be readable")
            removed = self.fragment("remove", settings, fragment, *owned_arguments(owned))
            self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {})
            self.assertEqual(json.loads(removed.stdout)["removed"], ["/a~1b/c~0d"])

    def test_placeholders_resolve_in_nested_strings_and_unknown_ones_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fragment = write_fragment(
                base,
                {"env": {"HOME_DIR": "{{claudeHome}}"}, "list": ["{{agentsPath}}\\skills", 5]},
            )
            settings = base / "settings.json"
            installed = self.fragment(
                "install", settings, fragment,
                r"--placeholder=claudeHome=D:\Users\me\.claude", r"--placeholder=agentsPath=D:\Users\me\.agents",
            )
            self.assertEqual(installed.returncode, 0, installed.stderr)
            self.assertEqual(
                json.loads(settings.read_text(encoding="utf-8")),
                {"env": {"HOME_DIR": r"D:\Users\me\.claude"}, "list": [r"D:\Users\me\.agents\skills", 5]},
            )

            other = base / "other.json"
            unknown = self.fragment("install", other, fragment, r"--placeholder=claudeHome=D:\x")
            self.assertEqual(unknown.returncode, 1)
            self.assertIn("Unknown placeholder '{{agentsPath}}'", unknown.stderr)
            self.assertFalse(other.exists())

            malformed = self.fragment("install", other, fragment, "--placeholder=novalue")
            self.assertEqual(malformed.returncode, 1)

    def test_unsafe_inputs_are_refused_without_writing(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fragment = write_fragment(base, {"env": {"A": "1"}})
            settings = base / "settings.json"

            settings.write_bytes(b'{"env": {"A": "0",}}')
            invalid = self.fragment("install", settings, fragment)
            self.assertEqual(invalid.returncode, 1)
            self.assertIn("invalid JSON", invalid.stderr)

            settings.write_bytes(b"[]")
            not_object = self.fragment("install", settings, fragment)
            self.assertEqual(not_object.returncode, 1)
            self.assertIn("JSON object", not_object.stderr)

            settings.write_bytes(b'{"env": "text"}')
            scalar_parent = self.fragment("install", settings, fragment)
            self.assertEqual(scalar_parent.returncode, 1)
            self.assertIn("is not an object", scalar_parent.stderr)

            settings.write_bytes(b'{"env": {"A": {"nested": true}}}')
            replaces_object = self.fragment("install", settings, fragment)
            self.assertEqual(replaces_object.returncode, 1)
            self.assertIn("non-empty object", replaces_object.stderr)

            settings.write_bytes(b"\xff\xfe{}")
            binary = self.fragment("install", settings, fragment)
            self.assertEqual(binary.returncode, 1)
            self.assertIn("not UTF-8", binary.stderr)
            self.assertEqual(list(base.glob("settings.json.backup-*")), [])

            settings.unlink()
            hooks = write_fragment(base, {"hooks": {"SessionStart": []}}, "hooks.json")
            forbidden = self.fragment("install", settings, hooks)
            self.assertEqual(forbidden.returncode, 1)
            self.assertIn("-ClaudeSessionSync owns it", forbidden.stderr)

            broken = base / "broken.json"
            broken.write_text("{", encoding="utf-8")
            self.assertEqual(self.fragment("install", settings, broken).returncode, 1)
            self.assertEqual(self.fragment("install", settings, base / "absent.json").returncode, 1)
            bad_owned = self.fragment("check", settings, fragment, "--owned=not-a-pointer")
            self.assertEqual(bad_owned.returncode, 1)
            self.assertFalse(settings.exists())

    def test_fragment_and_session_hook_manage_the_same_file_independently(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fragment = write_fragment(base, {"autoCompactWindow": 300000, "hooks": {"PreToolUse": [{"matcher": "Bash"}]}})
            settings = base / "settings.json"
            run_helper("settings-hook", "install", "--settings", str(settings), "--script", SCRIPT)
            installed = self.fragment("install", settings, fragment)
            owned = json.loads(installed.stdout)["owned"]
            data = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(data["hooks"]["PreToolUse"], [{"matcher": "Bash"}])
            self.assertEqual(len(data["hooks"]["SessionStart"]), 1)

            self.fragment("remove", settings, fragment, *owned_arguments(owned))
            data = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(list(data), ["hooks"])
            self.assertEqual(list(data["hooks"]), ["SessionStart"])
            check = run_helper("settings-hook", "check", "--settings", str(settings), "--script", SCRIPT)
            self.assertEqual(json.loads(check.stdout)["status"], "present")

    def test_the_shipped_fragment_is_portable_and_contains_no_secrets(self):
        text = FRAGMENT_FILE.read_text(encoding="utf-8")
        data = json.loads(text)
        self.assertIsInstance(data, dict)
        self.assertEqual(list(data["hooks"]), ["PreCompact", "PreToolUse", "Stop"])
        guard = data["hooks"]["PreToolUse"][0]
        self.assertEqual(guard["matcher"], "Edit|Write|MultiEdit|NotebookEdit|Bash|PowerShell")
        wrapper = guard["hooks"][0]["args"]
        self.assertEqual(wrapper[0], "-c")
        self.assertIn("sys.argv[1] + '/scripts/plan_guard.py'", wrapper[1])
        self.assertEqual(wrapper[2], "{{repositoryPath}}")
        stop = data["hooks"]["Stop"][0]["hooks"][0]
        self.assertEqual(stop["args"], ["{{repositoryPath}}/scripts/run_optional_hook.py", "finisher_check.py"])
        brief = data["hooks"]["PreCompact"][0]["hooks"][0]
        self.assertEqual(brief["args"], ["{{repositoryPath}}/scripts/compaction_brief.py", "save"])
        self.assertNotRegex(text, r"[A-Za-z]:[\\/]|/Users/|/home/", "no absolute machine path")
        for secret in ("token", "secret", "password", "apikey", "credential"):
            self.assertNotIn(secret, text.lower())
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            repository = "--placeholder=repositoryPath=D:/checkout"
            self.assertNotEqual(self.fragment("install", settings, FRAGMENT_FILE).returncode, 0)
            self.assertEqual(self.fragment("install", settings, FRAGMENT_FILE, repository).returncode, 0)
            self.assertEqual(self.fragment("check", settings, FRAGMENT_FILE, repository).returncode, 0)
            hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
            self.assertEqual(hooks["Stop"][0]["hooks"][0]["args"], ["D:/checkout/scripts/run_optional_hook.py", "finisher_check.py"])
            self.assertEqual(hooks["PreCompact"][0]["hooks"][0]["args"], ["D:/checkout/scripts/compaction_brief.py", "save"])
            self.assertEqual(hooks["PreToolUse"][0]["hooks"][0]["args"][2], "D:/checkout")


def make_skill_repository(base: Path, scripts: tuple[str, ...] = ("package_skill.py", "quick_validate.py")) -> Path:
    repo = base / "repo"
    skills = repo / ".agents" / "skills"
    write_skill(skills, "alpha", "Alpha body.")
    write_skill(skills, "beta", "Beta body.")
    write_skill(skills, "gamma", "Gamma body.")
    updater = write_skill(skills, "skill-updater", "Updater body.")
    (updater / "scripts").mkdir()
    for script in scripts:
        shutil.copy2(
            ROOT / ".agents" / "skills" / "skill-updater" / "scripts" / script,
            updater / "scripts" / script,
        )
    (repo / "scripts").mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "verify_skill_sync.py", repo / "scripts" / "verify_skill_sync.py")
    manifest = ["version: 1", "skills:"]
    for name in ("alpha", "beta", "gamma", "skill-updater"):
        manifest += [
            f"  - name: {name}",
            f"    path: .agents/skills/{name}",
            "    status: mirrored-and-git-sync-enabled",
        ]
    (repo / ".agents" / "manifest.yaml").write_text("\n".join(manifest) + "\n", encoding="utf-8")
    return repo


def add_private_skill(repo: Path, reserved_dir: str = "repositories") -> Path:
    private = write_skill(repo / ".agents" / "skills" / reserved_dir / "Owner__App", "private-skill", "Private body.")
    manifest = repo / ".agents" / "manifest.yaml"
    with manifest.open("a", encoding="utf-8") as stream:
        stream.write(f"  - name: private-skill\n    path: .agents/skills/{reserved_dir}/Owner__App/private-skill\n    status: mirrored-and-git-sync-enabled\n")
    return private


class ClaudeAiReportTests(unittest.TestCase):
    def make_repository(self, base: Path) -> Path:
        return make_skill_repository(base)

    def make_plugin(self, base: Path, repo: Path, last_updated: int) -> Path:
        plugin = base / "plugin"
        skills = plugin / "skills"
        skills.mkdir(parents=True)
        for name in ("alpha", "beta", "skill-updater"):
            shutil.copytree(repo / ".agents" / "skills" / name, skills / name)
            shutil.rmtree(skills / name / "agents")
        (skills / "alpha" / "SKILL.md").write_text("outdated alpha\n", encoding="utf-8")
        (skills / "beta" / "SKILL.md").write_text("outdated beta\n", encoding="utf-8")
        (plugin / "manifest.json").write_text(
            json.dumps(
                {
                    "lastUpdated": last_updated,
                    "skills": [
                        {"name": "alpha", "creatorType": "user", "enabled": True},
                        {"name": "beta", "creatorType": "user", "enabled": False},
                    ],
                }
            ),
            encoding="utf-8",
        )
        return plugin

    def report(self, repo: Path, upload: Path, plugin: Path) -> dict:
        completed = run_helper(
            "claude-ai-report",
            "--repository-root",
            str(repo),
            "--output-dir",
            str(upload),
            "--plugin-root",
            str(plugin),
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    def test_enabled_private_cloud_copy_requires_manual_removal(self):
        for reserved_dir in ("repositories", "Repositories"):
            with self.subTest(reserved_dir=reserved_dir):
                with tempfile.TemporaryDirectory() as temporary:
                    base = Path(temporary)
                    repo = self.make_repository(base)
                    private = add_private_skill(repo, reserved_dir)
                    plugin = self.make_plugin(base, repo, 1)
                    shutil.copytree(private, plugin / "skills" / "private-skill")
                    manifest = plugin / "manifest.json"
                    metadata = json.loads(manifest.read_text(encoding="utf-8"))
                    metadata["skills"].append({"name": "private-skill", "enabled": True})
                    manifest.write_text(json.dumps(metadata), encoding="utf-8")
                    upload = base / "upload"
                    result = self.report(repo, upload, plugin)
                    self.assertEqual(result["status"], "action-required")
                    self.assertEqual(result["privateEnabled"], ["private-skill"])
                    self.assertEqual(result["drift"], ["alpha"])
                    self.assertFalse((upload / "private-skill.zip").exists())
                    metadata["skills"][-1]["enabled"] = False
                    manifest.write_text(json.dumps(metadata), encoding="utf-8")
                    result = self.report(repo, upload, plugin)
                    self.assertEqual((result["status"], result["privateEnabled"]), ("drift", []))

    def test_report_packages_only_outdated_copies_that_are_turned_on(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            plugin = self.make_plugin(base, repo, 1)
            upload = base / "upload"
            upload.mkdir()
            (upload / "notes.txt").write_text("user file\n", encoding="utf-8")

            first = self.report(repo, upload, plugin)
            self.assertEqual(first["status"], "drift")
            self.assertEqual(first["matchCount"], 1)
            self.assertEqual(first["drift"], ["alpha"])
            self.assertEqual(first["missing"], ["gamma"])
            self.assertEqual(first["disabled"], ["beta"])
            self.assertEqual(first["packageErrors"], [])
            self.assertEqual(sorted(path.name for path in upload.glob("*.zip")), ["alpha.zip"])
            self.assertFalse(any(item["reused"] for item in first["packages"]))

            second = self.report(repo, upload, plugin)
            self.assertTrue(all(item["reused"] for item in second["packages"]))

            shutil.copy2(repo / ".agents" / "skills" / "alpha" / "SKILL.md", plugin / "skills" / "alpha" / "SKILL.md")
            third = self.report(repo, upload, plugin)
            self.assertEqual(third["status"], "match")
            self.assertEqual(third["drift"], [])
            self.assertEqual(third["missing"], ["gamma"])
            self.assertEqual(sorted(path.name for path in upload.glob("*.zip")), [])
            self.assertTrue((upload / "notes.txt").is_file())

    def test_turning_a_copy_off_or_removing_it_drops_its_archive(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            plugin = self.make_plugin(base, repo, 1)
            upload = base / "upload"
            upload.mkdir()
            self.assertEqual(self.report(repo, upload, plugin)["drift"], ["alpha"])
            self.assertTrue((upload / "alpha.zip").is_file())

            manifest = json.loads((plugin / "manifest.json").read_text(encoding="utf-8"))
            manifest["skills"][0]["enabled"] = False
            (plugin / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            turned_off = self.report(repo, upload, plugin)
            self.assertEqual(turned_off["status"], "match")
            self.assertEqual(turned_off["disabled"], ["alpha", "beta"])
            self.assertFalse((upload / "alpha.zip").exists())

            manifest["skills"][0]["enabled"] = True
            (plugin / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            self.assertTrue(self.report(repo, upload, plugin)["packages"])
            shutil.rmtree(plugin / "skills" / "alpha")
            removed = self.report(repo, upload, plugin)
            self.assertEqual(removed["missing"], ["alpha", "gamma"])
            self.assertEqual(removed["drift"], [])
            self.assertFalse((upload / "alpha.zip").exists())

    def test_an_index_key_with_a_path_never_deletes_a_file_outside_the_upload_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            plugin = self.make_plugin(base, repo, 1)
            upload = base / "upload"
            upload.mkdir()
            victim = base / "victim.zip"
            victim.write_bytes(b"keep")
            index = {"../victim": {"zipSha256": hashlib.sha256(b"keep").hexdigest()}}
            (upload / claude_sync.UPLOAD_INDEX_NAME).write_text(json.dumps(index), encoding="utf-8")

            self.report(repo, upload, plugin)

            self.assertTrue(victim.is_file())
            saved = json.loads((upload / claude_sync.UPLOAD_INDEX_NAME).read_text(encoding="utf-8"))
            self.assertNotIn("../victim", saved)

    def test_report_is_absent_when_no_copy_is_present_and_turned_on(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            plugin = self.make_plugin(base, repo, 1)
            upload = base / "upload"
            upload.mkdir()
            copies = ("alpha", "beta", "skill-updater")
            manifest = {"skills": [{"name": name, "enabled": False} for name in copies]}
            (plugin / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

            turned_off = self.report(repo, upload, plugin)
            self.assertEqual((turned_off["status"], turned_off["drift"]), ("absent", []))
            self.assertEqual(turned_off["disabled"], list(copies))
            self.assertEqual(sorted(path.name for path in upload.glob("*.zip")), [])

            for name in copies:
                shutil.rmtree(plugin / "skills" / name)
            removed = self.report(repo, upload, plugin)
            self.assertEqual((removed["status"], removed["matchCount"]), ("absent", 0))
            self.assertEqual(removed["missing"], ["alpha", "beta", "gamma", "skill-updater"])

    def test_report_is_unavailable_without_a_plugin_cache(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            with mock.patch.dict(os.environ, {"APPDATA": str(base / "none"), "LOCALAPPDATA": str(base / "none")}), mock.patch.object(
                claude_sync.Path, "home", return_value=base / "home"
            ):
                result = claude_sync.claude_ai_report(repo, base / "upload", [], True)
            self.assertEqual(result["status"], "unavailable")
            self.assertFalse((base / "upload").exists())

    def test_discovery_prefers_the_most_recently_synced_plugin(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            appdata = base / "appdata"
            for account, last_updated in (("older", 10), ("newer", 20)):
                plugin = appdata / "Claude" / "local-agent-mode-sessions" / "skills-plugin" / account / "user"
                (plugin / "skills").mkdir(parents=True)
                (plugin / "manifest.json").write_text(json.dumps({"lastUpdated": last_updated}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"APPDATA": str(appdata), "LOCALAPPDATA": str(base / "none")}), mock.patch.object(
                claude_sync.Path, "home", return_value=base / "home"
            ):
                roots = claude_sync.discover_plugin_roots([])
            self.assertEqual([root.parent.name for root in roots], ["newer", "older"])

    def test_macos_discovery_reads_the_application_support_cache(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            plugin = base / "home" / "Library" / "Application Support" / "Claude" / "local-agent-mode-sessions" / "skills-plugin" / "account" / "user"
            (plugin / "skills").mkdir(parents=True)
            (plugin / "manifest.json").write_text(json.dumps({"lastUpdated": 1}), encoding="utf-8")
            environment = {"APPDATA": str(base / "none"), "LOCALAPPDATA": str(base / "none")}
            with mock.patch.dict(os.environ, environment), mock.patch.object(claude_sync.Path, "home", return_value=base / "home"):
                with mock.patch.object(claude_sync.sys, "platform", "darwin"):
                    on_macos = claude_sync.discover_plugin_roots([])
                with mock.patch.object(claude_sync.sys, "platform", "linux"):
                    elsewhere = claude_sync.discover_plugin_roots([])
            self.assertEqual(on_macos, [plugin])
            self.assertEqual(elsewhere, [])


PACKAGER_SCRIPTS = ("package_skill.py", "quick_validate.py", "package_skills.py")
SKILL_NAMES = ["alpha", "beta", "gamma", "skill-updater"]


def load_packager():
    scripts = ROOT / ".agents" / "skills" / "skill-updater" / "scripts"
    sys.path.insert(0, str(scripts))
    try:
        return load_module("package_skills_under_test", scripts / "package_skills.py")
    finally:
        sys.path.remove(str(scripts))


class SkillsUploadTests(unittest.TestCase):
    def make_repository(self, base: Path) -> Path:
        return make_skill_repository(base, PACKAGER_SCRIPTS)

    def upload(self, repo: Path, upload: Path) -> dict:
        return claude_sync.skills_upload(repo, upload)

    def archives(self, upload: Path) -> list[str]:
        return sorted(path.name for path in upload.glob("*.zip"))

    def assert_archives_match(self, repo: Path, upload: Path, names: list[str]) -> None:
        packager = load_packager()
        for name in names:
            matches, message = packager.inspect_archive(upload / f"{name}.zip", repo / ".agents" / "skills" / name)
            self.assertTrue(matches, f"{name}: {message}")

    def git_head(self, repo: Path) -> str:
        commands = (
            ("init", "--quiet"),
            ("config", "user.email", "fixture@example.invalid"),
            ("config", "user.name", "Fixture"),
            ("add", "."),
            ("commit", "--quiet", "-m", "fixture: repository"),
        )
        for arguments in commands:
            completed = subprocess.run(
                ["git", "-C", str(repo), *arguments], capture_output=True, text=True, check=False
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
        completed = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=False
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return completed.stdout.strip()

    def test_global_archive_selection_reconciles_opt_in_and_revocation(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            add_private_skill(repo)
            self.git_head(repo)
            upload = base / "upload"
            result = self.upload(repo, upload)
            self.assertEqual(result["selectedSkills"], SKILL_NAMES)
            self.assertFalse((upload / "private-skill.zip").exists())
            subprocess.run(["git", "-C", str(repo), "config", "--local", "agentcontext.globalSkillScope", "Owner/App"], check=True)
            result = self.upload(repo, upload)
            self.assertEqual(result["packaged"], ["private-skill"])
            self.assertTrue((upload / "private-skill.zip").exists())
            subprocess.run(["git", "-C", str(repo), "config", "--local", "agentcontext.globalSkillScope", "Other/Repo"], check=True)
            result = self.upload(repo, upload)
            self.assertEqual(result["removed"], ["private-skill.zip"])
            self.assertEqual(self.archives(upload), [f"{name}.zip" for name in SKILL_NAMES])
            self.assertEqual(result["current"], SKILL_NAMES)
            self.assertFalse(list((repo / ".agents").glob(".skills-upload-selection-*.yaml")))

    def test_malformed_private_scope_is_not_offered_for_global_import(self):
        for reserved_dir, nested_scope in (("repositories", True), ("Repositories", False)):
            with self.subTest(reserved_dir=reserved_dir, nested_scope=nested_scope):
                with tempfile.TemporaryDirectory() as temporary:
                    base = Path(temporary)
                    repo = self.make_repository(base)
                    private = add_private_skill(repo, reserved_dir)
                    manifest = repo / ".agents" / "manifest.yaml"
                    if nested_scope:
                        nested = private.parent / "group" / private.name
                        nested.parent.mkdir()
                        private.rename(nested)
                        manifest.write_text(
                            manifest.read_text(encoding="utf-8").replace(
                                "Owner__App/private-skill", "Owner__App/group/private-skill"
                            ),
                            encoding="utf-8",
                        )
                    self.git_head(repo)
                    upload = base / "upload"
                    verifier = claude_sync._load_verifier(repo)
                    _, entries = verifier.parse_manifest(manifest)
                    with self.assertRaisesRegex(RuntimeError, "Malformed repository-scoped skill path"):
                        verifier.select_global_skills(entries, repo)
                    with self.assertRaisesRegex(RuntimeError, "Malformed repository-scoped skill path"):
                        self.upload(repo, upload)
                    self.assertFalse((upload / "private-skill.zip").exists())

    def test_one_archive_per_skill_is_packaged_and_kept_while_current(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            upload = base / "upload"
            upload.mkdir()
            (upload / "notes.txt").write_text("user file\n", encoding="utf-8")
            (upload / "other.zip").write_bytes(b"user archive")
            (upload / ".skills-upload-alpha-interrupted.tmp").write_bytes(b"partial")

            first = self.upload(repo, upload)
            self.assertEqual(
                (first["status"], first["skillCount"], first["packaged"], first["failed"], first["removed"]),
                ("packaged", 4, SKILL_NAMES, [], []),
            )
            self.assertEqual(self.archives(upload), sorted([*(f"{name}.zip" for name in SKILL_NAMES), "other.zip"]))
            self.assert_archives_match(repo, upload, SKILL_NAMES)
            self.assertEqual(sorted(path.name for path in upload.iterdir() if path.suffix != ".zip"), ["notes.txt"])

            stamp = (upload / "beta.zip").stat().st_mtime_ns
            second = self.upload(repo, upload)
            self.assertEqual((second["status"], second["packaged"], second["current"]), ("current", [], SKILL_NAMES))
            self.assertEqual((upload / "beta.zip").stat().st_mtime_ns, stamp)

            (repo / ".agents" / "skills" / "alpha" / "SKILL.md").write_text(
                "---\nname: alpha\ndescription: Changed fixture skill alpha.\n---\n\nChanged.\n", encoding="utf-8"
            )
            third = self.upload(repo, upload)
            self.assertEqual((third["status"], third["packaged"]), ("packaged", ["alpha"]))
            self.assert_archives_match(repo, upload, ["alpha"])
            self.assertEqual((upload / "other.zip").read_bytes(), b"user archive")

    def test_an_altered_or_deleted_archive_is_packaged_again(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            upload = base / "upload"
            self.assertEqual(self.upload(repo, upload)["status"], "packaged")

            (upload / "gamma.zip").write_bytes(b"altered")
            (upload / "beta.zip").unlink()
            again = self.upload(repo, upload)
            self.assertEqual((again["status"], again["packaged"]), ("packaged", ["beta", "gamma"]))
            self.assert_archives_match(repo, upload, ["beta", "gamma"])

    def test_the_archive_of_an_undeclared_skill_is_removed(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            upload = base / "upload"
            self.assertEqual(self.upload(repo, upload)["status"], "packaged")
            shutil.copy2(upload / "gamma.zip", upload / "renamed.zip")
            manifest = repo / ".agents" / "manifest.yaml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    "  - name: gamma\n    path: .agents/skills/gamma\n    status: mirrored-and-git-sync-enabled\n", ""
                ),
                encoding="utf-8",
            )

            result = self.upload(repo, upload)
            self.assertEqual(
                (result["status"], result["skillCount"], result["removed"], result["kept"]),
                ("packaged", 3, ["gamma.zip"], []),
            )
            self.assertEqual(self.archives(upload), ["alpha.zip", "beta.zip", "renamed.zip", "skill-updater.zip"])

    def test_an_invalid_skill_fails_alone_and_is_packaged_once_fixed(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            upload = base / "upload"
            skill = repo / ".agents" / "skills" / "beta" / "SKILL.md"
            valid = skill.read_text(encoding="utf-8")
            skill.write_text("No front matter.\n", encoding="utf-8")

            failed = self.upload(repo, upload)
            self.assertEqual(failed["status"], "failed")
            self.assertEqual(failed["packaged"], ["alpha", "gamma", "skill-updater"])
            self.assertEqual([item["name"] for item in failed["failed"]], ["beta"])
            self.assertTrue(failed["error"].startswith("beta: "), failed["error"])
            self.assertNotIn("beta.zip", self.archives(upload))

            skill.write_text(valid, encoding="utf-8")
            fixed = self.upload(repo, upload)
            self.assertEqual((fixed["status"], fixed["packaged"]), ("packaged", ["beta"]))
            self.assert_archives_match(repo, upload, SKILL_NAMES)

    def test_an_archive_in_use_is_kept(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            upload = base / "upload"
            packager = load_packager()
            manifest = repo / ".agents" / "manifest.yaml"
            with mock.patch("builtins.print"):
                self.assertEqual(packager.package_skills(manifest, upload)["packaged"], SKILL_NAMES)
            shutil.copy2(upload / "gamma.zip", upload / "retired.zip")
            with zipfile.ZipFile(upload / "gamma.zip") as source, zipfile.ZipFile(upload / "delta.zip", "w") as target:
                for info in source.infolist():
                    target.writestr(info.filename.replace("gamma/", "delta/", 1), source.read(info))

            with mock.patch.object(packager.Path, "unlink", side_effect=PermissionError("in use")):
                result = packager.package_skills(manifest, upload)
            self.assertEqual((result["removed"], result["kept"]), ([], ["delta.zip"]))
            self.assertEqual(packager.package_skills(manifest, upload)["removed"], ["delta.zip"])
            self.assertTrue((upload / "retired.zip").is_file())

    def test_unreadable_obsolete_archive_is_reported_then_removed_on_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            upload = base / "upload"
            packager = load_packager()
            manifest = repo / ".agents" / "manifest.yaml"
            packager.package_skills(manifest, upload)
            obsolete = upload / "gamma.zip"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    "  - name: gamma\n    path: .agents/skills/gamma\n    status: mirrored-and-git-sync-enabled\n", ""
                ),
                encoding="utf-8",
            )
            original_open = zipfile.ZipFile

            def open_archive(path, *args, **kwargs):
                if path == obsolete:
                    raise PermissionError("archive is locked")
                return original_open(path, *args, **kwargs)

            with mock.patch.object(packager.zipfile, "ZipFile", side_effect=open_archive):
                summary = packager.package_skills(manifest, upload)
            self.assertTrue(obsolete.is_file())
            self.assertEqual(summary["removed"], [])
            self.assertEqual(summary["kept"], ["gamma.zip"])
            completed = subprocess.CompletedProcess([], 0, stdout=json.dumps(summary), stderr="")
            with mock.patch.object(claude_sync, "run_captured", return_value=completed) as runner:
                reported = self.upload(repo, upload)
            runner.assert_called_once()
            self.assertEqual(reported["kept"], ["gamma.zip"])
            self.assertEqual(reported["removed"], [])
            self.assertTrue(obsolete.is_file())
            self.assertEqual(self.upload(repo, upload)["removed"], ["gamma.zip"])
            self.assertFalse(obsolete.exists())
            self.assertTrue((upload / "alpha.zip").is_file())

    def test_a_timeout_fails_and_the_next_run_packages(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            upload = base / "upload"
            with mock.patch.object(
                claude_sync, "run_captured", side_effect=subprocess.TimeoutExpired(["python"], 90)
            ):
                timed_out = self.upload(repo, upload)
            self.assertEqual(timed_out["status"], "failed")
            self.assertIn("90 seconds", timed_out["error"])
            self.assertEqual(self.upload(repo, upload)["status"], "packaged")

    def test_a_custom_limit_is_named_in_the_timeout_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            with mock.patch.object(
                claude_sync, "run_captured", side_effect=subprocess.TimeoutExpired(["python"], 5)
            ) as run:
                timed_out = claude_sync.skills_upload(repo, base / "upload", 5)
            self.assertEqual(run.call_args.kwargs["timeout"], 5)
            self.assertEqual(timed_out["status"], "failed")
            self.assertIn("more than 5 seconds", timed_out["error"])
            self.assertIn("--timeout 0", timed_out["error"])

    def test_a_result_file_holds_the_summary_and_a_busy_run_writes_none(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            head = self.git_head(repo)
            result_file = base / "agents" / "upload-result.json"
            arguments = (
                "skills-upload", "--repository-root", str(repo), "--output-dir", str(base / "upload"),
                "--timeout", "0", "--result-file", str(result_file), "--head", head,
            )

            holder = claude_sync._try_exclusive_lock(Path(f"{result_file}.lock"))
            try:
                busy = run_helper(*arguments)
            finally:
                holder.close()
            self.assertEqual((busy.returncode, json.loads(busy.stdout)), (0, {"status": "running"}))
            self.assertFalse(result_file.exists())
            self.assertEqual(self.archives(base / "upload"), [])

            completed = run_helper(*arguments)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            written = json.loads(result_file.read_text(encoding="utf-8"))
            self.assertEqual(written, json.loads(completed.stdout))
            self.assertEqual(
                (written["status"], written["packaged"], written["head"]), ("packaged", SKILL_NAMES, head)
            )

    def test_a_packaging_that_cannot_run_is_written_as_failed(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            result_file = base / "upload-result.json"
            with mock.patch.object(claude_sync, "checkout_head", return_value="abc123"), mock.patch.object(
                claude_sync, "skills_upload", side_effect=OSError("boom")
            ):
                result = claude_sync.skills_upload_to_file(base, base / "upload", None, result_file, "abc123")
                unnamed = claude_sync.skills_upload_to_file(base, base / "upload", None, base / "unnamed.json")
            self.assertEqual((result["status"], result["error"], result["head"]), ("failed", "boom", "abc123"))
            self.assertNotIn("head", unnamed)
            self.assertEqual(json.loads(result_file.read_text(encoding="utf-8")), result)

    def test_a_packaging_with_a_stale_checkout_head_writes_no_result(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            result_file = base / "upload-result.json"
            with mock.patch.object(claude_sync, "checkout_head", return_value="new-head"), mock.patch.object(
                claude_sync, "skills_upload"
            ) as upload:
                result = claude_sync.skills_upload_to_file(base, base / "upload", None, result_file, "old-head")
            self.assertEqual(result, {"status": "started"})
            upload.assert_not_called()
            self.assertFalse(result_file.exists())

    def test_a_packaging_that_moves_the_checkout_writes_no_result(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            result_file = base / "upload-result.json"
            summary = {"status": "packaged", "packaged": SKILL_NAMES, "removed": []}
            with mock.patch.object(
                claude_sync, "checkout_head", side_effect=("old-head", "new-head")
            ), mock.patch.object(claude_sync, "skills_upload", return_value=summary) as upload:
                result = claude_sync.skills_upload_to_file(base, base / "upload", None, result_file, "old-head")
            self.assertEqual(result, {"status": "started"})
            upload.assert_called_once()
            self.assertFalse(result_file.exists())

    def cli_upload_timeouts(self, repo: Path, upload: Path, *options: str) -> tuple[int, dict, list[object]]:
        output = io.StringIO()
        with mock.patch.object(claude_sync, "run_captured", wraps=claude_sync.run_captured) as run, \
                mock.patch.object(claude_sync.subprocess, "run", wraps=subprocess.run) as unlimited, contextlib.redirect_stdout(output):
            code = claude_sync.main(
                ["skills-upload", "--repository-root", str(repo), "--output-dir", str(upload), *options]
            )
        return code, json.loads(output.getvalue()), [call.kwargs["timeout"] for call in [*run.call_args_list, *unlimited.call_args_list]]

    def test_the_cli_keeps_the_hook_limit_by_default_and_drops_it_with_timeout_zero(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            default_code, default_result, default_timeouts = self.cli_upload_timeouts(repo, base / "default")
            self.assertEqual((default_code, default_result["status"], default_timeouts), (0, "packaged", [90]))

            code, result, timeouts = self.cli_upload_timeouts(repo, base / "manual", "--timeout", "0", "--fail-on-error")
            self.assertEqual((code, result["status"], result["packaged"], timeouts), (0, "packaged", SKILL_NAMES, [None]))
            self.assertEqual(self.archives(base / "manual"), [f"{name}.zip" for name in SKILL_NAMES])

            _, _, custom_timeouts = self.cli_upload_timeouts(repo, base / "custom", "--timeout", "300")
            self.assertEqual(custom_timeouts, [300])

    def test_a_relative_output_directory_is_resolved_against_the_callers_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            repo = self.make_repository(base)
            caller = base / "caller"
            caller.mkdir()
            previous = Path.cwd()
            os.chdir(caller)
            try:
                code, result, _ = self.cli_upload_timeouts(repo, Path("up"), "--timeout", "0")
            finally:
                os.chdir(previous)
            self.assertEqual((code, result["status"]), (0, "packaged"))
            self.assertEqual(Path(result["uploadDirectory"]), caller / "up")
            self.assertEqual(self.archives(caller / "up"), [f"{name}.zip" for name in SKILL_NAMES])
            self.assertFalse((repo / "up").exists())

    def test_fail_on_error_exits_non_zero_when_a_skill_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            (repo / ".agents" / "skills" / "beta" / "SKILL.md").write_text("No front matter.\n", encoding="utf-8")
            arguments = ("skills-upload", "--repository-root", str(repo), "--output-dir", str(base / "upload"))

            default = run_helper(*arguments)
            self.assertEqual(default.returncode, 0, default.stderr)
            self.assertEqual(json.loads(default.stdout)["status"], "failed")

            strict = run_helper(*arguments, "--timeout", "0", "--fail-on-error")
            self.assertEqual(strict.returncode, 1, strict.stderr)
            result = json.loads(strict.stdout)
            self.assertEqual((result["status"], [item["name"] for item in result["failed"]]), ("failed", ["beta"]))

    def test_fail_on_error_exits_non_zero_without_the_packager(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = make_skill_repository(base)
            completed = run_helper(
                "skills-upload", "--repository-root", str(repo), "--output-dir", str(base / "upload"), "--fail-on-error"
            )
            self.assertEqual(completed.returncode, 1, completed.stderr)
            self.assertEqual(json.loads(completed.stdout)["status"], "unavailable")

    def test_a_negative_timeout_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            completed = run_helper(
                "skills-upload", "--repository-root", str(repo), "--output-dir", str(base / "upload"), "--timeout", "-1"
            )
            self.assertEqual(completed.returncode, 1)
            self.assertIn("--timeout must be zero or positive", completed.stderr)
            self.assertEqual(completed.stdout, "")
            self.assertFalse((base / "upload").exists())

    def test_the_cli_packages_the_archives(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repository(base)
            upload = base / "upload"
            completed = run_helper("skills-upload", "--repository-root", str(repo), "--output-dir", str(upload))
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(json.loads(completed.stdout)["packaged"], SKILL_NAMES)
            self.assertEqual(self.archives(upload), [f"{name}.zip" for name in SKILL_NAMES])

    def test_packaging_is_unavailable_without_the_packager(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = make_skill_repository(base)
            completed = run_helper("skills-upload", "--repository-root", str(repo), "--output-dir", str(base / "upload"))
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(json.loads(completed.stdout)["status"], "unavailable")
            self.assertFalse((base / "upload").exists())


if __name__ == "__main__":
    unittest.main()
