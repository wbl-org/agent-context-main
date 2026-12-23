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
TARGET_NAME = contribution_tests.TARGET_NAME


class UpstreamRescueTests(UpstreamFixture):
    def test_rescued_head_is_upstreamed_from_the_preceding_projection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha, target, projection_head = self.published_source(root)
            clone = self.contributor_clone(root, target, "manual")
            self.write_files(clone, {"docs/manual.md": "manual content\n"})
            manual_head = self.commit_all(clone, "manual change")
            self.run_git(clone, "push", "--quiet", "origin", "main")
            self.write_files(source, {"README.md": "newer source readme\n"})
            newer_source_sha = self.commit_all(source, "newer source")
            rescued = self.publish(source, newer_source_sha, target)
            self.assertEqual(rescued.rescued_refs, (f"refs/heads/rescue/{manual_head}",))

            result = self.upstream(
                source,
                target,
                rescue_sha=manual_head,
                subject="docs: keep the manual notes",
            )

            self.assertEqual(result.upstream_ref, f"refs/upstream/agent-context-main/rescue-{manual_head}")
            self.assertEqual(result.base_sha, projection_head)
            self.assertEqual(result.source_sha, source_sha)
            self.assertEqual(result.changed_paths, ("docs/manual.md",))
            message = self.run_git(source, "log", "-1", "--format=%B", result.upstream_commit).stdout
            self.assertIn(f"Upstream-From: {TARGET_NAME}@rescue/{manual_head}\n", message)
            self.assertTrue(result.landing_clean)

    def test_rescued_pull_merge_uses_the_newest_projection_as_base(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _, target, _ = self.published_source(root)
            clone = self.contributor_clone(root, target, "manual")
            self.write_files(clone, {"docs/manual.md": "manual content\n"})
            self.commit_all(clone, "manual change")
            self.write_files(source, {"added-in-second.txt": "second source\n"})
            second_source_sha = self.commit_all(source, "second source")
            second_projection = self.publish(source, second_source_sha, target).target_head
            self.run_git(clone, "fetch", "--quiet", "origin", "main")
            self.run_git(clone, "merge", "--quiet", "--no-edit", "origin/main")
            merged_head = self.run_git(clone, "rev-parse", "HEAD").stdout.strip()
            self.run_git(clone, "push", "--quiet", "origin", "main")
            self.run_git(source, "rm", "--quiet", "added-in-second.txt")
            third_source_sha = self.commit_all(source, "third source")
            rescued = self.publish(source, third_source_sha, target)
            self.assertEqual(rescued.rescued_refs, (f"refs/heads/rescue/{merged_head}",))

            result = self.upstream(
                source,
                target,
                rescue_sha=merged_head,
                subject="docs: keep the manual notes",
            )

            self.assertEqual(result.base_sha, second_projection)
            self.assertEqual(result.source_sha, second_source_sha)
            self.assertEqual(result.changed_paths, ("docs/manual.md",))
            self.assertEqual(result.co_authors, ("Contributor <contributor@example.invalid>",))
            self.assertTrue(result.landing_clean)
            self.assertEqual(
                self.name_status(source, second_source_sha, result.upstream_commit),
                {"docs/manual.md": "A"},
            )


if __name__ == "__main__":
    unittest.main()
