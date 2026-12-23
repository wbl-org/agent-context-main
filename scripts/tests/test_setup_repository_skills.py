from __future__ import annotations

import unittest
from pathlib import Path

from scripts.tests.test_setup_core import (
    SKILLS,
    STATE_KEYS,
    SetupTestCase,
    manifest_text,
    read_marker,
    run_git,
    skill_files,
    write_files,
)
from agent_context_setup import repository_skills
from agent_context_setup.manifest import SkillEntry, parse_manifest
from agent_context_setup.paths import MARKER_NAME, SetupError
from agent_context_setup.session_sync import run_sync


SCOPED_PREFIX = ".agents/skills/repositories/Owner__App"
SCOPED = {
    "app-one": {"SKILL.md": "---\nname: app-one\ndescription: Fixture application skill.\n---\n"},
    "app-tracked": {"SKILL.md": "---\nname: app-tracked\ndescription: Fixture colliding application skill.\n---\n"},
}
EXCLUDE_START = "# BEGIN Agent Context managed Claude skills"


class RepositorySkillTests(SetupTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.publish(
            "declare application skills",
            {
                ".agents/manifest.yaml": manifest_text(
                    [(name, f".agents/skills/{name}") for name in SKILLS], extensions=(".agents/repository/*/manifest.yaml",)
                ),
                ".agents/repository/App/manifest.yaml": manifest_text([(name, f"{SCOPED_PREFIX}/{name}") for name in SCOPED]),
                **skill_files(SCOPED, SCOPED_PREFIX),
            },
        )
        self.app = self.make_checkout("app", "https://example.invalid/Owner/App.git")
        self.clone()
        run_git("-C", str(self.repo), "config", "--local", "--add", "agentcontext.globalSkillScope", "Owner/App")

    def make_checkout(self, name: str, origin: str) -> Path:
        checkout = self.base / name
        write_files(checkout, {"README.md": "Application.\n", ".claude/skills/app-tracked/SKILL.md": "---\nname: app-tracked\n---\n"})
        run_git("init", "-q", "-b", "main", str(checkout))
        run_git("-C", str(checkout), "add", "-A")
        run_git("-C", str(checkout), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "seed the application")
        run_git("-C", str(checkout), "remote", "add", "origin", origin)
        return checkout

    def app_skill(self, name: str) -> Path:
        return self.app / ".claude" / "skills" / name

    def exclude_text(self) -> str:
        path = self.app / ".git" / "info" / "exclude"
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def assert_app_clean(self) -> None:
        self.assertEqual(run_git("-C", str(self.app), "status", "--porcelain", "--untracked-files=all"), "")

    def test_malformed_reserved_scope_is_rejected_before_global_selection(self):
        core = SkillEntry("alpha", ".agents/skills/alpha", "")
        valid = SkillEntry("app-one", f"{SCOPED_PREFIX}/app-one", "")
        self.assertEqual(repository_skills.shared_entries([core, valid], set()), [core])
        self.assertEqual(repository_skills.shared_entries([core, valid], {"owner/app"}), [core, valid])
        for relative in (
            f"{SCOPED_PREFIX}/group/private-skill",
            ".agents/skills/repositories/private-skill",
            ".agents/skills/Repositories/Owner__App/private-skill",
        ):
            with self.subTest(relative=relative):
                malformed = SkillEntry("private-skill", relative, "")
                with self.assertRaisesRegex(SetupError, "Malformed repository-scoped skill path"):
                    repository_skills.shared_entries([core, malformed], set())

    def test_default_scope_and_revocation_reconcile_global_discovery(self):
        self.assert_passed(self.install(claude_native_skills="enable"))
        self.assertTrue(self.shared("app-one").exists())
        self.assertTrue(self.native("app-one").exists())
        run_git("-C", str(self.repo), "config", "--local", "--unset-all", "agentcontext.globalSkillScope")
        run_git("-C", str(self.repo), "config", "--local", "--add", "agentcontext.globalSkillScope", "Other/Repository")
        foreign = self.make_checkout("foreign", "https://example.invalid/Other/Repository.git")
        result = self.install(claude_repository_checkouts=[str(self.app), str(foreign)])
        self.assert_passed(result)
        self.assertFalse(self.shared("app-one").exists())
        self.assertFalse(self.native("app-one").exists())
        self.assertFalse(self.native("app-tracked").exists())
        self.assertTrue(self.app_skill("app-one").exists())
        self.assertFalse((foreign / ".claude" / "skills" / "app-one").exists())
        self.assertTrue(self.shared("alpha").exists())
        self.assert_passed(self.validate())
        self.assert_passed(self.install(claude_repository_checkouts=[]))
        self.assertFalse(self.app_skill("app-one").exists())
        self.assertFalse(self.native("app-one").exists())

    def test_session_sync_reconciles_config_only_scope_changes(self):
        self.assert_passed(self.install(claude_native_skills="enable", claude_repository_checkouts=[str(self.app)]))
        head = self.state()["head"]
        digest = self.state()["manifestSha256"]

        def sync():
            result = run_sync(
                repository_url=str(self.remote), branch="main", repository_path=str(self.repo),
                agents_path=str(self.agents), codex_home=str(self.codex), claude_home=str(self.claude),
                copilot_home=str(self.copilot), antigravity_home=str(self.antigravity),
                git_user_name="Fixture", skip_claude_ai_report=True, skip_skills_upload=True,
            )
            self.assertEqual(result["errors"], [])
            self.assertEqual(self.state()["head"], head)
            self.assertEqual(self.state()["manifestSha256"], digest)
            self.assertTrue(self.shared("alpha").exists())
            self.assertTrue(self.app_skill("app-one").exists())
            return result

        self.assertTrue(self.shared("app-one").exists())
        self.assertTrue(self.native("app-tracked").exists())
        self.assertEqual(sync()["status"], "current")
        run_git("-C", str(self.repo), "config", "--local", "--unset-all", "agentcontext.globalSkillScope")
        self.assertEqual(sync()["status"], "updated")
        self.assertFalse(self.shared("app-one").exists())
        self.assertFalse(self.native("app-tracked").exists())
        run_git("-C", str(self.repo), "config", "--local", "--add", "agentcontext.globalSkillScope", "Owner/App")
        self.assertEqual(sync()["status"], "updated")
        self.assertTrue(self.shared("app-one").exists())
        self.assertTrue(self.native("app-tracked").exists())

    def test_scoped_skills_move_into_the_verified_checkout_and_persist(self):
        self.install(claude_native_skills="enable")
        self.assertTrue((self.native("app-one") / MARKER_NAME).is_file())

        result = self.install(claude_repository_checkouts=[str(self.app)])

        self.assert_passed(result)
        self.assertFalse(self.native("app-one").exists())
        self.assertTrue((self.native("app-tracked") / MARKER_NAME).is_file())
        self.assertEqual(read_marker(self.app_skill("app-one"))["relativePath"], f"{SCOPED_PREFIX}/app-one")
        self.assertFalse((self.app_skill("app-tracked") / MARKER_NAME).exists())
        self.assertIn("/.claude/skills/app-one/", self.exclude_text())
        self.assert_app_clean()
        self.assertIn(
            f"Repository skill 'app-tracked' cannot be placed because "
            f"'{self.app_skill('app-tracked')}' exists and is not installer-managed (content_duplication).",
            result["warnings"],
        )
        self.assertEqual(
            [(surface["id"], surface["installedSkillCount"]) for surface in result["surfaces"]],
            [("shared", 5), ("claude-native", 4), ("claude-repository", 1)],
        )
        state = self.state()
        self.assertEqual(list(state), STATE_KEYS)
        repository = state["claudeRepositorySkills"]
        self.assertEqual(repository["checkouts"], [str(self.app)])
        self.assertEqual([entry["name"] for entry in repository["surfaces"][0]["entries"]], ["app-one"])

        rerun = self.install()

        self.assert_passed(rerun)
        self.assertEqual(self.state()["claudeRepositorySkills"], repository)
        self.assert_passed(self.validate())

    def test_clearing_the_checkouts_returns_the_skills_user_wide(self):
        self.install(claude_native_skills="enable", claude_repository_checkouts=[str(self.app)])

        result = self.install(claude_repository_checkouts=[])

        self.assert_passed(result)
        self.assertTrue((self.native("app-one") / MARKER_NAME).is_file())
        self.assertFalse(self.app_skill("app-one").exists())
        self.assertNotIn(EXCLUDE_START, self.exclude_text())
        self.assert_app_clean()
        self.assertEqual(self.state()["claudeRepositorySkills"], {"checkouts": [], "surfaces": []})

    def test_disabling_native_skills_cleans_the_checkout(self):
        self.install(claude_native_skills="enable", claude_repository_checkouts=[str(self.app)])

        result = self.install(claude_native_skills="disable")

        self.assert_passed(result)
        self.assertFalse(self.app_skill("app-one").exists())
        self.assertNotIn(EXCLUDE_START, self.exclude_text())
        self.assert_app_clean()
        self.assertEqual(self.state()["claudeRepositorySkills"]["checkouts"], [str(self.app)])

    def test_an_unusable_checkout_is_skipped_with_a_warning(self):
        foreign = self.make_checkout("foreign", "https://example.invalid/Other/Repository.git")
        (self.app / "sub").mkdir()
        missing = self.base / "missing"

        result = self.install(
            claude_native_skills="enable",
            claude_repository_checkouts=[f"{missing};{self.app / 'sub'}", str(foreign)],
        )

        self.assert_passed(result)
        self.assertTrue((self.native("app-one") / MARKER_NAME).is_file())
        skip = "its repository skills are not installed there."
        self.assertIn(f"Configured Claude repository checkout is missing: {missing}; {skip}", result["warnings"])
        self.assertIn(
            f"Configured Claude repository checkout is not the root of a Git work tree: {self.app / 'sub'}; {skip}",
            result["warnings"],
        )
        self.assertIn(
            f"Configured Claude repository checkout '{foreign}' has no origin with repository-scoped "
            "Agent Context skills; it is skipped.",
            result["warnings"],
        )
        self.assertFalse((foreign / ".claude" / "skills" / "app-one").exists())
        self.assertEqual(len(self.state()["claudeRepositorySkills"]["checkouts"]), 3)

    def test_a_checkout_overlapping_a_managed_root_fails_before_any_change(self):
        self.assert_setup_error(
            "Claude repository checkout overlaps the Agent Context checkout",
            claude_native_skills="enable",
            claude_repository_checkouts=[str(self.repo)],
        )
        self.assert_setup_error(
            "overlaps managed root 'AgentsPath'",
            claude_native_skills="enable",
            claude_repository_checkouts=[str(self.agents)],
        )
        self.assertFalse(self.claude.exists())
        self.assert_setup_error(
            "--claude-repository-checkouts requires Claude in --clients.",
            clients=["Codex"],
            claude_repository_checkouts=[str(self.app)],
        )

    def test_a_name_the_checkout_starts_tracking_is_never_removed(self):
        self.install(claude_native_skills="enable", claude_repository_checkouts=[str(self.app)])
        run_git("-C", str(self.app), "add", "-f", ".claude/skills/app-one/SKILL.md")
        run_git("-C", str(self.app), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "track app-one")

        result = self.install()

        self.assert_passed(result)
        self.assertTrue((self.app_skill("app-one") / "SKILL.md").is_file())
        self.assertFalse((self.app_skill("app-one") / MARKER_NAME).exists())
        self.assertTrue((self.native("app-one") / MARKER_NAME).is_file())
        self.assertIn(
            f"The checkout now tracks '{self.app_skill('app-one')}'; only the installer marker was removed from it.",
            result["warnings"],
        )
        self.assertNotIn(EXCLUDE_START, self.exclude_text())
        self.assert_app_clean()
        self.assertEqual(self.state()["claudeRepositorySkills"]["surfaces"], [])

    def test_an_adapter_naming_its_tracked_source_raises_no_warning(self):
        adapter = "---\nname: app-tracked\ndescription: Fixture adapter.\n---\n\nRead `.claude/skills/app-tracked/SKILL.md` first.\n"
        self.publish("name the native source", {f"{SCOPED_PREFIX}/app-tracked/SKILL.md": adapter})

        result = self.install(claude_native_skills="enable", claude_repository_checkouts=[str(self.app)])

        self.assert_passed(result)
        self.assertTrue((self.native("app-tracked") / MARKER_NAME).is_file())
        self.assertEqual([warning for warning in result["warnings"] if "app-tracked" in warning], [])
        self.assertEqual([warning for warning in self.validate()["warnings"] if "app-tracked" in warning], [])
        self.assert_app_clean()

    def test_an_unmanaged_entry_at_the_destination_is_a_discovery_collision(self):
        write_files(self.app_skill("app-one"), {"SKILL.md": "---\nname: app-one\n---\n"})

        result = self.install(claude_native_skills="enable", claude_repository_checkouts=[str(self.app)])

        self.assert_passed(result)
        self.assertTrue((self.native("app-one") / MARKER_NAME).is_file())
        self.assertIn(
            f"Repository skill 'app-one' cannot be placed because "
            f"'{self.app_skill('app-one')}' exists and is not installer-managed (discovery_collision).",
            result["warnings"],
        )

    def test_a_general_skill_shadowing_a_tracked_one_is_a_discovery_collision(self):
        write_files(self.app, {".claude/skills/alpha/SKILL.md": "---\nname: alpha\n---\n"})
        run_git("-C", str(self.app), "add", "-A")
        run_git("-C", str(self.app), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "track alpha")
        warning = (
            f"User-wide Claude skill 'alpha' takes precedence over the project skill '{self.app_skill('alpha')}' "
            "without naming it as its source (discovery_collision)."
        )

        result = self.install(claude_native_skills="enable", claude_repository_checkouts=[str(self.app)])

        self.assert_passed(result)
        self.assertIn(warning, result["warnings"])

        adapter = "---\nname: alpha\ndescription: Fixture adapter.\n---\n\nSee `.claude/skills/alpha/SKILL.md`.\n"
        self.publish("name the native source", {".agents/skills/alpha/SKILL.md": adapter})

        self.assertNotIn(warning, self.install()["warnings"])

    def test_an_off_override_of_a_tracked_skill_warns_that_it_hides_it(self):
        fragment = '{"skillOverrides": {"app-tracked": "off", "app-one": "off", "alpha": "name-only"}}\n'
        self.publish("hide skills", {"setup/claude-local/settings.fragment.json": fragment})
        warning = (
            f"Claude settings fragment hides the project skill '{self.app_skill('app-tracked')}' "
            "by setting skillOverrides for 'app-tracked' to 'off' (discovery_collision)."
        )

        result = self.install(claude_native_skills="enable", claude_repository_checkouts=[str(self.app)])

        self.assertIn(warning, result["warnings"])
        self.assertIn(warning, self.validate()["warnings"])
        self.assertEqual([item for item in result["warnings"] if "hides the project skill" in item], [warning])

    def test_an_override_other_than_exact_off_does_not_warn(self):
        self.publish("uppercase override", {"setup/claude-local/settings.fragment.json": '{"skillOverrides": {"app-tracked": "OFF"}}\n'})

        result = self.install(claude_native_skills="enable", claude_repository_checkouts=[str(self.app)])

        self.assertEqual([item for item in result["warnings"] if "hides the project skill" in item], [])

    def test_a_mirror_named_like_a_tracked_codex_skill_is_a_discovery_collision(self):
        write_files(
            self.app,
            {
                ".agents/skills/app-one/SKILL.md": "---\nname: app-one\n---\n",
                ".agents/skills/app-tracked/notes.md": "No skill file.\n",
                ".agents/skills/unrelated/SKILL.md": "---\nname: unrelated\n---\n",
            },
        )
        run_git("-C", str(self.app), "add", "-A")
        run_git("-C", str(self.app), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "track Codex skills")
        expected = (
            "Shared skill 'app-one' is a mirror, so Codex lists it under the same name as the repository skill "
            f"'{self.app / '.agents' / 'skills' / 'app-one'}' (discovery_collision)."
        )

        self.install(claude_native_skills="enable", claude_repository_checkouts=[str(self.app)])
        found = [item for item in self.validate()["warnings"] if item.startswith("Shared skill ")]

        self.assertEqual(found, [expected])

    def test_shared_mirror_warnings_need_a_mirror_surface(self):
        write_files(self.app, {".agents/skills/app-one/SKILL.md": "---\nname: app-one\n---\n"})
        run_git("-C", str(self.app), "add", "-A")
        run_git("-C", str(self.app), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "track a Codex skill")
        checkout = repository_skills.Checkout(str(self.app), "Owner/App", "", "", {})
        self.install()
        entries = parse_manifest(str(self.repo / ".agents" / "manifest.yaml"), str(self.repo))

        self.assertEqual(repository_skills.shared_mirror_warnings(entries, [checkout], "Junction"), [])
        self.assertEqual(len(repository_skills.shared_mirror_warnings(entries, [checkout], "Mirror")), 1)

    def test_a_tracked_installer_marker_is_left_in_place(self):
        self.install(claude_native_skills="enable", claude_repository_checkouts=[str(self.app)])
        run_git("-C", str(self.app), "add", "-f", ".claude/skills/app-one")
        run_git("-C", str(self.app), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "track app-one with its marker")

        result = self.install()

        self.assert_passed(result)
        self.assertTrue((self.app_skill("app-one") / MARKER_NAME).is_file())
        self.assertIn(
            f"The checkout tracks the installer marker in '{self.app_skill('app-one')}'; it was left in place.",
            result["warnings"],
        )
        self.assert_app_clean()

    def test_a_linked_worktree_is_skipped_with_a_warning(self):
        linked = self.base / "app-linked"
        run_git("-C", str(self.app), "worktree", "add", "-q", "-b", "side", str(linked))

        result = self.install(claude_native_skills="enable", claude_repository_checkouts=[str(linked)])

        self.assert_passed(result)
        self.assertIn(
            "Configured Claude repository checkout is a linked worktree, which shares the Git exclude file of its "
            f"main work tree: {linked}; its repository skills are not installed there.",
            result["warnings"],
        )
        self.assertTrue((self.native("app-one") / MARKER_NAME).is_file())
        self.assertFalse((linked / ".claude" / "skills" / "app-one").exists())
        self.assertNotIn(EXCLUDE_START, self.exclude_text())

    def test_a_damaged_exclude_block_keeps_the_user_lines(self):
        exclude = self.app / ".git" / "info" / "exclude"
        exclude.write_text(f"# user\n{EXCLUDE_START}\n/keep-me/\n", encoding="utf-8")

        self.install(claude_native_skills="enable", claude_repository_checkouts=[str(self.app)])
        self.install(claude_repository_checkouts=[])

        self.assertEqual(self.exclude_text(), f"# user\n{EXCLUDE_START}\n/keep-me/\n")

    def test_a_recorded_checkout_with_an_unreadable_exclude_file_is_left_in_place(self):
        self.install(claude_native_skills="enable", claude_repository_checkouts=[str(self.app)])
        exclude = self.app / ".git" / "info" / "exclude"
        damaged = exclude.read_bytes() + b"# caf\xe9\n"
        exclude.write_bytes(damaged)
        recorded = self.state()["claudeRepositorySkills"]["surfaces"]

        result = self.install()

        self.assert_passed(result)
        self.assertIn(
            f"Repository skills of '{self.app}' were left in place: Git exclude file is not UTF-8 text: {exclude}",
            result["warnings"],
        )
        self.assertTrue((self.app_skill("app-one") / MARKER_NAME).is_file())
        self.assertEqual(exclude.read_bytes(), damaged)
        self.assertEqual(self.state()["claudeRepositorySkills"]["surfaces"], recorded)

    def test_a_backup_of_an_edited_mirror_stays_hidden(self):
        self.install(claude_native_skills="enable", claude_repository_checkouts=[str(self.app)])
        (self.app_skill("app-one") / "SKILL.md").write_text("---\nname: app-one\n---\nEdited.\n", encoding="utf-8")

        self.install(claude_repository_checkouts=[])

        self.assertEqual(list((self.app / ".claude" / "skills").glob("app-one.backup-*")), [])
        backups = list((self.app / ".claude" / ".agent-context-skill-backups").glob("app-one.backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertIn("/.claude/.agent-context-skill-backups/app-one.backup-*/", self.exclude_text())
        self.assert_app_clean()

    def test_checkouts_without_native_skills_are_recorded_with_a_warning(self):
        result = self.install(claude_repository_checkouts=[str(self.app)])

        self.assert_passed(result)
        self.assertIn(
            "Claude repository checkouts were recorded, but they receive skills only while -ClaudeNativeSkills is enabled.",
            result["warnings"],
        )
        self.assertFalse(self.app_skill("app-one").exists())


if __name__ == "__main__":
    unittest.main()
