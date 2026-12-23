from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from scripts.tests.support import load_module


ROOT = Path(__file__).resolve().parents[2]
TARGET_NAME = "wbl-org/agent-context-main"
PROFILE = "company-internal"
sys.path.insert(0, str(ROOT / "scripts"))


publication_tests = load_module(
    "test_repository_projection_publication",
    ROOT / "scripts" / "tests" / "test_repository_projection_publication.py",
)
repository_projection = publication_tests.repository_projection
upstream = load_module(
    "upstream_projection_contribution",
    ROOT / "scripts" / "upstream_projection_contribution.py",
)


class UpstreamFixture(publication_tests.GitRepositoryFixture):
    def setUp(self):
        # The canonical target uses the denylist `public` profile; these tests cover the
        # company-internal history, so they register that mapping for the test only.
        registered = mock.patch.dict(
            repository_projection.PUBLICATION_TARGETS,
            {TARGET_NAME: PROFILE},
        )
        registered.start()
        self.addCleanup(registered.stop)

    def publish(self, source: Path, source_sha: str, target: Path):
        return repository_projection.publish_projection(
            source_root=source,
            source_sha=source_sha,
            target_repository=target,
            target_name=TARGET_NAME,
            profile=PROFILE,
        )

    def published_source(self, root: Path) -> tuple[Path, str, Path, str]:
        source, source_sha = self.create_source_repository(root)
        target, _ = self.create_target_repository(root)
        published = self.publish(source, source_sha, target)
        return source, source_sha, target, published.target_head

    def contributor_clone(self, root: Path, target: Path, name: str) -> Path:
        clone = root / name
        subprocess.run(
            ["git", "clone", "--quiet", os.fspath(target), os.fspath(clone)],
            capture_output=True,
            check=True,
        )
        self.run_git(clone, "config", "user.name", "Contributor")
        self.run_git(clone, "config", "user.email", "contributor@example.invalid")
        return clone

    def push_pull_request(self, clone: Path, number: int) -> str:
        self.run_git(clone, "push", "--quiet", "origin", f"HEAD:refs/pull/{number}/head")
        return self.run_git(clone, "rev-parse", "HEAD").stdout.strip()

    def upstream(self, source: Path, target: Path, **options):
        return upstream.upstream_contribution(
            source_root=source,
            derived_repository=TARGET_NAME,
            derived_remote=target,
            **options,
        )

    def open_pull_request(self, title: str = "feat(docs): add contributor notes"):
        return upstream.PullRequestMetadata(title=title, state="OPEN")

    def name_status(self, repository: Path, base: str, head: str) -> dict[str, str]:
        output = self.run_git(
            repository,
            "diff-tree",
            "-r",
            "--no-renames",
            "--name-status",
            base,
            head,
        ).stdout
        return {
            path: status
            for status, path in (line.split("\t", 1) for line in output.splitlines() if line)
        }

    def refs_under(self, repository: Path, prefix: str) -> list[str]:
        output = self.run_git(
            repository,
            "for-each-ref",
            "--format=%(refname)",
            prefix,
        ).stdout
        return [line for line in output.splitlines() if line]

    def blob(self, repository: Path, revision: str, path: str) -> str:
        return self.run_git(repository, "rev-parse", f"{revision}:{path}").stdout.strip()


