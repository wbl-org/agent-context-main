from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import compact_receipt
import dev_run
import validate_plan

RUN_ID = "20261222T120000Z-fix-wording"


def receipt(*paths: str, repository: str = "wbl-org/agent-context", logs: str = "no related log") -> str:
    rows = "\n".join(f"| `{path}` | reword |" for path in paths)
    return f"""# Compact receipt: fix wording

## Plan identity
- Run ID: `{RUN_ID}`
- Repository: `{repository}`
- Target: `main`
- Created at: `2026-12-22T12:00:00Z`
- Status: `ready`

## Change
- Objective: correct a stale sentence
- Decisions: the source states the current behavior
- Related logs: {logs}

## Affected areas
| Exact file | Planned change |
|---|---|
{rows}

## Validation
- light independent review
"""


def git(root: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
         "-c", "core.autocrlf=false", *arguments],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return completed.stdout.strip()


class ReceiptTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def plan(self, text: str) -> Path:
        path = self.directory / "target" / "plans" / RUN_ID / "implementation-plan.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def errors(self, text: str) -> list[str]:
        return validate_plan.validate(self.plan(text))["errors"]


class ReceiptRuleTests(ReceiptTestCase):
    def test_low_risk_paths_are_valid(self):
        self.assertEqual(self.errors(receipt("docs/audits/simplification-decisions.md", "docs/image.png")), [])
        self.assertEqual(self.errors(receipt("docs/automation-inventory.md", repository="WBLD4A/agent-context")), [])

    def test_a_path_that_needs_the_full_review_escalates(self):
        for path in ("scripts/dev_run.py", "docs/permission-profiles.md", ".github/workflows/x.yml", ".agents/preferences.md",
                     "templates/development/compact-receipt.md"):
            with self.subTest(path=path):
                errors = self.errors(receipt("docs/automation-inventory.md", path))
                self.assertEqual(len(errors), 1)
                self.assertIn(f"{path} needs the full review; escalate to the full lifecycle", errors[0])

    def test_only_exact_repository_paths_count(self):
        for path in ("docs/*.md", "docs/../scripts/x.md", "docs/", "../x.md", "C:/x.md", "docs\\x.md"):
            with self.subTest(path=path):
                self.assertEqual(self.errors(receipt(path)), [f"the receipt path {path} is not one exact repository-relative file"])

    def test_another_repository_needs_the_full_plan(self):
        errors = self.errors(receipt("docs/a.md", repository="owner/repo"))
        self.assertEqual(len(errors), 1)
        self.assertIn("covers only wbl-org/agent-context", errors[0])

    def test_missing_content_is_reported(self):
        self.assertIn("## Affected areas has no data row", self.errors(receipt()))
        self.assertIn("## Change lacks Related logs", self.errors(receipt("docs/a.md", logs="")))
        self.assertIn(
            "affected-areas row 1 must hold one backticked path and its planned change",
            self.errors(receipt("docs/a.md").replace("`docs/a.md`", "`docs/a.md`, `docs/b.md`")),
        )

    def test_the_unfilled_template_is_refused(self):
        text = (ROOT / "templates/development/compact-receipt.md").read_text(encoding="utf-8")
        errors = self.errors(text)
        self.assertTrue(compact_receipt.is_compact(text))
        for heading in ("Change", "Affected areas", "Validation"):
            self.assertTrue(any(error.startswith(f"## {heading} still holds the template text") for error in errors), heading)

    def test_a_full_plan_is_not_a_receipt(self):
        full = "# Implementation plan: x\n\n# Compact receipt: y\n"
        self.assertFalse(compact_receipt.is_compact(full))
        self.assertEqual(compact_receipt.change_errors(full, ["scripts/dev_run.py"]), [])


