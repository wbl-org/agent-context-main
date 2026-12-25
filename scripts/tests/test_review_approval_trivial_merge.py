from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]

GATE_SCRIPTS = ("review_approval.py", "classify_changed_paths.py", "script_helpers.py")
NUMBERED = "".join(f"line {number}\n" for number in range(1, 21))


def load_gate():
    spec = importlib.util.spec_from_file_location("review_approval_under_test", ROOT / "scripts" / "review_approval.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TrivialMergeTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed_directory = tempfile.TemporaryDirectory(prefix="trivial-merge-seed-")
        cls.addClassCleanup(cls.seed_directory.cleanup)
        seed = Path(cls.seed_directory.name)
        fixture = cls()
        fixture.build_fixture(seed)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        base = Path(self.temporary.name)
        self.remote = base / "remote.git"
        self.clone = base / "clone"
        self.other = base / "other"
        seed = Path(self.seed_directory.name)
        shutil.copytree(seed / "remote.git", self.remote)
        shutil.copytree(seed / "clone", self.clone)
        self.git(self.clone, "remote", "set-url", "origin", str(self.remote))
        self.git(base, "clone", "-q", "-c", "core.autocrlf=false", "-b", "main", str(self.remote), str(self.other))
        self.configure(self.other)

    def tearDown(self):
        deadline = time.monotonic() + 120
        while True:
            try:
                self.temporary.cleanup()
                return
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)

    def environment(self) -> dict[str, str]:
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_") or key == "GIT_CONFIG_GLOBAL"}
        environment["PATH"] = os.path.dirname(sys.executable) + os.pathsep + environment.get("PATH", "")
        return environment

    def git(self, repository: Path, *arguments: str, check: bool = True) -> subprocess.CompletedProcess:
        completed = subprocess.run(
            ["git", "-C", str(repository), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=self.environment(),
            check=False,
        )
        if check and completed.returncode != 0:
            raise AssertionError(f"git {' '.join(arguments)} failed: {completed.stderr}")
        return completed

    def configure(self, repository: Path) -> None:
        for key, value in (("user.name", "WBLD4A"), ("user.email", "fixture@example.invalid"), ("core.autocrlf", "false")):
            self.git(repository, "config", key, value)

    def build_fixture(self, base: Path) -> None:
        self.remote = base / "remote.git"
        self.clone = base / "clone"
        self.git(base, "init", "--bare", str(self.remote))
        self.git(base, "init", str(self.clone))
        self.git(self.clone, "checkout", "-b", "main")
        self.configure(self.clone)
        (self.clone / "scripts").mkdir()
        (self.clone / "setup" / "git-hooks").mkdir(parents=True)
        for name in GATE_SCRIPTS:
            shutil.copy2(ROOT / "scripts" / name, self.clone / "scripts" / name)
        shutil.copy2(ROOT / "setup" / "git-hooks" / "pre-push", self.clone / "setup" / "git-hooks" / "pre-push")
        (self.clone / "shared.txt").write_text(NUMBERED, encoding="utf-8")
        self.git(self.clone, "add", "-A")
        self.git(self.clone, "commit", "-q", "-m", "chore: fixture")
        self.git(self.clone, "remote", "add", "origin", str(self.remote))
        self.git(self.clone, "push", "-q", "-u", "origin", "main")
        self.git(self.clone, "config", "core.hooksPath", "setup/git-hooks")

    def commit(self, repository: Path, relative: str, content: str, message: str) -> str:
        path = repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        self.git(repository, "add", "-A")
        self.git(repository, "commit", "-q", "-m", message)
        return self.head(repository)

    def head(self, repository: Path) -> str:
        return self.git(repository, "rev-parse", "HEAD").stdout.strip()

    def edit_line(self, repository: Path, number: int, text: str, message: str) -> str:
        lines = (repository / "shared.txt").read_text(encoding="utf-8").splitlines(keepends=True)
        lines[number - 1] = f"{text}\n"
        return self.commit(repository, "shared.txt", "".join(lines), message)

    def approve(self, commit: str) -> None:
        verdict = Path(self.temporary.name) / "verdict.txt"
        verdict.write_text("VERDICT: APPROVE\n", encoding="utf-8")
        completed = subprocess.run(
            [sys.executable, str(self.clone / "scripts" / "review_approval.py"), "approve", commit, "--verdict-file", str(verdict), "--reviewer", "fixture"],
            capture_output=True,
            text=True,
            cwd=self.clone,
            env=self.environment(),
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def publish_from_other(self, relative: str, content: str, message: str) -> str:
        self.git(self.other, "pull", "-q", "--no-rebase", "origin", "main")
        sha = self.commit(self.other, relative, content, message)
        self.git(self.other, "push", "-q", "origin", "main")
        return sha

    def merge_remote(self) -> subprocess.CompletedProcess:
        self.git(self.clone, "fetch", "-q", "origin")
        return self.git(self.clone, "merge", "-q", "--no-edit", "origin/main", check=False)

    def push(self) -> subprocess.CompletedProcess:
        return self.git(self.clone, "push", "origin", "main", check=False)

    def record(self, commit: str) -> dict | None:
        path = self.clone / ".git" / "agent-context-approvals" / f"{commit}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


class TrivialMergeTests(TrivialMergeTestCase):
    def test_merge_of_an_approved_change_with_unrelated_remote_work_needs_no_new_review(self):
        own = self.commit(self.clone, "own.txt", "own\n", "feat: own change")
        self.approve(own)
        remote = self.publish_from_other("remote.txt", "remote\n", "feat: remote change")
        self.assertEqual(self.merge_remote().returncode, 0)
        merge = self.head(self.clone)
        pushed = self.push()
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        record = self.record(merge)
        self.assertEqual(record["kind"], "trivial-merge")
        self.assertEqual(record["evidence"]["firstParent"], own)
        self.assertEqual(record["evidence"]["secondParent"], remote)
        self.assertEqual(record["tree"], self.git(self.clone, "rev-parse", "HEAD^{tree}").stdout.strip())

    def test_disjoint_edits_of_one_file_are_still_trivial(self):
        own = self.edit_line(self.clone, 2, "own edit", "feat: own edit")
        self.approve(own)
        self.git(self.other, "pull", "-q", "--no-rebase", "origin", "main")
        self.edit_line(self.other, 18, "remote edit", "feat: remote edit")
        self.git(self.other, "push", "-q", "origin", "main")
        self.assertEqual(self.merge_remote().returncode, 0)
        pushed = self.push()
        self.assertEqual(pushed.returncode, 0, pushed.stderr)

    def test_merging_twice_after_two_lost_races_needs_no_new_review(self):
        own = self.commit(self.clone, "own.txt", "own\n", "feat: own change")
        self.approve(own)
        self.publish_from_other("first.txt", "first\n", "feat: first remote change")
        self.assertEqual(self.merge_remote().returncode, 0)
        first_merge = self.head(self.clone)
        self.publish_from_other("second.txt", "second\n", "feat: second remote change")
        self.assertEqual(self.merge_remote().returncode, 0)
        pushed = self.push()
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        self.assertEqual(self.record(first_merge)["kind"], "trivial-merge")
        self.assertEqual(self.record(self.head(self.clone))["evidence"]["firstParent"], first_merge)

    def test_an_edit_next_to_the_approved_lines_needs_a_review(self):
        own = self.edit_line(self.clone, 5, "own edit", "feat: own edit")
        self.approve(own)
        self.git(self.other, "pull", "-q", "--no-rebase", "origin", "main")
        self.edit_line(self.other, 7, "remote edit", "feat: remote edit")
        self.git(self.other, "push", "-q", "origin", "main")
        self.assertEqual(self.merge_remote().returncode, 0)
        merge = self.head(self.clone)
        refused = self.push()
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn(merge[:12], refused.stderr)
        self.assertIsNone(self.record(merge))

    def test_a_resolved_conflict_needs_a_review(self):
        own = self.edit_line(self.clone, 10, "own edit", "feat: own edit")
        self.approve(own)
        self.git(self.other, "pull", "-q", "--no-rebase", "origin", "main")
        self.edit_line(self.other, 10, "remote edit", "feat: remote edit")
        self.git(self.other, "push", "-q", "origin", "main")
        self.assertNotEqual(self.merge_remote().returncode, 0)
        self.commit(self.clone, "shared.txt", NUMBERED.replace("line 10\n", "resolved\n"), "fix: merge origin/main")
        refused = self.push()
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn(self.head(self.clone)[:12], refused.stderr)

    def test_a_change_added_inside_the_merge_needs_a_review(self):
        own = self.commit(self.clone, "own.txt", "own\n", "feat: own change")
        self.approve(own)
        self.publish_from_other("remote.txt", "remote\n", "feat: remote change")
        self.git(self.clone, "fetch", "-q", "origin")
        self.git(self.clone, "merge", "-q", "--no-commit", "origin/main")
        (self.clone / "extra.txt").write_text("unreviewed\n", encoding="utf-8")
        self.git(self.clone, "add", "-A")
        self.git(self.clone, "commit", "-q", "--no-edit")
        refused = self.push()
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn(self.head(self.clone)[:12], refused.stderr)

    def test_a_merge_of_an_unapproved_change_needs_reviews(self):
        own = self.commit(self.clone, "own.txt", "own\n", "feat: own change")
        self.publish_from_other("remote.txt", "remote\n", "feat: remote change")
        self.assertEqual(self.merge_remote().returncode, 0)
        refused = self.push()
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn(own[:12], refused.stderr)
        self.assertIn(self.head(self.clone)[:12], refused.stderr)

    def test_status_reports_a_trivial_merge_without_recording_it(self):
        own = self.commit(self.clone, "own.txt", "own\n", "feat: own change")
        self.approve(own)
        self.publish_from_other("remote.txt", "remote\n", "feat: remote change")
        self.merge_remote()
        merge = self.head(self.clone)
        completed = subprocess.run(
            [sys.executable, str(self.clone / "scripts" / "review_approval.py"), "status", merge],
            capture_output=True,
            text=True,
            cwd=self.clone,
            env=self.environment(),
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["approval"]["kind"], "trivial-merge")
        self.assertIsNone(self.record(merge))


if __name__ == "__main__":
    unittest.main()
