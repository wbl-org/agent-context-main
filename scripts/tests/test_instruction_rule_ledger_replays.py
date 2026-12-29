from __future__ import annotations

import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.tests.support import git
from scripts.tests.test_instruction_rule_ledger import (
    APPROVAL,
    BASELINE,
    BUDGET,
    DISPOSITIONS,
    INDEX,
    PUSH_RULE,
    LedgerTestCase,
    ledger,
    unit,
)


class LedgerReplayTests(LedgerTestCase):
    def test_merge_dropping_an_unrelated_rule_put_in_place_of_a_rewritten_one_is_a_loss(self):
        added = "Never delete the audit log."
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", PUSH_RULE, added)
        self.commit("docs: replace the push rule with the audit rule")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/core.md", PUSH_RULE, "Never push without two reviews.")
        self.commit("docs: narrow the push rule")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        errors = self.check(migration=False)["errors"]
        self.assertTrue(any(unit("docs/core.md", added) in error for error in errors), errors)

    def test_rewrite_dropped_after_the_merge_that_kept_both_sides_is_a_loss(self):
        recorded = "Never push without a recorded review."
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "merge", "--quiet", "--no-ff", "--no-commit", "-s", "ours", "side")
        self.edit("docs/core.md", "- Never push without two reviews.\n", f"- Never push without two reviews.\n- {recorded}\n")
        self.commit("merge side, keeping both rules")
        git(self.root, "checkout", "--quiet", "-B", "other", "HEAD~1")
        self.edit("docs/alpha.md", "nightly", "weekly")
        self.commit("docs: change the Alpha cache")
        git(self.root, "checkout", "--quiet", "main")
        for name, drop in (("by a migration", self.migrate), ("by a later merge", None)):
            with self.subTest(name):
                git(self.root, "checkout", "--quiet", "-B", "attempt", "main")
                self.edit("docs/core.md", f"- {recorded}\n", "")
                if drop is not None:
                    drop()
                    git(self.root, "merge", "--quiet", "--no-ff", "-m", "merge other", "other")
                else:
                    git(self.root, "merge", "--quiet", "--no-ff", "--no-commit", "other")
                    self.commit("merge other, dropping a rule")
                report = self.check(migration=False)
                self.assertTrue(any(unit("docs/core.md", recorded) in error for error in report["errors"]), report)
                self.assertFalse(report["warnings"], report)

    def test_a_release_restored_from_a_checkpoint_reports_what_a_full_replay_reports(self):
        self.checkpoints()
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        cold = ledger.coverage(self.root, False, cache=True)
        self.assertEqual(1, len(cold["warnings"]))
        self.edit("docs/core.md", "Never push without two reviews.", "Never push without three reviews.")
        self.commit("docs: widen the push rule")
        self.assertEqual(self.check(migration=False), ledger.coverage(self.root, False, cache=True))

    def test_merge_dropping_a_rule_put_in_place_of_a_line_both_sides_deleted_is_a_loss(self):
        added = "Never delete the audit log."
        codex = "- Codex agents run the setup script after cloning.\n"
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", codex, f"- {added}\n")
        self.commit("docs: replace the setup rule with the audit rule")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/core.md", codex, "")
        self.commit("docs: drop the setup rule")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        errors = self.check(migration=False)["errors"]
        self.assertTrue(any(unit("docs/core.md", added) in error for error in errors), errors)

    def test_merge_that_replaces_both_concurrent_rewrites_is_a_loss(self):
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "merge", "--quiet", "--no-ff", "--no-commit", "-s", "ours", "side")
        self.edit("docs/core.md", "Never push without two reviews.", "Never push.")
        self.commit("merge side")
        errors = self.check(migration=False)["errors"]
        self.assertEqual(2, len(errors))
        lost = {unit("docs/core.md", "Never push without a recorded review."), unit("docs/core.md", "Never push without two reviews.")}
        self.assertEqual(lost, {next(item for item in lost if item in error) for error in errors})

    def test_merge_that_drops_a_rewrite_with_no_concurrent_rewrite_is_a_loss(self):
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", PUSH_RULE, "Never push without a recorded review.")
        self.commit("docs: shorten the push rule")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/core.md", "- Never push before", "- Always tag releases.\n- Never push before")
        self.commit("docs: add the tag rule")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        errors = self.check(migration=False)["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn(unit("docs/core.md", "Never push without a recorded review."), errors[0])

    def test_side_commit_merged_after_an_upstream_removal_needs_only_live_combinations(self):
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", "- Never push before", "- Always tag releases.\n- Never push before")
        self.commit("docs: add the tag rule")
        git(self.root, "checkout", "--quiet", "main")
        self.write_json(".agents/instruction-index.json", INDEX | {"projects": {"Alpha": ["docs/alpha.md"]}})
        self.commit("refactor: drop the Beta project")
        git(self.root, "merge", "--quiet", "--no-ff", "-m", "merge side", "side")
        report = self.check(migration=False)
        self.assertEqual([], report["errors"])
        combinations = report["combinationCount"]
        self.edit("docs/core.md", "- Always tag releases.\n", "")
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn(f"{unit('docs/core.md', 'Always tag releases.')} is lost in {combinations} of {combinations}", errors[0])

    def test_moved_repository_scope_keeps_its_combinations_for_a_concurrent_edit(self):
        self.write_json(".agents/instruction-index.json", INDEX | {"repositoryScopeDiscovery": {"glob": ".agents/repository/*/instruction-scope.json"}})
        self.write("docs/scope.md", "# Scope\n\n- Scope rule.\n")
        self.scope("WBLD4A/agent-context")
        self.commit("docs: add the agent-context scope")
        combinations = self.check(migration=False)["combinationCount"]
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", PUSH_RULE, "Never push without two reviews.")
        self.commit("docs: tighten the push rule")
        git(self.root, "checkout", "--quiet", "main")
        self.scope("wbl-org/agent-context")
        self.commit("refactor: name the moved repository")
        git(self.root, "merge", "--quiet", "--no-ff", "-m", "merge side", "side")
        report = self.check(migration=False)
        self.assertEqual(([], combinations), (report["errors"], report["combinationCount"]))
        self.edit("docs/core.md", "- Never push without two reviews.\n", "")
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn(f"{unit('docs/core.md', 'Never push without two reviews.')} is lost in {combinations} of {combinations}", errors[0])

    def test_upstream_edit_of_a_merged_registry_hands_its_merge_losses_to_the_survivor(self):
        sides, merged = self.merge_registry()
        errors = self.check(migration=False)["errors"]
        self.assertEqual(2, len(errors))
        self.assertIn(sides[0], errors[0])
        self.assertIn(sides[1], errors[1])
        self.record_merge(sides, merged)
        self.commit("docs(audits): record the merged registry")
        self.assertEqual(([], []), tuple(self.check(migration=False)[key] for key in ("errors", "warnings")))
        consumed = [f"disposition for unit {side} covers no current loss" for side in sides]
        self.registry("a", "b", "c", "d")
        report = self.check(migration=False)
        self.assertEqual(([], consumed), (report["errors"], report["warnings"]))
        self.commit("docs: register d")
        report = self.check(migration=False)
        self.assertEqual(([], consumed), (report["errors"], report["warnings"]))

    def test_consumed_merge_dispositions_can_be_deleted(self):
        sides, merged = self.merge_registry()
        self.record_merge(sides, merged)
        self.commit("docs(audits): record the merged registry")
        self.registry("a", "b", "c", "d")
        self.commit("docs: register d")
        self.dispose()
        self.assertEqual(([], []), tuple(self.check(migration=False)[key] for key in ("errors", "warnings")))
        self.commit("docs(audits): drop the consumed dispositions")
        self.registry("a", "b", "c", "d", "e")
        self.assertEqual(([], []), tuple(self.check(migration=False)[key] for key in ("errors", "warnings")))

    def test_migration_that_replaces_a_merge_survivor_needs_a_repoint(self):
        sides, merged = self.merge_registry()
        self.record_merge(sides, merged)
        self.commit("docs(audits): record the merged registry")
        self.registry("a", "b", "c", "d")
        hint = (
            f"the deduplicated disposition does not hold: its survivor {merged} is not a unit of the working tree; name the unit "
            "that now holds its text with a repoint entry of `instruction_rule_ledger.py dispose --spec`"
        )
        uncommitted = self.check()["errors"]
        self.migrate()
        for errors in (uncommitted, self.check(migration=False)["errors"]):
            self.assertEqual(2, len(errors))
            for side, error in zip(sides, errors):
                self.assertTrue(error.startswith(f"docs/registry.json:1 unit {side}: "), error)
                self.assertIn(hint, error)

    def test_hand_over_keeps_the_remaining_survivors_of_a_split_rule_required(self):
        rule = unit("docs/core.md", PUSH_RULE)
        first, second = "Never push a branch without review.", "Never push a tag without review."
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", f"- {first}\n- {second}\n")
        survivors = [unit("docs/core.md", first), unit("docs/core.md", second)]
        self.dispose({"unit": rule, "kind": "deduplicated", "survivors": survivors, "justification": "Split by target."})
        self.migrate()
        self.assertEqual([], self.check(migration=False)["errors"])
        self.edit("docs/core.md", f"- {first}\n", "")
        self.commit("docs: drop the branch rule")
        report = self.check(migration=False)
        self.assertEqual(([], [f"disposition for unit {rule} covers no current loss"]), (report["errors"], report["warnings"]))
        self.edit("docs/core.md", f"- {second}\n", "")
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertTrue(errors[0].startswith(f"docs/core.md:9 unit {survivors[1]} is lost in 18 of 18 combinations"), errors[0])

    def test_hand_over_of_a_lost_copy_keeps_the_remaining_copy_required(self):
        rule = unit("docs/core.md", PUSH_RULE)
        review = "Never push before an approved review."
        self.edit("docs/mutation.md", "- Record", f"- {PUSH_RULE}\n- Record")
        self.commit("docs: repeat the push rule for mutations")
        self.edit("docs/mutation.md", f"- {PUSH_RULE}\n", "")
        self.dispose({"unit": rule, "kind": "deduplicated", "survivor": unit("docs/core.md", review), "justification": "The review rule covers mutations."})
        self.migrate()
        self.assertEqual([], self.check(migration=False)["errors"])
        self.edit("docs/core.md", f"- {review}\n", "")
        self.commit("docs: drop the review rule")
        report = self.check(migration=False)
        self.assertEqual(([], [f"disposition for unit {rule} covers no current loss"]), (report["errors"], report["warnings"]))
        self.dispose()
        self.commit("docs(audits): drop the consumed disposition")
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertTrue(errors[0].startswith(f"docs/core.md:8 unit {rule} is lost in 18 of 18 combinations"), errors[0])

    def test_disposition_recorded_after_its_survivor_was_replaced_does_not_hold(self):
        sides, merged = self.merge_registry()
        self.registry("a", "b", "c", "d")
        self.commit("docs: register d")
        self.record_merge(sides, merged)
        errors = self.check(migration=False)["errors"]
        self.assertEqual(2, len(errors))
        for side, error in zip(sides, errors):
            self.assertIn(f"docs/registry.json:1 unit {side}: the deduplicated disposition does not hold: its survivor {merged}", error)
        self.commit("docs(audits): record the merged registry")
        self.registry("a", "b", "c", "d", "e")
        self.assertEqual(errors, self.check(migration=False)["errors"])

    def test_disposition_shape_and_stale_dispositions(self):
        self.dispose(
            {"unit": "xyz", "kind": "forgotten", "justification": ""},
            {"unit": unit("docs/core.md", PUSH_RULE), "kind": "removed", "justification": "Kept.", "userApproval": APPROVAL},
        )
        report = self.check()
        self.assertEqual(
            [
                "disposition 0 unit must be a 16-digit unit hash",
                f"disposition 0 kind must be one of {', '.join(ledger.DISPOSITION_KINDS)}",
                "disposition 0 needs a justification",
            ],
            report["errors"],
        )
        self.assertEqual([f"disposition for unit {unit('docs/core.md', PUSH_RULE)} covers no current loss"], report["warnings"])

    def test_dispose_adds_and_repoints_deduplicated_dispositions(self):
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.write_json(DISPOSITIONS, {"schemaVersion": 1, "note": "Gardé tel quel.", "dispositions": []})
        rule = unit("docs/core.md", PUSH_RULE)
        review = unit("docs/core.md", "Never push before an approved review.")
        add = {"add": [{"unit": rule, "survivors": [{"path": "docs/core.md", "startsWith": "Never push  before"}], "justification": "Same rule."}]}
        code, output, _ = self.run_main("dispose", "--spec", self.spec(add))
        self.assertEqual(0, code)
        self.assertEqual(
            {"path": DISPOSITIONS, "written": True, "repointed": [], "added": [{"unit": rule, "survivors": [review]}], "dispositionCount": 1, "errors": []},
            json.loads(output),
        )
        written = {"schemaVersion": 1, "note": "Gardé tel quel.", "dispositions": [{"unit": rule, "kind": "deduplicated", "survivor": review, "justification": "Same rule."}]}
        self.assertEqual((json.dumps(written, indent=2, ensure_ascii=False) + "\n").encode("utf-8"), (self.root / DISPOSITIONS).read_bytes())
        self.assertEqual([], list((self.root / DISPOSITIONS).parent.glob(".*.tmp")))
        self.assertEqual([], self.check()["errors"])
        self.edit("docs/core.md", "- Never push before an approved review.\n", "- Never push before a review approves the change.\n")
        self.assertTrue(any(f"its survivor {review} is not a unit of the working tree" in error for error in self.check()["errors"]))
        reworded = unit("docs/core.md", "Never push before a review approves the change.")
        target = {"path": "docs/core.md", "startsWith": "Never push before a review"}
        both = {
            "repoint": [{"unit": rule, "replace": [{"from": review, "to": target}], "note": "Reworded."}],
            "add": [{"unit": review, "survivors": [target], "justification": "Reworded."}],
        }
        code, output, _ = self.run_main("dispose", "--spec", self.spec(both))
        self.assertEqual(0, code)
        self.assertEqual([{"unit": rule, "from": review, "to": [reworded]}], json.loads(output)["repointed"])
        self.assertEqual(
            [
                {"unit": rule, "kind": "deduplicated", "survivor": reworded, "justification": "Same rule. Reworded."},
                {"unit": review, "kind": "deduplicated", "survivor": reworded, "justification": "Reworded."},
            ],
            json.loads(self.read(DISPOSITIONS))["dispositions"],
        )
        self.assertEqual([], self.check()["errors"])
        transition = unit("docs/core.md", "Agents must stop before the first write and switch to the mutation lifecycle.")
        split = {"repoint": [{"unit": rule, "replace": [{"from": reworded, "to": [target, {"path": "docs/core.md", "startsWith": "Agents must stop"}]}], "note": "Split."}]}
        code, _, _ = self.run_main("dispose", "--spec", self.spec(split))
        self.assertEqual(0, code)
        self.assertEqual(
            {"unit": rule, "kind": "deduplicated", "survivors": [reworded, transition], "justification": "Same rule. Reworded. Split."},
            json.loads(self.read(DISPOSITIONS))["dispositions"][0],
        )
        self.assertEqual([], self.check()["errors"])

    def test_dispose_reads_a_spec_saved_with_a_byte_order_mark(self):
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.write_json(DISPOSITIONS, {"schemaVersion": 1, "dispositions": []})
        rule = unit("docs/core.md", PUSH_RULE)
        review = unit("docs/core.md", "Never push before an approved review.")
        spec = self.root / "spec.json"
        add = {"add": [{"unit": rule, "survivors": [{"path": "docs/core.md", "startsWith": "Never push  before"}], "justification": "Same rule."}]}
        spec.write_text(json.dumps(add), encoding="utf-8-sig")
        code, output, stderr = self.run_main("dispose", "--spec", str(spec))
        self.assertEqual(0, code, stderr)
        self.assertEqual([{"unit": rule, "survivors": [review]}], json.loads(output)["added"])

    def test_dispose_writes_nothing_unless_every_entry_holds(self):
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        rule = unit("docs/core.md", PUSH_RULE)
        review = unit("docs/core.md", "Never push before an approved review.")
        transition = unit("docs/core.md", "Agents must stop before the first write and switch to the mutation lifecycle.")
        scoped = "5" * 16
        self.dispose(
            {"unit": rule, "kind": "deduplicated", "survivors": [review, transition], "justification": "Same rule."},
            {"unit": scoped, "kind": "mode-scoped", "modes": ["mutation"], "justification": "Only while mutating."},
        )
        before = self.read(DISPOSITIONS)
        spec = {
            "add": [
                {"unit": rule, "survivors": [{"path": "docs/core.md", "startsWith": "Never push"}], "justification": "Again."},
                {"unit": "0" * 16, "survivors": [{"path": "docs/core.md", "startsWith": "Agents"}], "justification": "Two match."},
                {"unit": "1" * 16, "survivors": [{"path": "docs/missing.md", "startsWith": "Rule"}], "justification": "No file."},
                {"unit": "xyz", "survivors": [{"path": "docs/core.md", "startsWith": "Never"}], "justification": "Bad hash."},
                {"unit": "4" * 16, "survivors": [{"path": "docs/core.md", "startsWith": "Nothing starts like this"}], "justification": "No match."},
            ],
            "repoint": [
                {"unit": "2" * 16, "replace": [{"from": review, "to": {"path": "docs/core.md", "startsWith": "Never"}}], "note": "No disposition."},
                {"unit": rule, "replace": [{"from": "3" * 16, "to": {"path": "docs/core.md", "startsWith": "Never"}}], "note": "Not a survivor."},
                {"unit": rule, "replace": [{"from": review, "to": []}], "note": "No target."},
                {"unit": [rule], "replace": [{"from": review, "to": {"path": "docs/core.md", "startsWith": "Never"}}], "note": "A list."},
                {"unit": {"hash": rule}, "replace": [{"from": review, "to": {"path": "docs/core.md", "startsWith": "Never"}}], "note": "An object."},
                {"unit": scoped, "replace": [{"from": review, "to": {"path": "docs/core.md", "startsWith": "Never"}}], "note": "Another kind."},
                {"unit": rule, "replace": [{"from": transition, "to": {"path": "docs/core.md", "startsWith": "Never push before"}}], "note": "Repeat."},
            ],
        }
        code, output, _ = self.run_main("dispose", "--spec", self.spec(spec))
        self.assertEqual(1, code)
        report = json.loads(output)
        self.assertEqual(
            [
                f"repoint 0: unit {'2' * 16} has no valid deduplicated disposition",
                f"repoint 1 replace 0: from must name a current survivor of unit {rule}",
                "repoint 2 replace 0 to must name a survivor",
                "repoint 3 unit must be a 16-digit unit hash",
                "repoint 4 unit must be a 16-digit unit hash",
                f"repoint 5: unit {scoped} has no valid deduplicated disposition",
                f"repoint 6: the survivors of unit {rule} repeat after repointing",
                f"add 0: unit {rule} already has a disposition; repoint it instead",
                "add 1 survivor 0: 2 units of docs/core.md start with 'Agents'; name exactly one",
                "add 2 survivor 0: docs/missing.md is not a file",
                "add 3 unit must be a 16-digit unit hash",
                "add 4 survivor 0: 0 units of docs/core.md start with 'Nothing starts like this'; name exactly one",
            ],
            report["errors"],
        )
        self.assertEqual((False, 2), (report["written"], report["dispositionCount"]))
        self.assertEqual(before, self.read(DISPOSITIONS))
        self.write("spec.json", "{")
        code, _, stderr = self.run_main("dispose", "--spec", str(self.root / "spec.json"))
        self.assertEqual(2, code)
        self.assertIn("cannot read the spec", stderr)
        code, _, stderr = self.run_main("dispose", "--spec", self.spec({"remove": []}))
        self.assertEqual(2, code)
        self.assertIn("must be an object with optional add and repoint lists", stderr)

    def test_unreadable_inputs_exit_2(self):
        self.write(DISPOSITIONS, "{")
        code, _, stderr = self.run_main("check")
        self.assertEqual(2, code)
        self.assertIn("cannot parse", stderr)
        self.dispose()
        self.write_json(".agents/instruction-budget.json", BUDGET | {"modeSets": [["writing"]]})
        code, _, stderr = self.run_main("check")
        self.assertEqual(2, code)
        self.assertIn("modeSets entry", stderr)

    def test_links_report_missing_files_anchors_and_escapes(self):
        self.write("docs/dup.md", "# Dup\n\n## Step\n\n## Step\n")
        self.write(
            "docs/links.md",
            "\n".join([
                "# Links",
                "",
                "See [core](core.md#core), [dir](../docs/), [web](https://example.com), `[code](nowhere.md)`, [self](#links).",
                "See [missing](missing.md) and [bad](core.md#nope).",
                "See [outside](../../outside.md), [second](dup.md#step-1), and [third](dup.md#step-2).",
                "",
                "```text",
                "[fenced](nowhere.md)",
                "```",
                "",
            ]),
        )
        self.write("logs/broken.md", "[broken](nowhere.md)\n")
        code, output, _ = self.run_main("links")
        self.assertEqual(1, code)
        report = json.loads(output)
        self.assertEqual(
            [
                "docs/links.md:4 link missing.md names no file or directory",
                "docs/links.md:4 link core.md#nope names no heading of docs/core.md",
                "docs/links.md:5 link ../../outside.md leaves the repository",
                "docs/links.md:5 link dup.md#step-2 names no heading of docs/dup.md",
            ],
            report["errors"],
        )
        self.assertEqual(9, report["linkCount"])

    def test_commit_trees_match_ls_tree(self):
        self.write("docs/nested/deeper/é.md", "# Accent\n")
        self.write("a b.txt", "space\n")
        self.commit("docs: nested files")
        git(self.root, "update-index", "--add", "--cacheinfo", f"160000,{self.baseline_commit},vendor/module")
        git(self.root, "commit", "--quiet", "-m", "chore: gitlink")
        repository = ledger.Git(self.root)
        self.addCleanup(repository.close)
        listed = {}
        for entry in filter(None, repository.run("ls-tree", "-r", "-z", "--full-tree", "HEAD").split("\0")):
            meta, _, path = entry.partition("\t")
            if meta.split()[1] == "blob":
                listed[path] = meta.split()[2]
        tree = ledger.CommitTree(repository, self.head())
        self.assertEqual(list(listed.items()), list(tree.blobs.items()))
        self.assertIn("docs/nested/deeper/é.md", tree.blobs)
        self.assertNotIn("vendor/module", tree.blobs)

    def test_a_replay_restored_from_a_checkpoint_reports_what_a_full_replay_reports(self):
        directory = self.checkpoints()
        self.edit("docs/mutation.md", "- Record", "- Name every changed file.\n- Record")
        self.commit("docs: name changed files")
        self.write("logs/run.md", "run\n")
        self.commit("docs(logs): run")
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.commit("docs: drop the push rule")
        self.assertEqual(self.check(migration=False), ledger.coverage(self.root, False, cache=True))
        self.assertEqual(1, len(list(directory.glob("*.json.gz"))))
        self.edit("docs/alpha.md", "- Alpha builds use the nightly cache.\n", "")
        self.migrate()
        self.write("logs/run.md", "run again\n")
        self.commit("docs(logs): run again")
        for migration in (False, True):
            with self.subTest(migration=migration):
                cold = self.check(migration)
                with mock.patch.object(ledger, "CommitTree", wraps=ledger.CommitTree) as trees:
                    warm = ledger.coverage(self.root, migration, cache=True)
                self.assertEqual(cold, warm)
                self.assertTrue(cold["errors"])
                self.assertEqual(3, trees.call_count)

    def test_a_replay_killed_after_a_progress_checkpoint_is_continued(self):
        directory = self.checkpoints()
        self.edit("docs/mutation.md", "- Record", "- Name every changed file.\n- Record")
        self.commit("docs: name changed files")
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.migrate()
        self.edit("docs/mutation.md", "- Name every changed file.", "- Name each changed file.")
        self.commit("docs: reword")
        cold = self.check(migration=False)
        self.assertTrue(cold["errors"])
        follow, calls = ledger.follow_survivors, []

        def killed(*arguments):
            calls.append(arguments)
            if len(calls) == 2:
                raise KeyboardInterrupt
            follow(*arguments)

        with mock.patch.object(ledger.ReplayCache, "SAVE_SECONDS", 0):
            with mock.patch.object(ledger, "follow_survivors", killed), self.assertRaises(KeyboardInterrupt):
                ledger.coverage(self.root, False, cache=True)
            self.assertEqual(1, len(list(directory.glob("*.json.gz"))))
            with mock.patch.object(ledger, "follow_survivors", wraps=follow) as resumed:
                self.assertEqual(cold, ledger.coverage(self.root, False, cache=True))
            self.assertEqual(2, resumed.call_count)

    def test_a_long_replay_keeps_only_its_last_checkpoint(self):
        directory = self.checkpoints()
        for step in range(4):
            self.write("docs/core.md", (self.root / "docs/core.md").read_text(encoding="utf-8") + f"- Step {step} is new.\n")
            self.commit(f"docs: step {step}")
        with mock.patch.object(ledger.ReplayCache, "SAVE_SECONDS", 0):
            report = ledger.coverage(self.root, False, cache=True)
        self.assertEqual(self.check(migration=False), report)
        self.assertEqual(1, len(list(directory.glob("*.json.gz"))))

    def test_a_replay_killed_after_any_commit_continues_with_the_merge_resolutions(self):
        directory = self.checkpoints()
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", PUSH_RULE, "Never push without a review.")
        self.commit("docs: reword the push rule")
        self.edit("docs/core.md", "Never push without a review.", "Never push without a recorded review.")
        self.commit("docs: apply the review note to the push rule")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/core.md", PUSH_RULE, "Never push without two reviews.")
        self.commit("docs: narrow the push rule")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        self.edit("docs/mutation.md", "- Record", "- Name every changed file.\n- Record")
        self.commit("docs: name changed files")
        cold, stops = self.resume_after_every_save(directory)
        self.assertEqual([], cold["errors"])
        self.assertEqual(1, len(cold["warnings"]))
        self.assertIn("was dropped by merge", cold["warnings"][0])
        self.assertGreater(stops, 2)

    def test_a_replay_killed_after_any_commit_continues_with_the_migration_errors(self):
        directory = self.checkpoints()
        recorded = "Never push without a recorded review."
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        self.edit("docs/core.md", "- Never push without two reviews.\n", f"- Never push without two reviews.\n- {recorded}\n")
        self.commit("docs: restore the recorded review rule")
        self.edit("docs/core.md", f"- {recorded}\n", "")
        self.migrate()
        cold, stops = self.resume_after_every_save(directory)
        self.assertTrue(cold["errors"])
        self.assertGreater(stops, 4)

    def test_a_progress_checkpoint_of_another_run_is_kept(self):
        directory = self.checkpoints()
        first, second = (ledger.ReplayCache(ledger.Git(self.root), BASELINE, self.baseline_commit) for _ in range(2))
        first.save("a", {})
        second.save("a", {})
        second.save("b", {})
        second.save("b", {})
        self.assertEqual(["a.json.gz", "b.json.gz"], sorted(path.name for path in directory.iterdir()))
        second.save("c", {})
        self.assertEqual(["a.json.gz", "c.json.gz"], sorted(path.name for path in directory.iterdir()))

    def test_a_changed_module_changes_the_checkpoint_key_and_an_unrelated_script_does_not(self):
        def seed() -> bytes:
            return ledger.ReplayCache(ledger.Git(self.root), BASELINE, self.baseline_commit).seed

        with tempfile.TemporaryDirectory() as name:
            entry = Path(name).resolve() / "instruction_rule_ledger.py"
            for file in ledger.code_files(Path(ledger.__file__).resolve()):
                shutil.copy(file, entry.parent)
            original = seed()
            with mock.patch.object(ledger, "__file__", str(entry)):
                self.assertEqual(original, seed())
                (entry.parent / "unrelated.py").write_text("value = 1\n", encoding="utf-8")
                self.assertEqual(original, seed())
                for module in ("script_helpers.py", "repository_identity.py"):
                    with self.subTest(module=module):
                        content = (entry.parent / module).read_bytes()
                        (entry.parent / module).write_bytes(content + b"\n")
                        self.assertNotEqual(original, seed())
                        (entry.parent / module).write_bytes(content)

    def test_the_checkpoint_key_follows_the_imported_modules_only(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            files = {
                "entry.py": "import json\nimport direct\n",
                "direct.py": "def late():\n    from nested import value\n    return value\n",
                "nested.py": "import entry\nvalue = 1\n",
                "unrelated.py": "import entry\n",
            }
            for file, content in files.items():
                (directory / file).write_text(content, encoding="utf-8")
            self.assertEqual(
                ["direct.py", "entry.py", "nested.py"],
                [file.name for file in ledger.code_files(directory / "entry.py")],
            )

    def test_the_checkpoint_key_covers_every_loaded_module_of_the_scripts_directory(self):
        code = (
            "import sys; from pathlib import Path; import instruction_rule_ledger as ledger; "
            "home = Path(ledger.__file__).resolve().parent; "
            "files = {Path(m.__file__).resolve() for m in list(sys.modules.values()) if getattr(m, '__file__', None)}; "
            "print(sorted(f.name for f in files if f.parent == home and f not in ledger.code_files(Path(ledger.__file__).resolve())))"
        )
        loaded = subprocess.run(
            [sys.executable, "-c", code], cwd=Path(ledger.__file__).resolve().parent, capture_output=True, text=True, check=True,
        )
        self.assertEqual("[]", loaded.stdout.strip())

    def test_a_changed_registry_file_gives_each_tree_its_own_registry(self):
        first = self.head()
        budget = json.loads((self.root / ledger.BUDGET_PATH).read_text(encoding="utf-8"))
        budget["modeSets"] = budget["modeSets"][:-1]
        self.write(ledger.BUDGET_PATH, json.dumps(budget))
        self.commit("docs: fewer mode sets")
        book = ledger.Ledger(self.root)
        self.addCleanup(book.close)
        before, after, again = (
            book.registry(ledger.CommitTree(book.git, commit), None) for commit in (first, self.head(), first)
        )
        self.assertIs(before, again)
        self.assertEqual(before["modeSets"][:-1], after["modeSets"])
        self.assertNotEqual(before["universe"], after["universe"])

    def test_a_checkpoint_of_other_code_or_another_history_is_not_restored(self):
        directory = self.checkpoints()
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.commit("docs: drop the push rule")
        first = self.head()
        self.edit("docs/mutation.md", "- Record", "- Name every changed file.\n- Record")
        self.commit("docs: name changed files")
        ledger.coverage(self.root, False, cache=True)
        self.poison(directory)
        cold = self.check(migration=False)
        self.assertEqual(["poisoned"], ledger.coverage(self.root, False, cache=True)["errors"])
        with mock.patch.object(ledger.sys, "version", "another interpreter"):
            self.assertEqual(cold, ledger.coverage(self.root, False, cache=True))
        registry = self.root / "aliases.json"
        registry.write_text('{"schemaVersion": 1, "transfers": []}\n', encoding="utf-8")
        with mock.patch.object(ledger, "REGISTRY_PATH", registry):
            self.assertEqual(cold, ledger.coverage(self.root, False, cache=True))
        self.write("logs/run.md", "run\n")
        self.commit("docs(logs): run")
        self.assertEqual(["poisoned"], ledger.coverage(self.root, False, cache=True)["errors"])
        git(self.root, "reset", "--quiet", "--hard", first)
        self.edit("docs/mutation.md", "- Record", "- Name each changed file.\n- Record")
        self.commit("docs: name changed files")
        self.assertEqual(self.check(migration=False), ledger.coverage(self.root, False, cache=True))
        for path in directory.glob("*.json.gz"):
            path.write_bytes(b"not gzip")
        self.assertEqual(self.check(migration=False), ledger.coverage(self.root, False, cache=True))
        for path in directory.glob("*.json.gz"):
            path.write_bytes(gzip.compress(b"{}")[:10] + b"\xff" * 8)
        self.assertEqual(self.check(migration=False), ledger.coverage(self.root, False, cache=True))

    def test_a_later_pull_request_resumes_from_a_kept_checkpoint(self):
        directory = self.checkpoints()
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.migrate()
        for name in ("one", "two"):
            self.write(f"{name}.txt", f"{name}\n")
            self.commit(f"docs: {name}")
        base, said = self.head(), []
        with mock.patch.object(ledger.ReplayCache, "KEPT_STEP", 2):
            self.check_out_pull_request_merge(base, "first")
            ledger.coverage(self.root, False, cache=True, log=said.append)
            self.check_out_pull_request_merge(base, "second")
            report = ledger.coverage(self.root, False, cache=True, log=said.append)
        self.assertEqual(self.check(migration=False), report)
        self.assertTrue(report["errors"])
        self.assertEqual(["replaying 6 of 6", "replaying 4 of 6"], [line.split(" commits")[0] for line in said])
        self.assertEqual(5, len(list(directory.glob("*.json.gz"))))

    def test_kept_checkpoints_are_the_last_multiples_of_the_step(self):
        cache = ledger.ReplayCache(ledger.Git(self.root), BASELINE, self.baseline_commit)
        for total, expected in ((0, set()), (199, set()), (200, {200}), (5642, {4800, 5000, 5200, 5400, 5600})):
            with self.subTest(total=total):
                self.assertEqual(expected, cache.kept(total))

    def test_a_restored_replay_keeps_its_shorter_checkpoints_in_use(self):
        directory = self.checkpoints()
        for step in range(3):
            self.write(f"{step}.txt", "text\n")
            self.commit(f"docs: step {step}")
        with mock.patch.object(ledger.ReplayCache, "KEPT_STEP", 1):
            ledger.coverage(self.root, False, cache=True)
            for path in directory.glob("*.json.gz"):
                os.utime(path, (1, 1))
            ledger.coverage(self.root, False, cache=True)
        times = [path.stat().st_mtime for path in directory.glob("*.json.gz")]
        self.assertEqual(3, len(times))
        self.assertGreater(min(times), 1)

    def test_later_replays_do_not_push_out_a_kept_checkpoint(self):
        directory = self.checkpoints()
        with mock.patch.multiple(ledger.ReplayCache, KEEP=3, KEPT=1, KEPT_STEP=4):
            for step in range(7):
                self.write(f"{step}.txt", "text\n")
                self.commit(f"docs: step {step}")
                if step >= 3:
                    ledger.coverage(self.root, False, cache=True)
        repository = ledger.Git(self.root)
        self.addCleanup(repository.close)
        commits, _ = ledger.history(repository, self.baseline_commit)
        names = ledger.ReplayCache(repository, BASELINE, self.baseline_commit).names([commit["sha"] for commit in commits])
        saved = {path.name.partition(".")[0] for path in directory.glob("*.json.gz")}
        self.assertEqual([4, 6, 7], [count for count, name in enumerate(names) if name in saved])

    def test_a_replay_with_caches_of_one_entry_reports_what_a_full_replay_reports(self):
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        self.edit("docs/mutation.md", "- Record", "- Name every changed file.\n- Record")
        self.commit("docs: name changed files")
        cold = self.check(migration=False)
        with mock.patch.object(ledger.Ledger, "MODELS", 1), mock.patch.object(ledger.Ledger, "UNITS", 1):
            with mock.patch.object(ledger.Git, "TREES", 1), mock.patch.object(ledger.Git, "LISTINGS", 1):
                self.assertEqual(cold, self.check(migration=False))


if __name__ == "__main__":
    unittest.main()
