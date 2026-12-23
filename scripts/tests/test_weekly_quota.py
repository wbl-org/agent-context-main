import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import weekly_quota

SCRIPT = SCRIPTS / "weekly_quota.py"
NOW = dt.datetime(2026, 12, 22, 12, 0, tzinfo=dt.timezone.utc)


def status_input(used=42.5):
    payload = {"model": {"display_name": "Opus"}, "rate_limits": {"five_hour": {"used_percentage": 10}}}
    if used is not None:
        payload["rate_limits"]["seven_day"] = {"used_percentage": used, "resets_at": 1767000000}
    return payload


class StateTestCase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name) / "state"

    def stored(self):
        return json.loads((self.root / weekly_quota.QUOTA_FILE).read_text(encoding="utf-8"))

    def store(self, data):
        self.root.mkdir(parents=True, exist_ok=True)
        text = data if isinstance(data, str) else json.dumps(data)
        (self.root / weekly_quota.QUOTA_FILE).write_text(text, encoding="utf-8")


class ExtractTests(unittest.TestCase):
    def test_reads_the_seven_day_window_only(self):
        self.assertEqual(weekly_quota.extract(status_input(42.5)), 42.5)
        self.assertEqual(weekly_quota.extract(status_input(0)), 0.0)
        self.assertIsNone(weekly_quota.extract(status_input(None)))

    def test_rejects_what_is_not_a_percentage(self):
        for payload in (None, [], {}, {"rate_limits": None}, {"rate_limits": {"seven_day": 5}},
                        status_input("42"), status_input(True), status_input(float("nan")),
                        status_input(float("inf")), status_input(10 ** 400), status_input(-1), status_input(100.5)):
            with self.subTest(payload=payload):
                self.assertIsNone(weekly_quota.extract(payload))


class RecordTests(StateTestCase):
    def test_records_only_the_percentage_and_its_time(self):
        self.assertTrue(weekly_quota.record(status_input(42.5), self.root, NOW))
        self.assertEqual(self.stored(), {"usedPercentage": 42.5, "recordedAt": "2026-12-22T12:00:00Z"})

    def test_lower_value_never_replaces_a_recent_higher_one(self):
        weekly_quota.record(status_input(60), self.root, NOW)
        self.assertFalse(weekly_quota.record(status_input(55), self.root, NOW + dt.timedelta(minutes=10)))
        self.assertEqual(self.stored(), {"usedPercentage": 60, "recordedAt": "2026-12-22T12:00:00Z"})
        self.assertTrue(weekly_quota.record(status_input(61), self.root, NOW + dt.timedelta(minutes=10)))
        self.assertTrue(weekly_quota.record(status_input(5), self.root, NOW + dt.timedelta(minutes=75)))
        self.assertEqual(self.stored(), {"usedPercentage": 5, "recordedAt": "2026-12-22T13:15:00Z"})

    def test_equal_value_seen_earlier_keeps_the_newer_record(self):
        weekly_quota.record(status_input(60), self.root, NOW)
        idle = {**status_input(60), "transcript_path": self.transcript(minutes_ago=30)}
        self.assertFalse(weekly_quota.record(idle, self.root, NOW + dt.timedelta(minutes=5)))
        self.assertEqual(self.stored()["recordedAt"], "2026-12-22T12:00:00Z")
        self.assertFalse(weekly_quota.record(status_input(60), self.root, NOW))
        self.assertTrue(weekly_quota.record(status_input(60), self.root, NOW + dt.timedelta(minutes=5)))
        self.assertEqual(self.stored()["recordedAt"], "2026-12-22T12:05:00Z")

    def test_higher_value_seen_earlier_replaces_a_newer_lower_one(self):
        weekly_quota.record(status_input(40), self.root, NOW)
        idle = {**status_input(55), "transcript_path": self.transcript(minutes_ago=30)}
        self.assertTrue(weekly_quota.record(idle, self.root, NOW + dt.timedelta(minutes=5)))
        self.assertEqual(self.stored(), {"usedPercentage": 55, "recordedAt": "2026-12-22T11:30:00Z"})

    def test_input_without_the_value_keeps_the_previous_record(self):
        weekly_quota.record(status_input(30), self.root, NOW)
        self.assertFalse(weekly_quota.record(status_input(None), self.root, NOW + dt.timedelta(minutes=5)))
        self.assertEqual(self.stored()["usedPercentage"], 30)

    def transcript(self, minutes_ago):
        path = Path(self.directory.name) / "transcript.jsonl"
        path.write_text("{}\n", encoding="utf-8")
        written = (NOW - dt.timedelta(minutes=minutes_ago)).timestamp()
        os.utime(path, (written, written))
        return str(path)

    def test_value_is_dated_when_the_transcript_was_last_written(self):
        payload = {**status_input(70), "transcript_path": self.transcript(minutes_ago=20)}
        self.assertTrue(weekly_quota.record(payload, self.root, NOW))
        self.assertEqual(self.stored(), {"usedPercentage": 70, "recordedAt": "2026-12-22T11:40:00Z"})

    def test_idle_session_past_max_age_records_nothing(self):
        payload = {**status_input(70), "transcript_path": self.transcript(minutes_ago=61)}
        self.assertFalse(weekly_quota.record(payload, self.root, NOW))
        self.assertFalse((self.root / weekly_quota.QUOTA_FILE).exists())

    def test_unreadable_or_future_transcript_time_falls_back_to_now(self):
        for path in ("", 5, str(Path(self.directory.name) / "missing.jsonl"), self.transcript(minutes_ago=-10)):
            with self.subTest(path=path):
                (self.root / weekly_quota.QUOTA_FILE).unlink(missing_ok=True)
                self.assertTrue(weekly_quota.record({**status_input(70), "transcript_path": path}, self.root, NOW))
                self.assertEqual(self.stored()["recordedAt"], "2026-12-22T12:00:00Z")

    def test_write_failure_is_reported_as_false(self):
        with mock.patch.object(weekly_quota, "write_json", side_effect=PermissionError("denied")):
            self.assertFalse(weekly_quota.record(status_input(), self.root, NOW))


