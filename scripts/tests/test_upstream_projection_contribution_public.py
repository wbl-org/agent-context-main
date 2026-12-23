from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from scripts.tests.support import load_module


ROOT = Path(__file__).resolve().parents[2]


contribution_tests = sys.modules.get("test_upstream_projection_contribution") or load_module(
    "test_upstream_projection_contribution",
    ROOT / "scripts" / "tests" / "test_upstream_projection_contribution.py",
)
UpstreamFixture = contribution_tests.UpstreamFixture
TARGET_NAME = contribution_tests.TARGET_NAME
repository_projection = contribution_tests.repository_projection
upstream = contribution_tests.upstream

EXCLUDED = "Paths excluded by the public profile cannot be upstreamed"
COMPANY = "AcmeCorp"
PRODUCT = "WidgetPro"
PERSON = "JaneDoe"
TICKET = "TKT-123"


class PublicProfileUpstreamTests(UpstreamFixture):
    """Upstreaming under the real `public` profile of the canonical target."""

    def setUp(self):
        # No profile override: the canonical target maps to the denylist `public` profile.
        pass

    def publish(self, source: Path, source_sha: str, target: Path):
        return repository_projection.publish_projection(
            source_root=source,
            source_sha=source_sha,
            target_repository=target,
            target_name=TARGET_NAME,
            profile="public",
        )

    def published_public(self, root: Path) -> tuple[Path, Path, str]:
        source, _ = self.create_source_repository(root)
        target, _ = self.create_target_repository(root)
        self.write_files(
            source,
            {
                "README.md": f"Mentions {COMPANY.upper()} in its text\n",
                "docs/clean.md": "nothing sensitive here\n",
                ".agents/skills/leaky/SKILL.md": "a clean skill entry\n",
                ".agents/skills/leaky/references/guide.md": f"written by {PERSON}\n",
                ".agents/routing.json": '{"skillEfforts": {"tidy": "low", "leaky": "high"}}\n',
            },
        )
        source_sha = self.commit_all(source, "add denylisted content")
        published = self.publish(source, source_sha, target)
        self.assertNotIn("README.md", self.target_paths(target))
        self.assertNotIn(".agents/skills/leaky/SKILL.md", self.target_paths(target))
        return source, target, published.target_head

    def test_pull_request_modifying_a_denylisted_source_file_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, target, _ = self.published_public(root)
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {"README.md": "a clean replacement readme\n"})
            self.commit_all(clone, "replace readme")
            self.push_pull_request(clone, 21)

            with self.assertRaisesRegex(upstream.UpstreamError, EXCLUDED + ".*README.md"):
                self.upstream(
                    source,
                    target,
                    pull_request=21,
                    pull_request_metadata=self.open_pull_request(),
                )

            self.assertEqual(self.refs_under(source, "refs/upstream/"), [])
            self.assertEqual(self.refs_under(source, "refs/upstream-work/"), [])

    def test_pull_request_adding_a_case_variant_of_a_denylisted_file_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, target, _ = self.published_public(root)
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {"ReadMe.md": "a clean replacement readme\n"})
            self.commit_all(clone, "add readme under another case")
            self.push_pull_request(clone, 25)

            with self.assertRaisesRegex(upstream.UpstreamError, EXCLUDED + ".*ReadMe.md"):
                self.upstream(
                    source,
                    target,
                    pull_request=25,
                    pull_request_metadata=self.open_pull_request(),
                )

            self.assertEqual(self.refs_under(source, "refs/upstream/"), [])

    def test_pull_request_adding_a_file_to_a_withheld_skill_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, target, _ = self.published_public(root)
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {".agents/skills/leaky/references/new.md": "new reference\n"})
            self.commit_all(clone, "extend withheld skill")
            self.push_pull_request(clone, 22)

            with self.assertRaisesRegex(
                upstream.UpstreamError,
                EXCLUDED + r".*\.agents/skills/leaky/references/new\.md",
            ):
                self.upstream(
                    source,
                    target,
                    pull_request=22,
                    pull_request_metadata=self.open_pull_request(),
                )

            self.assertEqual(self.refs_under(source, "refs/upstream/"), [])

    def test_pull_request_adding_a_file_to_a_case_variant_of_a_withheld_skill_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, target, _ = self.published_public(root)
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {".agents/skills/Leaky/references/new.md": "new reference\n"})
            self.commit_all(clone, "extend withheld skill under another case")
            self.push_pull_request(clone, 23)

            with self.assertRaisesRegex(
                upstream.UpstreamError,
                EXCLUDED + r".*\.agents/skills/Leaky/references/new\.md",
            ):
                self.upstream(
                    source,
                    target,
                    pull_request=23,
                    pull_request_metadata=self.open_pull_request(),
                )

            self.assertEqual(self.refs_under(source, "refs/upstream/"), [])

    def test_rescued_head_modifying_a_denylisted_source_file_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, target, _ = self.published_public(root)
            clone = self.contributor_clone(root, target, "manual")
            self.write_files(clone, {"README.md": "a clean replacement readme\n"})
            manual_head = self.commit_all(clone, "manual readme")
            self.run_git(clone, "push", "--quiet", "origin", "main")
            self.write_files(source, {"docs/later.md": "later source change\n"})
            later_sha = self.commit_all(source, "later source")
            rescued = self.publish(source, later_sha, target)
            self.assertEqual(rescued.rescued_refs, (f"refs/heads/rescue/{manual_head}",))

            with self.assertRaisesRegex(upstream.UpstreamError, EXCLUDED + ".*README.md"):
                self.upstream(
                    source,
                    target,
                    rescue_sha=manual_head,
                    subject="docs: replace the readme",
                )

            self.assertEqual(self.refs_under(source, "refs/upstream/"), [])

    def test_pull_request_modifying_a_pruned_registry_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, target, _ = self.published_public(root)
            self.assertEqual(
                self.run_git(target, "show", "refs/heads/main:.agents/routing.json").stdout,
                '{\n  "skillEfforts": {\n    "tidy": "low"\n  }\n}\n',
            )
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {".agents/routing.json": '{"skillEfforts": {"tidy": "high"}}\n'})
            self.commit_all(clone, "change effort")
            self.push_pull_request(clone, 24)

            with self.assertRaisesRegex(upstream.UpstreamError, EXCLUDED + r".*\.agents/routing\.json"):
                self.upstream(
                    source,
                    target,
                    pull_request=24,
                    pull_request_metadata=self.open_pull_request(),
                )

            self.assertEqual(self.refs_under(source, "refs/upstream/"), [])

    def test_change_to_a_clean_included_file_still_upstreams(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, target, projection_head = self.published_public(root)
            clone = self.contributor_clone(root, target, "contributor")
            self.write_files(clone, {"docs/clean.md": "improved clean content\n"})
            self.commit_all(clone, "improve clean doc")
            self.push_pull_request(clone, 23)

            result = self.upstream(
                source,
                target,
                pull_request=23,
                pull_request_metadata=self.open_pull_request(),
            )

            self.assertEqual(result.base_sha, projection_head)
            self.assertEqual(result.changed_paths, ("docs/clean.md",))
            self.assertTrue(result.landing_clean)
