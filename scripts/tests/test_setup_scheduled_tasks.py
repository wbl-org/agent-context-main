from __future__ import annotations

import concurrent.futures
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from scripts.tests.support import bound_module_run
from scripts.tests.test_setup_core import ROOT, SetupTestCase, run_git, write_files
from agent_context_setup import scheduled_tasks
from agent_context_setup.paths import SetupError
from agent_context_setup.session_sync import LOCK_FILE, SyncLock, hook_payload, run_sync

setUpModule = bound_module_run

HELPER = ROOT / "setup" / "claude-local" / "claude_scheduled_tasks.py"
REAL_TIME_OTHER_READER = 1
REAL_TIME_BUSY_LOCK = 0.2
PROMPT = "---\nname: {name}\ndescription: Fixture task {name}.\n---\nWork in {{{{checkoutPath}}}} with {{{{agentContextPath}}}}.\n"


def definition(repository: str, cron: str = "0 9 * * 1-5", enabled: bool = True, **extra: object) -> str:
    return json.dumps({"schemaVersion": 1, "repository": repository, "cron": cron, "enabled": enabled, **extra}, indent=2) + "\n"


def task_files(name: str, repository: str, prompt: str | None = None, **metadata: object) -> dict[str, str]:
    prefix = f".agents/scheduled-tasks/{name}"
    return {
        f"{prefix}/SKILL.md": prompt if prompt is not None else PROMPT.format(name=name),
        f"{prefix}/task.json": definition(repository, **metadata),
    }


class CronTests(unittest.TestCase):
    def test_numeric_expressions_within_the_desktop_bounds_are_accepted(self):
        for expression in ("0 12 * * 1-5", "15 8-17 * * 1-5", "*/30 * * * *", "0 0 1,15 1-12/3 0", "59 23 31 12 6"):
            self.assertIsNone(scheduled_tasks.validate_cron(expression), expression)

    def test_invalid_expressions_are_refused_with_a_reason(self):
        cases = {
            "0 9 * * 7": "within 0-6",
            "0 9 * * MON": "numbers",
            "0 9 * *": "exactly five fields",
            "0  9 * * *": "exactly five fields",
            "60 9 * * *": "within 0-59",
            "0 9 0 * *": "within 1-31",
            "*/0 * * * *": "step below 1",
            "0 9-5 * * *": "within 0-23",
            "": "non-empty",
        }
        for expression, reason in cases.items():
            self.assertIn(reason, scheduled_tasks.validate_cron(expression), expression)
        self.assertIn("non-empty", scheduled_tasks.validate_cron(None))


class PromptTests(unittest.TestCase):
    def test_frontmatter_values_and_body_are_split(self):
        values, body = scheduled_tasks.parse_prompt("---\r\nname: a-task\r\ndescription: \"Quoted: text\"\r\n---\r\nDo it.\r\n")

        self.assertEqual(values, {"name": "a-task", "description": "Quoted: text"})
        self.assertEqual(body, "Do it.\r\n")

    def test_malformed_prompts_are_refused(self):
        cases = {
            "name: a\n---\nBody\n": "must start",
            "---\nname: a\ndescription: d\n": "not closed",
            "---\nname: a\n---\nBody\n": "lacks description",
            "---\nname: a\ndescription: d\nmodel: x\n---\nBody\n": "model: x",
            "---\nname: a\nname: b\ndescription: d\n---\nBody\n": "name: b",
            "---\nname: a\ndescription: d\n---\n \n": "empty prompt",
        }
        for text, reason in cases.items():
            with self.assertRaises(ValueError) as raised:
                scheduled_tasks.parse_prompt(text)
            self.assertIn(reason, str(raised.exception))


class DefinitionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="acst-"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.checkout = self.base / "checkout"
        self.source = scheduled_tasks.TaskSource(str(self.checkout), "owner/app", True)

    def write(self, name: str, **files: str) -> Path:
        directory = self.checkout / ".agents" / "scheduled-tasks" / name
        write_files(directory, files)
        return directory

    def assert_invalid(self, reason: str, name: str = "a-task", **files: str) -> None:
        defaults = {"SKILL.md": PROMPT.format(name=name), "task.json": definition("Owner/App")}
        defaults.update(files)
        directory = self.write(name, **defaults)
        with self.assertRaises(ValueError) as raised:
            scheduled_tasks.read_task(str(directory), self.source)
        self.assertIn(reason, str(raised.exception))
        shutil.rmtree(directory)

    def test_a_valid_task_is_read_with_its_metadata(self):
        directory = self.write(
            "a-task", **{"SKILL.md": PROMPT.format(name="a-task"), "task.json": definition("Owner/App", "5 4 * * *", False, worktree=True)}
        )

        task = scheduled_tasks.read_task(str(directory), self.source)

        self.assertEqual(
            (task.task_id, task.description, task.cron, task.enabled, task.worktree, task.repository),
            ("a-task", "Fixture task a-task.", "5 4 * * *", False, True, "Owner/App"),
        )

    def test_invalid_definitions_name_their_problem(self):
        self.assert_invalid("kebab-case", name="A_Task")
        self.assert_invalid("must equal the directory name", **{"SKILL.md": PROMPT.format(name="other")})
        self.assert_invalid("unknown placeholder(s): homePath", **{"SKILL.md": PROMPT.format(name="a-task") + "{{homePath}}\n"})
        self.assert_invalid("machine-specific path", **{"SKILL.md": PROMPT.format(name="a-task") + "Read C:\\src\\app.\n"})
        self.assert_invalid("machine-specific path", **{"SKILL.md": PROMPT.format(name="a-task") + "Read /home/me/app.\n"})
        self.assert_invalid("unknown key(s): jitter", **{"task.json": definition("Owner/App", jitter=5)})
        self.assert_invalid("not the declaring checkout's origin", **{"task.json": definition("Owner/Other")})
        self.assert_invalid("schemaVersion must be 1", **{"task.json": json.dumps({"schemaVersion": 2})})
        self.assert_invalid("enabled must be true or false", **{"task.json": definition("Owner/App", enabled="yes")})
        self.assert_invalid("worktree must be true or false", **{"task.json": definition("Owner/App", worktree=1)})
        self.assert_invalid("within 0-6", **{"task.json": definition("Owner/App", "0 9 * * 7")})
        self.assert_invalid("unexpected file(s): notes.md", **{"notes.md": "Notes.\n"})
        self.assert_invalid("not UTF-8", **{"SKILL.md": "---\nname: a-task\ndescription: \xe9\n---\nBody\n".encode("latin-1")})

    def test_the_transferred_agent_context_name_matches_its_alias(self):
        source = scheduled_tasks.TaskSource(str(self.checkout), scheduled_tasks.canonical_repository("WBLD4A/agent-context"), True)
        directory = self.write(
            "a-task", **{"SKILL.md": PROMPT.format(name="a-task"), "task.json": definition("wbl-org/agent-context")}
        )

        self.assertEqual(scheduled_tasks.read_task(str(directory), source).repository, "wbl-org/agent-context")

    def test_a_task_declared_twice_with_the_agent_context_checkout_is_an_error(self):
        other = self.base / "other"
        write_files(other / ".agents" / "scheduled-tasks" / "a-task", {"SKILL.md": PROMPT.format(name="a-task"), "task.json": definition("Owner/Lib")})
        self.write("a-task", **{"SKILL.md": PROMPT.format(name="a-task"), "task.json": definition("Owner/App")})
        self.write("b-task", **{"SKILL.md": PROMPT.format(name="b-task"), "task.json": definition("Owner/App")})

        discovery = scheduled_tasks.discover([self.source, scheduled_tasks.TaskSource(str(other), "owner/lib", False)])

        self.assertEqual([task.task_id for task in discovery.tasks], ["b-task"])
        self.assertIn("a-task", discovery.skipped)
        self.assertIn("declared more than once", discovery.errors[0])

    def test_a_fork_of_the_declaring_repository_skips_its_tasks_with_a_warning(self):
        self.write("a-task", **{"SKILL.md": PROMPT.format(name="a-task"), "task.json": definition("Owner/App")})
        fork = scheduled_tasks.TaskSource(str(self.checkout), "someone/app", True)

        discovery = scheduled_tasks.discover([fork])

        self.assertEqual((discovery.tasks, discovery.errors), ([], []))
        self.assertIn("a-task", discovery.skipped)
        self.assertIn("is not the declaring checkout's origin 'someone/app'", discovery.warnings[0])

    def test_a_task_declared_twice_by_application_checkouts_is_only_a_warning(self):
        other = self.base / "other"
        write_files(other / ".agents" / "scheduled-tasks" / "a-task", {"SKILL.md": PROMPT.format(name="a-task"), "task.json": definition("Owner/Lib")})
        self.write("a-task", **{"SKILL.md": PROMPT.format(name="a-task"), "task.json": definition("Owner/App")})
        sources = [
            scheduled_tasks.TaskSource(str(self.checkout), "owner/app", False),
            scheduled_tasks.TaskSource(str(other), "owner/lib", False),
        ]

        discovery = scheduled_tasks.discover(sources)

        self.assertEqual((discovery.tasks, discovery.errors), ([], []))
        self.assertIn("declared more than once", discovery.warnings[0])

    def test_an_invalid_application_task_is_only_a_warning(self):
        self.write("a-task", **{"SKILL.md": PROMPT.format(name="a-task"), "task.json": definition("Owner/Other")})

        discovery = scheduled_tasks.discover([scheduled_tasks.TaskSource(str(self.checkout), "owner/app", False)])

        self.assertEqual((discovery.tasks, discovery.errors), ([], []))
        self.assertIn("not the declaring checkout's origin", discovery.warnings[0])

    def test_the_repository_definitions_are_valid(self):
        source = scheduled_tasks.TaskSource(str(ROOT), scheduled_tasks.canonical_repository("wbl-org/agent-context"), True)

        discovery = scheduled_tasks.discover([source])

        self.assertEqual(discovery.errors, [])
        if not (ROOT / ".agents" / "scheduled-tasks" / "weekly-workstation-health").is_dir():
            self.skipTest("the workstation health task is private")
        self.assertEqual(
            [task.task_id for task in discovery.tasks],
            ["cleanup-docker-stacks", "compact-docker-disk", "correction-miner", "follow-up-triage", "weekly-workstation-health"],
        )
        health = discovery.tasks[-1]
        self.assertEqual((health.cron, health.enabled, health.worktree), ("30 8 * * 1", True, False))

    def test_a_prompt_without_a_definition_is_not_a_desktop_task(self):
        self.write("hosted-task", **{"SKILL.md": PROMPT.format(name="hosted-task")})
        self.write("a-task", **{"SKILL.md": PROMPT.format(name="a-task"), "task.json": definition("Owner/App")})

        discovery = scheduled_tasks.discover([self.source])

        self.assertEqual([task.task_id for task in discovery.tasks], ["a-task"])
        self.assertEqual((discovery.errors, discovery.warnings, discovery.skipped), ([], [], set()))


class InstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="acst-"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.checkout = self.base / "agent-context"
        self.agents = self.base / ".agents"
        self.claude = self.base / ".claude"
        self.sources = [scheduled_tasks.TaskSource(str(self.checkout), "owner/app", True)]
        self.declare("a-task")

    def declare(self, name: str, prompt: str | None = None, **metadata: object) -> None:
        write_files(self.checkout, task_files(name, "Owner/App", prompt, **metadata))

    def install(self) -> dict[str, object]:
        return scheduled_tasks.install(self.sources, str(self.checkout), str(self.claude), str(self.agents))

    def check(self) -> dict[str, object]:
        return scheduled_tasks.check(self.sources, str(self.checkout), str(self.claude), str(self.agents))

    def prompt(self, name: str = "a-task") -> Path:
        return self.claude / "scheduled-tasks" / name / "SKILL.md"

    def backups(self, name: str = "a-task") -> list[str]:
        return sorted(entry for entry in os.listdir(self.prompt(name).parent) if ".backup-" in entry)

    def test_the_prompt_is_rendered_recorded_and_pending_registration(self):
        result = self.install()

        self.assertEqual((result["status"], result["installed"], result["updated"]), ("installed", ["a-task"], []))
        self.assertEqual(
            self.prompt().read_text(encoding="utf-8"),
            f"---\nname: a-task\ndescription: Fixture task a-task.\n---\nWork in {self.checkout} with {self.checkout}.\n",
        )
        self.assertEqual(
            result["pending"],
            [
                {
                    "action": "register",
                    "taskId": "a-task",
                    "description": "Fixture task a-task.",
                    "cronExpression": "0 9 * * 1-5",
                    "enabled": True,
                    "folder": str(self.checkout),
                    "worktree": False,
                    "repository": "Owner/App",
                    "promptPath": str(self.prompt()),
                }
            ],
        )
        self.assertEqual(self.check()["status"], "present")

    def test_an_unchanged_rerun_writes_nothing(self):
        self.install()
        ownership = self.agents / scheduled_tasks.OWNERSHIP_FILE
        before = (ownership.stat().st_mtime_ns, self.prompt().stat().st_mtime_ns)

        result = self.install()

        self.assertEqual((result["installed"], result["updated"], result["removed"]), ([], [], []))
        self.assertEqual((ownership.stat().st_mtime_ns, self.prompt().stat().st_mtime_ns), before)

    def test_a_confirmed_task_is_pending_again_only_when_its_definition_changes(self):
        self.install()
        confirmed = scheduled_tasks.confirm(str(self.agents), "a-task", "registered")
        self.assertEqual(confirmed["pending"], [])
        self.assertEqual(self.install()["pending"], [])

        self.declare("a-task", cron="30 7 * * *")
        result = self.install()

        self.assertEqual([(item["action"], item["cronExpression"]) for item in result["pending"]], [("update", "30 7 * * *")])
        self.assertEqual(result["updated"], [])

    def test_a_skipped_task_stops_the_reminder(self):
        self.install()

        self.assertEqual(scheduled_tasks.confirm(str(self.agents), "a-task", "skipped")["pending"], [])
        self.assertEqual(self.install()["pending"], [])

    def test_a_skipped_task_whose_definition_changes_is_registered_not_updated(self):
        self.install()
        scheduled_tasks.confirm(str(self.agents), "a-task", "skipped")
        self.declare("a-task", cron="30 7 * * *")

        pending = self.install()["pending"]

        self.assertEqual([(item["action"], item["cronExpression"]) for item in pending], [("register", "30 7 * * *")])
        lines = scheduled_tasks.pending_lines(pending, "python confirm", "python release")
        self.assertIn("Register scheduled task `a-task`", lines[0])
        self.assertIn("`python release --task <id>`", lines[-1])

    def test_a_locally_edited_prompt_is_backed_up_and_replaced(self):
        self.install()
        self.prompt().write_text("---\nname: a-task\ndescription: Edited.\n---\nEdited.\n", encoding="utf-8")
        self.assertEqual(self.check()["status"], "drift")

        result = self.install()

        self.assertEqual(result["updated"], ["a-task"])
        self.assertEqual(len(self.backups()), 1)
        self.assertIn("setup did not write", result["warnings"][0])
        self.assertEqual(self.check()["status"], "present")

    def test_a_prompt_the_desktop_app_rewrote_equivalently_is_restored_without_backup(self):
        self.install()
        self.prompt().write_bytes(
            f"---\r\nname: a-task\r\ndescription: \"Fixture task a-task.\"\r\n---\r\n\r\nWork in {self.checkout} with {self.checkout}.  \r\n".encode()
        )

        result = self.install()

        self.assertEqual((result["updated"], result["backups"]), (["a-task"], []))
        self.assertEqual(self.check()["status"], "present")

    def test_a_prompt_setup_wrote_is_replaced_without_backup(self):
        self.install()
        self.declare("a-task", prompt="---\nname: a-task\ndescription: New.\n---\nNew prompt.\n")

        result = self.install()

        self.assertEqual((result["updated"], result["backups"]), (["a-task"], []))
        self.assertEqual(self.backups(), [])

    def test_a_hand_made_task_with_the_same_id_is_backed_up(self):
        write_files(self.claude / "scheduled-tasks" / "a-task", {"SKILL.md": "---\nname: a-task\ndescription: Mine.\n---\nMine.\n"})

        result = self.install()

        self.assertEqual(result["updated"], ["a-task"])
        self.assertEqual(len(self.backups()), 1)

    def test_a_retired_registered_task_loses_its_prompt_and_waits_for_retirement(self):
        self.install()
        scheduled_tasks.confirm(str(self.agents), "a-task", "registered")
        shutil.rmtree(self.checkout / ".agents" / "scheduled-tasks" / "a-task")

        result = self.install()

        self.assertEqual(result["removed"], ["a-task"])
        self.assertFalse(self.prompt().parent.exists())
        self.assertEqual([(item["action"], item["taskId"]) for item in result["pending"]], [("retire", "a-task")])
        self.assertEqual(self.check()["status"], "present")
        self.assertEqual(scheduled_tasks.confirm(str(self.agents), "a-task", "retired")["pending"], [])
        with self.assertRaises(SetupError):
            scheduled_tasks.confirm(str(self.agents), "a-task", "retired")

    def test_an_unregistered_retired_task_needs_no_retirement(self):
        self.install()
        shutil.rmtree(self.checkout / ".agents" / "scheduled-tasks" / "a-task")

        self.assertEqual(self.install()["pending"], [])

    def test_a_task_that_loses_its_definition_is_removed_and_its_prompt_source_kept(self):
        self.install()
        source = self.checkout / ".agents" / "scheduled-tasks" / "a-task"
        (source / "task.json").unlink()

        result = self.install()

        self.assertEqual((result["removed"], result["pending"], result["errors"]), (["a-task"], [], []))
        self.assertFalse(self.prompt().parent.exists())
        self.assertTrue((source / "SKILL.md").is_file())
        self.assertEqual(self.check()["status"], "present")

    def test_a_retired_task_edited_locally_keeps_its_prompt(self):
        self.install()
        self.prompt().write_text("Edited.\n", encoding="utf-8")
        shutil.rmtree(self.checkout / ".agents" / "scheduled-tasks" / "a-task")

        result = self.install()

        self.assertEqual(result["removed"], [])
        self.assertTrue(self.prompt().is_file())
        self.assertIn("changed locally and was kept", result["warnings"][0])

    def test_an_invalid_required_definition_writes_nothing(self):
        self.declare("b-task", cron="0 9 * * 7")

        result = self.install()

        self.assertEqual(result["status"], "invalid")
        self.assertFalse(self.prompt().exists())
        self.assertFalse((self.agents / scheduled_tasks.OWNERSHIP_FILE).exists())
        self.assertEqual(scheduled_tasks.preflight(self.sources, str(self.claude), str(self.agents))["status"], "invalid")

    def test_a_task_skipped_as_invalid_keeps_its_installed_prompt(self):
        application = scheduled_tasks.TaskSource(str(self.checkout), "owner/app", False)
        self.sources = [application]
        self.install()
        self.declare("a-task", cron="bad")

        result = self.install()

        self.assertEqual((result["removed"], result["errors"]), ([], []))
        self.assertTrue(self.prompt().is_file())
        self.assertIn("a-task", json.loads((self.agents / scheduled_tasks.OWNERSHIP_FILE).read_text(encoding="utf-8"))["tasks"])

    def test_a_non_regular_target_is_refused(self):
        (self.prompt()).mkdir(parents=True)

        with self.assertRaises(SetupError):
            self.install()
        self.assertEqual(scheduled_tasks.preflight(self.sources, str(self.claude), str(self.agents))["status"], "invalid")

    def test_check_reports_missing_and_obsolete_records(self):
        self.assertIn("is not installed", self.check()["errors"][0])
        self.install()
        ownership = self.agents / scheduled_tasks.OWNERSHIP_FILE
        data = json.loads(ownership.read_text(encoding="utf-8"))
        data["tasks"]["gone"] = {"sha256": "0"}
        ownership.write_text(json.dumps(data), encoding="utf-8")

        self.assertIn("Obsolete scheduled task 'gone'", self.check()["errors"][0])

    def test_an_unknown_ownership_file_is_refused(self):
        write_files(self.agents, {scheduled_tasks.OWNERSHIP_FILE: json.dumps({"schemaVersion": 9})})

        with self.assertRaises(SetupError):
            self.install()

    def test_pending_lines_name_the_registration_and_the_confirmation(self):
        pending = self.install()["pending"]
        pending.append({"action": "retire", "taskId": "old-task"})

        lines = scheduled_tasks.pending_lines(pending, "python confirm")

        self.assertEqual(len(lines), 3)
        self.assertIn("Register scheduled task `a-task`", lines[0])
        self.assertIn("cron `0 9 * * 1-5`, active", lines[0])
        self.assertEqual(lines[1], "- Retire scheduled task `old-task`: it is no longer declared.")
        self.assertIn("`python confirm --task <id> --outcome registered`", lines[2])
        self.assertIn("`python confirm --task <id> --outcome retired`", lines[2])
        self.assertIn("or one without the Claude desktop scheduled-tasks tools, leaves to an interactive desktop session", lines[2])

    def test_the_steps_follow_the_task_lines_once_and_cover_only_the_pending_actions(self):
        first = self.install()["pending"][0]
        pending = [first, {**first, "taskId": "b-task", "action": "update", "enabled": False, "worktree": True}]

        lines = scheduled_tasks.pending_lines(pending, "python confirm", "python release")

        self.assertEqual(len(lines), 3)
        self.assertIn("Update scheduled task `b-task`", lines[1])
        self.assertIn("paused", lines[1])
        self.assertIn("worktree on", lines[1])
        self.assertEqual("\n".join(lines).count("python confirm"), 1)
        self.assertEqual("\n".join(lines).count("python release"), 1)
        self.assertIn("To update a task, call `update_scheduled_task`", lines[2])
        self.assertNotIn("retire", lines[2])
        self.assertEqual(scheduled_tasks.pending_lines([], "python confirm"), [])

    def test_a_register_line_releases_the_folder_before_creating_and_leaves_folder_and_worktree_to_the_user(self):
        pending = self.install()["pending"]

        task, steps = scheduled_tasks.pending_lines(pending, "python confirm", "python release")

        self.assertIn(f"folder `{self.checkout}`, worktree off", task)
        self.assertIn("`list_scheduled_tasks`", steps)
        self.assertIn("`python release --task <id>`", steps)
        self.assertIn("`create_scheduled_task`", steps)
        self.assertIn("ask the user to set those of the task's line in its Edit form", steps)

    def test_overlapping_confirmations_are_both_kept(self):
        self.declare("b-task")
        self.install()
        read = scheduled_tasks.read_ownership
        both_read = threading.Barrier(2)

        def read_then_wait(path):
            ownership = read(path)
            with contextlib.suppress(threading.BrokenBarrierError):
                both_read.wait(timeout=REAL_TIME_OTHER_READER)
            return ownership

        with mock.patch.object(scheduled_tasks, "read_ownership", read_then_wait):
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                calls = [pool.submit(scheduled_tasks.confirm, str(self.agents), task, "registered") for task in ("a-task", "b-task")]
                for call in calls:
                    call.result(timeout=30)

        self.assertEqual(self.install()["pending"], [])

    def test_confirm_and_release_change_nothing_while_a_sync_holds_the_lock(self):
        self.install()
        ownership = Path(scheduled_tasks.ownership_path(str(self.agents)))
        before = ownership.read_bytes()
        lock = SyncLock(str(self.agents / LOCK_FILE), 5)
        self.assertTrue(lock.acquire())
        self.addCleanup(lock.release)

        with mock.patch.object(scheduled_tasks, "LOCK_TIMEOUT_SECONDS", REAL_TIME_BUSY_LOCK):
            with self.assertRaisesRegex(SetupError, "still running"):
                scheduled_tasks.confirm(str(self.agents), "a-task", "registered")
            with self.assertRaisesRegex(SetupError, "still running"):
                scheduled_tasks.release(str(self.agents), "a-task")

        self.assertEqual(ownership.read_bytes(), before)
        self.assertTrue(self.prompt().is_file())

    def test_release_moves_the_folder_out_and_returns_the_creation_fields(self):
        self.install()
        write_files(self.prompt().parent, {"SKILL.md.backup-1": "old"})

        released = scheduled_tasks.release(str(self.agents), "a-task")

        self.assertFalse(self.prompt().parent.exists())
        moved = Path(released["movedTo"])
        self.assertEqual(moved.parent, self.agents / scheduled_tasks.RELEASE_DIRECTORY)
        self.assertEqual(sorted(os.listdir(moved)), ["SKILL.md", "SKILL.md.backup-1"])
        self.assertEqual(
            {key: released[key] for key in ("taskId", "description", "cronExpression", "enabled", "prompt")},
            {
                "taskId": "a-task",
                "description": "Fixture task a-task.",
                "cronExpression": "0 9 * * 1-5",
                "enabled": True,
                "prompt": f"Work in {self.checkout} with {self.checkout}.",
            },
        )

    def test_the_prompt_the_app_writes_after_release_is_restored_without_a_backup(self):
        self.install()
        released = scheduled_tasks.release(str(self.agents), "a-task")
        app_written = f"---\nname: a-task\ndescription: {released['description']}\n---\n\n{released['prompt']}"
        write_files(self.claude / "scheduled-tasks", {"a-task/SKILL.md": app_written})

        result = self.install()

        self.assertEqual((result["updated"], result["backups"]), (["a-task"], []))
        self.assertEqual(self.check()["status"], "present")

    def test_release_refuses_an_unknown_or_changed_task(self):
        with self.assertRaises(SetupError):
            scheduled_tasks.release(str(self.agents), "a-task")
        self.install()
        self.prompt().write_text("edited", encoding="utf-8")
        with self.assertRaises(SetupError):
            scheduled_tasks.release(str(self.agents), "a-task")
        self.assertTrue(self.prompt().exists())

    def test_release_refuses_a_recorded_prompt_path_outside_the_task_folder(self):
        self.install()
        victim = self.base / "victim"
        write_files(victim, {"SKILL.md": "keep"})
        ownership = self.agents / scheduled_tasks.OWNERSHIP_FILE
        data = json.loads(ownership.read_text(encoding="utf-8"))
        data["tasks"]["a-task"]["registration"]["promptPath"] = str(victim / "SKILL.md")
        data["tasks"]["a-task"]["sha256"] = scheduled_tasks._sha256(b"keep")
        ownership.write_text(json.dumps(data), encoding="utf-8")

        with self.assertRaises(SetupError):
            scheduled_tasks.release(str(self.agents), "a-task")
        with self.assertRaises(SetupError):
            scheduled_tasks.release(str(self.agents), "..")
        self.assertTrue((victim / "SKILL.md").is_file())

    def test_a_recorded_task_id_that_escapes_the_root_removes_nothing(self):
        self.install()
        victim = self.base / "victim"
        write_files(victim, {"SKILL.md": "keep"})
        ownership = self.agents / scheduled_tasks.OWNERSHIP_FILE
        data = json.loads(ownership.read_text(encoding="utf-8"))
        data["tasks"]["../../victim"] = {"sha256": scheduled_tasks._sha256(b"keep")}
        ownership.write_text(json.dumps(data), encoding="utf-8")

        result = self.install()

        self.assertTrue((victim / "SKILL.md").is_file())
        self.assertEqual(result["removed"], [])
        self.assertTrue(any("invalid id" in warning for warning in result["warnings"]))

    def test_another_checkout_never_replaces_a_task_of_an_unread_checkout(self):
        self.install()
        prompt = self.claude / "scheduled-tasks" / "a-task" / "SKILL.md"
        installed = prompt.read_bytes()
        other = self.base / "other"
        write_files(other, task_files("a-task", "Owner/App", PROMPT.format(name="a-task") + "Another body.\n"))
        self.sources = [
            scheduled_tasks.TaskSource(scheduled_tasks.normalize(str(self.checkout)), "", True, available=False),
            scheduled_tasks.TaskSource(scheduled_tasks.normalize(str(other)), "owner/app", False),
        ]

        ready = scheduled_tasks.preflight(self.sources, str(self.claude), str(self.agents))
        result = self.install()
        checked = self.check()

        self.assertEqual((ready["status"], ready["taskCount"]), ("ready", 0))
        self.assertEqual(prompt.read_bytes(), installed)
        self.assertEqual((result["updated"], result["removed"], result["errors"], checked["errors"]), ([], [], [], []))
        self.assertTrue(any("could not be read" in warning for warning in result["warnings"]))
        self.assertTrue(any("could not be read" in warning for warning in checked["warnings"]))

    def test_an_unknown_confirmation_is_refused(self):
        self.install()

        with self.assertRaises(SetupError):
            scheduled_tasks.confirm(str(self.agents), "a-task", "done")
        with self.assertRaises(SetupError):
            scheduled_tasks.confirm(str(self.agents), "missing", "registered")


