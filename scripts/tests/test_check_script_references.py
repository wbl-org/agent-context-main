from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import check_script_references
from scripts.tests.support import git

ROOT = Path(__file__).resolve().parents[2]
BACKTICK_STAND_IN = "|"


class TemporaryRepository:
    def repository(self, files: dict[str, str]) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        git(root, "init", "--quiet")
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text.replace(BACKTICK_STAND_IN, "`"), encoding="utf-8")
        git(root, "add", "--all")
        return root


class ScriptReferenceTests(TemporaryRepository, unittest.TestCase):
    def test_a_listed_script_and_existing_paths_pass(self):
        root = self.repository(
            {
                "scripts/tool.py": "print('tool')\n",
                "docs/catalogue.md": "Run |python scripts/tool.py --flag|.\n",
                ".agents/skills/demo/SKILL.md": "Run |scripts/helper.py|.\n",
                ".agents/skills/demo/scripts/helper.py": "print('helper')\n",
            }
        )
        self.assertEqual(check_script_references.references(root)["errors"], [])

    def test_a_missing_backticked_path_is_an_error(self):
        root = self.repository({"docs/catalogue.md": "Run |scripts/gone.py| and |scripts/gone.py|.\n"})
        self.assertEqual(
            check_script_references.references(root)["errors"],
            ["docs/catalogue.md:1 names scripts/gone.py, which does not exist"],
        )

    def test_a_skill_script_path_is_not_a_root_script_path(self):
        root = self.repository({"docs/catalogue.md": "See `.agents/skills/demo/scripts/gone.py`.\n"})
        self.assertEqual(check_script_references.references(root)["errors"], [])

    def test_a_script_named_only_by_itself_and_its_tests_is_unreferenced(self):
        root = self.repository(
            {
                "scripts/lonely.py": '"""Run |scripts/lonely.py|."""\n',
                "scripts/tests/test_lonely_cases.py": "import lonely\n",
                "scripts/other_lonely.py": "",
                "docs/catalogue.md": "Run |scripts/other_lonely.py|.\n",
            }
        )
        errors = check_script_references.references(root)["errors"]
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("scripts/lonely.py is referenced nowhere"))

    def test_an_import_by_another_script_is_a_reference(self):
        root = self.repository({"scripts/shared.py": "", "scripts/user.py": "import shared\n", "docs/catalogue.md": "|scripts/user.py|\n"})
        self.assertEqual(check_script_references.references(root)["errors"], [])

    def test_the_repository_passes(self):
        self.assertEqual(check_script_references.references(ROOT)["errors"], [])


class CatalogueTests(TemporaryRepository, unittest.TestCase):
    def test_the_repository_catalogue_is_exact(self):
        self.assertEqual(check_script_references.catalogue(ROOT)["errors"], [])

    def test_missing_stale_and_repeated_rows_are_errors(self):
        root = self.repository(
            {
                "scripts/listed.py": "",
                "scripts/unlisted.py": "",
                "scripts/tests/test_listed.py": "",
                ".github/workflows/listed.yml": "",
                ".github/workflows/unlisted.yml": "",
            }
        )
        (root / "docs").mkdir()
        (root / "docs/scripts-and-workflows.md").write_text(
            "| Script | Role |\n|---|---|\n"
            "| [listed.py](../scripts/listed.py) | Listed. |\n"
            "| [gone.py](../scripts/gone.py) | Deleted. |\n"
            "| [listed.yml](../.github/workflows/listed.yml) | push | Listed. |\n"
            "| [listed.py](../scripts/listed.py) | Again. |\n"
            "See [unlisted.py](../scripts/unlisted.py) in prose.\n",
            encoding="utf-8",
        )
        self.assertEqual(
            check_script_references.catalogue(root)["errors"],
            [
                "docs/scripts-and-workflows.md:4 lists scripts/gone.py, which is not a tracked script or workflow; remove the row",
                "docs/scripts-and-workflows.md:6 lists scripts/listed.py again; its row is on line 3",
                ".github/workflows/unlisted.yml has no row in docs/scripts-and-workflows.md; add one",
                "scripts/unlisted.py has no row in docs/scripts-and-workflows.md; add one",
            ],
        )

    def test_a_missing_catalogue_is_an_error(self):
        root = self.repository({"scripts/tool.py": ""})
        errors = check_script_references.catalogue(root)["errors"]
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("docs/scripts-and-workflows.md: cannot read the catalogue"))


