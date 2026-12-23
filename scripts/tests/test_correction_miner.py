import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import correction_miner

NOW = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)
RECENT = "2026-11-15T10:00:00Z"
OLD = "2026-11-01T10:00:00Z"


def user(text, stamp=RECENT, **extra):
    return {"type": "user", "timestamp": stamp, "message": {"role": "user", "content": text}, **extra}


def tool_result(tool_id, text, error=True, stamp=RECENT):
    block = {"type": "tool_result", "tool_use_id": tool_id, "content": [{"type": "text", "text": text}], "is_error": error}
    return {"type": "user", "timestamp": stamp, "message": {"role": "user", "content": [block]}}


def tool_use(tool_id, name, arguments, stamp=RECENT):
    block = {"type": "tool_use", "id": tool_id, "name": name, "input": arguments}
    return {"type": "assistant", "timestamp": stamp, "message": {"role": "assistant", "content": [block]}}


class MinerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / "projects"
        self.project = self.root / "C--work-repo"
        self.project.mkdir(parents=True)

    def tearDown(self):
        self.directory.cleanup()

    def transcript(self, name, events, age_days=1):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(event) for event in events) + "\nnot json\n", encoding="utf-8")
        stamp = NOW.timestamp() - age_days * 86400
        os.utime(path, (stamp, stamp))
        return path

    def report(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            status = correction_miner.main(["--projects-root", str(self.root), *args], now=NOW)
        return status, json.loads(output.getvalue()) if output.getvalue().strip() else None

    def test_counts_human_messages_and_interrupts_only(self):
        self.transcript("a.jsonl", [
            user("commit et pousse"),
            user("Commit et pousse "),
            user("[Request interrupted by user]"),
            user("<command-name>/clear</command-name>"),
            user("injected", origin={"kind": "task-notification"}),
            user("meta", isMeta=True),
            user("too old", stamp=OLD),
        ])
        self.transcript("a/subagents/agent-1.jsonl", [user("subagent prompt")])
        status, report = self.report("--days", "7")
        self.assertEqual(status, 0)
        self.assertEqual((report["sessions"], report["subagentTranscripts"]), (1, 1))
        self.assertEqual((report["humanMessages"], report["interrupts"]), (2, 1))
        self.assertEqual(report["repeatedShortMessages"], {"commit et pousse": 2})

    def test_old_transcripts_are_skipped(self):
        self.transcript("old.jsonl", [user("hello")], age_days=30)
        status, report = self.report("--days", "7")
        self.assertEqual((status, report["sessions"], report["humanMessages"]), (0, 0, 0))

    def test_error_classes_and_shell_guard_entries(self):
        refusal = (
            "shell-guard refused this command:\n- why (Agent Context common-problems/agent-bash-tool-rejects-valid-heredoc.md)\n"
            "- other (Agent Context common-problems/stderr-merged-into-json-output.md)"
        )
        self.transcript("b.jsonl", [
            tool_result("1", refusal),
            tool_result("2", "File has not been read yet. Read it first before writing to it."),
            tool_result("3", "Exit code 1\nC:\\Users\\someone\\x.py failed at abcdef1234567"),
            tool_result("4", "something odd"),
            tool_result("5", "fine output", error=False),
        ])
        _, report = self.report()
        classes = {entry["name"]: entry["count"] for entry in report["errorClasses"]}
        self.assertEqual(classes, {"shell-guard refusal": 1, "edit before read": 1, "command failed": 1, "other": 1})
        self.assertEqual(
            report["shellGuardEntries"],
            {"agent-bash-tool-rejects-valid-heredoc": 1, "stderr-merged-into-json-output": 1},
        )
        example = next(entry["example"] for entry in report["errorClasses"] if entry["name"] == "command failed")
        self.assertEqual(example, "Exit code N <path> failed at <sha>")
        routing = {item["id"]: item["routing"] for item in report["clusters"]}
        self.assertEqual(routing["error:edit before read"], "hook-or-check")
        self.assertEqual(routing["error:other"], "rule-line")
        self.assertEqual(routing["shell-guard:agent-bash-tool-rejects-valid-heredoc"], "hook-or-check")
        self.assertNotIn("error:shell-guard refusal", routing)
        examples = {item["id"]: item.get("example") for item in report["clusters"]}
        self.assertTrue(examples["error:edit before read"])
        self.assertIsNone(examples["shell-guard:agent-bash-tool-rejects-valid-heredoc"])

    def test_shell_guard_subagent_entries_are_a_subset_of_total_refusals(self):
        entry = "large-file-printed-through-a-shell"
        other = "stderr-merged-into-json-output"
        refusal = f"shell-guard refused this command:\n- why (Agent Context common-problems/{entry}.md)"
        multi = refusal + f"\n- other (Agent Context common-problems/{other}.md)"
        unnamed = "shell-guard refused this command: no entry"
        self.transcript("main.jsonl", [
            tool_result("m1", refusal),
            tool_result("m2", unnamed),
        ])
        self.transcript("main/subagents/agent-1.jsonl", [
            tool_result("s1", multi),
            tool_result("s2", refusal),
            tool_result("s3", unnamed),
            tool_result("s4", refusal, stamp=OLD),
            tool_result("s5", refusal, error=False),
        ])
        status, report = self.report()
        self.assertEqual(status, 0)
        self.assertEqual(report["shellGuardEntries"], {entry: 3, other: 1, "unnamed": 2})
        self.assertEqual(report["shellGuardSubagentEntries"], {entry: 2, other: 1, "unnamed": 1})
        cluster = next(item for item in report["clusters"] if item["id"] == f"shell-guard:{entry}")
        self.assertEqual(cluster["count"], 3)

    def test_shell_guard_subagent_entries_are_empty_without_subagent_refusals(self):
        entry = "large-file-printed-through-a-shell"
        self.transcript("main.jsonl", [
            tool_result("m1", "shell-guard refused this command: no entry"),
            tool_result("m2", f"shell-guard refused this command:\n- why (Agent Context common-problems/{entry}.md)"),
        ])
        status, report = self.report()
        self.assertEqual(status, 0)
        self.assertEqual(report["shellGuardEntries"], {"unnamed": 1, entry: 1})
        self.assertEqual(report["shellGuardSubagentEntries"], {})

    def test_pull_requests_and_headline(self):
        url = "https://github.com/owner/repo/pull/12"
        self.transcript("c.jsonl", [
            user("deliver it"),
            user("and the other one"),
            user("now push"),
            tool_use("p1", "Bash", {"command": "gh pr create --title x --body-file b.md"}),
            tool_result("p1", url + "\n", error=False),
            tool_use("p2", "PowerShell", {"command": "gh pr view 12"}),
            tool_result("p2", url, error=False),
            tool_use("p3", "Bash", {"command": "gh pr create --fill"}),
            tool_result("p3", "https://github.com/owner/repo/pull/13 already exists", error=True),
            tool_use("s1", "Skill", {"skill": "agent-context:regression-finder"}),
        ])
        _, report = self.report()
        self.assertEqual(report["pullRequestsCreated"], 1)
        self.assertEqual(report["humanMessagesPerPullRequest"], 3.0)
        self.assertEqual(report["skills"], {"regression-finder": 1})

    def test_a_pull_request_call_without_id_and_undated_events_are_ignored(self):
        url = "https://github.com/owner/repo/pull/14"
        no_id = tool_use("ignored", "Bash", {"command": "gh pr create --fill"})
        del no_id["message"]["content"][0]["id"]
        unlinked = {"type": "tool_result", "content": [{"type": "text", "text": url}], "is_error": False}
        undated = user("undated message")
        del undated["timestamp"]
        self.transcript("e.jsonl", [
            user("deliver it"),
            no_id,
            {"type": "user", "timestamp": RECENT, "message": {"role": "user", "content": [unlinked]}},
            undated,
            user("garbled stamp", stamp="not a time"),
        ])
        _, report = self.report()
        self.assertEqual(report["pullRequestsCreated"], 0)
        self.assertEqual(report["humanMessages"], 1)

    def test_no_pull_request_leaves_the_headline_empty(self):
        self.transcript("d.jsonl", [user("hi")])
        _, report = self.report()
        self.assertIsNone(report["humanMessagesPerPullRequest"])
        self.assertIsNone(report["headlineDelta"])

    def test_redaction(self):
        text = "see C:\\Users\\me\\repo\\a.py and /home/me/x, mail me@example.com, https://x.io/a?b=1 at 1a2b3c4d5e6f 42"
        self.assertEqual(
            correction_miner.redact(text),
            "see <path> and <path> mail <email>, <url> at <sha> N",
        )
        self.assertLessEqual(len(correction_miner.redact("x " * 200)), correction_miner.EXCERPT)
        self.assertEqual(correction_miner.redact("key sk_live_AbCdEfGhIjKlMnOpQrStUvWx end"), "key <token> end")

    def test_secret_assignments_and_scanner_matches_never_survive(self):
        for text in (
            "failed with password=hunter2 now",
            "set api_key: abc then retry",
            "Authorization: Bearer abc123 sent",
            "aws_secret_access_key = wJalrXUtn",
            "id AKIAIOSFODNN7EXAMPLE leaked",
        ):
            redacted = correction_miner.redact(text)
            for secret in ("hunter2", "abc", "wJalrXUtn", "AKIAIOSFODNN7EXAMPLE"):
                self.assertNotIn(secret, redacted, text)

    def test_short_messages_keep_no_identifying_text(self):
        self.transcript("e.jsonl", [user("voir C:\\Users\\me\\x.py"), user("voir C:\\Users\\you\\y.py")])
        _, report = self.report()
        self.assertEqual(report["repeatedShortMessages"], {"voir <path>": 2})
        self.assertNotIn("me\\\\x.py", json.dumps(report))

    def test_compare_flags_new_or_growing_clusters_over_threshold(self):
        items = [
            {"id": "a", "count": 12, "routing": "hook-or-check"},
            {"id": "b", "count": 12, "routing": "eval-case"},
            {"id": "c", "count": 12, "routing": "rule-line"},
            {"id": "d", "count": 3, "routing": "rule-line"},
        ]
        previous = {"clusters": [{"id": "b", "count": 12}, {"id": "c", "count": 15}, {"id": "bad"}, "junk"]}
        result = {item["id"]: item for item in correction_miner.compare(items, previous, threshold=10)}
        self.assertEqual((result["a"]["flag"], result["a"]["previous"], result["a"]["delta"]), (True, None, None))
        self.assertEqual((result["b"]["flag"], result["b"]["delta"]), (False, 0))
        self.assertEqual((result["c"]["flag"], result["c"]["delta"]), (False, -3))
        self.assertFalse(result["d"]["flag"])
        ordered = correction_miner.compare(items, previous, threshold=10)
        self.assertEqual(ordered[0]["id"], "a")

    def test_user_declines_are_split_from_refusals_and_never_flagged(self):
        decline = "The user doesn't want to proceed with this tool use. The tool use was rejected (eg. if it was a file edit"
        self.transcript("g.jsonl", [
            *(tool_result(str(k), decline) for k in range(12)),
            tool_result("a", "The user doesn't want to take this action right now. STOP what you are doing"),
            *(tool_result(f"r{k}", "Permission to use Bash has been denied by a PreToolUse hook") for k in range(11)),
            tool_result("p1", "Permission to use Bash requires approval"),
            tool_result("p2", "Exit code 1\nError: EACCES: permission denied, open '/tmp/example'"),
            tool_result("p3", "PreToolUse:Bash hook blocked this command"),
            tool_result("p4", "Exit code 1\nPermissionError: [WinError 5] Access is denied: 'C:\\example'"),
            tool_result("p5", "Exit code 1\r\nRemove-Item : Access to the path 'C:\\example' is denied.\r\n"),
            tool_result("f1", "Exit code 1\nFileNotFoundError: permission-profiles.md"),
            tool_result("f2", "Exit code 1\nname: permission-check"),
            tool_result("f3", "Exit code 1\nOSError: [WinError 32] The process cannot access the file"),
            tool_result("f4", "Exit code 1\nname: access to the path 'C:\\example' is denied."),
            tool_result("f5", "Exit code 1\n---\nname: permission-check\ndescription: Permission denied"),
            tool_result("f6", "Exit code 1\nValueError: unexpected EACCES: permission denied status"),
            tool_result("f7", "Exit code 1\n---\ndescription: validation status: Permission denied"),
            tool_result("f8", "Exit code 1\nValueError: invalid status: Permission denied"),
            tool_result("p6", "Exit code 1\ncat: file.txt: Permission denied"),
            tool_result("p7", "Exit code 126\n/bin/bash: line 1: ./script.sh: Permission denied"),
            tool_result("p8", "Exit code 1\nerror: open(\"file.txt\"): Permission denied"),
            tool_result("p9", "Exit code 2\npython: can't open file '/tmp/example': [Errno 13] Permission denied"),
            tool_result("p10", "Exit code 1\nnpm error Error: EACCES: permission denied, mkdir '/tmp/example'"),
            tool_result("f9", "Exit code 1\ndescription: error: open(\"file.txt\"): Permission denied"),
            tool_result("p11", "Exit code 1\nPermissionError: [Errno 1] Operation not permitted: '/tmp/example'"),
            tool_result("p12", "Exit code 1\nError: EPERM: operation not permitted, unlink '/tmp/example'"),
            tool_result("p13", "Exit code 1\nnpm error Error: EPERM: operation not permitted, unlink '/tmp/example'"),
            tool_result("f10", "Exit code 1\nValueError: unexpected EPERM: operation not permitted status"),
            tool_result("f11", "Exit code 1\nError: EPERM: operation not permitted status"),
            tool_result("f12", "Exit code 1\nValueError: [Errno 1] Operation not permitted"),
        ])
        _, report = self.report("--threshold", "13")
        classes = {entry["name"]: entry["count"] for entry in report["errorClasses"]}
        self.assertEqual(classes, {"user declined tool use": 13, "permission or hook refusal": 24, "command failed": 12})
        clusters = {item["id"]: item for item in report["clusters"]}
        self.assertEqual(clusters["error:user declined tool use"]["routing"], "allow-list-review")
        self.assertFalse(clusters["error:user declined tool use"]["flag"])
        self.assertEqual(clusters["error:permission or hook refusal"]["routing"], "hook-or-check")
        self.assertTrue(clusters["error:permission or hook refusal"]["flag"])
        self.assertEqual(clusters["error:command failed"]["routing"], "hook-or-check")
        self.assertFalse(clusters["error:command failed"]["flag"])
        self.assertEqual(report["flagged"], ["error:permission or hook refusal"])

    def test_permission_refusal_classification_preserves_tool_result_boundaries(self):
        event = tool_result("refusal", "Exit code 1")
        event["message"]["content"][0]["content"].append({
            "type": "text", "text": "Permission to use Bash has been denied by a PreToolUse hook",
        })
        self.transcript("permission.jsonl", [
            event,
            tool_result("windows", "Exit code 1\nPermissionError: [WinError 5] Access is denied: 'C:/work/file'"),
            tool_result("documentation", "Exit code 1\n---\ndescription: Permission denied\n---"),
            tool_result("nested-metadata", "Exit code 1\n---\ndescription: Example: Permission denied\n---"),
        ])
        _, report = self.report()
        classes = {entry["name"]: entry["count"] for entry in report["errorClasses"]}
        self.assertEqual(classes, {"permission or hook refusal": 2, "command failed": 2})

    def test_permission_diagnostics_do_not_change_other_multiblock_error_classes(self):
        cases = (
            (("The user doesn't want to", "proceed with this tool use."), "user declined tool use"),
            (("The user doesn't want to", "proceed with this tool use.", "Permission denied"), "user declined tool use"),
            (("File has not", "been read yet"), "edit before read"),
            (("Exit", "code 1"), "command failed"),
            (("Exit code 1", "usage: python"), "command usage error"),
            (("Exit code 1", "usage: python", "Permission denied"), "command usage error"),
            (("Exit code 1", "FAILED scripts/tests/test_x.py::T::test_y - AssertionError"), "test failure"),
            (("Exit code 1", "FAILED scripts/tests/test_x.py::T::test_y - AssertionError", "Permission denied"), "test failure"),
            (("Exit code 1", "error:", "description: Permission denied"), "command failed"),
            (("Exit code 1", "Permission denied"), "permission or hook refusal"),
        )
        events = []
        for index, (parts, _) in enumerate(cases):
            event = tool_result(str(index), parts[0])
            event["message"]["content"][0]["content"].extend(
                {"type": "text", "text": part} for part in parts[1:]
            )
            events.append(event)
        for index, (_, expected) in enumerate(cases):
            with self.subTest(index=index):
                self.transcript("multiblock.jsonl", [events[index]])
                status, report = self.report("--threshold", "1")
                self.assertEqual(status, 0)
                self.assertEqual([entry["name"] for entry in report["errorClasses"]], [expected])
                if expected == "user declined tool use":
                    self.assertEqual(report["flagged"], [])

    def test_native_permission_diagnostics_in_multipart_results(self):
        diagnostics = (
            "error: insufficient permission for adding an object to repository database .git/objects",
            "rg: /tmp/private: Permission denied (os error 13)",
            "grep: /tmp/private: Permission denied",
            "sed: can't read /tmp/private: Permission denied",
            "PermissionError: [Errno 1] Operation not permitted: '/tmp/file'",
            "OSError: [Errno 1] Operation not permitted: '/tmp/file'",
        )
        for index, diagnostic in enumerate(diagnostics):
            with self.subTest(diagnostic=diagnostic):
                refusal = tool_result(f"refusal-{index}", "Exit code 1")
                failure = tool_result(f"metadata-{index}", "Exit code 1")
                refusal["message"]["content"][0]["content"].append(
                    {"type": "text", "text": diagnostic},
                )
                failure["message"]["content"][0]["content"].append(
                    {"type": "text", "text": "description: " + diagnostic},
                )
                self.transcript("native-permission.jsonl", [refusal, failure])
                status, report = self.report()
                self.assertEqual(status, 0)
                classes = {entry["name"]: entry["count"] for entry in report["errorClasses"]}
                self.assertEqual(classes, {"permission or hook refusal": 1, "command failed": 1})

    def test_node_eacces_is_a_permission_refusal(self):
        self.transcript("node.jsonl", [
            tool_result("node", "Exit code 1\nError: EACCES: permission denied, open '/root/file'"),
        ])
        _, report = self.report()
        classes = {entry["name"]: entry["count"] for entry in report["errorClasses"]}
        self.assertEqual(classes, {"permission or hook refusal": 1})

    def test_python_cli_eacces_is_a_permission_refusal(self):
        self.transcript("python.jsonl", [
            tool_result("python", "Exit code 2\npython3: can't open file '/root/example.py': [Errno 13] Permission denied"),
            tool_result("absolute", "Exit code 2\n/usr/bin/python3: can't open file '/root/example.py': [Errno 13] Permission denied"),
            tool_result("missing", "Exit code 2\npython3: can't open file '/missing.py': [Errno 2] No such file or directory"),
            tool_result("metadata", "Exit code 1\ndescription: python3: can't open file '/root/example.py': [Errno 13] Permission denied"),
        ])
        status, report = self.report()
        self.assertEqual(status, 0)
        classes = {entry["name"]: entry["count"] for entry in report["errorClasses"]}
        self.assertEqual(classes, {"permission or hook refusal": 2, "command failed": 2})

    def test_multiblock_error_diagnostics_are_classified_once(self):
        refusal = tool_result("p", "Exit code 1")
        refusal["message"]["content"][0]["content"].extend([
            {"type": "text", "text": "Permission denied"},
            {"type": "text", "text": "Error: EACCES: permission denied, open '/tmp/example'"},
        ])
        failure = tool_result("f", "Exit code 1")
        failure["message"]["content"][0]["content"].append(
            {"type": "text", "text": "description: Permission denied"},
        )
        self.transcript("blocks.jsonl", [refusal, failure])
        status, report = self.report()
        self.assertEqual(status, 0)
        classes = {entry["name"]: entry["count"] for entry in report["errorClasses"]}
        self.assertEqual(classes, {"permission or hook refusal": 1, "command failed": 1})

    def test_test_failures_are_never_flagged(self):
        self.transcript("t.jsonl", [tool_result(str(n), "Exit code 1\nRan 3 tests in 0.1s\n\nFAILED (failures=1)") for n in range(12)])
        _, report = self.report("--threshold", "10")
        clusters = {item["id"]: item for item in report["clusters"]}
        self.assertEqual(clusters["error:test failure"]["routing"], "expected-outcome")
        self.assertFalse(clusters["error:test failure"]["flag"])
        self.assertEqual(report["flagged"], [])

    def test_previous_report_round_trip_and_output_file(self):
        self.transcript("f.jsonl", [tool_result("1", "Exit code 2") for _ in range(3)])
        first = Path(self.directory.name) / "first.json"
        status, _ = self.report("--threshold", "2", "--output", str(first))
        self.assertEqual(status, 0)
        data = json.loads(first.read_text(encoding="utf-8"))
        self.assertEqual(data["flagged"], ["error:command failed"])
        status, report = self.report("--threshold", "2", "--previous", str(first))
        self.assertEqual((status, report["flagged"], report["clusters"][0]["delta"]), (0, [], 0))

    def test_usage_errors(self):
        bad = Path(self.directory.name) / "bad.json"
        bad.write_text("[1, 2]", encoding="utf-8")
        broken = Path(self.directory.name) / "broken.json"
        broken.write_text("{", encoding="utf-8")
        for args in (
            ("--projects-root", str(Path(self.directory.name) / "missing")),
            ("--days", "0"),
            ("--previous", str(bad)),
            ("--previous", str(broken)),
            ("--days", "x"),
        ):
            with self.subTest(args=args):
                self.assertEqual(self.report(*args)[0], 2)

    def test_mine_counts_only_the_given_transcripts_inside_the_window(self):
        chosen = self.transcript("chosen.jsonl", [
            tool_result("t1", "Exit code 1"),
            tool_result("t2", "Exit code 1", stamp="2026-11-15T20:00:00Z"),
        ])
        self.transcript("other.jsonl", [tool_result("t3", "Exit code 1")])
        since = datetime(2026, 11, 15, tzinfo=timezone.utc)
        until = datetime(2026, 11, 15, 12, tzinfo=timezone.utc)
        report = correction_miner.mine(self.root, since, paths=[chosen], until=until)
        self.assertEqual(report["sessions"], 1)
        self.assertEqual([(entry["name"], entry["count"]) for entry in report["errorClasses"]], [("command failed", 1)])
        everything = correction_miner.mine(self.root, since)
        self.assertEqual(everything["errorClasses"][0]["count"], 3)


if __name__ == "__main__":
    unittest.main()
