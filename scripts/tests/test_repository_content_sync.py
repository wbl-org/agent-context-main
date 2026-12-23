from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from scripts.tests.support import load_module


ROOT = Path(__file__).resolve().parents[2]


repository_sync = load_module(
    "sync_repository_content",
    ROOT / "scripts" / "sync_repository_content.py",
)


class RepositoryContentRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = repository_sync.resolve_profile_rules(ROOT, "repository-content")

    def test_repository_content_profile_has_exact_requested_rules(self):
        self.assertEqual(
            [(rule.include, rule.pattern) for rule in self.rules],
            [
                (False, "logs/Development/**"),
                (False, "logs/PR_Reviewer/**"),
                (False, "docs/audits/**"),
                (True, "**/README"),
                (True, "**/README.*"),
                (False, ".cache/**"),
            ],
        )

    def test_normal_file_is_included(self):
        self.assertTrue(repository_sync.path_is_included("docs/guide.md", self.rules))

    def test_non_readme_files_in_every_excluded_tree_are_excluded(self):
        paths = [
            "logs/Development/run.json",
            "logs/PR_Reviewer/review.json",
            "docs/audits/audit.md",
            "docs/audits/deck.pptx",
            ".cache/recovery-checkpoints/checkpoint.json",
        ]
        for path in paths:
            with self.subTest(path=path):
                self.assertFalse(repository_sync.path_is_included(path, self.rules))

    def test_readme_directly_in_excluded_tree_is_included(self):
        for path in (
            "logs/Development/README",
            "logs/Development/README.md",
            "logs/Development/README.project.md",
        ):
            with self.subTest(path=path):
                self.assertTrue(
                    repository_sync.path_is_included(
                        path,
                        self.rules,
                    )
                )

    def test_readme_nested_in_excluded_tree_is_included(self):
        self.assertTrue(
            repository_sync.path_is_included(
                "logs/Development/project/deep/README.md",
                self.rules,
            )
        )

    def test_non_readme_neighbor_of_nested_readme_is_excluded(self):
        self.assertFalse(
            repository_sync.path_is_included(
                "logs/Development/project/deep/run.json",
                self.rules,
            )
        )

    def test_audits_readme_is_included_but_deck_is_excluded(self):
        self.assertTrue(
            repository_sync.path_is_included(
                "docs/audits/README.md",
                self.rules,
            )
        )
        self.assertFalse(
            repository_sync.path_is_included(
                "docs/audits/deck.pptx",
                self.rules,
            )
        )

    def test_cache_tree_is_excluded_without_readme_exceptions(self):
        for path in (
            ".cache/example/data.json",
            ".cache/example/README",
            ".cache/example/deep/README.md",
            ".cache/recovery-checkpoints/README.project.md",
        ):
            with self.subTest(path=path):
                self.assertFalse(repository_sync.path_is_included(path, self.rules))

    def test_development_repository_has_no_special_exception(self):
        self.assertFalse(
            any("WBLD4A__agent-context" in rule.pattern for rule in self.rules)
        )
        self.assertFalse(
            repository_sync.path_is_included(
                "logs/Development/WBLD4A__agent-context/branches/main/run.json",
                self.rules,
            )
        )
        self.assertTrue(
            repository_sync.path_is_included(
                "logs/Development/WBLD4A__agent-context/README.md",
                self.rules,
            )
        )

    def test_existing_company_internal_profile_remains_compatible(self):
        rules = repository_sync.resolve_profile_rules(ROOT, "company-internal")
        self.assertTrue(
            repository_sync.path_is_included(".agents/skills/README.md", rules)
        )
        protected_paths = (
            ".agents/skills/example/SKILL.md",
            ".agents/repository/example/context.md",
            ".agents/skill-sync-lock.json",
            "logs/PR_Reviewer/review.md",
            ".cache/recovery-checkpoints/checkpoint.json",
            ".cache/codex-projections-example/state.json",
            ".cache/derived-state-example/state.json",
            ".cache/example/data.json",
            ".cache/example/README.md",
        )
        for path in protected_paths:
            with self.subTest(path=path):
                self.assertFalse(repository_sync.path_is_included(path, rules))

    def test_exclusions_hold_whatever_the_case_of_the_path(self):
        company = repository_sync.resolve_profile_rules(ROOT, "company-internal")
        for path in (
            "Logs/Development/x.md",
            "LOGS/PR_REVIEWER/review.json",
            "Docs/Audits/audit.md",
            ".CACHE/example/data.json",
            "docs/audits/Deck.PPTX",
        ):
            with self.subTest(path=path):
                self.assertFalse(repository_sync.path_is_included(path, self.rules))
        for path in (".Agents/memories/x", ".AGENTS/Skills/example/SKILL.md", "Benchmarks/run.json"):
            with self.subTest(path=path):
                self.assertFalse(repository_sync.path_is_included(path, company))

    def test_readme_exceptions_hold_whatever_the_case_of_the_path(self):
        for path in ("docs/audits/Readme.md", "Docs/Audits/README", "docs/audits/ReadMe.txt"):
            with self.subTest(path=path):
                self.assertTrue(repository_sync.path_is_included(path, self.rules))

    def test_rule_patterns_are_matched_case_folded(self):
        rules = (repository_sync.SyncRule(pattern="Docs/*.PDF", include=False),)
        self.assertFalse(repository_sync.path_is_included("docs/report.pdf", rules))
        self.assertFalse(repository_sync.path_is_included("DOCS/Report.PDF", rules))
        self.assertTrue(repository_sync.path_is_included("docs/report.md", rules))

    def test_select_paths_refuses_paths_that_differ_only_by_case(self):
        with self.assertRaisesRegex(repository_sync.SyncError, "differ only by case"):
            repository_sync.select_paths(["docs/File.md", "docs/file.md"], self.rules)

    def test_select_paths_keeps_distinct_names_and_repeated_paths(self):
        included, excluded = repository_sync.select_paths(
            ["docs/a.md", "docs/a.md", "docs/b.md", "Logs/Development/x.md"], self.rules
        )
        self.assertEqual(("docs/a.md", "docs/b.md"), included)
        self.assertEqual(("Logs/Development/x.md",), excluded)


