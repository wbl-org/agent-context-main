from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import review_approval


class MainSignatureGateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.checkout = root / "checkout"
        self.checkout.mkdir()
        self.common = self.checkout / ".git"
        self.common.mkdir()
        self.linked = root / "linked worktree"
        self.linked.mkdir()
        self.worktrees = f"worktree {self.checkout}\0HEAD {'1' * 40}\0\0worktree {self.linked}\0detached\0\0"
        self.worktrees_status = 0
        self.signers = root / "signers"
        self.signers.write_text("fixture\n", encoding="utf-8")
        self.url = "git@github.com:WBL-Org/Agent-Context.git"
        self.head = "1" * 40
        self.old = "2" * 40
        self.update = f"refs/heads/topic {self.head} refs/heads/main {self.old}"
        self.config = str(self.signers) + "\n"
        self.config_status = 0
        self.header = "tree " + "3" * 40 + "\ngpgsig -----BEGIN SSH SIGNATURE-----\n fixture\n\nmessage"
        self.verify_status = 0
        self.ancestor_status = 0
        self.verifier = root / "ssh-keygen"
        self.verifier.write_text("fixture", encoding="utf-8")
        verifier_patcher = mock.patch.object(review_approval.shutil, "which", return_value=str(self.verifier))
        self.which = verifier_patcher.start()
        self.addCleanup(verifier_patcher.stop)
        patcher = mock.patch.object(review_approval, "git", side_effect=self.git_result)
        self.git = patcher.start()
        self.addCleanup(patcher.stop)

    def git_result(self, *args, check=True):
        if args == ("merge-base", "--is-ancestor", self.old, self.head):
            return subprocess.CompletedProcess(args, self.ancestor_status, "", "")
        if args[:1] == ("config",):
            return subprocess.CompletedProcess(args, self.config_status, self.config, "")
        if args == ("rev-parse", "--path-format=absolute", "--show-toplevel"):
            return subprocess.CompletedProcess(args, 0, str(self.checkout) + "\n", "")
        if args == ("rev-parse", "--path-format=absolute", "--git-common-dir"):
            return subprocess.CompletedProcess(args, 0, str(self.common) + "\n", "")
        if args == ("worktree", "list", "--porcelain", "-z"):
            if check and self.worktrees_status:
                raise review_approval.GateError("Git worktree list failed.")
            return subprocess.CompletedProcess(args, self.worktrees_status, self.worktrees, "")
        if args[:3] == ("--no-replace-objects", "cat-file", "commit"):
            return subprocess.CompletedProcess(args, 0, self.header, "")
        if args[:3] == ("--no-replace-objects", "-c", "gpg.format=ssh"):
            return subprocess.CompletedProcess(args, self.verify_status, "", "")
        self.fail(f"Unexpected Git invocation: {args}")

    def test_exact_new_head_is_verified_for_supported_github_urls(self):
        for url in (
            self.url,
            "https://github.com/wbl-org/agent-context.git",
            "ssh://git@ssh.github.com:443/wbl-org/agent-context",
            "ssh://github.com/wbl-org/agent-context.git",
            "ssh://github.com:22/wbl-org/agent-context",
            "ssh://ssh.github.com:443/wbl-org/agent-context",
            "github.com:wbl-org/agent-context.git",
            "ssh://github.com/WBLD4A/agent-context.git",
            "git@github.com:WBLD4A/agent-context.git",
            "https://github.com/wbld4a/agent-context",
        ):
            with self.subTest(url=url):
                self.git.reset_mock()
                review_approval.check_main_head_signature(url, [self.update])
                self.git.assert_any_call("--no-replace-objects", "cat-file", "commit", self.head, check=False)
                self.git.assert_any_call(
                    "--no-replace-objects", "-c", "gpg.format=ssh", "-c", "gpg.minTrustLevel=fully",
                    "-c", f"gpg.ssh.program={self.verifier.resolve()}",
                    "-c", f"gpg.ssh.allowedSignersFile={self.signers.resolve()}", "verify-commit", self.head, check=False,
                )

    def test_task_branch_other_destination_and_noop_need_no_signature(self):
        task = self.update.replace("refs/heads/main", "refs/heads/task")
        noop = self.update.replace(self.old, self.head)
        for url in (self.url, "ssh://github.com/wbl-org/agent-context", "github.com:wbl-org/agent-context"):
            with self.subTest(url=url):
                review_approval.check_main_head_signature(url, [task, noop])
        for url in (
            "https://github.com/wbl-org/agent-context-logs",
            "https://github.com/WBLD4A/agent-context-logs",
            "https://github.com.example.invalid/wbl-org/agent-context",
            "ssh://github.com/wbl-org/agent-context-logs",
            "ssh://ssh.github.com:443/other/agent-context",
            "ssh://github.com.example.invalid/wbl-org/agent-context",
            "github.com.example.invalid:wbl-org/agent-context",
        ):
            review_approval.check_main_head_signature(url, [self.update])
        self.git.assert_not_called()

    def test_missing_ambiguous_or_unusable_trust_configuration_refuses(self):
        for value, status in (
            ("", 1), ("\n", 0), (self.config * 2, 0), ("relative\n", 0),
            (str(self.signers.with_name("missing")) + "\n", 0),
        ):
            with self.subTest(value=value, status=status):
                self.config, self.config_status = value, status
                with self.assertRaises(review_approval.GateError):
                    review_approval.check_main_head_signature(self.url, [self.update])

    def test_checkout_controlled_trust_file_refuses(self):
        for directory in (self.checkout, self.common, self.linked):
            with self.subTest(directory=directory):
                signers = directory / "signers"
                signers.write_text("fixture\n", encoding="utf-8")
                self.config = str(signers) + "\n"
                with self.assertRaisesRegex(review_approval.GateError, "outside"):
                    review_approval.check_main_head_signature(self.url, [self.update])

    def test_incomplete_or_unresolvable_worktree_inventory_refuses_before_verification(self):
        for output, status in (
            ("", 0), (self.worktrees.rstrip("\0"), 0), (self.worktrees, 1),
            (f"worktree {self.linked}\0\0", 0),
            (self.worktrees + "worktree relative\0\0", 0),
            (self.worktrees + f"worktree {self.linked / 'missing'}\0\0", 0),
        ):
            with self.subTest(output=output, status=status):
                self.worktrees, self.worktrees_status = output, status
                self.git.reset_mock()
                with self.assertRaisesRegex(review_approval.GateError, "worktree"):
                    review_approval.check_main_head_signature(self.url, [self.update])
                self.assertFalse(any("verify-commit" in call.args for call in self.git.call_args_list))

    def test_missing_prunable_worktrees_do_not_block_signature_verification(self):
        missing = self.linked.with_name("removed checkout")
        for marker in ("prunable", "prunable gitdir file points to non-existent location"):
            with self.subTest(marker=marker):
                self.worktrees = (
                    f"worktree {self.checkout}\0\0worktree {missing}\0{marker}\0\0"
                    f"worktree {self.linked}\0detached\0\0"
                )
                self.git.reset_mock()
                review_approval.check_main_head_signature(self.url, [self.update])
                self.assertTrue(any("verify-commit" in call.args for call in self.git.call_args_list))

    def test_existing_prunable_worktree_remains_a_trust_root(self):
        self.worktrees = self.worktrees.replace(
            "detached\0\0", "detached\0prunable gitdir file is missing\0\0",
        )
        signers = self.linked / "signers"
        signers.write_text("fixture\n", encoding="utf-8")
        self.config = str(signers) + "\n"
        with self.assertRaisesRegex(review_approval.GateError, "outside"):
            review_approval.check_main_head_signature(self.url, [self.update])
        self.config = str(self.signers) + "\n"
        self.which.return_value = str(self.linked / "ssh-keygen")
        with self.assertRaisesRegex(review_approval.GateError, "verification executable"):
            review_approval.check_main_head_signature(self.url, [self.update])

    def test_prunable_marker_does_not_excuse_malformed_or_unreadable_paths(self):
        inventory = self.worktrees
        for record in ("worktree relative\0prunable\0\0",
                       f"worktree {self.linked / 'missing'}\0prunable-other\0\0"):
            with self.subTest(record=record):
                self.worktrees = inventory + record
                with self.assertRaisesRegex(review_approval.GateError, "worktree"):
                    review_approval.check_main_head_signature(self.url, [self.update])
        self.worktrees = inventory + f"worktree {self.linked / 'unreadable'}\0prunable\0\0"
        resolve = Path.resolve

        def deny_unreadable(path, *args, **kwargs):
            if path == self.linked / "unreadable":
                raise PermissionError("fixture")
            return resolve(path, *args, **kwargs)

        with mock.patch.object(Path, "resolve", deny_unreadable):
            with self.assertRaisesRegex(review_approval.GateError, "worktree"):
                review_approval.check_main_head_signature(self.url, [self.update])

    def test_equivalent_repository_destinations_refuse_unsigned_head(self):
        self.header = "tree " + "3" * 40 + "\n\nunsigned"
        for url in (
            self.url,
            "git@github.com:WBLD4A/agent-context.git",
            "ssh://git@github.com/wbl-org/agent-context",
            "ssh://github.com/wbl-org/agent-context.git",
            "ssh://github.com:22/wbl-org/agent-context",
            "ssh://ssh.github.com:443/wbl-org/agent-context",
            "github.com:wbl-org/agent-context.git",
            "ssh://github.com/WBLD4A/agent-context.git",
        ):
            with self.subTest(url=url), self.assertRaisesRegex(review_approval.GateError, "no verifiable SSH"):
                review_approval.check_main_head_signature(url, [self.update])

    def test_missing_or_checkout_controlled_verifier_refuses(self):
        for verifier in (
            None, "ssh-keygen", str(self.checkout / "ssh-keygen"), str(self.common / "ssh-keygen"),
            str(self.linked / "ssh-keygen"),
        ):
            with self.subTest(verifier=verifier):
                self.which.return_value = verifier
                self.git.reset_mock()
                with self.assertRaisesRegex(review_approval.GateError, "ssh-keygen|verification executable"):
                    review_approval.check_main_head_signature(self.url, [self.update])
                self.assertFalse(any("verify-commit" in call.args for call in self.git.call_args_list))

    def test_unsigned_non_ssh_and_untrusted_head_refuse(self):
        for header in (
            "tree " + "3" * 40 + "\n\nunsigned",
            "gpgsig -----BEGIN PGP SIGNATURE-----\n fixture\n\nmessage",
            "tree " + "3" * 40 + "\n\ngpgsig -----BEGIN SSH SIGNATURE-----",
        ):
            with self.subTest(header=header):
                self.header = header
                with self.assertRaisesRegex(review_approval.GateError, "no verifiable SSH"):
                    review_approval.check_main_head_signature(self.url, [self.update])
        self.header = "gpgsig -----BEGIN SSH SIGNATURE-----\n fixture\n\nmessage"
        self.verify_status = 1
        with self.assertRaisesRegex(review_approval.GateError, "not signed by an allowed"):
            review_approval.check_main_head_signature(self.url, [self.update])

    def test_deleted_or_malformed_main_head_refuses_without_verification(self):
        for value in ("0" * 40, "--help", "not-a-sha"):
            with self.subTest(value=value), self.assertRaises(review_approval.GateError):
                review_approval.check_main_head_signature(self.url, [self.update.replace(self.head, value)])
        self.git.assert_not_called()

    def test_entry_point_refuses_before_review_lookup(self):
        self.verify_status = 1
        with mock.patch("sys.stdin", io.StringIO(self.update)), mock.patch.object(
            review_approval, "check_push_leases"
        ), mock.patch.object(review_approval, "check_commit_messages"), mock.patch.object(
            review_approval, "evaluate_push"
        ) as evaluate, redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(review_approval.main(["check-push", "renamed", self.url]), 1)
        evaluate.assert_not_called()
        self.assertIn("not signed by an allowed", errors.getvalue())

    def test_entry_point_refuses_non_fast_forward_before_signature_or_review(self):
        self.ancestor_status = 1
        with mock.patch("sys.stdin", io.StringIO(self.update)), mock.patch.object(
            review_approval, "check_push_leases"
        ) as leases, mock.patch.object(
            review_approval, "evaluate_push"
        ) as evaluate, redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(review_approval.main(["check-push", "renamed", self.url]), 1)
        leases.assert_not_called()
        evaluate.assert_not_called()
        self.git.assert_called_once_with("merge-base", "--is-ancestor", self.old, self.head, check=False)
        self.assertIn("Non-fast-forward or unverifiable update", errors.getvalue())


