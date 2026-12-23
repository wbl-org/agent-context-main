from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import yaml

from scripts.tests.support import load_module


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "agent_context_release.py"
WORKFLOW = ROOT / ".github" / "workflows" / "publish-agent-context-release.yml"
sys.path.insert(0, str(ROOT / "scripts"))


release = load_module("agent_context_release", SCRIPT)


class TemporaryRepository:
    def __init__(self, root: Path):
        self.root = root
        self.counter = 0
        self.git("init", "--quiet", "--initial-branch=main")
        self.git("config", "user.name", "Release Test")
        self.git("config", "user.email", "release-test@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "tag.gpgsign", "false")
        self.git("config", "core.autocrlf", "false")

    def git(self, *args: str) -> str:
        completed = subprocess.run(
            ["git", "-C", str(self.root), *args],
            check=True,
            capture_output=True,
            encoding="utf-8",
        )
        return completed.stdout.strip()

    def commit(self, message: str, *paths: str) -> str:
        for relative in paths or ("docs/readme.md",):
            self.counter += 1
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"change {self.counter}\n", encoding="utf-8")
            self.git("add", "--", relative)
        self.git("commit", "--quiet", "-m", message)
        return self.git("rev-parse", "HEAD")

    def tag(self, name: str, revision: str = "HEAD", *, annotated: bool = False) -> None:
        if annotated:
            self.git("tag", "-a", name, "-m", name, revision)
        else:
            self.git("tag", name, revision)

    def plan(self, target: str = "HEAD") -> dict:
        return release.build_plan(self.root, target)


class ReleasePlannerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.repo = TemporaryRepository(Path(self.tempdir.name).resolve())
        self.base = self.repo.commit("chore: bootstrap repository")

    def tearDown(self):
        self.tempdir.cleanup()

    def released_repository(self, version: str = "v1.0.0") -> str:
        self.repo.tag(version)
        return self.base

    def test_first_release_is_v1_0_0_on_the_target_commit(self):
        head = self.repo.commit("feat: add governance")
        plan = self.repo.plan()
        self.assertTrue(plan["release"])
        self.assertEqual(plan["reason"], "initial-release")
        self.assertEqual(plan["bump"], "initial")
        self.assertEqual(plan["tag"], "v1.0.0")
        self.assertEqual(plan["version"], "1.0.0")
        self.assertEqual(plan["targetSha"], head)
        self.assertTrue(plan["latest"])
        self.assertIsNone(plan["previousTag"])
        self.assertEqual(plan["commits"], [])
        self.assertIn("Initial Agent Context release", release.render_notes(plan))

    def test_a_message_holding_record_and_unit_separators_is_read_whole(self):
        self.released_repository()
        sha = self.repo.commit("feat: add thing\n\nbody\x1etext\x1fmore", "docs/a.md", "docs/b.md")
        self.repo.commit("fix: correct resolver path")
        commits, ignored = release.unreleased_commits(self.repo.root, self.base, "HEAD")
        self.assertEqual([(commit["type"], commit["sha"] == sha) for commit in commits], [("feat", True), ("fix", False)])
        self.assertEqual(ignored, 0)

    def test_fix_docs_and_other_types_increment_the_patch_version(self):
        self.released_repository()
        self.repo.commit("fix: correct resolver path")
        self.repo.commit("docs(protocol): clarify stage 8")
        self.repo.commit("chore: tidy manifest")
        plan = self.repo.plan()
        self.assertEqual(plan["reason"], "release")
        self.assertEqual(plan["bump"], "patch")
        self.assertEqual(plan["tag"], "v1.0.1")
        self.assertEqual(plan["previousTag"], "v1.0.0")
        self.assertEqual([commit["type"] for commit in plan["commits"]], ["fix", "docs", "chore"])

    def test_feat_increments_minor_and_resets_patch(self):
        self.released_repository("v1.2.3")
        self.repo.commit("fix: small correction")
        self.repo.commit("feat(setup): add release workflow")
        plan = self.repo.plan()
        self.assertEqual(plan["bump"], "minor")
        self.assertEqual(plan["tag"], "v1.3.0")
        self.assertEqual(plan["commits"][1]["scope"], "setup")

    def test_breaking_marker_increments_major_and_resets_minor_and_patch(self):
        self.released_repository("v1.2.3")
        self.repo.commit("feat: add option")
        self.repo.commit("refactor(routing)!: replace route registry schema")
        plan = self.repo.plan()
        self.assertEqual(plan["bump"], "major")
        self.assertEqual(plan["tag"], "v2.0.0")
        self.assertTrue(plan["commits"][1]["breaking"])

    def test_breaking_change_footer_increments_major(self):
        self.released_repository()
        self.repo.commit("docs: rewrite protocol\n\nBREAKING CHANGE: stage numbering changed")
        plan = self.repo.plan()
        self.assertEqual(plan["bump"], "major")
        self.assertEqual(plan["tag"], "v2.0.0")

    def test_breaking_word_inside_a_body_sentence_is_not_a_footer(self):
        self.released_repository()
        self.repo.commit("docs: explain policy\n\nThis is not a BREAKING CHANGE: just prose")
        self.assertEqual(self.repo.plan()["bump"], "patch")

    def test_non_conventional_subject_on_a_non_log_path_is_a_patch(self):
        self.released_repository()
        self.repo.commit("move presentation details", "docs/presentations/deck.md")
        plan = self.repo.plan()
        self.assertEqual(plan["bump"], "patch")
        self.assertIsNone(plan["commits"][0]["type"])
        self.assertIn("## Other changes\n\n- move presentation details", release.render_notes(plan))

    def test_log_only_changes_do_not_create_a_release(self):
        self.released_repository()
        self.repo.commit("feat: record run", "logs/Development/example/runs/run.json")
        self.repo.commit("Prune oldest review log", "logs/PR_Reviewer/review.md")
        plan = self.repo.plan()
        self.assertFalse(plan["release"])
        self.assertEqual(plan["reason"], "no-release-relevant-changes")
        self.assertEqual(plan["ignoredLogOnlyCommitCount"], 2)
        self.assertEqual(plan["commits"], [])
        with self.assertRaises(release.ReleaseError):
            release.render_notes(plan)

    def test_log_only_commits_do_not_raise_the_level_or_appear_in_notes(self):
        self.released_repository()
        self.repo.commit("feat!: log-only breaking subject", "logs/Development/example/plan.md")
        self.repo.commit("fix: correct setup", "setup/README.md")
        plan = self.repo.plan()
        self.assertEqual(plan["bump"], "patch")
        self.assertEqual(plan["tag"], "v1.0.1")
        self.assertEqual([commit["subject"] for commit in plan["commits"]], ["fix: correct setup"])
        notes = release.render_notes(plan)
        self.assertNotIn("log-only breaking subject", notes)
        self.assertIn("1 log-only commit(s) are not listed.", notes)

    def test_commit_touching_logs_and_other_paths_is_release_relevant(self):
        self.released_repository()
        self.repo.commit("docs: update protocol and log", "docs/protocol.md", "logs/Development/run.json")
        self.assertEqual(self.repo.plan()["bump"], "patch")

    def test_moving_a_file_out_of_logs_is_release_relevant(self):
        self.repo.commit("docs: add log note", "logs/notes.md")
        self.repo.tag("v1.0.0")
        self.repo.git("mv", "logs/notes.md", "docs/notes.md")
        self.repo.git("commit", "--quiet", "-m", "docs: promote note")
        plan = self.repo.plan()
        self.assertTrue(plan["release"])
        self.assertEqual(plan["tag"], "v1.0.1")

    def test_merge_commits_are_skipped_but_merged_commits_are_classified(self):
        self.released_repository()
        self.repo.git("checkout", "--quiet", "-b", "topic")
        self.repo.commit("feat: topic feature", "docs/topic.md")
        self.repo.git("checkout", "--quiet", "main")
        self.repo.commit("fix: main fix", "docs/main.md")
        self.repo.git("merge", "--quiet", "--no-ff", "-m", "Merge branch 'topic'", "topic")
        plan = self.repo.plan()
        self.assertEqual(plan["bump"], "minor")
        self.assertEqual(
            sorted(commit["subject"] for commit in plan["commits"]),
            ["feat: topic feature", "fix: main fix"],
        )

    def merge_pull_request(self, subject: str, path: str, number: int = 7) -> None:
        self.repo.git("checkout", "--quiet", "-b", f"pr-{number}")
        self.repo.commit(subject, path)
        self.repo.git("checkout", "--quiet", "main")
        self.repo.git("merge", "--quiet", "--no-ff", "-m", f"Merge pull request #{number} from org/pr-{number}", f"pr-{number}")

    def test_a_pull_request_merge_of_a_fix_is_a_minor_release(self):
        self.released_repository()
        self.merge_pull_request("fix: correct resolver path", "docs/fix.md")
        plan = self.repo.plan()
        self.assertEqual((plan["bump"], plan["tag"]), ("minor", "v1.1.0"))
        self.assertEqual(len(plan["pullRequestMerges"]), 1)
        self.assertIn("it merges pull requests", release.render_notes(plan))

    def test_a_direct_push_of_a_fix_stays_a_patch(self):
        self.released_repository()
        self.repo.commit("fix: correct resolver path")
        plan = self.repo.plan()
        self.assertEqual((plan["bump"], plan["tag"], plan["pullRequestMerges"]), ("patch", "v1.0.1", []))

    def test_a_branch_merge_that_is_not_a_pull_request_stays_a_patch(self):
        self.released_repository()
        self.repo.git("checkout", "--quiet", "-b", "topic")
        self.repo.commit("fix: topic fix", "docs/topic.md")
        self.repo.git("checkout", "--quiet", "main")
        self.repo.git("merge", "--quiet", "--no-ff", "-m", "Merge branch 'topic'", "topic")
        self.assertEqual(self.repo.plan()["bump"], "patch")

    def test_a_log_only_pull_request_merge_is_not_a_release(self):
        self.released_repository()
        self.merge_pull_request("docs: record run", "logs/Development/run.json")
        plan = self.repo.plan()
        self.assertFalse(plan["release"])

    def test_a_breaking_pull_request_merge_is_major(self):
        self.released_repository()
        self.merge_pull_request("fix!: replace contract", "docs/contract.md")
        self.assertEqual(self.repo.plan()["tag"], "v2.0.0")

    def test_a_pull_request_merge_after_the_budget_is_spent_consolidates(self):
        self.released_repository()
        self.repo.commit("feat: add a skill", ".agents/skills/one/SKILL.md")
        self.repo.tag("v1.30.0")
        self.merge_pull_request("fix: correct the skill", ".agents/skills/one/SKILL.md")
        plan = self.repo.plan()
        self.assertEqual((plan["bump"], plan["tag"], plan["consolidation"]), ("major", "v2.0.0", True))

    def test_highest_existing_version_is_the_previous_release(self):
        self.repo.tag("v1.0.0")
        self.repo.commit("fix: first")
        self.repo.tag("v1.0.1", annotated=True)
        self.repo.commit("fix: second")
        plan = self.repo.plan()
        self.assertEqual(plan["previousTag"], "v1.0.1")
        self.assertEqual(plan["tag"], "v1.0.2")
        self.assertEqual([commit["subject"] for commit in plan["commits"]], ["fix: second"])

    def test_non_release_tag_names_are_ignored(self):
        self.repo.tag("v1")
        self.repo.tag("v01.0.0")
        self.repo.tag("release-2.0.0")
        self.repo.tag("v2.0.0-rc.1")
        plan = self.repo.plan()
        self.assertEqual(plan["reason"], "initial-release")
        self.assertEqual(plan["tag"], "v1.0.0")

    def test_existing_tag_on_target_is_reused_for_idempotent_reruns(self):
        self.repo.tag("v1.0.0")
        head = self.repo.commit("feat: new capability")
        self.repo.tag("v1.1.0", annotated=True)
        plan = self.repo.plan()
        self.assertTrue(plan["release"])
        self.assertTrue(plan["tagExists"])
        self.assertEqual(plan["reason"], "tag-exists")
        self.assertEqual(plan["tag"], "v1.1.0")
        self.assertEqual(plan["previousTag"], "v1.0.0")
        self.assertEqual(plan["bump"], "minor")
        self.assertEqual(plan["targetSha"], head)
        self.assertTrue(plan["latest"])

    def test_existing_initial_tag_on_target_has_initial_notes(self):
        self.repo.tag("v1.0.0")
        plan = self.repo.plan()
        self.assertTrue(plan["tagExists"])
        self.assertEqual(plan["bump"], "initial")
        self.assertIn("Initial Agent Context release", release.render_notes(plan))

    def test_target_behind_the_latest_release_is_superseded(self):
        self.repo.tag("v1.0.0")
        older = self.repo.commit("fix: older")
        self.repo.commit("fix: newer")
        self.repo.tag("v1.0.1")
        plan = self.repo.plan(older)
        self.assertFalse(plan["release"])
        self.assertEqual(plan["reason"], "superseded")
        self.assertEqual(plan["previousTag"], "v1.0.1")

    def test_diverged_history_fails_closed(self):
        self.repo.git("checkout", "--quiet", "-b", "side")
        self.repo.commit("fix: side change", "docs/side.md")
        self.repo.tag("v1.0.0")
        self.repo.git("checkout", "--quiet", "main")
        self.repo.commit("fix: main change", "docs/main.md")
        with self.assertRaisesRegex(release.ReleaseError, "diverged"):
            self.repo.plan()

    def test_unknown_revision_fails_closed(self):
        with self.assertRaises(release.ReleaseError):
            self.repo.plan("does-not-exist")

    def test_minor_release_reports_its_cost_in_the_series_budget(self):
        self.released_repository()
        self.repo.commit("feat: add a skill", ".agents/skills/new/SKILL.md")
        plan = self.repo.plan()
        self.assertEqual((plan["bump"], plan["tag"], plan["consolidation"]), ("minor", "v1.1.0", False))
        self.assertEqual(
            {key: plan["minorBudget"][key] for key in ("series", "limit", "used", "cost", "releases")},
            {"series": "1.x", "limit": 30, "used": 0, "cost": 1, "releases": ["v1.0.0"]},
        )

    def test_feature_changing_a_structural_component_costs_two_points(self):
        cases = {
            "scripts/tool.py": 2,
            ".github/workflows/check.yml": 2,
            "setup/claude-local/setup.ps1": 2,
            ".agents/routing.json": 2,
            "claude-mods/shell-guard/index.js": 2,
            "scripts/tests/test_tool.py": 1,
            "docs/guide.md": 1,
            ".agents/skills/new/SKILL.md": 1,
        }
        self.released_repository()
        for path, cost in cases.items():
            with self.subTest(path=path):
                self.repo.git("reset", "--quiet", "--hard", self.base)
                self.repo.commit("feat: change a component", path)
                self.assertEqual(self.repo.plan()["minorBudget"]["cost"], cost)

    def test_structural_fix_does_not_make_a_content_feature_structural(self):
        self.released_repository()
        self.repo.commit("fix: correct a script", "scripts/tool.py")
        self.repo.commit("feat: add a skill", ".agents/skills/new/SKILL.md")
        self.assertEqual(self.repo.plan()["minorBudget"]["cost"], 1)

    def test_tagged_minor_releases_are_charged_by_their_features(self):
        self.released_repository()
        self.repo.commit("feat: add a script", "scripts/tool.py")
        self.repo.tag("v1.1.0")
        self.repo.commit("fix: correct the script", "scripts/tool.py")
        self.repo.tag("v1.1.1")
        self.repo.commit("feat: add a skill", ".agents/skills/new/SKILL.md")
        self.repo.tag("v1.2.0")
        self.repo.commit("feat: add a guide", "docs/guide.md")
        budget = self.repo.plan()["minorBudget"]
        self.assertEqual(budget["minorReleases"], [{"tag": "v1.1.0", "cost": 2}, {"tag": "v1.2.0", "cost": 1}])
        self.assertEqual((budget["used"], budget["cost"]), (3, 1))
        self.assertEqual(budget["releases"], ["v1.0.0", "v1.1.0", "v1.1.1", "v1.2.0"])

    def test_content_series_holds_thirty_minor_releases(self):
        self.released_repository()
        self.repo.commit("feat: add a skill", ".agents/skills/one/SKILL.md")
        self.repo.tag("v1.29.0")
        self.repo.commit("feat: add another skill", ".agents/skills/two/SKILL.md")
        plan = self.repo.plan()
        self.assertEqual((plan["tag"], plan["consolidation"]), ("v1.30.0", False))
        self.assertEqual(plan["minorBudget"]["used"] + plan["minorBudget"]["cost"], 30)
        self.repo.tag("v1.30.0")
        self.repo.commit("feat: add a third skill", ".agents/skills/three/SKILL.md")
        plan = self.repo.plan()
        self.assertEqual((plan["bump"], plan["tag"], plan["consolidation"]), ("major", "v2.0.0", True))
        self.assertEqual((plan["minorBudget"]["used"], plan["minorBudget"]["cost"]), (30, 1))

    def test_structural_series_holds_fifteen_minor_releases(self):
        self.released_repository()
        for minor in range(1, 15):
            self.repo.commit(f"feat: add script {minor}", f"scripts/tool_{minor}.py")
            self.repo.tag(f"v1.{minor}.0")
        self.repo.commit("feat: add script 15", "scripts/tool_15.py")
        plan = self.repo.plan()
        self.assertEqual((plan["tag"], plan["consolidation"]), ("v1.15.0", False))
        self.repo.tag("v1.15.0")
        self.repo.commit("feat: add a guide", "docs/guide.md")
        plan = self.repo.plan()
        self.assertEqual((plan["tag"], plan["consolidation"]), ("v2.0.0", True))
        self.assertEqual(plan["minorBudget"]["used"], 30)

    def test_fixes_stay_patches_once_the_budget_is_spent(self):
        self.released_repository()
        self.repo.commit("feat: add a skill", ".agents/skills/one/SKILL.md")
        self.repo.tag("v1.30.0")
        self.repo.commit("fix: correct the skill", ".agents/skills/one/SKILL.md")
        plan = self.repo.plan()
        self.assertEqual((plan["bump"], plan["tag"], plan["consolidation"]), ("patch", "v1.30.1", False))
        self.assertEqual(plan["minorBudget"]["cost"], 0)

    def test_breaking_change_is_a_plain_major_release_without_budget(self):
        self.released_repository()
        self.repo.commit("feat: add a skill", ".agents/skills/one/SKILL.md")
        self.repo.tag("v1.30.0")
        self.repo.commit("feat!: replace the skill contract", ".agents/skills/one/SKILL.md")
        plan = self.repo.plan()
        self.assertEqual((plan["tag"], plan["consolidation"], plan["minorBudget"]), ("v2.0.0", False, None))

    def consolidated_repository(self) -> None:
        self.released_repository()
        self.repo.commit("feat: add a skill", ".agents/skills/one/SKILL.md")
        self.repo.tag("v1.30.0")
        self.repo.commit("fix: correct the skill", ".agents/skills/one/SKILL.md")
        self.repo.tag("v1.30.1")
        self.repo.commit("feat(setup): add a setup option", "setup/README.md")
        self.repo.commit("fix: correct a guide", "docs/guide.md")

    def test_rerun_of_a_consolidating_release_keeps_its_level(self):
        self.consolidated_repository()
        self.repo.tag("v2.0.0")
        plan = self.repo.plan()
        self.assertEqual((plan["reason"], plan["bump"], plan["consolidation"]), ("tag-exists", "major", True))
        self.assertEqual((plan["minorBudget"]["used"], plan["minorBudget"]["cost"]), (30, 2))

    def test_rerun_of_a_tag_from_before_the_budget_keeps_its_minor_level(self):
        self.released_repository()
        self.repo.commit("feat: add a skill", ".agents/skills/one/SKILL.md")
        self.repo.tag("v1.40.0")
        self.repo.commit("feat: add another skill", ".agents/skills/two/SKILL.md")
        self.repo.tag("v1.41.0")
        plan = self.repo.plan()
        self.assertEqual((plan["bump"], plan["consolidation"]), ("minor", False))

    def test_consolidating_release_notes_explain_the_level_and_recap_the_series(self):
        self.consolidated_repository()
        notes = release.render_notes(self.repo.plan(), "wbl-org/agent-context", self.repo.root)
        headings = [line for line in notes.splitlines() if line.startswith("## ")]
        self.assertEqual(
            headings,
            ["## Summary", "## Features", "## Fixes", "## Changed components", "## Consolidated series", "## Upgrade"],
        )
        self.assertIn(
            "Agent Context v2.0.0 is a consolidating major release: its features close the 1.x series and open a new "
            "major series instead of another minor release.",
            notes,
        )
        self.assertIn("It contains no breaking change: updating needs no migration.", notes)
        self.assertIn("It groups 2 changes: 1 feature and 1 fix.", notes)
        self.assertIn("- **setup:** add a setup option ([`", notes)
        self.assertIn(
            "This release closes the 1.x series: 3 releases from `v1.0.0` to `v1.30.1`, including 30 minor releases.",
            notes,
        )
        self.assertIn("- Minor releases: `v1.30.0`\n", notes)
        self.assertIn("compare/v1.0.0...v2.0.0", notes)
        self.assertIn("this release changes setup.", notes)
        self.assert_budget_not_mentioned(notes)

    def test_series_comparison_starts_at_the_release_before_the_series(self):
        self.released_repository()
        self.repo.commit("feat!: replace the contract", "docs/contract.md")
        self.repo.tag("v2.0.0")
        self.repo.commit("feat: add a skill", ".agents/skills/one/SKILL.md")
        self.repo.tag("v2.30.0")
        self.repo.commit("feat: add another skill", ".agents/skills/two/SKILL.md")
        plan = self.repo.plan()
        self.assertEqual((plan["tag"], plan["minorBudget"]["seriesBase"]), ("v3.0.0", "v1.0.0"))
        notes = release.render_notes(plan, "wbl-org/agent-context")
        self.assertIn("- Every change of the series: https://github.com/wbl-org/agent-context/compare/v1.0.0...v3.0.0", notes)

    def test_breaking_change_notes_lead_with_the_required_action(self):
        self.released_repository()
        self.repo.commit(
            "refactor(routing)!: rename the route registry\n\n"
            "BREAKING CHANGE: point callers at routes.json\ninstead of routing.json.\n"
            "Co-Authored-By: Example <example@example.invalid>",
            ".agents/routing.json",
        )
        self.repo.commit("perf!: drop the legacy cache", "scripts/cache.py")
        plan = self.repo.plan()
        self.assertEqual(plan["commits"][0]["breakingNote"], "point callers at routes.json instead of routing.json.")
        notes = release.render_notes(plan, "wbl-org/agent-context", self.repo.root)
        self.assertIn("is a major release: it contains breaking changes.", notes)
        self.assertIn("- **refactor(routing):** rename the route registry ([`", notes)
        self.assertIn("  - Action required: point callers at routes.json instead of routing.json.\n", notes)
        self.assertIn("  - Action required: not described in the commit message; read the commit before updating.", notes)
        self.assertIn("- Apply the required action of each breaking change", notes)
        self.assert_budget_not_mentioned(notes)

    def assert_budget_not_mentioned(self, notes: str) -> None:
        self.assertNotIn("budget", notes.lower())
        self.assertNotRegex(notes, r"\d+ points?\b")

    def test_minor_and_patch_notes_report_the_upgrade_without_the_budget(self):
        self.released_repository()
        self.repo.commit("fix: correct a guide", "docs/guide.md")
        self.repo.commit("feat: add a template", "templates/new.md")
        notes = release.render_notes(self.repo.plan(), "wbl-org/agent-context", self.repo.root)
        self.assertIn("Agent Context v1.1.0 is a minor release: it adds features and stays compatible with v1.0.0.", notes)
        self.assert_budget_not_mentioned(notes)
        self.assertIn("- Local agents: fast-forward the Agent Context checkout; no setup rerun is needed.", notes)
        self.assertIn("- Archive: `agent-context-v1.1.0.zip` is attached to this release.", notes)
        self.repo.git("reset", "--quiet", "--hard", "HEAD~1")
        notes = release.render_notes(self.repo.plan(), "wbl-org/agent-context", self.repo.root)
        self.assertIn("is a patch release: it fixes or maintains existing behavior", notes)
        self.assert_budget_not_mentioned(notes)

    def test_notes_group_commits_by_type_and_link_the_comparison(self):
        self.released_repository()
        self.repo.commit("docs: explain releases")
        self.repo.commit("fix: correct planner")
        self.repo.commit("feat: add planner")
        self.repo.commit("ci: add workflow")
        self.repo.commit("perf!: drop legacy cache")
        plan = self.repo.plan()
        notes = release.render_notes(plan, "wbl-org/agent-context")
        headings = [line for line in notes.splitlines() if line.startswith("## ")]
        self.assertEqual(
            headings,
            [
                "## Summary", "## Breaking changes", "## Features", "## Fixes",
                "## Documentation", "## Other changes", "## Upgrade",
            ],
        )
        self.assertEqual(notes.count("drop legacy cache"), 1)
        self.assertIn("- **perf:** drop legacy cache ([`", notes)
        self.assertIn("- **ci:** add workflow ([`", notes)
        self.assertIn("- add planner ([`", notes)
        self.assertIn(
            "It groups 5 changes: 1 breaking change, 1 feature, 1 fix, 1 documentation change and 1 other change.",
            notes,
        )
        self.assertIn(f"Source commit: `{plan['targetSha']}`", notes)
        self.assertIn(
            "Full changelog: https://github.com/wbl-org/agent-context/compare/v1.0.0...v2.0.0",
            notes,
        )

    def test_notes_list_added_modified_and_removed_components_after_the_commits(self):
        self.repo.commit("chore: seed components", ".agents/skills/old/SKILL.md", ".agents/skills/kept/SKILL.md", "scripts/tool.py")
        self.released_repository_at_head()
        self.repo.commit("feat: add a skill", ".agents/skills/new/SKILL.md", ".agents/skills/new/references/guide.md")
        self.repo.commit("fix: change a skill and a script", ".agents/skills/kept/SKILL.md", "scripts/tool.py")
        self.repo.commit("docs: record a run", "logs/run.json")
        self.repo.git("rm", "--quiet", "-r", ".agents/skills/old")
        self.repo.git("commit", "--quiet", "-m", "refactor: remove a skill")
        notes = release.render_notes(self.repo.plan(), "wbl-org/agent-context", self.repo.root)
        self.assertIn(
            "## Changed components\n\n"
            "### Added\n\n- Skills: `new`\n\n"
            "### Modified\n\n- Skills: `kept`\n- Scripts: `tool.py`\n\n"
            "### Removed\n\n- Skills: `old`\n\n"
            "## Upgrade\n",
            notes,
        )
        self.assertLess(notes.index("## Features"), notes.index("## Changed components"))
        self.assertIn("this release changes skills.", notes)
        self.assertNotIn("run.json", notes)

    def test_notes_without_the_repository_list_no_components(self):
        self.released_repository()
        self.repo.commit("feat: add a skill", ".agents/skills/new/SKILL.md")
        notes = release.render_notes(self.repo.plan())
        self.assertTrue(notes.startswith("## Summary\n"))
        self.assertNotIn("## Changed components", notes)
        self.assertIn("(`setup/README.md`) when the release changes skills, Claude mods, setup or registries.", notes)
        self.assertIn("- add a skill (`", notes)

    def test_components_are_named_by_their_kind_and_name(self):
        cases = {
            ".agents/skills/yeet/scripts/run.py": ("Skills", "yeet"),
            ".agents/skill-evals/yeet/evals.json": ("Skill evaluations", "yeet"),
            ".agents/repository/agent-context/scope.md": ("Repository contexts", "agent-context"),
            ".agents/routing.json": ("Registries", "routing.json"),
            "claude-mods/shell-guard/index.js": ("Claude mods", "shell-guard"),
            "setup/README.md": ("Setup", "README.md"),
            "setup/claude-local/setup.ps1": ("Setup", "claude-local"),
            "scripts/tests/test_x.py": ("Tests", "test_x.py"),
            "scripts/x.py": ("Scripts", "x.py"),
            ".github/workflows/check.yml": ("Workflows", "check.yml"),
            ".github/dependabot.yml": ("GitHub", "dependabot.yml"),
            "docs/runtime-profiles/claude-local.md": ("Documentation", "runtime-profiles/claude-local.md"),
            "orchestrator/broker.py": ("Other", "orchestrator/"),
            "README.md": ("Other", "README.md"),
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(release.component_of(path), expected)

    def released_repository_at_head(self, version: str = "v1.0.0") -> None:
        self.repo.tag(version)

    def test_command_line_writes_plan_and_notes(self):
        self.released_repository()
        self.repo.commit("fix: correct planner")
        output = self.repo.root / "plan.json"
        notes = self.repo.root / "notes.md"
        completed = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--repository-root",
                str(self.repo.root),
                "--repository",
                "wbl-org/agent-context",
                "--output",
                str(output),
                "--notes-output",
                str(notes),
            ],
            check=True,
            capture_output=True,
            encoding="utf-8",
        )
        written = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(completed.stdout), written)
        self.assertEqual(written["tag"], "v1.0.1")
        self.assertIn("## Changed components\n\n### Modified\n\n- Documentation: `readme.md`\n\n## Upgrade", notes.read_text(encoding="utf-8"))

    def test_command_line_reports_errors_without_a_traceback(self):
        self.released_repository()
        cases = {
            "repository": ["--repository", "not a repository"],
            "target": ["--target", "missing-revision"],
            "output": ["--output", str(self.repo.root)],
        }
        for name, arguments in cases.items():
            with self.subTest(name):
                completed = subprocess.run(
                    [sys.executable, str(SCRIPT), "--repository-root", str(self.repo.root), *arguments],
                    capture_output=True,
                    encoding="utf-8",
                )
                self.assertEqual(completed.returncode, 2, completed.stderr)
                self.assertNotIn("Traceback", completed.stderr)
                self.assertTrue(completed.stderr.strip())
                self.assertEqual(completed.stdout, "")

    def test_command_line_skips_notes_when_no_release_is_planned(self):
        self.released_repository()
        self.repo.commit("Log review result", "logs/PR_Reviewer/review.md")
        notes = self.repo.root / "notes.md"
        archive = self.repo.root / "archive.zip"
        completed = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--repository-root",
                str(self.repo.root),
                "--notes-output",
                str(notes),
                "--archive-output",
                str(archive),
            ],
            check=True,
            capture_output=True,
            encoding="utf-8",
        )
        self.assertFalse(notes.exists())
        self.assertFalse(archive.exists())
        self.assertIsNone(json.loads(completed.stdout)["archiveName"])

    def test_planned_release_names_its_archive_after_the_tag(self):
        self.assertEqual(self.repo.plan()["archiveName"], "agent-context-v1.0.0.zip")
        self.released_repository()
        self.assertEqual(self.repo.plan()["archiveName"], "agent-context-v1.0.0.zip")
        self.repo.commit("feat: add archive")
        self.assertEqual(self.repo.plan()["archiveName"], "agent-context-v1.1.0.zip")

    def test_command_line_writes_a_verified_archive_of_the_target(self):
        self.released_repository()
        self.repo.commit("fix: correct planner", "docs/readme.md", "logs/Development/run.json")
        head = self.repo.git("rev-parse", "HEAD")
        output = self.repo.root / "plan.json"
        archive = Path(self.tempdir.name) / "archive.zip"
        subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--repository-root",
                str(self.repo.root),
                "--output",
                str(output),
                "--archive-output",
                str(archive),
            ],
            check=True,
            capture_output=True,
            encoding="utf-8",
        )
        written = json.loads(output.read_text(encoding="utf-8"))
        data = archive.read_bytes()
        self.assertEqual(written["archiveName"], "agent-context-v1.0.1.zip")
        self.assertEqual(written["archiveSize"], len(data))
        self.assertEqual(written["archiveSha256"], hashlib.sha256(data).hexdigest())
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(bundle.comment.decode("ascii"), head)
            names = bundle.namelist()
            self.assertTrue(all(name.startswith("agent-context-v1.0.1/") for name in names))
            self.assertIn("agent-context-v1.0.1/docs/readme.md", names)
            self.assertIn("agent-context-v1.0.1/logs/Development/run.json", names)
            self.assertIsNone(bundle.testzip())

    def test_archive_holds_the_target_tree_rather_than_the_checkout_head(self):
        self.repo.tag("v1.0.0")
        target = self.repo.commit("fix: released change", "docs/readme.md")
        self.repo.tag("v1.0.1")
        released = (self.repo.root / "docs" / "readme.md").read_bytes()
        self.repo.commit("fix: later change", "docs/readme.md")
        plan = self.repo.plan(target)
        archive = Path(self.tempdir.name) / "target.zip"
        release.write_archive(self.repo.root, plan, archive)
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(bundle.comment.decode("ascii"), target)
            self.assertEqual(
                bundle.read("agent-context-v1.0.1/docs/readme.md").replace(b"\r\n", b"\n"),
                released.replace(b"\r\n", b"\n"),
            )

    def test_archive_leaves_out_export_ignored_roots(self):
        self.repo.tag("v1.0.0")
        (self.repo.root / ".gitattributes").write_text("docs/presentations export-ignore\n", encoding="utf-8")
        self.repo.git("add", ".gitattributes")
        target = self.repo.commit("fix: add a deck", "docs/presentations/deck.md")
        archive = Path(self.tempdir.name) / "target.zip"
        release.write_archive(self.repo.root, self.repo.plan(target), archive)
        with zipfile.ZipFile(archive) as bundle:
            names = bundle.namelist()
        self.assertIn("agent-context-v1.0.1/docs/readme.md", names)
        self.assertFalse([name for name in names if "/docs/presentations" in name])

    def test_relative_archive_output_is_resolved_from_the_working_directory(self):
        self.released_repository()
        self.repo.commit("fix: correct planner")
        workdir = Path(self.tempdir.name) / "workdir"
        workdir.mkdir()
        completed = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--repository-root",
                str(self.repo.root),
                "--archive-output",
                "relative.zip",
            ],
            check=True,
            capture_output=True,
            encoding="utf-8",
            cwd=workdir,
        )
        archive = workdir / "relative.zip"
        self.assertTrue(archive.exists())
        self.assertFalse((self.repo.root / "relative.zip").exists())
        self.assertEqual(json.loads(completed.stdout)["archiveSize"], archive.stat().st_size)

    def test_archive_is_refused_for_a_plan_without_a_release(self):
        self.released_repository()
        self.repo.commit("Log review result", "logs/PR_Reviewer/review.md")
        plan = self.repo.plan()
        with self.assertRaisesRegex(release.ReleaseError, "no release archive"):
            release.write_archive(self.repo.root, plan, Path(self.tempdir.name) / "none.zip")


