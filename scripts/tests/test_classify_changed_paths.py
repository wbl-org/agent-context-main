from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "classify_changed_paths.py"
sys.path.insert(0, str(ROOT / "scripts"))

import classify_changed_paths as classifier
from scripts.tests.support import git


def run_cli(*arguments: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        capture_output=True,
        text=True,
        input=stdin,
        check=False,
    )


class PathRuleTests(unittest.TestCase):
    def test_logs_only_changes_need_no_review_and_publish_no_release(self):
        result = classifier.classify(["logs/Development/x/runs/a.json", "logs/PR_Reviewer/b.md"])
        self.assertFalse(result["requiresReview"])
        self.assertFalse(result["releaseRelevant"])
        self.assertFalse(result["affectsSkillSync"])

    def test_logs_exemption_is_normalized_and_case_sensitive(self):
        for path in ("logs/../scripts/x.py", "logs/./../scripts/x.py", "../logs/x.json", "logs\\..\\scripts\\x.py", "/logs/x.json", "LOGS/scripts/x.py", "Logs/x"):
            with self.subTest(path):
                self.assertTrue(classifier.requires_review(path))
                self.assertTrue(classifier.is_release_relevant(path))
        for path in ("logs/x.json", "./logs/a/../b.json"):
            with self.subTest(path):
                self.assertFalse(classifier.requires_review(path))
        self.assertTrue(classifier.is_forbidden_tracked("Logs/development/a/STATE.JSON"))
        self.assertFalse(classifier.is_forbidden_tracked("logs/Development/a/../../../docs/state.json"))

    def test_one_path_outside_logs_needs_review_and_publishes_a_release(self):
        result = classifier.classify(["logs/run.json", "docs/guide.md"])
        self.assertTrue(result["requiresReview"])
        self.assertTrue(result["releaseRelevant"])
        self.assertEqual(result["pathCount"], 2)

    def test_empty_change_set_triggers_nothing(self):
        result = classifier.classify([])
        self.assertFalse(result["requiresReview"])
        self.assertFalse(result["releaseRelevant"])
        self.assertEqual(result["pathCount"], 0)

    def test_skill_sync_inputs(self):
        for path in (
            ".agents/skills/yeet/SKILL.md",
            ".agents/manifest.yaml",
            ".agents/skill-sync-lock.json",
            ".agents/repository/example/manifest.yaml",
        ):
            with self.subTest(path=path):
                self.assertTrue(classifier.affects_skill_sync(path))
        for path in (
            ".agents/routing.json",
            ".agents/repository/example/notes/manifest.yaml",
            "docs/manifest.yaml",
        ):
            with self.subTest(path=path):
                self.assertFalse(classifier.affects_skill_sync(path))

    def test_setup_platform_inputs(self):
        for path in (
            "setup/shared/AgentContext.Setup.psm1",
            "setup/git-hooks/pre-push",
            "scripts/tests/test_local_agent_setup.ps1",
            "scripts/tests/test_setup_core.py",
            "scripts/tests/test_skill_sync_cli.py",
            "scripts/tests/test_claude_skill_sync.py",
            "scripts/run_checks.py",
            "scripts/local_checks.py",
            ".agents/skills/skill-updater/scripts/quick_validate.py",
            ".github/workflows/check-setup-platforms.yml",
        ):
            with self.subTest(path=path):
                self.assertTrue(classifier.affects_setup_platforms(path))
        for path in (
            "scripts/tests/test_run_checks.py",
            "scripts/tests/fixtures/setup.ps1",
            "scripts/git_state.py",
            "docs/setup.md",
            "logs/Development/a/setup/run.json",
        ):
            with self.subTest(path=path):
                self.assertFalse(classifier.affects_setup_platforms(path))
        self.assertTrue(classifier.classify(["docs/a.md", "setup/README.md"])["affectsSetupPlatforms"])
        self.assertFalse(classifier.classify(["docs/a.md"])["affectsSetupPlatforms"])

    def test_the_shared_rule_libraries_are_upstream_sensitive(self):
        for path in (
            "scripts/classify_changed_paths.py",
            "scripts/validate_commit_message.py",
            "scripts/review_approval.py",
            "scripts/run_checks.py",
            "scripts/local_checks.py",
            "scripts/scan_sensitive_content.py",
            "scripts/verify_skill_sync.py",
            "scripts/publish_release.py",
            "scripts/publish_projection_release.py",
            ".github/workflows/publish-derived-repository-releases.yml",
            "scripts/github_api.py",
            "scripts/agent_context_release.py",
            ".github/workflows/check-agent-context.yml",
            ".github/workflows/test-agent-context.yml",
            ".github/workflows/publish-agent-context-release.yml",
            "scripts/lint_knowledge_base.py",
            "scripts/refresh_knowledge_index.py",
            "scripts/commit_msg_hook.py",
            ".github/workflows/refresh-knowledge-index.yml",
            "setup/git-hooks/pre-push",
            "setup/git-hooks/pre-commit",
            "setup/git-hooks/post-commit",
            "scripts/repository_identity.py",
            "scripts/script_helpers.py",
            "scripts/evidence_store.py",
            ".gitattributes",
            "requirements-dev.txt",
        ):
            with self.subTest(path=path):
                self.assertTrue(classifier.is_upstream_sensitive(path))
        self.assertFalse(classifier.is_upstream_sensitive("scripts/branch_name.py"))
        for path in (".GitHub/workflows/x.yml", "Setup/README.md", ".agents/Public-Denylist.txt", "Requirements-Dev.txt"):
            with self.subTest(case_variant=path):
                self.assertTrue(classifier.is_upstream_sensitive(path))
        self.assertFalse(classifier.is_upstream_sensitive("Scripts/Branch_Name.py"))
        for entry in (*classifier.UPSTREAM_SENSITIVE_PATHS, *classifier.UPSTREAM_SENSITIVE_PREFIXES):
            with self.subTest(folded_entry=entry):
                self.assertEqual(entry.casefold(), entry)
        result = classifier.classify(["docs/a.md", "setup/README.md"])
        self.assertEqual(result["upstreamSensitivePaths"], ["setup/README.md"])

    def test_tracked_development_state_is_forbidden(self):
        self.assertTrue(classifier.is_forbidden_tracked("logs/Development/WBLD4A__agent-context/state.json"))
        self.assertTrue(classifier.is_forbidden_tracked("logs/Development/a/branches/main/state.json"))
        self.assertFalse(classifier.is_forbidden_tracked("logs/Development/a/runs/state.json.md"))
        self.assertFalse(classifier.is_forbidden_tracked("docs/state.json"))