class OriginReadTests(unittest.TestCase):
    ORIGIN = (0, ["https://github.com/Owner/App.git"])
    MEMORY = (128, ["fatal: Out of memory, malloc failed"])
    MISSING = (2, ["error: No such remote 'origin'"])

    def read(self, *results, required: bool = True, **options):
        warnings: list[str] = []
        with mock.patch.object(scheduled_tasks, "git_result", side_effect=results) as calls:
            try:
                source = scheduled_tasks.source_for("checkout", required, warnings, **options)
            finally:
                self.calls = calls.call_count
        return source, warnings

    def test_a_passing_git_failure_is_retried_once(self):
        source, warnings = self.read(self.MEMORY, self.ORIGIN)

        self.assertEqual((source.repository, source.available, warnings, self.calls), ("owner/app", True, [], 2))

    def test_a_repeated_git_failure_stops_setup_and_names_its_cause(self):
        with self.assertRaisesRegex(SetupError, "could not be read: fatal: Out of memory, malloc failed"):
            self.read(self.MEMORY, self.MEMORY)

    def test_a_repeated_git_failure_only_warns_in_the_session_sync(self):
        source, warnings = self.read(self.MEMORY, self.MEMORY, keep_on_git_failure=True)

        self.assertEqual((source.available, source.required, self.calls), (False, True, 2))
        self.assertIn("Out of memory, malloc failed", warnings[0])

    def test_a_git_process_that_cannot_start_is_a_passing_failure(self):
        refused = SetupError("Git command failed: [WinError 1455] The paging file is too small")
        source, warnings = self.read(refused, self.ORIGIN)
        self.assertEqual((source.available, warnings, self.calls), (True, [], 2))

        source, warnings = self.read(refused, refused, keep_on_git_failure=True)
        self.assertFalse(source.available)
        self.assertIn("paging file is too small", warnings[0])

        with self.assertRaisesRegex(SetupError, "paging file is too small"):
            self.read(refused, refused)

    def test_a_missing_origin_is_an_error_without_a_retry(self):
        with self.assertRaisesRegex(SetupError, "No such remote 'origin'"):
            self.read(self.MISSING, keep_on_git_failure=True)
        self.assertEqual(self.calls, 1)


