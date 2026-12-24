from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
ENTRY = "common-problems/tool-cache-survives-upgrade.md"
README = "common-problems/README.md"
ENTRY_TEXT = """# {title}

- Last verified: 2026-09-20
- Context: a generic build tool
- Occurrences: 1
- Last occurred: 2026-09-20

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


def run_git(repository: Path, *arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    # GIT_CONFIG_GLOBAL stays: it is the runner's configuration that never signs (#861).
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_") or key == "GIT_CONFIG_GLOBAL"}
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PATH"] = os.path.dirname(sys.executable) + os.pathsep + environment.get("PATH", "")
    completed = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=environment,
        check=False,
    )
    if check and completed.returncode != 0:
        raise AssertionError(f"git {' '.join(arguments)} failed: {completed.stderr}")
    return completed


class RefreshKnowledgeIndexHookTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.clone = Path(temporary.name) / "clone"
        run_git(Path(temporary.name), "init", "-q", "-b", "main", str(self.clone))
        for key, value in (("user.name", "WBLD4A"), ("user.email", "fixture@example.invalid"), ("core.autocrlf", "false")):
            run_git(self.clone, "config", key, value)
        for relative in (
            "lint_knowledge_base.py",
            "project_development_state.py",
            "repository_identity.py",
            "script_helpers.py",
            "validate_commit_message.py",
            "refresh_knowledge_index.py",
        ):
            self.copy(f"scripts/{relative}")
        for hook in ("pre-commit", "post-commit"):
            self.copy(f"setup/git-hooks/{hook}")
        self.write("common-problems/README.md", "# Common technical problems\n\nIntro.\n")
        self.write("code-quality/README.md", "# Code quality review knowledge\n\nIntro.\n")
        self.write(ENTRY, ENTRY_TEXT.format(title="Tool cache survives an upgrade"))
        subprocess.run(
            [sys.executable, str(self.clone / "scripts" / "lint_knowledge_base.py"), "--repository-root", str(self.clone), "--write-index"],
            capture_output=True,
            check=False,
        )
        run_git(self.clone, "add", "-A")
        run_git(self.clone, "commit", "-q", "-m", "chore: fixture")
        run_git(self.clone, "config", "core.hooksPath", "setup/git-hooks")

    def copy(self, relative: str) -> None:
        destination = self.clone / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, destination)

    def write(self, relative: str, text: str) -> None:
        path = self.clone / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def read(self, relative: str) -> str:
        return (self.clone / relative).read_bytes().decode("utf-8")

    def committed(self, relative: str) -> str:
        return run_git(self.clone, "show", f"HEAD:{relative}").stdout

    def status(self) -> str:
        return run_git(self.clone, "status", "--porcelain").stdout

    def test_a_staged_entry_commits_the_regenerated_index(self):
        self.write("common-problems/new-problem.md", ENTRY_TEXT.format(title="Brand new problem"))
        run_git(self.clone, "add", "-A")
        run_git(self.clone, "commit", "-q", "-m", "docs: add a problem")
        self.assertIn("[Brand new problem](new-problem.md)", self.committed(README))
        self.assertEqual(self.read(README), self.committed(README))
        self.assertEqual(self.status(), "")

    def test_a_pathspec_commit_includes_the_index_and_leaves_a_clean_status(self):
        self.write(ENTRY, ENTRY_TEXT.format(title="Renamed cache problem"))
        run_git(self.clone, "commit", "-q", "-m", "docs: rename a problem", "--", ENTRY)
        self.assertIn("[Renamed cache problem](tool-cache-survives-upgrade.md)", self.committed(README))
        self.assertEqual(run_git(self.clone, "show", "--name-only", "--format=", "HEAD").stdout.split(), [README, ENTRY])
        self.assertEqual(self.status(), "")

    def test_a_commit_outside_the_knowledge_bases_changes_no_index(self):
        before = self.committed(README)
        self.write("notes.md", "notes\n")
        run_git(self.clone, "add", "-A")
        run_git(self.clone, "commit", "-q", "-m", "docs: add notes")
        self.assertEqual(run_git(self.clone, "show", "--name-only", "--format=", "HEAD").stdout.split(), ["notes.md"])
        self.assertEqual(self.committed(README), before)
        self.assertEqual(self.status(), "")

    def test_unstaged_readme_edits_stay_unstaged(self):
        self.write(README, self.read(README).replace("Intro.", "Intro, edited."))
        self.write(ENTRY, ENTRY_TEXT.format(title="Renamed cache problem"))
        run_git(self.clone, "add", ENTRY)
        run_git(self.clone, "commit", "-q", "-m", "docs: rename a problem")
        self.assertIn("[Renamed cache problem]", self.committed(README))
        self.assertNotIn("Intro, edited.", self.committed(README))
        self.assertIn("Intro, edited.", self.read(README))
        self.assertIn("[Renamed cache problem]", self.read(README))
        self.assertEqual(self.status(), " M common-problems/README.md\n")

    def test_broken_index_markers_do_not_block_the_commit(self):
        self.write(README, "# Common technical problems\n\n<!-- knowledge-base-index:end -->\n")
        self.write(ENTRY, ENTRY_TEXT.format(title="Renamed cache problem"))
        run_git(self.clone, "add", "-A")
        run_git(self.clone, "commit", "-q", "-m", "docs: rename a problem")
        self.assertEqual(self.committed(README), "# Common technical problems\n\n<!-- knowledge-base-index:end -->\n")
        self.assertEqual(self.status(), "")


if __name__ == "__main__":
    unittest.main()
