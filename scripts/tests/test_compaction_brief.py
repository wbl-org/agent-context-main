import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import compaction_brief

SESSION = "1eed4414-33e3-4cfc-9581-a31cb092055a"
PR = "https://github.com/wbl-org/agent-context/pull/601"


def line(kind: str, content, **extra) -> str:
    return json.dumps({"type": kind, "message": {"role": kind, "content": content}, **extra})


def user(text: str, **extra) -> str:
    return line("user", text, **extra)


def tool_use(identifier: str, name: str, arguments: dict) -> str:
    return line("assistant", [{"type": "tool_use", "id": identifier, "name": name, "input": arguments}])


def tool_result(identifier: str, text: str, error: bool = False) -> str:
    return line("user", [{"type": "tool_result", "tool_use_id": identifier, "content": text, "is_error": error}])


def governed_change() -> list[str]:
    return [
        tool_use("m", "Bash", {"command": "python scripts/resolve_instruction_scope.py --mode mutation"}),
        tool_result("m", "ok"),
        tool_use("e", "Bash", {"command": "git commit -m x"}),
        tool_result("e", "[main 1234567] x"),
    ]


def run_git(folder: Path, *arguments: str) -> None:
    subprocess.run(["git", "-C", str(folder), *arguments], check=True, capture_output=True)


class TranscriptCase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.transcript = self.root / "session.jsonl"

    def write(self, *lines: str) -> Path:
        self.transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self.transcript

    def collected(self, *lines: str) -> dict:
        return compaction_brief.collect(self.write(*lines))