class RepositoryRuleDriftTests(unittest.TestCase):
    def test_release_workflow_ignores_exactly_the_release_ignored_prefixes(self):
        workflow = (ROOT / ".github" / "workflows" / "publish-agent-context-release.yml").read_text(encoding="utf-8")
        block = re.search(r"^    paths-ignore:\n((?:      - .+\n)+)", workflow.replace("\r\n", "\n"), re.MULTILINE)
        self.assertIsNotNone(block)
        ignored = [line.split("- ", 1)[1].strip().strip("'\"") for line in block.group(1).splitlines()]
        self.assertEqual(ignored, [prefix + "**" for prefix in classifier.RELEASE_IGNORED_PREFIXES])

    def test_gitignore_excludes_the_forbidden_development_state(self):
        lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        expected = classifier.DEVELOPMENT_LOGS_PREFIX + "**/" + classifier.DERIVED_STATE_NAME
        self.assertIn(expected, lines)


class RepositoryPathTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.repository = Path(self.temporary.name)
        git(self.repository, "init", "--quiet")
        for key, value in (("user.name", "Test"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false")):
            git(self.repository, "config", key, value)

    def tearDown(self):
        self.temporary.cleanup()

    def commit(self, message: str) -> str:
        git(self.repository, "add", "-A")
        git(self.repository, "commit", "--quiet", "-m", message)
        return git(self.repository, "rev-parse", "HEAD")

    def write(self, relative: str, content: str) -> None:
        path = self.repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def test_moving_a_file_out_of_logs_is_a_change_outside_logs(self):
        self.write("logs/note.md", "note\n")
        self.commit("docs: log")
        (self.repository / "docs").mkdir()
        git(self.repository, "mv", "logs/note.md", "docs/note.md")
        moved = self.commit("docs: move")
        self.assertEqual(classifier.commit_paths(self.repository, moved), ["docs/note.md", "logs/note.md"])
        self.assertTrue(classifier.classify(classifier.commit_paths(self.repository, moved))["releaseRelevant"])

    def test_merge_is_judged_by_its_first_parent_diff(self):
        self.write("README.md", "x\n")
        self.commit("docs: base")
        git(self.repository, "checkout", "--quiet", "-b", "side")
        self.write("logs/side.json", "{}\n")
        self.commit("docs: side log")
        git(self.repository, "checkout", "--quiet", "-")
        self.write("docs/main.md", "x\n")
        self.commit("docs: main")
        git(self.repository, "merge", "--quiet", "--no-edit", "side")
        paths = classifier.commit_paths(self.repository, "HEAD")
        self.assertEqual(paths, ["logs/side.json"])
        self.assertFalse(classifier.classify(paths)["requiresReview"])

    def test_commit_paths_ignore_the_user_diff_settings(self):
        self.write("README.md", "x\n")
        self.commit("docs: base")
        self.write("docs/guide.md", "x\n")
        git(self.repository, "add", "-A")
        git(self.repository, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},module")
        git(self.repository, "commit", "--quiet", "-m", "feat: add a guide and a module")
        changed = git(self.repository, "rev-parse", "HEAD")
        order = self.repository / ".git" / "order"
        order.write_text("module\n", encoding="utf-8")
        for key, value in (("diff.ignoreSubmodules", "all"), ("diff.orderFile", str(order)), ("diff.relative", "true")):
            git(self.repository, "config", key, value)
        self.assertEqual(classifier.commit_paths(self.repository, changed), ["docs/guide.md", "module"])
        self.assertEqual(classifier.commit_paths(self.repository / "docs", changed), ["docs/guide.md", "module"])
        git(self.repository, "config", "diff.orderFile", str(self.repository / ".git" / "missing"))
        self.assertEqual(classifier.commit_paths(self.repository, changed), ["docs/guide.md", "module"])

    def test_root_commit_lists_its_paths(self):
        self.write("README.md", "x\n")
        root = self.commit("docs: root")
        self.assertEqual(classifier.commit_paths(self.repository, root), ["README.md"])

    def test_range_is_the_union_of_per_commit_changes(self):
        self.write("README.md", "x\n")
        base = self.commit("docs: base")
        self.write("docs/temporary.md", "x\n")
        self.commit("docs: add")
        (self.repository / "docs" / "temporary.md").unlink()
        self.write("logs/run.json", "{}\n")
        self.commit("docs: remove")
        self.assertEqual(
            classifier.range_paths(self.repository, f"{base}..HEAD"),
            ["docs/temporary.md", "logs/run.json"],
        )

    def test_cli_classifies_a_range_and_reports_a_git_failure(self):
        self.write("README.md", "x\n")
        base = self.commit("docs: base")
        self.write("logs/Development/a/state.json", "{}\n")
        self.commit("docs: state")
        completed = run_cli("--repository", str(self.repository), "--range", f"{base}..HEAD", "--list-paths")
        self.assertEqual(completed.returncode, 1, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["forbiddenTrackedPaths"], ["logs/Development/a/state.json"])
        failed = run_cli("--repository", str(self.repository), "--range", "missing..HEAD")
        self.assertEqual(failed.returncode, 2)
        self.assertIn("failed", failed.stderr)

    def test_cli_commit_accepts_one_commit_and_refuses_a_range(self):
        self.write("README.md", "x\n")
        self.commit("docs: base")
        self.write("docs/a.md", "x\n")
        self.commit("docs: a")
        self.write("logs/b.json", "{}\n")
        self.commit("docs: b")
        completed = run_cli("--repository", str(self.repository), "--commit", "HEAD~1", "--list-paths")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["paths"], ["docs/a.md"])
        for revision in ("HEAD..HEAD", "HEAD~2..HEAD", "^HEAD"):
            with self.subTest(revision=revision):
                refused = run_cli("--repository", str(self.repository), "--commit", revision)
                self.assertEqual(refused.returncode, 2, refused.stdout)
                self.assertIn(revision, refused.stderr)


class CommandLineTests(unittest.TestCase):
    def test_paths_are_classified_as_json(self):
        completed = run_cli("--paths", "logs/a.json", "docs/b.md", "--list-paths")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertTrue(result["requiresReview"])
        self.assertEqual(result["paths"], ["docs/b.md", "logs/a.json"])

    def test_stdin_accepts_nul_and_newline_separated_paths(self):
        for data in ("logs/a.json\0logs/b.json\0", "logs/a.json\r\nlogs/b.json\r\n"):
            with self.subTest(data=data):
                completed = run_cli("--stdin", "--list-paths", stdin=data)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                result = json.loads(completed.stdout)
                self.assertEqual(result["paths"], ["logs/a.json", "logs/b.json"])
                self.assertFalse(result["requiresReview"])

    def test_empty_stdin_is_an_error(self):
        for data in ("", "\n", "\0"):
            with self.subTest(data=data):
                completed = run_cli("--stdin", stdin=data)
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(completed.stdout, "")
                self.assertIn("no paths", completed.stderr)

    def test_a_source_is_required(self):
        self.assertEqual(run_cli().returncode, 2)


if __name__ == "__main__":
    unittest.main()
