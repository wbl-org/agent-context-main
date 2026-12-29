from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

from scripts.tests.support import load_module


git_state_tests = load_module("test_git_state", Path(__file__).resolve().with_name("test_git_state.py"))
ROOT = git_state_tests.ROOT
GitStateTestCase = git_state_tests.GitStateTestCase
run_git = git_state_tests.run_git


class GitStatePushDestinationTests(GitStateTestCase):
    def test_push_preflight_leaves_a_task_branch_compared_with_the_remote_head_unchanged(self):
        self.agent_context_main_push()
        run_git(self.clone, "remote", "set-head", "origin", "main")
        run_git(self.clone, "checkout", "-q", "-b", "task")
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "docs: guide"))
        report = self.state("--push-preflight")
        self.assertEqual((report["branch"], report["upstream"], report["comparedWith"]), ("task", None, "origin/main"))
        self.assertEqual(report["pushPreflight"]["blockers"], [])
        self.assertTrue(self.state("--push-preflight", "--base", "origin/main")["pushPreflight"]["ready"])
        for destination in ("main", "refs/heads/main"):
            blocked = self.state("--push-preflight", "--base", "origin/main", "--push-to", destination, code=1)
            self.assertEqual(blocked["pushPreflight"]["blockers"], [self.NO_SIGNERS])
        self.assertTrue(self.state("--push-preflight", "--push-to", "task")["pushPreflight"]["ready"])

    def test_push_preflight_leaves_a_main_push_of_another_repository_unchanged(self):
        self.agent_context_main_push()
        run_git(self.clone, "remote", "set-url", "--push", "origin", "https://github.com/wbl-org/agent-context-logs.git")
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "docs: guide"))
        self.assertTrue(self.state("--push-preflight", "--base", "origin/main", "--push-to", "main")["pushPreflight"]["ready"])

    def test_push_preflight_blocks_a_commit_message_the_gate_refuses(self):
        self.agent_context_main_push()
        run_git(self.clone, "checkout", "-q", "-b", "task")
        head = self.commit(self.clone, "scripts/x.py", "print(1)\n", "wip")
        self.approve(head)
        for arguments in ((), ("--push-to", "task"), ("--push-to", "refs/heads/other")):
            with self.subTest(arguments=arguments):
                blockers = self.state("--push-preflight", "--base", "origin/main", *arguments, code=1)["pushPreflight"]["blockers"]
                self.assertEqual(len(blockers), 1, blockers)
                self.assertTrue(blockers[0].startswith("the push would be refused by the commit-messages check: "), blockers)
                self.assertIn(head[:12], blockers[0])
        run_git(self.clone, "checkout", "-q", "--detach")
        detached = self.state("--push-preflight", "--base", "origin/main", code=1)["pushPreflight"]["blockers"]
        self.assertEqual(len(detached), 1, detached)
        self.assertIn(head[:12], detached[0])
        run_git(self.clone, "checkout", "-q", "task")
        run_git(self.clone, "commit", "-q", "--amend", "-m", "feat: add x")
        self.approve(run_git(self.clone, "rev-parse", "HEAD"))
        self.assertTrue(self.state("--push-preflight", "--base", "origin/main", "--push-to", "task")["pushPreflight"]["ready"])

    def test_push_preflight_checks_commit_messages_for_every_push_url_and_only_with_the_check(self):
        self.agent_context_main_push()
        run_git(self.clone, "checkout", "-q", "-b", "task")
        head = self.commit(self.clone, "scripts/x.py", "print(1)\n", "wip")
        self.approve(head)
        other, agent_context = "https://example.com/other.git", "https://github.com/wbl-org/agent-context.git"
        for first, second in ((other, agent_context), (agent_context, other)):
            with self.subTest(first=first):
                run_git(self.clone, "config", "--replace-all", "remote.origin.pushurl", first)
                run_git(self.clone, "config", "--add", "remote.origin.pushurl", second)
                blockers = self.state("--push-preflight", "--base", "origin/main", code=1)["pushPreflight"]["blockers"]
                self.assertEqual(len(blockers), 1, blockers)
                self.assertIn(head[:12], blockers[0])
        gate = self.clone / "scripts" / "review_approval.py"
        gate.write_text(gate.read_text(encoding="utf-8") + "\n\ndel check_commit_messages\n", encoding="utf-8")
        self.assertTrue(self.state("--push-preflight", "--base", "origin/main")["pushPreflight"]["ready"])

    def test_push_preflight_blocks_a_non_fast_forward_update_of_the_destination(self):
        self.agent_context_main_push()
        other = self.other_clone()
        run_git(other, "checkout", "-q", "-b", "task")
        self.commit(other, "docs/other.md", "other\n", "docs: other")
        run_git(other, "push", "-q", "origin", "task")
        run_git(self.clone, "fetch", "-q", "origin")
        run_git(self.clone, "checkout", "-q", "-b", "task", "origin/main")
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "docs: guide"))
        for arguments in ((), ("--push-to", "task")):
            with self.subTest(arguments=arguments):
                blockers = self.state("--push-preflight", "--base", "origin/main", *arguments, code=1)["pushPreflight"]["blockers"]
                self.assertEqual(len(blockers), 1, blockers)
                self.assertTrue(blockers[0].startswith("the push would be refused by the ref-update check: Non-fast-forward"), blockers)
        self.assertTrue(self.state("--push-preflight", "--base", "origin/main", "--push-to", "fresh")["pushPreflight"]["ready"])

    def test_push_preflight_reads_the_destination_the_remote_deleted_as_new_after_a_fetch(self):
        self.push_to_a_destination_the_remote_deleted()
        self.assertTrue(self.state("--fetch", "--push-preflight", "--base", "origin/main")["pushPreflight"]["ready"])
        run_git(self.clone, "rev-parse", "--verify", "refs/remotes/origin/task")

    def test_push_preflight_falls_back_to_the_remote_tracking_ref_when_the_remote_cannot_be_listed(self):
        self.push_to_a_destination_the_remote_deleted()
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import git_state

        real_network_git = git_state.run_network_git

        def failing_listing(root, *arguments, **options):
            if arguments[0] == "ls-remote":
                return 128, "", "fatal: unreadable"
            return real_network_git(root, *arguments, **options)

        output = io.StringIO()
        with mock.patch.object(git_state, "run_network_git", side_effect=failing_listing), contextlib.redirect_stdout(output):
            code = git_state.main(["--repository", str(self.clone), "--fetch", "--push-preflight", "--base", "origin/main"])
        blockers = json.loads(output.getvalue())["pushPreflight"]["blockers"]
        self.assertEqual(code, 1)
        self.assertEqual(len(blockers), 1, blockers)
        self.assertTrue(blockers[0].startswith("the push would be refused by the ref-update check: Non-fast-forward"), blockers)


if __name__ == "__main__":
    unittest.main()
