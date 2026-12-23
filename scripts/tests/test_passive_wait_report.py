from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import passive_wait_report as report

START = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


def stamp(minutes: float) -> str:
    return (START + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def prompt(minutes: float, text: str = "do it") -> dict:
    return {"type": "user", "timestamp": stamp(minutes), "message": {"role": "user", "content": text}}


def activity(minutes: float) -> dict:
    return {"type": "assistant", "timestamp": stamp(minutes), "message": {"role": "assistant", "content": []}}


class PassiveWaitTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def write(self, session: str, events: list[dict], project: str = "p") -> None:
        path = self.root / project / f"{session}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")

    def measure(self, **options):
        sessions = report.load_sessions(self.root)
        return report.measure(sessions, threshold=timedelta(minutes=10), since=None, until=None, **options)

    def test_long_turn_alone_is_passive_and_short_turn_is_not(self):
        self.write("a", [prompt(0), activity(5), prompt(6), activity(40)])
        result = self.measure()
        self.assertEqual((result["turns"], result["longTurns"], result["passiveTurns"]), (2, 1, 1))
        self.assertEqual(result["passiveHours"], 0.57)

    def test_activity_in_another_session_cancels_the_wait(self):
        self.write("a", [prompt(0), activity(40)])
        self.write("b", [prompt(20), activity(21)], project="q")
        result = self.measure()
        self.assertEqual((result["longTurns"], result["passiveTurns"]), (1, 0))

    def test_subagent_events_belong_to_their_session(self):
        self.write("a", [prompt(0), activity(40)])
        sub = self.root / "p" / "a" / "subagents" / "agent-1.jsonl"
        sub.parent.mkdir(parents=True)
        sub.write_text(json.dumps(activity(20)), encoding="utf-8")
        self.assertEqual(self.measure()["passiveTurns"], 1)

    def test_verdict_is_not_measurable_without_a_full_window_after_enablement(self):
        base = {"passiveTurns": 10}
        self.assertEqual(report.verdict(base, enabled_at=None, target_max=75, since=None, until=None)["status"], "not-measurable")
        early = report.verdict(base, enabled_at=date(2026, 12, 20), target_max=75, since=date(2026, 12, 1), until=date(2027, 1, 5))
        self.assertEqual(early["status"], "not-measurable")
        short = report.verdict(base, enabled_at=date(2026, 12, 1), target_max=75, since=date(2026, 12, 1), until=date(2026, 12, 20))
        self.assertEqual(short["status"], "not-measurable")
        met = report.verdict(base, enabled_at=date(2026, 12, 1), target_max=75, since=date(2026, 12, 1), until=date(2026, 12, 31))
        self.assertEqual(met["status"], "met")
        missed = report.verdict({"passiveTurns": 80}, enabled_at=date(2026, 12, 1), target_max=75, since=date(2026, 12, 1), until=date(2026, 12, 31))
        self.assertEqual(missed["status"], "not-met")


if __name__ == "__main__":
    unittest.main()
