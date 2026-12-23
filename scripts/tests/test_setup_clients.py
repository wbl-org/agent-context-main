from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

from scripts.tests.test_setup_core import (
    IS_WINDOWS,
    ROOT,
    SKILLS,
    SetupTestCase,
    backups,
    make_dir_link,
    manifest_text,
    read_marker,
    skill_backups,
)
from agent_context_setup import manifest
from agent_context_setup.paths import MARKER_NAME
from agent_context_setup.session_sync import LOCK_FILE, SyncLock


class ClientTests(SetupTestCase):
    def test_a_codex_only_run_keeps_the_enabled_native_surface_current(self):
        self.install(claude_native_skills="enable")
        self.publish("change beta", {".agents/skills/beta/SKILL.md": "---\nname: beta\ndescription: Changed beta.\n---\n"})

        result = self.install(clients=["Codex"])

        self.assert_passed(result)
        self.assertIn(b"Changed beta.", (self.native("beta") / "SKILL.md").read_bytes())
        self.assertTrue(self.state()["claudeNativeSkills"]["enabled"])
        self.assertEqual(backups(self.claude / "skills"), [])

    def test_native_toggles_require_claude_and_one_client(self):
        self.assert_setup_error("--claude-native-skills enable or disable requires Claude in --clients.", clients=["Codex"], claude_native_skills="enable")
        self.assert_setup_error("--claude-skill-effort enable or disable requires Claude in --clients.", clients=["Copilot"], claude_skill_effort="Disable")
        self.assert_setup_error("--claude-session-sync enable or disable requires Claude in --clients.", clients=["Codex"], claude_session_sync="enable")
        self.assert_setup_error("--claude-settings-sync enable or disable requires Claude in --clients.", clients=["Codex"], claude_settings_sync="disable")
        self.assert_setup_error("--codex-config-sync enable or disable requires Codex in --clients.", clients=["Claude"], codex_config_sync="enable")
        self.assert_setup_error("Select at least one client: Codex, Claude, Copilot, or Antigravity.", clients=[])
        self.assertFalse(self.home.exists())

    def test_disabling_native_skills_removes_their_copies(self):
        self.install(claude_native_skills="enable")

        result = self.install(claude_native_skills="disable")

        self.assert_passed(result)
        self.assertEqual(os.listdir(self.claude / "skills"), [])
        self.assertEqual(self.state()["claudeNativeSkills"]["enabled"], False)

    def test_disabling_effort_installs_the_source_skill_file_and_persists(self):
        self.install(claude_native_skills="enable")

        result = self.install(claude_skill_effort="disable")

        self.assert_passed(result)
        self.assertFalse(result["claudeSkillEffortEnabled"])
        source = (self.repo / ".agents" / "skills" / "alpha" / "SKILL.md").read_bytes()
        self.assertEqual((self.native("alpha") / "SKILL.md").read_bytes(), source)
        self.assertEqual(backups(self.claude / "skills"), [])
        self.assertFalse(self.install()["claudeSkillEffortEnabled"])

    def test_an_unprojectable_frontmatter_fails_before_any_change(self):
        self.publish(
            "declare an effort in alpha",
            {".agents/skills/alpha/SKILL.md": "---\nname: alpha\ndescription: Fixture alpha skill.\neffort: low\n---\n"},
        )

        self.assert_setup_error("its frontmatter already declares effort.", claude_native_skills="enable")
        self.assertFalse(self.agents.exists())
        self.assertFalse(self.claude.exists())

    def test_a_route_owner_outside_the_manifest_fails(self):
        self.publish(
            "route zeta",
            {".agents/routing.json": json.dumps({"routes": [{"id": "zeta-route", "ownerSkill": "zeta", "claudeEffort": "low"}]})},
        )

        self.assert_setup_error(
            "Owner skill 'zeta' has a claudeEffort in .agents/routing.json but is not declared in the manifest.",
            claude_native_skills="enable",
        )


class PathTests(SetupTestCase):
    def test_a_managed_root_inside_the_checkout_is_refused(self):
        self.assert_setup_error(
            f"Managed root 'AgentsPath' overlaps the Agent Context checkout: {self.repo / 'agents'}",
            agents_path=str(self.repo / "agents"),
        )

    def test_overlapping_managed_roots_are_refused(self):
        self.assert_setup_error("Managed roots 'AgentsPath' and 'ClaudeHome' overlap", claude_home=str(self.agents / "claude"))

    def test_a_linked_managed_root_is_refused(self):
        real = self.base / "real-agents"
        real.mkdir()
        self.home.mkdir()
        make_dir_link(self.agents, real)

        self.assert_setup_error(f"Managed root 'AgentsPath' is a symbolic link or junction: {self.agents}")

    def test_a_linked_ancestor_is_accepted(self):
        real = self.base / "real-home"
        real.mkdir()
        make_dir_link(self.base / "linked-home", real)
        try:
            (self.base / "linked-home" / "probe").mkdir()
        except OSError as exc:
            self.skipTest(f"This host cannot create a directory through a link here: {exc}")
        (real / "probe").rmdir()
        self.set_home(self.base / "linked-home")

        self.assert_passed(self.install(claude_native_skills="enable"))
        self.assert_passed(self.validate())
        self.assert_passed(self.install())

    def test_a_non_ascii_home_is_supported(self):
        self.set_home(self.base / "Éloïse 測試" / "home")

        self.assert_passed(self.install(claude_native_skills="enable"))
        self.assert_passed(self.validate())

