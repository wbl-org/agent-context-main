from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import session_lease

REPO = "wbl-org/agent-context"
BRANCH = "fix/282-long-task"
PR = 900
PR_LEASE = f"{REPO}#{PR}"
BRANCH_LEASE = f"{REPO}:{BRANCH}"
RUN = "20261223T101500Z-deliver-issue-282-long-task"
PLAN = f"logs/Development/WBLD4A__agent-context/branches/fix%2F282-long-task/plans/{RUN}/delivery-plan.md"
CONTROLLER, WORKER, OTHER = "controller-session", "worker-session", "other-session"
HEAD12 = "0123456789ab"


def plan_text(status: str, stage: str) -> str:
    return (
        f"# Delivery plan: long task\n\n## Session state\n- Session status: `{status}`\n- Current stage: `{stage}`\n"
        "- Correction cycles used: `0`\n- Waiting for: `nothing`\n"
    )


class LongTaskEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        base = Path(self.temporary.name)
        self.state, self.logs, self.work = base / "state", base / "logs-clone", base / "work"
        store = base / "sessions"
        for folder in (self.state, self.work, store):
            folder.mkdir()
        self.environment = {
            **os.environ,
            "AGENT_CONTEXT_MACHINE_STATE": str(self.state),
            "AGENT_CONTEXT_LOGS": str(self.logs),
            session_lease.SESSION_STORE_VARIABLE: str(store),
        }
        patcher = mock.patch.dict(os.environ, self.environment)
        patcher.start()
        self.addCleanup(patcher.stop)
        session_lease._SESSION_CACHE.clear()
        self.addCleanup(session_lease._SESSION_CACHE.clear)
        self.write_plan("RUNNING", "test")

    def write_plan(self, status: str, stage: str) -> None:
        path = self.logs / PLAN
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(plan_text(status, stage), encoding="utf-8")

    def guard(self, *arguments: str, expect: int = 0) -> dict:
        completed = subprocess.run(
            [sys.executable, str(SCRIPTS / "delegation_guard.py"), "--state-root", str(self.state), *arguments],
            capture_output=True, text=True, encoding="utf-8", env=self.environment, check=False, timeout=60,
        )
        self.assertEqual(expect, completed.returncode, completed.stdout + completed.stderr)
        return json.loads(completed.stdout)

    def hook(self, session: str, source: str = "compact") -> str:
        completed = subprocess.run(
            [sys.executable, str(SCRIPTS / "delivery_resume_hook.py"), "--logs-root", str(self.logs), "--lease-root", str(self.state)],
            input=json.dumps({"session_id": session, "source": source, "hook_event_name": "SessionStart"}),
            capture_output=True, text=True, encoding="utf-8", env=self.environment, check=False, timeout=60,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        return completed.stdout

    def decide(self, facts: dict) -> dict:
        path = self.work / "facts.json"
        path.write_text(json.dumps(facts), encoding="utf-8")
        return self.guard("decide", "--input", str(path))

    def take_leases(self, session: str, **extra) -> None:
        for kind, name in (("branch", BRANCH_LEASE), ("pr", PR_LEASE)):
            result = session_lease.acquire(kind, name, session, ttl=600, note=RUN, root=self.state, **extra)
            self.assertIn(result["status"], ("acquired", "renewed"), result)

    def release_leases(self, session: str) -> None:
        for kind, name in (("branch", BRANCH_LEASE), ("pr", PR_LEASE)):
            session_lease.release(kind, name, session, root=self.state)

    def reservation(self) -> dict | None:
        rows = self.guard("list")["reservations"]
        return rows[0] if rows else None

    def receipt(self) -> dict:
        return json.loads((self.work / "receipt.json").read_text(encoding="utf-8"))

    def notification(self) -> dict:
        return json.loads((self.work / "notification.json").read_text(encoding="utf-8"))

    def launch(self) -> dict:
        self.take_leases(CONTROLLER)
        reserved = self.guard("reserve", "--repository", REPO, "--pr", str(PR), "--branch", BRANCH, "--run-id", RUN,
                              "--intent-key", f"intent-{RUN}", "--session", CONTROLLER)
        self.assertEqual("reserved", reserved["status"])
        self.guard("intent", "new", "--file", str(self.work / "receipt.json"), "--run-id", RUN, "--phase", "test", "--closing-row", "7",
                   "--next-stage", "review", "--handoff-path", "handoff-test.md", "--repository", REPO, "--branch", BRANCH,
                   "--head12", HEAD12, "--scheduler", "fake-scheduler", "--lease-domain", "machine", "--evidence", "controller wrote the handoff")
        key = self.receipt()["attempts"][0]["attemptKey"]
        self.guard("intent", "transition", "--file", str(self.work / "receipt.json"), "--attempt-key", key, "--state", "accepted",
                   "--job-id", "job-1", "--evidence", "scheduler lookup returned job-1")
        current = self.reservation()
        accepted = self.guard("accept", "--run-id", RUN, "--intent-key", current["intentKey"], "--generation", current["generation"], "--job-id", "job-1")
        self.assertEqual("accepted", accepted["status"])
        return self.reservation()

    def test_long_task_runs_from_launch_to_the_sent_notification_and_cleanup(self):
        self.assertIn("domain-disabled", self.guard("capability", "--no-router-checkout-check", expect=1)["blockers"])

        current = self.launch()
        facts = {"planTerminal": False, "reservation": current, "receipt": self.receipt(), "scheduler": "accepted"}
        self.assertEqual("report-running", self.decide(facts)["action"])

        pending = self.hook(CONTROLLER)
        self.assertIn(f"{RUN}: its own delegated job for {BRANCH_LEASE} is accepted, not claimed by a worker", pending)
        self.assertNotIn("Invoke task-delivery-controller", pending)
        self.release_leases(CONTROLLER)
        refused = session_lease.acquire("pr", PR_LEASE, OTHER, ttl=600, note="manual", root=self.state)
        self.assertEqual("reserved", refused["status"])
        self.assertEqual("", self.hook(OTHER))

        claimed = self.guard("claim", "--run-id", RUN, "--intent-key", current["intentKey"], "--generation", current["generation"],
                             "--job-id", "job-1", "--session", WORKER)
        self.assertEqual("worker-active", claimed["status"])
        self.guard("intent", "transition", "--file", str(self.work / "receipt.json"), "--attempt-key", self.receipt()["attempts"][0]["attemptKey"],
                   "--state", "worker-active", "--evidence", "worker claimed the reservation")
        self.take_leases(WORKER, run_id=RUN)

        resume = self.hook(WORKER)
        self.assertIn(f"delivery {RUN}", resume)
        self.assertIn("current stage test", resume)
        self.assertIn("Invoke task-delivery-controller now", resume)
        self.assertEqual("", self.hook(CONTROLLER))

        self.write_plan("SUCCESS", "close")
        self.assertEqual("", self.hook(WORKER))
        self.guard("intent", "transition", "--file", str(self.work / "receipt.json"), "--attempt-key", self.receipt()["attempts"][0]["attemptKey"],
                   "--state", "finished", "--evidence", "worker reported the terminal plan")
        self.guard("intent", "validate", "--file", str(self.work / "receipt.json"))
        self.guard("notify", "new", "--file", str(self.work / "notification.json"), "--run-id", RUN, "--provider", "PushNotification",
                   "--recipient-ref", "session:controller", "--result-path", f"plans/{RUN}/delivery-plan.md")
        terminal = {"planTerminal": True, "reservation": self.reservation(), "receipt": self.receipt(), "notification": self.notification(),
                    "terminalVerified": True, "fenced": True, "unattended": True}
        decision = self.decide(terminal)
        self.assertEqual(("cleanup", "send"), (decision["cleanup"], decision["notification"]))

        self.guard("notify", "transition", "--file", str(self.work / "notification.json"), "--state", "sending", "--evidence", "send started")
        self.assertEqual("reconcile-with-provider", self.decide({**terminal, "notification": self.notification()})["notification"])
        self.guard("notify", "transition", "--file", str(self.work / "notification.json"), "--state", "sent", "--evidence", "provider accepted",
                   "--provider-receipt", "receipt-1")
        self.guard("notify", "transition", "--file", str(self.work / "notification.json"), "--state", "sending", "--evidence", "again", expect=2)
        self.assertEqual(["sending", "sent"], [item["state"] for item in self.notification()["attempts"]])
        self.assertEqual("done", self.decide({**terminal, "notification": self.notification()})["notification"])

        self.guard("cleanup", "--run-id", RUN, "--intent-key", current["intentKey"], "--generation", current["generation"], expect=1)
        removed = self.guard("cleanup", "--run-id", RUN, "--intent-key", current["intentKey"], "--generation", current["generation"],
                             "--terminal-verified", "--fencing-evidence", "worker exited and its leases were released")
        self.assertEqual("removed", removed["status"])
        self.release_leases(WORKER)
        self.assertEqual("free", self.guard("check-entry", "--repository", REPO, "--pr", str(PR), "--branch", BRANCH)["status"])
        self.assertEqual([], self.guard("list")["reservations"])
        after = self.decide({"planTerminal": True, "reservation": None, "receipt": self.receipt(), "notification": self.notification(),
                             "unattended": True})
        self.assertEqual(("complete", "done"), (after["cleanup"], after["notification"]))
        self.assertEqual("acquired", session_lease.acquire("pr", PR_LEASE, OTHER, ttl=600, note="manual", root=self.state)["status"])

        self.assertFalse((self.state / "delegation" / "domain.json").exists())
        self.assertIn("domain-disabled", self.guard("capability", "--no-router-checkout-check", expect=1)["blockers"])

    def test_a_failed_notification_never_blocks_cleanup_and_a_retry_needs_authorization(self):
        current = self.launch()
        self.guard("notify", "new", "--file", str(self.work / "notification.json"), "--run-id", RUN, "--provider", "PushNotification",
                   "--recipient-ref", "session:controller", "--result-path", f"plans/{RUN}/delivery-plan.md")
        self.guard("notify", "transition", "--file", str(self.work / "notification.json"), "--state", "sending", "--evidence", "send started")
        self.guard("notify", "transition", "--file", str(self.work / "notification.json"), "--state", "failed", "--evidence", "provider unreachable")
        terminal = {"planTerminal": True, "reservation": self.reservation(), "receipt": self.receipt(), "notification": self.notification(),
                    "terminalVerified": True, "fenced": True, "unattended": True}
        self.assertEqual("report-limitation", self.decide(terminal)["notification"])
        self.assertEqual("retry", self.decide({**terminal, "retryAuthorized": True})["notification"])
        self.guard("notify", "transition", "--file", str(self.work / "notification.json"), "--state", "sending", "--evidence", "retry", expect=2)
        self.guard("notify", "transition", "--file", str(self.work / "notification.json"), "--state", "sending", "--evidence", "retry",
                   "--retry-authorized")

        removed = self.guard("cleanup", "--run-id", RUN, "--intent-key", current["intentKey"], "--generation", current["generation"],
                             "--terminal-verified", "--fencing-evidence", "no worker ever started")
        self.assertEqual("removed", removed["status"])
        self.assertEqual("sending", self.notification()["status"])

    def test_an_unreadable_reservation_stops_the_resume_and_the_entry_check(self):
        current = self.launch()
        self.release_leases(CONTROLLER)
        self.guard("claim", "--run-id", RUN, "--intent-key", current["intentKey"], "--generation", current["generation"],
                   "--job-id", "job-1", "--session", WORKER)
        self.take_leases(WORKER, run_id=RUN)
        self.assertIn("Invoke task-delivery-controller now", self.hook(WORKER))
        for path in (self.state / "delegation" / "reservations").glob("*.json"):
            path.write_text("{corrupt", encoding="utf-8")
        notice = self.hook(WORKER)
        self.assertIn("cannot be read", notice)
        self.assertNotIn("Invoke task-delivery-controller", notice)
        entry = self.guard("check-entry", "--repository", REPO, "--pr", str(PR), "--branch", BRANCH, "--run-id", RUN, "--session", WORKER, expect=1)
        self.assertEqual("uncertain", entry["status"])
        facts = {"planTerminal": False, "reservation": "unreadable", "receipt": self.receipt()}
        self.assertEqual("fail-closed", self.decide(facts)["action"])


if __name__ == "__main__":
    unittest.main()
