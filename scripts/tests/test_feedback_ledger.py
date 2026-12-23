from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "feedback_ledger.py"
TEMPLATE = ROOT / "templates" / "development" / "feedback-ledger.json"
sys.path.insert(0, str(ROOT / "scripts"))

import feedback_ledger as fl

HEAD = "b" * 40


def item(identifier: str, status: str = "open", severity: str = "blocking", **fields) -> dict:
    return {
        "id": identifier,
        "source": "github-review-thread",
        "sourceUrl": f"https://github.com/owner/repo/pull/7#{identifier}",
        "requirement": "Guard the null value.",
        "severity": severity,
        "status": status,
        "path": "src/file.ts",
        "symbol": None,
        "firstSeenHead": HEAD,
        "lastVerifiedHead": HEAD,
        "sourceUpdatedAt": "2026-09-29T10:00:00Z",
        "relatedCommits": [],
        "validationEvidence": [],
        "relatedItems": [],
        "statusReason": "Checked against the current head.",
        **fields,
    }


def ledger(*items: dict) -> dict:
    return {"schemaVersion": 1, "snapshotId": "snapshot-1", "lastUpdatedRunId": "run-1", "items": list(items)}


def comment(identifier: str, login: str, body: str, updated: str = "2026-09-29T10:00:00Z") -> dict:
    return {
        "id": identifier,
        "url": f"https://github.com/owner/repo/pull/7#{identifier}",
        "body": body,
        "createdAt": "2026-09-29T09:00:00Z",
        "updatedAt": updated,
        "author": {"login": login},
    }


def context() -> dict:
    return {
        "pull_request": {"url": "https://github.com/owner/repo/pull/7", "head_sha": HEAD},
        "conversation_comments": [
            comment("IC_1", "claude", "## Review Summary\nOne finding."),
            comment("IC_2", "WBLD4A", "@claude Review this PR."),
            comment("IC_3", "WBLD4A", "  "),
            comment("IC_4", "WBLD4A", "@claude look at line 40, the retry loop never ends"),
        ],
        "reviews": [
            {**comment("PRR_1", "copilot-pull-request-reviewer", "## Pull request overview"), "submittedAt": "2026-09-29T11:00:00Z"},
            {**comment("PRR_2", "WBLD4A", ""), "submittedAt": "2026-09-29T11:00:00Z"},
        ],
        "review_threads": [
            {
                "id": "PRRT_1",
                "isResolved": False,
                "path": "src/file.ts",
                "comments": {
                    "nodes": [
                        comment("PRRC_1", "copilot-pull-request-reviewer", "Guard the null."),
                        comment("PRRC_2", "WBLD4A", "Done.", "2026-09-29T12:00:00Z"),
                    ]
                },
            },
            {"id": "PRRT_2", "isResolved": True, "path": "src/other.ts", "comments": {"nodes": [comment("PRRC_3", "claude", "Rename it.")]}},
        ],
        "feedback_snapshot": {"feedback_fingerprint": "f" * 64},
    }


