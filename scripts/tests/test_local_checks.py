from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "local_checks.py"
sys.path.insert(0, str(ROOT / "scripts"))

import local_checks
import machine_lock
import run_checks

STUB_CHECKS = """import json, os, sys
from pathlib import Path
root = Path(sys.argv[sys.argv.index("--repository-root") + 1])
skipped = sys.argv[sys.argv.index("--skip") + 1] if "--skip" in sys.argv else ""
mode = sys.argv[sys.argv.index("--tests") + 1]
unit_tests = skipped != "unit-tests" and mode != "scoped"
with open(os.environ["LOCAL_CHECKS_TEST_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"args": sys.argv[1:], "cwd": os.getcwd(), "gitDir": os.environ.get("GIT_DIR")}) + "\\n")
failed = (root / "fail.txt").is_file() or (unit_tests and (root / "unit-fail.txt").is_file())
print("progress on stderr", file=sys.stderr)
print(json.dumps({
    "valid": not failed,
    "failed": ["unit-tests"] if failed else [],
    "warningCount": 0,
    "checks": [{"name": "unit-tests", "status": "failed" if failed else "passed", "summary": "stub", "errors": ["boom"] if failed else []}],
}))
sys.exit(1 if failed else 0)
"""


def git(repository: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repository), *arguments], capture_output=True, text=True, encoding="utf-8", check=True
    ).stdout.strip()


def on_lock_poll(action):
    real_sleep = time.sleep

    def sleep(seconds):
        if seconds == local_checks.LOCK_POLL_SECONDS:
            return action(seconds)
        return real_sleep(seconds)

    return mock.patch.object(local_checks.time, "sleep", side_effect=sleep)


class LocalChecksTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        base = Path(self.temporary.name)
        self.repository = base / "repository"
        self.repository.mkdir()
        self.log = base / "checks.log"
        git(self.repository, "init", "--quiet", "-b", "main")
        for key, value in (("user.name", "Test"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false")):
            git(self.repository, "config", key, value)
        self.write("scripts/run_checks.py", STUB_CHECKS)
        self.first = self.commit("chore: fixture")
        environment = mock.patch.dict(os.environ, {"LOCAL_CHECKS_TEST_LOG": str(self.log)})
        environment.start()
        self.addCleanup(environment.stop)
        no_powershell = mock.patch.object(local_checks, "powershell_available", return_value=False)
        no_powershell.start()
        self.addCleanup(no_powershell.stop)
        background = mock.patch.object(local_checks, "start_background")
        self.started = background.start()
        self.addCleanup(background.stop)

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, relative: str, content: str) -> None:
        path = self.repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def commit(self, message: str) -> str:
        git(self.repository, "add", "-A")
        git(self.repository, "commit", "--quiet", "-m", message)
        return git(self.repository, "rev-parse", "HEAD")

    def runs(self) -> list[dict[str, object]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def push_pass(self, sha: str, base: str) -> None:
        local_checks.record_pass(self.repository, sha, base, "push", {"checks": []})

    def pass_fully(self, sha: str) -> None:
        local_checks.record_pass(self.repository, sha, None, "full", {"checks": []})

    def worktrees(self) -> list[str]:
        return [line for line in git(self.repository, "worktree", "list", "--porcelain").splitlines() if line.startswith("worktree ")]


class CheckedTreeTests(LocalChecksTestCase):
    def test_a_temporary_checkout_deletes_only_its_own_worktree_record(self):
        detached = Path(self.temporary.name) / "detached"
        git(self.repository, "worktree", "add", "--quiet", "--detach", str(detached), self.first)
        (detached / "docs").mkdir()
        (detached / "docs" / "unpushed.md").write_text("unpushed\n", encoding="utf-8")
        git(detached, "add", "-A")
        git(detached, "commit", "--quiet", "-m", "docs: unpushed")
        unpushed = git(detached, "rev-parse", "HEAD")
        record = Path(git(detached, "rev-parse", "--path-format=absolute", "--git-dir"))
        shutil.rmtree(detached)
        records = self.repository / ".git" / "worktrees"

        with local_checks.checked_tree(self.repository, self.first) as tree:
            self.assertNotEqual(tree.resolve(), self.repository.resolve())
            self.assertEqual(len(list(records.iterdir())), 2)

        self.assertFalse(tree.exists())
        self.assertTrue(record.is_dir())
        self.assertEqual((record / "HEAD").read_text(encoding="utf-8").strip(), unpushed)
        self.assertEqual([path.name for path in records.iterdir()], [record.name])
        self.assertIn(unpushed, git(self.repository, "rev-list", "--all").split())
        self.assertEqual(len(self.worktrees()), 2)

    def test_a_worktree_record_that_no_longer_points_to_the_temporary_checkout_is_kept(self):
        records = self.repository / ".git" / "worktrees"
        other = (Path(self.temporary.name) / "other" / ".git").as_posix()

        with local_checks.checked_tree(self.repository, self.first) as tree:
            [record] = records.iterdir()
            (record / "gitdir").write_text(f"{other}\n", encoding="utf-8")

        self.assertFalse(tree.exists())
        self.assertEqual((record / "gitdir").read_text(encoding="utf-8").strip(), other)


class FullCheckTests(LocalChecksTestCase):
    def publish(self) -> str:
        tip = git(self.repository, "rev-parse", "HEAD")
        git(self.repository, "update-ref", "refs/remotes/origin/main", tip)
        return tip

    def full(self, **options) -> dict[str, object]:
        return local_checks.full(self.repository, "origin", "main", **options)

    def test_the_remote_tip_is_checked_once_then_against_the_last_checked_tip(self):
        first = self.publish()
        result = self.full()
        self.assertEqual((result["status"], result["tip"], result["base"], result["ref"]), ("passed", first, None, "origin/main"))
        self.assertNotIn("--base", self.runs()[0]["args"])
        self.assertNotIn("--skip", self.runs()[0]["args"])
        self.assertEqual(self.full()["status"], "passed")
        self.assertEqual(len(self.runs()), 1)

        self.write("docs/a.md", "a\n")
        self.commit("docs: a")
        self.write("docs/b.md", "b\n")
        second = self.commit("docs: b")
        self.publish()
        result = self.full()
        self.assertEqual((result["status"], result["tip"], result["base"]), ("passed", second, first))
        run = self.runs()[1]
        self.assertEqual(run["args"][run["args"].index("--base") + 1], first)
        self.assertNotEqual(Path(run["cwd"]).resolve(), self.repository.resolve())
        self.assertEqual(len(self.worktrees()), 1)
        self.assertEqual(local_checks.read_full(self.repository)["tip"], second)
        self.assertEqual(local_checks.load_pass(self.repository, second)["scope"], "full")

    def test_a_pushed_tip_is_checked_against_the_given_base(self):
        self.write("unit-fail.txt", "x\n")
        tip = self.commit("feat: unit failure")
        self.push_pass(tip, self.first)

        result = self.full(tip=tip, base=self.first, wait=True)

        self.assertEqual((result["status"], result["base"], result["ref"]), ("failed", self.first, "the pushed commit"))
        self.assertEqual(local_checks.load_pass(self.repository, tip)["scope"], "push")

    def test_a_push_scope_pass_is_neither_a_full_pass_nor_a_base(self):
        self.write("docs/a.md", "a\n")
        gated = self.commit("docs: a")
        self.push_pass(gated, self.first)
        self.publish()
        result = self.full()
        self.assertEqual((result["status"], result["base"]), ("passed", None))
        self.assertEqual(len(self.runs()), 1)
        self.assertEqual(local_checks.load_pass(self.repository, gated)["scope"], "full")

    def test_the_closest_fully_passed_ancestor_is_the_base(self):
        self.pass_fully(self.first)
        self.write("logs/a.json", "{}\n")
        gated = self.commit("docs: log")
        self.pass_fully(gated)
        self.write("docs/b.md", "b\n")
        self.commit("docs: connector")
        self.publish()
        self.assertEqual(self.full()["base"], gated)

    def test_a_failed_tip_is_not_the_base_of_the_next_run(self):
        self.pass_fully(self.first)
        self.write("fail.txt", "x\n")
        self.commit("feat: fail")
        self.publish()
        self.assertEqual(self.full()["status"], "failed")
        self.write("docs/b.md", "b\n")
        self.commit("docs: unrelated")
        self.publish()
        result = self.full()
        self.assertEqual((result["status"], result["base"]), ("failed", self.first))
        run = self.runs()[-1]
        self.assertEqual(run["args"][run["args"].index("--base") + 1], self.first)

    def test_a_tip_with_a_full_pass_is_not_checked_again(self):
        self.pass_fully(self.first)
        self.write("logs/a.json", "{}\n")
        tip = self.commit("docs: log")
        self.pass_fully(tip)
        self.publish()
        result = self.full()
        self.assertEqual((result["status"], result["source"]), ("passed", "pass record"))
        self.assertEqual(self.runs(), [])

    def test_a_failure_is_reported_by_status_until_a_later_tip_passes(self):
        self.write("fail.txt", "x\n")
        failing = self.commit("feat: fail")
        self.publish()
        result = self.full()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failed"], ["[failed] unit-tests: stub", "- boom"])
        self.assertTrue(Path(result["log"]).read_text(encoding="utf-8").startswith("progress on stderr"))
        status = subprocess.run(
            [sys.executable, str(SCRIPT), "--repository", str(self.repository), "status"], capture_output=True, text=True, check=False
        )
        self.assertEqual((status.returncode, json.loads(status.stdout)["tip"]), (1, failing))

        (self.repository / "fail.txt").unlink()
        fixed = self.commit("fix: pass")
        self.publish()
        result = self.full()
        self.assertEqual((result["status"], result["base"], result["tests"]), ("passed", None, "always"))
        run = self.runs()[-1]
        self.assertEqual(run["args"][run["args"].index("--tests") + 1], "always")
        self.assertEqual(local_checks.read_full(self.repository)["tip"], fixed)

    def test_a_logs_only_push_over_a_failed_tip_keeps_the_failure(self):
        self.write("unit-fail.txt","x\n")
        failing = self.commit("feat: fail")
        self.publish()
        self.assertEqual(self.full()["status"], "failed")
        self.write("logs/run.json", "{}\n")
        tip = self.commit("docs: log")

        self.push_pass(tip, failing)

        result = self.full(tip=tip, wait=True)
        self.assertEqual((result["status"], result["base"], result["tests"]), ("failed", None, "always"))
        self.assertIsNone(local_checks.load_pass(self.repository, tip, ("full",)))

    def test_status_of_a_tip_waits_for_its_own_result(self):
        self.write("docs/a.md", "a\n")
        tip = self.commit("docs: a")
        command = [sys.executable, str(SCRIPT), "--repository", str(self.repository), "status", "--tip", tip]
        pending = subprocess.run(command, capture_output=True, text=True, check=False)
        self.assertEqual((pending.returncode, json.loads(pending.stdout)), (1, {"status": "pending", "tip": tip}))

        def finish(_):
            self.full(tip=tip)

        with on_lock_poll(finish) as sleep:
            local_checks.wait_for_full(self.repository, 60, tip)
        self.assertEqual(sleep.call_args_list.count(mock.call(local_checks.LOCK_POLL_SECONDS)), 1)
        done = subprocess.run(command, capture_output=True, text=True, check=False)
        self.assertEqual((done.returncode, json.loads(done.stdout)["status"]), (0, "passed"))

    def test_setup_platform_changes_add_the_powershell_tests_when_available(self):
        first = self.publish()
        self.full()
        self.write("setup/a.ps1", "x\n")
        self.commit("feat: setup")
        self.publish()
        with mock.patch.object(local_checks, "powershell_available", return_value=True):
            result = self.full()
        self.assertEqual((result["status"], result["base"], result["powershell"]), ("passed", first, True))
        self.assertIn("--powershell", self.runs()[1]["args"])
        self.assertFalse(result["nativeTests"])

    def test_checks_that_know_the_native_tests_get_them_instead_of_the_powershell_option(self):
        self.write("scripts/run_checks.py", STUB_CHECKS + '\nOPTIONS = ("--native-tests",)\n')
        self.commit("chore: native checks")
        self.publish()
        with mock.patch.object(local_checks, "powershell_available", return_value=True):
            result = self.full()
        self.assertEqual((result["status"], result["nativeTests"], result["powershell"]), ("passed", True, False))
        [run] = self.runs()
        self.assertIn("--native-tests", run["args"])
        self.assertNotIn("--powershell", run["args"])

    def test_a_held_lock_skips_or_waits_and_a_stale_lock_is_taken(self):
        self.publish()
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("1\n", encoding="utf-8")
        self.assertEqual(self.full()["status"], "running")
        self.assertEqual(self.runs(), [])

        def release(_):
            lock.unlink()

        with on_lock_poll(release) as sleep:
            self.assertEqual(self.full(wait=True)["status"], "passed")
        self.assertEqual(sleep.call_args_list.count(mock.call(local_checks.LOCK_POLL_SECONDS)), 1)

        self.write("docs/a.md", "a\n")
        self.commit("docs: a")
        self.publish()
        lock.write_text("1\n", encoding="utf-8")
        old = lock.stat().st_mtime - local_checks.lock_stale_seconds() - 60
        os.utime(lock, (old, old))
        self.assertEqual(self.full()["status"], "passed")
        self.assertFalse(lock.exists())

    def test_a_stale_lock_taken_over_meanwhile_is_left_to_its_new_holder(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("1 1\n", encoding="utf-8")
        verdicts = []

        def taken_over(path):
            if not verdicts:
                path.write_text("2 2\n", encoding="utf-8")
            verdicts.append(path.read_text(encoding="utf-8"))
            return len(verdicts) > 1

        with mock.patch.object(local_checks, "_lock_is_live", side_effect=taken_over):
            self.assertIsNone(local_checks._acquire(lock, False))
        self.assertEqual(lock.read_text(encoding="utf-8"), "2 2\n")
        self.assertEqual(len(verdicts), 2)

    def test_a_stale_lock_is_not_removed_while_another_run_holds_the_removal_guard(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("1 1\n", encoding="utf-8")
        guard = lock.with_name(lock.name + local_checks.LOCK_GUARD_SUFFIX)
        guard.write_text("", encoding="utf-8")
        with mock.patch.object(local_checks, "_lock_is_live", return_value=False):
            self.assertIsNone(local_checks._acquire(lock, False))
            self.assertEqual(lock.read_text(encoding="utf-8"), "1 1\n")
            guard.unlink()
            token = local_checks._acquire(lock, False)
        self.assertEqual(lock.read_text(encoding="utf-8"), token + "\n")
        self.assertFalse(guard.exists())

    def test_a_removal_guard_left_by_a_dead_remover_is_cleared(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("1 1\n", encoding="utf-8")
        guard = lock.with_name(lock.name + local_checks.LOCK_GUARD_SUFFIX)
        guard.write_text("", encoding="utf-8")
        old = guard.stat().st_mtime - local_checks.LOCK_GUARD_STALE_SECONDS - 1
        os.utime(guard, (old, old))
        with mock.patch.object(local_checks, "_lock_is_live", return_value=False):
            self.assertIsNone(local_checks._acquire(lock, False))
            self.assertFalse(guard.exists())
            token = local_checks._acquire(lock, False)
        self.assertEqual(lock.read_text(encoding="utf-8"), token + "\n")

    def test_a_release_waits_for_the_removal_guard_and_then_removes_its_lock(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        token = local_checks._acquire(lock, False)
        guard = lock.with_name(lock.name + local_checks.LOCK_GUARD_SUFFIX)
        guard.write_text("", encoding="utf-8")

        def release_guard(_seconds):
            guard.unlink(missing_ok=True)

        with mock.patch.object(local_checks.time, "sleep", side_effect=release_guard) as sleep:
            local_checks._release(lock, token)
        sleep.assert_called_once_with(local_checks.LOCK_RELEASE_POLL_SECONDS)
        self.assertFalse(lock.exists())

    def test_a_stale_lock_that_cannot_be_removed_is_waited_on_without_spinning(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("1 1\n", encoding="utf-8")
        unlink = Path.unlink
        refused, sleeps = [], []

        def refuse_twice(path, *arguments, **options):
            if len(refused) < 2:
                refused.append(path)
                raise PermissionError(13, "in use", str(path))
            return unlink(path, *arguments, **options)

        with mock.patch.object(local_checks, "_lock_is_live", return_value=False), \
                mock.patch.object(Path, "unlink", refuse_twice):
            self.assertIsNone(local_checks._acquire(lock, False))
            with mock.patch.object(local_checks.time, "sleep", sleeps.append):
                token = local_checks._acquire(lock, True)
        self.assertEqual((refused, sleeps), ([lock, lock], [local_checks.LOCK_POLL_SECONDS]))
        self.assertEqual(lock.read_text(encoding="utf-8"), token + "\n")

    def test_a_lock_creation_denied_for_a_moment_is_retried_like_a_held_lock(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        open_file = os.open
        denied, sleeps = [], []

        def deny_once(path, *arguments, **options):
            if not denied:
                denied.append(path)
                raise PermissionError(13, "access denied", str(path))
            return open_file(path, *arguments, **options)

        with mock.patch.object(local_checks.os, "open", deny_once), mock.patch.object(local_checks.time, "sleep", sleeps.append):
            token = local_checks._acquire(lock, True)
        self.assertEqual((len(denied), sleeps), (1, [local_checks.LOCK_POLL_SECONDS]))
        self.assertEqual(lock.read_text(encoding="utf-8"), token + "\n")

    def test_a_lock_creation_denied_without_waiting_is_retried_briefly_then_raised(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        sleeps = []
        with mock.patch.object(local_checks.os, "open", side_effect=PermissionError(13, "access denied")), \
                mock.patch.object(local_checks.time, "sleep", sleeps.append):
            with self.assertRaises(PermissionError):
                local_checks._acquire(lock, False)
        self.assertEqual(sleeps, [local_checks.LOCK_DENIED_QUICK_SECONDS] * local_checks.LOCK_DENIED_QUICK_RETRIES)

    def test_denials_separated_by_a_held_lock_do_not_add_up(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        outcomes = iter([PermissionError(13, "denied"), FileExistsError()] * (local_checks.LOCK_DENIED_RETRIES + 1))
        open_file = os.open

        def scripted(path, *arguments, **options):
            try:
                raise next(outcomes)
            except StopIteration:
                return open_file(path, *arguments, **options)

        with mock.patch.object(local_checks.os, "open", scripted), mock.patch.object(local_checks.time, "sleep"), \
                mock.patch.object(Path, "read_bytes", side_effect=FileNotFoundError):
            token = local_checks._acquire(lock, True)
        self.assertEqual(lock.read_text(encoding="utf-8"), token + "\n")

    def test_a_lasting_lock_creation_denial_is_raised(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        with mock.patch.object(local_checks.os, "open", side_effect=PermissionError(13, "access denied")), \
                mock.patch.object(local_checks.time, "sleep"):
            with self.assertRaises(PermissionError):
                local_checks._acquire(lock, True)

    def test_an_unwritable_error_status_keeps_the_original_failure(self):
        self.publish()
        write_json = local_checks._write_json

        def refuse_error_status(path, value):
            if value.get("status") == "error":
                raise OSError("read-only")
            return write_json(path, value)

        with mock.patch.object(local_checks, "run_checks", side_effect=RuntimeError("boom")), \
                mock.patch.object(local_checks, "_write_json", refuse_error_status), \
                self.assertRaisesRegex(RuntimeError, "boom"):
            self.full()
        self.assertFalse((local_checks.state_root(self.repository) / local_checks.FULL_LOCK).exists())

    def test_an_unexpected_failure_ends_the_running_status(self):
        tip = self.publish()
        with mock.patch.object(local_checks, "run_checks", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
            self.full()
        result = local_checks.read_full(self.repository)
        self.assertEqual((result["status"], result["tip"], result["failure"]), ("error", tip, "RuntimeError: boom"))
        self.assertEqual(local_checks.tip_result(self.repository, tip)["status"], "error")
        self.assertFalse((local_checks.state_root(self.repository) / local_checks.FULL_LOCK).exists())

    def test_checks_that_cannot_run_are_reported_and_retried(self):
        (self.repository / "scripts" / "run_checks.py").unlink()
        tip = self.commit("chore: drop checks")
        self.publish()
        result = self.full()
        self.assertEqual((result["status"], result["tip"]), ("error", tip))
        with mock.patch.object(local_checks, "run_checks", wraps=local_checks.run_checks) as run:
            self.assertEqual(self.full()["status"], "error")
        run.assert_called_once()

    def test_a_lock_taken_over_is_left_to_its_new_holder(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        token = local_checks._acquire(lock, False)
        self.assertIsNone(local_checks._acquire(lock, False))
        lock.write_text("other\n", encoding="utf-8")
        local_checks._release(lock, token)
        self.assertTrue(lock.exists())
        local_checks._release(lock, "other")
        self.assertFalse(lock.exists())

    def test_a_lock_removal_refused_for_a_moment_is_retried(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        token = local_checks._acquire(lock, False)
        unlink = Path.unlink
        refused = []

        def refuse_once(path, *arguments, **options):
            if not refused:
                refused.append(path)
                raise PermissionError(13, "in use", str(path))
            return unlink(path, *arguments, **options)

        with mock.patch.object(local_checks, "LOCK_RELEASE_POLL_SECONDS", 0), mock.patch.object(Path, "unlink", refuse_once):
            local_checks._release(lock, token)
        self.assertEqual(refused, [lock])
        self.assertFalse(lock.exists())

    def test_a_lock_that_cannot_be_removed_is_left_to_the_next_run_without_failing(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        token = local_checks._acquire(lock, False)
        refused = mock.patch.object(Path, "unlink", side_effect=PermissionError(13, "in use"))
        stderr = io.StringIO()
        with mock.patch.object(local_checks, "LOCK_RELEASE_SECONDS", 0), refused, redirect_stderr(stderr):
            local_checks._release(lock, token)
        self.assertTrue(lock.exists())
        self.assertIn(f"{lock} could not be removed and is left to the next run", stderr.getvalue())

    def test_a_directory_at_the_lock_is_left_without_waiting_for_its_removal(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        lock.mkdir(parents=True)
        stderr = io.StringIO()
        with mock.patch.object(local_checks, "LOCK_RELEASE_SECONDS", 30), mock.patch.object(local_checks.time, "sleep") as sleep, redirect_stderr(stderr):
            local_checks._release(lock, "token")
        sleep.assert_not_called()
        self.assertIn(f"{lock} could not be removed and is left to the next run", stderr.getvalue())

    def test_a_lock_that_cannot_be_decoded_is_left_to_the_next_run_without_failing(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_bytes(b"\xff\xfe\x00bad")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            local_checks._release(lock, "token")
        self.assertTrue(lock.exists())
        self.assertIn(f"{lock} could not be removed and is left to the next run", stderr.getvalue())

    def test_a_full_run_outlasts_each_native_check_and_the_unit_test_minimum(self):
        for name in ("unit-tests", *run_checks.NATIVE_CHECKS):
            with self.subTest(name=name):
                longest = run_checks.longest_check_seconds(ROOT, [name])
                self.assertGreaterEqual(local_checks.full_timeout_seconds(), longest + local_checks.START_MARGIN_SECONDS)
        self.assertGreater(local_checks.START_MARGIN_SECONDS, 0)

    def test_a_longer_check_deadline_raises_the_run_limit_and_the_lock_age_together(self):
        self.addCleanup(local_checks.full_timeout_seconds.cache_clear)
        limits = []
        for deadline in (10_000, 50_000):
            local_checks.full_timeout_seconds.cache_clear()
            with mock.patch.object(run_checks, "check_deadline", return_value=deadline):
                limits.append((local_checks.full_timeout_seconds(), local_checks.lock_stale_seconds()))
        (short_run, short_lock), (long_run, long_lock) = limits
        self.assertEqual((long_run - short_run, long_lock - short_lock), (40_000, 40_000))
        self.assertGreater(short_lock, short_run)

    def test_the_lock_of_a_run_that_reaches_its_limit_is_still_live(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(f"{os.getpid()} {time.time_ns()}\n", encoding="utf-8")
        at_limit = lock.stat().st_mtime + local_checks.full_timeout_seconds()
        with mock.patch.object(local_checks.time, "time", return_value=at_limit):
            self.assertTrue(local_checks._lock_is_live(lock))

    def test_checks_that_outlive_the_timeout_are_killed_with_their_processes(self):
        REAL_TIME_CHECK_TIMEOUT = 5
        REAL_TIME_EXIT_DEADLINE = 10
        with socket.create_server(("127.0.0.1", 0)) as listener:
            descendant = (
                "import socket\n"
                f"with socket.create_connection({listener.getsockname()!r}) as connection:\n"
                "    connection.recv(1)\n"
            )
            self.write(
                "scripts/run_checks.py",
                "import subprocess, sys\n"
                f"subprocess.run([sys.executable, '-c', {descendant!r}])\n",
            )
            tip = self.commit("chore: hang")
            self.publish()
            with mock.patch.object(local_checks, "full_timeout_seconds", return_value=REAL_TIME_CHECK_TIMEOUT):
                result = self.full()
            listener.settimeout(REAL_TIME_EXIT_DEADLINE)
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(REAL_TIME_EXIT_DEADLINE)
                try:
                    received = connection.recv(1)
                except ConnectionResetError:
                    received = b""
                self.assertEqual(received, b"")

        self.assertEqual((result["status"], result["tip"]), ("error", tip))
        self.assertEqual(result["failure"], "scripts/run_checks.py timed out after 5 s and was killed with its processes")

    def test_a_report_still_held_after_the_timeout_leaves_the_timeout_message(self):
        held = []

        def outlive(command, **options):
            report = Path(command[4])
            report.write_text("{}", encoding="utf-8")
            held.append(report)
            raise subprocess.TimeoutExpired(command, options["timeout"])

        unlink = os.unlink

        def refuse(path, *arguments, **options):
            if Path(path).name == "report.json":
                raise PermissionError(13, "held by another process", str(path))
            return unlink(path, *arguments, **options)

        with mock.patch.object(local_checks, "run_bounded", side_effect=outlive), mock.patch.object(os, "unlink", refuse):
            code, report, failure = local_checks.run_checks(self.repository, None, [], timeout=5)
        for path in held:
            self.assertTrue(path.is_file())
            shutil.rmtree(path.parent)
        self.assertEqual((code, report, len(held)), (2, None, 1))
        self.assertEqual(failure, "scripts/run_checks.py timed out after 5 s and was killed with its processes")

    def test_a_lock_whose_holder_no_longer_runs_is_taken_at_once(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(f"{os.getpid()} {time.time_ns()}\n", encoding="utf-8")
        self.assertTrue(local_checks._lock_is_live(lock))
        self.assertIsNone(local_checks._acquire(lock, False))
        holder = subprocess.Popen([sys.executable, "-c", "pass"])
        holder.wait()
        lock.write_text(f"{holder.pid} {time.time_ns()}\n", encoding="utf-8")
        self.assertFalse(local_checks._lock_is_live(lock))
        token = local_checks._acquire(lock, False)
        self.assertEqual(token.split()[0], str(os.getpid()))

    @unittest.skipUnless(os.name == "nt", "process creation times are read on Windows only")
    def test_a_lock_token_older_than_its_process_names_a_reused_pid(self):
        lock = local_checks.state_root(self.repository) / local_checks.FULL_LOCK
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(f"{os.getpid()} 0\n", encoding="utf-8")
        self.assertFalse(local_checks._lock_is_live(lock))

    def test_a_missing_remote_branch_is_skipped(self):
        self.assertEqual(self.full()["status"], "skipped")
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--repository", str(self.repository), "status", "--wait", "1"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual((completed.returncode, json.loads(completed.stdout)["status"]), (0, "never-run"))

    def test_the_state_lives_in_the_git_common_directory(self):
        self.assertEqual(
            local_checks.state_root(self.repository),
            (self.repository / ".git" / local_checks.STATE_DIRECTORY).resolve(),
        )
        worktree = Path(self.temporary.name) / "worktree"
        git(self.repository, "worktree", "add", "--quiet", "--detach", str(worktree), "HEAD")
        self.addCleanup(shutil.rmtree, worktree, True)
        self.assertEqual(local_checks.state_root(worktree), local_checks.state_root(self.repository))


class ProcessRunningTests(unittest.TestCase):
    @unittest.skipUnless(Path("/proc/self/stat").exists(), "needs /proc")
    def test_a_killed_process_not_yet_reaped_has_ended(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(child.wait)
        self.assertTrue(local_checks._process_running(child.pid, time.time_ns()))
        child.kill()
        deadline = time.monotonic() + 10
        while "Z" not in Path(f"/proc/{child.pid}/stat").read_text(encoding="utf-8").rpartition(")")[2].split()[:1]:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        self.assertFalse(local_checks._process_running(child.pid, time.time_ns()))

    def posix_process_started(self, started_ns):
        return (
            mock.patch.object(machine_lock.os, "name", "posix"),
            mock.patch.object(machine_lock, "_process_exists", return_value=True),
            mock.patch.object(machine_lock, "process_started_ns", return_value=started_ns),
        )

    def fresh_lock(self, token_ns):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        lock = Path(temporary.name) / "full.lock"
        lock.write_text(f"4242 {token_ns}\n", encoding="utf-8")
        return lock

    def test_a_posix_pid_reused_after_the_token_does_not_hold_the_lock(self):
        token_ns = time.time_ns() - 60 * 10**9
        lock = self.fresh_lock(token_ns)
        patches = self.posix_process_started(token_ns + 30 * 10**9)
        with patches[0], patches[1], patches[2]:
            self.assertFalse(local_checks._process_running(4242, token_ns))
            self.assertFalse(local_checks._lock_is_live(lock))

    def test_the_posix_process_that_wrote_the_token_holds_the_lock(self):
        token_ns = time.time_ns() - 60 * 10**9
        lock = self.fresh_lock(token_ns)
        patches = self.posix_process_started(token_ns - 10**9)
        with patches[0], patches[1], patches[2]:
            self.assertTrue(local_checks._process_running(4242, token_ns))
            self.assertTrue(local_checks._lock_is_live(lock))


class ChildEnvironmentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.native = self.root / "System32" / "WindowsPowerShell" / "v1.0" / "Modules"
        self.native.mkdir(parents=True)

    def test_windows_native_modules_are_first_once_without_changing_the_caller(self):
        inherited = os.pathsep.join(["core-modules", str(self.native), "user-modules", str(self.native)])
        values = {"SystemRoot": str(self.root), "PSModulePath": inherited, "GIT_DIR": "hook", "KEEP": "value"}
        with mock.patch.object(local_checks.sys, "platform", "win32"), mock.patch.dict(os.environ, values, clear=True):
            before = dict(os.environ)
            environment = local_checks.child_environment()
            self.assertEqual(dict(os.environ), before)
        self.assertEqual(environment["PSModulePath"].split(os.pathsep), [str(self.native), "core-modules", "user-modules"])
        self.assertEqual(environment["KEEP"], "value")
        self.assertNotIn("GIT_DIR", environment)
        self.assertEqual(sum(key.upper() == "PSMODULEPATH" for key in environment), 1)

    def test_windows_without_a_module_path_uses_the_installed_native_modules(self):
        with mock.patch.object(local_checks.sys, "platform", "win32"), mock.patch.dict(os.environ, {"SystemRoot": str(self.root)}, clear=True):
            self.assertEqual(local_checks.child_environment()["PSModulePath"], str(self.native))

    def test_non_windows_keeps_the_inherited_module_path(self):
        values = {"SystemRoot": str(self.root), "PSModulePath": "inherited", "GIT_WORK_TREE": "hook"}
        with mock.patch.object(local_checks.sys, "platform", "linux"), mock.patch.dict(os.environ, values, clear=True):
            expected = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
            self.assertEqual(local_checks.child_environment(), expected)

    def test_missing_system_root_keeps_the_inherited_module_path(self):
        with mock.patch.object(local_checks.sys, "platform", "win32"), mock.patch.dict(os.environ, {"PSModulePath": "inherited"}, clear=True):
            self.assertEqual(local_checks.child_environment(), dict(os.environ))

    def test_missing_native_modules_keeps_the_inherited_module_path(self):
        values = {"SystemRoot": str(self.root / "missing"), "PSModulePath": "inherited"}
        with mock.patch.object(local_checks.sys, "platform", "win32"), mock.patch.dict(os.environ, values, clear=True):
            self.assertEqual(local_checks.child_environment(), dict(os.environ))


class BackgroundTests(unittest.TestCase):
    def test_a_background_run_is_detached_from_the_caller(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(local_checks.subprocess, "Popen") as popen:
            local_checks.start_background(Path(directory), ["full", "--tip", "abc"])
        popen.assert_called_once()
        command = popen.call_args.args[0]
        self.assertEqual(command[-3:], ["full", "--tip", "abc"])
        self.assertEqual(command[2:4], ["--repository", directory])
        for stream in ("stdin", "stdout", "stderr"):
            self.assertEqual(popen.call_args.kwargs[stream], subprocess.DEVNULL)
        self.assertNotIn("GIT_DIR", popen.call_args.kwargs["env"])


if __name__ == "__main__":
    unittest.main()
