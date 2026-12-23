from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import invalidate_development_state
from scripts.tests.support import git

FINGERPRINT = "sha256:" + "1" * 64
PLAN = """# Implementation plan

## Affected areas

| File or symbol | Lines | Anchors |
|---|---|---|
| `src/orders.py` | 1 | `orders` |
| `src/api/` | new file | |
| `docs/guide.md`, `README.md` | 1 | `guide` |
"""


def commit(repository: Path, message: str, files: dict[str, str]) -> str:
    for relative, text in files.items():
        path = repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "-m", message)
    return git(repository, "rev-parse", "HEAD")


def run(*arguments: str) -> tuple[int, dict | None, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = invalidate_development_state.main(list(arguments))
        except SystemExit as exit:
            code = exit.code
    output = stdout.getvalue()
    return code, json.loads(output) if output else None, stderr.getvalue()


def statuses(result: dict) -> dict[str, str]:
    return {entry["category"]: entry["status"] for entry in result["categories"]}


class InvalidationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        folder = Path(self.temporary.name)
        self.root = folder / "work"
        self.root.mkdir()
        git(self.root, "init", "--quiet", "-b", "main")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
            git(self.root, "config", key, value)
        self.base = commit(self.root, "chore: base", {"README.md": "readme\n", "src/orders.py": "orders\n"})
        self.head = commit(self.root, "feat: guide", {"docs/guide.md": "guide\n"})
        self.plan = folder / "implementation-plan.md"
        self.plan.write_text(PLAN, encoding="utf-8")
        self.record = folder / "run.json"
        self.write_record()

    def tearDown(self):
        self.temporary.cleanup()

    def write_record(self, **snapshot: object) -> None:
        values = {
            "previousHead": self.base,
            "processedHead": self.head,
            "baseSha": self.base,
            "jiraUpdatedAt": "2026-09-29T10:00:00Z",
            "reviewIdentity": "review 7 on head",
            "ciIdentity": "Check run 5: success",
            "instructionFingerprint": FINGERPRINT,
            **snapshot,
        }
        self.record.write_text(json.dumps({"runId": "r", "sourceSnapshot": values}), encoding="utf-8")

    def check(self, *arguments: str) -> tuple[int, dict | None, str]:
        return run("--run", str(self.record), "--repository", str(self.root), *arguments)

    def test_unchanged_identities_are_current(self):
        code, result, _ = self.check(
            "--head", "main",
            "--base", self.base,
            "--jira-updated-at", "2026-09-29T12:00:00+02:00",
            "--review-identity", "review 7 on head",
            "--ci-identity", "Check run 5: success",
            "--fingerprint", FINGERPRINT,
            "--plan", str(self.plan),
        )
        self.assertEqual(code, 0)
        self.assertEqual(result["invalidated"], [])
        self.assertEqual(result["unchecked"], [])
        self.assertEqual(set(statuses(result).values()), {"current"})
        self.assertEqual(result["changedPaths"], [])
        self.assertEqual(result["reopenedPlanRows"], [])
        base = next(entry for entry in result["categories"] if entry["category"] == "base")
        self.assertTrue(base["headContainsBase"])

    def test_new_head_reopens_touched_rows_and_dependencies(self):
        new_head = commit(self.root, "feat: api", {"src/api/routes.py": "routes\n", "src/orders.py": "orders 2\n", "web/package.json": "{}\n"})
        code, result, _ = self.check("--head", "HEAD", "--plan", str(self.plan))
        self.assertEqual(code, 1)
        self.assertEqual(result["invalidated"], ["head", "dependency", "validation"])
        self.assertEqual(result["unchecked"], ["base", "jira", "review", "ci", "documentation"])
        head = result["categories"][0]
        self.assertEqual((head["current"], head["relation"], head["commits"]), (new_head, "advanced", 1))
        self.assertIn("inspect the changed range", head["action"])
        self.assertEqual(result["changedPaths"], ["src/api/routes.py", "src/orders.py", "web/package.json"])
        dependency = next(entry for entry in result["categories"] if entry["category"] == "dependency")
        self.assertEqual(dependency["changedFiles"], ["web/package.json"])
        self.assertEqual(
            result["reopenedPlanRows"],
            [
                {"files": ["src/orders.py"], "changedPaths": ["src/orders.py"]},
                {"files": ["src/api/"], "changedPaths": ["src/api/routes.py"]},
            ],
        )

    def test_changed_identities_are_invalidated(self):
        code, result, _ = self.check(
            "--head", self.head,
            "--base", self.head,
            "--jira-updated-at", "2026-09-29T10:05:00Z",
            "--review-identity", "review 8 on head",
            "--ci-identity", "Check run 6: success",
            "--fingerprint", "sha256:" + "2" * 64,
        )
        self.assertEqual(code, 1)
        self.assertEqual(result["invalidated"], ["base", "jira", "review", "ci", "documentation"])
        for entry in result["categories"]:
            self.assertEqual("action" in entry, entry["status"] == "invalidated")

    def test_validation_head_and_absent_identities(self):
        self.write_record(jiraUpdatedAt=None, baseSha=None)
        new_head = commit(self.root, "fix: orders", {"src/orders.py": "orders 3\n"})
        _, result, _ = self.check("--head", new_head, "--validation-head", new_head)
        self.assertEqual(statuses(result)["validation"], "current")
        self.assertEqual(statuses(result)["jira"], "not-applicable")
        self.assertEqual(statuses(result)["base"], "not-applicable")
        _, result, _ = self.check("--head", new_head, "--validation-head", self.head)
        self.assertEqual(statuses(result)["validation"], "invalidated")
        _, result, _ = self.check("--jira-updated-at", "2026-09-29T10:00:00Z")
        self.assertEqual(statuses(result)["jira"], "invalidated")
        self.assertEqual(statuses(result)["head"], "unchecked")
        self.assertEqual(statuses(result)["validation"], "unchecked")

    def test_unknown_previous_head_reopens_every_row(self):
        missing = "f" * 40
        self.write_record(processedHead=missing)
        code, result, _ = self.check("--head", "HEAD", "--plan", str(self.plan))
        self.assertEqual(code, 1)
        self.assertIn("not available locally", result["categories"][0]["note"])
        self.assertIsNone(result["changedPaths"])
        self.assertEqual(statuses(result)["dependency"], "unchecked")
        self.assertEqual([row["files"] for row in result["reopenedPlanRows"]], [["src/orders.py"], ["src/api/"], ["docs/guide.md", "README.md"]])
        _, result, _ = self.check("--plan", str(self.plan))
        self.assertIsNone(result["reopenedPlanRows"])

    def test_a_run_with_no_current_identity_is_incomplete(self):
        code, result, stderr = self.check()
        self.assertEqual(code, 2)
        self.assertFalse(result["complete"])
        self.assertNotIn("current", statuses(result).values())
        self.assertIn("no category was checked", stderr)
        code, result, _ = self.check("--head", "main")
        self.assertEqual(code, 0)
        self.assertTrue(result["complete"])

    def test_a_record_without_a_head(self):
        self.write_record(processedHead=None)
        code, result, _ = self.check("--plan", str(self.plan))
        self.assertEqual(code, 2)
        for category in ("head", "dependency", "validation"):
            self.assertEqual(statuses(result)[category], "not-applicable")
        self.assertIsNone(result["reopenedPlanRows"])
        code, result, _ = self.check("--head", "HEAD", "--plan", str(self.plan))
        self.assertEqual(code, 1)
        self.assertEqual(statuses(result)["dependency"], "unchecked")
        self.assertEqual(len(result["reopenedPlanRows"]), 3)

    def test_without_a_repository_heads_must_be_full_shas(self):
        code, result, _ = run("--run", str(self.record), "--head", self.head)
        self.assertEqual(code, 0)
        self.assertEqual(statuses(result)["head"], "current")
        code, result, stderr = run("--run", str(self.record), "--head", "main")
        self.assertEqual((code, result), (2, None))
        self.assertIn("full lowercase commit SHA", stderr)

    def test_a_byte_order_mark_is_accepted(self):
        self.record.write_text(self.record.read_text(encoding="utf-8"), encoding="utf-8-sig")
        self.plan.write_text("## Affected areas\n\n| File | Lines |\n|---|---|\n| `docs/guide.md` | 1 |\n", encoding="utf-8-sig")
        code, result, stderr = self.check("--head", self.base, "--plan", str(self.plan))
        self.assertEqual(code, 1, stderr)
        self.assertEqual(result["reopenedPlanRows"], [{"files": ["docs/guide.md"], "changedPaths": ["docs/guide.md"]}])

    def test_unusable_inputs_exit_2(self):
        broken = Path(self.temporary.name) / "broken.json"
        broken.write_text(json.dumps({"runId": "r"}), encoding="utf-8")
        cases = (
            ("--run", str(broken)),
            ("--run", str(Path(self.temporary.name) / "missing.json")),
            ("--run", str(self.record), "--plan", str(self.record)),
            ("--run", str(self.record), "--repository", str(self.root), "--head", "no-such-ref"),
        )
        for arguments in cases:
            with self.subTest(arguments=arguments[-1]):
                code, result, stderr = run(*arguments)
                self.assertEqual((code, result), (2, None))
                self.assertTrue(stderr.strip())


if __name__ == "__main__":
    unittest.main()