class SkillScriptCopyTests(unittest.TestCase):
    def test_the_repository_copies_match(self):
        self.assertEqual(check_script_references.copies(ROOT)["errors"], [])

    def prepare_sync_repository(self, root):
        catalogue = root / check_script_references.CATALOGUE
        catalogue.parent.mkdir(parents=True, exist_ok=True)
        catalogue.write_text(
            "| [script_helpers.py](../scripts/script_helpers.py) | Shared helper. |\n",
            encoding="utf-8",
        )
        git(root, "init", "--quiet")
        git(root, "add", "--all")

    def test_sync_regenerates_only_copies_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sources = {}
            for index, (copy, source) in enumerate(sorted(check_script_references.SKILL_SCRIPT_COPIES.items())):
                content = f"canonical {index}\\n".encode()
                sources[source] = content
                for path in (source, copy):
                    (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / source).write_bytes(content)
                (root / copy).write_bytes(b"stale")
            self.prepare_sync_repository(root)
            missing = sorted(check_script_references.SKILL_SCRIPT_COPIES)[0]
            (root / missing).unlink()
            before = check_script_references.copies(root)
            self.assertEqual(len(before["errors"]), len(check_script_references.SKILL_SCRIPT_COPIES))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(check_script_references.main(["--root", str(root), "--sync-copies"]), 0)
            report = json.loads(output.getvalue())
            self.assertEqual(set(report), {"references", "catalogue", "copies"})
            self.assertEqual(report["references"]["errors"], [])
            self.assertEqual(report["catalogue"]["errors"], [])
            self.assertEqual(report["catalogue"]["rowCount"], 1)
            result = report["copies"]
            self.assertEqual(result["updated"], sorted(check_script_references.SKILL_SCRIPT_COPIES))
            self.assertEqual(result["errors"], [])
            self.assertEqual(check_script_references.copies(root)["errors"], [])
            for source, content in sources.items():
                self.assertEqual((root / source).read_bytes(), content)
            self.assertEqual(check_script_references.sync_copies(root)["updated"], [])

    def test_sync_reports_unrelated_check_failures_after_regenerating(self):
        for failing_check in ("references", "catalogue"):
            with self.subTest(failing_check=failing_check):
                root, _, pairs = self.alias_fixture()
                self.prepare_sync_repository(root)
                if failing_check == "references":
                    (root / "docs/broken.md").write_text(
                        "Run |scripts/gone.py|.\n".replace(BACKTICK_STAND_IN, chr(96)),
                        encoding="utf-8",
                    )
                else:
                    (root / check_script_references.CATALOGUE).write_text(
                        "See script_helpers.py.\n", encoding="utf-8",
                    )
                sources = {source: (root / source).read_bytes() for _, source in pairs}
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(check_script_references.main(["--root", str(root), "--sync-copies"]), 1)
                report = json.loads(output.getvalue())
                self.assertEqual(set(report), {"references", "catalogue", "copies"})
                self.assertTrue(report[failing_check]["errors"])
                other_check = "catalogue" if failing_check == "references" else "references"
                self.assertEqual(report[other_check]["errors"], [])
                self.assertEqual(report["copies"]["errors"], [])
                self.assertEqual(report["copies"]["updated"], sorted(check_script_references.SKILL_SCRIPT_COPIES))
                for copy, source in pairs:
                    self.assertEqual((root / source).read_bytes(), sources[source])
                    self.assertEqual((root / copy).read_bytes(), sources[source])

    def test_sync_cli_preserves_structured_regeneration_errors(self):
        root, _, pairs = self.alias_fixture()
        self.prepare_sync_repository(root)
        (root / pairs[-1][1]).unlink()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(check_script_references.main(["--root", str(root), "--sync-copies"]), 1)
        report = json.loads(output.getvalue())
        self.assertTrue(report["copies"]["errors"])
        self.assertEqual(report["copies"]["updated"], [])

    def test_sync_does_not_write_when_a_canonical_source_is_missing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pairs = sorted(check_script_references.SKILL_SCRIPT_COPIES.items())
            for copy, source in pairs:
                for path in (source, copy):
                    (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / source).write_bytes(b"canonical")
                (root / copy).write_bytes(b"stale")
            (root / pairs[-1][1]).unlink()
            result = check_script_references.sync_copies(root)
            self.assertTrue(result["errors"])
            self.assertEqual(result["updated"], [])
            for copy, _ in pairs:
                self.assertEqual((root / copy).read_bytes(), b"stale")

    def alias_fixture(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name) / "checkout"
        external = Path(temporary.name) / "external"
        external.mkdir()
        pairs = sorted(check_script_references.SKILL_SCRIPT_COPIES.items())
        for index, (copy, source) in enumerate(pairs):
            for relative, content in ((source, f"canonical {index}"), (copy, f"stale {index}")):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content.encode())
        return root, external, pairs

    def assert_alias_rejected(self, root, preserved, message):
        before = {path: path.read_bytes() for path in preserved}
        errors = check_script_references.copies(root)["errors"]
        self.assertTrue(any(message in error for error in errors), errors)
        result = check_script_references.sync_copies(root)
        self.assertEqual(result["updated"], [])
        self.assertTrue(any(message in error for error in result["errors"]), result)
        for path, content in before.items():
            self.assertEqual(path.read_bytes(), content, str(path))
        self.assertEqual(list(root.rglob(".skill-copy-*")), [])

    def make_symlink(self, path, target, *, directory=False):
        try:
            path.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"Symbolic links unavailable: {error}")

    def test_sync_rejects_direct_symlinks_on_either_side_before_writing(self):
        for side in (0, 1):
            with self.subTest(side=side):
                root, external, pairs = self.alias_fixture()
                path = root / pairs[-1][side]
                unrelated = external / path.name
                unrelated.write_bytes(path.read_bytes())
                path.unlink()
                self.make_symlink(path, unrelated)
                preserved = [root / name for pair in pairs for name in pair] + [unrelated]
                self.assert_alias_rejected(root, preserved, "symbolic link")
                self.assertTrue(path.is_symlink())

    def test_sync_rejects_ancestor_symlinks_on_either_side(self):
        for side in (0, 1):
            with self.subTest(side=side):
                root, external, pairs = self.alias_fixture()
                directory = (root / pairs[-1][side]).parent
                directory.rename(external / "scripts")
                self.make_symlink(directory, external / "scripts", directory=True)
                preserved = [root / name for pair in pairs for name in pair]
                preserved += list((external / "scripts").iterdir())
                self.assert_alias_rejected(root, preserved, "symbolic link")
                self.assertTrue(directory.is_symlink())

    @unittest.skipUnless(sys.platform == "win32", "Windows junctions require Windows")
    def test_sync_rejects_windows_junctions_on_either_side(self):
        for side in (0, 1):
            with self.subTest(side=side):
                root, external, pairs = self.alias_fixture()
                directory = (root / pairs[-1][side]).parent
                directory.rename(external / "scripts")
                result = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(directory), str(external / "scripts")],
                    capture_output=True, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.addCleanup(directory.rmdir)
                preserved = [root / name for pair in pairs for name in pair]
                preserved += list((external / "scripts").iterdir())
                self.assert_alias_rejected(root, preserved, "reparse point")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux mountinfo requires Linux")
    def test_sync_rejects_same_device_mounts_even_when_is_mount_is_false(self):
        for side in (0, 1):
            for leaf in (False, True):
                for matching in (False, True):
                    with self.subTest(side=side, leaf=leaf, matching=matching):
                        root, external, pairs = self.alias_fixture()
                        renamed = root.with_name("checkout with space")
                        root.rename(renamed)
                        root = renamed.resolve()
                        if matching:
                            for copy, source in pairs:
                                (root / copy).write_bytes((root / source).read_bytes())
                        path = root / pairs[-1][side]
                        mount_point = path if leaf else path.parent
                        unrelated = external / path.name
                        unrelated.write_bytes(path.read_bytes())
                        self.assertEqual(mount_point.stat().st_dev, mount_point.parent.stat().st_dev)
                        self.assertFalse(mount_point.is_mount())
                        encoded = os.fsencode(mount_point).replace(b"\\", b"\\134").replace(b" ", b"\\040")
                        mountinfo = external / "mountinfo"
                        mountinfo.write_bytes(
                            b"20 1 8:1 / / rw - ext4 /dev/root rw\n"
                            b"21 20 8:1 /external " + encoded + b" rw - ext4 /dev/root rw\n"
                        )
                        preserved = [root / name for pair in pairs for name in pair] + [unrelated]
                        with patch.object(check_script_references, "LINUX_MOUNTINFO", mountinfo):
                            self.assert_alias_rejected(root, preserved, "mount point")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux mountinfo requires Linux")
    def test_sync_fails_closed_without_usable_mountinfo(self):
        for content in (None, b"", b"invalid\n"):
            with self.subTest(content=content):
                root, external, pairs = self.alias_fixture()
                mountinfo = external / "mountinfo"
                if content is not None:
                    mountinfo.write_bytes(content)
                preserved = [root / name for pair in pairs for name in pair]
                with patch.object(check_script_references, "LINUX_MOUNTINFO", mountinfo):
                    self.assert_alias_rejected(root, preserved, "mountinfo")

    def test_sync_rejects_hard_links_to_canonical_and_external_files(self):
        for side, external_target in ((0, False), (0, True), (1, True)):
            with self.subTest(side=side, external_target=external_target):
                root, external, pairs = self.alias_fixture()
                path = root / pairs[-1][side]
                unrelated = external / "unrelated" if external_target else root / pairs[0][1]
                if external_target:
                    unrelated.write_bytes(path.read_bytes())
                path.unlink()
                try:
                    os.link(unrelated, path)
                except (OSError, NotImplementedError) as error:
                    self.skipTest(f"Hard links unavailable: {error}")
                preserved = [root / name for pair in pairs for name in pair] + [unrelated]
                self.assert_alias_rejected(root, preserved, "independently linked")
                self.assertTrue(os.path.samefile(unrelated, path))

    def test_sync_rejects_non_regular_destinations_before_writing(self):
        root, _, pairs = self.alias_fixture()
        path = root / pairs[-1][0]
        path.unlink()
        path.mkdir()
        preserved = [root / name for pair in pairs for name in pair if root / name != path]
        self.assert_alias_rejected(root, preserved, "regular")
        self.assertTrue(path.is_dir())

    def test_generated_copies_can_be_regenerated(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for source in set(check_script_references.SKILL_SCRIPT_COPIES.values()):
                path = root / source
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"canonical\n")
            result = check_script_references.sync_copies(root)
            self.assertEqual(result["errors"], [])
            self.assertEqual(result["updated"], sorted(check_script_references.SKILL_SCRIPT_COPIES))
            self.assertEqual(check_script_references.copies(root)["errors"], [])
            self.assertEqual(check_script_references.sync_copies(root)["updated"], [])
            self.assertEqual(check_script_references.copies(root)["errors"], [])

    def test_packaged_bounded_skills_start_without_a_checkout(self):
        skills = {
            "cleanup": ["machine_cleanup.py"],
            "gh-fix-ci": ["inspect_pr_checks.py"],
            "github-issue-reporter": ["report_issue.py"],
            "implementation-tester": ["eslint_changed_files.py"],
            "mod-publisher": ["claude_mods.py"],
            "pr-page-explorer": ["find_task_history.py","qa_store.py"],
            "review-follow-up": ["fetch-review-context.py"],
        }
        packager = ROOT / ".agents/skills/skill-updater/scripts/package_skill.py"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stale = root / "stale"
            (stale / "scripts").mkdir(parents=True)
            (stale / "scripts/script_helpers.py").write_text("raise AssertionError('stale helper')", encoding="utf-8")
            home = root / "home"
            home.mkdir()
            env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "PYTHONPATH": ""}
            for name, entrypoints in skills.items():
                with self.subTest(skill=name):
                    directory = root / name
                    directory.mkdir()
                    packaged = subprocess.run(
                        [sys.executable, str(packager), str(ROOT / ".agents/skills" / name), str(directory)],
                        capture_output=True, text=True, timeout=60,
                    )
                    self.assertEqual(packaged.returncode, 0, packaged.stdout + packaged.stderr)
                    with zipfile.ZipFile(directory / "skill.zip") as archive:
                        archive.extractall(directory)
                    for checkout in (None, stale):
                        isolated_env = dict(env)
                        for key in ("AGENT_CONTEXT_REPOSITORY", "AGENT_CONTEXT_PATH"):
                            isolated_env.pop(key, None)
                            if checkout is not None:
                                isolated_env[key] = str(checkout)
                        for entrypoint in entrypoints:
                            result = subprocess.run(
                                [sys.executable, str(directory / name / "scripts" / entrypoint), "--help"],
                                cwd=root, env=isolated_env, capture_output=True, text=True, timeout=15,
                            )
                            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_drifted_copy_is_an_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for copy, source in check_script_references.SKILL_SCRIPT_COPIES.items():
                for path, text in ((source, "same\n"), (copy, "same\n")):
                    (root / path).parent.mkdir(parents=True, exist_ok=True)
                    (root / path).write_text(text, encoding="utf-8")
            drifted = sorted(check_script_references.SKILL_SCRIPT_COPIES)[0]
            (root / drifted).write_text("changed\n", encoding="utf-8")
            errors = check_script_references.copies(root)["errors"]
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith(f"{drifted} differs from"))


if __name__ == "__main__":
    unittest.main()