class LedgerTests(unittest.TestCase):
    def fields(self, errors: list[dict]) -> list[tuple]:
        return [(error.get("item"), error.get("field")) for error in errors]

    def test_template_items_validate_once_filled(self):
        template = json.loads(TEMPLATE.read_text(encoding="utf-8"))
        self.assertEqual(tuple(template["items"][0]), fl.FIELDS)
        self.assertEqual(fl.validate_ledger(ledger(item("PRRT_1"))), [])

    def test_item_errors_name_the_item_and_field(self):
        broken = item("PRRT_1", status="fixed", severity="major", firstSeenHead="abc1234", sourceUpdatedAt="yesterday", sourceUrl="http://example.test")
        del broken["symbol"]
        broken["relatedCommits"] = ["", 3]
        self.assertEqual(
            sorted(self.fields(fl.validate_ledger(ledger(broken)))),
            sorted(
                [
                    ("PRRT_1", "symbol"),
                    ("PRRT_1", "severity"),
                    ("PRRT_1", "status"),
                    ("PRRT_1", "firstSeenHead"),
                    ("PRRT_1", "sourceUrl"),
                    ("PRRT_1", "sourceUpdatedAt"),
                    ("PRRT_1", "relatedCommits"),
                ]
            ),
        )
        self.assertEqual(self.fields(fl.validate_ledger(ledger(item("PRRT_1", sourceUpdatedAt="2026-09-29")))), [("PRRT_1", "sourceUpdatedAt")])
        self.assertEqual(fl.validate_ledger(ledger(item("PRRT_1", sourceUpdatedAt="2026-09-29T10:00:00.123+02:00", sourceUrl=None, path=None))), [])

    def test_ledger_errors(self):
        self.assertEqual(self.fields(fl.validate_ledger([])), [(None, None)])
        self.assertEqual(
            self.fields(fl.validate_ledger({"schemaVersion": 2, "snapshotId": "", "items": {}})),
            [(None, "schemaVersion"), (None, "snapshotId"), (None, "lastUpdatedRunId"), (None, "items")],
        )
        self.assertEqual(
            self.fields(fl.validate_ledger(ledger(item("PRRT_1"), item("PRRT_1"), "text", {**item(""), "id": 4}))),
            [("PRRT_1", "id"), ("#3", None), ("#4", "id")],
        )

    def test_related_items_and_duplicates(self):
        survivor = item("PRRT_1")
        cases = (
            ("unknown", [survivor, item("PRRT_2", relatedItems=["PRRT_9"])], [("PRRT_2", "relatedItems")]),
            ("itself", [survivor, item("PRRT_2", relatedItems=["PRRT_2", "PRRT_1"])], [("PRRT_2", "relatedItems")]),
            ("duplicate without survivor", [survivor, item("PRRT_2", status="duplicate")], [("PRRT_2", "relatedItems")]),
            (
                "duplicate of a duplicate",
                [item("PRRT_2", status="duplicate", relatedItems=["PRRT_3"]), item("PRRT_3", status="duplicate", relatedItems=["PRRT_2"])],
                [("PRRT_2", "relatedItems"), ("PRRT_3", "relatedItems")],
            ),
            ("duplicate of a survivor", [survivor, item("PRRT_2", status="duplicate", relatedItems=["PRRT_1"])], []),
            ("object as related item", [survivor, item("PRRT_2", relatedItems=[{"id": "PRRT_1"}])], [("PRRT_2", "relatedItems")]),
        )
        for label, items, expected in cases:
            with self.subTest(label):
                self.assertEqual(self.fields(fl.validate_ledger(ledger(*items))), expected)

    def test_draft_accepts_only_the_fields_seed_leaves_empty(self):
        draft = item("PRRT_1", requirement=None, severity=None, status=None, statusReason=None, lastVerifiedHead=None)
        self.assertEqual(fl.validate_ledger({**ledger(draft), "snapshotId": None, "lastUpdatedRunId": None}, draft=True), [])
        self.assertEqual(
            self.fields(fl.validate_ledger(ledger(draft))),
            [("PRRT_1", "requirement"), ("PRRT_1", "statusReason"), ("PRRT_1", "severity"), ("PRRT_1", "status"), ("PRRT_1", "lastVerifiedHead")],
        )
        self.assertEqual(self.fields(fl.validate_ledger(ledger({**draft, "firstSeenHead": None}), draft=True)), [("PRRT_1", "firstSeenHead")])

    def test_counts_follow_the_mapping(self):
        items = [
            item("A", "verified"),
            item("B", "open"),
            item("C", "outdated-but-applicable"),
            item("D", "partially-resolved"),
            item("E", "needs-clarification", "question"),
            item("F", "blocked"),
            item("G", "not-applicable", "non-blocking"),
            item("H", "duplicate", relatedItems=["B"]),
            item("I", "verified", "informational"),
        ]
        report = fl.counts(ledger(*items))
        self.assertEqual(report["counts"], {"resolved": 1, "unresolved": 5, "notApplicable": 1})
        self.assertEqual(report["excluded"], {"duplicate": 1, "informational": 1})
        self.assertEqual(report["transitional"], [])
        lines = fl.count_lines(report["counts"], {"text": "AI review entries: 9 (Claude 9)"})
        self.assertEqual(lines["reviewFollowUp"], "AI review entries: 9 (Claude 9) · feedback: resolved 1 · unresolved 5")
        self.assertEqual(lines["prReviewer"], "**Review threads**: 1 resolved - 5 unresolved - 1 not applicable")
        self.assertEqual(fl.count_lines(report["counts"], None)["reviewFollowUp"], "feedback: resolved 1 · unresolved 5")
        transitional = fl.counts(ledger(item("A", "implemented"), item("B", "resolved-by-reviewer")))
        self.assertEqual(transitional["transitional"], [{"item": "A", "status": "implemented"}, {"item": "B", "status": "resolved-by-reviewer"}])
        self.assertEqual(transitional["counts"], {"resolved": 0, "unresolved": 0, "notApplicable": 0})

    def test_seed_adds_only_new_feedback(self):
        seeded, added, triggers = fl.seed(context(), run_id="run-2")
        self.assertEqual(added, ["IC_1", "IC_4", "PRR_1", "PRRT_1"])
        self.assertEqual(triggers, ["IC_2"])
        self.assertEqual(fl.validate_ledger(seeded, draft=True), [])
        self.assertEqual((seeded["snapshotId"], seeded["lastUpdatedRunId"]), ("f" * 64, "run-2"))
        thread = seeded["items"][3]
        self.assertEqual(
            {key: thread[key] for key in ("source", "sourceUrl", "path", "firstSeenHead", "lastVerifiedHead", "sourceUpdatedAt", "status")},
            {
                "source": "github-review-thread",
                "sourceUrl": "https://github.com/owner/repo/pull/7#PRRC_1",
                "path": "src/file.ts",
                "firstSeenHead": HEAD,
                "lastVerifiedHead": None,
                "sourceUpdatedAt": "2026-09-29T12:00:00Z",
                "status": None,
            },
        )
        self.assertEqual(seeded["items"][2]["sourceUpdatedAt"], "2026-09-29T11:00:00Z")
        existing = ledger(item("PRRT_1", "verified"), item("F1", sourceUrl="https://github.com/owner/repo/pull/7#IC_1"))
        before = deepcopy(existing)
        extended, added, _ = fl.seed(context(), existing)
        self.assertEqual(added, ["IC_4", "PRR_1"])
        self.assertEqual(extended["items"][:2], before["items"])
        self.assertEqual(existing, before)
        self.assertEqual(extended["lastUpdatedRunId"], "run-1")

    def test_seed_rejects_other_input(self):
        for label, value in (
            ("no pull request", {"reviews": []}),
            ("no threads", {**context(), "review_threads": None}),
            ("no identity", {**context(), "reviews": [{"body": "text"}]}),
            ("review request without identity", {**context(), "conversation_comments": [{"body": "@claude review"}]}),
            ("review not an object", {**context(), "reviews": ["text"]}),
            ("thread not an object", {**context(), "review_threads": ["PRRT_9"]}),
            ("thread comments not objects", {**context(), "review_threads": [{"id": "PRRT_9", "isResolved": False, "comments": {"nodes": ["text"]}}]}),
        ):
            with self.subTest(label), self.assertRaises(fl.LedgerError):
                fl.seed(value)


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write(self, name: str, value: object) -> str:
        path = self.root / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return str(path)

    def run_script(self, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def test_validate_and_counts_exit_status(self):
        valid = self.write("valid.json", ledger(item("A", "verified"), item("B")))
        self.assertEqual(self.run_script("validate", valid).returncode, 0)
        invalid = self.write("invalid.json", ledger(item("A", "fixed")))
        result = self.run_script("validate", invalid)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["errors"][0]["field"], "status")
        self.assertEqual(self.run_script("counts", invalid).returncode, 1)
        inventory = self.write("inventory.json", {"text": "AI review entries: 2 (Codex 2)"})
        counted = self.run_script("counts", valid, "--inventory", inventory)
        self.assertEqual(counted.returncode, 0, counted.stderr)
        self.assertEqual(json.loads(counted.stdout)["lines"]["reviewFollowUp"], "AI review entries: 2 (Codex 2) · feedback: resolved 1 · unresolved 1")
        pending = self.write("pending.json", ledger(item("A", "implemented")))
        self.assertEqual(self.run_script("counts", pending).returncode, 1)

    def test_seed_writes_the_ledger(self):
        source = self.write("context.json", context())
        output = self.root / "ledger.json"
        result = self.run_script("seed", "--context", source, "--output", str(output), "--run-id", "run-3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {"output": str(output), "added": ["IC_1", "IC_4", "PRR_1", "PRRT_1"], "skippedTriggers": ["IC_2"], "items": 4},
        )
        self.assertEqual(self.run_script("validate", str(output), "--draft").returncode, 0)
        again = self.run_script("seed", "--context", source, "--ledger", str(output))
        self.assertEqual(json.loads(again.stdout), json.loads(output.read_text(encoding="utf-8")))

    def test_cannot_run(self):
        valid = self.write("valid.json", ledger(item("A")))
        not_inventory = self.write("inventory.json", {"total": 2})
        for arguments in (
            ("validate", str(self.root / "missing.json")),
            ("counts", valid, "--inventory", not_inventory),
            ("seed", "--context", valid),
            ("seed", "--context", self.write("context.json", context()), "--ledger", self.write("list.json", [])),
            ("seed",),
            (),
        ):
            with self.subTest(arguments):
                result = self.run_script(*arguments)
                self.assertEqual((result.returncode, result.stdout), (2, ""))


if __name__ == "__main__":
    unittest.main()
