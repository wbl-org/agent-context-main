import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import access_probes
import env_preflight
from machine_lock import process_running

SENTINEL = "SECRET-SENTINEL"


def probe(code, **fields):
    return {"command": ["{python}", "-c", code], "repair": "sign in again", "timeout": 60, **fields}


def answer(text, exit_code=0, **fields):
    return probe(f"import sys; print({text!r}); sys.exit({exit_code})", **fields)


class AccessProbeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def run_probes(self, probes):
        return access_probes.run_probes(probes, self.root, os.environ)

    def preflight(self, probes):
        config = self.root / "access.json"
        config.write_text(json.dumps({"probes": probes}), encoding="utf-8")
        needs = ",".join(f"access:{name}" for name in probes)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            status = env_preflight.main(
                ["--access-file", str(config), "--workspace", str(self.root), "--needs", needs]
            )
        return status, output.getvalue()

    def test_states_and_no_probe_output_in_the_report(self):
        status, output = self.preflight({
            "in": answer(f"OK {SENTINEL}", ok="OK"),
            "out": answer(f"HTTP 401 {SENTINEL}", 1, expired="401"),
            "unset": answer(f"MISSING {SENTINEL}", 1, missing="MISSING"),
            "odd": answer(f"surprise {SENTINEL}", 3, expired="401"),
            "absent": {"command": ["no-such-tool-for-this-test"], "repair": "-"},
        })
        report = json.loads(output)
        states = {need["need"]: need["status"] for need in report["needs"]}
        self.assertEqual(status, 1)
        self.assertEqual(states, {
            "access:in": "ready", "access:out": "blocked", "access:unset": "blocked",
            "access:odd": "unknown", "access:absent": "unknown",
        })
        self.assertNotIn(SENTINEL, output)

    def test_a_zero_exit_without_the_signed_in_text_is_not_signed_in(self):
        results = self.run_probes({
            "stopped": answer("stopped", ok="running", expired="stopped"),
            "other": answer("something else", ok="running"),
        })
        self.assertEqual([state for state, _ in results.values()], ["expired", "unknown"])

    def test_a_timeout_is_unknown_and_stops_the_child_process(self):
        record = self.root / "child.pid"
        child = "import time; time.sleep(120)"
        parent = (
            "import pathlib, subprocess, sys, time;"
            f"child = subprocess.Popen([sys.executable, '-c', {child!r}]);"
            f"pathlib.Path({str(record)!r}).write_text(str(child.pid));"
            "time.sleep(120)"
        )
        state, detail = self.run_probes({"hang": probe(parent, timeout=10)})["hang"]
        self.assertEqual((state, detail), ("unknown", "no answer in 10 s"))
        self.assertFalse(process_running(int(record.read_text()), time.time_ns()))

    def test_probes_that_wait_for_each_other_all_answer_because_they_run_at_once(self):
        names = ("a", "b", "c")
        code = (
            "import pathlib, sys, time\n"
            f"root = pathlib.Path({str(self.root)!r})\n"
            "(root / ('seen-' + NAME)).touch()\n"
            f"while not all((root / ('seen-' + other)).exists() for other in {names!r}):\n"
            "    time.sleep(0.05)\n"
        )
        results = self.run_probes({name: probe(f"NAME = {name!r}\n{code}") for name in names})
        self.assertEqual({state for state, _ in results.values()}, {"signed-in"})

    def test_an_isolated_probe_reads_the_log_it_writes(self):
        code = "import pathlib, sys; pathlib.Path('tool.log').write_text('expired token'); sys.exit(1)"
        results = self.run_probes({"log": probe(code, isolatedCwd=True, log="tool.log", expired="expired")})
        self.assertEqual(results["log"][0], "expired")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_tracked_probes_read_only_a_refused_sign_in_as_expired(self):
        probes = access_probes.load_probes()
        cases = {
            "claude-connectors": (
                (0, "claude.ai Notion: u - Connected\nclaude.ai Atlassian: u - Connected", "signed-in"),
                (0, "claude.ai Notion: u - ! Needs authentication\nother: u - timeout", "expired"),
                (0, "claude.ai Notion: u - Failed to connect", "unknown"),
            ),
            "codex": ((0, "Logged in using ChatGPT", "signed-in"), (1, "Not logged in", "expired")),
            "firebase": (
                (0, "Project list", "signed-in"),
                (2, "Authentication Error: Your credentials are no longer valid", "expired"),
                (2, "HTTP Error: 401, invalid authentication", "expired"),
                (2, "HTTP Error: 429, Quota exceeded", "unknown"),
                (2, "FetchError: ECONNREFUSED\nAuthentication Error: no longer valid", "unknown"),
                (2, "HTTP Error: 503, unavailable", "unknown"),
            ),
            "gh": (
                (0, "", "signed-in"),
                (1, "gh: Bad credentials (HTTP 401)", "expired"),
                (4, "please run:  gh auth login", "expired"),
                (1, "gh: API rate limit exceeded for user ID 1. (HTTP 403)", "unknown"),
                (1, "error connecting to api.github.com", "unknown"),
            ),
            "gh-repository": (
                (0, "true\n", "signed-in"),
                (0, "false\n", "expired"),
                (1, "gh: Not Found (HTTP 404)", "expired"),
                (1, "gh: Resource protected by organization SAML enforcement. (HTTP 403)", "expired"),
                (1, "gh: API rate limit exceeded for user ID 1. (HTTP 403)", "unknown"),
                (1, "gh: You have exceeded a secondary rate limit. (HTTP 403)", "unknown"),
                (1, "error connecting to api.github.com", "unknown"),
            ),
            "jira": (
                (0, "HTTP 200", "signed-in"),
                (1, "HTTP 401", "expired"),
                (1, "HTTP 403", "unknown"),
                (1, "HTTP 429", "unknown"),
                (1, "UNREACHABLE", "unknown"),
                (1, "MISSING", "missing"),
            ),
            "tailscale": (
                (0, '"BackendState": "Running"', "signed-in"),
                (0, '"BackendState": "NeedsLogin", "Health": ["connection timed out"]', "expired"),
                (1, "failed to connect to local tailscaled", "unknown"),
            ),
            "wrangler": (
                (0, "You are logged in", "signed-in"),
                (0, "You are not authenticated. Please run `wrangler login`.", "expired"),
                (1, "fetch failed; run wrangler login", "unknown"),
            ),
        }
        self.assertEqual(set(cases), set(probes))
        for name, answers in cases.items():
            for code, text, state in answers:
                with self.subTest(probe=name, text=text):
                    self.assertEqual(access_probes.classify(probes[name], code, text)[0], state)

    def test_the_tracked_probes_load(self):
        self.assertIn("gh", access_probes.load_probes())


if __name__ == "__main__":
    unittest.main()
