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

import setup_review

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
RECENT = "2026-12-19T10:00:00Z"
LATER = "2026-12-19T10:05:00Z"
OLD = "2026-11-01T10:00:00Z"
SHELL_GUARD = "shell-guard refused this call. Agent Context common-problems/large-file.md)"


def attachment(body, stamp=RECENT):
    return {"type": "attachment", "timestamp": stamp, "attachment": body}


def response(tokens, blocks=(), stamp=RECENT):
    usage = {"input_tokens": 10, "cache_creation_input_tokens": tokens, "cache_read_input_tokens": 5000, "output_tokens": 99}
    return {"type": "assistant", "timestamp": stamp, "message": {"model": "claude-test", "usage": usage, "content": list(blocks)}}


def tool_use(name, arguments=None):
    return {"type": "tool_use", "id": f"id-{name}", "name": name, "input": arguments or {}}


def tool_error(text, stamp=LATER):
    block = {"type": "tool_result", "tool_use_id": "x", "content": [{"type": "text", "text": text}], "is_error": True}
    return {"type": "user", "timestamp": stamp, "message": {"role": "user", "content": [block]}}


def typed(text, stamp=LATER):
    return {"type": "user", "timestamp": stamp, "message": {"role": "user", "content": text}}


def hook(kind, event, command, duration, stamp=LATER):
    return attachment({"type": kind, "hookEvent": event, "hookName": event, "command": command, "durationMs": duration}, stamp)


START = [
    attachment({"type": "instructions", "files": [{"path": "C:\\secret-home\\repo\\CLAUDE.md", "type": "Project", "content": "x" * 2000}]}),
    attachment({"type": "skill_listing", "isInitial": True, "names": ["agent-context:used-skill", "idle-skill", "off-skill", "named-skill", "slash-skill", "plugin:idle", "anthropic-skills:docx"], "content": "y" * 500}),
    attachment({"type": "deferred_tools_delta", "addedNames": ["mcp__used_srv__a", "mcp__idle_srv__a", "mcp__idle_srv__b", "mcp__claude_ai_Idle__x", "mcp__ccd_session__y", "mcp__Claude_Browser__open", "mcp__visualize__show", "mcp__terminal__run", "mcp__claude-code-remote__list", "mcp__mcp-registry__list_connectors", "Read"]}),
]


class SetupReviewTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.base = Path(self.directory.name)
        self.root = self.base / "projects"
        self.project = self.root / "C--work-repo"
        self.project.mkdir(parents=True)
        self.settings = self.base / "settings.json"
        self.settings.write_text(json.dumps({"skillOverrides": {"off-skill": "off", "named-skill": "name-only", "idle-skill": "on"}}), encoding="utf-8")

    def tearDown(self):
        self.directory.cleanup()

    def transcript(self, name, events):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(event) for event in events) + "\nnot json\n", encoding="utf-8")
        stamp = NOW.timestamp() - 86400
        os.utime(path, (stamp, stamp))

    def full_setup(self):
        self.transcript("a.jsonl", [
            *START,
            response(70000, [tool_use("Skill", {"skill": "agent-context:used-skill"}), tool_use("mcp__used_srv__a")]),
            *[tool_error(SHELL_GUARD) for _ in range(5)],
            tool_error("SECRET-TOOL-OUTPUT Exit code 1"),
            typed("SECRET-PROMPT-TEXT"),
            hook("hook_success", "PreToolUse", 'node "C:\\secret-home\\hooks\\guard.mjs" pre', 500),
            hook("hook_non_blocking_error", "PreToolUse", 'node "C:\\secret-home\\hooks\\guard.mjs" pre', 40),
            hook("hook_blocking_error", "Stop", "python C:\\secret-home\\finisher.py", 100),
        ])
        self.transcript("b.jsonl", [response(1, stamp=OLD), response(999999)])
        self.transcript("c.jsonl", [*START, response(70000), typed("<command-message>slash-skill</command-message>\n<command-name>/slash-skill</command-name>"), typed("<command-name>/compact</command-name>")])
        self.transcript("d.jsonl", [*START, response(80000)])
        self.transcript("a/subagents/agent-1.jsonl", [
            attachment({"type": "skill_listing", "isInitial": True, "names": ["sub-skill"], "content": "z"}),
            response(500000, [tool_use("Skill", {"skill": "sub-skill"})]),
        ])

    def review(self, **extra):
        return setup_review.review(self.root, 14, NOW, [self.settings], **extra)

    def test_startup_counts_only_sessions_started_in_the_window(self):
        self.full_setup()
        startup = self.review()["startup"]
        self.assertEqual((startup["sessions"], startup["medianTokens"]), (3, 75010))
        parts = {item["name"]: item["medianBytes"] for item in startup["components"]}
        self.assertEqual(parts, {"Project CLAUDE.md": 2000, "skill listing": 500})

    def test_unused_skills_and_servers_exclude_used_and_switched_off_ones(self):
        self.full_setup()
        report = self.review()
        self.assertEqual(report["skills"]["neverUsed"], ["anthropic-skills:docx", "idle-skill", "plugin:idle"])
        self.assertNotIn("compact", report["skills"]["used"])
        self.assertEqual(report["skills"]["switchedOff"], ["named-skill", "off-skill"])
        self.assertIn("slash-skill", report["skills"]["used"])
        self.assertEqual(report["mcpServers"]["neverCalled"], ["claude_ai_Idle", "idle_srv"])
        self.assertEqual(report["mcpServers"]["clientProvided"], ["Claude_Browser", "ccd_session", "claude-code-remote", "mcp-registry", "terminal", "visualize"])
        self.assertEqual(report["mcpServers"]["offered"]["idle_srv"], {"tools": 2, "calls": 0, "sessions": 3})

    def test_refusals_by_rule_and_hook_time(self):
        self.full_setup()
        report = self.review()
        self.assertEqual(report["refusals"], [
            {"rule": "shell-guard:large-file", "count": 5, "repeatsInTranscript": 4},
            {"rule": "hook-block:Stop:finisher.py", "count": 1, "repeatsInTranscript": 0},
        ])
        guard = next(item for item in report["hooks"] if item["hook"] == "PreToolUse:guard.mjs")
        self.assertEqual((guard["runs"], guard["errors"], guard["p95Ms"], guard["maxMs"]), (2, 1, 500, 500))

    def test_proposals_are_ranked_and_cover_each_finding(self):
        self.full_setup()
        proposals = self.review()["proposals"]
        self.assertEqual(
            {item["kind"] for item in proposals},
            {"startup", "skills", "mcp", "refusal", "refusal-repeat", "hook-error", "hook-time"},
        )
        weights = [item["weight"] for item in proposals]
        self.assertEqual(weights, sorted(weights, reverse=True))
        skills = next(item for item in proposals if item["kind"] == "skills")
        self.assertIn("skillOverrides", skills["proposal"])
        self.assertIn("/plugin: plugin:idle", skills["proposal"])
        self.assertIn("not /plugin: anthropic-skills:docx", skills["proposal"])

    def test_report_holds_no_message_text_or_path(self):
        self.full_setup()
        dumped = json.dumps(self.review())
        for leaked in ("SECRET", "secret-home", "xxxx", "yyyy"):
            self.assertNotIn(leaked, dumped)

    def test_quiet_setup_proposes_nothing(self):
        self.transcript("a.jsonl", [response(1000, [tool_use("Read")])])
        report = self.review()
        self.assertEqual(report["proposals"], [])
        self.assertIn("No switch worth proposing.", setup_review.render(report))

    def test_long_name_lists_are_cut_in_the_proposal_only(self):
        names = [f"skill-{number:02d}" for number in range(15)]
        self.transcript("a.jsonl", [attachment({"type": "skill_listing", "names": names}), response(1000)])
        report = self.review()
        self.assertEqual(len(report["skills"]["neverUsed"]), 15)
        skills = next(item for item in report["proposals"] if item["kind"] == "skills")
        self.assertIn("and 3 more (see --json)", skills["evidence"])

    def test_hook_label_skips_the_interpreter_and_falls_back_to_the_hook_name(self):
        command = '"C:\\Program Files\\nodejs\\node.exe" "C:\\hooks\\check.js"'
        self.assertEqual(setup_review.hook_label({"hookEvent": "PostToolUse", "command": command}), "PostToolUse:check.js")
        self.assertEqual(setup_review.hook_label({"hookEvent": "SessionStart", "hookName": "SessionStart:startup", "command": "ac-start"}), "SessionStart:startup")

    def test_main_prints_the_ranked_list_and_writes_only_the_output(self):
        self.full_setup()
        output = self.base / "review.json"
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            status = setup_review.main(
                ["--projects-root", str(self.root), "--settings", str(self.settings), "--output", str(output)], now=NOW
            )
        self.assertEqual(status, 0)
        self.assertTrue(stdout.getvalue().startswith("Setup review, last 14 days: 4 sessions, 1 subagent transcripts."))
        self.assertIn("1. [", stdout.getvalue())
        self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["schemaVersion"], 1)
        self.assertEqual(sorted(path.name for path in self.base.iterdir()), ["projects", "review.json", "settings.json"])

    def test_usage_errors(self):
        broken = self.base / "broken.json"
        broken.write_text("{", encoding="utf-8")
        for args in (
            ["--projects-root", str(self.base / "missing")],
            ["--projects-root", str(self.root), "--days", "0"],
            ["--projects-root", str(self.root), "--settings", str(broken)],
            ["--days", "x"],
        ):
            with self.subTest(args=args), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(setup_review.main(args, now=NOW), 2)


if __name__ == "__main__":
    unittest.main()