class SetupIntegrationTests(SetupTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.repository = f"{self.base.name}/remote"
        self.publish("declare a task", task_files("fixture-task", self.repository))

    def prompt(self, name: str = "fixture-task") -> Path:
        return self.claude / "scheduled-tasks" / name / "SKILL.md"

    def make_checkout(self, name: str, origin: str, files: dict[str, str]) -> Path:
        checkout = self.base / name
        write_files(checkout, files)
        run_git("init", "-q", "-b", "main", str(checkout))
        run_git("-C", str(checkout), "add", "-A")
        run_git("-C", str(checkout), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "seed")
        run_git("-C", str(checkout), "remote", "add", "origin", origin)
        return checkout

    def test_a_claude_setup_installs_and_validates_the_tasks(self):
        result = self.install(clients=["Claude"])

        self.assert_passed(result)
        self.assertEqual(result["claudeScheduledTasks"], {"taskCount": 1, "pending": ["fixture-task"]})
        self.assertIn(f"Work in {self.repo} with {self.repo}.", self.prompt().read_text(encoding="utf-8"))

        self.prompt().unlink()
        validation = self.validate()

        self.assertEqual(validation["status"], "failed")
        self.assertIn(f"Scheduled task 'fixture-task' is not installed: {self.prompt()}", validation["errors"])

    def test_a_setup_without_claude_leaves_the_tasks_alone(self):
        result = self.install(clients=["Codex"])

        self.assert_passed(result)
        self.assertIsNone(result["claudeScheduledTasks"])
        self.assertFalse(self.prompt().exists())

    def test_a_fork_origin_installs_no_task_and_still_passes(self):
        self.publish("target another repository", task_files("fixture-task", "Someone/Else"))

        result = self.install(clients=["Claude"])

        self.assert_passed(result)
        self.assertEqual(result["claudeScheduledTasks"], {"taskCount": 0, "pending": []})
        self.assertFalse(self.prompt().exists())
        self.assertTrue(any("is not the declaring checkout's origin" in warning for warning in result["warnings"]))

    def test_an_invalid_definition_stops_setup_before_any_change(self):
        self.publish("break the task", task_files("fixture-task", self.repository, cron="0 9 * * 7"))

        self.assert_setup_error("Scheduled task definitions are invalid", clients=["Claude"])
        self.assertFalse((self.agents / "agent-context.setup-state.json").exists())
        self.assertFalse(self.prompt().exists())

    def test_application_checkouts_declare_their_own_tasks(self):
        application = self.make_checkout("app", "https://example.invalid/Owner/App.git", task_files("app-task", "Owner/App"))

        result = self.install(clients=["Claude"], claude_repository_checkouts=[str(application)])

        self.assert_passed(result)
        self.assertEqual(result["claudeScheduledTasks"]["pending"], ["app-task", "fixture-task"])
        self.assertIn(f"Work in {application} with {self.repo}.", self.prompt("app-task").read_text(encoding="utf-8"))

    def test_the_session_sync_installs_new_application_tasks_and_asks_to_register_them(self):
        application = self.make_checkout("app", "https://example.invalid/Owner/App.git", {"README.md": "App.\n"})
        self.assert_passed(self.install(clients=["Claude"], claude_repository_checkouts=[str(application)]))
        write_files(application, task_files("app-task", "Owner/App"))

        result = run_sync(
            repository_url=str(self.remote),
            branch="main",
            repository_path=str(self.repo),
            agents_path=str(self.agents),
            codex_home=str(self.codex),
            claude_home=str(self.claude),
            copilot_home=str(self.copilot),
            git_user_name="Fixture",
            skip_claude_ai_report=True,
            skip_skills_upload=True,
        )

        self.assertEqual(result["errors"], [])
        self.assertTrue(result["notify"])
        self.assertIn("Installed scheduled task prompt(s): app-task.", result["actions"])
        self.assertEqual([item["taskId"] for item in result["scheduledTasks"]["pending"]], ["app-task", "fixture-task"])
        payload = hook_payload(result)
        self.assertIn(f"Report: {result['notificationReportPath']}. ", payload["hookSpecificOutput"]["additionalContext"])
        snapshot = json.loads(Path(result["notificationReportPath"]).read_text(encoding="utf-8"))
        self.assertEqual(snapshot["scheduledTasks"], result["scheduledTasks"])
        self.assertNotIn("Register scheduled task `app-task`", payload["hookSpecificOutput"]["additionalContext"])
        self.assertIn("tools must read scheduledTasks and register/update/pause and confirm", payload["hookSpecificOutput"]["additionalContext"])
        self.assertIn("scheduled-task sessions defer", payload["hookSpecificOutput"]["additionalContext"])
        self.assertTrue(any("Register scheduled task `app-task`" in line for line in result["scheduledTasks"]["lines"]))
        self.assertTrue(payload["systemMessage"].endswith("; 2 scheduled task change(s) for the desktop app"))

    def test_a_failing_origin_read_keeps_the_installed_tasks_and_does_not_block_the_sync(self):
        self.assert_passed(self.install(clients=["Claude"]))
        installed = self.prompt().read_bytes()

        with mock.patch.object(scheduled_tasks, "git_result", return_value=(128, ["fatal: Out of memory, malloc failed"])):
            result = scheduled_tasks.session_sync(str(self.repo), str(self.agents), str(self.claude), [])

        self.assertEqual((result["errors"], result["actions"]), ([], []))
        self.assertIn("Out of memory, malloc failed", result["warnings"][0])
        self.assertEqual(self.prompt().read_bytes(), installed)

    def test_an_unreadable_application_checkout_keeps_its_registered_tasks(self):
        application = self.make_checkout("app", "https://example.invalid/Owner/App.git", task_files("app-task", "Owner/App"))
        self.assert_passed(self.install(clients=["Claude"], claude_repository_checkouts=[str(application)]))
        scheduled_tasks.confirm(str(self.agents), "app-task", "registered")
        run_git("-C", str(application), "remote", "remove", "origin")

        result = self.install(clients=["Claude"])

        self.assert_passed(result)
        self.assertTrue(self.prompt("app-task").is_file())
        self.assertEqual(result["claudeScheduledTasks"]["pending"], ["fixture-task"])
        self.assertTrue(any("its Git origin could not be read" in warning for warning in result["warnings"]))

    def test_the_helper_confirms_a_registration_from_the_command_line(self):
        self.assert_passed(self.install(clients=["Claude"]))

        completed = subprocess.run(
            [sys.executable, "-B", str(HELPER), "confirm", "--agents-path", str(self.agents), "--task", "fixture-task", "--outcome", "registered"],
            capture_output=True,
            text=True,
            check=False,
        )
        checked = subprocess.run(
            [
                sys.executable,
                "-B",
                str(HELPER),
                "check",
                "--agent-context",
                str(self.repo),
                "--agents-path",
                str(self.agents),
                "--claude-home",
                str(self.claude),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["pending"], [])
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertEqual(json.loads(checked.stdout)["status"], "present")
        self.assertEqual(self.validate()["claudeScheduledTasks"], {"taskCount": 1, "pending": []})

    def test_the_helper_prints_json_that_a_narrow_console_encoding_accepts(self):
        specification = importlib.util.spec_from_file_location("claude_scheduled_tasks_helper", HELPER)
        helper = importlib.util.module_from_spec(specification)
        specification.loader.exec_module(helper)
        result = {"path": "C:/t\u00e2ches/\u4efb\u52a1"}
        output = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with mock.patch.object(helper, "run", return_value=(0, result)), mock.patch.object(sys, "stdout", output):
            code = helper.main(["confirm", "--agents-path", "agents", "--task", "fixture-task", "--outcome", "registered"])
        output.flush()

        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.buffer.getvalue().decode("cp1252")), result)


if __name__ == "__main__":
    unittest.main()
