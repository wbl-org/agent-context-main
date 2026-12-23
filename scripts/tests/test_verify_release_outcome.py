from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import verify_release_outcome
from scripts.tests.support import git


class ReleaseOutcomeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        git(self.root, "init", "--quiet", "-b", "main")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false"), ("tag.gpgsign", "false")):
            git(self.root, "config", key, value)
        self.publication = mock.patch.object(verify_release_outcome, "release_publication", return_value="published")
        self.release_publication = self.publication.start()

    def tearDown(self):
        self.publication.stop()
        self.temporary.cleanup()

    def commit(self, message: str, path: str) -> str:
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(file.read_bytes() + b"x\n" if file.exists() else b"x\n")
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "-m", message)
        return git(self.root, "rev-parse", "HEAD")

    def tag(self, name: str, revision: str = "HEAD") -> None:
        git(self.root, "tag", "--annotate", "--message", name, name, revision)

    def check(self, *arguments: str) -> tuple[int, dict | None, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                code = verify_release_outcome.main(["--repository-root", str(self.root), *arguments])
            except SystemExit as exit:
                code = exit.code
        output = stdout.getvalue()
        return code, json.loads(output) if output else None, stderr.getvalue()

    def test_tag_on_the_head_is_released(self):
        head = self.commit("feat: first", "docs/a.md")
        self.tag("v1.0.0")
        code, result, _ = self.check("--head", head)
        self.assertEqual(code, 0)
        self.assertEqual(result["outcome"], "released")
        self.assertEqual(result["tag"], "v1.0.0")
        self.assertEqual(result["publication"], "published")
        self.release_publication.assert_called_once_with("wbl-org/agent-context", "v1.0.0")

    def test_head_behind_a_newer_release_is_covered(self):
        self.commit("feat: first", "docs/a.md")
        self.tag("v1.0.0")
        head = self.commit("fix: second", "docs/a.md")
        self.commit("fix: third", "docs/b.md")
        self.tag("v1.0.1")
        code, result, _ = self.check("--head", head, "--github-repository", "owner/repo")
        self.assertEqual(code, 0)
        self.assertEqual(result["outcome"], "covered")
        self.assertEqual(result["tag"], "v1.0.1")
        self.release_publication.assert_called_once_with("owner/repo", "v1.0.1")

    def test_log_only_commits_after_the_latest_release_need_no_release(self):
        self.commit("feat: first", "docs/a.md")
        self.tag("v1.0.0")
        self.commit("docs(logs): record a run", "logs/run.json")
        code, result, _ = self.check()
        self.assertEqual(code, 0)
        self.assertEqual(result["outcome"], "not-required")
        self.assertEqual(result["tag"], "v1.0.0")
        self.assertEqual(result["ignoredLogOnlyCommitCount"], 1)

    def test_due_release_without_a_tag_is_missing(self):
        self.commit("feat: first", "docs/a.md")
        self.tag("v1.0.0")
        head = self.commit("fix: second", "docs/a.md")
        code, result, _ = self.check("--head", head)
        self.assertEqual(code, 1)
        self.assertEqual(result["outcome"], "missing")
        self.assertEqual(result["dueTag"], "v1.0.1")
        self.assertEqual(result["bump"], "patch")
        self.assertEqual(result["latestTag"], "v1.0.0")
        self.assertEqual(result["unreleasedCommits"], [f"{head[:8]} fix: second"])
        self.assertEqual(result["publication"], "missing")
        self.assertEqual(result["errors"], ["a release (v1.0.1) is due for this head, and no release tag points to it or past it yet"])
        self.release_publication.assert_not_called()

    def test_repository_without_releases_is_missing_its_first_release(self):
        self.commit("feat: first", "docs/a.md")
        code, result, _ = self.check()
        self.assertEqual(code, 1)
        self.assertEqual(result["dueTag"], "v1.0.0")

    def test_tag_without_a_published_release_fails(self):
        self.commit("feat: first", "docs/a.md")
        self.tag("v1.0.0")
        self.release_publication.return_value = "draft"
        code, result, _ = self.check()
        self.assertEqual(code, 1)
        self.assertEqual(result["publication"], "draft")
        self.assertEqual(result["errors"], ["the GitHub Release of v1.0.0 is draft"])

    def test_offline_check_skips_the_release_lookup(self):
        self.commit("feat: first", "docs/a.md")
        self.tag("v1.0.0")
        code, result, _ = self.check("--offline")
        self.assertEqual(code, 0)
        self.assertEqual(result["publication"], "not-checked")
        self.release_publication.assert_not_called()

    def test_diverged_history_is_an_error(self):
        base = self.commit("feat: first", "docs/a.md")
        self.commit("fix: released", "docs/a.md")
        self.tag("v1.0.0")
        git(self.root, "checkout", "--quiet", "-b", "other", base)
        head = self.commit("fix: diverged", "docs/b.md")
        code, result, error = self.check("--head", head)
        self.assertEqual(code, 2)
        self.assertIsNone(result)
        self.assertIn("have diverged", error)

    def test_invalid_repository_is_an_error(self):
        self.assertEqual(self.check("--github-repository", "not a repository")[0], 2)

    def test_fetch_reads_the_tags_of_the_remote(self):
        head = self.commit("feat: first", "docs/a.md")
        remote = tempfile.TemporaryDirectory()
        self.addCleanup(remote.cleanup)
        git(self.root, "init", "--quiet", "--bare", str(Path(remote.name) / "origin.git"))
        git(self.root, "remote", "add", "origin", str(Path(remote.name) / "origin.git"))
        self.tag("v1.0.0")
        git(self.root, "push", "--quiet", "origin", "main", "v1.0.0")
        git(self.root, "tag", "--delete", "v1.0.0")
        code, result, error = self.check("--head", head, "--fetch")
        self.assertEqual(code, 0, error)
        self.assertEqual((result["outcome"], result["tag"]), ("released", "v1.0.0"))

    def test_stalled_fetch_is_an_error_and_never_prompts(self):
        calls = []

        def stalled(command, **options):
            calls.append((command, options))
            raise subprocess.TimeoutExpired(command, options["timeout"])

        with mock.patch.object(verify_release_outcome.subprocess, "run", side_effect=stalled):
            code, result, error = self.check("--fetch")
        self.assertEqual(code, 2)
        self.assertIsNone(result)
        self.assertIn(f"git fetch --quiet --tags -- origin timed out after {verify_release_outcome.FETCH_TIMEOUT_SECONDS} seconds", error)
        ((command, options),) = calls
        self.assertEqual(command[3:], ["fetch", "--quiet", "--tags", "--", "origin"])
        self.assertEqual((options["env"]["GIT_TERMINAL_PROMPT"], options["env"]["GCM_INTERACTIVE"], options["env"]["GIT_ASKPASS"]), ("0", "never", ""))
        self.assertEqual(options["timeout"], verify_release_outcome.FETCH_TIMEOUT_SECONDS)
        self.assertIs(options["stdin"], subprocess.DEVNULL)
        self.assertNotIn("capture_output", options)
        self.assertNotEqual(options["stderr"], subprocess.PIPE)


class ReleasePublicationTests(unittest.TestCase):
    def test_unavailable_queries_are_errors_not_missing_or_published(self):
        missing = subprocess.CompletedProcess([], 1, "", "release not found")
        timeout = subprocess.TimeoutExpired(["gh"], 120)
        for answers, expected in (([timeout], "release view"), ([missing, timeout], "repo view")):
            with self.subTest(query=expected), mock.patch.object(
                verify_release_outcome, "run_bounded", side_effect=answers
            ) as run:
                with self.assertRaisesRegex(verify_release_outcome.ReleaseError, expected + " timed out"):
                    verify_release_outcome.release_publication("owner/repo", "v1.0.0")
                self.assertEqual(run.call_count, len(answers))
                self.assertTrue(all(call.kwargs["timeout"] == 120 for call in run.call_args_list))

    def publication(self, returncode: int, stdout: str = "", stderr: str = "", repository_returncode: int = 0) -> str:
        answers = [
            subprocess.CompletedProcess([], returncode, stdout, stderr),
            subprocess.CompletedProcess([], repository_returncode, "{}", "" if repository_returncode == 0 else "HTTP 404: Not Found"),
        ]
        with mock.patch.object(verify_release_outcome, "run_bounded", side_effect=answers) as run:
            result = verify_release_outcome.release_publication("owner/repo", "v1.0.0")
        self.assertEqual(run.call_args_list[0].args[0], ["gh", "release", "view", "v1.0.0", "--repo", "owner/repo", "--json", "tagName,isDraft"])
        if run.call_count == 2:
            self.assertEqual(run.call_args_list[1].args[0], ["gh", "repo", "view", "owner/repo", "--json", "name"])
        return result

    def test_published_draft_and_missing_releases(self):
        self.assertEqual(self.publication(0, json.dumps({"tagName": "v1.0.0", "isDraft": False})), "published")
        self.assertEqual(self.publication(0, json.dumps({"tagName": "v1.0.0", "isDraft": True})), "draft")
        self.assertEqual(self.publication(1, stderr="release not found"), "missing")

    def test_only_a_missing_release_reads_the_repository(self):
        answers = [subprocess.CompletedProcess([], 0, json.dumps({"tagName": "v1.0.0", "isDraft": False}), "")]
        with mock.patch.object(verify_release_outcome, "run_bounded", side_effect=answers) as run:
            verify_release_outcome.release_publication("owner/repo", "v1.0.0")
        self.assertEqual(1, run.call_count)

    def test_release_of_an_unreadable_repository_is_an_error(self):
        with self.assertRaisesRegex(verify_release_outcome.ReleaseError, "gh repo view owner/repo failed: HTTP 404"):
            self.publication(1, stderr="release not found", repository_returncode=1)

    def test_unexpected_answers_are_errors(self):
        with self.assertRaisesRegex(verify_release_outcome.ReleaseError, "returned the release of 'v2.0.0'"):
            self.publication(0, json.dumps({"tagName": "v2.0.0", "isDraft": False}))
        with self.assertRaisesRegex(verify_release_outcome.ReleaseError, "invalid JSON"):
            self.publication(0, "not json")
        with self.assertRaisesRegex(verify_release_outcome.ReleaseError, "HTTP 401"):
            self.publication(1, stderr="HTTP 401: Bad credentials")
        with self.assertRaisesRegex(verify_release_outcome.ReleaseError, "HTTP 404"):
            self.publication(1, stderr="HTTP 404: Not Found (https://api.github.com/repos/owner/repo/releases/tags/v1.0.0)")


if __name__ == "__main__":
    unittest.main()