class UpstreamContributionTests(UpstreamFixture):
    def test_open_pull_request_becomes_one_commit_on_its_source_commit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha, target, projection_head = self.published_source(root)
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(
                clone,
                {"public.txt": "contributed public content\n", "docs/notes.md": "notes\n"},
            )
            self.run_git(clone, "rm", "--quiet", "retired/data.txt")
            self.commit_all(clone, "contributor change")
            head = self.push_pull_request(clone, 7)

            result = self.upstream(
                source,
                target,
                pull_request=7,
                pull_request_metadata=self.open_pull_request(),
            )

            commit = result.upstream_commit
            self.assertEqual(result.upstream_ref, "refs/upstream/agent-context-main/pr-7")
            self.assertEqual(self.run_git(source, "rev-parse", result.upstream_ref).stdout.strip(), commit)
            self.assertEqual(result.head_sha, head)
            self.assertEqual(result.base_sha, projection_head)
            self.assertEqual(result.source_sha, source_sha)
            self.assertEqual(
                self.run_git(source, "rev-list", "--parents", "-n", "1", commit).stdout.split(),
                [commit, source_sha],
            )
            self.assertEqual(
                self.name_status(source, source_sha, commit),
                {"docs/notes.md": "A", "public.txt": "M", "retired/data.txt": "D"},
            )
            self.assertEqual(
                self.blob(source, commit, "public.txt"),
                self.blob(source, head, "public.txt"),
            )
            self.assertEqual(
                self.blob(source, commit, "logs/Development/run.json"),
                self.blob(source, source_sha, "logs/Development/run.json"),
            )
            message = self.run_git(source, "log", "-1", "--format=%B", commit).stdout
            self.assertTrue(message.startswith("feat(docs): add contributor notes\n\n"), message)
            self.assertIn(f"Upstream-From: {TARGET_NAME}#7\n", message)
            self.assertIn(f"Upstream-Head: {head}\n", message)
            self.assertIn(f"Upstream-Base: {projection_head}\n", message)
            self.assertIn("Co-authored-by: Contributor <contributor@example.invalid>\n", message)
            self.assertEqual(
                self.run_git(source, "log", "-1", "--format=%an <%ae>|%cn <%ce>", commit).stdout.strip(),
                "Projection Tests <projection-tests@example.invalid>|"
                "Projection Tests <projection-tests@example.invalid>",
            )
            self.assertEqual(result.co_authors, ("Contributor <contributor@example.invalid>",))
            self.assertEqual(result.sensitive_paths, ())
            self.assertTrue(result.landing_clean)
            self.assertEqual(result.conflicts, ())
            self.assertEqual(self.run_git(source, "rev-parse", "HEAD").stdout.strip(), source_sha)
            self.assertEqual(self.run_git(source, "status", "--porcelain").stdout, "")
            self.assertEqual(self.refs_under(source, "refs/upstream-work/"), [])
            self.assertFalse((source / ".git" / "FETCH_HEAD").exists())

    def test_modes_symlinks_and_unusual_paths_are_reproduced_exactly(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha, target, projection_head = self.published_source(root)
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {"docs/with space.md": "spaced\n", "docs/ü notes.md": "umlaut\n"})
            self.run_git(clone, "add", "docs/with space.md", "docs/ü notes.md")
            self.run_git(clone, "update-index", "--chmod=+x", "public.txt")
            self.run_git(clone, "update-index", "--chmod=-x", "script.sh")
            link_blob = subprocess.run(
                ["git", "-C", os.fspath(clone), "hash-object", "-w", "--stdin"],
                input=b"public.txt",
                capture_output=True,
                check=True,
            ).stdout.decode("ascii").strip()
            self.run_git(clone, "update-index", "--add", "--cacheinfo", f"120000,{link_blob},docs/link")
            self.run_git(clone, "commit", "--quiet", "-m", "modes and paths")
            head = self.push_pull_request(clone, 15)

            result = self.upstream(
                source,
                target,
                pull_request=15,
                pull_request_metadata=self.open_pull_request(),
            )

            contribution = self.run_git(source, "diff-tree", "-r", "-z", "--no-renames", projection_head, head)
            upstreamed = self.run_git(
                source,
                "diff-tree",
                "-r",
                "-z",
                "--no-renames",
                source_sha,
                result.upstream_commit,
            )
            self.assertEqual(upstreamed.stdout, contribution.stdout)
            self.assertEqual(
                set(result.changed_paths),
                {"docs/link", "docs/with space.md", "docs/ü notes.md", "public.txt", "script.sh"},
            )


