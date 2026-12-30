import io
import json
import os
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
import delegation_guard
import delivery_resume_hook
import session_lease

SESSION = "0b9c2e43-5d7a-4e0f-9f61-2a8f1c3d4e5f"
OTHER = "7d1e0a52-1f3b-4c6d-8e9f-0a1b2c3d4e5f"
RUN = "20261210T211608Z-deliver-pr-364-native-resume"
SECOND = "20261209T101500Z-deliver-pr-12-other"
PLAN = f"logs/Development/WBLD4A__agent-context/pr-364/plans/{RUN}/delivery-plan.md"
SECOND_PLAN = f"logs/Development/WBLD4A__agent-context/pr-12/plans/{SECOND}/delivery-plan.md"


def plan_text(status: str = "RUNNING", stage: str = "test", waiting: str = "nothing") -> str:
    return (
        "# Delivery plan: example\n\n## Session state\n"
        f"- Session status: `{status}`\n- Current stage: `{stage}`\n- Correction cycles used: `0`\n"
        f"- Waiting for: `{waiting}`\n"
    )


def lease(kind: str, name: str, note: str, session: str = SESSION, state: str = "process-running") -> dict:
    return {"kind": kind, "name": name, "session": session, "note": note, "state": state, "live": state != "expired"}


class ResumeContextTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.logs = Path(self.directory.name) / "logs-clone"
        self.state = Path(self.directory.name) / "state"
        self.write_plan(PLAN, plan_text())

    def tearDown(self):
        self.directory.cleanup()

    def write_plan(self, logical: str, text: str) -> None:
        path = self.logs / logical
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def context(self, source: str, leases: list[dict], session: str = SESSION) -> str | None:
        return delivery_resume_hook.resume_context({"session_id": session, "source": source}, leases, self.logs, self.state)

    def reserve(self, run: str, session: str, alias: str = "pr:wbl-org/agent-context#364") -> None:
        result = delegation_guard.reserve("wbl-org/agent-context", run, f"intent-{run}", session, [alias], root=self.state, patience=1)
        self.assertEqual("reserved", result["status"])

    def own_leases(self) -> list[dict]:
        return [
            lease("branch", "wbl-org/agent-context:fix/284-automatic-delivery-handoff-resume", RUN),
            lease("pr", "wbl-org/agent-context#364", RUN),
        ]

    def test_compaction_names_the_exact_running_delivery(self):
        context = self.context("compact", self.own_leases())
        self.assertIn(f"Delivery resume after compact: this session runs task-delivery-controller delivery {RUN}", context)
        self.assertIn(f"plan {PLAN}; current stage test; waiting for nothing", context)
        self.assertIn("without waiting for a user prompt", context)

    def test_resume_names_the_exact_running_delivery(self):
        context = self.context("resume", self.own_leases())
        self.assertIn(f"Delivery resume after resume: this session runs task-delivery-controller delivery {RUN}", context)
        self.assertIn("section 8", context)

    def test_startup_and_clear_add_nothing(self):
        for source in ("startup", "clear", None):
            with self.subTest(source=source):
                self.assertIsNone(self.context(source, self.own_leases()))

    def test_leases_without_a_run_note_add_nothing(self):
        leases = [lease("pr", "wbl-org/agent-context#364", "route_target"), lease("checkout", "c:/work", RUN)]
        self.assertIsNone(self.context("compact", leases))

    def test_another_sessions_leases_are_ignored(self):
        self.assertIsNone(self.context("compact", self.own_leases(), session=OTHER))

    def test_expired_leases_are_ignored(self):
        leases = [lease("pr", "wbl-org/agent-context#364", RUN, state="expired")]
        self.assertIsNone(self.context("resume", leases))

    def test_terminal_delivery_is_not_resumed(self):
        for status in ("SUCCESS", "FAILED", "NEEDS_HUMAN_DECISION", "CANCELLED"):
            with self.subTest(status=status):
                self.write_plan(PLAN, plan_text(status=status, stage="close"))
                self.assertIsNone(self.context("compact", self.own_leases()))

    def test_several_running_deliveries_get_a_notice_without_instruction(self):
        self.write_plan(SECOND_PLAN, plan_text(stage="review"))
        leases = self.own_leases() + [lease("pr", "wbl-org/agent-context#12", SECOND)]
        context = self.context("compact", leases)
        self.assertIn(f"several running deliveries ({RUN}, {SECOND})", context)
        self.assertIn("Do not resume any of them automatically", context)
        self.assertNotIn("Invoke task-delivery-controller", context)

    def test_a_target_reserved_by_another_run_gets_a_notice_without_instruction(self):
        self.reserve("20261210T000000Z-delegated-other", "worker-session")
        context = self.context("compact", self.own_leases())
        self.assertIn(f"{RUN}: a delegated delivery reserves wbl-org/agent-context#364 (run 20261210T000000Z-delegated-other, state reserved)", context)
        self.assertIn("Do not resume automatically", context)
        self.assertIn("follow the action it returns", context)
        self.assertNotIn("ask which one to continue", context)
        self.assertNotIn("Invoke task-delivery-controller", context)

    def test_a_reservation_of_the_branch_alone_also_blocks_the_resume(self):
        self.reserve("20261210T000000Z-delegated-other", "worker-session", "branch:wbl-org/agent-context:fix/284-automatic-delivery-handoff-resume")
        context = self.context("resume", self.own_leases())
        self.assertIn("a delegated delivery reserves wbl-org/agent-context:fix/284-automatic-delivery-handoff-resume", context)
        self.assertNotIn("Invoke task-delivery-controller", context)

    def test_the_owner_controller_of_an_unclaimed_job_gets_a_notice(self):
        self.reserve(RUN, SESSION)
        for step in ("reserved", "accepted"):
            with self.subTest(state=step):
                if step == "accepted":
                    current = delegation_guard.list_reservations(self.state)["reservations"][0]
                    delegation_guard.accept(RUN, current["intentKey"], current["generation"], "job-1", root=self.state, patience=1)
                context = self.context("compact", self.own_leases())
                self.assertIn(f"{RUN}: its own delegated job for wbl-org/agent-context#364 is {step}, not claimed by a worker", context)
                self.assertNotIn("Invoke task-delivery-controller", context)

    def test_the_worker_that_claimed_the_job_resumes_its_run(self):
        self.reserve(RUN, "controller-session")
        current = delegation_guard.list_reservations(self.state)["reservations"][0]
        delegation_guard.accept(RUN, current["intentKey"], current["generation"], "job-1", root=self.state, patience=1)
        claimed = delegation_guard.claim(RUN, current["intentKey"], current["generation"], "job-1", SESSION, root=self.state, patience=1)
        self.assertEqual("worker-active", claimed["status"])
        self.assertIn("Invoke task-delivery-controller now", self.context("compact", self.own_leases()))

    def test_a_reservation_that_changes_between_the_two_reads_blocks_the_resume(self):
        guard = delivery_resume_hook._sibling("delegation_guard")
        with mock.patch.object(guard, "check_entry", return_value={"status": "reserved", "reservation": {"runId": "other"}}):
            context = self.context("compact", self.own_leases())
        self.assertIn("changed while it was checked", context)
        self.assertNotIn("Invoke task-delivery-controller", context)

    def test_a_blocked_run_among_several_keeps_the_several_deliveries_notice(self):
        self.write_plan(SECOND_PLAN, plan_text(stage="review"))
        self.reserve("20261210T000000Z-delegated-other", "worker-session")
        leases = self.own_leases() + [lease("pr", "wbl-org/agent-context#12", SECOND)]
        context = self.context("compact", leases)
        self.assertIn(f"several running deliveries ({RUN}, {SECOND})", context)
        self.assertIn(f"{RUN}: a delegated delivery reserves", context)
        self.assertNotIn(f"{SECOND}: ", context)
        self.assertIn("ask which one to continue before following any action", context)
        self.assertIn("follow the action it returns", context)
        self.assertNotIn("Invoke task-delivery-controller", context)

    def test_another_session_does_not_resume_the_reserving_run(self):
        self.reserve(RUN, OTHER)
        context = self.context("compact", self.own_leases())
        self.assertIn("a delegated delivery reserves", context)
        self.assertNotIn("Invoke task-delivery-controller", context)

    def test_an_unreadable_reservation_blocks_the_resume(self):
        path = delegation_guard.alias_path("pr:wbl-org/agent-context#364", self.state)
        path.parent.mkdir(parents=True)
        path.write_text("{not json", encoding="utf-8")
        context = self.context("compact", self.own_leases())
        self.assertIn("the shared reservation of wbl-org/agent-context#364 cannot be read", context)
        self.assertNotIn("Invoke task-delivery-controller", context)

    def test_a_reservation_check_that_cannot_run_blocks_the_resume(self):
        with mock.patch.object(delivery_resume_hook, "_session_lease", side_effect=OSError("no module")):
            context = self.context("compact", self.own_leases())
        self.assertIn("the shared reservation cannot be checked (OSError)", context)
        self.assertNotIn("Invoke task-delivery-controller", context)

    def test_a_reservation_of_an_unrelated_target_changes_nothing(self):
        self.reserve("20261210T000000Z-delegated-other", "worker-session", "pr:wbl-org/agent-context#999")
        self.assertIn("Invoke task-delivery-controller now", self.context("compact", self.own_leases()))

    def test_missing_plan_still_names_the_run(self):
        context = self.context("compact", [lease("branch", "wbl-org/agent-context:fix/x", SECOND)])
        self.assertIn(f"delivery {SECOND} (plan not found in the local evidence clone; locate it by run ID", context)


class HookCommandTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        base = Path(self.directory.name)
        self.logs = base / "logs-clone"
        self.state = base / "state"
        plan = self.logs / PLAN
        plan.parent.mkdir(parents=True)
        plan.write_text(plan_text(stage="review", waiting="nothing"), encoding="utf-8")
        session_lease.acquire("pr", "wbl-org/agent-context#364", SESSION, note=RUN, ttl=600, root=self.state)

    def tearDown(self):
        self.directory.cleanup()

    def run_hook(self, payload: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "delivery_resume_hook.py"), "--logs-root", str(self.logs), "--lease-root", str(self.state)],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def test_compact_input_prints_the_resume_context(self):
        completed = self.run_hook(json.dumps({"session_id": SESSION, "source": "compact", "hook_event_name": "SessionStart"}))
        self.assertEqual(0, completed.returncode)
        self.assertIn(f"delivery {RUN} (plan {PLAN}; current stage review", completed.stdout)

    def test_the_context_is_utf8_whatever_the_default_encoding(self):
        (self.logs / PLAN).write_text(plan_text(waiting="revue \u2192 int\u00e9gration"), encoding="utf-8")
        with mock.patch.dict(os.environ, {"PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}):
            completed = self.run_hook(json.dumps({"session_id": SESSION, "source": "compact"}))
        self.assertEqual(0, completed.returncode)
        self.assertIn("waiting for revue \u2192 int\u00e9gration", completed.stdout)

    def test_compact_input_of_a_reserved_target_prints_the_notice(self):
        reserved = delegation_guard.reserve("wbl-org/agent-context", "20261210T000000Z-delegated-other", "k", SESSION,
                                            ["pr:wbl-org/agent-context#364"], root=self.state, patience=1)
        self.assertEqual("reserved", reserved["status"])
        completed = self.run_hook(json.dumps({"session_id": SESSION, "source": "compact"}))
        self.assertEqual(0, completed.returncode)
        self.assertIn("a delegated delivery reserves wbl-org/agent-context#364", completed.stdout)
        self.assertNotIn("Invoke task-delivery-controller", completed.stdout)

    def test_startup_and_malformed_input_print_nothing(self):
        for payload in (json.dumps({"session_id": SESSION, "source": "startup"}), "not json", "", "[1]"):
            with self.subTest(payload=payload):
                completed = self.run_hook(payload)
                self.assertEqual((0, ""), (completed.returncode, completed.stdout))

    def test_main_never_raises(self):
        output = io.StringIO()
        with redirect_stdout(output):
            code = delivery_resume_hook.main(["--input", str(Path(self.directory.name) / "absent.json")])
        self.assertEqual((0, ""), (code, output.getvalue()))


class SetupHookEntryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        base = Path(self.directory.name)
        self.logs = base / "logs-clone"
        self.state = base / "state"
        self.agents = base / "agents"
        self.agents.mkdir()
        plan = self.logs / PLAN
        plan.parent.mkdir(parents=True)
        plan.write_text(plan_text(stage="review"), encoding="utf-8")
        session_lease.acquire("branch", "wbl-org/agent-context:fix/284-automatic-delivery-handoff-resume", SESSION, note=RUN, ttl=600, root=self.state)

    def tearDown(self):
        self.directory.cleanup()

    def run_entry(self, payload: str) -> subprocess.CompletedProcess:
        environment = {**os.environ, "AGENT_CONTEXT_MACHINE_STATE": str(self.state), "AGENT_CONTEXT_LOGS": str(self.logs)}
        return subprocess.run(
            [
                sys.executable, str(SCRIPTS.parent / "setup" / "agent_context_setup.py"), "sync",
                "--repository-path", str(SCRIPTS.parent), "--agents-path", str(self.agents),
                "--claude-home", str(Path(self.directory.name) / "claude"),
            ],
            input=payload, capture_output=True, text=True, encoding="utf-8", env=environment, check=False, timeout=120,
        )

    def test_compact_prints_only_the_resume_context(self):
        completed = self.run_entry(json.dumps({"session_id": SESSION, "source": "compact", "hook_event_name": "SessionStart"}))
        self.assertEqual(0, completed.returncode, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertNotIn("systemMessage", payload)
        context = payload["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(context.startswith(f"Delivery resume after compact: this session runs task-delivery-controller delivery {RUN}"))
        self.assertFalse((self.agents / "agent-context.skill-sync-report.json").exists())

    def save_brief(self, session: str) -> None:
        transcript = Path(self.directory.name) / "transcript.jsonl"
        transcript.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "garder le modele"}}) + "\n", encoding="utf-8")
        compaction_brief.save({"session_id": session, "transcript_path": str(transcript), "cwd": self.directory.name}, self.agents)

    def test_compact_adds_the_saved_brief_after_the_resume_context(self):
        self.save_brief(SESSION)
        completed = self.run_entry(json.dumps({"session_id": SESSION, "source": "compact"}))
        self.assertEqual(0, completed.returncode, completed.stderr)
        context = json.loads(completed.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(context.startswith("Delivery resume after compact"))
        self.assertIn("A compaction just happened", context)
        self.assertIn('"garder le modele"', context)

    def test_compact_without_a_delivery_still_restores_the_brief(self):
        self.save_brief(OTHER)
        completed = self.run_entry(json.dumps({"session_id": OTHER, "source": "compact"}))
        context = json.loads(completed.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(context.startswith("A compaction just happened"))
        self.assertNotIn("Delivery resume", context)

    def test_a_resume_does_not_restore_the_brief(self):
        self.save_brief(SESSION)
        completed = self.run_entry(json.dumps({"session_id": SESSION, "source": "resume"}))
        self.assertNotIn("A compaction just happened", completed.stdout)

    def test_compact_of_another_session_prints_nothing(self):
        completed = self.run_entry(json.dumps({"session_id": OTHER, "source": "compact"}))
        self.assertEqual((0, ""), (completed.returncode, completed.stdout))


if __name__ == "__main__":
    unittest.main()