@unittest.skipUnless(IS_WINDOWS, "PowerShell copies exist only on Windows")
class PowerShellCopyTests(SetupTestCase):
    def mark_as_powershell_copy(self, name: str) -> None:
        copy = self.shared(name)
        legacy = manifest.legacy_tree_digest(str(copy))
        self.assertNotEqual(legacy, manifest.tree_digest(str(copy))[0])
        marker = read_marker(copy)
        marker["treeSha256"] = legacy
        (copy / MARKER_NAME).write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")

    def test_a_stale_powershell_copy_is_replaced_without_backup(self):
        self.install()
        self.mark_as_powershell_copy("alpha")
        self.publish("change alpha", {".agents/skills/alpha/Notes.md": "Changed notes.\n"})

        result = self.install()

        self.assert_passed(result)
        self.assertEqual(backups(self.agents / "skills"), [])
        self.assertEqual(read_marker(self.shared("alpha"))["treeSha256"], manifest.tree_digest(str(self.shared("alpha")))[0])

    def test_an_edited_powershell_copy_is_backed_up(self):
        self.install()
        self.mark_as_powershell_copy("alpha")
        (self.shared("alpha") / "Notes.md").write_bytes(b"User edit.\n")
        self.publish("change alpha", {".agents/skills/alpha/SKILL.md": SKILLS["alpha"]["SKILL.md"] + "More.\n"})

        result = self.install()

        self.assert_passed(result)
        self.assertEqual(backups(self.agents / "skills"), [])
        self.assertEqual(len(skill_backups(self.agents / "skills")), 1)

    def test_an_obsolete_powershell_copy_is_removed_without_backup(self):
        self.install()
        self.mark_as_powershell_copy("alpha")
        self.publish(
            "remove alpha",
            {
                ".agents/manifest.yaml": manifest_text([("beta", ".agents/skills/beta"), ("delta", ".agents/skills/delta")]),
                ".agents/routing.json": json.dumps({"routes": []}),
            },
            removed=(".agents/skills/alpha",),
        )

        result = self.install()

        self.assert_passed(result)
        self.assertFalse(self.shared("alpha").exists())
        self.assertEqual(backups(self.agents / "skills"), [])


