from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "validate_development_records.py"
RUN_ID = "20260929T194328Z-phase3-scripts"
LEGACY_RUN_ID = "20260901T100000Z-legacy"


def git(repository: Path, *arguments: str) -> None:
    subprocess.run(["git", "-C", str(repository), *arguments], capture_output=True, text=True, check=True)


def record(**changes: object) -> dict:
    data = {
        "schemaVersion": 3,
        "runId": RUN_ID,
        "startedAt": "2026-09-29T19:43:28Z",
        "completedAt": "2026-09-29T20:10:00Z",
        "workflow": "implementation-planner",
        "mode": "mutation",
        "runtimeProfile": "claude-local",
        "planPath": f"plans/{RUN_ID}/implementation-plan.md",
        "repositoryStatus": "repository-complete",
        "target": {"repository": "owner/repo", "pullRequest": 12, "jiraKey": None, "branch": "feature/x", "baseBranch": None, "aliases": []},
        "sourceSnapshot": {"processedHead": "c" * 40, "instructionFingerprint": "sha256:" + "d" * 64},
        "filesInspected": [],
        "filesModified": [],
        "commitsCreated": [],
        "validation": [],
        "publication": None,
        "result": "completed",
        "remainingItems": [],
        "limitations": [],
    }
    data.update(changes)
    return data


class TreeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        git(self.root, "init", "--quiet")
        (self.root / ".agents").mkdir()
        shutil.copy(ROOT / ".agents" / "instruction-index.json", self.root / ".agents")
        self.development = self.root / "logs" / "Development"
        self.write("README.md", "# Development records\n")
        self.write(f"owner__repo/pr-12/plans/{RUN_ID}/implementation-plan.md", "# Plan\n")
        self.write(f"owner__repo/pr-12/plans/{RUN_ID}/delivery-plan.md", "# Delivery plan\n")
        self.write(f"owner__repo/pr-12/runs/{RUN_ID}.json", json.dumps(record()))
        self.write("owner__repo/pr-12/validation.json", "{}")
        self.write(
            "owner__repo/branches/feature%2Fx/runs/renamed.json",
            json.dumps({"schemaVersion": 1, "runId": LEGACY_RUN_ID, "result": "completed"}),
        )
        self.write("owner__repo/tasks/PROJ-4/implementation-plan.md", "# Legacy plan\n")

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, relative: str, text: str) -> Path:
        path = self.development / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def check(self, *arguments: str) -> tuple[int, dict]:
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--repository-root", str(self.root), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={name: value for name, value in os.environ.items() if name != "AGENT_CONTEXT_LOGS"},
            check=False,
        )
        self.assertIn(completed.returncode, (0, 1), completed.stderr)
        return completed.returncode, json.loads(completed.stdout)

    def messages(self, entries: list[dict]) -> list[tuple[str, str]]:
        return [(entry["path"].removeprefix("logs/Development/"), entry["message"]) for entry in entries]

    def test_valid_tree_reports_legacy_shapes_as_warnings(self):
        code, report = self.check()
        self.assertEqual(code, 0, report["errors"])
        self.assertEqual(report["counts"], {"repositories": 1, "targets": 3, "plans": 1, "runs": 2})
        self.assertEqual(
            self.messages(report["warnings"]),
            [
                ("owner__repo/branches/feature%2Fx/runs/renamed.json", f"the file name differs from the runId '{LEGACY_RUN_ID}'"),
                ("owner__repo/tasks/PROJ-4/implementation-plan.md", "legacy target-level plan"),
            ],
        )

    def test_strict_record_failures_are_warnings(self):
        self.write(f"owner__repo/pr-12/runs/{RUN_ID}.json", json.dumps(record(mode="bug-fix")))
        code, report = self.check()
        self.assertEqual(code, 0)
        self.assertTrue(any(message.startswith("mode must be one of") for _, message in self.messages(report["warnings"])))

    def test_layout_errors(self):
        self.write("notes.txt", "x")
        self.write("owner-repo/pr-1/validation.json", "{}")
        self.write("owner__repo/issues/1/validation.json", "{}")
        self.write("owner__repo/tasks/proj-5/validation.json", "{}")
        self.write("owner__repo/branches/other%2fx/validation.json", "{}")
        self.write("owner__repo/pr-12/plans/a..b/implementation-plan.md", "# Plan\n")
        self.write("owner__repo/pr-12/runs/notes.txt", "x")
        self.write("owner__repo/pr-12/scratch/file.md", "x")
        code, report = self.check()
        self.assertEqual(code, 1)
        self.assertEqual(
            sorted(self.messages(report["errors"])),
            sorted(
                [
                    ("notes.txt", "unexpected file"),
                    ("owner-repo", "not an <owner>__<repository> directory"),
                    ("owner__repo/issues", "not a pr-<number>, tasks, or branches directory"),
                    ("owner__repo/tasks/proj-5", "not a Jira key directory"),
                    ("owner__repo/branches/other%2fx", "not a canonical branch encoding"),
                    ("owner__repo/pr-12/plans/a..b", "the plan directory is not a valid run ID"),
                    ("owner__repo/pr-12/runs/notes.txt", "runs/ holds only <run-id>.json files"),
                    ("owner__repo/pr-12/scratch", "unexpected entry in a target directory"),
                ]
            ),
        )

    def test_projection_failures_are_errors(self):
        self.write("owner__repo/pr-13/runs/20260929T100000Z-broken.json", "{")
        self.write("owner__repo/pr-14/runs/20260929T100000Z-no-status.json", json.dumps(record(runId="20260929T100000Z-no-status", repositoryStatus=None)))
        self.write("owner__repo/pr-15/runs/20260929T100000Z-list.json", "[]")
        code, report = self.check()
        self.assertEqual(code, 1)
        self.assertEqual(
            [path for path, _ in self.messages(report["errors"])],
            ["owner__repo/pr-13/runs", "owner__repo/pr-14/runs", "owner__repo/pr-15/runs"],
        )
        self.assertTrue(all("the state projector rejects these records" in entry["message"] for entry in report["errors"]))

    def test_tracked_state_projection_is_an_error(self):
        self.write("owner__repo/pr-12/state.json", "{}")
        code, _ = self.check()
        self.assertEqual(code, 0)
        git(self.root, "add", "logs/Development/owner__repo/pr-12/state.json")
        code, report = self.check()
        self.assertEqual(code, 1)
        self.assertEqual(
            self.messages(report["errors"]),
            [("owner__repo/pr-12/state.json", "tracked state.json; the projection is derived")],
        )

    def test_logs_root_reads_a_separate_snapshot(self):
        snapshot = self.root / "snapshot"
        snapshot.mkdir()
        shutil.move(str(self.root / "logs"), str(snapshot / "logs"))
        code, report = self.check("--logs-root", str(snapshot))
        self.assertEqual(code, 0, report["errors"])
        self.assertEqual(report["counts"], {"repositories": 1, "targets": 3, "plans": 1, "runs": 2})

    def test_logs_root_outside_git_skips_the_tracked_state_check(self):
        with tempfile.TemporaryDirectory() as outside:
            shutil.copytree(self.root / "logs", Path(outside) / "logs")
            code, report = self.check("--logs-root", outside)
        self.assertEqual(code, 0, report["errors"])

    def test_generated_repository_index_is_allowed(self):
        self.write("owner__repo/INDEX.md", "# owner/repo\n")
        self.write("owner__repo/NOTES.md", "notes\n")
        code, report = self.check()
        self.assertEqual(code, 1)
        self.assertEqual(
            [entry for entry in self.messages(report["errors"]) if entry[1] == "unexpected file"],
            [("owner__repo/NOTES.md", "unexpected file")],
        )

    def test_a_file_the_publisher_keeps_in_a_target_is_a_warning(self):
        self.write("owner__repo/branches/review-practices/review-analysis-2026-11-12.md", "# Analysis\n")
        code, report = self.check()
        self.assertEqual(code, 0, report["errors"])
        self.assertIn(
            ("owner__repo/branches/review-practices/review-analysis-2026-11-12.md", "unexpected file in a target directory"),
            self.messages(report["warnings"]),
        )

    def test_missing_tree_exits_two(self):
        shutil.rmtree(self.development)
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--repository-root", str(self.root)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 2)

    def test_no_warnings_keeps_the_count(self):
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--repository-root", str(self.root), "--no-warnings"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        report = json.loads(completed.stdout)
        self.assertEqual((report["warningCount"], "warnings" in report), (2, False))


if __name__ == "__main__":
    unittest.main()