class ReadRecentTests(StateTestCase):
    def test_recent_value(self):
        weekly_quota.record(status_input(80), self.root, NOW - dt.timedelta(minutes=59))
        self.assertEqual(weekly_quota.read_recent(self.root, NOW), (80.0, "2026-12-22T11:01:00Z", None))

    def test_missing_value(self):
        self.assertEqual(weekly_quota.read_recent(self.root, NOW), (None, None, "nothing recorded"))

    def test_stale_value(self):
        weekly_quota.record(status_input(80), self.root, NOW - dt.timedelta(minutes=61))
        used, recorded_at, unknown = weekly_quota.read_recent(self.root, NOW)
        self.assertEqual((used, recorded_at), (None, None))
        self.assertIn("stale (2026-12-22T10:59:00Z, over 60 minutes old)", unknown)

    def test_future_value(self):
        weekly_quota.record(status_input(80), self.root, NOW + dt.timedelta(minutes=6))
        self.assertIn("dated in the future", weekly_quota.read_recent(self.root, NOW)[2])
        self.store({"usedPercentage": 80, "recordedAt": "2026-12-22T12:04:00Z"})
        self.assertEqual(weekly_quota.read_recent(self.root, NOW)[0], 80.0)

    def test_malformed_values(self):
        cases = ["{not json", "[]", "[" * 100000, '{"usedPercentage": 1' + "0" * 400 + ', "recordedAt": "2026-12-22T12:00:00Z"}',
                 {"usedPercentage": "80", "recordedAt": "2026-12-22T12:00:00Z"},
                 {"usedPercentage": 180, "recordedAt": "2026-12-22T12:00:00Z"},
                 {"usedPercentage": 80, "recordedAt": "yesterday"}, {"usedPercentage": 80, "recordedAt": 5},
                 {"usedPercentage": 80}]
        for data in cases:
            with self.subTest(data=data):
                self.store(data)
                used, recorded_at, unknown = weekly_quota.read_recent(self.root, NOW)
                self.assertEqual((used, recorded_at), (None, None))
                self.assertRegex(unknown, "malformed|unreadable")


