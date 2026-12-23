from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "pr_title.py"
sys.path.insert(0, str(ROOT / "scripts"))

import pr_title


def run_cli(*arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


class BuildTests(unittest.TestCase):
    def test_key_then_space_then_description(self):
        self.assertEqual(pr_title.build("PROJ-3210", " Add export button "), "PROJ-3210 Add export button")

    def test_key_already_in_the_description_is_not_repeated(self):
        for description in ("PROJ-3210: Export button", "PROJ-3210 Export button", "PROJ-3210 - Export button"):
            with self.subTest(description=description):
                self.assertEqual(pr_title.build("PROJ-3210", description), "PROJ-3210 Export button")

    def test_a_longer_key_is_not_mistaken_for_the_key(self):
        self.assertEqual(pr_title.build("PROJ-32", "PROJ-3210 fix"), "PROJ-32 PROJ-3210 fix")

    def test_key_from_branch(self):
        for branch, key in (
            ("PROJ-3210_addSampleFeature", "PROJ-3210"),
            ("PROJ-4321-Sample-change", "PROJ-4321"),
            ("refs/heads/PROJ-4", "PROJ-4"),
            ("fix/update-build-toolchain", None),
            ("ci/cache-build-output", None),
        ):
            with self.subTest(branch=branch):
                self.assertEqual(pr_title.key_from_branch(branch), key)


class ValidateTests(unittest.TestCase):
    def test_accepted_titles(self):
        for title in ("PROJ-3210 Add export button", "PROJ-3210: Add export button", "MY_PROJ-1 Fix"):
            with self.subTest(title=title):
                self.assertEqual(pr_title.validate(title), [])

    def test_titles_without_a_leading_key_are_rejected(self):
        for title in (
            "fix(parser): accept empty input",
            "Ab 1234 sample title",
            "Docs: clarify the setup steps",
            "proj-3210 lowercase key",
            "PROJ-3210",
            "PROJ-3210:",
            "PROJ-3210-Export-button",
            "[PROJ-3210] Export button",
        ):
            with self.subTest(title=title):
                self.assertIn(
                    "does not start with '<JIRA-KEY> ' or '<JIRA-KEY>: ' followed by a description",
                    pr_title.validate(title),
                )

    def test_placeholder_keys_are_rejected(self):
        for title in ("PROJ-0000 Faster updates", "PROJ-0123 Fix"):
            with self.subTest(title=title):
                self.assertTrue(any("placeholder" in error for error in pr_title.validate(title)))

    def test_title_must_start_with_the_expected_key(self):
        self.assertEqual(pr_title.validate("PROJ-3210 Fix", "PROJ-3210"), [])
        self.assertIn("starts with 'PROJ-3210', not the Jira key 'PROJ-3211'", pr_title.validate("PROJ-3210 Fix", "PROJ-3211"))
        self.assertTrue(any("not an uppercase issue key" in error for error in pr_title.validate("PROJ-0000 Fix", "PROJ-0000")))


class CommandLineTests(unittest.TestCase):
    def test_build_from_key_and_branch(self):
        completed = run_cli("build", "--key", "PROJ-3210", "--description", "Add export button")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["title"], "PROJ-3210 Add export button")
        completed = run_cli("build", "--branch", "PROJ-3210_exportButton", "--description", "Add export button")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["title"], "PROJ-3210 Add export button")

    def test_invalid_titles_and_branches_exit_one(self):
        self.assertEqual(run_cli("validate", "fix: grid", "--key", "PROJ-1").returncode, 1)
        self.assertEqual(run_cli("validate", "PROJ-3210 Fix", "--branch", "PROJ-3211_fix").returncode, 1)
        completed = run_cli("build", "--branch", "fix/grid", "--description", "Fix grid")
        self.assertEqual(completed.returncode, 1)
        self.assertFalse(json.loads(completed.stdout)["valid"])

    def test_invalid_arguments_exit_two(self):
        self.assertEqual(run_cli("build", "--description", "Fix").returncode, 2)
        self.assertEqual(run_cli("validate", "UTF-8 support").returncode, 2)
        self.assertEqual(run_cli("validate", "PROJ-1 Fix", "--key", "PROJ-1", "--branch", "PROJ-1_x").returncode, 2)


if __name__ == "__main__":
    unittest.main()
