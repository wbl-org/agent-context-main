from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import machine_lock


def finished_process_token() -> dict:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    started = time.time_ns()
    process.wait()
    return {"pid": process.pid, "tokenNs": started, "since": "2026-01-01T00:00:00Z"}


class StateRootTests(unittest.TestCase):
    def test_variable_names_the_state_directory(self):
        with mock.patch.dict(os.environ, {machine_lock.STATE_VARIABLE: "/state/here"}):
            self.assertEqual(machine_lock.state_root(), Path("/state/here"))

    def test_default_lives_outside_every_checkout(self):
        with mock.patch.dict(os.environ, {machine_lock.STATE_VARIABLE: ""}):
            self.assertEqual(machine_lock.state_root().name, machine_lock.STATE_NAME)

    def test_slot_budget_defaults_to_the_capped_processor_count(self):
        with mock.patch.dict(os.environ, {machine_lock.SLOTS_VARIABLE: ""}), mock.patch.object(machine_lock.os, "cpu_count", return_value=12):
            self.assertEqual(machine_lock.default_slots(8), 8)

    def test_slot_budget_variable_overrides_and_zero_disables(self):
        with mock.patch.dict(os.environ, {machine_lock.SLOTS_VARIABLE: "3"}):
            self.assertEqual(machine_lock.default_slots(8), 3)
        with mock.patch.dict(os.environ, {machine_lock.SLOTS_VARIABLE: "0"}):
            self.assertEqual(machine_lock.default_slots(8), 0)


class LockTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.lock = Path(self.temporary.name) / "locks" / "push-gate.lock"

    def test_a_held_lock_is_refused_until_released(self):
        token = machine_lock.acquire(self.lock, {"checkout": "first"}, 3600)
        self.assertIsNotNone(token)
        self.assertIsNone(machine_lock.acquire(self.lock, {"checkout": "second"}, 3600))
        self.assertEqual(machine_lock.read_holder(self.lock)["checkout"], "first")
        machine_lock.release(self.lock, token)
        self.assertFalse(self.lock.exists())
        self.assertIsNotNone(machine_lock.acquire(self.lock, {"checkout": "second"}, 3600))

    def test_a_lock_of_a_process_that_ended_is_taken_over(self):
        self.lock.parent.mkdir(parents=True)
        self.lock.write_text(json.dumps(finished_process_token()), encoding="utf-8")
        token = machine_lock.acquire(self.lock, {"checkout": "next"}, 3600)
        self.assertIsNotNone(token)
        self.assertEqual(machine_lock.read_holder(self.lock)["pid"], os.getpid())

    def test_a_lock_older_than_the_stale_limit_is_taken_over(self):
        held = machine_lock.acquire(self.lock, {"checkout": "hung"}, 60)
        old = time.time() - 120
        os.utime(self.lock, (old, old))
        token = machine_lock.acquire(self.lock, {"checkout": "next"}, 60)
        self.assertIsNotNone(token)
        self.assertNotEqual(token, held)
        self.assertEqual(machine_lock.read_holder(self.lock)["checkout"], "next")

    def test_release_leaves_a_lock_another_holder_took_over(self):
        first = machine_lock.acquire(self.lock, {"checkout": "first"}, 60)
        old = time.time() - 120
        os.utime(self.lock, (old, old))
        second = machine_lock.acquire(self.lock, {"checkout": "second"}, 60)
        machine_lock.release(self.lock, first)
        self.assertEqual(self.lock.read_text(encoding="utf-8"), second)

    def test_release_waits_for_a_reader_that_holds_the_lock_open(self):
        token = machine_lock.acquire(self.lock, {"checkout": "first"}, 3600)
        reader = open(self.lock, encoding="utf-8")
        closer = threading.Timer(1.0, reader.close)
        closer.start()
        self.addCleanup(closer.cancel)
        self.addCleanup(reader.close)
        machine_lock.release(self.lock, token)
        self.assertFalse(self.lock.exists())

    @unittest.skipUnless(os.name == "nt", "only Windows refuses to delete an open file")
    def test_release_gives_up_after_its_patience_while_a_reader_keeps_the_lock_open(self):
        token = machine_lock.acquire(self.lock, {"checkout": "first"}, 3600)
        with open(self.lock, encoding="utf-8"):
            with self.assertRaises(PermissionError):
                machine_lock.release(self.lock, token, patience=0.2)
        machine_lock.release(self.lock, token)
        self.assertFalse(self.lock.exists())

    def test_a_directory_at_the_lock_path_is_refused_at_once(self):
        self.lock.mkdir(parents=True)
        with self.assertRaises(OSError):
            machine_lock.acquire(self.lock, {"checkout": "first"}, 3600)
        with self.assertRaises(OSError):
            with machine_lock.queue(self.lock, {"checkout": "first"}, 3600, "gate", stream=io.StringIO(), poll=0.01):
                pass
        (self.lock.parent / "slot-0.lock").mkdir()
        with self.assertRaises(OSError):
            with machine_lock.slot(self.lock.parent, 1, poll=0.01):
                pass

    def test_a_windows_create_refusal_counts_as_held_only_within_the_patience(self):
        refusal = PermissionError(13, "Permission denied")
        with mock.patch.object(machine_lock.os, "name", "nt"), mock.patch.object(machine_lock.os, "open", side_effect=refusal):
            refusals = {}
            self.assertIsNone(machine_lock.acquire(self.lock, {"checkout": "first"}, 3600, 0.2, refusals))
            time.sleep(0.3)
            with self.assertRaises(PermissionError):
                machine_lock.acquire(self.lock, {"checkout": "first"}, 3600, 0.2, refusals)
            self.assertIsNone(machine_lock.acquire(self.lock, {"checkout": "first"}, 3600, 0.2, refusals))
            time.sleep(0.3)
            self.assertIsNone(machine_lock.acquire(self.lock, {"checkout": "first"}, 3600, 0.2))

    def test_holder_description_names_pid_checkout_and_branch(self):
        text = machine_lock.describe({"pid": 42, "checkout": "C:/work/tree", "branch": "main", "since": "2026-10-29T10:00:00Z"})
        self.assertEqual(text, "pid 42 (C:/work/tree, main) since 2026-10-29T10:00:00Z")


class JsonFileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "nested" / "record.json"

    def test_a_written_object_reads_back_and_leaves_no_temporary_file(self):
        machine_lock.write_json_atomic(self.path, {"b": 1, "a": [2]}, 1.0)
        self.assertEqual(self.path.read_text(encoding="utf-8"), '{\n  "a": [\n    2\n  ],\n  "b": 1\n}\n')
        self.assertEqual(machine_lock.read_json_object(self.path, "record", ValueError), {"a": [2], "b": 1})
        self.assertEqual([item.name for item in self.path.parent.iterdir()], ["record.json"])

    def test_a_missing_file_reads_as_none_and_unlinks_quietly(self):
        self.assertIsNone(machine_lock.read_json_object(self.path, "record", ValueError))
        machine_lock.unlink_patiently(self.path, 1.0)
        self.assertFalse(self.path.exists())

    def test_an_unreadable_or_non_object_file_raises_the_given_error_with_the_label(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("[1]", encoding="utf-8")
        with self.assertRaisesRegex(KeyError, "unreadable lease X: not an object"):
            machine_lock.read_json_object(self.path, "lease X", KeyError)
        self.path.write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(KeyError, "unreadable lease X: "):
            machine_lock.read_json_object(self.path, "lease X", KeyError)

    def test_a_file_that_stays_locked_raises_after_the_retries(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{}", encoding="utf-8")
        with mock.patch.object(Path, "read_text", side_effect=PermissionError), mock.patch.object(machine_lock.time, "sleep"):
            with self.assertRaisesRegex(KeyError, "lease X stayed locked"):
                machine_lock.read_json_object(self.path, "lease X", KeyError)

    def test_unlink_gives_up_after_its_patience_while_the_file_stays_held(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{}", encoding="utf-8")
        with mock.patch.object(Path, "unlink", side_effect=PermissionError), mock.patch.object(machine_lock.time, "sleep"):
            with self.assertRaises(PermissionError):
                machine_lock.unlink_patiently(self.path, 0.0)

    def test_a_replace_that_stays_refused_raises_and_removes_its_temporary_file(self):
        with mock.patch.object(machine_lock.os, "replace", side_effect=PermissionError), mock.patch.object(machine_lock.time, "sleep"):
            with self.assertRaises(PermissionError):
                machine_lock.write_json_atomic(self.path, {"a": 1}, 0.0)
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_a_refused_replace_is_retried_until_it_succeeds(self):
        replace, calls = machine_lock.os.replace, []

        def refuse_once(source, target):
            calls.append(target)
            if len(calls) == 1:
                raise PermissionError
            replace(source, target)

        with mock.patch.object(machine_lock.os, "replace", side_effect=refuse_once), mock.patch.object(machine_lock.time, "sleep"):
            machine_lock.write_json_atomic(self.path, {"a": 1}, 5.0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(machine_lock.read_json_object(self.path, "record", ValueError), {"a": 1})
        self.assertEqual([item.name for item in self.path.parent.iterdir()], ["record.json"])


class ProcessReuseTests(unittest.TestCase):
    """A POSIX PID that now names a process started after the token is a reused PID: the holder ended."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.lock = Path(self.temporary.name) / "slot-0.lock"
        self.token_ns = time.time_ns() - 3600 * 10**9
        self.lock.write_text(json.dumps({"pid": 4242, "tokenNs": self.token_ns}), encoding="utf-8")

    def running_posix_process(self, started_ns):
        return (
            mock.patch.object(machine_lock.os, "name", "posix"),
            mock.patch.object(machine_lock, "_process_exists", return_value=True),
            mock.patch.object(machine_lock, "process_started_ns", return_value=started_ns),
        )

    def test_a_process_started_after_the_token_does_not_hold_the_lock(self):
        patches = self.running_posix_process(self.token_ns + 60 * 10**9)
        with patches[0], patches[1], patches[2]:
            self.assertFalse(machine_lock.process_running(4242, self.token_ns))
            self.assertFalse(machine_lock.is_live(self.lock, None))

    def test_the_process_that_wrote_the_token_still_holds_it(self):
        patches = self.running_posix_process(self.token_ns - 10**9)
        with patches[0], patches[1], patches[2]:
            self.assertTrue(machine_lock.is_live(self.lock, None))

    def test_an_unknown_start_time_keeps_the_lock_held(self):
        patches = self.running_posix_process(None)
        with patches[0], patches[1], patches[2]:
            self.assertTrue(machine_lock.is_live(self.lock, None))

    def test_a_start_within_the_tolerance_counts_as_the_writer(self):
        patches = self.running_posix_process(self.token_ns + machine_lock.START_TOLERANCE_NS)
        with patches[0], patches[1], patches[2]:
            self.assertTrue(machine_lock.process_running(4242, self.token_ns))

    def test_this_process_started_before_now(self):
        started = machine_lock.process_started_ns(os.getpid())
        if started is None:
            self.skipTest("this system does not report process start times")
        self.assertLessEqual(started, time.time_ns() + machine_lock.START_TOLERANCE_NS)
        self.assertGreater(started, time.time_ns() - 7 * 24 * 3600 * 10**9)

    def test_ps_start_time_is_read_when_proc_is_missing(self):
        output = subprocess.CompletedProcess([], 0, stdout="Tue Nov 17 14:48:21 2026\n", stderr="")
        with mock.patch.object(machine_lock.os, "name", "posix"), mock.patch.object(
            machine_lock.Path, "read_text", side_effect=FileNotFoundError
        ), mock.patch.object(machine_lock.subprocess, "run", return_value=output):
            started = machine_lock.process_started_ns(4242)
        expected = int(time.mktime(time.strptime("Tue Nov 17 14:48:21 2026", "%a %b %d %H:%M:%S %Y"))) * 10**9
        self.assertEqual(started, expected)


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.lock = Path(self.temporary.name) / "push-gate.lock"

    def test_queue_announces_the_holder_and_runs_after_its_release(self):
        token = machine_lock.acquire(self.lock, {"checkout": "C:/other/session", "branch": "main"}, 3600)
        releaser = threading.Timer(0.5, machine_lock.release, (self.lock, token))
        releaser.start()
        self.addCleanup(releaser.cancel)
        stream = io.StringIO()
        with machine_lock.queue(self.lock, {"checkout": "mine"}, 3600, "Gate", stream=stream, poll=0.05) as waited:
            self.assertEqual(machine_lock.read_holder(self.lock)["checkout"], "mine")
        self.assertTrue(waited["waited"])
        self.assertIn(f"Gate: waiting for pid {os.getpid()} (C:/other/session, main)", stream.getvalue())
        self.assertEqual(stream.getvalue().count("waiting for"), 1)
        self.assertFalse(self.lock.exists())

    def test_queue_without_a_holder_does_not_wait_and_tells_the_next_holder_when_it_released(self):
        stream = io.StringIO()
        with machine_lock.queue(self.lock, {}, 3600, "Gate", stream=stream) as first:
            pass
        before = time.time()
        with machine_lock.queue(self.lock, {}, 3600, "Gate", stream=stream) as second:
            pass
        self.assertFalse(first["waited"])
        self.assertIsNone(first["releasedAt"])
        self.assertLessEqual(second["releasedAt"], before)
        self.assertGreater(second["releasedAt"], before - 60)
        self.assertEqual(stream.getvalue(), "")

    def test_queue_repeats_its_notice_while_it_waits(self):
        token = machine_lock.acquire(self.lock, {"checkout": "other"}, 3600)
        releaser = threading.Timer(0.6, machine_lock.release, (self.lock, token))
        releaser.start()
        self.addCleanup(releaser.cancel)
        stream = io.StringIO()
        with machine_lock.queue(self.lock, {}, 3600, "Gate", stream=stream, poll=0.05, notice_seconds=0.2):
            pass
        self.assertGreaterEqual(stream.getvalue().count("waiting for"), 2)


class SlotTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name) / "cpu-slots"

    def test_without_a_budget_no_slot_is_taken(self):
        with machine_lock.slot(self.directory, 0) as index:
            self.assertIsNone(index)
        self.assertFalse(self.directory.exists())

    def test_a_free_slot_is_held_then_released(self):
        with machine_lock.slot(self.directory, 2) as index:
            self.assertEqual(index, 0)
            self.assertTrue((self.directory / "slot-0.lock").is_file())
        self.assertFalse((self.directory / "slot-0.lock").exists())

    def test_the_next_free_slot_is_taken_when_the_first_is_held(self):
        machine_lock.acquire(self.directory / "slot-0.lock", {}, None)
        with machine_lock.slot(self.directory, 2) as index:
            self.assertEqual(index, 1)

    def test_a_full_budget_waits_for_a_release(self):
        tokens = [machine_lock.acquire(self.directory / f"slot-{index}.lock", {}, None) for index in range(2)]
        releaser = threading.Timer(0.4, machine_lock.release, (self.directory / "slot-1.lock", tokens[1]))
        releaser.start()
        self.addCleanup(releaser.cancel)
        started = time.monotonic()
        with machine_lock.slot(self.directory, 2, poll=0.05) as index:
            self.assertEqual(index, 1)
        self.assertGreaterEqual(time.monotonic() - started, 0.3)

    def test_a_refusal_in_an_earlier_wait_does_not_shorten_the_patience_of_a_later_one(self):
        real_open = os.open
        refused = {"left": 0}

        def refuse_slot_zero_once(path, *arguments):
            if Path(path).name == "slot-0.lock" and refused["left"]:
                refused["left"] -= 1
                raise PermissionError(13, "Permission denied")
            return real_open(path, *arguments)

        with mock.patch.object(machine_lock.os, "name", "nt"), mock.patch.object(machine_lock.os, "open", side_effect=refuse_slot_zero_once):
            refused["left"] = 1
            with machine_lock.slot(self.directory, 2, poll=0.01, patience=0.2) as index:
                self.assertEqual(index, 1)
            time.sleep(0.3)
            refused["left"] = 1
            with machine_lock.slot(self.directory, 2, poll=0.01, patience=0.2) as index:
                self.assertEqual(index, 1)

    def test_the_slot_of_a_process_that_ended_is_reused(self):
        self.directory.mkdir(parents=True)
        (self.directory / "slot-0.lock").write_text(json.dumps(finished_process_token()), encoding="utf-8")
        with machine_lock.slot(self.directory, 1) as index:
            self.assertEqual(index, 0)


if __name__ == "__main__":
    unittest.main()