def git_bash():
    bash = shutil.which("bash")
    if os.name != "nt" or (bash and "system32" not in bash.lower() and "windowsapps" not in bash.lower()):
        return bash
    git = shutil.which("git")
    for parent in Path(git).resolve().parents if git else ():
        candidate = parent / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return None


class CommandTests(StateTestCase):
    def run_record(self, payload, *arguments):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        return subprocess.run([sys.executable, str(SCRIPT), "record", "--state-root", str(self.root), *arguments],
                              input=data, capture_output=True, check=False)

    def test_records_and_prints_nothing(self):
        completed = self.run_record(status_input(42.5))
        self.assertEqual((completed.returncode, completed.stdout), (0, b""))
        self.assertEqual(self.stored()["usedPercentage"], 42.5)

    def test_invalid_input_records_nothing_and_exits_zero(self):
        for data in (b"not json", b"", json.dumps(status_input(None)).encode("utf-8"), b"[" * 100000,
                     b'{"rate_limits": {"seven_day": {"used_percentage": 1' + b"0" * 400 + b"}}}"):
            with self.subTest(data=data[:40]):
                completed = self.run_record(data)
                self.assertEqual((completed.returncode, completed.stdout, completed.stderr), (0, b"", b""))
                self.assertFalse((self.root / weekly_quota.QUOTA_FILE).exists())

    def test_pass_through_copies_the_input_unchanged(self):
        data = json.dumps(status_input(42.5)).encode("utf-8") + b"\n"
        completed = self.run_record(data, "--pass-through")
        self.assertEqual((completed.returncode, completed.stdout), (0, data))
        self.assertEqual(self.stored()["usedPercentage"], 42.5)

    def test_pass_through_survives_unwritable_state_and_malformed_input(self):
        self.root.parent.mkdir(parents=True, exist_ok=True)
        self.root.write_text("a file, not a directory", encoding="utf-8")
        for data in (json.dumps(status_input(42.5)).encode("utf-8"), b"[" * 100000):
            with self.subTest(data=data[:40]):
                completed = self.run_record(data, "--pass-through")
                self.assertEqual((completed.returncode, completed.stdout, completed.stderr), (0, data, b""))

    def test_pass_through_to_a_command_that_stops_reading(self):
        payload = status_input(42.5)
        payload["padding"] = "x" * 500000
        process = subprocess.Popen([sys.executable, str(SCRIPT), "record", "--pass-through", "--state-root",
                                    str(self.root)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE)
        process.stdout.close()
        process.stdin.write(json.dumps(payload).encode("utf-8"))
        process.stdin.close()
        error = process.stderr.read()
        process.stderr.close()
        self.assertEqual((process.wait(), error), (0, b""))
        self.assertEqual(self.stored()["usedPercentage"], 42.5)

    @unittest.skipUnless(git_bash(), "needs a POSIX bash (Git Bash on Windows), the shell Claude Code runs status lines in")
    def test_documented_pipe_keeps_an_existing_bash_status_line(self):
        recorder = (f'"{Path(sys.executable).as_posix()}" "{SCRIPT.as_posix()}" record --pass-through '
                    f'--state-root "{self.root.as_posix()}"')
        existing = "{ input=$(cat); printf '%s|%s\\n' \"$STATUS_MARK\" \"${input:0:9}\"; exit 3; }"
        completed = subprocess.run([git_bash(), "-c", f"{recorder} | {existing}"],
                                   input=json.dumps(status_input(42.5)).encode("utf-8"), capture_output=True,
                                   env={**os.environ, "STATUS_MARK": "it's mine"}, check=False)
        self.assertEqual(completed.returncode, 3, completed.stderr)
        self.assertEqual(completed.stdout.decode("utf-8").strip(), 'it\'s mine|{"model":')
        self.assertEqual(self.stored()["usedPercentage"], 42.5)


if __name__ == "__main__":
    unittest.main()
