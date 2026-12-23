from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from scripts.tests.support import load_module


ROOT = Path(__file__).resolve().parents[2]


contribution_tests = sys.modules.get("test_upstream_projection_contribution") or load_module(
    "test_upstream_projection_contribution",
    ROOT / "scripts" / "tests" / "test_upstream_projection_contribution.py",
)
UpstreamFixture = contribution_tests.UpstreamFixture


class UpstreamMergeTests(UpstreamFixture):
    def test_merged_newer_projection_leaves_only_contributor_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _, target, _ = self.published_source(root)
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {"public.txt": "contributed public content\n"})
            self.commit_all(clone, "contributor change")
            self.write_files(source, {"README.md": "newer source readme\n"})
            newer_source_sha = self.commit_all(source, "newer source")
            newer_projection = self.publish(source, newer_source_sha, target).target_head
            self.run_git(clone, "fetch", "--quiet", "origin", "main")
            self.run_git(clone, "merge", "--quiet", "--no-edit", "origin/main")
            self.push_pull_request(clone, 8)

            result = self.upstream(
                source,
                target,
                pull_request=8,
                pull_request_metadata=self.open_pull_request("Merge my stuff"),
                subject="fix(public): correct public content",
            )

            self.assertEqual(result.base_sha, newer_projection)
            self.assertEqual(result.source_sha, newer_source_sha)
            self.assertEqual(result.changed_paths, ("public.txt",))
            self.assertEqual(result.subject, "fix(public): correct public content")
            self.assertEqual(
                self.name_status(source, newer_source_sha, result.upstream_commit),
                {"public.txt": "M"},
            )
            self.assertTrue(result.landing_clean)

    def test_projection_of_a_merge_without_its_own_commit_maps_to_the_merge(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha, target, _ = self.published_source(root)
            self.write_files(source, {"public.txt": "main change\n"})
            main_change = self.commit_all(source, "feat: change on main")
            self.publish(source, main_change, target)
            self.run_git(source, "checkout", "--quiet", "-b", "session", source_sha)
            self.write_files(source, {"README.md": "session change\n"})
            self.commit_all(source, "docs: change in session")
            self.run_git(source, "merge", "--quiet", "--no-ff", "-m", "merge main", "main")
            merge = self.run_git(source, "rev-parse", "HEAD").stdout.strip()
            merge_projection = self.publish(source, merge, target).target_head
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {"docs/notes.md": "notes\n"})
            self.commit_all(clone, "contributor change")
            self.push_pull_request(clone, 9)

            result = self.upstream(
                source,
                target,
                pull_request=9,
                pull_request_metadata=self.open_pull_request(),
                landing_branch="session",
            )

            self.assertEqual(result.base_sha, merge_projection)
            self.assertEqual(result.source_sha, merge)
            self.assertEqual(result.changed_paths, ("docs/notes.md",))
            self.assertTrue(result.landing_clean)


if __name__ == "__main__":
    unittest.main()
