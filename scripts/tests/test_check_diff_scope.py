from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import check_diff_scope as scope
from scripts.tests.support import git


def run(*arguments: str) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        try:
            code = scope.main(list(arguments))
        except SystemExit as exit_:
            code = exit_.code
    return code, stdout.getvalue(), stderr.getvalue()


class DiffScopeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        git(self.root, "init", "--quiet")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
            git(self.root, "config", key, value)
        self.write("src/app.py", b"first = 1\nsecond = 2\n")
        self.write("docs/readme.md", b"# Title\n\nText.\n")
        self.write("run.sh", b"echo run\n")
        self.write("logo.bin", b"\x00\x01\x02")
        self.base = self.commit("base")

    def write(self, path: str, content: bytes) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    def commit(self, message: str) -> str:
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "-m", message)
        return git(self.root, "rev-parse", "HEAD")

    def check(self, *allow: str, base: str | None = None, head: str | None = None) -> dict:
        return scope.check_scope(self.root, list(allow), base, head)

    def test_clean_checkout_is_valid(self):
        report = self.check("src/*")
        self.assertTrue(report["valid"])
        self.assertEqual(0, report["changedPaths"])
        self.assertEqual({"base": "HEAD", "head": "working-tree"}, report["compared"])

    def test_allowed_changes_and_untracked_files_are_valid(self):
        self.write("src/app.py", b"first = 1\nsecond = 3\n")
        self.write("src/new.py", b"third = 3\n")
        self.write("logo.bin", b"\x00\x09\x02")
        report = self.check("src/*", "logo.bin")
        self.assertTrue(report["valid"])
        self.assertEqual((3, 1), (report["changedPaths"], report["untrackedPaths"]))
        self.assertEqual([], report["whitespaceOnly"])

    def test_path_outside_the_allowed_patterns_is_reported(self):
        self.write("docs/readme.md", b"# Title\n\nOther text.\n")
        self.write("notes.txt", b"draft\n")
        report = self.check("src/*")
        self.assertFalse(report["valid"])
        self.assertEqual(["docs/readme.md", "notes.txt"], report["outOfScope"])

    def test_temporary_files_are_leftovers_even_inside_the_scope(self):
        self.write("src/app.py.orig", b"first = 1\n")
        self.write("src/app.py~", b"first = 1\n")
        self.write("src/__pycache__/app.cpython-312.pyc", b"\x00")
        self.write("src/.coverage", b"data")
        report = self.check("src/*")
        self.assertFalse(report["valid"])
        self.assertEqual([], report["outOfScope"])
        self.assertEqual(
            ["src/.coverage", "src/__pycache__/app.cpython-312.pyc", "src/app.py.orig", "src/app.py~"], report["leftovers"]
        )

    def test_whitespace_and_line_ending_churn_are_reported_separately(self):
        self.write("src/app.py", b"first = 1   \n\nsecond =  2\n")
        self.write("docs/readme.md", b"# Title\r\n\r\nText.\r\n")
        report = self.check("*")
        self.assertFalse(report["valid"])
        self.assertEqual(["src/app.py"], report["whitespaceOnly"])
        self.assertEqual(["docs/readme.md"], report["lineEndingOnly"])

    def test_real_change_with_whitespace_is_not_churn(self):
        self.write("src/app.py", b"first = 1   \nsecond = 5\n")
        report = self.check("*")
        self.assertTrue(report["valid"])

    def test_committed_range_reports_a_mode_only_change_and_ignores_untracked_files(self):
        git(self.root, "update-index", "--chmod=+x", "run.sh")
        git(self.root, "commit", "--quiet", "-m", "mode")
        head = git(self.root, "rev-parse", "HEAD")
        self.write("scratch.tmp", b"notes\n")
        report = self.check("run.sh", base=self.base, head=head)
        self.assertEqual({"base": self.base, "head": head}, report["compared"])
        self.assertEqual((1, 0), (report["changedPaths"], report["untrackedPaths"]))
        self.assertEqual(["run.sh"], report["modeOnly"])
        self.assertEqual([], report["leftovers"])
        self.assertFalse(report["valid"])

    def test_added_and_deleted_files_are_not_mode_changes(self):
        (self.root / "run.sh").unlink()
        self.write("tool.sh", b"echo tool\n")
        git(self.root, "add", "--all")
        git(self.root, "update-index", "--chmod=+x", "tool.sh")
        head = self.commit("replace")
        report = self.check("*", base=self.base, head=head)
        self.assertTrue(report["valid"])
        self.assertEqual(2, report["changedPaths"])

    def test_a_dash_prefixed_revision_is_a_revision_error_and_writes_nothing(self):
        for name, arguments in (("base.txt", ("--base=--output=base.txt",)), ("head.txt", ("--base", "HEAD", "--head=--output=head.txt"))):
            with self.subTest(arguments):
                code, output, error = run("--repository", str(self.root), "--allow", "*", *arguments)
                self.assertEqual((2, ""), (code, output), error)
                self.assertFalse((self.root / name).exists())

    def test_cli_exit_codes(self):
        code, output, _ = run("--repository", str(self.root), "--allow", "src/*")
        self.assertEqual(0, code)
        self.assertTrue(json.loads(output)["valid"])
        self.write("docs/readme.md", b"changed\n")
        code, output, _ = run("--repository", str(self.root), "--allow", "src/*")
        self.assertEqual(1, code)
        self.assertEqual(["docs/readme.md"], json.loads(output)["outOfScope"])
        code, output, error = run("--repository", str(self.root), "--allow", "*", "--base", "missing-revision")
        self.assertEqual((2, ""), (code, output))
        self.assertIn("check_diff_scope: git diff", error)
        with tempfile.TemporaryDirectory() as outside:
            self.assertEqual(2, run("--repository", outside, "--allow", "*")[0])
        self.assertEqual(2, run("--repository", str(self.root), "--allow", "*", "--head", "HEAD")[0])
        self.assertEqual(2, run("--repository", str(self.root))[0])


if __name__ == "__main__":
    unittest.main()