class RepositoryContentCloneTests(unittest.TestCase):
    def create_repository(self, root: Path) -> Path:
        repository = root / "source"
        files = {
            ".agents/company-internal-paths.txt": (
                ROOT / ".agents" / "company-internal-paths.txt"
            ).read_text(encoding="utf-8"),
            ".agents/repository-content-sync-paths.txt": (
                ROOT / ".agents" / "repository-content-sync-paths.txt"
            ).read_text(encoding="utf-8"),
            ".agents/repository/example/context.md": "internal repository context\n",
            ".agents/skill-sync-lock.json": "{}\n",
            ".agents/skills/README.md": "skills index\n",
            ".agents/skills/private/SKILL.md": "private skill\n",
            ".cache/codex-projections-example/state.json": "{}\n",
            ".cache/derived-state-example/state.json": "{}\n",
            ".cache/example/data.json": "{}\n",
            ".cache/example/README.md": "cache documentation\n",
            ".cache/recovery-checkpoints/checkpoint.json": "{}\n",
            "README.md": "root\n",
            "docs/audits/audit.md": "audit\n",
            "docs/guide.md": "guide\n",
            "docs/audits/README.md": "presentation index\n",
            "docs/audits/deck.pptx": "deck\n",
            "logs/Development/README.md": "development index\n",
            "logs/Development/project/deep/README.md": "project index\n",
            "logs/Development/project/deep/run.json": "{}\n",
            "logs/PR_Reviewer/review.json": "{}\n",
        }
        for relative_path, content in files.items():
            path = repository / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        subprocess.run(
            ["git", "init", "--quiet", "--initial-branch", "main", str(repository)],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(repository), "add", "--all"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(repository),
                "-c",
                "user.name=Sync Test",
                "-c",
                "user.email=sync-test@example.invalid",
                "commit",
                "--quiet",
                "-m",
                "test fixture",
            ],
            check=True,
            capture_output=True,
        )
        return repository

    def assert_no_helper_artifacts(self, root: Path, destination: Path) -> None:
        self.assertFalse((destination / ".git").exists())
        self.assertFalse((destination / "source").exists())
        self.assertFalse((destination / "repository-content").exists())
        self.assertFalse((destination / "company-internal").exists())
        self.assertEqual(
            list(root.glob(f".{destination.name}.repository-sync-*")),
            [],
        )

    def test_clone_copies_selected_files_without_git_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = self.create_repository(root)
            destination = root / "clone"

            result = repository_sync.clone_repository_content(repository, destination)

            self.assertEqual(result.tracked_file_count, 20)
            self.assertEqual(result.included_file_count, 11)
            self.assertEqual(result.excluded_file_count, 9)
            self.assertTrue((destination / "README.md").is_file())
            self.assertTrue((destination / "docs" / "guide.md").is_file())
            self.assertTrue(
                (destination / "logs" / "Development" / "README.md").is_file()
            )
            self.assertTrue(
                (
                    destination
                    / "logs"
                    / "Development"
                    / "project"
                    / "deep"
                    / "README.md"
                ).is_file()
            )
            self.assertTrue(
                (destination / "docs" / "audits" / "README.md").is_file()
            )
            self.assertFalse(
                (
                    destination
                    / "logs"
                    / "Development"
                    / "project"
                    / "deep"
                    / "run.json"
                ).exists()
            )
            self.assertFalse(
                (destination / "docs" / "audits" / "deck.pptx").exists()
            )
            self.assertFalse((destination / ".cache").exists())
            self.assertFalse((destination / ".git").exists())

    def test_bootstrap_applies_each_profile_to_an_existing_empty_destination(self):
        expected_paths = {
            "repository-content": {
                "present": (
                    ".agents/skills/private/SKILL.md",
                    "logs/Development/project/deep/README.md",
                ),
                "absent": (
                    ".cache/example/data.json",
                    ".cache/example/README.md",
                    "docs/audits/deck.pptx",
                ),
            },
            "company-internal": {
                "present": (
                    ".agents/skills/README.md",
                    "docs/guide.md",
                ),
                "absent": (
                    ".cache/example/data.json",
                    ".cache/example/README.md",
                    ".agents/repository/example/context.md",
                    ".agents/skills/private/SKILL.md",
                    "logs/Development/README.md",
                ),
            },
        }

        for profile, paths in expected_paths.items():
            with (
                self.subTest(profile=profile),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                repository = self.create_repository(root)
                destination = root / "clone"
                destination.mkdir()
                bootstrap = getattr(
                    repository_sync,
                    "bootstrap_repository_content",
                    None,
                )

                self.assertIsNotNone(bootstrap)
                result = bootstrap(
                    repository,
                    destination,
                    profile=profile,
                    ref="main",
                )

                self.assertEqual(result.profile, profile)
                for relative_path in paths["present"]:
                    self.assertTrue((destination / relative_path).is_file())
                for relative_path in paths["absent"]:
                    self.assertFalse((destination / relative_path).exists())
                self.assert_no_helper_artifacts(root, destination)

    def test_bootstrap_supports_a_missing_destination(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = self.create_repository(root)
            destination = root / "clone"
            bootstrap = getattr(
                repository_sync,
                "bootstrap_repository_content",
                None,
            )

            self.assertIsNotNone(bootstrap)
            bootstrap(repository, destination, ref="main")

            self.assertTrue((destination / "README.md").is_file())
            self.assert_no_helper_artifacts(root, destination)

    def test_bootstrap_rejects_a_non_empty_destination_without_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = self.create_repository(root)
            destination = root / "clone"
            destination.mkdir()
            sentinel = destination / "sentinel.txt"
            sentinel.write_text("keep\n", encoding="utf-8")
            bootstrap = getattr(
                repository_sync,
                "bootstrap_repository_content",
                None,
            )

            self.assertIsNotNone(bootstrap)
            with self.assertRaisesRegex(repository_sync.SyncError, "not empty"):
                bootstrap(repository, destination, ref="main")

            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep\n")
            self.assert_no_helper_artifacts(root, destination)

    def test_bootstrap_failure_restores_empty_destination_and_removes_helpers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = self.create_repository(root)
            destination = root / "clone"
            destination.mkdir()
            bootstrap = getattr(
                repository_sync,
                "bootstrap_repository_content",
                None,
            )

            self.assertIsNotNone(bootstrap)
            with mock.patch.object(
                repository_sync,
                "_copy_tracked_entry",
                side_effect=OSError("simulated bootstrap copy failure"),
            ):
                with self.assertRaisesRegex(
                    OSError,
                    "simulated bootstrap copy failure",
                ):
                    bootstrap(repository, destination, ref="main")

            self.assertTrue(destination.is_dir())
            self.assertEqual(list(destination.iterdir()), [])
            self.assert_no_helper_artifacts(root, destination)

    def test_bootstrap_preserves_content_created_before_publication(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = self.create_repository(root)
            destination = root / "clone"
            destination.mkdir()
            original_copy = repository_sync._copy_tracked_entry
            bootstrap = getattr(
                repository_sync,
                "bootstrap_repository_content",
                None,
            )

            self.assertIsNotNone(bootstrap)

            def copy_after_destination_changes(source: Path, target: Path) -> None:
                (destination / "concurrent.txt").write_text(
                    "keep\n",
                    encoding="utf-8",
                )
                original_copy(source, target)

            with mock.patch.object(
                repository_sync,
                "_copy_tracked_entry",
                side_effect=copy_after_destination_changes,
            ):
                with self.assertRaisesRegex(repository_sync.SyncError, "not empty"):
                    bootstrap(repository, destination, ref="main")

            self.assertEqual(
                (destination / "concurrent.txt").read_text(encoding="utf-8"),
                "keep\n",
            )
            self.assertEqual(
                list(destination.iterdir()),
                [destination / "concurrent.txt"],
            )
            self.assert_no_helper_artifacts(root, destination)

    def test_cli_bootstraps_from_an_empty_working_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = self.create_repository(root)
            destination = root / "clone"
            destination.mkdir()

            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "sync_repository_content.py"),
                    ".",
                    "--profile",
                    "repository-content",
                    "--repository",
                    str(repository),
                    "--ref",
                    "main",
                ],
                cwd=destination,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["profile"], "repository-content")
            self.assertEqual(payload["ref"], "main")
            self.assertEqual(payload["repository"], str(repository))
            self.assertEqual(payload["status"], "synchronized")
            self.assertTrue((destination / "README.md").is_file())
            self.assert_no_helper_artifacts(root, destination)

    def test_existing_destination_is_rejected_without_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = self.create_repository(root)
            destination = root / "clone"
            destination.mkdir()
            sentinel = destination / "sentinel.txt"
            sentinel.write_text("keep\n", encoding="utf-8")

            with self.assertRaisesRegex(
                repository_sync.SyncError,
                "already exists",
            ):
                repository_sync.clone_repository_content(repository, destination)

            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep\n")

    def test_copy_failure_removes_staging_and_leaves_destination_absent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = self.create_repository(root)
            destination = root / "clone"

            with mock.patch.object(
                repository_sync,
                "_copy_tracked_entry",
                side_effect=OSError("simulated copy failure"),
            ):
                with self.assertRaisesRegex(OSError, "simulated copy failure"):
                    repository_sync.clone_repository_content(repository, destination)

            self.assertFalse(destination.exists())
            self.assertEqual(
                list(root.glob(".clone.repository-sync-staging-*")),
                [],
            )

    def test_destination_inside_repository_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = self.create_repository(root)

            with self.assertRaisesRegex(
                repository_sync.SyncError,
                "must not overlap",
            ):
                repository_sync.clone_repository_content(
                    repository,
                    repository / "clone",
                )

            self.assertFalse((repository / "clone").exists())


if __name__ == "__main__":
    unittest.main()