class CommandLineTests(SetupTestCase):
    CLI = ROOT / "setup" / "agent_context_setup.py"

    def load_cli(self):
        spec = importlib.util.spec_from_file_location("agent_context_setup_cli", self.CLI)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module

    def run_cli(self, *arguments: str) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = self.load_cli().main(list(arguments))
        return code, stdout.getvalue(), stderr.getvalue()

    def path_arguments(self, *homes: str) -> list[str]:
        result = ["--repository-path", str(self.repo), "--agents-path", str(self.agents)]
        for home in homes:
            result += [f"--{home}-home", str(getattr(self, home))]
        return result

    def test_install_and_validate_print_the_result(self):
        code, output, _ = self.run_cli(
            "install",
            "--clients",
            "codex,CLAUDE",
            "--repository-url",
            str(self.remote),
            "--git-user-name",
            "Fixture",
            "--claude-native-skills",
            "Enable",
            *self.path_arguments("codex", "claude", "copilot", "antigravity"),
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["status"], "passed")

        code, output, _ = self.run_cli("validate", *self.path_arguments("codex", "claude", "copilot", "antigravity"))
        result = json.loads(output)
        self.assertEqual((code, result["surfaces"][1]["installedSkillCount"], result["clients"]), (0, 3, ["Codex", "Claude"]))

        code, output, _ = self.run_cli("validate", "--clients", "copilot", *self.path_arguments("codex", "claude", "copilot", "antigravity"))
        self.assertEqual(code, 1)
        self.assertIn(f"Missing Copilot instruction bootstrap: {self.client_file('Copilot')}", json.loads(output)["errors"])

        code, output, _ = self.run_cli("validate", "--clients", *self.path_arguments("codex", "claude", "copilot", "antigravity"))
        self.assertEqual((code, json.loads(output)["clients"]), (0, []))

        (self.shared("beta") / "SKILL.md").write_bytes(b"Edited.\n")
        code, output, _ = self.run_cli("validate", *self.path_arguments("codex", "claude", "copilot", "antigravity"))
        self.assertEqual((code, json.loads(output)["status"]), (1, "failed"))

    def test_a_setup_error_exits_with_one(self):
        code, output, error = self.run_cli(
            "install", "--clients", "Codex", "--claude-native-skills", "enable", *self.path_arguments("codex", "claude", "copilot", "antigravity")
        )

        self.assertEqual((code, output), (1, ""))
        self.assertIn("--claude-native-skills enable or disable requires Claude in --clients.", error)
        self.assertFalse(self.agents.exists())

    def test_antigravity_install_and_validate_use_the_requested_home(self):
        paths = self.path_arguments("antigravity")
        code, _, error = self.run_cli("install", "--clients", "Antigravity", "--repository-url", str(self.remote), *paths)
        self.assertEqual((code, error), (0, ""))
        self.assertTrue(self.client_file("Antigravity").is_file())
        self.assertEqual(
            json.loads((self.antigravity / "skills.json").read_bytes()),
            {"entries": [{"path": str(self.agents / "skills")}]},
        )
        code, output, _ = self.run_cli("validate", *paths)
        self.assertEqual((code, json.loads(output)["clients"]), (0, ["Antigravity"]))

    def install_with_cli(self, *arguments: str) -> list[str]:
        code, output, error = self.run_cli(
            "install",
            "--repository-url",
            str(self.remote),
            *arguments,
            *self.path_arguments("codex", "claude", "copilot", "antigravity"),
        )
        self.assertEqual((code, error), (0, ""))
        return json.loads(output)["clients"]

    def test_an_install_without_clients_selects_codex_and_claude(self):
        self.assertEqual(self.install_with_cli(), ["Codex", "Claude"])
        self.assertFalse(self.client_file("Copilot").exists())
        self.assertFalse(self.client_file("Antigravity").exists())

    def test_an_install_without_clients_keeps_a_recorded_optional_client_current(self):
        self.assertEqual(self.install_with_cli("--clients", "Copilot"), ["Copilot"])
        bootstrap = self.client_file("Copilot").read_bytes()
        self.client_file("Copilot").unlink()

        self.assertEqual(self.install_with_cli(), ["Codex", "Claude", "Copilot"])
        self.assertEqual(self.client_file("Copilot").read_bytes(), bootstrap)
        self.assertFalse(self.client_file("Antigravity").exists())

    def test_a_lock_timeout_out_of_range_is_refused(self):
        for value in ("-1", "3601", "soon"):
            with self.subTest(value=value), self.assertRaises(SystemExit) as refused:
                self.run_cli("install", "--lock-timeout-seconds", value, *self.path_arguments("codex", "claude", "copilot", "antigravity"))
            self.assertEqual(refused.exception.code, 2)
        self.assertFalse(self.agents.exists())

    def test_install_stops_while_the_sync_lock_is_held(self):
        lock = SyncLock(str(self.agents / LOCK_FILE), 0)
        self.assertTrue(lock.acquire())
        try:
            code, output, error = self.run_cli(
                "install",
                "--clients",
                "claude",
                "--repository-url",
                str(self.remote),
                "--git-user-name",
                "Fixture",
                "--lock-timeout-seconds",
                "0",
                *self.path_arguments("codex", "claude", "copilot", "antigravity"),
            )
        finally:
            lock.release()

        self.assertEqual((code, output), (1, ""))
        self.assertIn("Another Agent Context skill sync or setup is still running", error)
        self.assertEqual(os.listdir(self.agents), [LOCK_FILE])
        self.assertFalse(self.claude.exists())

    def test_roots_that_overlap_the_checkout_are_refused_before_the_lock_is_taken(self):
        inside = self.repo / "agents"
        code, output, error = self.run_cli(
            "install",
            "--clients",
            "claude",
            "--repository-url",
            str(self.remote),
            "--git-user-name",
            "Fixture",
            "--repository-path",
            str(self.repo),
            "--agents-path",
            str(inside),
            "--claude-home",
            str(self.claude),
        )

        self.assertEqual((code, output), (1, ""))
        self.assertIn(f"Managed root 'AgentsPath' overlaps the Agent Context checkout: {inside}", error)
        self.assertFalse(inside.exists())
        self.assertFalse(self.repo.exists())

    def test_clients_accept_commas_and_any_case(self):
        cli = self.load_cli()
        self.assertEqual(cli._clients(["codex,CLAUDE", "Copilot,antigravity"]), ["Codex", "Claude", "Copilot", "Antigravity"])
        with self.assertRaises(argparse.ArgumentTypeError):
            cli._clients(["Cursor"])

    def test_the_script_runs_with_its_package_despite_the_shared_name(self):
        completed = subprocess.run(
            [sys.executable, "-B", str(self.CLI), "validate", *self.path_arguments("codex", "claude", "copilot", "antigravity")],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

        self.assertEqual(completed.returncode, 1, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["status"], "failed")


if __name__ == "__main__":
    unittest.main()
