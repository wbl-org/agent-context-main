"""The push gate refuses a push that drops work already on the remote unless a review saw it (#797)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from scripts.tests.test_review_approval_reuse import load_gate
from scripts.tests.test_review_approval_trivial_merge import NUMBERED, TrivialMergeTestCase

sys.dont_write_bytecode = True

NOTES = "docs/notes.md"


class MainRevertTests(TrivialMergeTestCase):
    def gate(self, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(self.clone / "scripts" / "review_approval.py"), *arguments],
            capture_output=True,
            text=True,
            cwd=self.clone,
            env=self.environment(),
            check=False,
        )

    def approve_with(self, *arguments: str) -> subprocess.CompletedProcess:
        verdict = Path(self.temporary.name) / "verdict.txt"
        verdict.write_text("VERDICT: APPROVE\n", encoding="utf-8")
        return self.gate("approve", *arguments, "--verdict-file", str(verdict), "--reviewer", "fixture")

    def assert_pushed(self, *arguments: str) -> subprocess.CompletedProcess:
        pushed = self.git(self.clone, "push", "origin", *(arguments or ("main",)), check=False)
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        return pushed

    def refused(self) -> str:
        pushed = self.push()
        self.assertNotEqual(pushed.returncode, 0, pushed.stderr)
        return pushed.stderr

    def status(self, commit: str) -> dict:
        completed = self.gate("status", commit)
        self.assertIn(completed.returncode, (0, 3), completed.stderr)
        return json.loads(completed.stdout)

    def remote_main(self) -> str:
        return self.git(self.remote, "rev-parse", "main").stdout.strip()

    def ours_merge(self) -> str:
        self.git(self.clone, "fetch", "-q", "origin")
        self.git(self.clone, "merge", "-q", "-s", "ours", "--no-edit", "origin/main")
        return self.head(self.clone)

    def edit_notes(self, repository: Path, number: int, text: str, message: str) -> str:
        lines = (repository / NOTES).read_text(encoding="utf-8").splitlines(keepends=True)
        lines[number - 1] = f"{text}\n"
        return self.commit(repository, NOTES, "".join(lines), message)

    def conflicting_notes(self) -> None:
        """An approved edit of line 10 of the notes, a remote edit of the same line, and a merge stopped on it."""
        notes = self.commit(self.clone, NOTES, NUMBERED, "docs: notes")
        self.approve(notes)
        self.assert_pushed()
        self.git(self.other, "pull", "-q", "--no-rebase", "origin", "main")
        self.approve(self.edit_notes(self.clone, 10, "own edit", "docs: own edit"))
        self.edit_notes(self.other, 10, "remote edit", "docs: remote edit")
        self.git(self.other, "push", "-q", "origin", "main")
        self.assertNotEqual(self.merge_remote().returncode, 0)

    def test_an_ours_merge_that_drops_remote_work_needs_a_full_review(self):
        self.approve(self.commit(self.clone, "scripts/feature.py", "feature = 1\n", "feat: feature"))
        fix = self.publish_from_other("scripts/security_fix.py", "fixed = True\n", "fix: security")
        merge = self.ours_merge()
        self.assertEqual(self.status(merge)["tier"], "full")
        stderr = self.refused()
        self.assertIn(f"{merge[:12]} ", stderr)
        self.assertIn("tier full", stderr)
        self.assertIn(f"drops scripts/security_fix.py, changed by {fix[:12]}", stderr)
        self.assertIsNone(self.record(merge))
        self.assertEqual(self.remote_main(), fix)

    def test_an_ours_merge_of_documentation_still_needs_the_full_review(self):
        self.approve(self.commit(self.clone, "own.md", "own\n", "docs: own"))
        self.publish_from_other("remote.md", "remote\n", "docs: remote")
        merge = self.ours_merge()
        self.assertEqual(self.status(merge)["tier"], "full")
        self.assertNotEqual(self.approve_with(merge, "--review", "light").returncode, 0)

    def test_an_intended_revert_passes_after_a_full_review_that_sees_it(self):
        self.approve(self.commit(self.clone, "scripts/feature.py", "feature = 1\n", "feat: feature"))
        self.publish_from_other("scripts/security_fix.py", "fixed = True\n", "fix: security")
        merge = self.ours_merge()
        gate = load_gate()
        previous = os.getcwd()
        os.chdir(self.clone)
        try:
            bundle = Path(self.temporary.name) / "bundle.md"
            bundle.write_text("# bundle\n", encoding="utf-8")
            scope = gate.review_scope([merge], bundle, False)
        finally:
            os.chdir(previous)
        self.assertIn('drops "scripts/security_fix.py"', scope)
        self.assertEqual(self.approve_with("--range", "origin/main..HEAD").returncode, 0)
        pushed = self.assert_pushed()
        self.assertIn(f"{merge[:12]} tier full: full review of range", pushed.stderr)

    def test_an_approved_ours_merge_is_not_reused_for_one_that_drops_more(self):
        own = self.commit(self.clone, "scripts/feature.py", "feature = 1\n", "feat: feature")
        self.approve(own)
        self.publish_from_other("first.txt", "first\n", "feat: first remote change")
        self.approve(self.ours_merge())
        self.git(self.clone, "reset", "-q", "--hard", own)
        second = self.publish_from_other("second.txt", "second\n", "feat: second remote change")
        merge = self.ours_merge()
        self.assertIn(f"drops second.txt, changed by {second[:12]}", self.refused())
        self.assertIsNone(self.record(merge))

    def test_a_range_approved_on_a_diverged_base_is_not_reused_after_a_soft_reset(self):
        self.commit(self.clone, "scripts/feature.py", "feature = 1\n", "feat: feature")
        fix = self.publish_from_other("scripts/security_fix.py", "fixed = True\n", "fix: security")
        self.git(self.clone, "fetch", "-q", "origin")
        self.assertEqual(self.approve_with("--range", "origin/main..HEAD").returncode, 0)
        self.git(self.clone, "reset", "-q", "--soft", "origin/main")
        self.git(self.clone, "commit", "-q", "-m", "feat: feature")
        squashed = self.head(self.clone)
        stderr = self.refused()
        self.assertIn(f"{squashed[:12]} ", stderr)
        self.assertIn(f"undoes scripts/security_fix.py of {fix[:12]}", stderr)
        self.assertIsNone(self.record(squashed))
        self.assertEqual(self.remote_main(), fix)

    def test_a_conflict_resolution_that_keeps_both_sides_keeps_its_tier(self):
        self.conflicting_notes()
        merge = self.commit(self.clone, NOTES, NUMBERED.replace("line 10\n", "own edit\nremote edit\n"), "docs: merge")
        self.assertEqual(self.status(merge)["tier"], "light")
        self.assertEqual(self.approve_with("--range", "origin/main..HEAD", "--review", "light").returncode, 0)
        self.assert_pushed()

    def test_a_conflict_resolution_that_keeps_only_the_own_side_needs_the_full_review(self):
        self.conflicting_notes()
        self.git(self.clone, "checkout", "--ours", "--", NOTES)
        self.git(self.clone, "add", "-A")
        self.git(self.clone, "commit", "-q", "--no-edit")
        merge = self.head(self.clone)
        self.assertEqual(self.status(merge)["tier"], "full")
        self.assertIn(f"drops {NOTES}", self.refused())

    def test_keeping_a_file_the_remote_deleted_or_the_own_binary_needs_the_full_review(self):
        self.commit(self.clone, "docs/gone.md", "kept\n", "docs: gone")
        self.commit(self.clone, "docs/image.png", "\0\1base", "docs: image")
        self.assertEqual(self.approve_with("--range", "origin/main..HEAD").returncode, 0)
        self.assert_pushed()
        self.git(self.other, "pull", "-q", "--no-rebase", "origin", "main")
        self.commit(self.clone, "docs/gone.md", "own edit\n", "docs: own edit")
        self.commit(self.clone, "docs/image.png", "\0\1own", "docs: own image")
        self.assertEqual(self.approve_with("--range", "origin/main..HEAD").returncode, 0)
        self.git(self.other, "rm", "-q", "docs/gone.md")
        self.commit(self.other, "docs/image.png", "\0\1remote", "docs: remote image, gone deleted")
        self.git(self.other, "push", "-q", "origin", "main")
        self.assertNotEqual(self.merge_remote().returncode, 0)
        self.git(self.clone, "checkout", "--ours", "--", "docs/image.png")
        self.git(self.clone, "add", "-A")
        self.git(self.clone, "commit", "-q", "--no-edit")
        merge = self.head(self.clone)
        self.assertEqual(self.status(merge)["tier"], "full")
        stderr = self.refused()
        self.assertIn("drops docs/gone.md", stderr)
        self.assertIn("drops docs/image.png", stderr)

    def test_an_integration_batch_of_approved_heads_needs_no_new_review(self):
        heads = []
        for name in ("first", "second"):
            self.git(self.clone, "checkout", "-q", "-b", name, "origin/main")
            heads.append(self.commit(self.clone, f"{name}.py", f"{name} = 1\n", f"feat: {name}"))
            self.approve(heads[-1])
            self.assert_pushed(name)
        self.git(self.clone, "checkout", "-q", "-b", "batch", heads[0])
        self.git(self.clone, "merge", "-q", "--no-ff", "--no-edit", "second")
        merge = self.head(self.clone)
        self.assert_pushed("batch:main")
        self.assertIn(self.record(merge)["kind"], ("content-reuse", "trivial-merge"))


if __name__ == "__main__":
    unittest.main()