class UpstreamRequestValidationTests(unittest.TestCase):
    def test_subject_must_be_a_conventional_commit_without_jira_key(self):
        for subject in (
            "feat(docs): add notes",
            "fix!: drop the legacy flag",
            "docs: explain rescue",
            "fix: strip the UTF-8 BOM",
            "docs: compare SHA-256 values and ISO-8601 dates",
        ):
            with self.subTest(subject=subject):
                self.assertEqual(upstream.validate_subject(f"  {subject} "), subject)
        for subject in (
            "Add notes",
            "feature: add notes",
            "feat(Docs): add notes",
            "feat:add notes",
            "feat(docs): add notes for PROJ-123",
            "fix: handle the UTF-8 case from PROJ-789",
        ):
            with self.subTest(subject=subject):
                with self.assertRaises(upstream.UpstreamError):
                    upstream.validate_subject(subject)

    def test_tree_changes_keep_the_base_mode_of_a_deleted_submodule(self):
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary)

            def git(*arguments: str) -> str:
                return subprocess.run(
                    ["git", "-C", os.fspath(repository), *arguments],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.strip()

            git("init", "--quiet")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.com")
            git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},vendor/lib")
            with_submodule = git("commit-tree", git("write-tree"), "-m", "with submodule")
            git("update-index", "--force-remove", "vendor/lib")
            without_submodule = git("commit-tree", git("write-tree"), "-m", "without submodule")

            changes = upstream._tree_changes(repository, with_submodule, without_submodule)

        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].path, "vendor/lib")
        self.assertEqual(changes[0].status, "D")
        self.assertEqual(changes[0].mode, "000000")
        self.assertEqual(changes[0].old_mode, "160000")

    def test_local_automation_and_projection_controls_are_sensitive(self):
        for path in (
            "setup/claude-local/sync-claude-skills.ps1",
            "setup/git-hooks/pre-push",
            ".github/workflows/publish-derived-repositories.yml",
            ".agents/repository-content-sync-paths.txt",
            "scripts/upstream_projection_contribution.py",
        ):
            with self.subTest(path=path):
                self.assertTrue(upstream._is_sensitive(path))
        for path in ("docs/setup.md", "scripts/other.py", "README.md"):
            with self.subTest(path=path):
                self.assertFalse(upstream._is_sensitive(path))

    def test_pull_request_metadata_requires_the_expected_gh_output(self):
        valid = json.dumps({"title": "docs: add notes", "state": "OPEN", "headRefOid": "b" * 40})
        for case, stdout in {
            "not json": b"not json",
            "missing head": json.dumps({"title": "docs: add notes", "state": "OPEN"}).encode(),
            "not an object": b"[]",
        }.items():
            with self.subTest(case=case), mock.patch.object(
                upstream, "run_bounded",
                return_value=subprocess.CompletedProcess(["gh"], 0, stdout, b""),
            ), self.assertRaisesRegex(upstream.UpstreamError, "Unexpected gh pr view output"):
                upstream.fetch_pull_request_metadata(TARGET_NAME, 5)
        with mock.patch.object(
            upstream, "run_bounded",
            return_value=subprocess.CompletedProcess(["gh"], 0, valid.encode(), b""),
        ):
            metadata = upstream.fetch_pull_request_metadata(TARGET_NAME, 5)
        self.assertEqual(
            metadata,
            upstream.PullRequestMetadata("docs: add notes", "OPEN", "b" * 40),
        )

    def test_git_calls_keep_gits_ownership_protection(self):
        completed = subprocess.CompletedProcess([], 0, stdout=b"", stderr=b"")

        with mock.patch.object(upstream, "run_bounded", return_value=completed) as run:
            upstream._git(Path("repository"), ["status"])

        command = run.call_args.args[0]
        self.assertFalse(any("safe.directory" in part for part in command))
        self.assertEqual(command[:2], ["git", "-C"])

    def test_request_is_refused_before_any_git_access(self):
        missing_root = Path(tempfile.gettempdir()) / "agent-context-upstream-missing-root"
        cases = {
            "closed pull request": {
                "pull_request": 3,
                "pull_request_metadata": upstream.PullRequestMetadata("feat: x", "CLOSED"),
            },
            "invalid title": {
                "pull_request": 3,
                "pull_request_metadata": upstream.PullRequestMetadata("Update things", "OPEN"),
            },
            "rescue without subject": {"rescue_sha": "a" * 40},
            "short rescue sha": {"rescue_sha": "abc123", "subject": "fix: x"},
            "both contributions": {
                "pull_request": 3,
                "rescue_sha": "a" * 40,
                "pull_request_metadata": upstream.PullRequestMetadata("feat: x", "OPEN"),
            },
        }
        for case, options in cases.items():
            with self.subTest(case=case):
                with self.assertRaises(upstream.UpstreamError):
                    upstream.upstream_contribution(
                        source_root=missing_root,
                        derived_repository=TARGET_NAME,
                        derived_remote=missing_root,
                        **options,
                    )
        with self.assertRaisesRegex(upstream.UpstreamError, "Unknown derived repository"):
            upstream.upstream_contribution(
                source_root=missing_root,
                derived_repository="WBLD4A/other",
                derived_remote=missing_root,
                rescue_sha="a" * 40,
                subject="fix: x",
            )


class UpstreamCommandTests(UpstreamFixture):
    def run_main(self, arguments: list[str], metadata) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(
            sys,
            "argv",
            ["upstream_projection_contribution.py", *arguments],
        ), mock.patch.object(
            upstream,
            "fetch_pull_request_metadata",
            return_value=metadata,
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            exit_code = upstream.main()
        return exit_code, stdout.getvalue(), stderr.getvalue()

    def test_command_prints_the_result_and_the_landing_command(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha, target, _ = self.published_source(root)
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {"docs/notes.md": "notes\n"})
            self.commit_all(clone, "contributor change")
            self.push_pull_request(clone, 21)
            arguments = [
                "--derived-repository",
                TARGET_NAME,
                "--pull-request",
                "21",
                "--source-root",
                os.fspath(source),
                "--derived-remote",
                os.fspath(target),
            ]

            exit_code, stdout, stderr = self.run_main(
                arguments,
                upstream.PullRequestMetadata("docs: add notes", "OPEN"),
            )

            payload = json.loads(stdout)
            self.assertEqual(exit_code, 0)
            self.assertEqual(payload["sourceSha"], source_sha)
            self.assertEqual(payload["upstreamRef"], "refs/upstream/agent-context-main/pr-21")
            self.assertEqual(payload["changedPaths"], ["docs/notes.md"])
            self.assertTrue(payload["landingClean"])
            self.assertIn("git cherry-pick refs/upstream/agent-context-main/pr-21", stderr)

            exit_code, stdout, stderr = self.run_main(
                arguments,
                upstream.PullRequestMetadata("docs: add notes", "OPEN"),
            )

            self.assertEqual(exit_code, 1)
            self.assertEqual(stdout, "")
            self.assertIn("already exists", stderr)


if __name__ == "__main__":
    unittest.main()
