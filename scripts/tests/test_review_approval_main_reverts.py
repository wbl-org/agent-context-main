from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

from scripts.tests.test_review_approval_trivial_merge import NUMBERED, TrivialMergeTestCase, load_gate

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
        self.assertIn(f"deletes scripts/security_fix.py, last changed on the remote by {fix[:12]}", stderr)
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
        lines = "".join(f"line {number}\n" for number in range(1, 31))
        self.approve(self.commit(self.clone, "scripts/shared.py", lines, "feat: shared"))
        self.assert_pushed()
        first = self.publish_from_other("scripts/shared.py", lines.replace("line 5\n", "fixed 5\n"), "fix: line five")
        second = self.publish_from_other(
            "scripts/shared.py", lines.replace("line 5\n", "fixed 5\n").replace("line 25\n", "fixed 25\n"), "fix: line 25"
        )
        self.commit(self.clone, "scripts/feature.py", "feature = 1\n", "feat: feature")
        self.squash_onto_remote()
        stderr = self.refused()
        self.assertIn(f"undoes scripts/shared.py of {second[:12]}", stderr)
        self.assertIn(f"undoes scripts/shared.py of {first[:12]}", stderr)
        self.assertEqual(stderr.count("undoes "), 2)

    def test_a_documentation_deletion_or_rename_stays_light(self):
        self.commit(self.clone, "docs/gone.md", "gone\n", "docs: gone")
        self.commit(self.clone, "docs/moved.md", "moved\n", "docs: moved")
        self.assertEqual(self.approve_with("--range", "origin/main..HEAD", "--review", "light").returncode, 0)
        self.assert_pushed()
        edited = self.publish_from_other("docs/gone.md", "gone, edited\n", "docs: edit gone")
        self.git(self.clone, "pull", "-q", "--no-rebase", "origin", "main")
        self.git(self.clone, "rm", "-q", "docs/gone.md")
        self.git(self.clone, "mv", "docs/moved.md", "docs/renamed.md")
        self.git(self.clone, "commit", "-q", "-m", "docs: drop and rename")
        commit = self.head(self.clone)
        self.assertEqual(self.status(commit)["tier"], "light")
        self.assertIn(f"deletes docs/gone.md, last changed on the remote by {edited[:12]}", self.scope(commit))
        self.assertEqual(self.approve_with(commit, "--review", "light").returncode, 0)
        self.assert_pushed()

    def test_a_change_the_remote_already_dropped_is_not_blamed_on_a_later_edit(self):
        self.approve_with(self.commit(self.clone, NOTES, NUMBERED, "docs: notes"), "--review", "light")
        self.assert_pushed()
        self.git(self.other, "pull", "-q", "--no-rebase", "origin", "main")
        self.git(self.other, "checkout", "-q", "-b", "side")
        self.edit_notes(self.other, 5, "side edit", "docs: side edit")
        self.git(self.other, "checkout", "-q", "main")
        self.git(self.other, "merge", "-q", "-s", "ours", "--no-edit", "side")
        self.git(self.other, "push", "-q", "origin", "main")
        self.git(self.clone, "pull", "-q", "--no-rebase", "origin", "main")
        edit = self.edit_notes(self.clone, 15, "own edit", "docs: own edit")
        self.assertEqual(self.status(edit)["tier"], "light")
        self.assertNotIn("undoes", self.refused())

    def test_removing_own_lines_already_on_the_task_branch_stays_light(self):
        self.assertEqual(self.approve_with(self.commit(self.clone, NOTES, "intro\n", "docs: intro"), "--review", "light").returncode, 0)
        self.assert_pushed()
        self.git(self.clone, "checkout", "-q", "-b", "task")
        added = self.commit(self.clone, NOTES, "intro\nsentence\n", "docs: add a sentence")
        self.assertEqual(self.approve_with(added, "--review", "light").returncode, 0)
        self.assert_pushed("task")
        removal = self.commit(self.clone, NOTES, "intro\n", "docs: drop the sentence")
        self.assertEqual(self.approve_with(removal, "--review", "light").returncode, 0)
        self.assert_pushed("task")
        self.publish_from_other("other.md", "other\n", "docs: other")
        self.assertEqual(self.merge_remote().returncode, 0)
        merge = self.head(self.clone)
        self.assertEqual(self.status(removal)["tier"], "light")
        self.assert_pushed("task:main")
        self.assertEqual(self.record(merge)["kind"], "trivial-merge")

    def test_a_light_removal_of_own_lines_stays_approved_once_on_main(self):
        self.assertEqual(self.approve_with(self.commit(self.clone, NOTES, "intro\n", "docs: intro"), "--review", "light").returncode, 0)
        self.assert_pushed()
        self.commit(self.clone, NOTES, "intro\nsentence\n", "docs: add a sentence")
        removal = self.commit(self.clone, NOTES, "intro\n", "docs: drop the sentence")
        self.assertEqual(self.approve_with("--range", "origin/main..HEAD", "--review", "light").returncode, 0)
        self.assert_pushed()
        self.assertEqual(self.gate("status", removal).returncode, 0)
        self.assertEqual(self.status(removal)["tier"], "light")

    def test_a_file_turned_folder_or_a_submodule_bump_is_read_without_error(self):
        self.assertEqual(self.approve_with(self.commit(self.clone, "docs/x.md", "file\n", "docs: x"), "--review", "light").returncode, 0)
        self.assert_pushed()
        edited = self.publish_from_other("docs/x.md", "file, edited\n", "docs: edit x")
        self.git(self.clone, "pull", "-q", "--no-rebase", "origin", "main")
        self.git(self.clone, "rm", "-q", "docs/x.md")
        turned = self.commit(self.clone, "docs/x.md/inner.md", "inner\n", "docs: turn x into a folder")
        self.assertEqual(self.status(turned)["tier"], "light")
        self.assertIn(f"deletes docs/x.md, last changed on the remote by {edited[:12]}", self.scope(turned))
        self.assertEqual(self.approve_with(turned, "--review", "light").returncode, 0)
        self.assert_pushed()
        for number in (1, 2, 3):
            self.git(self.clone, "update-index", "--add", "--cacheinfo", f"160000,{str(number) * 40},vendor/lib")
            self.git(self.clone, "commit", "-q", "-m", f"build: bump the library to {number}")
            if number < 3:
                self.assertEqual(self.approve_with(self.head(self.clone)).returncode, 0)
                self.assert_pushed()
        bump = self.head(self.clone)
        self.assertIn(f"- {bump}:", self.scope(bump))
        self.assertIn("approve --range", self.refused())

    def test_a_binary_revert_is_named_and_keeps_its_tier(self):
        self.approve_with(self.commit(self.clone, "docs/image.png", "\0\1old", "docs: image"), "--review", "light")
        self.assert_pushed()
        remote = self.publish_from_other("docs/image.png", "\0\1new", "docs: new image")
        self.git(self.clone, "pull", "-q", "--no-rebase", "origin", "main")
        reverted = self.commit(self.clone, "docs/image.png", "\0\1old", "docs: old image again")
        self.assertEqual(self.status(reverted)["tier"], "light")
        self.assertIn(f"undoes docs/image.png of {remote[:12]}", self.refused())
        self.assertEqual(self.approve_with(reverted, "--review", "light").returncode, 0)
        self.assert_pushed()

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

    def move_docs_into_logs(self) -> None:
        for name in ("a", "b"):
            self.commit(self.clone, f"docs/old/{name}.md", f"{name}\n" * 9, f"docs: {name}")
        self.assertEqual(self.approve_with("--range", "origin/main..HEAD").returncode, 0)
        self.assert_pushed()
        self.git(self.other, "pull", "-q", "--no-rebase", "origin", "main")
        (self.clone / "logs").mkdir(exist_ok=True)
        self.git(self.clone, "mv", "docs/old", "logs/old")
        self.git(self.clone, "commit", "-q", "-m", "docs: move the folder into the logs")
        self.approve(self.head(self.clone))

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