class CollectTests(TranscriptCase):
    def test_keeps_the_last_plan_with_its_statuses(self):
        facts = self.collected(
            tool_use("a", "TodoWrite", {"todos": [{"content": "old", "status": "pending"}]}),
            tool_use("b", "TodoWrite", {"todos": [{"content": "write hook", "status": "completed"}, {"content": "test hook", "status": "in_progress"}]}),
        )
        self.assertEqual([todo["content"] for todo in facts["plan"]], ["write hook", "test hook"])

    def test_remembers_the_last_pull_request_seen(self):
        facts = self.collected(
            tool_use("a", "Bash", {"command": "gh pr create"}),
            tool_result("a", "https://github.com/wbl-org/agent-context/pull/12"),
            tool_use("b", "Bash", {"command": "gh pr view"}),
            tool_result("b", f"opened {PR} just now"),
        )
        self.assertEqual(facts["pull_request"], PR)

    def test_keeps_only_the_latest_failing_run_of_a_test_command(self):
        command = "python -m pytest scripts/tests/test_x.py"
        facts = self.collected(
            tool_use("a", "Bash", {"command": command}),
            tool_result("a", "FAILED scripts/tests/test_x.py::test_one - assert 1 == 2\n1 failed", error=True),
            tool_use("b", "Bash", {"command": "bun test claude-mods/shell-guard"}),
            tool_result("b", "(fail) rules > refuses a heredoc\n 1 fail", error=True),
        )
        self.assertEqual(set(facts["failing"]), {command, "bun test claude-mods/shell-guard"})
        self.assertIn("FAILED scripts/tests/test_x.py::test_one - assert 1 == 2", facts["failing"][command])
        again = self.collected(
            tool_use("a", "Bash", {"command": command}),
            tool_result("a", "FAILED scripts/tests/test_x.py::test_one", error=True),
            tool_use("c", "Bash", {"command": command}),
            tool_result("c", "1 passed"),
        )
        self.assertEqual(again["failing"], {})

    def test_a_failing_test_command_without_a_marker_line_keeps_its_last_output_line(self):
        facts = self.collected(
            tool_use("a", "Bash", {"command": "python -m unittest discover"}),
            tool_result("a", "Traceback\nImportError: no module named x", error=True),
        )
        self.assertEqual(facts["failing"]["python -m unittest discover"], ["exited with an error: ImportError: no module named x"])

    def test_a_command_that_is_not_a_test_is_ignored(self):
        facts = self.collected(tool_use("a", "Bash", {"command": "git status"}), tool_result("a", "FAILED to read", error=True))
        self.assertEqual(facts["failing"], {})

    def test_background_task_leaves_the_list_when_its_notification_arrives(self):
        facts = self.collected(
            tool_use("a", "Bash", {"command": "bun test --watch", "run_in_background": True}),
            tool_result("a", "Command running in background with ID: bg-1. Output is being written"),
            tool_use("b", "Bash", {"command": "python build.py", "run_in_background": True}),
            tool_result("b", "Command running in background with ID: bg-2."),
            user("<task-notification><task-id>bg-1</task-id><status>completed</status></task-notification>"),
        )
        self.assertEqual(facts["background"], {"bg-2": "python build.py"})

    def test_a_notification_delivered_mid_turn_ends_its_task(self):
        facts = self.collected(
            tool_use("a", "Bash", {"command": "python slow.py", "run_in_background": True}),
            tool_result("a", "Command running in background with ID: bg-1."),
            tool_use("b", "Bash", {"command": "python other.py", "run_in_background": True}),
            tool_result("b", "Command running in background with ID: bg-2."),
            json.dumps({"type": "attachment", "attachment": {
                "type": "queued_command", "commandMode": "task-notification",
                "prompt": "<task-notification>\n<task-id>bg-1</task-id>\n<status>completed</status>\n</task-notification>",
            }}),
            json.dumps({"type": "attachment", "attachment": {
                "type": "queued_command", "commandMode": "prompt",
                "prompt": "why did <task-id>bg-2</task-id> say <status>completed</status>?",
            }}),
        )
        self.assertEqual(facts["background"], {"bg-2": "python other.py"})

    def test_a_command_the_client_moved_to_the_background_is_listed(self):
        facts = self.collected(
            tool_use("a", "Bash", {"command": "python -m pytest", "timeout": 400000}),
            tool_result("a", "Command did not complete within its 400s timeout and was moved to the background (ID: bg-1). "
                             "Output is being written to: C:\\tasks\\bg-1.output"),
            tool_use("b", "PowerShell", {"command": "npm run build"}),
            tool_result("b", "Command was manually backgrounded by user with ID: bg-2. Output is being written to: x"),
            tool_use("c", "Bash", {"command": "cat notes.txt"}),
            tool_result("c", "notes: Command running in background with ID: bg-3."),
            tool_use("d", "Bash", {"command": "python slow.py"}),
            tool_result("d", "OK (skipped=1)\nCommand was moved to the background (ID: bg-4) after running for 180s. Output is being written to: x"),
            tool_use("e", "Bash", {"command": "python quiet.py"}),
            line("user", [{"type": "tool_result", "tool_use_id": "e", "content": "no notice text"}],
                 toolUseResult={"backgroundTaskId": "bg-5"}),
            user("<task-notification><task-id>bg-2</task-id><status>timed_out</status></task-notification>"),
        )
        self.assertEqual(facts["background"], {"bg-1": "python -m pytest", "bg-4": "python slow.py", "bg-5": "python quiet.py"})

    def test_the_users_words_skip_reminders_notifications_and_tool_results(self):
        facts = self.collected(
            user("Livrer le hook"),
            user("<system-reminder>noise</system-reminder>"),
            user("<task-notification><task-id>x</task-id></task-notification>"),
            user("meta text", isMeta=True),
            user("summary of the earlier part", isCompactSummary=True),
            tool_result("z", "output"),
            user("<command-name>/x</command-name><command-args>pas de BREAKING CHANGE</command-args>"),
            line("user", [{"type": "text", "text": "garde le modele"}, {"type": "text", "text": "<system-reminder>more</system-reminder>"}]),
        )
        self.assertEqual(facts["humans"], ["Livrer le hook", "pas de BREAKING CHANGE", "garde le modele"])

    def test_only_the_last_five_user_messages_are_kept(self):
        facts = self.collected(*[user(f"message {number}") for number in range(8)])
        self.assertEqual(facts["humans"], [f"message {number}" for number in range(3, 8)])

    def test_sidechain_events_and_unreadable_lines_are_skipped(self):
        facts = self.collected(
            "not json",
            "[1, 2]",
            user("from a subagent", isSidechain=True),
            user("from the user", cwd="C:/work/repo"),
        )
        self.assertEqual(facts["humans"], ["from the user"])
        self.assertEqual(facts["cwd"], "C:/work/repo")


