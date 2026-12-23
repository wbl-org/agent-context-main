from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from unittest import mock

from scripts.tests.test_setup_core import (
    CLIENT_FILES,
    MARKER_NAME,
    SETTINGS_SYNC_OFF,
    SKILLS,
    STATE_FILE,
    STATE_KEYS,
    SetupTestCase,
    backups,
    make_dir_link,
    manifest,
    manifest_text,
    read_marker,
    run_git,
    skill_backup_folder,
    skill_backups,
    skill_files,
    write_files,
)
from agent_context_setup import surfaces
from agent_context_setup.manifest import SkillEntry, tree_digest
from agent_context_setup.session_sync import installed_surface_current
from agent_context_setup.state import INSTALLED_MANIFEST_FILE


class InstallTests(SetupTestCase):
    def test_a_fresh_install_clones_installs_and_validates(self):
        result = self.install(claude_native_skills="enable")

        self.assert_passed(result)
        self.assertEqual((result["manifestSkillCount"], result["installedSkillCount"]), (3, 3))
        self.assertEqual([surface["installedSkillCount"] for surface in result["surfaces"]], [3, 3])
        self.assertEqual(result["pushApprovalGate"], "active")
        self.assertEqual(result["clients"], list(CLIENT_FILES))
        self.assertTrue(result["workingTreeClean"])
        self.assertTrue(result["claudeSkillEffortEnabled"])
        self.assertEqual(result["warnings"], [SETTINGS_SYNC_OFF])
        self.assertEqual([name for name in os.listdir(self.home) if name.startswith(".agent-context-clone-")], [])
        self.assertEqual(run_git("-C", str(self.repo), "config", "--get", "core.hooksPath"), "setup/git-hooks")
        for name in SKILLS:
            for root in (self.shared(name), self.native(name)):
                marker = read_marker(root)
                self.assertEqual(marker["relativePath"], f".agents/skills/{name}")
                self.assertEqual(marker["treeSha256"], manifest.tree_digest(str(root))[0])
            source = (self.repo / ".agents" / "skills" / name / "SKILL.md").read_bytes()
            self.assertEqual((self.shared(name) / "SKILL.md").read_bytes(), source)
        self.assertIn(b"description: Fixture alpha skill.\neffort: high\n---\n", (self.native("alpha") / "SKILL.md").read_bytes())
        self.assertEqual((self.native("beta") / "SKILL.md").read_bytes(), (self.shared("beta") / "SKILL.md").read_bytes())
        self.assertEqual(
            (self.agents / INSTALLED_MANIFEST_FILE).read_bytes(), (self.repo / ".agents" / "manifest.yaml").read_bytes()
        )

        state = self.state()
        self.assertEqual(list(state), STATE_KEYS)
        self.assertEqual(state["head"], run_git("-C", str(self.repo), "rev-parse", "HEAD"))
        native = state["claudeNativeSkills"]
        self.assertEqual((native["enabled"], native["mode"], native["skillEffort"]), (True, "Mirror", True))
        alpha = next(entry for entry in native["entries"] if entry["name"] == "alpha")
        self.assertEqual(alpha["skillEffort"], "high")
        self.assertEqual(state["claudeSessionSync"]["enabled"], False)
        self.assertEqual(state["codexConfigSync"]["targetPath"], str(self.codex / "config.toml"))
        self.assertEqual(
            [(adapter["client"], adapter["path"]) for adapter in state["adapters"]],
            [(client, str(self.client_file(client))) for client in CLIENT_FILES],
        )
        self.assertFalse((self.claude / "settings.json").exists())
        self.assertFalse((self.codex / "config.toml").exists())
        self.assert_passed(self.validate())

    def test_without_native_skills_only_the_shared_surface_is_installed(self):
        result = self.install()

        self.assert_passed(result)
        self.assertFalse((self.claude / "skills").exists())
        self.assertEqual(self.state()["claudeNativeSkills"]["enabled"], False)
        self.assertEqual(result["surfaces"][1]["installedSkillCount"], 0)

    def test_an_unchanged_rerun_writes_nothing(self):
        self.install(claude_native_skills="enable")
        watched = [self.agents / STATE_FILE, self.agents / INSTALLED_MANIFEST_FILE]
        watched += [root / MARKER_NAME for name in SKILLS for root in (self.shared(name), self.native(name))]
        watched += [self.client_file(client) for client in CLIENT_FILES]
        watched.append(self.antigravity / "skills.json")
        before = {path: (path.stat().st_mtime_ns, path.read_bytes()) for path in watched}
        listings = (sorted(os.listdir(self.agents / "skills")), sorted(os.listdir(self.claude / "skills")))

        result = self.install()

        self.assert_passed(result)
        self.assertEqual({path: (path.stat().st_mtime_ns, path.read_bytes()) for path in watched}, before)
        self.assertEqual((sorted(os.listdir(self.agents / "skills")), sorted(os.listdir(self.claude / "skills"))), listings)
        self.assertEqual([path for path in (self.codex, self.claude, self.copilot / "instructions") if backups(path)], [])

    def test_the_fast_forward_reconciles_new_moved_and_obsolete_skills(self):
        self.install(claude_native_skills="enable")
        edited = self.shared("delta") / "SKILL.md"
        edited.write_bytes(edited.read_bytes() + b"\nA user note.\n")
        gamma = {"gamma": {"SKILL.md": "---\nname: gamma\ndescription: Fixture gamma skill.\n---\n"}}
        moved = {f".agents/skills/group/alpha/{relative}": text for relative, text in SKILLS["alpha"].items()}
        self.publish(
            "replace beta and delta with gamma, move alpha",
            {
                ".agents/manifest.yaml": manifest_text([("alpha", ".agents/skills/group/alpha"), ("gamma", ".agents/skills/gamma")]),
                **moved,
                **skill_files(gamma),
            },
            removed=(".agents/skills/alpha", ".agents/skills/beta", ".agents/skills/delta"),
        )

        result = self.install()

        self.assert_passed(result)
        for root in (self.agents / "skills", self.claude / "skills"):
            self.assertTrue((root / "gamma" / MARKER_NAME).is_file())
            self.assertFalse((root / "beta").exists())
            self.assertFalse((root / "delta").exists())
            self.assertEqual(read_marker(root / "alpha")["relativePath"], ".agents/skills/group/alpha")
        self.assertEqual(backups(self.claude / "skills"), [])
        self.assertEqual(backups(self.agents / "skills"), [])
        preserved = skill_backups(self.agents / "skills")
        self.assertEqual(len(preserved), 1)
        self.assertTrue(preserved[0].startswith("delta.backup-"))
        self.assertIn(b"A user note.", (skill_backup_folder(self.agents / "skills") / preserved[0] / "SKILL.md").read_bytes())
        self.assertTrue(any(w.startswith("Modified obsolete managed skill 'delta' was preserved at") for w in result["warnings"]))

        rerun = self.install()

        self.assert_passed(rerun)
        self.assertEqual(skill_backups(self.agents / "skills"), preserved)
        self.assertFalse(any("delta" in warning for warning in rerun["warnings"]))

    def test_leftover_staging_and_backups_leave_the_skill_root(self):
        self.install(claude_native_skills="enable")
        native = self.claude / "skills"
        staging = native / ".alpha.agent-context-staging-0123abcd"
        legacy_backup = native / "beta.backup-20260101-000000000"
        write_files(staging, {"SKILL.md": "---\nname: alpha\n---\n"})
        write_files(legacy_backup, {"SKILL.md": "---\nname: beta\n---\nA user note.\n"})
        stale_staging = self.claude / ".agent-context-staging" / "alpha.feedface"
        write_files(stale_staging, {"SKILL.md": "---\nname: alpha\n---\n"})
        old = os.stat(stale_staging).st_mtime - 3600
        os.utime(stale_staging, (old, old))
        fresh_staging = self.claude / ".agent-context-staging" / "beta.cafebabe"
        write_files(fresh_staging, {"SKILL.md": "---\nname: beta\n---\n"})
        self.assertFalse(installed_surface_current(self.state()["claudeNativeSkills"]))

        result = self.install()

        self.assert_passed(result)
        self.assertEqual(sorted(os.listdir(native)), sorted(SKILLS))
        moved = skill_backup_folder(native) / legacy_backup.name
        self.assertIn(b"A user note.", (moved / "SKILL.md").read_bytes())
        self.assertFalse(stale_staging.exists())
        self.assertTrue(fresh_staging.is_dir(), "staging younger than any running install is kept")
        self.assertTrue(any(w.startswith("Removed the leftover skill staging folder") for w in result["warnings"]))
        self.assertTrue(any(w.startswith(f"Skill backup '{legacy_backup}' was moved out") for w in result["warnings"]))
        self.assertTrue(installed_surface_current(self.state()["claudeNativeSkills"]))

    def test_orphan_managed_entries_are_removed(self):
        self.install()
        shutil.copytree(self.shared("alpha"), self.shared("orphan"))
        make_dir_link(self.shared("zeta"), self.repo / ".agents" / "skills" / "zeta")
        stale = self.validate()
        self.assertEqual(stale["status"], "failed")
        self.assertIn("Obsolete installer-managed shared skill remains installed: orphan", stale["errors"])
        self.assertIn("Obsolete installer-managed shared skill remains installed: zeta", stale["errors"])

        result = self.install()

        self.assert_passed(result)
        self.assertFalse(os.path.lexists(self.shared("orphan")))
        self.assertFalse(os.path.lexists(self.shared("zeta")))
        self.assertTrue((self.repo / ".agents" / "skills" / "zeta" / "SKILL.md").is_file())
        self.assertEqual(backups(self.agents / "skills"), [])

    def test_skipped_client_instructions_keep_their_files_and_records(self):
        self.install()
        recorded = self.state()["adapters"]
        installed = self.client_file("Codex").read_bytes()
        self.publish("change the Codex fragment", {"setup/codex-local/AGENTS.fragment.md": "Changed Codex bootstrap.\n"})

        result = self.install(skip_client_instructions=True)

        self.assert_passed(result)
        self.assertEqual(result["clients"], [])
        self.assertEqual(self.state()["adapters"], recorded)
        self.assertEqual(self.client_file("Codex").read_bytes(), installed)
        self.assertIn("Codex managed instruction block does not match the current repository fragment.", self.validate()["errors"])

        self.assert_passed(self.install())
        self.assertIn(b"Changed Codex bootstrap.", self.client_file("Codex").read_bytes())


class InstallCopyRollbackTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        base = self.temporary.name
        source = os.path.join(base, "source", "demo")
        os.makedirs(source)
        with open(os.path.join(source, "SKILL.md"), "w", encoding="utf-8") as handle:
            handle.write("new\n")
        self.entry = SkillEntry("demo", "demo", source, tree_digest(source)[0])
        self.root = os.path.join(base, "home", "skills")
        self.destination = os.path.join(self.root, "demo")
        os.makedirs(self.destination)
        with open(os.path.join(self.destination, "SKILL.md"), "w", encoding="utf-8") as handle:
            handle.write("old\n")

    def install_with_failing_swap(self, action: str) -> list[str]:
        rename = os.rename
        destination = self.destination

        def refuse_swap(source, target):
            if os.path.normcase(str(target)) == os.path.normcase(destination) and ".aside-" not in str(source) and ".backup-" not in str(source):
                raise PermissionError(13, "in use", str(target))
            return rename(source, target)

        warnings: list[str] = []
        with mock.patch.object(surfaces.os, "rename", refuse_swap), self.assertRaises(PermissionError):
            surfaces.install_copy(self.entry, destination, "identity", surfaces._displacement(self.entry, destination, action, warnings))
        return warnings

    def test_a_failed_swap_puts_a_replaced_entry_back(self):
        self.install_with_failing_swap("replace")
        with open(os.path.join(self.destination, "SKILL.md"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "old\n")
        staging = surfaces.work_folder(self.root, surfaces.STAGING_FOLDER_NAME)
        self.assertEqual(os.listdir(staging) if os.path.isdir(staging) else [], [])

    def test_a_failed_swap_puts_a_backed_up_entry_back(self):
        warnings = self.install_with_failing_swap("backup")
        with open(os.path.join(self.destination, "SKILL.md"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "old\n")
        self.assertEqual(warnings, [])
        backups_folder = surfaces.work_folder(self.root, surfaces.BACKUP_FOLDER_NAME)
        self.assertEqual(os.listdir(backups_folder) if os.path.isdir(backups_folder) else [], [])

    def test_a_successful_swap_removes_the_entry_moved_aside(self):
        warnings: list[str] = []
        surfaces.install_copy(self.entry, self.destination, "identity", surfaces._displacement(self.entry, self.destination, "replace", warnings))
        with open(os.path.join(self.destination, "SKILL.md"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "new\n")
        self.assertEqual(warnings, [])
        self.assertFalse(os.path.isdir(surfaces.work_folder(self.root, surfaces.STAGING_FOLDER_NAME)))

    def test_a_staged_copy_of_an_old_source_is_not_stale(self):
        old = surfaces.time.time() - surfaces.STAGING_MAXIMUM_AGE_SECONDS - 60
        os.utime(self.entry.source_path, (old, old))
        staged_times: list[float] = []
        digest = surfaces.tree_digest

        def record_staging_time(path):
            staged_times.append(os.lstat(path).st_mtime)
            return digest(path)

        warnings: list[str] = []
        with mock.patch.object(surfaces, "tree_digest", record_staging_time):
            surfaces.install_copy(self.entry, self.destination, "identity", surfaces._displacement(self.entry, self.destination, "replace", warnings))
        self.assertEqual(len(staged_times), 1)
        self.assertGreater(staged_times[0], surfaces.time.time() - surfaces.STAGING_MAXIMUM_AGE_SECONDS)

    def test_a_stale_entry_left_aside_is_removed_with_stale_staging(self):
        staging = surfaces.work_folder(self.root, surfaces.STAGING_FOLDER_NAME)
        old = int(surfaces.time.time()) - surfaces.STAGING_MAXIMUM_AGE_SECONDS - 60
        stale = os.path.join(staging, f"demo.aside-{old}-{'a' * 32}")
        fresh = os.path.join(staging, f"demo.aside-{int(surfaces.time.time())}-{'b' * 32}")
        os.makedirs(stale)
        os.makedirs(fresh)
        surfaces.clear_root_leftovers(self.root, [])
        self.assertEqual((os.path.isdir(stale), os.path.isdir(fresh)), (False, True))


if __name__ == "__main__":
    unittest.main()
