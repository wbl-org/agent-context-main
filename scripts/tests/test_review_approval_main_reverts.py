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

    def in_clone(self, action):
        previous = os.getcwd()
        os.chdir(self.clone)
        try:
            return action()
        finally:
            os.chdir(previous)

    def scope(self, commit: str) -> str:
        gate = load_gate()
        bundle = Path(self.temporary.name) / "bundle.md"
        bundle.write_text("# bundle\n", encoding="utf-8")
        return self.in_clone(lambda: gate.review_scope([commit], bundle, False))

    def squash_onto_remote(self) -> str:
        self.git(self.clone, "fetch", "-q", "origin")
        self.git(self.clone, "reset", "-q", "--soft", "origin/main")
        self.git(self.clone, "commit", "-q", "-m", "feat: feature")
        return self.head(self.clone)

    def ours_merge(self) -> str:
        self.git(self.clone, "fetch", "-q", "origin")
        self.git(self.clone, "merge", "-q", "-s", "ours", "--no-edit", "origin/main")
        return self.head(self.clone)

    def edit_notes(self, repository: Path, number: int, text: str, message: str) -> str:
        lines = (repository / NOTES).read_text(encoding="utf-8").splitlines(keepends=True)
        lines[number - 1] = f"{text}\n"
        return self.commit(repository, NOTES, "".join(lines), message)

    def merge_stopped_on_both_edits_of_line_ten(self) -> None:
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
        self.assertIn(f"may drop scripts/security_fix.py, changed by {fix[:12]}", stderr)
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
        self.assertIn('may drop "scripts/security_fix.py"', self.scope(merge))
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
        self.assertIn(f"may drop second.txt, changed by {second[:12]}", self.refused())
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

    def test_a_range_key_written_earlier_from_a_diverged_base_is_ignored(self):
        feature = self.commit(self.clone, "scripts/feature.py", "feature = 1\n", "feat: feature")
        self.approve(feature)
        self.publish_from_other("scripts/security_fix.py", "fixed = True\n", "fix: security")
        self.git(self.clone, "fetch", "-q", "origin")
        base = self.git(self.clone, "rev-parse", "origin/main").stdout.strip()
        gate = load_gate()
        self.in_clone(lambda: gate.write_keys(gate.content_keys(base, feature), feature, {"range": f"{base}..{feature}"}))
        squashed = self.squash_onto_remote()
        self.assertIn(f"{squashed[:12]} ", self.refused())
        self.assertIsNone(self.record(squashed))

    def test_a_squash_names_every_remote_change_it_undoes_on_one_path(self):
        self.commit(self.clone, "scripts/feature.py", "feature = 1\n", "feat: feature")
        added = self.publish_from_other("scripts/security_fix.py", "fixed = True\n", "fix: add the check")
        edited = self.publish_from_other("scripts/security_fix.py", "fixed = True\nstrict = True\n", "fix: tighten the check")
        self.squash_onto_remote()
        stderr = self.refused()
        self.assertIn(f"undoes scripts/security_fix.py of {edited[:12]}", stderr)
        self.assertIn(f"undoes scripts/security_fix.py of {added[:12]}", stderr)

    def test_a_squash_that_also_edits_a_path_names_the_remote_change_it_loses(self):
        lines = "".join(f"line {number}\n" for number in range(1, 31))
        self.approve(self.commit(self.clone, "scripts/shared.py", lines, "feat: shared"))
        self.assert_pushed()
        fix = self.publish_from_other("scripts/shared.py", lines.replace("line 1\n", "fixed 1\n"), "fix: line one")
        self.commit(self.clone, "scripts/shared.py", lines.replace("line 20\n", "feature 20\n"), "feat: line twenty")
        self.squash_onto_remote()
        stderr = self.refused()
        self.assertIn(f"undoes scripts/shared.py of {fix[:12]}", stderr)
        self.assertEqual(stderr.count("undoes "), 1)

    def test_a_documentation_squash_that_undoes_remote_work_needs_the_full_review(self):
        self.commit(self.clone, "docs/own.md", "own\n", "docs: own")
        remote = self.publish_from_other("docs/remote.md", "remote\n", "docs: remote")
        squashed = self.squash_onto_remote()
        self.assertEqual(self.status(squashed)["tier"], "light")
        stderr = self.refused()
        self.assertIn(f"undoes docs/remote.md of {remote[:12]}", stderr)
        self.assertIn("needs a full independent review", stderr)
        self.assertNotIn("--review light", stderr)
        self.assertNotEqual(self.approve_with(squashed, "--review", "light").returncode, 0)
        self.assertIn(f"undoes docs/remote.md of {remote[:12]}", self.scope(squashed))
        self.assertEqual(self.approve_with(squashed).returncode, 0)
        self.assert_pushed()

    def test_a_conflict_resolution_that_keeps_both_sides_keeps_its_tier(self):
        self.merge_stopped_on_both_edits_of_line_ten()
        merge = self.commit(self.clone, NOTES, NUMBERED.replace("line 10\n", "own edit\nremote edit\n"), "docs: merge")
        self.assertEqual(self.status(merge)["tier"], "light")
        self.assertIn(f'resolves "{NOTES}" itself', self.scope(merge))
        self.assertEqual(self.approve_with("--range", "origin/main..HEAD", "--review", "light").returncode, 0)
        self.assert_pushed()

    def test_a_conflict_resolution_that_keeps_only_the_own_side_needs_the_full_review(self):
        self.merge_stopped_on_both_edits_of_line_ten()
        self.git(self.clone, "checkout", "--ours", "--", NOTES)
        self.git(self.clone, "add", "-A")
        self.git(self.clone, "commit", "-q", "--no-edit")
        merge = self.head(self.clone)
        self.assertEqual(self.status(merge)["tier"], "full")
        self.assertIn(f"may drop {NOTES}", self.refused())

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
        self.assertIn("may drop docs/gone.md", stderr)
        self.assertIn("may drop docs/image.png", stderr)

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