class RenderTests(TranscriptCase):
    def test_a_folder_outside_git_gets_no_git_sections(self):
        brief = compaction_brief.build(
            self.write(user("hello"), tool_use("a", "TodoWrite", {"todos": [{"content": "step", "status": "in_progress"}]})),
            str(self.root),
            SESSION,
            "auto",
        )
        self.assertIn("before a auto compaction", brief)
        self.assertIn(f"Session {SESSION}", brief)
        self.assertIn("- [>] step", brief)
        self.assertIn('- "hello"', brief)
        self.assertNotIn("Branch ", brief)
        self.assertNotIn("Uncommitted files", brief)
        self.assertNotIn("Background tasks", brief)

    def test_a_repository_gives_branch_worktree_and_uncommitted_files(self):
        repository = self.root / "repo"
        repository.mkdir()
        run_git(repository, "init", "-b", "work")
        run_git(repository, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "--allow-empty", "-m", "first")
        (repository / "changed.txt").write_text("x", encoding="utf-8")
        brief = compaction_brief.build(self.write(user("go")), str(repository), SESSION, "manual")
        self.assertIn("Branch work | HEAD", brief)
        self.assertIn("first", brief)
        self.assertIn("main checkout", brief)
        self.assertIn("?? changed.txt", brief)

    def test_a_long_status_is_cut_with_a_count(self):
        status = "\n".join(f"?? file{number}.txt" for number in range(45))
        with mock.patch.object(compaction_brief, "git", side_effect=lambda cwd, *arguments: status if arguments[0] == "status" else ""):
            brief = compaction_brief.build(self.write(user("go")), str(self.root), SESSION, "auto")
        self.assertIn("file29.txt", brief)
        self.assertNotIn("file30.txt", brief)
        self.assertIn("...and 15 more", brief)

    def test_a_huge_brief_is_cut(self):
        brief = compaction_brief.build(self.write(*[user("x" * 2000) for _ in range(5)] + [tool_use("a", "TodoWrite", {"todos": [{"content": "y" * 150, "status": "pending"}] * 80})]), str(self.root))
        self.assertLessEqual(len(brief), compaction_brief.MAX_BRIEF_CHARS + 10)
        self.assertTrue(brief.endswith("(cut)"))

    def test_git_that_is_missing_gives_an_empty_answer(self):
        with mock.patch.object(compaction_brief.subprocess, "run", side_effect=OSError):
            self.assertEqual(compaction_brief.git(str(self.root), "status"), "")


