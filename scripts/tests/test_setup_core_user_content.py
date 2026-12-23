from __future__ import annotations

import json
import unittest
from unittest import mock

from scripts.tests.test_setup_core import (
    MARKER_NAME,
    STATE_FILE,
    SetupTestCase,
    backups,
    make_dir_link,
    run_git,
    skill_backup_folder,
    skill_backups,
    write_files,
)
from agent_context_setup import paths
from agent_context_setup.state import INSTALLED_MANIFEST_FILE


class UserContentTests(SetupTestCase):
    def test_an_unproven_directory_blocks_installation_until_replacement(self):
        write_files(self.shared("alpha"), {"user.md": "Mine.\n"})

        self.assert_setup_error(
            f"Existing unproven skill entry blocks installation: {self.shared('alpha')}. "
            "Rerun with --replace-existing-skills (-ReplaceExistingSkills in PowerShell)"
        )
        self.assertFalse((self.agents / STATE_FILE).exists())
        self.assertFalse(self.shared("beta").exists())

        result = self.install(replace_existing_skills=True)

        self.assert_passed(result)
        self.assertEqual(backups(self.agents / "skills"), [])
        [backup] = skill_backups(self.agents / "skills")
        self.assertTrue((skill_backup_folder(self.agents / "skills") / backup / "user.md").is_file())
        self.assertTrue(any(w.startswith("Existing skill 'alpha' was backed up to") for w in result["warnings"]))

    def test_a_foreign_link_is_preserved_as_a_link(self):
        user = self.base / "user-beta"
        write_files(user, {"SKILL.md": "Mine.\n"})
        (self.agents / "skills").mkdir(parents=True)
        make_dir_link(self.shared("beta"), user)

        self.assert_setup_error(f"Existing unproven skill entry blocks installation: {self.shared('beta')}.")
        result = self.install(replace_existing_skills=True)

        self.assert_passed(result)
        self.assertEqual(backups(self.agents / "skills"), [])
        [backup] = skill_backups(self.agents / "skills")
        self.assertTrue(paths.is_link(skill_backup_folder(self.agents / "skills") / backup))
        self.assertEqual((user / "SKILL.md").read_bytes(), b"Mine.\n")
        self.assertTrue((self.shared("beta") / MARKER_NAME).is_file())

    def test_a_managed_link_is_replaced_by_a_copy_without_backup(self):
        self.clone()
        (self.agents / "skills").mkdir(parents=True)
        make_dir_link(self.shared("alpha"), self.repo / ".agents" / "skills" / "alpha")

        result = self.install()

        self.assert_passed(result)
        self.assertFalse(paths.is_link(self.shared("alpha")))
        self.assertTrue((self.shared("alpha") / MARKER_NAME).is_file())
        self.assertEqual(backups(self.agents / "skills"), [])
        self.assertEqual(run_git("-C", str(self.repo), "status", "--porcelain"), "")

    def test_a_failed_stage_keeps_the_installed_skill_of_a_replacement(self):
        self.install()
        installed = (self.shared("alpha") / "SKILL.md").read_bytes()
        self.publish("change alpha", {".agents/skills/alpha/Added.md": "Added.\n"})

        with mock.patch("agent_context_setup.surfaces.shutil.copytree", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.install()

        self.assertEqual((self.shared("alpha") / "SKILL.md").read_bytes(), installed)
        self.assertTrue((self.shared("alpha") / MARKER_NAME).is_file())
        self.assertFalse((self.shared("alpha") / "Added.md").exists())
        self.assertEqual(backups(self.agents / "skills"), [])
        self.assert_passed(self.install())
        self.assertEqual((self.shared("alpha") / "Added.md").read_bytes(), b"Added.\n")

    def test_a_failed_stage_keeps_the_edited_skill_in_place_of_a_backup(self):
        self.install()
        (self.shared("alpha") / "user.md").write_bytes(b"Mine.\n")
        self.publish("change alpha", {".agents/skills/alpha/Added.md": "Added.\n"})

        with mock.patch("agent_context_setup.surfaces.shutil.copytree", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.install()

        self.assertEqual((self.shared("alpha") / "user.md").read_bytes(), b"Mine.\n")
        self.assertEqual(skill_backups(self.agents / "skills"), [])
        self.assert_passed(self.install())
        self.assertEqual(len(skill_backups(self.agents / "skills")), 1)

    def test_validation_reports_a_link_entry(self):
        self.install()
        paths.remove_tree(str(self.shared("alpha")))
        make_dir_link(self.shared("alpha"), self.repo / ".agents" / "skills" / "alpha")

        result = self.validate()

        self.assertEqual(result["status"], "failed")
        self.assertIn(
            "Installed skill 'alpha' is a symbolic link or junction; rerun setup to replace it with an installer-managed copy.",
            result["errors"],
        )

    def test_validation_reports_an_edited_copy_and_a_missing_state(self):
        self.install()
        notes = self.shared("alpha") / "Notes.md"
        notes.write_bytes(b"Edited.\n")
        self.assertIn("Installed mirror 'alpha' does not match the current repository tree.", self.validate()["errors"])
        (self.agents / STATE_FILE).unlink()
        self.assertIn(f"Setup state is missing: {self.agents / STATE_FILE}", self.validate()["errors"])

    def test_an_invalid_legacy_manifest_needs_replacement(self):
        write_files(self.agents, {INSTALLED_MANIFEST_FILE: "not a manifest\n"})

        self.assert_setup_error(
            "Legacy installed manifest is invalid and will not be overwritten: "
            "The repository manifest must declare exactly version: 1. Rerun with --replace-existing-skills"
        )
        result = self.install(replace_existing_skills=True)

        self.assert_passed(result)
        self.assertEqual(len(backups(self.agents)), 1)
        self.assertTrue(any(w.startswith("Invalid legacy installed manifest was backed up to") for w in result["warnings"]))

    def test_a_directory_at_the_manifest_path_needs_replacement(self):
        (self.agents / INSTALLED_MANIFEST_FILE).mkdir(parents=True)

        self.assert_setup_error(f"Installed manifest path is not a regular file: {self.agents / INSTALLED_MANIFEST_FILE}.")

    def test_a_reserved_marker_in_the_source_refuses_install_before_any_change(self):
        self.publish("commit a marker", {f".agents/skills/beta/{MARKER_NAME}": "{}"})

        self.assert_setup_error(f"Manifest skill contains the reserved installer marker '{MARKER_NAME}':")
        self.assertFalse(self.agents.exists())

    def test_a_corrupt_or_foreign_state_is_refused(self):
        write_files(self.agents, {STATE_FILE: "{"})
        self.assert_setup_error("Setup state is invalid JSON and will not be overwritten automatically:")
        write_files(self.agents, {STATE_FILE: json.dumps({"schemaVersion": 1, "repositoryIdentity": "github.com/other/repo"})})
        self.assert_setup_error("Setup state belongs to an unexpected repository identity: github.com/other/repo")
        write_files(self.agents, {STATE_FILE: json.dumps({"schemaVersion": 2})})
        self.assert_setup_error("Unsupported setup state schemaVersion")


if __name__ == "__main__":
    unittest.main()