@unittest.skipUnless(shutil.which("git") and shutil.which("ssh-keygen"), "Git and ssh-keygen are required")
class MainSignatureGitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        self.key = self.root / "signing-key"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)],
            check=True, capture_output=True,
        )
        self.signers = self.root / "allowed-signers"
        self.signers.write_text(
            "fixture@example.invalid " + self.key.with_suffix(".pub").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        config = self.root / "gitconfig"
        config.touch()
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.upper().startswith("GIT_")
        }
        self.env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(config)})
        self.run_git("init", "--template=")
        for key, value in (
            ("core.hooksPath", str(self.root / "no-hooks")),
            ("user.name", "Fixture"),
            ("user.email", "fixture@example.invalid"),
            ("gpg.format", "ssh"),
            ("user.signingkey", str(self.key)),
            ("agentcontext.allowedSignersFile", str(self.signers)),
            ("gpg.minTrustLevel", "undefined"),
        ):
            self.run_git("config", "--local", key, value)
        patcher = mock.patch.object(review_approval, "git", side_effect=self.run_git)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_git(self, *args, check=True):
        result = subprocess.run(
            ["git", "-C", str(self.checkout), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, env=self.env,
        )
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_native_verification_accepts_allowed_key_and_refuses_unsigned_or_unknown_key(self):
        self.run_git("commit", "--allow-empty", "-S", "-m", "signed")
        head = self.run_git("rev-parse", "HEAD").stdout.strip()
        self.run_git("commit", "--allow-empty", "--no-gpg-sign", "-m", "unsigned")
        unsigned = self.run_git("rev-parse", "HEAD").stdout.strip()
        url = "https://github.com/wbl-org/agent-context"
        update = f"refs/heads/topic {head} refs/heads/main {'0' * 40}"
        review_approval.check_main_head_signature(url, [update])
        # A checkout-controlled verifier must never be executed, even if Git
        # is configured to use it. This nonexistent program would fail if used.
        self.run_git("config", "--local", "gpg.ssh.program", str(self.checkout / "untrusted-verifier"))
        review_approval.check_main_head_signature(url, [update])
        with self.assertRaisesRegex(review_approval.GateError, "no verifiable SSH"):
            review_approval.check_main_head_signature(url, [update.replace(head, unsigned)])
        common = Path(self.run_git("rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip())
        metadata_signers = common / "allowed-signers"
        shutil.copyfile(self.signers, metadata_signers)
        self.run_git("config", "--local", "agentcontext.allowedSignersFile", str(metadata_signers))
        with self.assertRaisesRegex(review_approval.GateError, "outside"):
            review_approval.check_main_head_signature(url, [update])
        self.run_git("config", "--local", "agentcontext.allowedSignersFile", str(self.signers))
        self.signers.write_text("", encoding="utf-8")
        with self.assertRaisesRegex(review_approval.GateError, "not signed by an allowed"):
            review_approval.check_main_head_signature(url, [update])


    def test_native_verification_ignores_removed_prunable_worktree(self):
        self.run_git("commit", "--allow-empty", "-S", "-m", "signed")
        head = self.run_git("rev-parse", "HEAD").stdout.strip()
        stale = self.root / "removed checkout"
        self.run_git("worktree", "add", "--detach", str(stale), head)
        shutil.rmtree(stale)
        inventory = self.run_git("worktree", "list", "--porcelain", "-z").stdout
        self.assertIn("\0prunable ", inventory)
        update = f"refs/heads/topic {head} refs/heads/main {'0' * 40}"
        review_approval.check_main_head_signature("https://github.com/wbl-org/agent-context", [update])

    def test_linked_worktree_rejects_trust_paths_in_other_checkouts_and_common_directory(self):
        self.run_git("commit", "--allow-empty", "-S", "-m", "signed")
        head = self.run_git("rev-parse", "HEAD").stdout.strip()
        primary = self.checkout
        linked = self.root / "linked checkout"
        other = self.root / "other checkout"
        self.run_git("worktree", "add", "--detach", str(linked), head)
        self.run_git("worktree", "add", "--detach", str(other), head)
        self.checkout = linked
        common = Path(self.run_git("rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip())
        url = "https://github.com/wbl-org/agent-context"
        update = f"refs/heads/topic {head} refs/heads/main {'0' * 40}"
        review_approval.check_main_head_signature(url, [update])
        for directory in (primary, linked, other, common):
            with self.subTest(directory=directory):
                unsafe_signers = directory / "allowed-signers"
                shutil.copyfile(self.signers, unsafe_signers)
                self.run_git("config", "--local", "agentcontext.allowedSignersFile", str(unsafe_signers))
                with self.assertRaisesRegex(review_approval.GateError, "outside"):
                    review_approval.check_main_head_signature(url, [update])
                self.run_git("config", "--local", "agentcontext.allowedSignersFile", str(self.signers))
                unsafe_verifier = directory / "ssh-keygen"
                unsafe_verifier.write_text("not a verifier", encoding="utf-8")
                with mock.patch.object(review_approval.shutil, "which", return_value=str(unsafe_verifier)):
                    with self.assertRaisesRegex(review_approval.GateError, "verification executable"):
                        review_approval.check_main_head_signature(url, [update])
        review_approval.check_main_head_signature(url, [update])


if __name__ == "__main__":
    unittest.main()