class SaveAndRestoreTests(TranscriptCase):
    def setUp(self):
        super().setUp()
        self.agents = self.root / "agents"
        self.hook = {"session_id": SESSION, "transcript_path": str(self.write(user("go"))), "cwd": str(self.root), "trigger": "auto"}

    def test_save_writes_the_brief_and_restore_gives_it_back_after_a_compaction(self):
        target = compaction_brief.save(self.hook, self.agents)
        self.assertEqual(target, self.agents / "compaction-briefs" / f"{SESSION}.md")
        context = compaction_brief.restore_context({"session_id": SESSION, "source": "compact"}, self.agents)
        self.assertIn("A compaction just happened", context)
        self.assertIn('- "go"', context)

    def test_restore_is_silent_for_other_sources_and_without_a_brief(self):
        compaction_brief.save(self.hook, self.agents)
        for source in ("startup", "resume", "clear", ""):
            self.assertIsNone(compaction_brief.restore_context({"session_id": SESSION, "source": source}, self.agents))
        self.assertIsNone(compaction_brief.restore_context({"session_id": "other", "source": "compact"}, self.agents))
        self.assertIsNone(compaction_brief.restore_context({"source": "compact"}, self.agents))

    def test_save_does_nothing_without_a_session_or_a_readable_transcript(self):
        self.assertIsNone(compaction_brief.save({**self.hook, "session_id": ""}, self.agents))
        self.assertIsNone(compaction_brief.save({**self.hook, "transcript_path": str(self.root / "missing.jsonl")}, self.agents))
        self.assertFalse(self.agents.exists())

    def test_a_failed_save_leaves_no_brief_of_an_earlier_compaction(self):
        compaction_brief.save(self.hook, self.agents)
        compaction_brief.save({**self.hook, "transcript_path": str(self.root / "missing.jsonl")}, self.agents)
        self.assertIsNone(compaction_brief.restore_context({"session_id": SESSION, "source": "compact"}, self.agents))
        compaction_brief.save(self.hook, self.agents)
        with mock.patch.object(compaction_brief, "render", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
            compaction_brief.save(self.hook, self.agents)
        self.assertIsNone(compaction_brief.restore_context({"session_id": SESSION, "source": "compact"}, self.agents))

    @unittest.skipUnless(importlib.util.find_spec("finisher_check"), "finisher_check.py is not in this checkout")
    def test_the_brief_names_the_missing_plan_and_handoff_of_a_governed_run(self):
        changed = governed_change()
        agents = self.root / "agents"
        hook = {"session_id": SESSION, "transcript_path": str(self.write(*changed)), "cwd": str(self.root)}
        brief = compaction_brief.save(hook, agents).read_text(encoding="utf-8")
        self.assertIn("## Agent Context run: files changed, not closed yet\n- Plan: none seen", brief)
        self.assertIn("- Stage 8 handoff: none since the last change", brief)
        self.assertIn("Plan: none seen", compaction_brief.build(self.transcript))
        self.write(*changed, tool_use("s", "Skill", {"skill": "agent-context-maintainer"}), tool_result("s", "ok"))
        self.assertNotIn("Agent Context run", compaction_brief.save(hook, agents).read_text(encoding="utf-8"))

    def test_the_brief_is_saved_before_the_run_state_and_without_it_on_a_failure(self):
        agents = self.root / "agents"
        hook = {"session_id": SESSION, "transcript_path": str(self.write(user("keep this")))}
        seen = []

        def state(_):
            seen.append(compaction_brief.brief_path(agents, SESSION).read_text(encoding="utf-8"))
            return ["Plan: none seen"]

        with mock.patch.object(compaction_brief, "run_state", side_effect=state):
            brief = compaction_brief.save(hook, agents).read_text(encoding="utf-8")
        self.assertIn("keep this", seen[0])
        self.assertNotIn("Plan: none seen", seen[0])
        self.assertIn("Plan: none seen", brief)

    def test_a_checkout_without_the_finisher_check_saves_the_brief_without_the_run_section(self):
        scripts = self.root / "scripts"
        scripts.mkdir()
        for source in SCRIPTS.glob("*.py"):
            if source.name != "finisher_check.py":
                shutil.copy2(source, scripts)
        agents = self.root / "agents"
        transcript = self.write(user("keep this"), *governed_change())
        environment = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}
        result = subprocess.run(
            [sys.executable, str(scripts / "compaction_brief.py"), "save", "--agents-path", str(agents)],
            input=json.dumps({"session_id": SESSION, "transcript_path": str(transcript)}),
            capture_output=True, text=True, encoding="utf-8", cwd=self.root, env=environment,
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        brief = compaction_brief.brief_path(agents, SESSION).read_text(encoding="utf-8")
        self.assertIn("keep this", brief)
        self.assertNotIn("Agent Context run", brief)

    def test_a_session_id_cannot_leave_the_briefs_folder(self):
        target = compaction_brief.save({**self.hook, "session_id": "../../evil"}, self.agents)
        self.assertEqual(target.parent, self.agents / "compaction-briefs")
        self.assertEqual(target.name, "evil.md")

    def test_save_prunes_old_briefs_only(self):
        folder = self.agents / "compaction-briefs"
        folder.mkdir(parents=True)
        old = folder / "old.md"
        recent = folder / "recent.md"
        old.write_text("x", encoding="utf-8")
        recent.write_text("x", encoding="utf-8")
        ancient = old.stat().st_mtime - 30 * 86400
        os.utime(old, (ancient, ancient))
        compaction_brief.save(self.hook, self.agents)
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())

    def test_a_brief_over_the_context_limit_is_cut_with_its_path(self):
        folder = self.agents / "compaction-briefs"
        folder.mkdir(parents=True)
        (folder / f"{SESSION}.md").write_text("z" * (compaction_brief.MAX_CONTEXT_CHARS + 500), encoding="utf-8")
        context = compaction_brief.restore_context({"session_id": SESSION, "source": "compact"}, self.agents)
        self.assertIn("(cut; full file:", context)


