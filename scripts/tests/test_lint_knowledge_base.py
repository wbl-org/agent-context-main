from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "lint_knowledge_base.py"
sys.path.insert(0, str(ROOT / "scripts"))

import evidence_store
import lint_knowledge_base as kb

kb.os.environ.pop(evidence_store.LOGS_ROOT_VARIABLE, None)

TODAY = date(2026, 9, 29)
PROBLEM_FILE = "common-problems/tool-cache-survives-upgrade.md"
PATTERN_FILE = "code-quality/serial-remote-calls.md"
PROBLEM = """# Tool cache survives an upgrade

- Last verified: 2026-09-20
- Context: a generic build tool
- Occurrences: 3
- Last occurred: 2026-09-25

## Problem
The old cache is read.

## Cause
The cache key ignores the version.

## Solution
Clear the cache.

## Validation
The build passed after clearing it.

## Scope and limits
Only the named tool.
"""
PATTERN = """# Serial remote calls in a loop

- Category: performance
- Last observed: 2026-09-21
- Observation count: 3
- Distinct review targets: 2
- Scope: code that calls a remote service per item

## Principle
Batch remote calls.

## Review signals
An await inside a loop.

## Preferred direction
Bounded concurrency.

## Validation
A test counts the calls.

## Limits
Ordered side effects.
"""


class KnowledgeBaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.write("common-problems/README.md", "# Common technical problems\n\nIntro.\n")
        self.write("code-quality/README.md", "# Code quality review knowledge\n\nIntro.\n")
        self.write("code-quality/authoring-rules.md", "# Rules\n\nNot an entry.\n")
        self.write(PROBLEM_FILE, PROBLEM)
        self.write(PATTERN_FILE, PATTERN)
        (self.root / "logs" / "Development" / "owner__tracked").mkdir(parents=True)

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def read(self, relative: str) -> str:
        return (self.root / relative).read_bytes().decode("utf-8")

    def lint(self, write_index: bool = False) -> dict:
        return kb.lint(self.root, write_index, TODAY)

    def indexed(self) -> dict:
        return self.lint(write_index=True)

    def errors(self, report: dict) -> list[tuple[str, str]]:
        return [(item["path"], item["rule"]) for item in report["errors"]]

    def test_write_index_adds_a_generated_index_that_then_passes(self):
        self.assertEqual(
            self.errors(self.lint()),
            [("common-problems/README.md", "index"), ("code-quality/README.md", "index")],
        )
        report = self.indexed()
        self.assertEqual((report["valid"], report["entries"], report["warnings"]), (True, 2, []))
        readme = self.read("common-problems/README.md")
        self.assertTrue(readme.startswith("# Common technical problems\n\nIntro.\n\n## Index\n\n" + kb.INDEX_START))
        self.assertIn("| Entry | Context | Last verified | Occurrences | Last occurred |\n|---|---|---|---|---|\n", readme)
        self.assertIn("| [Tool cache survives an upgrade](tool-cache-survives-upgrade.md) | a generic build tool | 2026-09-20 | 3 | 2026-09-25 |", readme)
        self.assertIn(
            "| [Serial remote calls in a loop](serial-remote-calls.md) | performance | 2026-09-21 | 3 |",
            self.read("code-quality/README.md"),
        )
        self.assertNotIn("authoring-rules.md", self.read("code-quality/README.md"))
        self.assertEqual(self.indexed()["valid"], True)
        self.assertEqual(self.read("common-problems/README.md"), readme)

    def test_index_is_replaced_between_its_markers(self):
        self.indexed()
        readme = self.read("common-problems/README.md") + "\n## After the index\n\nKept.\n"
        self.write("common-problems/README.md", readme.replace(kb.INDEX_START, kb.INDEX_START + "\nhand edit"))
        self.write(PROBLEM_FILE, PROBLEM.replace("# Tool cache survives an upgrade", "# Build cache | survives an upgrade"))
        self.assertEqual(self.errors(self.lint()), [("common-problems/README.md", "index")])
        self.assertTrue(self.indexed()["valid"])
        rewritten = self.read("common-problems/README.md")
        self.assertEqual(rewritten.count(kb.INDEX_START), 1)
        self.assertNotIn("hand edit", rewritten)
        self.assertIn("[Build cache \\| survives an upgrade](tool-cache-survives-upgrade.md)", rewritten)
        self.assertTrue(rewritten.endswith(kb.INDEX_END + "\n\n## After the index\n\nKept.\n"))

    def test_broken_index_markers_are_reported_and_left_alone(self):
        self.indexed()
        readme = self.read("common-problems/README.md") + "\n## After the index\n\nKept.\n"
        for label, text in (
            ("unpaired", readme.replace(kb.INDEX_END, "")),
            ("repeated", readme + kb.INDEX_START + "\n" + kb.INDEX_END + "\n"),
            ("reversed", readme.replace(kb.INDEX_START, "@@").replace(kb.INDEX_END, kb.INDEX_START).replace("@@", kb.INDEX_END)),
        ):
            with self.subTest(label):
                self.write("common-problems/README.md", text)
                report = self.indexed()
                self.assertEqual(
                    [(item["path"], item["rule"], "markers" in item["message"]) for item in report["errors"]],
                    [("common-problems/README.md", "index", True)],
                )
                self.assertEqual(self.read("common-problems/README.md"), text)

    def test_write_index_keeps_the_line_endings(self):
        self.write("common-problems/README.md", "# Common technical problems\r\n\r\nIntro.\r\n")
        self.indexed()
        raw = (self.root / "common-problems/README.md").read_bytes()
        self.assertIn(kb.INDEX_END.encode("utf-8") + b"\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertNotIn(b"\r", (self.root / "code-quality/README.md").read_bytes())
        self.assertTrue(self.lint()["valid"])

    def test_a_new_entry_makes_the_index_stale(self):
        self.indexed()
        self.write("common-problems/proxy-drops-long-uploads.md", PROBLEM.replace("Tool cache survives an upgrade", "Proxy drops long uploads"))
        self.assertEqual(self.errors(self.lint()), [("common-problems/README.md", "index")])

    def test_metadata_must_be_the_directory_fields_in_order_with_values(self):
        for label, text, line in (
            ("missing", PROBLEM.replace("- Context: a generic build tool\n", ""), None),
            ("reordered", PROBLEM.replace("- Last verified: 2026-09-20\n- Context: a generic build tool", "- Context: a generic build tool\n- Last verified: 2026-09-20"), None),
            ("empty", PROBLEM.replace("- Context: a generic build tool", "- Context:"), 4),
        ):
            with self.subTest(label):
                self.write(PROBLEM_FILE, text)
                errors = self.indexed()["errors"]
                self.assertEqual([(item["rule"], item.get("line")) for item in errors], [("metadata", line)])

    def test_occurrences_is_a_positive_count_and_last_occurred_a_date(self):
        for label, text, message in (
            ("zero", PROBLEM.replace("- Occurrences: 3", "- Occurrences: 0"), "Occurrences is not a positive integer"),
            ("word", PROBLEM.replace("- Occurrences: 3", "- Occurrences: many"), "Occurrences is not a positive integer"),
            ("future", PROBLEM.replace("2026-09-25", "2026-10-01"), "Last occurred is in the future"),
        ):
            with self.subTest(label):
                self.write(PROBLEM_FILE, text)
                self.assertEqual([item["message"] for item in self.indexed()["errors"]], [message])

    def test_record_counts_one_more_occurrence_and_refreshes_the_index(self):
        self.indexed()
        recorded = kb.record_occurrence(self.root, "tool-cache-survives-upgrade", TODAY)
        self.assertEqual(recorded, {"entry": PROBLEM_FILE, "occurrences": 4, "lastOccurred": "2026-09-29"})
        text = self.read(PROBLEM_FILE)
        self.assertIn("- Occurrences: 4\n- Last occurred: 2026-09-29\n", text)
        self.assertEqual(self.errors(self.lint()), [("common-problems/README.md", "index")])
        self.assertTrue(self.indexed()["valid"])
        self.assertIn("| 2026-09-20 | 4 | 2026-09-29 |", self.read("common-problems/README.md"))
        for entry in ("missing-entry", "README"):
            with self.subTest(entry), self.assertRaises(kb.KnowledgeBaseError):
                kb.record_occurrence(self.root, entry, TODAY)
        self.write(PROBLEM_FILE, PROBLEM.replace("- Occurrences: 3\n", ""))
        with self.assertRaises(kb.KnowledgeBaseError):
            kb.record_occurrence(self.root, "tool-cache-survives-upgrade.md", TODAY)

    def test_dates_are_real_and_no_later_than_tomorrow(self):
        for value, message in (("2026-02-30", "is not a YYYY-MM-DD date"), ("26-09-20", "is not a YYYY-MM-DD date"), ("2026-9-5", "is not a YYYY-MM-DD date"), ("2026-10-01", "is in the future")):
            with self.subTest(value):
                self.write(PROBLEM_FILE, PROBLEM.replace("2026-09-20", value))
                errors = self.indexed()["errors"]
                self.assertEqual([(item["rule"], item["line"], item["message"]) for item in errors], [("metadata", 3, f"Last verified {message}")])
        self.write(PROBLEM_FILE, PROBLEM.replace("2026-09-20", "2026-09-30"))
        self.assertTrue(self.indexed()["valid"])

    def test_sections_are_the_directory_sections_in_order_and_hold_text(self):
        reordered = PROBLEM.replace("## Problem\nThe old cache is read.\n\n## Cause\nThe cache key ignores the version.", "## Cause\nThe cache key ignores the version.\n\n## Problem\nThe old cache is read.")
        self.write(PROBLEM_FILE, reordered)
        self.assertEqual(self.errors(self.indexed()), [(PROBLEM_FILE, "sections")])
        self.write(PROBLEM_FILE, PROBLEM.replace("The build passed after clearing it.\n", ""))
        errors = self.indexed()["errors"]
        self.assertEqual([(item["rule"], item["line"], item["message"]) for item in errors], [("sections", 17, "Validation is empty")])

    def test_file_name_and_title(self):
        (self.root / PROBLEM_FILE).rename(self.root / "common-problems/Tool_Cache.md")
        self.assertEqual(self.errors(self.indexed()), [("common-problems/Tool_Cache.md", "file-name")])
        self.write("common-problems/Tool_Cache.md", PROBLEM.replace("# Tool cache survives an upgrade\n", "Tool cache survives an upgrade\n"))
        report = self.indexed()
        self.assertEqual(self.errors(report), [("common-problems/Tool_Cache.md", "file-name"), ("common-problems/Tool_Cache.md", "title")])
        self.assertIn("| [Tool_Cache.md](Tool_Cache.md) |", self.read("common-problems/README.md"))

    def test_identifiers_of_tracked_work_are_errors(self):
        commit = "0123456789abcdef" * 2 + "01234567"
        found = (
            ("Jira key", "Fixed under ABC-123."),
            ("commit SHA", f"Fixed by {commit}."),
            ("pull-request number", "Reviewed in PR #42."),
            ("pull-request number", "Reviewed in pull request 7."),
            ("workflow run", "See actions/runs/123456."),
            ("workflow run", "The run `33533839894` passed."),
            ("tracked repository reference", "Tracked as owner/tracked#12."),
            ("tracked repository reference", "See github.com/Owner/Tracked/pull/3."),
        )
        for label, line in found:
            with self.subTest(line):
                self.write(PROBLEM_FILE, PROBLEM.replace("The build passed after clearing it.", line))
                errors = self.indexed()["errors"]
                self.assertEqual([(item["rule"], item["line"]) for item in errors], [("identifier", 18)])
                self.assertTrue(errors[0]["message"].startswith(label + " "), errors[0]["message"])
        allowed = "Upstream openai/codex#37738 on 2026-09-29, commit abc1234, SHA-256 and ISO-8601 dates, a run 42 times."
        self.write(PROBLEM_FILE, PROBLEM.replace("The build passed after clearing it.", allowed))
        self.assertTrue(self.indexed()["valid"])

    def test_code_quality_category_and_counts(self):
        for label, old, new, rule in (
            ("category", "performance", "style", "category"),
            ("zero", "Observation count: 3", "Observation count: 0", "count"),
            ("word", "Distinct review targets: 2", "Distinct review targets: two", "count"),
            ("superscript", "Observation count: 3", "Observation count: ²", "count"),
            ("targets", "Distinct review targets: 2", "Distinct review targets: 4", "count"),
        ):
            with self.subTest(label):
                self.write(PATTERN_FILE, PATTERN.replace(old, new))
                self.assertEqual(self.errors(self.indexed()), [(PATTERN_FILE, rule)])
        self.write(PATTERN_FILE, PATTERN.replace("Observation count: 3", "Observation count: 1").replace("Distinct review targets: 2", "Distinct review targets: 1"))
        report = self.indexed()
        self.assertTrue(report["valid"])
        self.assertEqual([(item["path"], item["rule"]) for item in report["warnings"]], [(PATTERN_FILE, "count")])

    def test_close_titles_are_a_warning(self):
        self.write("common-problems/tool-cache-survives-an-upgrade-again.md", PROBLEM.replace("Tool cache survives an upgrade", "The tool cache survives an upgrade again"))
        self.write("common-problems/proxy-drops-long-uploads.md", PROBLEM.replace("Tool cache survives an upgrade", "Proxy drops long uploads"))
        report = self.indexed()
        self.assertTrue(report["valid"])
        self.assertEqual(
            [(item["path"], item["rule"], item["message"]) for item in report["warnings"]],
            [
                (
                    "common-problems/tool-cache-survives-an-upgrade-again.md",
                    "similar-title",
                    "the title is close to common-problems/tool-cache-survives-upgrade.md; check that they are two problems",
                )
            ],
        )

    def test_crlf_files_are_read_as_lf(self):
        self.write(PROBLEM_FILE, PROBLEM.replace("\n", "\r\n"))
        self.indexed()
        readme = self.read("common-problems/README.md").replace("\n", "\r\n")
        self.write("common-problems/README.md", readme)
        self.assertTrue(self.lint()["valid"])

    def test_tracked_repositories_come_from_the_development_directories(self):
        (self.root / "logs" / "Development" / "Another__repo").mkdir()
        (self.root / "logs" / "Development" / "README.md").write_text("", encoding="utf-8")
        self.assertEqual(kb.tracked_repositories(self.root), ["Another/repo", "owner/tracked"])
        snapshot = self.root / "snapshot"
        shutil.move(str(self.root / "logs"), str(snapshot / "logs"))
        self.assertEqual(kb.tracked_repositories(self.root), [])
        self.assertEqual(kb.tracked_repositories(self.root, snapshot), ["Another/repo", "owner/tracked"])

    def test_a_logs_root_without_tracked_repositories_is_a_visible_warning(self):
        empty = self.root / "empty-logs"
        empty.mkdir()
        report = kb.lint(self.root, True, TODAY, empty)
        self.assertTrue(report["valid"])
        self.assertEqual([(item["path"], item["rule"]) for item in report["warnings"] if item["path"] == "logs/Development"], [("logs/Development", "identifier")])

    def test_a_moved_repository_is_tracked_under_each_name(self):
        (self.root / "logs" / "Development" / "WBLD4A__agent-context").mkdir()
        repositories = kb.tracked_repositories(self.root)
        self.assertEqual(repositories, ["WBLD4A/agent-context", "owner/tracked", "wbl-org/agent-context"])
        patterns = dict(kb.identifier_patterns(repositories))
        for line in ("wbl-org/agent-context#123", "github.com/wbl-org/agent-context/pull/45", "WBLD4A/agent-context#7"):
            with self.subTest(line):
                self.assertIsNotNone(patterns["tracked repository reference"].search(line))

    def test_configured_store_lists_repositories_or_warns_when_unreachable(self):
        (self.root / ".agents").mkdir(exist_ok=True)
        (self.root / ".agents" / "evidence-store.json").write_text("{}", encoding="utf-8")
        store = mock.Mock()
        store.children.return_value = ["README.md", "Remote__repo"]
        with mock.patch.object(evidence_store, "configured_store", return_value=store):
            self.assertEqual(kb.tracked_repositories(self.root), ["Remote/repo"])
            store.children.side_effect = evidence_store.EvidenceError("evidence Git fetch failed")
            report = self.indexed()
        store.children.assert_called_with("logs/Development")
        self.assertTrue(report["valid"])
        self.assertIn("tracked-repository references were not checked", report["warnings"][-1]["message"])

    def test_unreadable_knowledge_base_raises(self):
        (self.root / PROBLEM_FILE).write_bytes(b"# Bad \xff title\n")
        with self.assertRaisesRegex(kb.KnowledgeBaseError, "tool-cache-survives-upgrade.md"):
            self.lint()
        shutil.rmtree(self.root / "code-quality")
        (self.root / PROBLEM_FILE).unlink()
        with self.assertRaisesRegex(kb.KnowledgeBaseError, "code-quality is not a directory"):
            self.lint()

    def run_script(self, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--repository-root", str(self.root), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def test_command_line_reports_json_and_exit_status(self):
        stale = self.run_script()
        self.assertEqual(stale.returncode, 1, stale.stderr)
        self.assertEqual([item["rule"] for item in json.loads(stale.stdout)["errors"]], ["index", "index"])
        written = self.run_script("--write-index")
        self.assertEqual(written.returncode, 0, written.stderr)
        self.assertEqual(json.loads(written.stdout), {"entries": 2, "errors": [], "warnings": [], "valid": True})
        self.assertEqual(self.run_script().returncode, 0)
        shutil.rmtree(self.root / "common-problems")
        missing = self.run_script()
        self.assertEqual((missing.returncode, missing.stdout), (2, ""))
        self.assertIn("common-problems is not a directory", missing.stderr)


if __name__ == "__main__":
    unittest.main()
