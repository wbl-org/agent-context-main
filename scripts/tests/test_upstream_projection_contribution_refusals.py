from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from scripts.tests.support import load_module


ROOT = Path(__file__).resolve().parents[2]


contribution_tests = sys.modules.get("test_upstream_projection_contribution") or load_module(
    "test_upstream_projection_contribution",
    ROOT / "scripts" / "tests" / "test_upstream_projection_contribution.py",
)
UpstreamFixture = contribution_tests.UpstreamFixture
PROFILE = contribution_tests.PROFILE
repository_projection = contribution_tests.repository_projection
upstream = contribution_tests.upstream


class UpstreamRefusalTests(UpstreamFixture):
    def test_pull_request_head_that_moved_after_its_metadata_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _, target, projection_head = self.published_source(root)
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {"docs/notes.md": "notes\n"})
            self.commit_all(clone, "contributor change")
            self.push_pull_request(clone, 16)
            stale = upstream.PullRequestMetadata(
                title="docs: add notes",
                state="OPEN",
                head_sha=projection_head,
            )

            with self.assertRaisesRegex(upstream.UpstreamError, "moved from"):
                self.upstream(source, target, pull_request=16, pull_request_metadata=stale)

            self.assertEqual(self.refs_under(source, "refs/upstream/"), [])
            self.assertEqual(self.refs_under(source, "refs/upstream-work/"), [])

    def test_landing_check_failure_leaves_no_upstream_ref(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _, target, _ = self.published_source(root)
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {"docs/notes.md": "notes\n"})
            self.commit_all(clone, "contributor change")
            self.push_pull_request(clone, 17)

            with mock.patch.object(
                upstream,
                "_landing_check",
                side_effect=upstream.UpstreamError("git merge-tree failed"),
            ), self.assertRaisesRegex(upstream.UpstreamError, "merge-tree failed"):
                self.upstream(
                    source,
                    target,
                    pull_request=17,
                    pull_request_metadata=self.open_pull_request(),
                )

            self.assertEqual(self.refs_under(source, "refs/upstream/"), [])
            self.assertEqual(self.refs_under(source, "refs/upstream-work/"), [])

    def test_conflicting_non_ascii_path_is_reported_decoded(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _, target, _ = self.published_source(root)
            self.write_files(source, {"docs/é notes.md": "initial\n"})
            second_source_sha = self.commit_all(source, "add accented file")
            self.publish(source, second_source_sha, target)
            self.write_files(source, {"docs/é notes.md": "source edit\n"})
            self.commit_all(source, "source edit")
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {"docs/é notes.md": "contributor edit\n"})
            self.commit_all(clone, "contributor edit")
            self.push_pull_request(clone, 18)

            result = self.upstream(
                source,
                target,
                pull_request=18,
                pull_request_metadata=self.open_pull_request(),
            )

            self.assertFalse(result.landing_clean)
            self.assertEqual(result.conflicts, ("docs/é notes.md",))

    def test_paths_excluded_by_the_profile_are_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _, target, _ = self.published_source(root)
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {"logs/Development/notes.md": "private notes\n"})
            self.commit_all(clone, "excluded change")
            self.push_pull_request(clone, 9)

            with self.assertRaisesRegex(
                upstream.UpstreamError,
                "excluded by the company-internal profile.*logs/Development/notes.md",
            ):
                self.upstream(
                    source,
                    target,
                    pull_request=9,
                    pull_request_metadata=self.open_pull_request(),
                )

            self.assertEqual(self.refs_under(source, "refs/upstream/"), [])
            self.assertEqual(self.refs_under(source, "refs/upstream-work/"), [])

    def test_sensitive_paths_require_explicit_permission(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _, target, _ = self.published_source(root)
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {".github/workflows/extra.yml": "name: extra\n"})
            self.commit_all(clone, "workflow change")
            self.push_pull_request(clone, 10)

            with self.assertRaisesRegex(upstream.UpstreamError, "--allow-sensitive"):
                self.upstream(
                    source,
                    target,
                    pull_request=10,
                    pull_request_metadata=self.open_pull_request("ci: add extra workflow"),
                )
            self.assertEqual(self.refs_under(source, "refs/upstream/"), [])

            result = self.upstream(
                source,
                target,
                pull_request=10,
                pull_request_metadata=self.open_pull_request("ci: add extra workflow"),
                allow_sensitive=True,
            )

            self.assertEqual(result.sensitive_paths, (".github/workflows/extra.yml",))
            self.assertEqual(self.refs_under(source, "refs/upstream/"), [result.upstream_ref])

    def test_base_outside_the_projection_history_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            clone = self.contributor_clone(root, target, "early")
            self.write_files(clone, {"public.txt": "early change\n"})
            self.commit_all(clone, "early change")
            self.push_pull_request(clone, 11)
            self.publish(source, source_sha, target)

            with self.assertRaisesRegex(upstream.UpstreamError, "is not a projection commit"):
                self.upstream(
                    source,
                    target,
                    pull_request=11,
                    pull_request_metadata=self.open_pull_request(),
                )

            self.assertEqual(self.refs_under(source, "refs/upstream-work/"), [])

    def test_forged_projection_base_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha, target, projection_head = self.published_source(root)
            forger = self.contributor_clone(root, target, "forger")
            self.write_files(forger, {"hidden.txt": "not from the source\n"})
            self.run_git(forger, "add", "-A")
            forged_tree = self.run_git(forger, "write-tree").stdout.strip()
            publisher = repository_projection._git_environment()
            forged = self.commit_tree(
                forger,
                forged_tree,
                [projection_head],
                f"chore(projection): publish {PROFILE} from {source_sha}\n",
                name=publisher["GIT_COMMITTER_NAME"],
                email=publisher["GIT_COMMITTER_EMAIL"],
            )
            self.run_git(forger, "push", "--quiet", "origin", f"{forged}:refs/heads/main")
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {"public.txt": "contributed public content\n"})
            self.commit_all(clone, "contributor change")
            self.push_pull_request(clone, 12)

            with self.assertRaisesRegex(upstream.UpstreamError, "does not match the company-internal projection"):
                self.upstream(
                    source,
                    target,
                    pull_request=12,
                    pull_request_metadata=self.open_pull_request(),
                )

            self.assertEqual(self.refs_under(source, "refs/upstream/"), [])

    def test_conflict_with_the_landing_branch_is_reported_without_touching_it(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _, target, _ = self.published_source(root)
            self.write_files(source, {"public.txt": "source moved on\n"})
            landing_head = self.commit_all(source, "source edit")
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {"public.txt": "contributor moved on\n"})
            self.commit_all(clone, "contributor edit")
            self.push_pull_request(clone, 13)

            result = self.upstream(
                source,
                target,
                pull_request=13,
                pull_request_metadata=self.open_pull_request(),
            )

            self.assertFalse(result.landing_clean)
            self.assertEqual(result.conflicts, ("public.txt",))
            self.assertEqual(result.landing_head, landing_head)
            self.assertEqual(self.run_git(source, "rev-parse", "refs/heads/main").stdout.strip(), landing_head)
            self.assertEqual(self.run_git(source, "status", "--porcelain").stdout, "")
            self.assertEqual(self.refs_under(source, "refs/upstream/"), [result.upstream_ref])

    def test_existing_upstream_ref_and_empty_contribution_are_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _, target, _ = self.published_source(root)
            clone = self.contributor_clone(root, target, "contributor")
            self.push_pull_request(clone, 14)

            with self.assertRaisesRegex(upstream.UpstreamError, "changes nothing"):
                self.upstream(
                    source,
                    target,
                    pull_request=14,
                    pull_request_metadata=self.open_pull_request(),
                )

            self.run_git(source, "update-ref", "refs/upstream/agent-context-main/pr-14", "HEAD")
            with self.assertRaisesRegex(upstream.UpstreamError, "already exists"):
                self.upstream(
                    source,
                    target,
                    pull_request=14,
                    pull_request_metadata=self.open_pull_request(),
                )

            self.assertEqual(self.refs_under(source, "refs/upstream-work/"), [])
            self.assertEqual(
                self.refs_under(source, "refs/upstream/"),
                ["refs/upstream/agent-context-main/pr-14"],
            )


if __name__ == "__main__":
    unittest.main()