class CommandTests(TranscriptCase):
    def run_main(self, argv: list[str], stdin: str) -> tuple[int, str]:
        output = io.StringIO()
        with mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin.encode("utf-8")))), mock.patch.object(
            compaction_brief, "default_agents", return_value=self.root / "agents"
        ), redirect_stdout(output):
            return compaction_brief.main(argv), output.getvalue()

    def hook_input(self, **extra) -> str:
        return json.dumps({"session_id": SESSION, "transcript_path": str(self.write(user("décidé: garder ça"))), "cwd": str(self.root), "trigger": "manual", **extra})

    def test_save_prints_nothing_and_restore_prints_ascii_json_for_a_compaction(self):
        code, printed = self.run_main(["save"], self.hook_input())
        self.assertEqual((code, printed), (0, ""))
        code, printed = self.run_main(["restore"], json.dumps({"session_id": SESSION, "source": "compact"}))
        self.assertEqual(code, 0)
        printed.encode("ascii")
        self.assertIn("garder ça", json.loads(printed)["additionalContext"])

    def test_agents_path_overrides_the_default_folder(self):
        elsewhere = self.root / "elsewhere"
        self.run_main(["save", "--agents-path", str(elsewhere)], self.hook_input())
        self.assertTrue((elsewhere / "compaction-briefs" / f"{SESSION}.md").is_file())
        self.assertFalse((self.root / "agents").exists())
        _, printed = self.run_main(["restore", "--agents-path", str(elsewhere)], json.dumps({"session_id": SESSION, "source": "compact"}))
        self.assertIn("A compaction just happened", json.loads(printed)["additionalContext"])

    def test_restore_prints_nothing_for_another_source(self):
        self.run_main(["save"], self.hook_input())
        self.assertEqual(self.run_main(["restore"], json.dumps({"session_id": SESSION, "source": "startup"})), (0, ""))

    def test_any_failure_still_exits_zero(self):
        for command in ("save", "restore"):
            self.assertEqual(self.run_main([command], "not json"), (0, ""))
            self.assertEqual(self.run_main([command], ""), (0, ""))
        with mock.patch.object(compaction_brief, "save", side_effect=RuntimeError("boom")):
            self.assertEqual(self.run_main(["save"], self.hook_input()), (0, ""))

    def test_a_hook_input_with_a_byte_order_mark_is_read(self):
        code, _ = self.run_main(["save"], "\ufeff" + self.hook_input())
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "agents" / "compaction-briefs" / f"{SESSION}.md").is_file())

    def test_build_prints_the_brief_of_a_transcript(self):
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(sys, "stdout", stdout):
            code = compaction_brief.main(["build", "--transcript", str(self.write(user("bonjour"))), "--cwd", str(self.root)])
        self.assertEqual(code, 0)
        self.assertIn('- "bonjour"', stdout.buffer.getvalue().decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
