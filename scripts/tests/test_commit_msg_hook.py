from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
AGENT_CONTEXT_URL = "https://github.com/wbl-org/agent-context.git"
REFUSED = "Agent Context commit-msg: commit refused"
WARNED = "Agent Context commit-msg: warning"
UNCHECKED = "Agent Context commit-msg: the message was not checked"
OLD = "--date=2020-01-01T00:00:00Z"


class CommitMessageHookTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.clone = Path(temporary.name) / "clone"
        self.git("init", "-q", "-b", "main", str(self.clone), repository=Path(temporary.name))
        for key, value in (
            ("user.name", "WBLD4A"),
            ("user.email", "fixture@example.invalid"),
            ("core.autocrlf", "false"),
            ("commit.gpgsign", "false"),
        ):
            self.git("config", key, value)
        self.git("remote", "add", "origin", AGENT_CONTEXT_URL)
        shutil.copytree(ROOT / "scripts", self.clone / "scripts", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        for relative in (".agents/repository-aliases.json", "setup/git-hooks/commit-msg"):
            destination = self.clone / relative
            destination.parent.mkdir(parents=True)
            shutil.copy2(ROOT / relative, destination)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "chore: fixture")
        self.git("config", "core.hooksPath", "setup/git-hooks")

    def git(self, *arguments: str, repository: Path | None = None, check: bool = True, editor: str | None = None):
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_") or key == "GIT_CONFIG_GLOBAL"}
        environment["PATH"] = os.path.dirname(sys.executable) + os.pathsep + environment.get("PATH", "")
        if editor is not None:
            environment["GIT_EDITOR"] = editor
        completed = subprocess.run(
            ["git", "-C", str(repository or self.clone), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=environment,
            check=False,
        )
        if check and completed.returncode != 0:
            raise AssertionError(f"git {' '.join(arguments)} failed: {completed.stderr}")
        return completed

    def stage(self, relative: str, text: str) -> None:
        path = self.clone / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        self.git("add", "--", relative)

    def commit(self, *arguments: str, **options):
        return self.git("commit", "-q", *arguments, check=False, **options)

    def assert_refused(self, completed, fragment: str) -> None:
        self.assertNotEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(REFUSED, completed.stderr)
        self.assertIn(fragment, completed.stderr)

    def test_a_fresh_merge_amended_with_a_staged_change_is_not_checked(self):
        self.git("checkout", "-q", "-b", "work")
        self.stage("docs/work.md", "work\n")
        self.assert_accepted(self.commit("-m", "docs: work"))
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "--no-edit", "work")
        self.stage("docs/more.md", "more\n")
        self.assert_accepted(self.commit("--amend", "--no-edit"))

    def test_commits_meant_for_autosquash_are_not_checked(self):
        self.stage("docs/guide.md", "guide\n")
        self.assert_accepted(self.commit("-m", "docs: guide"))
        for option in ("--fixup", "--squash"):
            self.stage("docs/guide.md", option + "\n")
            self.assert_accepted(self.commit(option, "HEAD", "--no-edit"))

    def assert_accepted(self, completed) -> None:
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertNotIn("Agent Context commit-msg", completed.stderr)

    def assert_warned(self, completed) -> None:
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(WARNED, completed.stderr)

    def test_a_message_the_gate_refuses_is_refused_and_a_valid_one_accepted(self):
        self.stage("docs/guide.md", "guide\n")
        self.assert_refused(self.commit("-m", "wip"), "the subject is not")
        self.assert_refused(self.commit("-m", "docs: guide", "-m", "Example AB-1 in the body."), "Jira keys: AB-1")
        self.assert_accepted(self.commit("-m", "docs: guide"))

    def test_a_subject_that_looks_like_a_comment_is_refused_when_git_keeps_it(self):
        self.stage("docs/guide.md", "guide\n")
        self.assert_refused(self.commit("-m", "#897 fix"), "the subject is not")

    def test_a_commit_that_changes_only_logs_is_warned_and_made(self):
        self.stage("logs/note.md", "note\n")
        self.assert_warned(self.commit("-m", "wip"))

    def test_a_checkout_that_does_not_push_to_agent_context_is_not_checked(self):
        self.git("remote", "set-url", "--push", "origin", "https://github.com/example/fork.git")
        self.stage("docs/guide.md", "guide\n")
        self.assert_accepted(self.commit("-m", "wip"))

    def test_merge_commits_are_not_checked(self):
        self.git("checkout", "-q", "-b", "work")
        self.stage("docs/work.md", "work\n")
        self.assert_accepted(self.commit("-m", "docs: work"))
        self.git("checkout", "-q", "main")
        self.stage("docs/main.md", "main\n")
        self.assert_accepted(self.commit("-m", "docs: main"))
        self.assert_accepted(self.git("merge", "-q", "--no-ff", "--no-edit", "work", check=False))
        self.assert_accepted(self.commit("--amend", "--no-edit"))
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.git("merge", "-q", "--no-ff", "--no-commit", "work")
        self.assert_accepted(self.commit("-m", "Merge the work branch"))

    def test_rewording_a_commit_is_checked_against_the_paths_it_changes(self):
        self.stage("docs/guide.md", "guide\n")
        self.assert_accepted(self.commit(OLD, "-m", "docs: guide"))
        self.assert_refused(self.commit("--amend", "-m", "wip"), "the subject is not")
        self.stage("logs/note.md", "note\n")
        self.git("rm", "-q", "--cached", "docs/guide.md")
        self.assert_warned(self.commit("--amend", "-m", "wip"))

    def test_rewording_the_first_commit_is_checked_against_all_its_paths(self):
        self.assert_accepted(self.commit("--amend", OLD, "--no-edit"))
        self.assert_refused(self.commit("--amend", "-m", "wip"), "the subject is not")

    def test_an_empty_commit_after_a_code_commit_is_only_warned(self):
        self.stage("docs/guide.md", "guide\n")
        self.assert_accepted(self.commit(OLD, "-m", "docs: guide"))
        self.assert_warned(self.commit("--allow-empty", "-m", "wip"))

    def test_rewording_a_merge_commit_is_not_checked(self):
        self.git("checkout", "-q", "-b", "work")
        self.stage("docs/work.md", "work\n")
        self.assert_accepted(self.commit("-m", "docs: work"))
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "--no-edit", "work")
        self.git("commit", "-q", "--amend", OLD, "--no-edit")
        self.assert_accepted(self.commit("--amend", "-m", "wip"))

    def test_a_merge_amended_with_a_new_author_and_a_staged_change_is_not_checked(self):
        self.git("checkout", "-q", "-b", "work")
        self.stage("docs/work.md", "work\n")
        self.assert_accepted(self.commit("-m", "docs: work"))
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "--no-edit", "work")
        self.stage("docs/guide.md", "guide\n")
        self.assert_accepted(self.commit("--amend", "--reset-author", "--no-edit"))

    def test_under_an_automatic_comment_character_template_lines_do_not_refuse(self):
        self.git("checkout", "-q", "-b", "feat/AB-1")
        self.git("config", "core.commentChar", "auto")
        self.stage("docs/guide.md", "guide\n")
        message = self.clone.parent / "message.txt"
        message.write_text("docs: guide\n\n# a heading\n", encoding="utf-8")
        completed = self.commit("-e", "-F", str(message), editor="true")
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_a_quick_amend_that_drops_the_only_code_change_is_warned(self):
        self.stage("logs/note.md", "note\n")
        self.stage("docs/guide.md", "guide\n")
        self.assert_accepted(self.commit("-m", "docs: guide"))
        self.git("rm", "-q", "--cached", "docs/guide.md")
        self.assert_warned(self.commit("--amend", "-m", "wip"))

    def test_a_check_that_cannot_run_lets_the_commit_through(self):
        for relative, content in ((".agents/repository-aliases.json", "{}"), ("scripts/review_approval.py", "def (\n")):
            (self.clone / relative).write_text(content, encoding="utf-8")
            completed = self.commit("--allow-empty", "-m", "wip")
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn(UNCHECKED, completed.stderr)
            self.assertNotIn("Traceback", completed.stderr)

    def test_a_hook_script_that_cannot_start_lets_the_commit_through(self):
        (self.clone / "scripts/commit_msg_hook.py").write_text("def (\n", encoding="utf-8")
        completed = self.commit("--allow-empty", "-m", "wip")
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_comment_lines_are_ignored_when_the_configuration_strips_them(self):
        self.git("config", "commit.cleanup", "strip")
        self.stage("docs/guide.md", "guide\n")
        message = self.clone.parent / "message.txt"
        message.write_text("docs: guide\n\n# Branch AB-1\n", encoding="utf-8")
        self.assert_accepted(self.commit("-F", str(message)))

    def test_comment_lines_are_ignored_only_when_an_editor_removes_them(self):
        self.stage("docs/guide.md", "guide\n")
        message = self.clone.parent / "message.txt"
        message.write_text("docs: guide\n\n# Branch AB-1\n# ------------------------ >8 ------------------------\nAB-2\n", encoding="utf-8")
        self.assert_warned(self.commit("-F", str(message)))
        self.git("reset", "-q", "--soft", "HEAD~1")
        self.assert_warned(self.commit("--cleanup=strip", "-F", str(message)))
        self.git("reset", "-q", "--soft", "HEAD~1")
        self.assert_accepted(self.commit("-e", "-F", str(message), "--cleanup=scissors", editor="true"))
        self.assertEqual(self.git("log", "-1", "--format=%B").stdout.strip(), "docs: guide\n\n# Branch AB-1")


if __name__ == "__main__":
    unittest.main()
