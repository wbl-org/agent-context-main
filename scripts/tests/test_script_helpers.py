from __future__ import annotations

import ast
import errno
import json
import os
import re
import runpy
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import evidence_store
import review_approval
import script_helpers
from repository_identity import LOGS_ROOT_VARIABLE, REPOSITORY_PATTERN
from scripts.tests.support import git


class Failure(RuntimeError):
    pass


class ScriptHelpersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.directory = tempfile.TemporaryDirectory()
        cls.repository = Path(cls.directory.name)
        git(cls.repository, "init", "-q", "-b", "main")
        git(cls.repository, "config", "user.name", "Test")
        git(cls.repository, "config", "user.email", "test@example.com")
        git(cls.repository, "config", "commit.gpgsign", "false")
        git(cls.repository, "commit", "-q", "--allow-empty", "-m", "first")
        cls.first = git(cls.repository, "rev-parse", "HEAD")
        git(cls.repository, "commit", "-q", "--allow-empty", "-m", "second")
        cls.second = git(cls.repository, "rev-parse", "HEAD")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.directory.cleanup()

    def test_utc_timestamp_and_text(self):
        self.assertRegex(script_helpers.utc_timestamp(), r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertTrue(script_helpers.has_text(" x "))
        self.assertFalse(script_helpers.has_text("  "))
        self.assertFalse(script_helpers.has_text(3))

    def test_run_git_raises_the_caller_error_with_the_arguments(self):
        with self.assertRaisesRegex(Failure, r"^git rev-parse --verify missing failed: "):
            script_helpers.run_git(self.repository, "rev-parse", "--verify", "missing", error=Failure)
        completed = script_helpers.run_git(self.repository, "rev-parse", "--verify", "missing", check=False)
        self.assertNotEqual(completed.returncode, 0)
        allowed = script_helpers.run_git(self.repository, "merge-base", "--is-ancestor", self.second, self.first, allowed=(0, 1))
        self.assertEqual(allowed.returncode, 1)
        self.assertEqual(script_helpers.git_output(self.repository, "rev-parse", "HEAD").strip(), self.second)

    def test_run_git_without_git_raises_the_caller_error(self):
        with mock.patch.object(script_helpers.subprocess, "Popen", side_effect=FileNotFoundError("git")):
            with self.assertRaisesRegex(Failure, r"^git status failed: git$"):
                script_helpers.run_git(self.repository, "status", error=Failure)

    def test_bounded_command_keeps_text_output(self):
        completed = script_helpers.run_bounded([
            sys.executable, "-c",
            "import sys; sys.stdout.buffer.write(b'one\\r\\ntwo\\r'); sys.stderr.buffer.write(b'error\\r\\n'); sys.exit(3)",
        ])
        self.assertEqual(completed.stdout, "one\ntwo\n")
        self.assertEqual(completed.stderr, "error\n")
        self.assertEqual(completed.returncode, 3)

    def test_bounded_command_preserves_binary_input_output_and_cwd(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = b"a\r\nb\x00\xff"
            result = script_helpers.run_bounded([
                sys.executable, "-c", "import os, sys; sys.stdout.buffer.write(sys.stdin.buffer.read()); print(os.getcwd(), file=sys.stderr)",
            ], input_data=payload, cwd=directory, binary=True)
            self.assertEqual(result.stdout, payload)
            self.assertEqual(Path(result.stderr.decode().strip()).resolve(), Path(directory).resolve())
            self.assertEqual(result.returncode, 0)

    def test_bounded_command_spools_binary_output_for_caller(self):
        with tempfile.TemporaryFile() as stream:
            result = script_helpers.run_bounded([
                sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())",
            ], input_data=b"a\r\nb\x00", binary=True, stdout_file=stream)
            self.assertIsNone(result.stdout)
            self.assertEqual(result.returncode, 0)
            stream.seek(0)
            self.assertEqual(stream.read(), b"a\r\nb\x00")

    def test_windows_git_images_accept_verified_exec_directory_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wrapper = root / "cmd" / "git.exe"
            installed = root / "mingw64" / "bin" / "git.exe"
            internal = root / "mingw64" / "libexec" / "git-core" / "git.exe"
            unrelated = root / "unrelated" / "libexec" / "git-core" / "git.exe"
            for executable, content in ((wrapper, b"wrapper"), (installed, b"real git"),
                                        (internal, b"real git"), (unrelated, b"real git")):
                executable.parent.mkdir(parents=True, exist_ok=True)
                executable.write_bytes(content)

            def normalize(executable):
                return os.path.normcase(str(executable))

            for entry in (wrapper, installed):
                with self.subTest(entry=entry), mock.patch.object(
                    script_helpers.shutil, "which", return_value=str(entry)
                ):
                    images = script_helpers._git_windows_images(["git", "status"], None)
                    self.assertIn(normalize(installed), images)
                    self.assertIn(normalize(internal), images)
                    self.assertNotIn(normalize(unrelated), images)

            # Even a same-size git.exe in the expected directory is rejected
            # when it is not the installed executable.
            internal.write_bytes(b"fake git")
            with mock.patch.object(script_helpers.shutil, "which", return_value=str(wrapper)):
                images = script_helpers._git_windows_images(["git", "status"], None)
            self.assertNotIn(normalize(internal), images)

    def test_windows_git_images_compare_each_installation_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wrapper = root / "cmd" / "git.exe"
            installed = root / "mingw64" / "bin" / "git.exe"
            other = root / "other" / "mingw64" / "bin" / "git.exe"
            for executable in (wrapper, installed, other):
                executable.parent.mkdir(parents=True, exist_ok=True)
                executable.write_bytes(b"git")
            for entry, expected in (("git", 1), (str(wrapper), 1), (str(installed), 1), (str(other), 2)):
                with self.subTest(entry=entry), mock.patch.object(
                    script_helpers.shutil, "which", side_effect=lambda name, **kwargs: str(wrapper) if name == "git" else name
                ), mock.patch.object(script_helpers, "_same_git_executable", return_value=False) as compare:
                    script_helpers._git_windows_images([entry, "status"], None)
                    self.assertEqual(compare.call_count, expected)

    def test_windows_git_images_accept_exec_directory_hard_link(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            installed = root / "mingw64" / "bin" / "git.exe"
            internal = root / "mingw64" / "libexec" / "git-core" / "git.exe"
            installed.parent.mkdir(parents=True)
            internal.parent.mkdir(parents=True)
            installed.write_bytes(b"git executable")
            try:
                os.link(installed, internal)
            except OSError as exc:
                self.skipTest(f"hard links unavailable: {exc}")
            with mock.patch.object(script_helpers.shutil, "which", return_value=str(installed)):
                images = script_helpers._git_windows_images(["git", "status"], None)
            self.assertIn(os.path.normcase(str(internal)), images)

    def test_fsmonitor_service_arguments_are_exact(self):
        arguments = ["git.exe", "fsmonitor--daemon", "run", "--detach", "--ipc-threads=8"]
        self.assertTrue(script_helpers._is_fsmonitor_daemon_arguments(arguments))
        for invalid in (arguments[:-1], arguments + ["extra"],
                        ["git.exe", "fsmonitor--daemon", "run", "--ipc-threads=8"],
                        ["git.exe", "fsmonitor--daemon", "start", "--detach", "--ipc-threads=8"],
                        ["git.exe", "fsmonitor--daemon", "run", "--detach", "--ipc-threads=invalid"]):
            self.assertFalse(script_helpers._is_fsmonitor_daemon_arguments(invalid))

    def test_windows_job_does_not_release_ordinary_or_unverified_members(self):
        job = object.__new__(script_helpers._WindowsJob)
        job.configure = mock.Mock()
        job.git_images = {"git.exe"}
        job._process_ids = mock.Mock(return_value={10, 20})
        job._detached_git_image = mock.Mock(side_effect=lambda pid: "git.exe" if pid == 10 else None)
        deadline = time.monotonic() + 10
        self.assertFalse(job._release_detached_git(["git"], 10, deadline))
        job.configure.assert_not_called()
        job._detached_git_image = mock.Mock(return_value="git.exe")
        job._process_ids = mock.Mock(side_effect=[{10}, {10, 20}])
        self.assertFalse(job._release_detached_git(["git"], 10, deadline))
        job.configure.assert_not_called()

    def test_windows_job_does_not_release_after_identity_verification_expires(self):
        job = object.__new__(script_helpers._WindowsJob)
        job.configure = mock.Mock()
        job.limits = mock.Mock()
        job.limits.BasicLimitInformation.LimitFlags = 0x2800
        job.git_images = None
        job._active = mock.Mock(return_value=True)
        job._process_ids = mock.Mock(return_value={10})
        job._detached_git_image = mock.Mock(return_value="git.exe")
        clock = [0.0]

        def resolve(command, timeout, deadline):
            self.assertLess(clock[0], deadline)
            clock[0] = deadline + 1
            return {"git.exe"}

        job._resolve_git_images = mock.Mock(side_effect=resolve)
        with mock.patch.object(script_helpers.time, "monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises(subprocess.TimeoutExpired):
                job.wait(["git"], 1, 1, preserve_fsmonitor=True)
        job.configure.assert_not_called()
        self.assertEqual(job.limits.BasicLimitInformation.LimitFlags, 0x2800)

    def test_windows_git_identity_worker_request_contains_only_hint_and_path(self):
        job = object.__new__(script_helpers._WindowsJob)
        job.env = {"Path": "search-path", "TOKEN": "unrelated-secret"}
        explicit = str(Path("installation") / "bin" / "git.exe")
        for original, hint in (([explicit, "status", "secret-argument"], [explicit]),
                               (["python", "secret-argument"], []),
                               ("git status secret-argument", [])):
            with self.subTest(original=original):
                job.command = original

                def launch(command, **options):
                    self.assertEqual(json.load(options["stdin"]), [hint, {"PATH": "search-path"}])
                    options["stdout"].write(b"[]")
                    return mock.Mock(returncode=0)

                job._launch_member = mock.Mock(side_effect=launch)
                self.assertEqual(job._resolve_git_images(original, 10, time.monotonic() + 10), set())
                job._launch_member.assert_called_once()

    def test_windows_git_identity_worker_distinguishes_failure_from_empty_result(self):
        for code, response, expected in (
                (7, b"[]", "exited unsuccessfully"),
                (0, b"secret-invalid-json", "invalid response"),
                (0, b'{"images": []}', "invalid response"),
                (0, b'["git.exe", 1]', "invalid response"),
                (0, b'[""]', "invalid response"),
                (0, b"[]", None)):
            with self.subTest(code=code, response=response):
                job = object.__new__(script_helpers._WindowsJob)
                job.command = ["git", "status"]
                job.env = None
                job.git_images = None
                job.configure = mock.Mock()
                job._process_ids = mock.Mock(return_value={10})
                job._detached_git_image = mock.Mock(return_value="git.exe")

                def launch(command, **options):
                    options["stdout"].write(response)
                    return mock.Mock(returncode=code)

                job._launch_member = mock.Mock(side_effect=launch)
                deadline = time.monotonic() + 10
                if expected:
                    with self.assertRaisesRegex(script_helpers.GitImageVerificationError, expected):
                        job._release_detached_git(job.command, 10, deadline)
                    self.assertIsNone(job.git_images)
                else:
                    self.assertFalse(job._release_detached_git(job.command, 10, deadline))
                    self.assertEqual(job.git_images, set())
                    self.assertFalse(job._release_detached_git(job.command, 10, deadline))
                job.configure.assert_not_called()
                job._launch_member.assert_called_once()

    def test_windows_git_identity_failure_preserves_callers_error(self):
        failure = script_helpers.GitImageVerificationError("Windows Git identity verifier returned an invalid response")
        with mock.patch.object(script_helpers, "run_bounded", side_effect=failure):
            with self.assertRaisesRegex(Failure, "identity verifier returned an invalid response"):
                script_helpers.run_git(self.repository, "status", error=Failure, check=False)

    def test_windows_git_identity_worker_propagates_unconfirmed_launch_cleanup(self):
        job = object.__new__(script_helpers._WindowsJob)
        job.env = None
        job.command = ["git", "status"]
        failure = script_helpers.ProcessTreeCleanupError("worker cleanup failed")
        job._launch_member = mock.Mock(side_effect=failure)
        with self.assertRaises(script_helpers.ProcessTreeCleanupError) as caught:
            job._resolve_git_images(job.command, 5, time.monotonic() + 5)
        self.assertIs(caught.exception, failure)

    @unittest.skipUnless(os.name == "nt", "Windows job cancellation")
    def test_windows_rejected_termination_accepts_a_job_that_has_exited(self):
        with script_helpers._WindowsJob() as job:
            process = job.launch(
                [sys.executable, "-c", "pass"],
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
            )
            self.assertEqual(process.wait(timeout=5), 0)
            with mock.patch.object(job, "terminate", return_value=False):
                job.cancel(process)
            self.assertFalse(job._active())

    @unittest.skipUnless(os.name == "nt", "Windows process resume")
    def test_windows_job_starts_a_command_without_listing_the_system_threads(self):
        with script_helpers._WindowsJob() as job, \
                mock.patch.object(job, "snapshot", side_effect=AssertionError("threads listed")):
            process = job.launch([sys.executable, "-c", "raise SystemExit(7)"], creationflags=0)
            self.assertEqual(process.wait(timeout=30), 7)

    @unittest.skipUnless(os.name == "nt", "Windows process resume")
    def test_windows_job_lists_the_threads_when_the_process_cannot_be_resumed_as_a_whole(self):
        for resume in (None, mock.Mock(return_value=-1073741822)):
            with self.subTest(resume=resume), script_helpers._WindowsJob() as job:
                job.resume_process = resume
                with mock.patch.object(job, "snapshot", wraps=job.snapshot) as snapshot:
                    process = job.launch([sys.executable, "-c", "raise SystemExit(7)"], creationflags=0)
                    self.assertEqual(process.wait(timeout=30), 7)
                snapshot.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows process breakaway")
    def test_bounded_windows_job_can_disallow_process_breakaway(self):
        attempt = (
            "import subprocess, sys\n"
            "try:\n"
            "    child = subprocess.Popen([sys.executable, '-c', 'pass'], "
            "creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB)\n"
            "except PermissionError as error:\n"
            "    print(error.winerror)\n"
            "else:\n"
            "    child.wait()\n"
        )
        result = script_helpers.run_bounded(
            [sys.executable, "-c", attempt], timeout=5, allow_windows_breakaway=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "5")

    @unittest.skipUnless(os.name == "nt", "Windows job assignment")
    def test_windows_failed_assignment_with_unconfirmed_reap_is_cleanup_error(self):
        command = ["fixture"]
        process = mock.Mock(pid=123)
        process.wait.side_effect = subprocess.TimeoutExpired(command, 5)
        with script_helpers._WindowsJob() as job:
            with (
                mock.patch.object(script_helpers, "_start_process", return_value=process),
                mock.patch.object(job, "assign", return_value=False),
                mock.patch.object(job, "open_process", return_value=42),
                mock.patch.object(job, "close_handle"),
                self.assertRaises(script_helpers.ProcessTreeCleanupError),
            ):
                job.launch(command, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        process.kill.assert_called_once_with()

    @unittest.skipUnless(os.name == "nt", "Windows job cancellation")
    def test_windows_failed_git_identity_worker_cancels_job_without_release(self):
        command = [sys.executable, "-c", "import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])"]
        original = script_helpers._WindowsJob.cancel
        for worker_code, expected in (("raise SystemExit(7)", "exited unsuccessfully"),
                                      ("print('secret-invalid-json')", "invalid response")):
            with self.subTest(worker_code=worker_code):
                cancelled = []

                def cancel(job, process):
                    self.assertEqual(job.limits.BasicLimitInformation.LimitFlags, 0x2800)
                    original(job, process)
                    self.assertFalse(job._active())
                    cancelled.append(True)

                with mock.patch.object(script_helpers, "_GIT_IMAGE_WORKER", worker_code), \
                        mock.patch.object(script_helpers._WindowsJob, "_detached_git_image", return_value="git.exe"), \
                        mock.patch.object(script_helpers._WindowsJob, "cancel", cancel):
                    with self.assertRaisesRegex(script_helpers.GitImageVerificationError, expected) as failure:
                        script_helpers.run_bounded(command, timeout=15)
                self.assertNotIn("secret-invalid-json", str(failure.exception))
                self.assertEqual(cancelled, [True])

    @unittest.skipUnless(os.name == "nt", "Windows job cancellation")
    def test_windows_stalled_git_identity_worker_is_cancelled_with_job(self):
        command = [sys.executable, "-c", "import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])"]
        launched = []
        original = script_helpers._WindowsJob._launch_member

        def track(job, command, **options):
            process = original(job, command, **options)
            launched.append(process)
            return process

        with mock.patch.object(script_helpers, "_GIT_IMAGE_WORKER", "import time; time.sleep(60)"), \
                mock.patch.object(script_helpers._WindowsJob, "_detached_git_image", return_value="git.exe"), \
                mock.patch.object(script_helpers._WindowsJob, "_launch_member", track):
            with self.assertRaises(subprocess.TimeoutExpired) as expired:
                script_helpers.run_bounded(command, timeout=5)
        self.assertEqual(expired.exception.cmd, command)
        self.assertEqual(len(launched), 2)
        real_time_process_exit = 5
        for process in launched:
            process.wait(timeout=real_time_process_exit)

    @unittest.skipUnless(os.name == "nt", "Git for Windows fsmonitor")
    def test_windows_cold_fsmonitor_survives_bounded_git_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def run(*args, check=True):
                return script_helpers.run_git(root, *args, timeout=30, check=check)

            run("init", "-q")
            run("config", "core.fsmonitor", "false")
            run("config", "user.name", "Test")
            run("config", "user.email", "test@example.com")
            run("config", "commit.gpgsign", "false")
            (root / "tracked.txt").write_text("before", encoding="utf-8")
            run("add", "tracked.txt")
            run("commit", "-qm", "initial")
            try:
                run("fsmonitor--daemon", "stop", check=False)
                run("config", "core.fsmonitor", "true")
                self.assertNotEqual(run("fsmonitor--daemon", "status", check=False).returncode, 0)
                completed = run("status", "--porcelain")
                self.assertEqual(completed.stdout.strip(), "")
                self.assertEqual(run("fsmonitor--daemon", "status").returncode, 0)
                (root / "new.txt").write_text("after", encoding="utf-8")
                self.assertIn("?? new.txt", run("status", "--porcelain").stdout)
                self.assertEqual(run("fsmonitor--daemon", "status").returncode, 0)

                # An outer non-Git command must wait for its ordinary child
                # even if a nested Git invocation launches a detached daemon.
                run("fsmonitor--daemon", "stop")
                nested_git = ["git", "-C", str(root), "status", "--porcelain"]
                late_child = "import time; time.sleep(0.3); print('late output', flush=True)"
                parent = (
                    "import subprocess, sys; "
                    f"subprocess.run({nested_git!r}, check=True, timeout=20); "
                    f"subprocess.Popen([sys.executable, '-c', {late_child!r}])"
                )
                mixed = script_helpers.run_bounded([sys.executable, "-c", parent], timeout=30)
                self.assertEqual(mixed.returncode, 0, mixed.stderr)
                self.assertIn("late output", mixed.stdout)
                self.assertEqual(run("fsmonitor--daemon", "status").returncode, 0)
            finally:
                run("fsmonitor--daemon", "stop", check=False)
                self.assertNotEqual(run("fsmonitor--daemon", "status", check=False).returncode, 0)

    def test_bounded_command_terminates_a_real_descendant(self):
        self._assert_bounded_descendant_stops(nested=False)

    @unittest.skipUnless(os.name == "posix", "nested POSIX process groups")
    def test_outer_timeout_terminates_a_nested_bounded_runner(self):
        self._assert_bounded_descendant_stops(nested=True)

    @unittest.skipUnless(os.name == "posix", "nested POSIX process groups")
    def test_failed_nested_launch_does_not_prevent_outer_cancellation(self):
        self._assert_bounded_descendant_stops(nested=True, failed_launch=True)

    @unittest.skipUnless(os.name == "posix", "nested POSIX process groups")
    def test_inner_timeout_preserves_outer_supervisor(self):
        parent = (
            f"import sys, subprocess; sys.path.insert(0, {str(ROOT / 'scripts')!r}); "
            "from script_helpers import run_bounded\n"
            "try:\n"
            "    run_bounded([sys.executable, '-c', 'import time; time.sleep(60)'], timeout=0.2)\n"
            "except subprocess.TimeoutExpired:\n"
            "    print('inner expired')\n"
        )
        completed = script_helpers.run_bounded([sys.executable, "-c", parent], timeout=10)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "inner expired")

    def _assert_descendant_connection_closed(self, connection: socket.socket) -> None:
        try:
            self.assertEqual(connection.recv(1), b"")
        except ConnectionResetError as exc:
            if os.name != "nt" or exc.winerror != errno.WSAECONNRESET:
                raise

    def _assert_bounded_descendant_stops(self, *, nested: bool, failed_launch: bool = False):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(30)
            child = (
                "import socket; "
                f"s = socket.create_connection(('127.0.0.1', {listener.getsockname()[1]})); "
                "s.sendall(b'x'); s.recv(1)"
            )
            if nested:
                parent = (
                    f"import sys; sys.path.insert(0, {str(ROOT / 'scripts')!r}); "
                    "from script_helpers import run_bounded\n"
                    + ("try:\n    run_bounded(['/nonexistent/ac-test-command'])\nexcept FileNotFoundError:\n    pass\n" if failed_launch else "")
                    + f"run_bounded([sys.executable, '-c', {child!r}], timeout=30)"
                )
            else:
                parent = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {child!r}]).wait()"
            command = [sys.executable, "-c", parent]
            original_popen = subprocess.Popen
            connections = []
            readiness_errors = []

            def ready_popen(arguments, **kwargs):
                process = original_popen(arguments, **kwargs)
                if arguments == command:
                    original_wait = process.wait

                    def ready_wait(timeout=None):
                        # The registry must be unlocked before the nested runner launches.
                        if timeout == 0.2 and not connections:
                            try:
                                connection, _ = listener.accept()
                                connections.append(connection)
                                connection.settimeout(5)
                                self.assertEqual(connection.recv(1), b"x")
                            except BaseException as exc:
                                readiness_errors.append(exc)
                                raise subprocess.TimeoutExpired(arguments, timeout) from exc
                        return original_wait(timeout=timeout)

                    process.wait = ready_wait
                return process

            try:
                with mock.patch.object(script_helpers.subprocess, "Popen", side_effect=ready_popen):
                    with self.assertRaises(subprocess.TimeoutExpired):
                        script_helpers.run_bounded(command, timeout=0.2)
                if readiness_errors:
                    raise readiness_errors[0]
                self._assert_descendant_connection_closed(connections[0])
            finally:
                for connection in connections:
                    connection.close()

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux process-table polling")
    def test_registered_group_poll_shares_one_process_table_walk(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            for pid, group in ((101, 101), (102, 102)):
                entry = proc / str(pid)
                entry.mkdir()
                (entry / "stat").write_text(f"{pid} (test process) Z 1 {group} 1", encoding="utf-8")
            with mock.patch.object(script_helpers, "Path", return_value=proc) as proc_path, \
                    mock.patch.object(script_helpers.os, "killpg"):
                self.assertFalse(script_helpers._groups_active([101, 102]))
                proc_path.assert_called_once_with("/proc")

            (proc / "102" / "stat").write_text("102 (live process) S 1 102 1", encoding="utf-8")
            with mock.patch.object(script_helpers, "Path", return_value=proc), \
                    mock.patch.object(script_helpers.os, "killpg"):
                self.assertTrue(script_helpers._groups_active([101, 102]))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux process-table polling")
    def test_registered_group_poll_remains_conservative_for_unseen_members(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            with mock.patch.object(script_helpers, "Path", return_value=proc), \
                    mock.patch.object(script_helpers.os, "killpg") as killpg:
                self.assertTrue(script_helpers._groups_active([101]))
                self.assertEqual(killpg.call_args_list, [mock.call(101, 0), mock.call(101, 0)])
            with mock.patch.object(script_helpers, "Path", return_value=proc), \
                    mock.patch.object(script_helpers.os, "killpg", side_effect=[None, ProcessLookupError]):
                self.assertFalse(script_helpers._groups_active([101]))

    def test_early_parent_exit_still_collects_descendant_output(self):
        child = "import sys, time; time.sleep(0.3); print('late stdout'); print('late stderr', file=sys.stderr)"
        parent = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {child!r}])"
        completed = script_helpers.run_captured([sys.executable, "-c", parent], timeout=10, text=True)
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(completed.stdout, "late stdout\n")
        self.assertEqual(completed.stderr, "late stderr\n")

    def test_early_parent_exit_cancels_live_descendant_at_deadline(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(10)
            child = (
                "import socket, sys; "
                f"s = socket.create_connection(('127.0.0.1', {listener.getsockname()[1]})); "
                "print('child output', flush=True); s.sendall(b'x'); s.recv(1)"
            )
            parent = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {child!r}])"
            command = [sys.executable, "-c", parent]
            original_popen = subprocess.Popen
            connections = []

            def ready_popen(arguments, **kwargs):
                process = original_popen(arguments, **kwargs)
                if arguments == command:
                    original_wait = process.wait

                    def ready_wait(timeout=None):
                        code = original_wait(timeout=timeout)
                        if not connections:
                            connection, _ = listener.accept()
                            connections.append(connection)
                            connection.settimeout(5)
                            self.assertEqual(connection.recv(1), b"x")
                        return code

                    process.wait = ready_wait
                return process

            try:
                with mock.patch.object(script_helpers.subprocess, "Popen", side_effect=ready_popen):
                    with self.assertRaises(subprocess.TimeoutExpired):
                        script_helpers.run_captured(command, timeout=2)
                self._assert_descendant_connection_closed(connections[0])
            finally:
                for connection in connections:
                    connection.close()

    def test_capture_adapter_preserves_decoding_bytes_and_check(self):
        command = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'a\\r\\nb\\xff'); sys.exit(7)"]
        raw = script_helpers.run_captured(command, timeout=10)
        self.assertEqual(raw.stdout, b"a\r\nb\xff")
        text = script_helpers.run_captured(command, encoding="utf-8", errors="replace", timeout=10)
        self.assertEqual(text.stdout, "a\nb\ufffd")
        with self.assertRaises(UnicodeDecodeError):
            script_helpers.run_captured(command, encoding="utf-8", timeout=10)
        with self.assertRaises(subprocess.CalledProcessError):
            script_helpers.run_captured(command, timeout=10, check=True)

    def test_eslint_caller_bounds_inherited_output_descendant(self):
        import importlib.util

        path = ROOT / ".agents" / "skills" / "implementation-tester" / "scripts" / "eslint_changed_files.py"
        spec = importlib.util.spec_from_file_location("bounded_eslint_test", path)
        eslint = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(eslint)
        with socket.socket() as listener, tempfile.TemporaryDirectory() as directory:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(15)
            child = (
                "import socket, sys; "
                f"s = socket.create_connection(('127.0.0.1', {listener.getsockname()[1]})); "
                "print('child stdout', flush=True); print('child stderr', file=sys.stderr, flush=True); "
                "s.sendall(b'x'); s.recv(1)"
            )
            script = Path(directory) / "eslint.py"
            script.write_text(
                f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {child!r}]).wait()",
                encoding="utf-8",
            )
            connections = []
            original_popen = subprocess.Popen

            def ready_popen(arguments, **kwargs):
                process = original_popen(arguments, **kwargs)
                if arguments[:2] == [sys.executable, str(script)]:
                    original_wait = process.wait

                    def wait(timeout=None):
                        if not connections:
                            connection, _ = listener.accept()
                            connections.append(connection)
                            connection.settimeout(5)
                            self.assertEqual(connection.recv(1), b"x")
                        return original_wait(timeout=timeout)

                    process.wait = wait
                return process

            def short_budget(command, **kwargs):
                return script_helpers.run_captured(command, **{**kwargs, "timeout": 0.2})

            try:
                with mock.patch.object(eslint, "run_captured", side_effect=short_budget), \
                        mock.patch.object(script_helpers.subprocess, "Popen", side_effect=ready_popen):
                    code, stdout, stderr = eslint.run_eslint(sys.executable, script, Path(directory), ["file.js"])
                self.assertEqual(code, 124)
                self.assertEqual(stdout, "")
                self.assertIn("timed out", stderr)
                self._assert_descendant_connection_closed(connections[0])
            finally:
                for connection in connections:
                    connection.close()

    def test_standalone_callers_fail_closed_on_command_timeout(self):
        import check_repository_context
        import learning_loop
        import pr_change_inventory
        import scan_sensitive_content
        import verify_head_freshness
        import verify_skill_sync

        expired = subprocess.TimeoutExpired(["git"], 120)
        with mock.patch.object(check_repository_context, "run_bounded", side_effect=expired):
            with self.assertRaises(check_repository_context.SourceError) as caught:
                check_repository_context.run_command(["gh", "api", "user"])
            self.assertFalse(caught.exception.not_found)
        with mock.patch.object(learning_loop, "run_bounded", side_effect=expired):
            with self.assertRaises(learning_loop.LoopError):
                learning_loop.trailer_commits(self.repository, "main")
        with mock.patch.object(pr_change_inventory, "run_bounded", side_effect=expired):
            with self.assertRaisesRegex(pr_change_inventory.InventoryError, "rev-parse.*timed out"):
                pr_change_inventory.resolve(self.repository, "HEAD")
        with mock.patch.object(scan_sensitive_content, "run_bounded", side_effect=expired):
            with self.assertRaises(scan_sensitive_content.ScanError):
                scan_sensitive_content.added_lines(self.repository, "HEAD")
        with mock.patch.object(script_helpers, "run_bounded", side_effect=expired):
            with self.assertRaises(verify_head_freshness.FreshnessError):
                verify_head_freshness.has_commit(self.repository, "HEAD")
        with mock.patch.object(verify_skill_sync, "run_bounded", side_effect=expired):
            with self.assertRaises(verify_skill_sync.VerificationError):
                verify_skill_sync.git_clean_inventories(self.repository, [self.repository])
        with mock.patch.object(script_helpers, "run_bounded", side_effect=expired):
            bootstrap = runpy.run_path(str(ROOT / "setup" / "claude-app" / "bootstrap.py"))
            with self.assertRaises(bootstrap["BootstrapError"]):
                bootstrap["git"](self.repository, "status")
            with self.assertRaises(bootstrap["BootstrapError"]):
                bootstrap["resolve"](self.repository, "wbl-org/agent-context", ["read-only"])

    def test_additional_production_commands_propagate_timeouts(self):
        import check_authoring_rules
        import classify_changed_paths
        import refresh_knowledge_index
        import register_skill
        import sync_repository_content
        import validate_development_records

        expired = subprocess.TimeoutExpired(["git"], 120)
        with mock.patch.object(script_helpers, "run_bounded", side_effect=expired):
            with self.assertRaises(classify_changed_paths.ClassificationError):
                classify_changed_paths._git(self.repository, "status")
            with self.assertRaises(validate_development_records.RecordsError):
                validate_development_records.TreeCheck(self.repository, {})._check_tracked_state()
        with mock.patch.object(check_authoring_rules, "run_bounded", side_effect=expired):
            with self.assertRaises(check_authoring_rules.AuthoringError):
                check_authoring_rules._file_text(self.repository, "example.py", "HEAD")
        with mock.patch.object(refresh_knowledge_index, "run_bounded", side_effect=expired):
            with self.assertRaises(refresh_knowledge_index.GitError):
                refresh_knowledge_index.git(self.repository, "status", check=False)
        with mock.patch.object(register_skill, "run_bounded", side_effect=expired):
            self.assertEqual(register_skill.regenerate_lock(self.repository)["status"], "failed")
        with mock.patch.object(sync_repository_content, "run_bounded", side_effect=expired):
            with self.assertRaises(sync_repository_content.SyncError):
                sync_repository_content.list_tracked_files(self.repository)

    def test_inventory_preserves_raw_path_bytes_and_cleanup_error(self):
        import pr_change_inventory

        completed = subprocess.CompletedProcess(["git"], 0, b"a\rb\x00", b"")
        with mock.patch.object(pr_change_inventory, "run_bounded", return_value=completed) as run:
            self.assertEqual(pr_change_inventory.git(self.repository, "diff", "-z"), "a\rb\x00")
            self.assertTrue(run.call_args.kwargs["binary"])
        with mock.patch.object(pr_change_inventory, "run_bounded", side_effect=script_helpers.ProcessTreeCleanupError("cleanup failed")):
            with self.assertRaisesRegex(pr_change_inventory.InventoryError, "cleanup failed"):
                pr_change_inventory.resolve(self.repository, "HEAD")

    def test_skill_verification_does_not_fall_back_after_cleanup_failure(self):
        import verify_skill_sync

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "example.txt").write_text("example", encoding="utf-8")
            with mock.patch.object(verify_skill_sync, "run_bounded", side_effect=script_helpers.CommandExecutableNotFound("git")):
                self.assertEqual(verify_skill_sync.git_clean_inventories(root, [root]), [verify_skill_sync.inventory(root)])
            with mock.patch.object(verify_skill_sync, "run_bounded", side_effect=script_helpers.ProcessTreeCleanupError("cleanup failed")):
                with self.assertRaisesRegex(verify_skill_sync.VerificationError, "cleanup failed"):
                    verify_skill_sync.git_clean_inventories(root, [root])

    def test_skill_verification_refuses_registry_io_failure(self):
        import verify_skill_sync

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for error in (FileNotFoundError("registry .lock"), OSError("registry lock timeout")):
                with self.subTest(error=error):
                    with mock.patch.object(verify_skill_sync, "run_bounded", side_effect=error):
                        with self.assertRaisesRegex(verify_skill_sync.VerificationError, "infrastructure failed"):
                            verify_skill_sync.git_clean_inventories(root, [root])

    @unittest.skipUnless(os.name == "posix", "nested POSIX process groups")
    def test_failed_launch_does_not_leave_registry_record(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".lock").touch()
            with mock.patch.object(script_helpers.subprocess, "Popen", side_effect=FileNotFoundError("missing")):
                with self.assertRaises(script_helpers.CommandExecutableNotFound):
                    script_helpers._launch_registered(root, root, ["missing"], env=None)
            self.assertEqual(list(root.iterdir()), [root / ".lock"])

    @unittest.skipUnless(os.name == "posix", "nested POSIX process groups")
    def test_cancel_continues_after_invalid_record(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".lock").touch()
            for name, value in (("child-bad", ""), ("child-live", "12345")):
                scope = root / name
                scope.mkdir()
                (scope / ".group").write_text(value, encoding="ascii")
            process = mock.Mock(pid=54321)
            with mock.patch.object(script_helpers.os, "killpg") as kill, mock.patch.object(script_helpers, "kill_tree") as direct:
                with self.assertRaises(script_helpers.ProcessTreeCleanupError):
                    script_helpers._cancel_registered(root, root, process)
                kill.assert_called_once_with(12345, script_helpers.signal.SIGKILL)
                direct.assert_called_once_with(process, timeout=script_helpers._CLEANUP_TIMEOUT)

    @unittest.skipUnless(os.name == "posix", "nested POSIX process groups")
    def test_cancel_attempts_direct_child_when_registry_lock_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            process = mock.Mock(pid=54321)
            with mock.patch.object(script_helpers, "_registry_lock", side_effect=OSError("lock timeout")), mock.patch.object(script_helpers, "kill_tree") as kill:
                with self.assertRaisesRegex(script_helpers.ProcessTreeCleanupError, "lock timeout"):
                    script_helpers._cancel_registered(root, root, process)
                kill.assert_called_once_with(process, timeout=script_helpers._CLEANUP_TIMEOUT)

    @unittest.skipUnless(os.name == "posix", "nested POSIX process groups")
    def test_real_lock_contention_reaps_direct_process(self):
        import fcntl

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".lock").touch()
            process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
            try:
                with (root / ".lock").open("r+") as stream:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    with mock.patch.object(script_helpers, "_CLEANUP_TIMEOUT", 1):
                        with self.assertRaisesRegex(script_helpers.ProcessTreeCleanupError, "registry lock"):
                            script_helpers._cancel_registered(root, root, process)
                self.assertIsNotNone(process.poll())
            finally:
                if process.poll() is None:
                    script_helpers.kill_tree(process, timeout=5)

    @unittest.skipUnless(os.name == "posix", "nested POSIX process groups")
    def test_sequential_nested_commands_retire_empty_scopes(self):
        parent = (
            f"import sys, os; sys.path.insert(0, {str(ROOT / 'scripts')!r}); "
            "from pathlib import Path; from script_helpers import run_bounded, _SCOPE_PARENT\n"
            "for _ in range(3):\n"
            "    run_bounded([sys.executable, '-c', 'pass'])\n"
            "    assert not list(Path(os.environ[_SCOPE_PARENT]).glob('child-*'))\n"
        )
        completed = script_helpers.run_bounded([sys.executable, "-c", parent], timeout=15)
        self.assertEqual(completed.returncode, 0, completed.stderr)

    @unittest.skipUnless(os.name == "posix", "nested POSIX process groups")
    def test_attached_command_refuses_missing_or_corrupt_registry(self):
        parent = (
            f"import sys, os; sys.path.insert(0, {str(ROOT / 'scripts')!r}); "
            "from pathlib import Path; from script_helpers import run_bounded, _SCOPE_ROOT, _SCOPE_PARENT\n"
            "root = Path(os.environ[_SCOPE_ROOT]); record = Path(os.environ[_SCOPE_PARENT]) / '.group'\n"
            "for path, corrupt in ((record, False), (record, True), (root / '.lock', False)):\n"
            "    original = path.read_bytes()\n"
            "    try:\n"
            "        path.write_text('bad') if corrupt else path.unlink()\n"
            "        try:\n"
            "            run_bounded([sys.executable, '-c', 'raise SystemExit(42)'])\n"
            "        except OSError as exc:\n"
            "            assert 'registry ownership' in str(exc), exc\n"
            "        else:\n"
            "            raise AssertionError('nested launch was not refused')\n"
            "    finally:\n"
            "        path.write_bytes(original)\n"
        )
        completed = script_helpers.run_bounded([sys.executable, "-c", parent], timeout=15)
        self.assertEqual(completed.returncode, 0, completed.stderr)

    @unittest.skipUnless(os.name == "posix", "nested POSIX process groups")
    def test_verified_detached_group_owns_new_registry(self):
        detached = (
            f"import sys, os; sys.path.insert(0, {str(ROOT / 'scripts')!r}); "
            "from script_helpers import run_bounded, _SCOPE_ROOT; "
            "original = os.environ[_SCOPE_ROOT]; "
            "result = run_bounded([sys.executable, '-c', 'import os; print(os.environ[\"_AGENT_CONTEXT_COMMAND_ROOT\"])']); "
            "assert result.returncode == 0 and result.stdout.strip() != original, result"
        )
        parent = (
            "import subprocess, sys; "
            f"subprocess.run([sys.executable, '-c', {detached!r}], start_new_session=True, timeout=10, check=True)"
        )
        completed = script_helpers.run_bounded([sys.executable, "-c", parent], timeout=15)
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_approval_gate_timeout_is_not_a_negative_result(self):
        with mock.patch.object(review_approval.COMMAND_HELPERS, "run_bounded", side_effect=subprocess.TimeoutExpired(["git"], 120)):
            with self.assertRaises(review_approval.GateError):
                review_approval.git("rev-parse", "HEAD", check=False)
            with self.assertRaises(review_approval.GateError):
                review_approval._binary_git(["git", "patch-id"], input_data=b"patch")

    def test_persistent_pipe_command_timeout_closes_process(self):
        command = [sys.executable, "-c", "import sys, time; sys.stdin.readline(); time.sleep(60)"]
        batch = script_helpers.BoundedPipeProcess(command, timeout=0.2)

        def read(process):
            process.stdin.write(b"object\n")
            process.stdin.flush()
            return process.stdout.readline()

        try:
            with self.assertRaises(subprocess.TimeoutExpired):
                batch.call(read)
            self.assertTrue(batch.closed)
            self.assertIsNotNone(batch.process.poll())
        finally:
            batch.close()

    def test_persistent_pipe_command_reuses_process(self):
        command = [sys.executable, "-u", "-c", "import sys; [sys.stdout.buffer.write(line) for line in sys.stdin.buffer]"]
        batch = script_helpers.BoundedPipeProcess(command)
        try:
            for value in (b"first\n", b"second\n"):
                def echo(process):
                    process.stdin.write(value)
                    process.stdin.flush()
                    return process.stdout.readline()
                self.assertEqual(batch.call(echo), value)
        finally:
            batch.close()
        self.assertEqual(batch.process.returncode, 0)

    def test_instruction_ledger_timeout_is_not_a_missing_object(self):
        import instruction_rule_ledger

        repository = instruction_rule_ledger.Git(self.repository)
        expired = subprocess.TimeoutExpired(["git"], 120)
        with mock.patch.object(instruction_rule_ledger, "run_bounded", side_effect=expired):
            with self.assertRaises(instruction_rule_ledger.LedgerError):
                repository.run("rev-parse", "HEAD")
        with mock.patch.object(instruction_rule_ledger, "BoundedPipeProcess") as batch:
            batch.return_value.call.side_effect = expired
            with self.assertRaises(instruction_rule_ledger.LedgerError):
                repository.blob("missing", missing_ok=True)
            repository.close()

    def test_projection_and_workspace_probes_refuse_unavailable_git(self):
        import instruction_drift
        import publish_repository_projection
        import upstream_projection_contribution

        expired = subprocess.TimeoutExpired(["git"], 120)
        for module, operation, error in (
            (publish_repository_projection, lambda: publish_repository_projection._run_git(self.repository, ["rev-parse", "HEAD"], check=False), publish_repository_projection.PublicationError),
            (upstream_projection_contribution, lambda: upstream_projection_contribution._git(self.repository, ["rev-parse", "HEAD"], check=False), upstream_projection_contribution.UpstreamError),
        ):
            with self.subTest(module=module.__name__):
                with mock.patch.object(module, "run_bounded", side_effect=expired):
                    with self.assertRaises(error):
                        operation()
        with mock.patch.object(instruction_drift, "run_git", side_effect=instruction_drift.DriftError("timed out")):
            with self.assertRaises(instruction_drift.DriftError):
                instruction_drift.git_files(self.repository)

    def test_cleanup_failure_has_distinct_error_type(self):
        process = mock.Mock(pid=4242)
        process.wait.side_effect = subprocess.TimeoutExpired(["git"], 1)
        with mock.patch.object(script_helpers.subprocess, "Popen", return_value=process), \
                mock.patch.object(script_helpers, "kill_tree", side_effect=OSError("cleanup failed")), \
                mock.patch.object(script_helpers, "_WindowsJob") as job:
            job.return_value.__enter__.return_value.launch.return_value = process
            job.return_value.__enter__.return_value.cancel.side_effect = OSError("cleanup failed")
            with self.assertRaisesRegex(script_helpers.ProcessTreeCleanupError, "cleanup failed"):
                script_helpers.run_bounded(["git"], timeout=1)

    def test_run_git_timeout_preserves_the_caller_error(self):
        for kwargs, expected in (({}, script_helpers.GIT_TIMEOUT_SECONDS), ({"timeout": 5, "check": False}, 5)):
            with self.subTest(kwargs=kwargs):
                with mock.patch.object(
                    script_helpers, "run_bounded", side_effect=subprocess.TimeoutExpired(["git", "status"], expected)
                ) as run:
                    with self.assertRaisesRegex(Failure, rf"^git status timed out after {expected} seconds$"):
                        script_helpers.run_git(self.repository, "status", error=Failure, **kwargs)
                    self.assertEqual(run.call_args.kwargs["timeout"], expected)

    def test_ancestor_timeout_raises_the_callers_error(self):
        with mock.patch.object(
            script_helpers, "run_bounded", side_effect=subprocess.TimeoutExpired(["git", "merge-base"], 120)
        ):
            with self.assertRaisesRegex(Failure, "merge-base.*timed out"):
                script_helpers.is_ancestor(self.repository, self.first, self.second, error=Failure)

    def test_ancestry_and_commit_resolution(self):
        self.assertTrue(script_helpers.is_ancestor(self.repository, self.first, self.second))
        self.assertTrue(script_helpers.is_ancestor(self.repository, self.second, self.second))
        self.assertFalse(script_helpers.is_ancestor(self.repository, self.second, self.first))
        with self.assertRaisesRegex(Failure, "unable to compare"):
            script_helpers.is_ancestor(self.repository, "0" * 40, self.second, error=Failure)
        self.assertEqual(script_helpers.resolve_commit(self.repository, "main~1"), self.first)
        with self.assertRaises(Failure):
            script_helpers.resolve_commit(self.repository, "missing", error=Failure)

    def test_path_loaded_copies_match_their_owners(self):
        self.assertEqual(review_approval.LOGS_ROOT_VARIABLE, LOGS_ROOT_VARIABLE)
        self.assertEqual(evidence_store.LOGS_ROOT_VARIABLE, LOGS_ROOT_VARIABLE)
        resolver = (ROOT / "scripts" / "resolve_instruction_scope.py").read_text(encoding="utf-8")
        self.assertIn(f're.fullmatch(r"{REPOSITORY_PATTERN.pattern}", repository)', resolver)
        self.assertIsNotNone(re.fullmatch(REPOSITORY_PATTERN, "wbl-org/agent-context"))
        self.assertIsNone(REPOSITORY_PATTERN.fullmatch("wbl-org/agent-context\n"))

    def test_setup_helper_copies_stay_identical(self):
        names = {"_utc_stamp", "_backup_path", "_write_atomic", "parse_placeholders", "load_permission_profiles"}
        copies = []
        for relative in ("setup/claude-local/claude_skill_sync.py", "setup/codex-local/codex_config_sync.py"):
            source = (ROOT / relative).read_text(encoding="utf-8")
            copies.append(
                {
                    node.name: ast.get_source_segment(source, node)
                    for node in ast.parse(source).body
                    if isinstance(node, ast.FunctionDef) and node.name in names
                }
            )
        self.assertEqual(set(copies[0]), names)
        self.assertEqual(copies[0], copies[1])

    def test_write_json_replaces_the_file_and_leaves_no_temporary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "result.json"
            script_helpers.write_json(path, {"status": "first"})
            script_helpers.write_json(path, {"status": "second", "items": [1]})
            self.assertEqual(path.read_text(encoding="utf-8"), json.dumps({"status": "second", "items": [1]}, indent=2) + "\n")
            self.assertEqual([entry.name for entry in path.parent.iterdir()], ["result.json"])
            with mock.patch.object(script_helpers.os, "replace", side_effect=OSError("locked")):
                with self.assertRaisesRegex(OSError, "locked"):
                    script_helpers.write_json(path, {"status": "third"})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"], "second")
            self.assertEqual([entry.name for entry in path.parent.iterdir()], ["result.json"])

    def test_kill_tree_kills_the_whole_tree_then_the_process(self):
        process = mock.Mock(pid=4242)
        with mock.patch.object(script_helpers.os, "name", "nt"), mock.patch.object(script_helpers.subprocess, "run") as run:
            script_helpers.kill_tree(process)
        self.assertEqual(run.call_args.args[0], ["taskkill", "/F", "/T", "/PID", "4242"])
        self.assertFalse(run.call_args.kwargs["check"])
        process.kill.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=None)

        process = mock.Mock(pid=4242)
        with mock.patch.object(script_helpers.os, "name", "posix"), \
                mock.patch.object(script_helpers.os, "killpg", create=True, side_effect=ProcessLookupError) as killpg, \
                mock.patch.object(script_helpers.signal, "SIGKILL", 9, create=True):
            script_helpers.kill_tree(process)
        killpg.assert_called_once_with(4242, 9)
        process.kill.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=None)


class LinkOrJunctionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "target").mkdir()
        (self.root / "plain").mkdir()
        (self.root / "file.txt").write_text("x\n", encoding="utf-8")

    def test_plain_entries_and_missing_paths_are_not_links(self):
        for name in ("plain", "file.txt", "missing"):
            with self.subTest(name=name):
                self.assertFalse(script_helpers.is_link_or_junction(self.root / name))

    @unittest.skipUnless(os.name == "nt", "Windows junction")
    def test_junction_is_a_link(self):
        import _winapi

        _winapi.CreateJunction(str(self.root / "target"), str(self.root / "junction"))
        self.assertFalse((self.root / "junction").is_symlink())
        self.assertTrue(script_helpers.is_link_or_junction(self.root / "junction"))
        self.assertTrue(script_helpers.is_link_or_junction(str(self.root / "junction")))

    def test_symbolic_link_is_a_link(self):
        try:
            (self.root / "symlink").symlink_to(self.root / "target", target_is_directory=True)
        except OSError as error:
            self.skipTest(f"cannot create a symbolic link here: {error}")
        self.assertTrue(script_helpers.is_link_or_junction(self.root / "symlink"))

    def test_unreadable_path_counts_as_a_link(self):
        with mock.patch.object(script_helpers.os, "lstat", side_effect=PermissionError("denied")):
            self.assertTrue(script_helpers.is_link_or_junction(self.root / "plain"))


class NetworkGitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        subprocess.run(["git", "init", "--quiet", str(self.root)], check=True)
        self.marker = self.root / "askpass-ran"
        self.askpass = self.root / "askpass.sh"
        self.askpass.write_text(f"#!/bin/sh\necho ran > '{self.marker.as_posix()}'\necho fixture-user\n", encoding="utf-8", newline="\n")
        self.askpass.chmod(0o755)
        askpass = self.askpass.as_posix()
        subprocess.run(["git", "-C", str(self.root), "config", "core.askPass", askpass], check=True)
        environment = {"GIT_ASKPASS": askpass, "SSH_ASKPASS": askpass, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        patcher = mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("GIT_SSH_COMMAND", "GIT_SSH"):
            os.environ.pop(name, None)

    def fill(self, environment: dict[str, str], *configuration: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", str(self.root), "-c", "credential.helper=", *configuration, "credential", "fill"],
            input=b"protocol=https\nhost=example.invalid\n\n",
            capture_output=True,
            env=environment,
            timeout=60,
            check=False,
        )

    def test_no_askpass_program_runs(self):
        allowed = self.fill({**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        self.assertEqual((allowed.returncode, self.marker.exists()), (0, True))
        self.marker.unlink()

        refused = self.fill(script_helpers.network_git_environment(self.root))
        self.assertNotEqual(refused.returncode, 0)
        self.assertFalse(self.marker.exists())

    def test_a_credential_helper_still_answers(self):
        secret = "fixture-" + "secret"
        helper = f"!f() {{ echo username=fixture-user; echo pass{'word'}={secret}; }}; f"
        completed = self.fill(script_helpers.network_git_environment(self.root), "-c", f"credential.helper={helper}")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(b"username=fixture-user", completed.stdout)
        self.assertFalse(self.marker.exists())

    def test_ssh_runs_in_batch_mode_only_when_no_ssh_program_is_configured(self):
        self.assertEqual(script_helpers.network_git_environment(self.root)["GIT_SSH_COMMAND"], "ssh -o BatchMode=yes")
        with mock.patch.dict(os.environ, {"GIT_SSH": "fixture-ssh"}):
            self.assertNotIn("GIT_SSH_COMMAND", script_helpers.network_git_environment(self.root))
        with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "fixture-ssh -v"}):
            self.assertEqual(script_helpers.network_git_environment(self.root)["GIT_SSH_COMMAND"], "fixture-ssh -v")
        subprocess.run(["git", "-C", str(self.root), "config", "core.sshCommand", "fixture-ssh"], check=True)
        self.assertNotIn("GIT_SSH_COMMAND", script_helpers.network_git_environment(self.root))

    def test_the_runner_returns_the_exit_code_and_both_outputs(self):
        self.assertEqual(script_helpers.run_network_git(self.root, "rev-parse", "--is-inside-work-tree", capture_stdout=True), (0, "true\n", ""))
        self.assertEqual(script_helpers.run_network_git(self.root, "rev-parse", "--is-inside-work-tree"), (0, "", ""))
        code, _, error = script_helpers.run_network_git(self.root, "rev-parse", "--verify", "missing-revision")
        self.assertNotEqual(code, 0)
        self.assertIn("fatal:", error)


    def test_a_given_base_keeps_the_callers_variables_and_still_guards_the_prompts(self):
        base = {"FIXTURE_TOKEN_HEADER": "fixture-value", "GIT_ASKPASS": "fixture-program", "PATH": os.environ.get("PATH", "")}
        with mock.patch.dict(os.environ, {"FIXTURE_ONLY_IN_THE_PROCESS": "1"}):
            environment = script_helpers.network_git_environment(self.root, base)
        self.assertEqual(environment["FIXTURE_TOKEN_HEADER"], "fixture-value")
        self.assertEqual(environment["GIT_ASKPASS"], "")
        self.assertEqual(environment["GIT_TERMINAL_PROMPT"], "0")
        self.assertNotIn("FIXTURE_ONLY_IN_THE_PROCESS", environment)


if __name__ == "__main__":
    unittest.main()
