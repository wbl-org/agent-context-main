from __future__ import annotations

import contextlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from scripts.tests.support import load_module


ROOT = Path(__file__).resolve().parents[2]


publication_tests = sys.modules.get("test_repository_projection_publication") or load_module(
    "test_repository_projection_publication",
    ROOT / "scripts" / "tests" / "test_repository_projection_publication.py",
)
repository_projection = publication_tests.repository_projection


class RepositoryProjectionReplayTests(publication_tests.ProjectionPublicationFixture):
    def test_publication_replays_each_projected_source_commit_with_its_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            first = self.publish(source, source_sha, target)
            publisher = repository_projection._git_environment()

            self.write_files(source, {"public.txt": "public content v2\n"})
            ada = ("Ada Author", "ada@example.invalid", "1700000000 +0200")
            first_change = self.commit_as(
                source,
                "feat: update public content\n\nExplain the update.\n",
                author=ada,
                committer_date="1700000500 +0000",
            )
            self.write_files(source, {"logs/Development/run.json": "{\"run\": 2}\n"})
            excluded_only = self.commit_as(
                source,
                "docs(logs): record a run\n",
                author=ada,
                committer_date="1700000600 +0000",
            )
            self.write_files(source, {"README.md": "source readme v2\n"})
            grace = ("Grace Author", "grace@example.invalid", "1700001000 -0400")
            second_change = self.commit_as(
                source,
                "docs: update readme\n\nCo-authored-by: Bob <bob@example.invalid>\n",
                author=grace,
                committer_date="1700001500 +0100",
            )

            result = self.publish(source, second_change, target)

            self.assertEqual(result.status, "published")
            self.assertEqual(result.parent_sha, first.target_head)
            self.assertEqual(result.projected_sources, (first_change, second_change))
            self.assertNotIn(excluded_only, result.projected_sources)
            self.assertEqual(self.target_tree(target), result.tree_sha)
            head = self.commit_metadata(target, result.target_head)
            middle_sha = head["parents"][0]
            middle = self.commit_metadata(target, middle_sha)
            self.assertEqual(middle["parents"], [first.target_head])
            self.assertEqual(middle["author"], ada)
            self.assertEqual(
                middle["committer"],
                (
                    publisher["GIT_COMMITTER_NAME"],
                    publisher["GIT_COMMITTER_EMAIL"],
                    "1700000500 +0000",
                ),
            )
            self.assertEqual(
                middle["message"],
                "feat: update public content\n\nExplain the update.\n\n"
                f"Projection-Source: {first_change}\n"
                "Projection-Profile: company-internal\n",
            )
            self.assertEqual(self.changed_paths(target, middle_sha), ["public.txt"])
            self.assertEqual(head["author"], grace)
            self.assertEqual(
                head["committer"],
                (
                    publisher["GIT_COMMITTER_NAME"],
                    publisher["GIT_COMMITTER_EMAIL"],
                    "1700001500 +0100",
                ),
            )
            self.assertEqual(
                head["message"],
                "docs: update readme\n\nCo-authored-by: Bob <bob@example.invalid>\n"
                f"Projection-Source: {second_change}\n"
                "Projection-Profile: company-internal\n",
            )
            self.assertEqual(self.changed_paths(target, result.target_head), ["README.md"])

    def test_private_repository_never_runs_automatic_maintenance(self):
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary) / "projection"

            repository_projection._initialize_projection_repository(repository)

            self.assertEqual(self.run_git(repository, "config", "gc.auto").stdout.strip(), "0")
            self.assertEqual(
                self.run_git(repository, "config", "maintenance.auto").stdout.strip(),
                "false",
            )

    def test_replay_from_a_relative_source_root_imports_the_source_commits(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            self.publish(source, source_sha, target)
            self.write_files(source, {"public.txt": "public content v2\n"})
            first_change = self.commit_all(source, "feat: first change")
            self.write_files(source, {"README.md": "source readme v2\n"})
            second_change = self.commit_all(source, "feat: second change")

            with contextlib.chdir(source):
                result = self.publish(Path("."), second_change, target.resolve())

            self.assertEqual(result.projected_sources, (first_change, second_change))
            self.assertEqual(self.target_tree(target), result.tree_sha)

    def test_publication_linearises_a_session_branch_that_merged_main(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            self.publish(source, source_sha, target)

            self.write_files(source, {"public.txt": "main change\n"})
            main_change = self.commit_all(source, "feat: change on main")
            published_main = self.publish(source, main_change, target)
            self.run_git(source, "checkout", "--quiet", "-b", "session", source_sha)
            self.write_files(source, {"README.md": "session change\n"})
            session_change = self.commit_all(source, "docs: change in session")
            self.run_git(source, "merge", "--quiet", "--no-ff", "-m", "merge main", "main")
            merge = self.run_git(source, "rev-parse", "HEAD").stdout.strip()

            result = self.publish(source, merge, target)

            self.assertEqual(result.status, "published")
            self.assertEqual(result.projected_sources, (session_change,))
            self.assertEqual(self.target_tree(target), result.tree_sha)
            head = self.commit_metadata(target, result.target_head)
            self.assertEqual(head["parents"], [published_main.target_head])
            self.assertEqual(self.changed_paths(target, result.target_head), ["README.md"])
            self.assertEqual(
                head["message"],
                "docs: change in session\n\n"
                f"Projection-Source: {session_change}\n"
                "Projection-Profile: company-internal\n"
                f"Projection-Snapshot: {merge}\n",
            )
            self.assertEqual(
                repository_projection.projection_source_sha(
                    head["message"],
                    "company-internal",
                ),
                merge,
            )

            self.write_files(source, {"public.txt": "follow-up change\n"})
            follow_up = self.commit_all(source, "feat: follow-up change")
            next_result = self.publish(source, follow_up, target)

            self.assertEqual(next_result.projected_sources, (follow_up,))
            self.assertEqual(
                self.commit_metadata(target, next_result.target_head)["parents"],
                [result.target_head],
            )
            self.assertEqual(self.changed_paths(target, next_result.target_head), ["public.txt"])

    def test_publication_continues_after_a_legacy_projection_head(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            first = self.publish(source, source_sha, target)
            publisher = repository_projection._git_environment()
            legacy_head = self.commit_tree(
                target,
                first.tree_sha,
                [first.target_head],
                f"chore(projection): publish company-internal from {source_sha}\n",
                name=publisher["GIT_COMMITTER_NAME"],
                email=publisher["GIT_COMMITTER_EMAIL"],
            )
            self.run_git(target, "update-ref", "refs/heads/main", legacy_head)
            self.write_files(source, {"public.txt": "public content v2\n"})
            first_change = self.commit_all(source, "feat: first change")
            self.write_files(source, {"README.md": "source readme v2\n"})
            second_change = self.commit_all(source, "feat: second change")

            result = self.publish(source, second_change, target)

            self.assertEqual(result.parent_sha, legacy_head)
            self.assertEqual(result.rescued_refs, ())
            self.assertEqual(result.projected_sources, (first_change, second_change))
            self.assertEqual(self.target_tree(target), result.tree_sha)

    def test_publication_with_an_unknown_previous_source_publishes_one_commit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            first = self.publish(source, source_sha, target)
            publisher = repository_projection._git_environment()
            unknown_head = self.commit_tree(
                target,
                first.tree_sha,
                [first.target_head],
                f"chore(projection): publish company-internal from {'b' * 40}\n",
                name=publisher["GIT_COMMITTER_NAME"],
                email=publisher["GIT_COMMITTER_EMAIL"],
            )
            self.run_git(target, "update-ref", "refs/heads/main", unknown_head)
            self.write_files(source, {"public.txt": "public content v2\n"})
            self.commit_all(source, "feat: first change")
            self.write_files(source, {"README.md": "source readme v2\n"})
            second_change = self.commit_all(source, "feat: second change")

            result = self.publish(source, second_change, target)

            self.assertEqual(result.rescued_refs, ())
            self.assertEqual(result.projected_sources, (second_change,))
            head = self.commit_metadata(target, result.target_head)
            self.assertEqual(head["parents"], [unknown_head])
            self.assertEqual(
                sorted(self.changed_paths(target, result.target_head)),
                ["README.md", "public.txt"],
            )
            self.assertTrue(head["message"].startswith("feat: second change\n\n"))

    def test_noop_with_foreign_head_of_identical_tree_rescues_nothing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            first = self.publish(source, source_sha, target)
            foreign_head = self.push_empty_target_commit(root, target)

            second = self.publish(source, source_sha, target)

            self.assertEqual(second.status, "noop")
            self.assertEqual(second.rescued_refs, ())
            self.assertEqual(self.target_head(target), foreign_head)
            self.assertEqual(set(self.rescue_refs(target)), set(first.rescued_refs))

    def test_existing_rescue_ref_at_same_head_is_accepted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, initial_target_head = self.create_target_repository(root)
            rescue_ref = f"refs/heads/rescue/{initial_target_head}"
            self.run_git(target, "update-ref", rescue_ref, initial_target_head)

            result = self.publish(source, source_sha, target)

            self.assertEqual(result.status, "published")
            self.assertEqual(result.rescued_refs, (rescue_ref,))
            self.assertEqual(self.rescue_refs(target), {rescue_ref: initial_target_head})

    def test_conflicting_rescue_ref_stops_before_target_main_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, initial_target_head = self.create_target_repository(root)
            rescue_ref = f"refs/heads/rescue/{initial_target_head}"
            unrelated = self.commit_tree(
                target,
                self.target_tree(target),
                [],
                "unrelated commit\n",
                name="Manual Writer",
                email="manual@example.invalid",
            )
            self.run_git(target, "update-ref", rescue_ref, unrelated)

            with self.assertRaisesRegex(
                repository_projection.PublicationError,
                "Unable to preserve foreign target head",
            ):
                self.publish(source, source_sha, target)

            self.assertEqual(self.target_head(target), initial_target_head)
            self.assertEqual(self.rescue_refs(target), {rescue_ref: unrelated})

    def test_rescue_read_back_mismatch_stops_before_target_main_changes(self):
        for case, listing in {
            "other head": "0" * 40 + "\t{ref}",
            "missing ref": "",
        }.items():
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source, source_sha = self.create_source_repository(root)
                target, initial_target_head = self.create_target_repository(root)
                original_git_text = repository_projection._git_text

                def read_back(repository_root, arguments, listing=listing):
                    if arguments and arguments[0] == "ls-remote":
                        return listing.format(ref=arguments[-1])
                    return original_git_text(repository_root, arguments)

                with mock.patch.object(
                    repository_projection,
                    "_git_text",
                    side_effect=read_back,
                ), self.assertRaisesRegex(
                    repository_projection.PublicationError,
                    "does not point to .* after the rescue push",
                ):
                    self.publish(source, source_sha, target)

                self.assertEqual(self.target_head(target), initial_target_head)

    def test_failure_after_rescue_names_the_preserved_refs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, initial_target_head = self.create_target_repository(root)
            rejected_push = subprocess.CompletedProcess(
                args=["git", "push"],
                returncode=1,
                stdout=b"",
                stderr=b"remote rejected the projection",
            )

            with mock.patch.object(
                repository_projection,
                "_push_commit",
                return_value=rejected_push,
            ), self.assertRaises(repository_projection.PublicationError) as raised:
                self.publish(source, source_sha, target)

            rescue_ref = f"refs/heads/rescue/{initial_target_head}"
            message = str(raised.exception)
            self.assertIn("remote rejected the projection", message)
            self.assertIn(f"manual target content was already preserved at {rescue_ref}", message)
            self.assertEqual(self.target_head(target), initial_target_head)
            self.assertEqual(self.rescue_refs(target), {rescue_ref: initial_target_head})


if __name__ == "__main__":
    unittest.main()
