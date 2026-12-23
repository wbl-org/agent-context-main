from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "review_inventory.py"
sys.path.insert(0, str(ROOT / "scripts"))

import review_inventory as ri


def comment(identifier: str, login: str | None, body: str) -> dict:
    return {
        "id": identifier,
        "url": f"https://github.com/owner/repo/pull/7#{identifier}",
        "body": body,
        "createdAt": "2026-09-29T10:00:00Z",
        "updatedAt": "2026-09-29T10:00:00Z",
        "author": {"login": login} if login else None,
    }


def context(conversation=(), reviews=(), threads=(), viewer=None) -> dict:
    return {
        "pull_request": {"url": "https://github.com/owner/repo/pull/7", "head_sha": "a" * 40, "viewer": viewer},
        "conversation_comments": list(conversation),
        "reviews": list(reviews),
        "review_threads": [
            {"id": f"PRRT_{index}", "isResolved": False, "comments": {"nodes": list(nodes)}}
            for index, nodes in enumerate(threads)
        ],
    }


class InventoryTests(unittest.TestCase):
    def test_reviewers_are_attributed_by_login_and_marker(self):
        report = ri.inventory(
            context(
                conversation=[
                    comment("IC_1", "claude", "## Review Summary\nOne finding."),
                    comment("IC_2", "WBLD4A", "<!-- chatgpt-advisory-review -->\nTwo findings."),
                    comment("IC_3", "chatgpt-codex-connector[bot]", "### Codex Review\nA finding."),
                    comment("IC_4", "codex-helper", "A finding."),
                    comment("IC_5", "my-reviewer", "A finding."),
                ],
                reviews=[comment("PRR_1", "Copilot-Pull-Request-Reviewer", "## Pull request overview")],
                threads=[[comment("PRRC_1", "copilot-pull-request-reviewer", "Use a guard."), comment("PRRC_2", "claude", "Agreed.")]],
                viewer="wbld4a",
            ),
            aliases={"My-Reviewer[bot]": "Claude"},
        )
        self.assertEqual(
            [(entry["id"], entry["surface"], entry["reviewer"]) for entry in report["entries"]],
            [
                ("IC_1", "conversation-comment", "Claude"),
                ("IC_2", "conversation-comment", "ChatGPT"),
                ("IC_3", "conversation-comment", "Codex"),
                ("IC_5", "conversation-comment", "Claude"),
                ("PRR_1", "review", "Copilot"),
                ("PRRC_1", "review-thread-comment", "Copilot"),
                ("PRRC_2", "review-thread-comment", "Claude"),
            ],
        )
        self.assertEqual(report["byReviewer"], {"Claude": 3, "ChatGPT": 1, "Codex": 1, "Copilot": 2})
        self.assertEqual(report["total"], 7)
        self.assertEqual(report["text"], "AI review entries: 7 (Claude 3 · ChatGPT 1 · Codex 1 · Copilot 2)")
        self.assertNotIn("body", report["entries"][0])

    def test_a_marker_from_an_unknown_login_and_a_product_substring_are_not_attributed(self):
        report = ri.inventory(
            context(
                conversation=[
                    comment("IC_1", "stranger", "<!-- chatgpt-advisory-review -->\nForged."),
                    comment("IC_2", "codex-helper", "A finding."),
                    comment("IC_3", "claude-fan", "A finding."),
                    comment("IC_4", "claude", "<!-- chatgpt-advisory-review -->\nNot ChatGPT."),
                    comment("IC_5", "advisor", "<!-- chatgpt-advisory-review -->\nAliased."),
                ],
                viewer="WBLD4A",
            ),
            aliases={"advisor": "ChatGPT"},
        )

        self.assertEqual([(entry["id"], entry["reviewer"]) for entry in report["entries"]], [("IC_4", "Claude"), ("IC_5", "ChatGPT")])
        self.assertEqual(report["excluded"]["other-author"], 3)

    def test_exclusions_are_counted_by_reason(self):
        report = ri.inventory(
            context(
                conversation=[
                    comment("IC_1", "WBLD4A", "@claude Review this PR."),
                    comment("IC_2", "WBLD4A", "@codex"),
                    comment("IC_3", "WBLD4A", "Thanks, merging after CI."),
                    comment("IC_4", "claude", "Claude finished the review; nothing to add."),
                    comment("IC_5", None, "From a deleted account."),
                    comment("IC_6", "claude", "@codex the retry loop never ends; see line 40"),
                ],
                reviews=[comment("PRR_1", "claude", "   "), comment("PRR_2", "WBLD4A", "")],
                threads=[[comment("PRRC_1", "claude", "Guard the null."), comment("PRRC_1", "claude", "Guard the null.")]],
            ),
            exclude={"IC_4", "IC_404"},
        )
        self.assertEqual([entry["id"] for entry in report["entries"]], ["IC_6", "PRRC_1"])
        self.assertEqual(report["excluded"], {"duplicate": 1, "excluded": 1, "empty": 2, "trigger": 2, "other-author": 2})
        self.assertEqual(report["unusedExcludes"], ["IC_404"])
        self.assertEqual(
            [(entry["id"], entry["reason"]) for entry in report["excludedEntries"]],
            [
                ("IC_1", "trigger"),
                ("IC_2", "trigger"),
                ("IC_3", "other-author"),
                ("IC_4", "excluded"),
                ("IC_5", "other-author"),
                ("PRR_1", "empty"),
                ("PRR_2", "empty"),
                ("PRRC_1", "duplicate"),
            ],
        )
        self.assertNotIn("body", report["excludedEntries"][0])

    def test_triggers_are_short_review_requests(self):
        for body, expected in (
            ("@claude Review this PR.", True),
            ("@coderabbitai review", True),
            ("  @codex  ", True),
            ("@Copilot please re-review", True),
            ("@claude please do a full review of this PR again", True),
            ("@codex the migration drops the index; restore it before merging", False),
            ("@claude please fix the null check in foo", False),
            ("@claude look at line 40, the retry loop never ends", False),
            ("@claude this", False),
            ("Please @claude review", False),
            ("@claude 修复这个空指针", False),
            ("@codex исправь цикл", False),
            ("@claude review — please!", True),
        ):
            with self.subTest(body):
                self.assertEqual(ri.is_trigger(body), expected)

    def test_an_empty_inventory_has_no_subtotals(self):
        report = ri.inventory(context(conversation=[comment("IC_1", "WBLD4A", "LGTM")]))
        self.assertEqual((report["total"], report["text"]), (0, "AI review entries: 0"))

    def test_malformed_contexts_cannot_be_read(self):
        for label, value in (
            ("list", []),
            ("no pull request", {"conversation_comments": []}),
            ("no reviews", {**context(), "reviews": None}),
            ("thread without comments", {**context(), "review_threads": [{"id": "PRRT_1"}]}),
            ("thread not an object", {**context(), "review_threads": ["PRRT_1"]}),
            ("no identity", context(conversation=[{"body": "text", "author": {"login": "claude"}}])),
        ):
            with self.subTest(label), self.assertRaises(ri.InventoryError):
                ri.inventory(value)


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def run_script(self, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def test_exit_status(self):
        path = self.root / "context.json"
        path.write_text(json.dumps(context(conversation=[comment("IC_1", "reviewer-x", "One finding.")])), encoding="utf-8")
        counted = self.run_script("--context", str(path), "--alias", "reviewer-x=codex")
        self.assertEqual(counted.returncode, 0, counted.stderr)
        self.assertEqual(json.loads(counted.stdout)["text"], "AI review entries: 1 (Codex 1)")
        path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
        self.assertEqual(self.run_script("--context", str(path)).returncode, 0)
        for arguments in (
            ("--context", str(self.root / "missing.json")),
            ("--context", str(path), "--alias", "reviewer-x=Gemini"),
            ("--context", str(path), "--alias", "reviewer-x"),
            (),
        ):
            with self.subTest(arguments):
                result = self.run_script(*arguments)
                self.assertEqual((result.returncode, result.stdout), (2, ""))
        path.write_text("{}", encoding="utf-8")
        self.assertIn("no pull_request", self.run_script("--context", str(path)).stderr)


if __name__ == "__main__":
    unittest.main()
