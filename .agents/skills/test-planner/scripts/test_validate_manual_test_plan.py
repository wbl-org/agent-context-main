from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import validate_manual_test_plan

PLAN = """# Test Plan

### 1. Export the weekly report

1. Sign in as a user with the `Reports` permission and open the weekly report.
2. Select `Export` and choose CSV.
   - Use a week that has at least two report lines.
3. Verify that the downloaded file holds a header row and one row per report line.

### 2. Export an empty week

1. Open the weekly report for a week without report lines.
2. Select `Export` and choose CSV.
3. Verify that the file holds only the header row.
"""

KEYWORDS = """# Test Plan Keywords

### 1. Export the weekly report

Setup: user with `Reports` permission
Weekly report (2+ lines)
Export + CSV

### 2. Export an empty week

Weekly report (no lines)
Export + CSV
"""

TITLES = ["Export the weekly report", "Export an empty week"]


class ValidateManualTestPlanTests(unittest.TestCase):
    def test_a_plan_in_the_template_format_passes(self):
        self.assertEqual(validate_manual_test_plan.validate(PLAN), ([], [], 2))
        self.assertEqual(validate_manual_test_plan.validate(PLAN.replace("# Test Plan", "# Export checks"), title="Export checks")[0], [])
        bold = PLAN.replace("### 2. Export an empty week", "### 2. Export an **empty** week")
        self.assertEqual(validate_manual_test_plan.validate(bold, allow_bold_headings=True)[0], [])
        self.assertEqual(validate_manual_test_plan.validate(PLAN.replace("\n", "\r\n"))[0], [])
        for title in ("SHA256 checksum of the export matches", "ISO-8601 dates in the export", "UTF-16 export opens in Excel",
                      "Export as UTF-8 (UTF-8)", "Export with [SHA-512] digest"):
            with self.subTest(title=title):
                self.assertEqual(validate_manual_test_plan.validate(PLAN.replace("Export an empty week", title))[0], [])

    def test_each_format_rule_is_an_error(self):
        cases = (
            ("# Test Plan\n", "Here is the test plan.\n\n# Test Plan\n", "must be the title"),
            ("# Test Plan\n", "# Test Plan for pull request 12\n", "must be the title"),
            ("### 2. Export an empty week", "### 3. Export an empty week", "is case 3, expected case 2"),
            ("### 1. Export the weekly report", "### 1. TP-001 Export the weekly report", "identifier such as TP-001"),
            ("### 1. Export the weekly report", "### 1. [TP-001] Export the weekly report", "identifier such as TP-001"),
            ("### 1. Export the weekly report", "### 1. Export the weekly report (TP-001)", "identifier such as TP-001"),
            ("### 1. Export the weekly report", "### 1. TP001 Export the weekly report", "identifier such as TP-001"),
            ("### 1. Export the weekly report", "### 1. Export the weekly report [QA-7] daily", "identifier such as TP-001"),
            ("### 1. Export the weekly report", "### 1. QA123 Export the weekly report", "identifier such as TP-001"),
            ("### 1. Export the weekly report", "### 1. ES-5 Export the weekly report", "identifier such as TP-001"),
            ("### 1. Export the weekly report", "### 1. CP-12 Export the weekly report", "identifier such as TP-001"),
            ("### 1. Export the weekly report", "### 1. SHA-001 Export the weekly report", "identifier such as TP-001"),
            ("### 2. Export an empty week", "### 2. Export an **empty** week", "bolds a heading"),
            ("### 2. Export an empty week\n", "## Preconditions\n\nA week without lines.\n\n### 2. Export an empty week\n", "separate preconditions"),
            ("3. Verify that the file holds only the header row.\n", "3. Verify that the file holds only the header row.\n\n**Expected Result:** one row.\n", "expected-result"),
            ("3. Verify that the file holds only the header row.\n", "3. Verify that the file holds only the header row.\n\nLet me know if you need more cases.\n", "not a numbered step"),
            ("2. Select `Export` and choose CSV.\n3. Verify that the file holds only", "3. Select `Export` and choose CSV.\n4. Verify that the file holds only", "is step 3, expected step 2"),
            ("### 2. Export an empty week", "#### Notes\n\n### 2. Export an empty week", "heading other than"),
            ("1. Open the weekly report for a week without report lines.", "1. <Perform the first action or setup step in the application.>", "template placeholder"),
        )
        for old, new, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(old, PLAN)
                errors, _, _ = validate_manual_test_plan.validate(PLAN.replace(old, new))
                self.assertTrue(any(expected in error for error in errors), errors)
        self.assertEqual(validate_manual_test_plan.validate("\n\n")[0], ["the plan is empty"])
        self.assertIn("the plan has no '### 1. <title>' case", validate_manual_test_plan.validate("# Test Plan\n")[0])
        errors, _, _ = validate_manual_test_plan.validate("# Test Plan\n\n### 1. Empty case\n\n### 2. Other\n\n1. Verify that it works.\n")
        self.assertIn("case 1 on line 3 has no numbered step", errors)

    def test_judgments_are_warnings(self):
        errors, warnings, _ = validate_manual_test_plan.validate(PLAN.replace("3. Verify that the file holds only the header row.", "3. Close the file."))
        self.assertEqual(errors, [])
        self.assertEqual(warnings, ["the last step of case 2 does not seem to state the desired outcome"])
        french = "# Test Plan\n\n### 1. Exporter le rapport\n\n1. Ouvrir le rapport de la semaine et cliquer sur `Exporter` pour que le fichier soit créé.\n2. Vérifier que le fichier est complet avec les colonnes.\n"
        errors, warnings, _ = validate_manual_test_plan.validate(french)
        self.assertEqual(errors, [])
        self.assertTrue(any("English" in warning for warning in warnings), warnings)
        self.assertFalse(any("English" in warning for warning in validate_manual_test_plan.validate(french, language="French")[1]))

    def test_a_keyword_companion_of_the_plan_passes(self):
        self.assertEqual(validate_manual_test_plan.case_titles(PLAN), TITLES)
        self.assertEqual(validate_manual_test_plan.validate_keywords(KEYWORDS, TITLES), ([], []))
        self.assertEqual(validate_manual_test_plan.validate_keywords(KEYWORDS.replace("\n", "\r\n"), TITLES), ([], []))
        renamed = KEYWORDS.replace("# Test Plan Keywords", "# Export checks Keywords")
        self.assertEqual(validate_manual_test_plan.validate_keywords(renamed, TITLES, title="Export checks"), ([], []))
        self.assertEqual(validate_manual_test_plan.validate_keywords(KEYWORDS.replace("Export + CSV\n", "Save + Confirm\n"), TITLES)[0], [])

    def test_each_keyword_rule_is_an_error(self):
        cases = (
            ("# Test Plan Keywords\n", "# Test Plan\n", "must be the title"),
            ("# Test Plan Keywords\n", "Keywords for the plan.\n\n# Test Plan Keywords\n", "must be the title"),
            ("### 2. Export an empty week", "### 2. Export a full week", "differ from the plan's"),
            ("### 1. Export the weekly report\n", "", "differ from the plan's"),
            ("Weekly report (no lines)\n", "1. Open the weekly report.\n", "numbered step"),
            ("Weekly report (no lines)\n", "Weekly report (no lines)\nVerify header row only\n", "verification"),
            ("Weekly report (no lines)\n", "Weekly report (no lines)\n- Verified: header row\n", "verification"),
            ("### 2. Export an empty week", "#### Notes\n\n### 2. Export an empty week", "heading other than"),
            ("Weekly report (no lines)\n", "<Action keywords>\n", "template placeholder"),
        )
        for old, new, expected in cases:
            with self.subTest(expected=expected, new=new):
                self.assertIn(old, KEYWORDS)
                errors, _ = validate_manual_test_plan.validate_keywords(KEYWORDS.replace(old, new), TITLES)
                self.assertTrue(any(expected in error for error in errors), errors)
        self.assertEqual(validate_manual_test_plan.validate_keywords("\n", TITLES)[0], ["the keywords file is empty"])
        empty_case = KEYWORDS.replace("Weekly report (no lines)\nExport + CSV\n", "")
        self.assertIn("case 'Export an empty week' on line 9 has no keyword line", validate_manual_test_plan.validate_keywords(empty_case, TITLES)[0])

    def test_a_sentence_in_the_keywords_is_a_warning(self):
        errors, warnings = validate_manual_test_plan.validate_keywords(KEYWORDS.replace("Export + CSV\n", "Select Export and choose CSV.\n", 1), TITLES)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, ["line 7 reads as a sentence; keep only keywords"])

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "plan.md").write_text(PLAN, encoding="utf-8")
            (root / "bad.md").write_text(PLAN.replace("### 2.", "### 4."), encoding="utf-8")
            (root / "keywords.md").write_text(KEYWORDS, encoding="utf-8")
            (root / "bad-keywords.md").write_text(KEYWORDS.replace("Weekly report (no lines)", "Verify header row"), encoding="utf-8")

            def run(*arguments: str) -> tuple[int, dict]:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = validate_manual_test_plan.main(list(arguments))
                return code, json.loads(output.getvalue())

            code, result = run(str(root / "plan.md"))
            self.assertEqual((code, result["cases"], result["errors"]), (0, 2, []))
            self.assertEqual(run(str(root / "bad.md"))[0], 1)
            self.assertEqual(run(str(root / "missing.md"))[0], 2)
            self.assertNotIn("keywords", result)
            code, result = run(str(root / "plan.md"), "--keywords", str(root / "keywords.md"))
            self.assertEqual((code, result["errors"], result["keywords"]["errors"]), (0, [], []))
            code, result = run(str(root / "plan.md"), "--keywords", str(root / "bad-keywords.md"))
            self.assertEqual((code, result["errors"], len(result["keywords"]["errors"])), (1, [], 1))
            self.assertEqual(run(str(root / "plan.md"), "--keywords", str(root / "missing-keywords.md"))[0], 2)


if __name__ == "__main__":
    unittest.main()
