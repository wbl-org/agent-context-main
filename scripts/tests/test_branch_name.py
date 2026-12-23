from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "branch_name.py"
sys.path.insert(0, str(ROOT / "scripts"))

import branch_name


def run_cli(*arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


class BuildTests(unittest.TestCase):
    def test_preference_example(self):
        self.assertEqual(
            branch_name.build("PROJ-456", "Add export button to the report page"),
            "PROJ-456-Add-export-button-to-the-report-page",
        )

    def test_spaces_become_hyphens_and_hyphen_runs_collapse(self):
        self.assertEqual(branch_name.build("PROJ-12", "Fix - the  grid --- export"), "PROJ-12-Fix-the-grid-export")
        self.assertEqual(branch_name.build(" PROJ-12 ", "- Leading dash "), "PROJ-12-Leading-dash")

    def test_other_characters_are_kept_so_validation_can_reject_them(self):
        name = branch_name.build("PROJ-12", "Fix: the user's grid")
        self.assertEqual(name, "PROJ-12-Fix:-the-user's-grid")
        self.assertEqual(branch_name.validate(name), ["contains forbidden characters: ' :"])


class ValidateTests(unittest.TestCase):
    def test_valid_names(self):
        for name in ("PROJ-456-Add-export", "PROJ-789-Réviser-le-rapport", "AB1-7-Fix/sub-part", "MY_PROJ-1-Fix"):
            with self.subTest(name=name):
                self.assertEqual(branch_name.validate(name), [])

    def test_each_forbidden_character_is_rejected(self):
        for character in "~¨`',^:?*[\\]$;&":
            with self.subTest(character=character):
                errors = branch_name.validate(f"PROJ-1-Fix{character}grid")
                self.assertIn(f"contains forbidden characters: {character}", errors)

    def test_hyphen_runs_and_missing_key_are_rejected(self):
        self.assertIn("contains a run of hyphens", branch_name.validate("PROJ-1-Fix--grid"))
        for name in ("feature/grid", "proj-1-grid", "PROJ-1", "PROJ-1-", "agent/PROJ-1-grid"):
            with self.subTest(name=name):
                self.assertIn(
                    "does not start with '<JIRA-KEY>-' followed by the task name",
                    branch_name.validate(name),
                )

    def test_git_ref_rules(self):
        for name, error in (
            ("PROJ-1-a..b", "contains '..'"),
            ("PROJ-1-a@{b", "contains '@{'"),
            ("PROJ-1-a/.hidden", "has a component starting with '.': '.hidden'"),
            ("PROJ-1-a.lock", "has a component ending with '.lock': 'PROJ-1-a.lock'"),
            ("PROJ-1-a//b", "has an empty path component"),
            ("PROJ-1-a/", "has an empty path component"),
            ("PROJ-1-a.", "ends with '.'"),
            ("PROJ-1-a\tb", "contains a control character"),
            ("PROJ-1-a b", "contains a space"),
        ):
            with self.subTest(name=name):
                self.assertIn(error, branch_name.validate(name))

    def test_each_windows_ref_character_is_rejected(self):
        for character in '"<>|':
            with self.subTest(character=character):
                errors = branch_name.validate(f"PROJ-1-Fix{character}grid")
                self.assertIn(f"contains characters Windows cannot store in a ref: {character}", errors)

    def test_name_must_match_the_jira_issue(self):
        self.assertEqual(branch_name.validate("PROJ-1-Fix-grid", "PROJ-1", "Fix grid"), [])
        self.assertIn("does not start with the Jira key 'PROJ-2'", branch_name.validate("PROJ-1-Fix-grid", "PROJ-2"))
        self.assertIn(
            "differs from the name built from the Jira issue: 'PROJ-1-Fix-the-grid'",
            branch_name.validate("PROJ-1-Fix-grid", "PROJ-1", "Fix the grid"),
        )
        self.assertIn("the Jira key 'proj-1' is not an uppercase issue key", branch_name.validate("PROJ-1-Fix", "proj-1"))


class CommandLineTests(unittest.TestCase):
    def test_build_and_validate(self):
        completed = run_cli("build", "--key", "PROJ-456", "--summary", "Add  export button")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["branch"], "PROJ-456-Add-export-button")
        completed = run_cli("validate", "PROJ-456-Add-export-button", "--key", "PROJ-456", "--summary", "Add export button")
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_invalid_build_exits_one(self):
        completed = run_cli("build", "--key", "PROJ-456", "--summary", "Fix: grid")
        self.assertEqual(completed.returncode, 1)
        self.assertFalse(json.loads(completed.stdout)["valid"])

    def test_quoted_summary_build_exits_one(self):
        completed = run_cli("build", "--key", "PROJ-456", "--summary", 'Fix the "Net Total - Tax" column')
        self.assertEqual(completed.returncode, 1)
        result = json.loads(completed.stdout)
        self.assertEqual(result["branch"], 'PROJ-456-Fix-the-"Net-Total-Tax"-column')
        self.assertEqual(result["errors"], ['contains characters Windows cannot store in a ref: "'])

    def test_summary_requires_key(self):
        self.assertEqual(run_cli("validate", "PROJ-1-Fix", "--summary", "Fix").returncode, 2)


if __name__ == "__main__":
    unittest.main()
