from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import eslint_changed_files
from eslint_changed_files import DEFAULT_EXTENSIONS, changed_files, legacy_mode, lint, main, rebase_ignore

FAKE_ESLINT = r"""
const fs = require("fs");
const path = require("path");
const args = process.argv.slice(2);
if (args.includes("--version")) { console.log(process.env.FAKE_ESLINT_VERSION || "v9.0.0-fake"); process.exit(0); }
const ignorePath = args.indexOf("--ignore-path");
const ignore = ignorePath >= 0 ? fs.readFileSync(args[ignorePath + 1], "utf8") : null;
fs.appendFileSync(process.env.FAKE_ESLINT_LOG, JSON.stringify({cwd: process.cwd(), args, ignore}) + "\n");
const files = args.slice(args.indexOf("--") + 1);
let failed = false;
const results = files.map((file) => {
  const filePath = path.resolve(file);
  const text = fs.readFileSync(filePath, "utf8");
  if (text.includes("CRASH")) { console.error("Oops! Something went wrong!"); process.exit(2); }
  const messages = [];
  if (text.includes("IGNORED")) messages.push({ruleId: null, severity: 1, message: "File ignored because of a matching ignore pattern."});
  text.split("\n").forEach((content, index) => { if (content.includes("ERROR")) { failed = true; messages.push({ruleId: "no-undef", severity: 2, message: "'x' is not defined.", line: index + 1, column: 1}); } });
  text.split("\n").forEach((content, index) => {
    if (content.includes("FORMAT")) { failed = true; messages.push({ruleId: "prettier/prettier", severity: 2, message: "Replace quotes.", line: index + 1, column: 1}); }
    if (content.includes("IMPORTS")) { failed = true; messages.push({ruleId: "import/order", severity: 2, message: "Wrong import order.", line: index + 1, column: 1}); }
  });
  if (text.includes("WARN")) messages.push({ruleId: "no-unused-vars", severity: 1, message: "'y' is unused.", line: 2, column: 3});
  return {filePath, messages};
});
console.log(JSON.stringify(results));
process.exit(failed ? 1 : 0);
"""

NODE = shutil.which("node")


def git(root: Path, *arguments: str) -> str:
    environment = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    return subprocess.run(["git", "-C", str(root), *arguments], check=True, capture_output=True, text=True, env=environment).stdout


