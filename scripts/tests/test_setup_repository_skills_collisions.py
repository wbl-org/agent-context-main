from __future__ import annotations

import unittest

from scripts.tests.test_setup_core import run_git, write_files
from scripts.tests.test_setup_repository_skills import EXCLUDE_START, SCOPED_PREFIX, RepositorySkillTestCase
from agent_context_setup import repository_skills
from agent_context_setup.manifest import parse_manifest
from agent_context_setup.paths import MARKER_NAME


class RepositorySkillCollisionTests(RepositorySkillTestCase):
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
