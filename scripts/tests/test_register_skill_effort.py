from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "tests"))

import register_skill
import test_register_skill as fixture

ROUTING = ".agents/routing.json"
ROUTE = '{"id":"skills","ownerSkill":"alpha","claudeEffort":"high"}'


def routing_text(efforts: str | None, newline: str = "\n") -> str:
    lines = ["{", '  "schemaVersion": 1,', '  "owner": "Agent Context",', '  "routes": [', f"    {ROUTE}"]
    if efforts is None:
        lines += ["  ]"]
    else:
        lines += ["  ],", f'  "skillEfforts": {efforts}']
    return "\n".join([*lines, "}", ""]).replace("\n", newline)


class RegisterSkillEffortTests(unittest.TestCase):
    setUp = fixture.RegisterSkillTests.setUp
    tearDown = fixture.RegisterSkillTests.tearDown
    write = fixture.RegisterSkillTests.write
    run_register = fixture.RegisterSkillTests.run_register

    def write_routing(self, efforts: str | None, newline: str = "\n") -> bytes:
        data = routing_text(efforts, newline).encode("utf-8")
        (self.root / ROUTING).write_bytes(data)
        return data

    def routing(self) -> bytes:
        return (self.root / ROUTING).read_bytes()

    def snapshot(self) -> dict[str, bytes]:
        return {path.relative_to(self.root).as_posix(): path.read_bytes() for path in sorted(self.root.rglob("*")) if path.is_file()}

    def test_adds_the_level_in_sorted_place_on_the_compact_line(self):
        cases = {
            "lf": ('{"beta":"low","epsilon":"high"}', '{"beta":"low","delta":"medium","epsilon":"high"}', "\n"),
            "crlf": ('{"beta":"low","epsilon":"high"}', '{"beta":"low","delta":"medium","epsilon":"high"}', "\r\n"),
            "last": ('{"beta":"low","charlie":"high"}', '{"beta":"low","charlie":"high","delta":"medium"}', "\n"),
        }
        for variant, (before, after, newline) in cases.items():
            with self.subTest(variant):
                self.write_routing(before, newline)
                code, result, stderr = self.run_register("delta", "--effort", "medium", "--no-lock")
                self.assertEqual(code, 0, stderr)
                self.assertEqual(self.routing(), routing_text(after, newline).encode("utf-8"))
                self.assertIn(f"{ROUTING}: skillEfforts delta medium", result["changes"])
                self.assertEqual(result["governance"], {"valid": True, "errors": []})

    def test_a_level_the_skill_already_has_changes_nothing(self):
        cases = {
            "skill-efforts": ('{"beta":"low","delta":"low"}', "delta", "low"),
            "route": ('{"beta":"low"}', "alpha", "high"),
        }
        for variant, (efforts, name, level) in cases.items():
            with self.subTest(variant):
                written = self.write_routing(efforts)
                code, result, stderr = self.run_register(name, "--effort", level, "--no-lock")
                self.assertEqual(code, 0, stderr)
                self.assertEqual(self.routing(), written)
                self.assertEqual([change for change in result["changes"] if change.startswith(ROUTING)], [])

    def test_a_conflicting_or_unplaceable_level_exits_2_and_writes_nothing(self):
        cases = {
            "route-conflict": ('{"beta":"low"}', ["alpha", "--effort", "low"], "already gives alpha the Claude effort high, not low"),
            "mapping-conflict": ('{"beta":"low","delta":"low"}', ["delta", "--effort", "high"], "already gives delta the Claude effort low, not high"),
            "spread-mapping": ('{\n    "beta": "low"\n  }', ["delta", "--effort", "high"], "has no skillEfforts mapping on one compact line"),
            "spread-mapping spaced": ('{"beta": "low"}', ["delta", "--effort", "high"], "has no skillEfforts mapping on one compact line"),
            "missing-mapping": (None, ["delta", "--effort", "high"], "has no skillEfforts mapping on one compact line"),
            "dry-run": ('{"beta":"low","delta":"low"}', ["delta", "--effort", "high", "--dry-run"], "already gives delta the Claude effort low, not high"),
        }
        for variant, (efforts, arguments, message) in cases.items():
            with self.subTest(variant):
                self.write_routing(efforts)
                before = self.snapshot()
                code, result, stderr = self.run_register(*arguments, "--group", "development", "--eval-set", "--no-lock")
                self.assertEqual(code, 2)
                self.assertIsNone(result)
                self.assertIn(message, stderr)
                self.assertEqual(self.snapshot(), before)

    def test_an_unknown_level_is_an_argument_error_that_writes_nothing(self):
        self.write_routing('{"beta":"low"}')
        before = self.snapshot()
        with self.assertRaises(SystemExit) as raised:
            self.run_register("delta", "--group", "development", "--effort", "extreme", "--no-lock")
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(self.snapshot(), before)

    def test_a_dry_run_reports_the_routing_change_without_writing(self):
        self.write_routing('{"beta":"low"}')
        before = self.snapshot()
        code, result, stderr = self.run_register("delta", "--group", "development", "--effort", "medium", "--dry-run")
        self.assertEqual(code, 0, stderr)
        self.assertTrue(result["dryRun"])
        self.assertIn(f"{ROUTING}: skillEfforts delta medium", result["changes"])
        self.assertEqual(self.snapshot(), before)

    def test_the_unrouted_note_asks_for_an_effort_only_when_none_exists(self):
        cases = {
            "no-effort": ('{"beta":"low"}', [], True),
            "with-effort": ('{"beta":"low"}', ["--effort", "medium"], False),
            "mapped": ('{"beta":"low","delta":"high"}', [], False),
        }
        for variant, (efforts, arguments, asks) in cases.items():
            with self.subTest(variant):
                self.write_routing(efforts)
                code, result, stderr = self.run_register("delta", *arguments, "--no-lock")
                self.assertEqual(code, 0, stderr)
                self.assertEqual(len(result["notes"]), 1)
                self.assertEqual("--effort" in result["notes"][0], asks, result["notes"][0])

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "PyYAML is not installed")
    def test_the_levels_match_the_verifier_and_the_parser(self):
        import verify_skill_sync

        choices = next(action.choices for action in register_skill.build_parser()._actions if action.dest == "effort")
        self.assertEqual(register_skill.CLAUDE_EFFORT_LEVELS, verify_skill_sync.CLAUDE_EFFORT_LEVELS)
        self.assertEqual(tuple(choices), register_skill.CLAUDE_EFFORT_LEVELS)


if __name__ == "__main__":
    unittest.main()
