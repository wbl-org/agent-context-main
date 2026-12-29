from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import Mock

from scripts.tests.test_review_approval_trivial_merge import NUMBERED, load_gate
from scripts.tests.support import load_module


revert_tests = load_module("test_review_approval_main_reverts", Path(__file__).resolve().with_name("test_review_approval_main_reverts.py"))
NOTES = revert_tests.NOTES
MainRevertTestCase = revert_tests.MainRevertTestCase


class MainLossTests(MainRevertTestCase):
    def test_a_revert_of_a_change_a_merge_wrote_itself_is_named(self):
        self.merge_stopped_on_both_edits_of_line_ten()
        own = self.head(self.clone)
        merge = self.commit(self.clone, NOTES, NUMBERED.replace("line 10\n", "merged ten\n"), "docs: merge")
        self.assertEqual(self.approve_with("--range", "origin/main..HEAD").returncode, 0)
        self.assert_pushed()
        restored = (self.clone / NOTES).read_text(encoding="utf-8").replace("merged ten\n", "own edit\n")
        self.assertEqual(restored, self.git(self.clone, "show", f"{own}:{NOTES}").stdout)
        self.commit(self.clone, NOTES, restored, "docs: own edit again")
        self.assertIn(f"undoes {NOTES} of {merge[:12]}", self.refused())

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

    def test_a_documentation_squash_that_undoes_remote_work_is_named_and_stays_light(self):
        self.approve_with(self.commit(self.clone, "docs/remote.md", "shared\n", "docs: shared"), "--review", "light")
        self.assert_pushed()
        self.commit(self.clone, "docs/own.md", "own\n", "docs: own")
        remote = self.publish_from_other("docs/remote.md", "remote\n", "docs: remote")
        squashed = self.squash_onto_remote()
        self.assertEqual(self.status(squashed)["tier"], "light")
        stderr = self.refused()
        self.assertIn(f"undoes docs/remote.md of {remote[:12]}", stderr)
        self.assertIn("needs a light (checklist) review or a full one", stderr)
        self.assertIn(f"undoes docs/remote.md of {remote[:12]}", self.scope(squashed))
        self.assertEqual(self.approve_with(squashed, "--review", "light").returncode, 0)
        self.assert_pushed()

    def test_losses_that_cannot_be_read_are_said_and_fail_nothing(self):
        gate = load_gate()

        for error in (gate.GateError("no object"), OSError("no object")):
            gate._losses = Mock(side_effect=error)
            self.assertEqual(gate.losses("HEAD", ""), ["what it takes away from the remote could not be read (no object)"])

    def test_a_run_that_spent_its_time_on_losses_says_what_it_left_out(self):
        self.approve(self.commit(self.clone, "scripts/shared.py", "old = 1\n", "feat: shared"))
        self.assert_pushed()
        fix = self.publish_from_other("scripts/shared.py", "new = 1\n", "fix: shared")
        self.git(self.clone, "pull", "-q", "--no-rebase", "origin", "main")
        revert = self.commit(self.clone, "scripts/shared.py", "old = 1\n", "feat: shared again")
        gate = load_gate()
        self.assertEqual(self.in_clone(lambda: gate.losses(revert, "origin")), [f"undoes scripts/shared.py of {fix[:12]}"])
        gate._LOSS_SECONDS_SPENT = gate.LOSS_SECONDS
        self.assertEqual(self.in_clone(lambda: gate.losses(revert, "origin")), ["1 more path(s) were not checked"])
        gate._LOSS_SECONDS_SPENT = 0.0
        gate.time = Mock(monotonic=Mock(side_effect=[0, 0, 100, 100]))
        self.assertEqual(self.in_clone(lambda: gate.losses(revert, "origin")), ["1 more path(s) were not checked"])

    def test_an_ours_merge_that_drops_a_file_added_to_a_renamed_folder_needs_the_full_review(self):
        for name in ("a", "b"):
            self.commit(self.clone, f"scripts/old/{name}.py", f"{name} = 1\n" * 9, f"feat: {name}")
        self.assertEqual(self.approve_with("--range", "origin/main..HEAD").returncode, 0)
        self.assert_pushed()
        self.git(self.other, "pull", "-q", "--no-rebase", "origin", "main")
        self.git(self.clone, "mv", "scripts/old", "scripts/new")
        self.git(self.clone, "commit", "-q", "-m", "refactor: move the folder")
        self.approve(self.head(self.clone))
        fix = self.publish_from_other("scripts/old/security_fix.py", "fixed = True\n", "fix: security")
        merge = self.ours_merge()
        self.assertEqual(self.status(merge)["tier"], "full")
        self.assertIn("may drop scripts/new/security_fix.py", self.refused())
        self.assertEqual(self.remote_main(), fix)

    def test_an_ours_merge_that_drops_a_change_to_a_folder_moved_into_logs_needs_the_full_review(self):
        self.move_docs_into_logs()
        fix = self.publish_from_other("docs/old/fix.md", "fixed\n", "docs: fix")
        merge = self.ours_merge()
        self.assertEqual(self.status(merge)["tier"], "full")
        self.refused()
        self.assertEqual(self.remote_main(), fix)

    def test_a_merge_that_drops_only_a_log_and_takes_the_documentation_keeps_its_tier(self):
        self.commit(self.clone, "logs/run.json", "own\n", "chore: own run")
        self.publish_from_other("logs/run.json", "remote\n", "chore: remote run")
        self.publish_from_other("remote.md", "remote\n", "docs: remote")
        self.git(self.clone, "fetch", "-q", "origin")
        self.git(self.clone, "merge", "-q", "-X", "ours", "--no-edit", "origin/main")
        self.assertNotEqual(self.status(self.head(self.clone))["tier"], "full")

    def test_a_reused_record_from_a_diverged_range_does_not_count(self):
        start = self.head(self.clone)
        self.git(self.clone, "checkout", "-q", "-b", "side")
        side = self.commit(self.clone, "side.py", "side = 1\n", "feat: side")
        self.git(self.clone, "checkout", "-q", "main")
        sha = self.commit(self.clone, "own.py", "own = 1\n", "feat: own")
        gate = load_gate()
        record = {"schemaVersion": 1, "commit": sha, "verdict": "APPROVE", "reviewer": "r", "kind": gate.CONTENT_REUSE}
        record["tree"] = self.git(self.clone, "rev-parse", f"{sha}^{{tree}}").stdout.strip()
        self.in_clone(lambda: gate.write_record({**record, "evidence": {"range": f"{side}..{sha}"}}))
        self.assertIsNone(self.in_clone(lambda: gate.approval_of(sha)))
        self.in_clone(lambda: gate.write_record({**record, "evidence": {"range": f"{start}..{sha}"}}))
        self.assertIsNotNone(self.in_clone(lambda: gate.approval_of(sha)))

    def test_the_merge_key_depends_on_the_merge_base(self):
        def tree(content: str) -> str:
            (self.clone / "a.txt").write_text(content, encoding="utf-8")
            self.git(self.clone, "add", "a.txt")
            return self.git(self.clone, "write-tree").stdout.strip()

        def commit(content: str, *parents: str) -> str:
            arguments = [argument for parent in parents for argument in ("-p", parent)]
            return self.git(self.clone, "commit-tree", content, *arguments, "-m", "chore: fixture").stdout.strip()

        one, two = tree("one\n"), tree("two\n")

        def merge(base_tree: str) -> tuple[str, list[str]]:
            base = commit(base_tree)
            parents = [commit(one, base), commit(two, base)]
            return commit(one, *parents), parents

        first, second = merge(one), merge(two)
        gate = load_gate()
        keys = [self.in_clone(lambda pair=pair: gate.merge_key(*pair)) for pair in (first, second)]
        self.assertNotEqual(keys[0], keys[1])

    def test_a_squash_of_an_approved_range_on_its_own_base_needs_no_new_review(self):
        self.commit(self.clone, "scripts/first.py", "first = 1\n", "feat: first")
        self.commit(self.clone, "scripts/second.py", "second = 1\n", "feat: second")
        self.assertEqual(self.approve_with("--range", "origin/main..HEAD").returncode, 0)
        squashed = self.squash_onto_remote()
        self.assert_pushed()
        self.assertEqual(self.record(squashed)["kind"], "content-reuse")

    def test_a_clean_merge_of_remote_work_needs_no_new_review(self):
        self.approve(self.commit(self.clone, "scripts/feature.py", "feature = 1\n", "feat: feature"))
        self.publish_from_other("scripts/security_fix.py", "fixed = True\n", "fix: security")
        self.assertEqual(self.merge_remote().returncode, 0)
        merge = self.head(self.clone)
        self.assertNotIn("may drop", self.scope(merge))
        self.assert_pushed()
        self.assertEqual(self.record(merge)["kind"], "trivial-merge")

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
