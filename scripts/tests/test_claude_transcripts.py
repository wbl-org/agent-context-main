from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import claude_transcripts

SESSION = "11111111-2222-3333-4444-555555555555"
SINCE = datetime(2026, 11, 17, 10, 0, tzinfo=timezone.utc)
UNTIL = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
BEFORE = "2026-11-17T09:00:00Z"
AFTER = "2026-11-17T13:00:00Z"


def at(minute: int) -> str:
    return f"2026-11-17T10:{minute:02d}:00Z"


def user(text, stamp, **extra):
    return {"type": "user", "timestamp": stamp, "message": {"role": "user", "content": text}, **extra}


def tool_use(tool_id, name, arguments, stamp):
    block = {"type": "tool_use", "id": tool_id, "name": name, "input": arguments}
    return {"type": "assistant", "timestamp": stamp, "message": {"role": "assistant", "content": [block]}}


def tool_result(tool_id, text, stamp, error=False):
    block = {"type": "tool_result", "tool_use_id": tool_id, "content": [{"type": "text", "text": text}], "is_error": error}
    return {"type": "user", "timestamp": stamp, "message": {"role": "user", "content": [block]}}


def response(message_id, stamp, output, input_tokens=100):
    usage = {"input_tokens": input_tokens, "output_tokens": output, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    return {
        "type": "assistant",
        "timestamp": stamp,
        "requestId": f"req-{message_id}",
        "message": {"id": message_id, "model": "claude-test", "role": "assistant", "content": [], "usage": usage},
    }


class RunMetricsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / "projects"
        self.project = self.root / "C--work-repo"
        self.project.mkdir(parents=True)

    def tearDown(self):
        self.directory.cleanup()

    def write(self, relative: str, events: list[dict]) -> None:
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(event) for event in events) + "\nnot json\n", encoding="utf-8")

    def measure(self):
        return claude_transcripts.run_metrics(self.root, SESSION, SINCE, UNTIL)

    def test_no_transcript_gives_none(self):
        self.assertIsNone(self.measure())

    def test_a_session_id_that_is_not_a_plain_name_finds_nothing(self):
        self.write(f"{SESSION}.jsonl", [])
        self.assertIsNotNone(claude_transcripts.session_transcripts(self.root, SESSION)[0])
        for session in ("*", f"../{self.project.name}/{SESSION}", "a/b", "..", ""):
            self.assertEqual(claude_transcripts.session_transcripts(self.root, session), (None, []), session)

    def test_window_messages_interrupts_and_subagents(self):
        self.write(f"{SESSION}.jsonl", [
            user("before the run", BEFORE),
            user("fix the grid", at(1)),
            user("[Request interrupted by user]", at(2)),
            user("<command-name>/clear</command-name>", at(3)),
            user("injected", at(4), origin={"kind": "task-notification"}),
            user("meta", at(5), isMeta=True),
            user("after the run", AFTER),
        ])
        self.write(f"{SESSION}/subagents/agent-a.jsonl", [user("subagent prompt", at(6)), response("sub-1", at(7), 50)])
        metrics = self.measure()
        self.assertEqual((metrics["humanMessages"], metrics["interrupts"]), (1, 1))
        self.assertEqual(metrics["source"]["subagentTranscripts"], 1)
        self.assertEqual(metrics["tokens"]["total"], 150)
        self.assertNotIn("fix the grid", json.dumps(metrics))

    def test_tokens_deduplicated_and_attributed_to_skills(self):
        self.write(f"{SESSION}.jsonl", [
            tool_use("s0", "Skill", {"skill": "agent-context:bug-fixer"}, BEFORE),
            response("m1", at(1), 10),
            response("m1", at(1), 40),
            tool_use("s1", "Skill", {"skill": "regression-finder"}, at(2)),
            response("m2", at(3), 5),
            response("m3", AFTER, 1000),
        ])
        tokens = self.measure()["tokens"]
        self.assertEqual(tokens["bySkill"], {"bug-fixer": 140, "regression-finder": 105})
        self.assertEqual(tokens["total"], 245)
        self.assertEqual(tokens["weighted"], 200 + 45 * 5)

    def test_tokens_before_any_skill(self):
        self.write(f"{SESSION}.jsonl", [response("m1", at(1), 0, input_tokens=7)])
        self.assertEqual(self.measure()["tokens"]["bySkill"], {claude_transcripts.NO_SKILL: 7})

    def test_review_verdicts_gate_refusals_and_time_to_push(self):
        self.write(f"{SESSION}.jsonl", [
            tool_use("a1", "Agent", {"prompt": "review"}, at(1)),
            tool_result("a1", "VERDICT: REQUEST_CHANGES\nfix x", at(2)),
            tool_use("a2", "Agent", {"prompt": "review"}, at(3)),
            tool_result("a2", "Summary\nVERDICT: APPROVE", at(4)),
            tool_use("r1", "Read", {"file_path": "brief.md"}, at(5)),
            tool_result("r1", "VERDICT: APPROVE", at(5)),
            tool_use("c1", "Bash", {"command": "git -C /repo commit -m 'feat: x'"}, at(10)),
            tool_result("c1", "[main abc] feat: x", at(10)),
            tool_use("p1", "Bash", {"command": "git push origin HEAD:main"}, at(20)),
            tool_result("p1", "Exit code 1\nerror: failed to push", at(21), error=True),
            tool_use("g1", "Bash", {"command": "python scripts/review_approval.py check"}, at(22)),
            tool_result("g1", "Exit code 1", at(22), error=True),
            tool_use("x1", "Bash", {"command": "ls"}, at(23)),
            tool_result("x1", "hook pre-push refused the push", at(23), error=True),
            tool_use("x2", "Bash", {"command": "ls missing"}, at(24)),
            tool_result("x2", "Exit code 2", at(24), error=True),
            tool_use("p2", "Bash", {"command": "git push origin HEAD:main"}, at(40)),
            tool_result("p2", "main -> main", at(40)),
        ])
        metrics = self.measure()
        self.assertEqual(metrics["reviews"], {"verdicts": 2, "revise": 1})
        self.assertEqual(metrics["gateRefusals"], 3)
        self.assertEqual(metrics["minutesFirstCommitToPush"], 30.0)
        self.assertIsNone(metrics["minutesToPlan"])
        self.assertEqual(metrics["minutesLastPushToClose"], (UNTIL - datetime.fromisoformat(at(40))).total_seconds() / 60)

    def test_minutes_to_the_first_published_plan(self):
        publish = "python scripts/dev_run.py publish"
        self.write(f"{SESSION}.jsonl", [
            tool_use("v1", "Bash", {"command": "python scripts/validate_plan.py implementation-plan.md"}, at(2)),
            tool_result("v1", "valid", at(2)),
            tool_use("e1", "Bash", {"command": f"{publish} plans/x/implementation-plan.md"}, at(3)),
            tool_result("e1", "Exit code 1", at(3), error=True),
            tool_use("e2", "Bash", {"command": f'{publish} "$PLAN"'}, at(6)),
            tool_result("e2", '{"paths": ["plans/x/implementation-plan.md"]}', at(6)),
        ])
        metrics = self.measure()
        self.assertEqual(metrics["minutesToPlan"], (datetime.fromisoformat(at(6)) - SINCE).total_seconds() / 60)
        self.assertIsNone(metrics["minutesLastPushToClose"])

    def test_background_subagent_verdicts_from_task_notifications(self):
        def notification(task, status, result):
            text = f"<task-notification>\n<task-id>{task}</task-id>\n<status>{status}</status>\n<result>{result}</result>\n</task-notification>"
            return user(text, at(5), origin={"kind": "task-notification"})

        approve = notification("t1", "completed", "VERDICT: APPROVE\nno finding")
        self.write(f"{SESSION}.jsonl", [
            tool_use("a1", "Agent", {"prompt": "review", "run_in_background": True}, at(1)),
            tool_result("a1", "Async agent launched successfully.", at(1)),
            notification("t0", "completed", "VERDICT: REQUEST_CHANGES\nfix x"),
            approve,
            approve,
            notification("t2", "failed", "VERDICT: APPROVE"),
            notification("t3", "completed", "Summary only, verdict follows: VERDICT: APPROVE"),
            tool_use("s1", "Skill", {"skill": "review-follow-up"}, at(6)),
        ])
        metrics = self.measure()
        self.assertEqual(metrics["reviews"], {"verdicts": 2, "revise": 1})
        self.assertEqual(metrics["defectsAfterReview"], 1)
        self.assertEqual(metrics["humanMessages"], 0)

    def test_resumed_and_out_of_window_task_notifications(self):
        def notification(result, stamp):
            text = f"<task-notification>\n<task-id>t1</task-id>\n<status>completed</status>\n<result>{result}</result>\n</task-notification>"
            return user(text, stamp, origin={"kind": "task-notification"}, isMeta=True)

        self.write(f"{SESSION}.jsonl", [
            notification("VERDICT: APPROVE", BEFORE),
            notification("VERDICT: APPROVE", at(1)),
            notification("VERDICT: REQUEST_CHANGES\nresumed", at(2)),
            notification("VERDICT: APPROVE", AFTER),
        ])
        self.assertEqual(self.measure()["reviews"], {"verdicts": 2, "revise": 1})

    def test_corrections_after_the_first_review(self):
        self.write(f"{SESSION}.jsonl", [
            tool_use("s1", "Skill", {"skill": "bug-fixer"}, at(1)),
            tool_use("a1", "Agent", {"prompt": "review"}, at(3)),
            tool_result("a1", "VERDICT: REQUEST_CHANGES", at(4)),
            tool_use("s3", "Skill", {"skill": "agent-context:review-follow-up"}, at(5)),
            tool_use("s4", "Skill", {"skill": "regression-finder"}, at(6)),
            tool_use("s5", "Skill", {"skill": "bug-fixer"}, at(7)),
            tool_use("s7", "Skill", {"skill": "task-resolver"}, AFTER),
        ])
        metrics = self.measure()
        self.assertNotIn("recoveries", metrics)
        self.assertEqual(metrics["defectsAfterReview"], 2)

    def test_corrections_without_a_review_are_not_defects_after_review(self):
        self.write(f"{SESSION}.jsonl", [tool_use("s1", "Skill", {"skill": "bug-fixer"}, at(1))])
        metrics = self.measure()
        self.assertEqual(metrics["defectsAfterReview"], 0)

    def test_push_without_commit_gives_no_time(self):
        self.write(f"{SESSION}.jsonl", [
            tool_use("p1", "Bash", {"command": "git push"}, at(1)),
            tool_result("p1", "ok", at(1)),
        ])
        self.assertIsNone(self.measure()["minutesFirstCommitToPush"])

    def test_commit_and_push_commands(self):
        commits = ["git commit -m x", 'git -C "C:/a b" commit -F m', "git -c user.name=x commit -q", "git -C repo -c a=b commit"]
        for command in commits:
            self.assertRegex(command, claude_transcripts.COMMIT_COMMAND)
        for command in ["git commit-tree HEAD^{tree}", "git log --grep commit", "echo commit"]:
            self.assertNotRegex(command, claude_transcripts.COMMIT_COMMAND)
        self.assertRegex("git -C 'x y' push origin HEAD:main", claude_transcripts.PUSH_COMMAND)
        self.assertNotRegex("git push-something", claude_transcripts.PUSH_COMMAND)
        for pattern in (claude_transcripts.PUSH_COMMAND, claude_transcripts.GATE_COMMAND):
            self.assertRegex('python "C:/yeet/scripts/guarded_push.py" --remote origin', pattern)
            self.assertRegex("python yeet/guarded_push.py \\\n  --remote origin", pattern)
            self.assertRegex("python yeet/guarded_push.py `\r\n  --remote origin", pattern)
            self.assertNotRegex("cat scripts/guarded_push.py", pattern)
        for command in ("python yeet/guarded_push.py --remote origin",
                        "AGENT_CONTEXT_SESSION_ID=s python yeet/guarded_push.py \\\n  --remote origin"):
            self.assertTrue(claude_transcripts.may_execute_gate(command))
        self.assertEqual(claude_transcripts.gate_invocation("python yeet/guarded_push.py --remote origin"),
                         ("push", ["--remote", "origin"]))
        self.assertFalse(claude_transcripts.may_execute_gate("cat scripts/guarded_push.py"))

    def test_human_input_classification(self):
        self.assertEqual(claude_transcripts.human_input(user("go", at(1))), ("message", "go"))
        self.assertEqual(claude_transcripts.human_input(user("[Request interrupted by user]", at(1)))[0], "interrupt")
        self.assertIsNone(claude_transcripts.human_input(user("<tag>", at(1))))
        self.assertIsNone(claude_transcripts.human_input(tool_result("x", "out", at(1))))

    def test_error_text_preserves_diagnostic_block_boundaries(self):
        block = {"content": [
            {"type": "text", "text": "Exit code 1"},
            {"type": "text", "text": "Permission denied"},
        ]}
        text = claude_transcripts.error_text(block)
        self.assertEqual(text, "Exit code 1\nPermission denied")
        self.assertEqual(claude_transcripts.error_class(text), "permission or hook refusal")
        self.assertEqual(claude_transcripts.error_text({"content": "Exit code 1"}), "Exit code 1")

    def test_error_classes_name_one_mistake(self):
        cases = {
            "Exit code 1\nRan 4 tests in 0.2s\n\nFAILED (errors=1)\nusage: validate_commit_message.py [-h]": "test failure",
            "Exit code 1\n===== 2 failed, 9 passed in 1.1s =====": "test failure",
            "Exit code 1\nFAILED scripts/tests/test_x.py::T::test_y - AssertionError": "test failure",
            "Exit code 2\nusage: validate_commit_message.py [-h] (--message MESSAGE | --range RANGE)": "command usage error",
            "Exit code 2\nrun.py: error: the following arguments are required: --run": "command usage error",
            "This session is running in an isolated git worktree at C:/w, but C:/r/x is in the base repo checkout.": "worktree isolation refusal",
            "Exit code 2\nls: cannot access 'C:/worktrees/x/README.md': No such file or directory": "command failed",
            "Exit code 1\nRan 4 tests in 0.2s\n\nOK\nbut cleanup failed": "command failed",
            "Exit code 1\ncd: missing: No such file or directory\nFileNotFoundError: permission-profiles.md": "command failed",
            "Exit code 1\n---\nname: permission-check\ndescription: checks whether access was rejected or declined": "command failed",
            "Exit code 1\nValueError: request denied by application validation": "command failed",
            "Exit code 1\n---\nname: permission-check\ndescription: Permission denied": "command failed",
            "Exit code 1\n---\ndescription: validation status: Permission denied": "command failed",
            "Exit code 1\nValueError: invalid status: Permission denied": "command failed",
            "Exit code 1\ncat: file.txt: Permission denied": "permission or hook refusal",
            "Exit code 126\n/bin/bash: line 1: ./script.sh: Permission denied": "permission or hook refusal",
            "Exit code 1\nfatal: cannot create directory at 'foo': Permission denied": "permission or hook refusal",
            "Exit code 1\nValueError: unexpected EACCES: permission denied status": "command failed",
            "Exit code 1\nError: EACCES: permission denied status": "command failed",
            "Exit code 1\nls: cannot open directory '/tmp/example': Permission denied": "permission or hook refusal",
            "Exit code 1\ngit@github.com: Permission denied (publickey).": "permission or hook refusal",
            "Exit code 1\nsh: Permission denied": "permission or hook refusal",
            "Exit code 1\nEACCES: permission denied, open '/tmp/example'": "permission or hook refusal",
            "Invalid permission field": "other",
            "Permission to use Bash has been denied by a PreToolUse hook": "permission or hook refusal",
            "Permission to use Write has been denied by a rule": "permission or hook refusal",
            "Permission to use Bash requires approval": "permission or hook refusal",
            "Permission to use Edit is denied by a rule": "permission or hook refusal",
            "Tool use was denied by a permission rule.": "permission or hook refusal",
            "Tool use is denied by a PreToolUse hook.": "permission or hook refusal",
            "Tool use denied by the permission policy": "permission or hook refusal",
            "PostToolUse hook rejected the tool result": "permission or hook refusal",
            "Exit code 126\r\nbash: ./script.sh: Permission denied\r\n": "permission or hook refusal",
            "Exit code 1\nPermissionError: [Errno 13] Permission denied: '/tmp/example'": "permission or hook refusal",
            "Exit code 1\nPermission denied (publickey).": "permission or hook refusal",
            "Exit code 1\nAccess is denied.": "permission or hook refusal",
            "Exit code 1\nPermissionError: [WinError 5] Access is denied: 'C:\\example'": "permission or hook refusal",
            "Exit code 1\r\nRemove-Item : Access to the path 'C:\\example' is denied.\r\n": "permission or hook refusal",
            "Exit code 1\nOSError: [WinError 5] Access is denied.": "permission or hook refusal",
            'Exit code 1\nAccess to the path "C:\\example" is denied.': "permission or hook refusal",
            "Exit code 1\nOSError: [WinError 32] The process cannot access the file": "command failed",
            "Exit code 1\nValueError: [WinError 5] unexpected status": "command failed",
            "Exit code 1\nname: access to the path 'C:\\example' is denied.": "command failed",
            "Exit code 1\nRemove-Item : Access to the path 'C:\\example' is denied by application validation": "command failed",
            "PreToolUse hook blocked this command": "permission or hook refusal",
            "The user doesn't want to proceed with this tool use. The tool use was rejected": "user declined tool use",
            "shell-guard refused this command: Permission denied": "shell-guard refusal",
            "hook pre-push refused the push": "review or push gate refusal",
            "Exit code 1\nError: EACCES: permission denied, open '/tmp/example'": "permission or hook refusal",
            "PreToolUse:Bash hook blocked this command": "permission or hook refusal",
            "PostToolUse:Write hook rejected this action": "permission or hook refusal",
            "Exit code 1\nValueError: unexpected EACCES status": "command failed",
            "Exit code 1\nPermissionError: [Errno 1] Operation not permitted: '/tmp/example'": "permission or hook refusal",
            "Exit code 1\nError: EPERM: operation not permitted, unlink '/tmp/example'": "permission or hook refusal",
            "Exit code 1\nnpm error Error: EPERM: operation not permitted, unlink '/tmp/example'": "permission or hook refusal",
            "Exit code 1\nValueError: unexpected EPERM: operation not permitted status": "command failed",
            "Exit code 1\nError: EPERM: operation not permitted status": "command failed",
            "Exit code 1\nValueError: [Errno 1] Operation not permitted": "command failed",
            "Exit code 1\nerror: open(\"file.txt\"): Permission denied": "permission or hook refusal",
            "Exit code 2\npython: can't open file '/tmp/example': [Errno 13] Permission denied": "permission or hook refusal",
            "Exit code 1\nnpm error Error: EACCES: permission denied, mkdir '/tmp/example'": "permission or hook refusal",
            "Exit code 1\nnpm ERR! Error: EACCES: permission denied, mkdir '/tmp/example'": "permission or hook refusal",
            "Exit code 2\r\nC:\\Program Files\\Python\\python.exe: can't open file 'C:\\example': [Errno 13] Permission denied\r\n": "permission or hook refusal",
            "Exit code 1\ndescription: error: open(\"file.txt\"): Permission denied": "command failed",
            "Exit code 1\nnpm error Error: EACCES: permission denied status": "command failed",
            "Exit code 2\ndescription: /usr/bin/python: can't open file '/tmp/example': [Errno 13] Permission denied": "command failed",
            "Exit code 1\nPreToolUse:Bash hook crashed": "command failed",
            "Exit code 1\nreview_approval.py requires approval": "review or push gate refusal",
        }
        for text, expected in cases.items():
            self.assertEqual(claude_transcripts.error_class(text), expected, text)

    def test_permission_refusals_require_explicit_diagnostics(self):
        cases = {
            "Exit code 1\nbash: cd: /tmp/permission-profiles: No such file or directory\nTraceback (most recent call last):\nFileNotFoundError: missing": "command failed",
            "Exit code 1\n---\ndescription: permission profiles\n---": "command failed",
            "Exit code 1\nThe request was rejected and the offer declined; denied_count=2": "command failed",
            "Documentation mentions permission and denied operations": "other",
            "Permission to use Bash has been denied by a PreToolUse hook": "permission or hook refusal",
            "Permission to use Edit has been denied.": "permission or hook refusal",
            "Tool use was denied by a permission rule.": "permission or hook refusal",
            "PreToolUse hook blocked the tool call": "permission or hook refusal",
            "Permission to use Bash requires approval": "permission or hook refusal",
            "Exit code 1\nbash: /tmp/script.sh: Permission denied\r\n": "permission or hook refusal",
            "Exit code 1\nPermissionError: [Errno 13] Permission denied: '/tmp/file'": "permission or hook refusal",
            "Permission denied": "permission or hook refusal",
            "The user doesn't want to proceed with this tool use. The tool use was rejected": "user declined tool use",
            "The user doesn't want to take this action right now. STOP what you are doing": "user declined tool use",
            "shell-guard refused this command: Permission denied": "shell-guard refusal",
            "pre-push review approval missing": "review or push gate refusal",
            "Exit code 1\nDocker permission configuration not found": "environment unavailable",
            "Exit code 1\n---\ndescription: Permission denied\n---": "command failed",
            "Exit code 1\nAccess is denied.\r\n": "permission or hook refusal",
            "Exit code 1\nPermissionError: [WinError 5] Access is denied: 'C:/work/file'": "permission or hook refusal",
            "Exit code 1\nThe documentation explains why access is denied.": "command failed",
            "Exit code 1\ncat: missing.txt: Permission denied": "permission or hook refusal",
            "Exit code 1\nerror: Permission denied": "permission or hook refusal",
            "Exit code 1\n---\ndescription: Example: Permission denied\n---": "command failed",
            "Exit code 1\nmetadata: Example: Permission denied": "command failed",
            "Exit code 1\nError: EACCES: permission denied, open '/root/file'": "permission or hook refusal",
            "Exit code 1\nEACCES: permission denied, mkdir '/root/dir'\r\n": "permission or hook refusal",
            "Exit code 1\nmetadata: Error: EACCES: permission denied, open '/root/file'": "command failed",
            "Exit code 1\npython3: can't open file '/root/example.py': [Errno 13] Permission denied": "permission or hook refusal",
            "Exit code 2\n/usr/bin/python3: can't open file '/root/example.py': [Errno 13] Permission denied": "permission or hook refusal",
            "Exit code 2\n./venv/bin/python3.13: can't open file '/root/example.py': [Errno 13] Permission denied": "permission or hook refusal",
            "Exit code 2\nC:\\Python313\\python.exe: can't open file 'C:\\private\\example.py': [Errno 13] Permission denied\r\n": "permission or hook refusal",
            "Exit code 2\npython3: can't open file '/missing.py': [Errno 2] No such file or directory": "command failed",
            "Exit code 1\ndescription: python3: can't open file '/root/example.py': [Errno 13] Permission denied": "command failed",
            "Exit code 1\nbash: line 1: /tmp/script.sh: Permission denied": "permission or hook refusal",
            "Exit code 1\nls: cannot access '/root/file': Permission denied": "permission or hook refusal",
            "Exit code 1\nfatal: could not open '/root/file': Permission denied": "permission or hook refusal",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(claude_transcripts.error_class(text), expected)

    def test_native_permission_diagnostics_and_metadata_lookalikes(self):
        diagnostics = (
            "error: insufficient permission for adding an object to repository database .git/objects",
            "rg: /tmp/private: Permission denied (os error 13)",
            "grep: /tmp/private: Permission denied",
            "sed: can't read /tmp/private: Permission denied",
            "PermissionError: [Errno 1] Operation not permitted: '/tmp/file'",
            "OSError: [Errno 1] Operation not permitted: '/tmp/file'",
        )
        for diagnostic in diagnostics:
            with self.subTest(diagnostic=diagnostic):
                self.assertEqual(
                    claude_transcripts.error_class("Exit code 1\n" + diagnostic),
                    "permission or hook refusal",
                )
                self.assertEqual(
                    claude_transcripts.error_class("Exit code 1\ndescription: " + diagnostic),
                    "command failed",
                )


if __name__ == "__main__":
    unittest.main()