class Repository:
    def __init__(self, root: Path):
        self.root = root
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "core.autocrlf", "false")
        self.write(".gitignore", "node_modules/\n")

    def write(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> None:
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", message)

    def install_eslint(self, directory: str = ".") -> None:
        self.write(f"{directory}/node_modules/eslint/bin/eslint.js", FAKE_ESLINT)


def run(arguments: list[str]) -> tuple[int, dict | None, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = main(arguments)
    return code, json.loads(stdout.getvalue()) if stdout.getvalue() else None, stderr.getvalue()


class ChangedFilesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.repo = Repository(Path(self.directory.name))
        for name in ("a.ts", "b.ts", "unchanged.ts"):
            self.repo.write(name, "ok\n")
        self.repo.commit("base")
        git(self.repo.root, "checkout", "-q", "-b", "task")
        self.repo.write("a.ts", "changed\n")
        (self.repo.root / "b.ts").unlink()
        self.repo.commit("task")
        self.repo.write("staged.ts", "new\n")
        git(self.repo.root, "add", "staged.ts")
        self.repo.write("untracked.ts", "new\n")
        self.repo.write("node_modules/dep/index.js", "ignored by git\n")

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_lists_committed_staged_and_untracked_changes_without_deleted_files(self) -> None:
        paths, merge_base, head = changed_files(self.repo.root, "main", committed_only=False)
        self.assertEqual(paths, ["a.ts", "staged.ts", "untracked.ts"])
        self.assertEqual(merge_base, git(self.repo.root, "rev-parse", "main").strip())
        self.assertEqual(head, git(self.repo.root, "rev-parse", "HEAD").strip())

    def test_committed_only_stops_at_head(self) -> None:
        paths, _, _ = changed_files(self.repo.root, "main", committed_only=True)
        self.assertEqual(paths, ["a.ts"])

    def test_changed_lines_ignore_the_diff_prefix_settings(self) -> None:
        merge_base = git(self.repo.root, "rev-parse", "main").strip()
        for setting in ("diff.noprefix", "diff.mnemonicPrefix"):
            with self.subTest(setting=setting):
                git(self.repo.root, "config", setting, "true")
                try:
                    self.assertEqual(eslint_changed_files.changed_lines(self.repo.root, merge_base, committed_only=False), {"a.ts": {1}, "staged.ts": {1}})
                finally:
                    git(self.repo.root, "config", "--unset", setting)

    def test_a_configured_hunk_context_hides_no_later_hunk(self) -> None:
        lines = [f"line{number};" for number in range(1, 21)]
        self.repo.write("c.ts", "\n".join([*lines, ""]))
        self.repo.commit("add c")
        base = git(self.repo.root, "rev-parse", "HEAD").strip()
        git(self.repo.root, "config", "diff.interHunkContext", "3")
        lines[1], lines[3], lines[15] = "a;", "b;", "c;"
        self.repo.write("c.ts", "\n".join([*lines, ""]))
        self.assertEqual(eslint_changed_files.changed_lines(self.repo.root, base, committed_only=False)["c.ts"], {2, 4, 16})

    def test_an_added_line_that_looks_like_a_file_header_hides_no_later_hunk(self) -> None:
        lines = [f"line{number};" for number in range(1, 9)]
        self.repo.write("c.ts", "\n".join([*lines, ""]))
        self.repo.commit("add c")
        base = git(self.repo.root, "rev-parse", "HEAD").strip()
        lines[0], lines[6] = "++ counter;", "changed7;"
        for first in ("++ counter;", "++ b/other.ts", "a\fb;", "a\r+++ b/other.ts"):
            with self.subTest(first=first):
                lines[0] = first
                self.repo.write("c.ts", "\n".join([*lines, ""]))
                self.assertEqual(eslint_changed_files.changed_lines(self.repo.root, base, committed_only=False)["c.ts"], {1, 7})
                self.assertNotIn("other.ts", eslint_changed_files.changed_lines(self.repo.root, base, committed_only=False))

    def test_unknown_base_is_a_usage_error(self) -> None:
        code, result, error = run(["--repository", str(self.repo.root), "--base", "no-such-branch"])
        self.assertEqual((code, result), (2, None))
        self.assertIn("merge-base", error)


class AvailabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.repo = Repository(Path(self.directory.name))
        self.repo.write("README.md", "base\n")
        self.repo.commit("base")

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_without_configuration_eslint_is_not_available(self) -> None:
        self.repo.write("src/a.ts", "ok\n")
        code, result, _ = run(["--repository", str(self.repo.root), "--base", "HEAD"])
        self.assertEqual((code, result["status"]), (0, "not-available"))
        self.assertEqual(result["skippedFiles"], [{"path": "src/a.ts", "reason": "no-config"}])

    def test_without_an_installed_eslint_it_is_not_available(self) -> None:
        self.repo.write("eslint.config.js", "export default [];\n")
        self.repo.write("src/a.ts", "ok\n")
        code, result, _ = run(["--repository", str(self.repo.root), "--base", "HEAD"])
        self.assertEqual((code, result["status"]), (0, "not-available"))
        self.assertIn({"path": "src/a.ts", "reason": "no-eslint"}, result["skippedFiles"])

    def test_files_without_a_lintable_extension_are_not_linted(self) -> None:
        self.repo.write("README.md", "changed\n")
        code, result, _ = run(["--repository", str(self.repo.root), "--base", "HEAD"])
        self.assertEqual((code, result["status"], result["changedFiles"]), (0, "no-files", 1))
        self.assertEqual(result["skippedFiles"], [{"path": "README.md", "reason": "extension"}])

    def test_package_json_eslint_config_counts_as_configuration(self) -> None:
        self.repo.write("package.json", json.dumps({"eslintConfig": {"root": True}}))
        self.repo.write("a.js", "ok\n")
        _, result, _ = run(["--repository", str(self.repo.root), "--base", "HEAD"])
        self.assertIn({"path": "a.js", "reason": "no-eslint"}, result["skippedFiles"])

    def test_without_node_eslint_is_not_available(self) -> None:
        self.repo.write("eslint.config.js", "export default [];\n")
        self.repo.install_eslint()
        self.repo.write("a.ts", "ok\n")
        original = eslint_changed_files.shutil.which
        eslint_changed_files.shutil.which = lambda name: None
        try:
            _, result, _ = run(["--repository", str(self.repo.root), "--base", "HEAD"])
        finally:
            eslint_changed_files.shutil.which = original
        self.assertEqual(result["status"], "not-available")
        self.assertIn({"path": "a.ts", "reason": "no-node"}, result["skippedFiles"])

    def test_a_path_leaving_the_repository_is_skipped(self) -> None:
        result = lint(self.repo.root, ["../x.ts", "a.md"], DEFAULT_EXTENSIONS, 10)
        self.assertEqual(result["status"], "no-files")
        self.assertEqual(result["skippedFiles"], [{"path": "../x.ts", "reason": "outside"}, {"path": "a.md", "reason": "extension"}])

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links are required")
    def test_a_link_leaving_the_repository_is_skipped_whichever_way_it_is_listed(self) -> None:
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        (Path(outside.name) / "x.ts").write_text("ok\n", encoding="utf-8")
        try:
            os.symlink(Path(outside.name) / "x.ts", self.repo.root / "link.ts")
        except OSError:
            self.skipTest("symbolic links are not allowed here")
        for arguments in (["--base", "HEAD"], ["--file", "link.ts"]):
            with self.subTest(arguments=arguments):
                code, result, _ = run(["--repository", str(self.repo.root), *arguments])
                self.assertEqual((code, result["status"]), (0, "no-files"))
                self.assertIn({"path": "link.ts", "reason": "outside"}, result["skippedFiles"])

    def test_base_and_files_are_exclusive_and_files_stay_inside_the_repository(self) -> None:
        self.assertEqual(run(["--repository", str(self.repo.root)])[0], 2)
        self.assertEqual(run(["--repository", str(self.repo.root), "--base", "HEAD", "--file", "a.ts"])[0], 2)
        code, _, error = run(["--repository", str(self.repo.root), "--file", "../outside.ts"])
        self.assertEqual(code, 2)
        self.assertIn("outside the repository", error)


class LegacyIgnoreTests(unittest.TestCase):
    def test_patterns_are_rebased_for_the_configuration_directory(self) -> None:
        lines = ["# comment", "", "node_modules", "dist/", "/app/build/", "app/*.gen.js", "!app/keep.js", "other/x", "**/tmp", "a*/out", "app/**/snap", "/app/"]
        self.assertEqual(rebase_ignore(lines, "app"), ["node_modules", "dist/", "/build/", "/*.gen.js", "!/keep.js", "**/tmp", "/out", "/**/snap", "/**"])
        self.assertEqual(rebase_ignore(["packages/*/build/", "packages/api/x", "packages/web"], "packages/web"), ["/build/", "/**"])
        self.assertEqual(rebase_ignore(["app/", "*.d/", "**/app/foo", "!**/src"], "packages/app"), ["app/", "/**", "*.d/", "**/app/foo", "/foo", "!**/src"])
        self.assertEqual(rebase_ignore(["dist/", "!app", "!**/app/keep.js"], "app"), ["dist/", "!app", "!**/app/keep.js", "!/keep.js"])
        self.assertEqual(rebase_ignore(["dist/", "!/app/", "!app/keep.js"], "app"), ["dist/", "!/keep.js"])

    def test_legacy_mode_follows_the_version_the_environment_and_flat_files(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "app").mkdir()
            self.assertTrue(legacy_mode("v8.57.0", root / "app", root))
            self.assertFalse(legacy_mode("v9.12.0", root / "app", root))
            self.assertFalse(legacy_mode(None, root / "app", root))
            original = os.environ.pop("ESLINT_USE_FLAT_CONFIG", None)
            try:
                os.environ["ESLINT_USE_FLAT_CONFIG"] = "false"
                self.assertTrue(legacy_mode("v9.12.0", root / "app", root))
                os.environ["ESLINT_USE_FLAT_CONFIG"] = "true"
                self.assertFalse(legacy_mode("v8.57.0", root / "app", root))
                (root / "eslint.config.mjs").write_text("export default [];\n", encoding="utf-8")
                os.environ["ESLINT_USE_FLAT_CONFIG"] = "false"
                self.assertTrue(legacy_mode("v8.57.0", root / "app", root))
            finally:
                os.environ.pop("ESLINT_USE_FLAT_CONFIG")
                if original is not None:
                    os.environ["ESLINT_USE_FLAT_CONFIG"] = original
            self.assertFalse(legacy_mode("v8.57.0", root / "app", root))


@unittest.skipUnless(NODE, "Node.js is required to run the fake ESLint")
class LintRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.repo = Repository(Path(self.directory.name))
        self.repo.write("eslint.config.js", "export default [];\n")
        self.repo.install_eslint()
        self.repo.write("src/untouched.ts", "ERROR\n")
        self.repo.commit("base")
        self.log = Path(self.directory.name) / "eslint.log"
        os.environ["FAKE_ESLINT_LOG"] = str(self.log)

    def tearDown(self) -> None:
        os.environ.pop("FAKE_ESLINT_LOG", None)
        os.environ.pop("FAKE_ESLINT_VERSION", None)
        self.directory.cleanup()

    def calls(self) -> list[dict]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def lint(self) -> tuple[int, dict]:
        code, result, _ = run(["--repository", str(self.repo.root), "--base", "HEAD"])
        return code, result

    def test_only_changed_files_are_linted_without_fix(self) -> None:
        self.repo.write("src/a.ts", "ok\n")
        self.repo.write("notes.md", "ERROR\n")
        code, result = self.lint()
        self.assertEqual((code, result["status"], result["lintedFiles"]), (0, "passed", ["src/a.ts"]))
        [call] = self.calls()
        self.assertEqual(call["args"], ["--format", "json", "--", "src/a.ts"])
        self.assertEqual(result["runs"][0]["eslint"], "v9.0.0-fake")

    def test_an_error_in_a_changed_file_fails(self) -> None:
        self.repo.write("src/a.ts", "ERROR\n")
        code, result = self.lint()
        self.assertEqual((code, result["status"], result["errorCount"]), (1, "failed", 1))
        self.assertEqual(result["errors"][0], {"path": "src/a.ts", "line": 1, "column": 1, "ruleId": "no-undef", "message": "'x' is not defined."})

    def test_an_error_on_a_line_the_task_did_not_change_is_pre_existing(self) -> None:
        self.repo.write("src/untouched.ts", "ERROR\nok\n")
        code, result = self.lint()
        self.assertEqual((code, result["status"], result["errorCount"], result["errors"]), (0, "passed", 0, []))
        self.assertEqual((result["preExistingErrorCount"], result["truncatedPreExistingErrors"], result["runs"][0]["preExistingErrorCount"]), (1, 0, 1))
        self.assertEqual(result["preExistingErrors"], [{"path": "src/untouched.ts", "line": 1, "column": 1, "ruleId": "no-undef", "message": "'x' is not defined."}])

    def test_an_error_on_a_line_the_task_adds_or_modifies_fails(self) -> None:
        self.repo.write("src/untouched.ts", "ERROR\nERROR here\n")
        code, result = self.lint()
        self.assertEqual((code, result["status"], result["errorCount"], result["preExistingErrorCount"]), (1, "failed", 1, 1))
        self.assertEqual([error["line"] for error in result["errors"]], [2])

    def test_formatting_errors_alone_are_reported_without_failing(self) -> None:
        self.repo.write("src/a.ts", "FORMAT\nIMPORTS\n")
        code, result = self.lint()
        self.assertEqual((code, result["status"], result["errorCount"], result["errors"]), (0, "formatting-only", 0, []))
        self.assertEqual((result["formattingErrorCount"], result["truncatedFormattingErrors"], result["runs"][0]["formattingErrorCount"]), (2, 0, 2))
        self.assertEqual([(error["line"], error["ruleId"]) for error in result["formattingErrors"]], [(1, "prettier/prettier"), (2, "import/order")])
        self.assertEqual(result["formattingRules"], list(eslint_changed_files.FORMATTING_RULES))
        code, result, _ = run(["--repository", str(self.repo.root), "--base", "HEAD", "--max-findings", "1"])
        self.assertEqual((code, len(result["formattingErrors"]), result["truncatedFormattingErrors"]), (0, 1, 1))

    def test_another_error_beside_a_formatting_error_still_fails(self) -> None:
        self.repo.write("src/a.ts", "FORMAT\nERROR\n")
        code, result = self.lint()
        self.assertEqual((code, result["status"], result["errorCount"], result["formattingErrorCount"]), (1, "failed", 1, 1))
        self.assertEqual([error["ruleId"] for error in result["errors"]], ["no-undef"])

    def test_a_formatting_error_on_an_unchanged_line_is_pre_existing(self) -> None:
        self.repo.write("src/old.ts", "FORMAT\n")
        self.repo.commit("formatting debt")
        self.repo.write("src/old.ts", "FORMAT\nok\n")
        code, result = self.lint()
        self.assertEqual((code, result["status"], result["formattingErrorCount"], result["preExistingErrorCount"]), (0, "passed", 0, 1))

    def test_with_files_a_formatting_error_is_still_only_reported(self) -> None:
        self.repo.write("src/a.ts", "FORMAT\n")
        code, result, _ = run(["--repository", str(self.repo.root), "--file", "src/a.ts"])
        self.assertEqual((code, result["status"], result["formattingErrorCount"]), (0, "formatting-only", 1))

    def test_committed_only_judges_the_lines_committed_since_the_merge_base(self) -> None:
        git(self.repo.root, "checkout", "-q", "-b", "task")
        self.repo.write("src/untouched.ts", "ERROR\nok\nERROR here\n")
        self.repo.commit("task")
        self.repo.write("src/other.ts", "ERROR\n")
        code, result, _ = run(["--repository", str(self.repo.root), "--base", "main", "--committed-only"])
        self.assertEqual((code, result["status"], result["lintedFiles"], result["preExistingErrorCount"]), (1, "failed", ["src/untouched.ts"], 1))
        self.assertEqual([error["line"] for error in result["errors"]], [3])

    def test_warnings_alone_pass_and_are_counted(self) -> None:
        self.repo.write("src/a.ts", "WARN\n")
        code, result = self.lint()
        self.assertEqual((code, result["status"], result["warningCount"], result["errorCount"]), (0, "passed", 1, 0))

    def test_files_eslint_ignores_are_skipped(self) -> None:
        self.repo.write("dist/a.js", "IGNORED\n")
        code, result = self.lint()
        self.assertEqual((code, result["status"], result["lintedFiles"]), (0, "no-files", []))
        self.assertIn({"path": "dist/a.js", "reason": "ignored"}, result["skippedFiles"])

    def test_an_eslint_crash_is_an_error(self) -> None:
        self.repo.write("src/a.ts", "CRASH\n")
        code, result = self.lint()
        self.assertEqual((code, result["status"]), (1, "error"))
        self.assertIn("Something went wrong", result["runs"][0]["error"])

    def test_each_configuration_directory_runs_from_itself(self) -> None:
        self.repo.write("app/.eslintrc.json", "{}\n")
        self.repo.install_eslint("app")
        self.repo.write("app/src/b.ts", "ok\n")
        self.repo.write("src/a.ts", "ok\n")
        self.repo.write("tools/c.ts", "ok\n")
        code, result = self.lint()
        self.assertEqual((code, result["lintedFiles"]), (0, ["app/src/b.ts", "src/a.ts", "tools/c.ts"]))
        calls = {Path(call["cwd"]).resolve(): call["args"][3:] for call in self.calls()}
        self.assertEqual(calls, {self.repo.root.resolve(): ["src/a.ts", "tools/c.ts"], (self.repo.root / "app").resolve(): ["src/b.ts"]})

    def test_a_legacy_run_gets_the_ancestor_eslintignore_rebased(self) -> None:
        (self.repo.root / "eslint.config.js").unlink()
        self.repo.write(".eslintignore", "app/dist/\nbuild/\nother/\n")
        self.repo.write("app/.eslintrc.json", "{}\n")
        self.repo.install_eslint("app")
        self.repo.write("app/src/a.ts", "ok\n")
        os.environ["FAKE_ESLINT_VERSION"] = "v8.57.0"
        code, result = self.lint()
        self.assertEqual((code, result["runs"][0]["ignorePath"]), (0, ".eslintignore"))
        [call] = self.calls()
        self.assertEqual(call["args"][0], "--ignore-path")
        self.assertEqual(call["args"][2:], ["--format", "json", "--", "src/a.ts"])
        self.assertEqual(call["ignore"], "/dist/\nbuild/\nother/\n")

    def test_flat_configuration_or_a_local_eslintignore_gets_no_ignore_path(self) -> None:
        self.repo.write(".eslintignore", "build/\n")
        self.repo.write("app/.eslintrc.json", "{}\n")
        self.repo.install_eslint("app")
        self.repo.write("app/src/a.ts", "ok\n")
        os.environ["FAKE_ESLINT_VERSION"] = "v8.57.0"
        self.lint()
        (self.repo.root / "eslint.config.js").unlink()
        self.repo.write("app/.eslintignore", "dist/\n")
        self.lint()
        self.assertEqual([call["ignore"] for call in self.calls()], [None, None])
        self.assertNotIn("--ignore-path", self.calls()[1]["args"])

    def test_a_package_eslintignore_keeps_a_legacy_run_without_ignore_path(self) -> None:
        (self.repo.root / "eslint.config.js").unlink()
        self.repo.write(".eslintignore", "build/\n")
        self.repo.write("app/.eslintrc.json", "{}\n")
        self.repo.install_eslint("app")
        self.repo.write("app/package.json", '{"eslintIgnore": ["dist/"]}\n')
        self.repo.write("app/src/a.ts", "ok\n")
        os.environ["FAKE_ESLINT_VERSION"] = "v8.57.0"
        code, result = self.lint()
        self.assertEqual((code, "ignorePath" in result["runs"][0]), (0, False))
        [call] = self.calls()
        self.assertEqual((call["ignore"], call["args"]), (None, ["--format", "json", "--", "src/a.ts"]))

    def test_many_files_run_in_batches(self) -> None:
        for index in range(eslint_changed_files.BATCH_SIZE + 1):
            self.repo.write(f"src/f{index:03}.ts", "ok\n")
        code, result = self.lint()
        self.assertEqual((code, len(result["lintedFiles"]), len(self.calls())), (0, eslint_changed_files.BATCH_SIZE + 1, 2))

    def test_explicit_files_replace_the_changed_files(self) -> None:
        self.repo.write("src/a.ts", "ERROR\n")
        code, result, _ = run(["--repository", str(self.repo.root), "--file", "src/untouched.ts", "--max-findings", "0"])
        self.assertEqual((code, result["status"], result["lintedFiles"], result["errors"], result["truncatedErrors"]), (1, "failed", ["src/untouched.ts"], [], 1))


if __name__ == "__main__":
    unittest.main()