def step(workflow: str, name: str) -> str:
    start = workflow.index(f"      - name: {name}\n")
    following = workflow.find("\n      - name: ", start + 1)
    return workflow[start : following if following != -1 else len(workflow)]


class ReleaseWorkflowContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = WORKFLOW.read_text(encoding="utf-8")

    def test_push_to_main_ignores_log_only_changes_and_keeps_manual_recovery(self):
        self.assertIn("push:\n    branches: [main]\n    paths-ignore:\n      - 'logs/**'", self.workflow)
        self.assertIn("workflow_dispatch:", self.workflow)
        self.assertNotIn("schedule:", self.workflow)

    def test_runs_are_serialized_without_cancellation_and_limited_to_contents_write(self):
        self.assertIn("permissions:\n  contents: write\n\n", self.workflow)
        self.assertIn("group: agent-context-release\n  cancel-in-progress: false", self.workflow)

    def test_job_keeps_the_repository_identity_guard_while_disabled(self):
        job = yaml.safe_load(self.workflow)["jobs"]["publish-release"]
        self.assertEqual(job["if"], "github.repository == 'wbl-org/agent-context' && false")

    def test_planner_runs_on_the_exact_source_with_full_history(self):
        self.assertIn("fetch-depth: 0", self.workflow)
        self.assertIn("fetch-tags: true", self.workflow)
        self.assertIn("persist-credentials: false", self.workflow)
        self.assertIn("scripts/agent_context_release.py", self.workflow)
        self.assertIn('--target "$SOURCE_SHA"', self.workflow)

    def test_only_the_source_resolution_runs_before_the_checkout(self):
        self.assertEqual(self.workflow.count("actions/github-script"), 1)
        self.assertLess(self.workflow.index("actions/github-script"), self.workflow.index("actions/checkout"))

    def test_the_release_is_published_by_the_tested_script(self):
        publish = step(self.workflow, "Create tag and GitHub Release")
        self.assertIn("GH_TOKEN: ${{ github.token }}", publish)
        self.assertIn("scripts/publish_release.py", publish)
        self.assertIn('--github-output "$GITHUB_OUTPUT"', publish)
        for argument in (
            "publish",
            '--plan "$RUNNER_TEMP/release-plan.json"',
            '--notes "$RUNNER_TEMP/release-notes.md"',
            '--archive "$RUNNER_TEMP/release-archive.zip"',
            '--source-sha "$SOURCE_SHA"',
        ):
            self.assertIn(argument, publish)
        self.assertIn('--archive-output "$RUNNER_TEMP/release-archive.zip"', self.workflow)

    def test_published_release_is_verified_against_the_source_commit_and_its_archive(self):
        verify = step(self.workflow, "Verify tag and GitHub Release")
        self.assertIn("if: steps.release.outputs.published == 'true'", verify)
        self.assertIn("RELEASE_ARCHIVE: ${{ steps.release.outputs.archive }}", verify)
        self.assertIn("scripts/publish_release.py", verify)
        for argument in ("verify", '--tag "$RELEASE_TAG"', '--archive-name "$RELEASE_ARCHIVE"', '--source-sha "$SOURCE_SHA"'):
            self.assertIn(argument, verify)


if __name__ == "__main__":
    unittest.main()
