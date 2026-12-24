from __future__ import annotations

import io
import json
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
import session_lease


class PushLeaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.name = "wbl-org/agent-context:task/one"
        self.url = "git@github.com:WBL-Org/Agent-Context.git"
        self.update = f"refs/heads/local {'1' * 40} refs/heads/task/one {'0' * 40}"
        for patcher in (
            mock.patch.object(session_lease.machine_lock, "state_root", return_value=self.root),
            mock.patch.object(session_lease, "holder_process", return_value={"pid": os.getpid(), "name": "fixture"}),
            mock.patch.object(review_approval, "_load_sibling", return_value=session_lease),
            mock.patch.object(review_approval, "check_commit_messages"),
            mock.patch.dict(os.environ, {session_lease.PUSH_SESSION_VARIABLE: ""}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def take(self):
        session_lease.acquire("branch", self.name, "session-a", root=self.root)

    def test_free_branch_is_allowed(self):
        review_approval.check_push_leases(self.url, [self.update])

    def test_live_lease_needs_matching_session_and_process(self):
        self.take()
        for session in ("", "session-b"):
            with self.subTest(session=session), mock.patch.dict(os.environ, {session_lease.PUSH_SESSION_VARIABLE: session}):
                with self.assertRaisesRegex(review_approval.GateError, "held by session session-a"):
                    review_approval.check_push_leases(self.url, [self.update])
        with mock.patch.dict(os.environ, {session_lease.PUSH_SESSION_VARIABLE: "session-a"}):
            review_approval.check_push_leases(self.url, [self.update])
            with mock.patch.object(session_lease, "holder_process", return_value={"pid": os.getpid() + 1}):
                with self.assertRaises(review_approval.GateError):
                    review_approval.check_push_leases(self.url, [self.update])

    def test_expired_lease_does_not_block(self):
        self.take()
        with mock.patch.object(session_lease, "holder_state", return_value=(False, "expired")):
            review_approval.check_push_leases(self.url, [self.update])

    def test_open_session_without_original_process_is_refused(self):
        self.take()
        with mock.patch.object(session_lease, "holder_state", return_value=(True, "session-open")), mock.patch.dict(
            os.environ, {session_lease.PUSH_SESSION_VARIABLE: "session-a"}
        ):
            with self.assertRaises(review_approval.GateError):
                review_approval.check_push_leases(self.url, [self.update])

    def test_invalid_lease_is_refused(self):
        path = session_lease.lease_path("branch", self.name, self.root)
        path.parent.mkdir(parents=True)
        for contents in ("not json", "{}"):
            with self.subTest(contents=contents):
                path.write_text(contents, encoding="utf-8")
                with self.assertRaises(review_approval.GateError):
                    review_approval.check_push_leases(self.url, [self.update])

    def test_actual_destination_and_multiple_updates(self):
        self.take()
        free = self.update.replace("refs/heads/task/one", "refs/heads/free")
        for url in (
            self.url,
            "https://github.com/wbl-org/agent-context.git",
            "ssh://git@ssh.github.com:443/wbl-org/agent-context",
            "ssh://github.com/wbl-org/agent-context.git",
            "ssh://github.com:22/wbl-org/agent-context",
            "ssh://ssh.github.com:443/wbl-org/agent-context",
            "github.com:wbl-org/agent-context.git",
        ):
            with self.subTest(url=url), self.assertRaisesRegex(review_approval.GateError, "held by session session-a"):
                review_approval.check_push_leases(url, [free, self.update])
        review_approval.check_push_leases(self.url, [free])
        review_approval.check_push_leases("https://github.com.example.invalid/wbl-org/agent-context", [self.update])
        review_approval.check_push_leases("ssh://github.com.example.invalid/wbl-org/agent-context", [self.update])
        review_approval.check_push_leases("github.com.example.invalid:wbl-org/agent-context", [self.update])

    def test_deletions_are_checked_but_tags_and_noops_are_not(self):
        self.take()
        deletion = f"(delete) {'0' * 40} refs/heads/task/one {'1' * 40}"
        with self.assertRaises(review_approval.GateError):
            review_approval.check_push_leases(self.url, [deletion])
        unchanged = f"refs/heads/local {'1' * 40} refs/heads/task/one {'1' * 40}"
        tag = self.update.replace("refs/heads/task/one", "refs/tags/task/one")
        for url in (self.url, "ssh://github.com/wbl-org/agent-context", "github.com:wbl-org/agent-context"):
            with self.subTest(url=url):
                review_approval.check_push_leases(url, [unchanged, tag])

    def test_entry_point_refuses_before_review_lookup(self):
        self.take()
        with mock.patch("sys.stdin", io.StringIO(self.update)), mock.patch.object(
            review_approval, "evaluate_push"
        ) as evaluate, redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(review_approval.main(["check-push", "renamed", self.url]), 1)
        evaluate.assert_not_called()
        self.assertIn("held by session session-a", errors.getvalue())

    def test_entry_point_refuses_lease_acquired_during_evaluation(self):
        def evaluate(*_):
            self.take()
            return []

        with mock.patch("sys.stdin", io.StringIO(self.update)), mock.patch.object(
            review_approval, "evaluate_push", side_effect=evaluate
        ), redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(review_approval.main(["check-push", "renamed", self.url]), 1)
        self.assertIn("held by session session-a", errors.getvalue())

    def test_entry_point_refuses_lease_replaced_during_evaluation(self):
        self.take()

        def evaluate(*_):
            session_lease.release("branch", self.name, "session-a", root=self.root)
            session_lease.acquire("branch", self.name, "session-b", root=self.root)
            return []

        with mock.patch.dict(os.environ, {session_lease.PUSH_SESSION_VARIABLE: "session-a"}), mock.patch(
            "sys.stdin", io.StringIO(self.update)
        ), mock.patch.object(review_approval, "evaluate_push", side_effect=evaluate), redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(review_approval.main(["check-push", "renamed", self.url]), 1)
        self.assertIn("held by session session-b", errors.getvalue())


class PushLeaseHookIntegrationTests(unittest.TestCase):
    def test_git_push_checks_acquired_and_renewed_lease_ownership(self):
        if os.name != "nt":
            self._check_git_push_lease_ownership()
            return

        with tempfile.TemporaryDirectory() as directory:
            base_python = Path(sys._base_executable)
            lease_owner = Path(directory) / "lease-test-owner.exe"
            shutil.copy2(base_python, lease_owner)
            env = dict(os.environ)
            env["PYTHONHOME"] = sys.base_prefix
            env["PATH"] = str(base_python.parent) + os.pathsep + env.get("PATH", "")
            result = subprocess.run(
                [str(lease_owner), "-B", __file__,
                 "PushLeaseHookIntegrationTests._check_git_push_lease_ownership"],
                env=env, text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def _check_git_push_lease_ownership(self):
        source = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            repository = base / "repository"
            repository.mkdir()
            bare = base / "remote.git"
            scripts = repository / "scripts"
            scripts.mkdir()
            for name in (
                "review_approval.py", "session_lease.py", "machine_lock.py", "delegation_guard.py",
                "script_helpers.py", "local_checks.py", "classify_changed_paths.py",
            ):
                shutil.copy2(source / "scripts" / name, scripts / name)
            hook = repository / "setup" / "git-hooks" / "pre-push"
            hook.parent.mkdir(parents=True)
            shutil.copy2(source / "setup" / "git-hooks" / "pre-push", hook)
            hook.chmod(0o755)

            config = base / "gitconfig"
            config.touch()
            env = {
                key: value for key, value in os.environ.items()
                if not key.upper().startswith("GIT_") and key.upper() != "PYTHONPATH"
            }
            env.update({
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": str(config),
                "GIT_ALLOW_PROTOCOL": "file:ssh",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_SSH_VARIANT": "simple",
                "GIT_SSH_COMMAND": """sh -c 'exec git receive-pack "$AGENT_CONTEXT_TEST_REMOTE"' --""",
                "AGENT_CONTEXT_TEST_REMOTE": bare.as_posix(),
                "AGENT_CONTEXT_MACHINE_STATE": str(base / "state"),
                "AGENT_CONTEXT_SESSION_STORE": "",
            })
            env.pop(session_lease.PUSH_SESSION_VARIABLE, None)
            env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")

            def run(*args, **kwargs):
                return subprocess.run(
                    args, cwd=repository, env=kwargs.pop("env", env), text=True,
                    capture_output=True, check=False, **kwargs,
                )

            def git(*args):
                result = run("git", *args)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                return result.stdout.strip()

            git("init", "-q", "--template=")
            git("init", "--bare", "-q", "--template=", str(bare))
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            git("config", "commit.gpgsign", "false")
            git("config", "core.hooksPath", str(base / "no-hooks"))
            commits = []
            for index in range(3):
                git("commit", "--allow-empty", "-qm", f"fixture {index}")
                commits.append(git("rev-parse", "HEAD"))
            # Seed the bare remote before installing the gate. All later branch
            # updates reuse commits already present on its main branch.
            git("push", bare.as_posix(), "HEAD:refs/heads/main")
            git("remote", "add", "origin", "git@github.com:fixture-owner/fixture-repo.git")
            git("update-ref", "refs/remotes/origin/main", commits[-1])
            git("config", "core.hooksPath", "setup/git-hooks")

            destination = "refs/heads/task/one"
            name = "fixture-owner/fixture-repo:task/one"

            def remote_head():
                result = run("git", "--git-dir", str(bare), "rev-parse", "--verify", "--quiet", destination)
                self.assertIn(result.returncode, (0, 1), result.stderr)
                return result.stdout.strip() if result.returncode == 0 else None

            def acquire(status, *options):
                result = run(sys.executable, str(scripts / "session_lease.py"), "acquire",
                             "--kind", "branch", "--name", name, "--session", "session-a", *options)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                acquired = json.loads(result.stdout)
                self.assertEqual(acquired["status"], status)
                self.assertTrue(acquired["lease"]["live"], acquired)
                self.assertEqual(acquired["lease"]["state"], "process-running", acquired)
                return acquired["lease"]["pid"]

            def push(commit, session, *, allowed, previous):
                push_env = dict(env)
                if session is not None:
                    push_env[session_lease.PUSH_SESSION_VARIABLE] = session
                # Git retains the GitHub URL for its actual hook invocation;
                # only the SSH transport is replaced by a local receive-pack.
                result = run("git", "push", "origin", f"{commit}:{destination}", env=push_env)
                if allowed:
                    self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                    self.assertEqual(remote_head(), commit)
                else:
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertIn("held by session session-a", result.stderr)
                    self.assertEqual(remote_head(), previous)

            previous = None
            for status, commit in zip(("acquired", "renewed"), commits[:2]):
                holder = acquire(status)
                if os.name == "nt":
                    self.assertEqual(holder, os.getpid())
                for session in (None, "session-b", "session-a"):
                    with self.subTest(status=status, session=session):
                        push(commit, session, allowed=session == "session-a", previous=previous)
                previous = commit

            # A separate real, live process owns the same session ID. Its
            # lifetime is synchronized by stdin, not by sleeps or PID mocks.
            with subprocess.Popen(
                [sys.executable, "-c", "import sys; sys.stdin.read()"],
                cwd=repository, env=env, stdin=subprocess.PIPE,
            ) as foreign:
                try:
                    self.assertIsNone(foreign.poll())
                    self.assertNotEqual(foreign.pid, holder)
                    self.assertEqual(acquire("renewed", "--pid", str(foreign.pid)), foreign.pid)
                    push(commits[2], "session-a", allowed=False, previous=previous)
                    self.assertIsNone(foreign.poll())
                finally:
                    foreign.stdin.close()


if __name__ == "__main__":
    unittest.main()
