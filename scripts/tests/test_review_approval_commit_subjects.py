from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import review_approval
import validate_commit_message
from classify_changed_paths import requires_review

URL = "git@github.com:wbl-org/agent-context.git"
ZERO = "0" * 40
BAD_SUBJECT = "Cap the available memory by the commit limit"


class CommitSubjectGateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        config = self.root / "gitconfig"
        config.touch()
        environment = mock.patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_NOSYSTEM": "1",
            "AGENT_CONTEXT_MACHINE_STATE": str(self.root / "state"),
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.clone = self.root / "clone"
        self.clone.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.base = self.commit("scripts/tool.py", "fix(scripts): seed the tool")

    def git(self, *arguments: str) -> str:
        result = subprocess.run(["git", *arguments], cwd=self.clone, text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def commit(self, path: str, subject: str) -> str:
        target = self.clone / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as stream:
            stream.write(f"{subject}\n")
        self.git("add", path)
        self.git("commit", "-q", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def push(self, update: str, url: str = URL, remote: str = "origin") -> tuple[int, str, mock.Mock]:
        errors = io.StringIO()
        with contextlib.chdir(self.clone), mock.patch("sys.stdin", io.StringIO(update + "\n")), mock.patch.object(
            review_approval, "check_push_leases"
        ), mock.patch.object(review_approval, "main_push_checks", return_value=[]), mock.patch.object(
            review_approval, "evaluate_push", return_value=[]
        ) as evaluate, contextlib.redirect_stderr(errors):
            code = review_approval.main(["check-push", remote, url])
        return code, errors.getvalue(), evaluate

    def branch_update(self, head: str, old: str = ZERO, branch: str = "task") -> str:
        return f"refs/heads/{branch} {head} refs/heads/{branch} {old}"

    def test_a_new_commit_without_a_type_is_refused_before_review(self):
        bad = self.commit("scripts/tool.py", BAD_SUBJECT)
        code, errors, evaluate = self.push(self.branch_update(bad))
        self.assertEqual(code, 1)
        evaluate.assert_not_called()
        self.assertIn(bad[:12], errors)
        self.assertIn(BAD_SUBJECT, errors)
        self.assertIn("commit-messages", errors)
        self.assertIn("the subject is not '<type>[(scope)][!]: <description>'", errors)

    def test_every_refused_commit_is_named(self):
        first = self.commit("scripts/tool.py", BAD_SUBJECT)
        self.commit("scripts/tool.py", "fix(scripts): a valid step")
        second = self.commit("docs/guide.md", "Document the tool")
        code, errors, _ = self.push(self.branch_update(second))
        self.assertEqual(code, 1)
        self.assertIn(first[:12], errors)
        self.assertIn(second[:12], errors)
        self.assertIn("Document the tool", errors)

    def test_a_conventional_subject_passes_to_review(self):
        good = self.commit("scripts/tool.py", "fix(scripts): cap the available memory")
        code, errors, evaluate = self.push(self.branch_update(good))
        self.assertEqual(code, 0, errors)
        evaluate.assert_called_once()

    def test_merges_and_commits_already_on_the_remote_are_not_judged(self):
        landed = self.commit("scripts/tool.py", BAD_SUBJECT)
        self.git("update-ref", "refs/remotes/origin/main", landed)
        self.git("checkout", "-q", "-b", "task", self.base)
        self.commit("scripts/other.py", "fix(scripts): add the other tool")
        self.git("merge", "-q", "--no-ff", "-m", "Merge remote-tracking branch 'origin/main' into task", "origin/main")
        head = self.git("rev-parse", "HEAD")
        for remote in ("origin", URL):
            with self.subTest(remote=remote):
                code, errors, evaluate = self.push(self.branch_update(head), remote=remote)
                self.assertEqual(code, 0, errors)
                evaluate.assert_called_once()

    def test_the_old_remote_head_is_not_judged(self):
        old = self.commit("scripts/tool.py", BAD_SUBJECT)
        head = self.commit("scripts/tool.py", "fix(scripts): follow the old head")
        code, errors, _ = self.push(self.branch_update(head, old), remote=URL)
        self.assertEqual(code, 0, errors)

    def test_a_commit_that_needs_no_review_is_not_refused(self):
        logs = self.commit("logs/run.json", BAD_SUBJECT)
        code, errors, _ = self.push(self.branch_update(logs))
        self.assertEqual(code, 0, errors)

    def test_the_registered_former_name_is_checked(self):
        bad = self.commit("scripts/tool.py", BAD_SUBJECT)
        code, errors, _ = self.push(self.branch_update(bad), url="https://github.com/WBLD4A/agent-context.git")
        self.assertEqual(code, 1)
        self.assertIn(bad[:12], errors)

    def test_other_destinations_keep_their_checks(self):
        bad = self.commit("scripts/tool.py", BAD_SUBJECT)
        for url in ("git@github.com:other/repository.git", str(self.root / "mirror.git"), "https://example.com/agent-context.git"):
            with self.subTest(url=url):
                code, errors, evaluate = self.push(self.branch_update(bad), url=url)
                self.assertEqual(code, 0, errors)
                evaluate.assert_called_once()

    def test_a_root_commit_and_an_unknown_old_head_are_judged(self):
        root_update = self.branch_update(self.base)
        old_unknown = self.branch_update(self.commit("scripts/tool.py", BAD_SUBJECT), "f" * 40)
        for update, refused in ((root_update, False), (old_unknown, True)):
            with self.subTest(update=update):
                code, errors, _ = self.push(update)
                self.assertEqual(code, 1 if refused else 0, errors)
        self.git("checkout", "-q", "--orphan", "fresh")
        self.git("rm", "-rq", "--cached", ".")
        orphan = self.commit("scripts/fresh.py", BAD_SUBJECT)
        code, errors, _ = self.push(self.branch_update(orphan, branch="fresh"))
        self.assertEqual(code, 1)
        self.assertIn(orphan[:12], errors)

    def test_the_message_check_runs_before_the_main_checks(self):
        bad = self.commit("scripts/tool.py", BAD_SUBJECT)
        main_check = mock.Mock()
        with mock.patch.object(review_approval, "main_push_checks", return_value=[("main check", main_check)]):
            errors = io.StringIO()
            with contextlib.chdir(self.clone), mock.patch("sys.stdin", io.StringIO(self.branch_update(bad, branch="main"))), \
                    mock.patch.object(review_approval, "check_push_leases"), contextlib.redirect_stderr(errors):
                self.assertEqual(review_approval.main(["check-push", "origin", URL]), 1)
        main_check.assert_not_called()
        self.assertIn(bad[:12], errors.getvalue())

    def test_a_push_without_new_commits_loads_no_rule(self):
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        with mock.patch.object(review_approval, "_load_sibling", side_effect=AssertionError("loaded")):
            for url in (URL, "git@github.com:other/repository.git"):
                with self.subTest(url=url):
                    code, errors, _ = self.push(self.branch_update(self.base), url=url)
                    self.assertEqual(code, 0, errors)

    def test_deleted_and_unchanged_refs_are_not_judged(self):
        bad = self.commit("scripts/tool.py", BAD_SUBJECT)
        for update in (f"(delete) {ZERO} refs/heads/task {bad}", self.branch_update(bad, bad)):
            with self.subTest(update=update):
                code, errors, _ = self.push(update)
                self.assertEqual(code, 0, errors)


class SharedRuleTests(unittest.TestCase):
    def commit(self, sha: str, message: str, paths: list[str], parents: int = 1) -> dict[str, object]:
        return {"sha": sha, "parents": [f"p{index}" for index in range(parents)], "author": "A", "committer": "A",
                "message": message, "paths": paths}

    def test_errors_need_a_reviewed_path_and_merges_are_skipped(self):
        commits = [
            self.commit("a" * 40, BAD_SUBJECT, ["scripts/tool.py"]),
            self.commit("b" * 40, BAD_SUBJECT, ["logs/run.json"]),
            self.commit("c" * 40, "Merge branch 'main' into task", ["scripts/tool.py"], parents=2),
            self.commit("d" * 40, "fix(scripts): a valid subject", ["scripts/tool.py"]),
        ]
        errors, warnings = validate_commit_message.message_findings(commits, requires_review)
        self.assertEqual([entry["commit"] for entry in errors], ["a" * 40])
        self.assertEqual([entry["commit"] for entry in warnings], ["b" * 40])
        self.assertEqual(errors[0]["subject"], BAD_SUBJECT)
        self.assertTrue(errors[0]["errors"])


if __name__ == "__main__":
    unittest.main()