class ReceiptChangeTests(ReceiptTestCase):
    def setUp(self):
        super().setUp()
        self.repository = self.directory / "repository"
        self.repository.mkdir()
        git(self.repository, "init", "--quiet", "-b", "main")
        self.base = self.commit("docs/a.md", "docs/b.md", "scripts/x.py", text="base\n")
        git(self.repository, "switch", "--quiet", "-c", "work")

    def commit(self, *paths: str, text: str = "changed\n") -> str:
        for path in paths:
            self.write(path, text)
        git(self.repository, "add", "--all")
        git(self.repository, "commit", "--quiet", "-m", "docs: change")
        return git(self.repository, "rev-parse", "HEAD")

    def write(self, path: str, text: str = "changed\n") -> None:
        file = self.repository / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def check(self, *paths: str) -> tuple[int, dict]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = compact_receipt.main(
                ["check", str(self.plan(receipt(*paths))), "--base", "main", "--repository", str(self.repository)]
            )
        return status, json.loads(output.getvalue())

    def record(self, commits: list[object], files: list[str]) -> dict:
        return {"planPath": f"plans/{RUN_ID}/implementation-plan.md", "commitsCreated": commits, "filesModified": files}

    def test_the_check_covers_committed_and_uncommitted_changes(self):
        self.commit("docs/a.md")
        self.assertEqual(self.check("docs/a.md")[0], 0)
        self.write("docs/b.md")
        status, report = self.check("docs/a.md")
        self.assertEqual((status, report["changed"]), (1, ["docs/a.md", "docs/b.md"]))
        self.assertEqual(report["errors"], ["compact receipt: docs/b.md changed but is not listed; add it to the receipt"])
        self.write("scripts/new.py")
        errors = self.check("docs/a.md", "docs/b.md")[1]["errors"]
        self.assertEqual(len(errors), 1)
        self.assertIn("scripts/new.py needs the full review; escalate", errors[0])

    def test_an_unknown_base_is_unreadable(self):
        with contextlib.redirect_stderr(io.StringIO()):
            status = compact_receipt.main(
                ["check", str(self.plan(receipt("docs/a.md"))), "--base", "missing", "--repository", str(self.repository)]
            )
        self.assertEqual(status, 2)

    def test_a_record_is_checked_against_its_real_commits(self):
        plan = self.plan(receipt("docs/a.md"))
        light, full = self.commit("docs/a.md"), self.commit("scripts/x.py")
        self.assertEqual(compact_receipt.record_errors(self.record([light], ["docs/a.md"]), plan, self.repository), [])
        errors = compact_receipt.record_errors(self.record([light, {"sha": full}], ["docs/a.md"]), plan, self.repository)
        self.assertEqual(len(errors), 1)
        self.assertIn("scripts/x.py needs the full review", errors[0])
        errors = compact_receipt.record_errors(self.record(["a" * 40], []), plan, self.repository)
        self.assertIn("cannot read the run's commits", errors[0])

    def test_a_merge_of_the_base_adds_no_change_to_the_run(self):
        self.commit("docs/a.md")
        git(self.repository, "switch", "--quiet", "main")
        self.commit("scripts/x.py")
        git(self.repository, "switch", "--quiet", "work")
        git(self.repository, "merge", "--quiet", "--no-edit", "main")
        merge = git(self.repository, "rev-parse", "HEAD")
        self.assertEqual(self.check("docs/a.md")[0], 0)
        self.assertEqual(compact_receipt.commit_changes(self.repository, [merge]), set())

    def test_publication_refuses_a_record_beyond_its_receipt(self):
        target = self.plan(receipt("docs/a.md")).parents[2]
        record = target / "runs" / f"{RUN_ID}.json"
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps(self.record([], ["docs/a.md", "setup/x.ps1"])), encoding="utf-8")
        results = [{"valid": True, "errors": []}]
        dev_run.check_gates([record], results)
        self.assertFalse(results[0]["valid"])
        self.assertIn("setup/x.ps1 needs the full review", results[0]["errors"][0])


if __name__ == "__main__":
    unittest.main()
