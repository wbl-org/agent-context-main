from __future__ import annotations

import base64
import contextlib
import dataclasses
import fnmatch
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from scripts.tests.support import load_module


ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DENYLIST = "acmecorp\nwidgetpro\njanedoe\n\\btkt-[0-9]+\n"


repository_sync = load_module(
    "sync_repository_content",
    ROOT / "scripts" / "sync_repository_content.py",
)
repository_projection = load_module(
    "publish_repository_projection",
    ROOT / "scripts" / "publish_repository_projection.py",
)


class GitRepositoryFixture(unittest.TestCase):
    maxDiff = None
    repository_templates: dict[str, tuple[tempfile.TemporaryDirectory, Path, str]] = {}

    def copy_repository_fixture(self, root: Path, kind: str) -> tuple[Path, str]:
        if kind not in self.repository_templates:
            temporary = tempfile.TemporaryDirectory(prefix=f"projection-{kind}-template-")
            try:
                repository, head = getattr(self, f"build_{kind}_repository")(Path(temporary.name))
            except BaseException:
                temporary.cleanup()
                raise
            self.repository_templates[kind] = temporary, repository, head
        _, template, head = self.repository_templates[kind]
        destination = root / template.name
        shutil.copytree(template, destination)
        return destination, head

    def run_git(
        self,
        repository: Path,
        *arguments: str,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [
                "git",
                "-C",
                os.fspath(repository),
                *arguments,
            ],
            capture_output=True,
            check=False,
            text=True,
        )
        if check and result.returncode != 0:
            self.fail(
                f"git {' '.join(arguments)} failed in {repository}:\n"
                f"stdout: {result.stdout}\nstderr: {result.stderr}"
            )
        return result

    def initialize_work_repository(self, repository: Path) -> None:
        repository.mkdir()
        self.run_git(repository, "init", "--quiet", "--initial-branch=main")
        self.run_git(repository, "config", "user.name", "Projection Tests")
        self.run_git(repository, "config", "user.email", "projection-tests@example.invalid")

    def write_files(self, repository: Path, files: dict[str, str]) -> None:
        for relative_path, content in files.items():
            path = repository / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

    def commit_all(self, repository: Path, message: str) -> str:
        self.run_git(repository, "add", "-A")
        self.run_git(repository, "commit", "--quiet", "-m", message)
        return self.run_git(repository, "rev-parse", "HEAD").stdout.strip()

    def create_source_repository(self, root: Path) -> tuple[Path, str]:
        return self.copy_repository_fixture(root, "source")

    def build_source_repository(self, root: Path) -> tuple[Path, str]:
        repository = root / "source"
        self.initialize_work_repository(repository)
        self.write_files(
            repository,
            {
                ".agents/company-internal-paths.txt": (
                    ROOT / ".agents" / "company-internal-paths.txt"
                ).read_text(encoding="utf-8"),
                ".agents/public-denylist.txt": FIXTURE_DENYLIST,
                ".agents/public-paths.txt": (
                    ROOT / ".agents" / "public-paths.txt"
                ).read_text(encoding="utf-8"),
                ".agents/repository-content-sync-paths.txt": (
                    ROOT / ".agents" / "repository-content-sync-paths.txt"
                ).read_text(encoding="utf-8"),
                ".agents/memories/private.md": "private memory\n",
                ".agents/repository/private/context.md": "private repository context\n",
                ".agents/skills/README.md": "skills index\n",
                ".agents/skills/private/SKILL.md": "private skill\n",
                ".cache/example/README.md": "cache documentation\n",
                "README.md": "source readme\n",
                "docs/presentations/README.md": "presentation index\n",
                "docs/presentations/deck.pptx": "presentation bytes\n",
                "logs/Development/README.md": "development index\n",
                "logs/Development/run.json": "{}\n",
                "public.txt": "public content\n",
                "retired/data.txt": "initially included\n",
                "script.sh": "#!/bin/sh\nprintf 'projection\\n'\n",
            },
        )
        (repository / "script.sh").chmod(0o755)
        self.run_git(repository, "add", "-A")
        self.run_git(repository, "update-index", "--chmod=+x", "script.sh")
        self.run_git(repository, "commit", "--quiet", "-m", "source snapshot")
        return repository, self.run_git(repository, "rev-parse", "HEAD").stdout.strip()

    def create_target_repository(self, root: Path) -> tuple[Path, str]:
        return self.copy_repository_fixture(root, "target")

    def build_target_repository(self, root: Path) -> tuple[Path, str]:
        bare = root / "target.git"
        bare.mkdir()
        self.run_git(bare, "init", "--quiet", "--bare", "--initial-branch=main")
        self.run_git(bare, "config", "receive.denyNonFastForwards", "true")

        seed = root / "target-seed"
        self.initialize_work_repository(seed)
        self.write_files(
            seed,
            {
                ".cache/stale.txt": "stale cache\n",
                "manual-only.txt": "manual target content\n",
                "retired/data.txt": "stale target copy\n",
            },
        )
        initial_head = self.commit_all(seed, "seed target")
        self.run_git(seed, "remote", "add", "origin", os.fspath(bare))
        self.run_git(seed, "push", "--quiet", "origin", "main")
        return bare, initial_head

    def target_head(self, bare: Path) -> str:
        return self.run_git(bare, "rev-parse", "refs/heads/main").stdout.strip()

    def target_tree(self, bare: Path) -> str:
        return self.run_git(bare, "rev-parse", "refs/heads/main^{tree}").stdout.strip()

    def target_paths(self, bare: Path) -> tuple[str, ...]:
        output = self.run_git(
            bare,
            "ls-tree",
            "-r",
            "--name-only",
            "refs/heads/main",
        ).stdout
        return tuple(path for path in output.splitlines() if path)

    def advance_target(self, root: Path, bare: Path, filename: str) -> str:
        clone = root / f"concurrent-{filename.replace('.', '-')}"
        subprocess.run(
            ["git", "clone", "--quiet", os.fspath(bare), os.fspath(clone)],
            capture_output=True,
            check=True,
        )
        self.run_git(clone, "config", "user.name", "Concurrent Writer")
        self.run_git(clone, "config", "user.email", "concurrent@example.invalid")
        self.write_files(clone, {filename: "concurrent target content\n"})
        head = self.commit_all(clone, "advance target concurrently")
        self.run_git(clone, "push", "--quiet", "origin", "main")
        return head

    def push_empty_target_commit(self, root: Path, bare: Path) -> str:
        clone = root / "manual-empty-commit"
        subprocess.run(
            ["git", "clone", "--quiet", os.fspath(bare), os.fspath(clone)],
            capture_output=True,
            check=True,
        )
        self.run_git(clone, "config", "user.name", "Manual Writer")
        self.run_git(clone, "config", "user.email", "manual@example.invalid")
        self.run_git(clone, "commit", "--quiet", "--allow-empty", "-m", "manual empty commit")
        self.run_git(clone, "push", "--quiet", "origin", "main")
        return self.run_git(clone, "rev-parse", "HEAD").stdout.strip()

    def commit_tree(
        self,
        repository: Path,
        tree: str,
        parents: list[str],
        message: str,
        *,
        name: str,
        email: str,
    ) -> str:
        environment = os.environ.copy()
        environment.update(
            {
                "GIT_AUTHOR_NAME": name,
                "GIT_AUTHOR_EMAIL": email,
                "GIT_COMMITTER_NAME": name,
                "GIT_COMMITTER_EMAIL": email,
            }
        )
        arguments = [
            "git",
            "-C",
            os.fspath(repository),
            "commit-tree",
            tree,
        ]
        for parent in parents:
            arguments.extend(["-p", parent])
        result = subprocess.run(
            arguments,
            input=message.encode("utf-8"),
            capture_output=True,
            check=True,
            env=environment,
        )
        return result.stdout.decode("ascii").strip()

    def commit_as(
        self,
        repository: Path,
        message: str,
        *,
        author: tuple[str, str, str],
        committer_date: str,
    ) -> str:
        name, email, date = author
        environment = os.environ.copy()
        environment.update(
            {
                "GIT_AUTHOR_NAME": name,
                "GIT_AUTHOR_EMAIL": email,
                "GIT_AUTHOR_DATE": date,
                "GIT_COMMITTER_DATE": committer_date,
            }
        )
        self.run_git(repository, "add", "-A")
        subprocess.run(
            [
                "git",
                "-C",
                os.fspath(repository),
                "commit",
                "--quiet",
                "--cleanup=verbatim",
                "-F",
                "-",
            ],
            input=message.encode("utf-8"),
            capture_output=True,
            check=True,
            env=environment,
        )
        return self.run_git(repository, "rev-parse", "HEAD").stdout.strip()

    def commit_metadata(self, repository: Path, commit: str) -> dict[str, object]:
        fields = self.run_git(
            repository,
            "log",
            "-1",
            "--date=raw",
            "--format=%P%x00%an%x00%ae%x00%ad%x00%cn%x00%ce%x00%cd",
            commit,
        ).stdout.strip().split("\0")
        raw_commit = self.run_git(repository, "cat-file", "commit", commit).stdout
        return {
            "parents": fields[0].split(),
            "author": (fields[1], fields[2], fields[3]),
            "committer": (fields[4], fields[5], fields[6]),
            "message": raw_commit.split("\n\n", 1)[1],
        }

    def changed_paths(self, repository: Path, commit: str) -> list[str]:
        return self.run_git(
            repository,
            "diff-tree",
            "-r",
            "--no-commit-id",
            "--name-only",
            f"{commit}^",
            commit,
        ).stdout.split()

    def rescue_refs(self, bare: Path) -> dict[str, str]:
        output = self.run_git(
            bare,
            "for-each-ref",
            "--format=%(refname) %(objectname)",
            "refs/heads/rescue/",
        ).stdout
        return dict(line.split(" ", 1) for line in output.splitlines() if line)


class GitRepositoryFixtureTests(GitRepositoryFixture):
    def setUp(self):
        isolated_templates = mock.patch.object(GitRepositoryFixture, "repository_templates", {})
        isolated_templates.start()
        self.addCleanup(isolated_templates.stop)
        self.addCleanup(self.clear_templates)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def clear_templates(self):
        for temporary, _, _ in self.repository_templates.values():
            temporary.cleanup()
        self.repository_templates.clear()

    def case_root(self, name: str) -> Path:
        root = self.root / name
        root.mkdir()
        return root

    def test_repeated_fixtures_initialize_git_only_once_per_kind(self):
        with (
            mock.patch.object(self, "build_source_repository", wraps=self.build_source_repository) as source_builder,
            mock.patch.object(self, "build_target_repository", wraps=self.build_target_repository) as target_builder,
        ):
            first = self.case_root("first")
            second = self.case_root("second")
            _, source_head = self.create_source_repository(first)
            _, target_head = self.create_target_repository(first)
            with mock.patch.object(self, "run_git", side_effect=AssertionError("repeated fixture spawned Git")):
                self.assertEqual(self.create_source_repository(second)[1], source_head)
                self.assertEqual(self.create_target_repository(second)[1], target_head)
        source_builder.assert_called_once()
        target_builder.assert_called_once()

    def test_source_copies_keep_independent_files_refs_and_template(self):
        first, initial_head = self.create_source_repository(self.case_root("first"))
        second, _ = self.create_source_repository(self.case_root("second"))
        self.write_files(first, {"public.txt": "changed in the first case\n"})
        changed_head = self.commit_all(first, "change first copy")
        self.assertNotEqual(changed_head, initial_head)
        third, _ = self.create_source_repository(self.case_root("third"))
        for repository in (second, third):
            with self.subTest(repository=repository.name, parent=repository.parent.name):
                self.assertEqual((repository / "public.txt").read_text(encoding="utf-8"), "public content\n")
                self.assertEqual(self.run_git(repository, "rev-parse", "HEAD").stdout.strip(), initial_head)
                self.assertNotEqual(self.run_git(repository, "cat-file", "-e", changed_head, check=False).returncode, 0)

    def test_target_copies_keep_independent_refs_config_and_template(self):
        first, initial_head = self.create_target_repository(self.case_root("first"))
        second, _ = self.create_target_repository(self.case_root("second"))
        self.run_git(first, "update-ref", "refs/heads/first-only", initial_head)
        self.run_git(first, "config", "receive.denyNonFastForwards", "false")
        third, _ = self.create_target_repository(self.case_root("third"))
        for repository in (second, third):
            with self.subTest(parent=repository.parent.name):
                self.assertEqual(self.target_head(repository), initial_head)
                self.assertNotEqual(self.run_git(repository, "show-ref", "--verify", "refs/heads/first-only", check=False).returncode, 0)
                self.assertEqual(self.run_git(repository, "config", "--get", "receive.denyNonFastForwards").stdout.strip(), "true")

    def test_failed_template_build_is_cleaned_and_can_be_retried(self):
        root = self.case_root("case")
        with mock.patch.object(self, "build_source_repository", side_effect=OSError("fixture preparation failed")) as builder:
            with self.assertRaisesRegex(OSError, "fixture preparation failed"):
                self.create_source_repository(root)
        self.assertFalse(builder.call_args.args[0].exists())
        self.assertEqual(self.repository_templates, {})
        self.assertEqual(list(root.iterdir()), [])
        repository, head = self.create_source_repository(root)
        self.assertEqual(self.run_git(repository, "rev-parse", "HEAD").stdout.strip(), head)


# The canonical target uses the denylist `public` profile, so the replay code path
# without a denylist is exercised through a test-only target mapped to `company-internal`.
REPLAY_TARGET = "wbl-org/projection-replay-fixture"
REAL_TARGET = "wbl-org/agent-context-main"


def replay_target_registered():
    return mock.patch.dict(
        repository_projection.PUBLICATION_TARGETS,
        {REPLAY_TARGET: "company-internal"},
    )


class ProjectionPublicationFixture(GitRepositoryFixture):
    def publish(
        self,
        source: Path,
        source_sha: str,
        target: Path,
        *,
        target_name: str = REPLAY_TARGET,
        profile: str = "company-internal",
    ):
        with replay_target_registered():
            return repository_projection.publish_projection(
                source_root=source,
                source_sha=source_sha,
                target_repository=target,
                target_name=target_name,
                profile=profile,
                max_attempts=4,
            )


class RepositoryProjectionPublicationTests(ProjectionPublicationFixture):
    def test_the_token_header_replaces_headers_from_the_runner_git_configuration(self):
        with mock.patch.dict(os.environ, {"AGENT_CONTEXT_PROJECTION_TOKEN": "t", "GIT_CONFIG_COUNT": "1"}):
            environment = repository_projection._git_environment()
        self.assertNotIn("AGENT_CONTEXT_PROJECTION_TOKEN", environment)
        self.assertEqual(environment["GIT_CONFIG_COUNT"], "3")
        self.assertEqual([environment[f"GIT_CONFIG_KEY_{index}"] for index in (1, 2)], ["http.https://github.com/.extraheader"] * 2)
        self.assertEqual(environment["GIT_CONFIG_VALUE_1"], "")
        self.assertTrue(environment["GIT_CONFIG_VALUE_2"].endswith(" " + base64.b64encode(b"x-access-token:t").decode("ascii")))

    def test_canonical_target_profile_mapping_is_exact(self):
        self.assertEqual(
            repository_projection.PUBLICATION_TARGETS,
            {
                "wbl-org/agent-context-main": "public",
            },
        )
        with self.assertRaisesRegex(
            repository_projection.PublicationError,
            "requires profile public",
        ):
            repository_projection.validate_target_profile(
                "wbl-org/agent-context-main",
                "company-internal",
            )
        with self.assertRaisesRegex(
            repository_projection.PublicationError,
            "Unknown generated target repository",
        ):
            repository_projection.validate_target_profile(
                "WBLD4A/unrelated-tool",
                "repository-content",
            )

    def test_old_target_name_keeps_its_profile(self):
        repository_projection.validate_target_profile("WBLD4A/agent-context-main", "public")
        with self.assertRaisesRegex(repository_projection.PublicationError, "requires profile public"):
            repository_projection.validate_target_profile("WBLD4A/agent-context-main", "repository-content")

    def test_publication_replaces_the_complete_tree(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, initial_target_head = self.create_target_repository(root)

            self.write_files(source, {"late.txt": "not in requested source commit\n"})
            self.commit_all(source, "later source commit")
            result = self.publish(source, source_sha, target)

            self.assertEqual(result.status, "published")
            self.assertEqual(result.source_sha, source_sha)
            self.assertEqual(result.parent_sha, initial_target_head)
            self.assertEqual(self.target_tree(target), result.tree_sha)
            self.assertEqual(
                self.target_paths(target),
                (
                    ".agents/company-internal-paths.txt",
                    ".agents/public-denylist.txt",
                    ".agents/public-paths.txt",
                    ".agents/repository-content-sync-paths.txt",
                    ".agents/skills/README.md",
                    "README.md",
                    "docs/presentations/README.md",
                    "docs/presentations/deck.pptx",
                    "public.txt",
                    "retired/data.txt",
                    "script.sh",
                ),
            )
            self.assertNotIn("manual-only.txt", result.included_paths)
            self.assertNotIn("late.txt", self.target_paths(target))
            script_entry = self.run_git(
                target,
                "ls-tree",
                "refs/heads/main",
                "script.sh",
            ).stdout
            self.assertTrue(script_entry.startswith("100755 blob "), script_entry)

    def test_newly_excluded_source_path_is_deleted_from_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, first_source_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            first = self.publish(source, first_source_sha, target)
            self.assertIn("retired/data.txt", self.target_paths(target))

            profile_path = source / ".agents" / "company-internal-paths.txt"
            profile_path.write_text(
                profile_path.read_text(encoding="utf-8") + "retired/**\n",
                encoding="utf-8",
            )
            second_source_sha = self.commit_all(source, "exclude retired content")
            second = self.publish(source, second_source_sha, target)

            self.assertEqual(first.status, "published")
            self.assertEqual(second.status, "published")
            self.assertNotEqual(first.tree_sha, second.tree_sha)
            self.assertNotIn("retired/data.txt", self.target_paths(target))

    def test_an_older_source_is_refused_over_a_newer_projection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, older_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            self.write_files(source, {"public.txt": "newer public content\n"})
            newer_sha = self.commit_all(source, "newer source commit")
            self.publish(source, newer_sha, target)
            newer_head = self.target_head(target)

            with self.assertRaisesRegex(repository_projection.PublicationError, "older than the last projected source"):
                self.publish(source, older_sha, target)

            self.assertEqual(self.target_head(target), newer_head)

    def test_identical_projection_is_a_noop(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            first = self.publish(source, source_sha, target)
            first_head = self.target_head(target)

            second = self.publish(source, source_sha, target)

            self.assertEqual(first.status, "published")
            self.assertEqual(second.status, "noop")
            self.assertEqual(second.target_head, first_head)
            self.assertEqual(self.target_head(target), first_head)
            self.assertEqual(second.attempts, 1)

    def test_stale_target_head_rebuilds_commit_on_new_parent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, initial_target_head = self.create_target_repository(root)
            original_push = repository_projection._push_commit
            concurrent_head: list[str] = []

            def race_once(*args, **kwargs):
                if not concurrent_head:
                    concurrent_head.append(
                        self.advance_target(root, target, "concurrent.txt")
                    )
                return original_push(*args, **kwargs)

            with mock.patch.object(
                repository_projection,
                "_push_commit",
                side_effect=race_once,
            ):
                result = self.publish(source, source_sha, target)

            self.assertEqual(result.status, "published")
            self.assertEqual(result.attempts, 2)
            self.assertEqual(result.parent_sha, concurrent_head[0])
            self.assertEqual(
                self.run_git(target, "rev-parse", "refs/heads/main^").stdout.strip(),
                concurrent_head[0],
            )
            self.assertNotIn("concurrent.txt", self.target_paths(target))
            self.assertEqual(self.target_tree(target), result.tree_sha)
            self.assertEqual(
                result.rescued_refs,
                (
                    f"refs/heads/rescue/{initial_target_head}",
                    f"refs/heads/rescue/{concurrent_head[0]}",
                ),
            )
            self.assertEqual(
                self.rescue_refs(target)[f"refs/heads/rescue/{concurrent_head[0]}"],
                concurrent_head[0],
            )

    def test_push_is_strictly_non_force(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, initial_target_head = self.create_target_repository(root)
            original_run_git = repository_projection._run_git
            push_commands: list[tuple[str, ...]] = []

            def record_git(*args, **kwargs):
                arguments = tuple(args[1])
                if arguments and arguments[0] == "push":
                    push_commands.append(arguments)
                return original_run_git(*args, **kwargs)

            with mock.patch.object(
                repository_projection,
                "_run_git",
                side_effect=record_git,
            ):
                self.publish(source, source_sha, target)

            self.assertEqual(len(push_commands), 2)
            for command in push_commands:
                self.assertNotIn("--force", command)
                self.assertNotIn("--force-with-lease", command)
                self.assertFalse(command[-1].startswith("+"), command)
            self.assertEqual(
                push_commands[0][-1],
                f"{initial_target_head}:refs/heads/rescue/{initial_target_head}",
            )
            self.assertTrue(push_commands[1][-1].endswith(":refs/heads/main"), push_commands[1])

    def test_verifier_rejects_any_post_publication_tree_mismatch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            published = self.publish(source, source_sha, target)
            self.advance_target(root, target, "unexpected.txt")

            with replay_target_registered(), self.assertRaisesRegex(
                repository_projection.PublicationError,
                "target tree mismatch",
            ):
                repository_projection.verify_projection(
                    source_root=source,
                    source_sha=source_sha,
                    target_repository=target,
                    target_name=REPLAY_TARGET,
                    profile="company-internal",
                )

            self.assertTrue(published.verified)

    def test_existing_bootstrap_still_rejects_nonempty_destination(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _ = self.create_source_repository(root)
            destination = root / "existing"
            destination.mkdir()
            marker = destination / "keep.txt"
            marker.write_text("preserve me\n", encoding="utf-8")

            with self.assertRaisesRegex(
                repository_sync.SyncError,
                "destination is not empty",
            ):
                repository_sync.bootstrap_repository_content(
                    source,
                    destination,
                    profile="repository-content",
                )

            self.assertEqual(marker.read_text(encoding="utf-8"), "preserve me\n")
            self.assertEqual(tuple(destination.iterdir()), (marker,))

    def test_foreign_target_head_is_preserved_before_replacement(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, source_sha = self.create_source_repository(root)
            target, initial_target_head = self.create_target_repository(root)

            result = self.publish(source, source_sha, target)

            rescue_ref = f"refs/heads/rescue/{initial_target_head}"
            self.assertEqual(result.status, "published")
            self.assertEqual(result.parent_sha, initial_target_head)
            self.assertEqual(result.rescued_refs, (rescue_ref,))
            self.assertEqual(self.rescue_refs(target), {rescue_ref: initial_target_head})
            rescued_paths = self.run_git(
                target,
                "ls-tree",
                "-r",
                "--name-only",
                rescue_ref,
            ).stdout.splitlines()
            self.assertIn("manual-only.txt", rescued_paths)
            self.assertNotIn("manual-only.txt", self.target_paths(target))
            self.assertEqual(self.target_tree(target), result.tree_sha)

    def test_genuine_projection_head_is_replaced_without_rescue(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, first_source_sha = self.create_source_repository(root)
            target, _ = self.create_target_repository(root)
            first = self.publish(source, first_source_sha, target)
            self.write_files(source, {"public.txt": "updated public content\n"})
            second_source_sha = self.commit_all(source, "update public content")

            second = self.publish(source, second_source_sha, target)

            self.assertEqual(len(first.rescued_refs), 1)
            self.assertEqual(second.status, "published")
            self.assertEqual(second.parent_sha, first.target_head)
            self.assertEqual(second.rescued_refs, ())
            self.assertEqual(set(self.rescue_refs(target)), set(first.rescued_refs))

    def test_projection_commit_detection_requires_message_identity_and_at_most_one_parent(self):
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary) / "commits"
            self.initialize_work_repository(repository)
            self.write_files(repository, {"file.txt": "content\n"})
            base = self.commit_all(repository, "base")
            self.run_git(repository, "commit", "--quiet", "--allow-empty", "-m", "other")
            other = self.run_git(repository, "rev-parse", "HEAD").stdout.strip()
            tree = self.run_git(repository, "rev-parse", f"{base}^{{tree}}").stdout.strip()
            source_sha = "a" * 40
            publisher = repository_projection._git_environment()
            identity = {
                "name": publisher["GIT_COMMITTER_NAME"],
                "email": publisher["GIT_COMMITTER_EMAIL"],
            }
            message = f"chore(projection): publish repository-content from {source_sha}\n"
            trailer_message = (
                "feat: change\n\n"
                f"Projection-Source: {source_sha}\n"
                "Projection-Profile: repository-content\n"
            )
            genuine = repository_projection._create_commit(
                repository,
                tree,
                base,
                repository_projection.SourceCommit(
                    sha=source_sha,
                    parents=(),
                    author_name="Source Author",
                    author_email="source-author@example.invalid",
                    author_date="1700000000 +0200",
                    committer_date="1700000100 -0500",
                    message="feat: change\n",
                ),
                repository_projection.PublicationPolicy(profile="repository-content"),
            )
            legacy = self.commit_tree(repository, tree, [base], message, **identity)
            snapshot = self.commit_tree(
                repository,
                tree,
                [base],
                trailer_message + f"Projection-Snapshot: {'c' * 40}\n",
                **identity,
            )
            other_profile = self.commit_tree(
                repository,
                tree,
                [base],
                f"chore(projection): publish company-internal from {source_sha}\n",
                **identity,
            )
            foreign_cases = {
                "other profile": other_profile,
                "other committer": self.commit_tree(
                    repository,
                    tree,
                    [base],
                    message,
                    name="Projection Tests",
                    email="projection-tests@example.invalid",
                ),
                "other committer email": self.commit_tree(
                    repository,
                    tree,
                    [base],
                    message,
                    name=identity["name"],
                    email="projection-tests@example.invalid",
                ),
                "two parents": self.commit_tree(
                    repository,
                    tree,
                    [base, other],
                    message,
                    **identity,
                ),
                "extra message text": self.commit_tree(
                    repository,
                    tree,
                    [base],
                    message + "\nmanual note\n",
                    **identity,
                ),
                "manual message": self.commit_tree(
                    repository,
                    tree,
                    [base],
                    "manual change\n",
                    **identity,
                ),
                "trailers not at the end": self.commit_tree(
                    repository,
                    tree,
                    [base],
                    trailer_message + "\nmanual note\n",
                    **identity,
                ),
                "trailers in another order": self.commit_tree(
                    repository,
                    tree,
                    [base],
                    "feat: change\n\n"
                    "Projection-Profile: repository-content\n"
                    f"Projection-Source: {source_sha}\n",
                    **identity,
                ),
                "abbreviated source trailer": self.commit_tree(
                    repository,
                    tree,
                    [base],
                    trailer_message.replace(source_sha, source_sha[:12]),
                    **identity,
                ),
                "trailers with another committer": self.commit_tree(
                    repository,
                    tree,
                    [base],
                    trailer_message,
                    name="Projection Tests",
                    email="projection-tests@example.invalid",
                ),
            }

            self.assertEqual(
                self.run_git(repository, "cat-file", "commit", genuine).stdout.split("\n\n", 1)[1],
                trailer_message,
            )
            root_commit = self.commit_tree(repository, tree, [], message, **identity)
            for commit in (genuine, legacy, snapshot, root_commit):
                with self.subTest(genuine=commit):
                    self.assertTrue(
                        repository_projection._is_projection_commit(
                            repository,
                            commit,
                            "repository-content",
                        )
                    )
            self.assertTrue(
                repository_projection._is_projection_commit(
                    repository,
                    other_profile,
                    "company-internal",
                )
            )
            for case, commit in foreign_cases.items():
                with self.subTest(case=case):
                    self.assertFalse(
                        repository_projection._is_projection_commit(
                            repository,
                            commit,
                            "repository-content",
                        )
                    )


class RepositoryProjectionReportingTests(unittest.TestCase):
    target_name = "wbl-org/agent-context-main"
    rescue_ref = f"refs/heads/rescue/{'c' * 40}"

    def publication_result(self, rescued_refs: tuple[str, ...]):
        return repository_projection.PublicationResult(
            status="published",
            source_sha="a" * 40,
            target_name=self.target_name,
            profile="company-internal",
            target_head="b" * 40,
            parent_sha="c" * 40,
            tree_sha="d" * 40,
            attempts=1,
            included_paths=("README.md",),
            excluded_paths=(),
            verified=True,
            rescued_refs=rescued_refs,
        )

    def run_main(self, result, environment: dict[str, str]) -> tuple[int, str, str]:
        arguments = [
            "publish_repository_projection.py",
            "--source-root",
            ".",
            "--source-sha",
            "a" * 40,
            "--target-repository",
            self.target_name,
            "--profile",
            "company-internal",
        ]
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, environment, clear=True), mock.patch.object(
            sys,
            "argv",
            arguments,
        ), mock.patch.object(
            repository_projection,
            "publish_projection",
            return_value=result,
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            exit_code = repository_projection.main()
        return exit_code, stdout.getvalue(), stderr.getvalue()

    def test_verify_mode_checks_the_target_without_publishing(self):
        verification = repository_projection.VerificationResult(
            source_sha="a" * 40,
            target_name=self.target_name,
            profile="company-internal",
            target_head="b" * 40,
            tree_sha="d" * 40,
            included_paths=("README.md",),
            excluded_paths=("logs/x.json",),
        )
        arguments = ["--source-root", ".", "--source-sha", "a" * 40, "--target-repository", self.target_name,
                     "--profile", "company-internal", "--verify"]
        stdout = io.StringIO()
        with mock.patch.object(repository_projection, "verify_projection", return_value=verification) as verify, \
                mock.patch.object(repository_projection, "publish_projection") as publish, contextlib.redirect_stdout(stdout):
            self.assertEqual(repository_projection.main(arguments), 0)
        publish.assert_not_called()
        self.assertEqual(verify.call_args.kwargs["target_repository"], f"https://github.com/{self.target_name}.git")
        payload = json.loads(stdout.getvalue())
        self.assertEqual((payload["status"], payload["treeSha"], payload["excludedFileCount"]), ("verified", "d" * 40, 1))

        stderr = io.StringIO()
        failure = repository_projection.PublicationError("target tree mismatch")
        with mock.patch.object(repository_projection, "verify_projection", side_effect=failure), \
                contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(repository_projection.main(arguments), 1)
        self.assertIn("verification failed: target tree mismatch", stderr.getvalue())

    def test_rescue_under_github_actions_is_a_warning_with_job_summary(self):
        with tempfile.TemporaryDirectory() as temporary:
            summary = Path(temporary) / "summary.md"

            exit_code, stdout, stderr = self.run_main(
                self.publication_result((self.rescue_ref,)),
                {"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": os.fspath(summary)},
            )

            payload, end = json.JSONDecoder().raw_decode(stdout)
            annotations = [
                line for line in stdout[end:].splitlines() if line.startswith("::warning")
            ]
            self.assertEqual(exit_code, 0)
            self.assertEqual(payload["status"], "published")
            self.assertEqual(payload["rescuedRefs"], [self.rescue_ref])
            self.assertEqual(len(annotations), 1, stdout)
            self.assertTrue(
                annotations[0].startswith("::warning title=Manual target content preserved::")
            )
            self.assertIn(self.rescue_ref, annotations[0])
            self.assertIn(self.target_name, annotations[0])
            self.assertIn(self.rescue_ref, stderr)
            summary_text = summary.read_text(encoding="utf-8")
            self.assertIn(self.target_name, summary_text)
            self.assertIn(f"`{self.rescue_ref}`", summary_text)

    def test_rescue_outside_github_actions_is_reported_only_on_stderr(self):
        with tempfile.TemporaryDirectory() as temporary:
            summary = Path(temporary) / "summary.md"

            exit_code, stdout, stderr = self.run_main(
                self.publication_result((self.rescue_ref,)),
                {"GITHUB_STEP_SUMMARY": os.fspath(summary)},
            )

            self.assertEqual(exit_code, 0)
            self.assertEqual(json.loads(stdout)["rescuedRefs"], [self.rescue_ref])
            self.assertNotIn("::warning", stdout)
            self.assertIn(self.rescue_ref, stderr)
            self.assertFalse(summary.exists())

    def test_unwritable_job_summary_keeps_the_publication_successful(self):
        with tempfile.TemporaryDirectory() as temporary:
            exit_code, stdout, stderr = self.run_main(
                self.publication_result((self.rescue_ref,)),
                {"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": temporary},
            )

            payload, _ = json.JSONDecoder().raw_decode(stdout)
            self.assertEqual(exit_code, 0)
            self.assertEqual(payload["rescuedRefs"], [self.rescue_ref])
            self.assertIn("::warning title=Manual target content preserved::", stdout)
            self.assertIn("Unable to write the job summary", stderr)
            self.assertIn(self.rescue_ref, stderr)

    def test_json_payload_lists_the_excluded_paths(self):
        result = dataclasses.replace(
            self.publication_result(()),
            excluded_paths=("docs/leak.md", "logs/Development/run.json"),
        )

        exit_code, stdout, _ = self.run_main(result, {})

        payload = json.loads(stdout)
        self.assertEqual(exit_code, 0)
        self.assertEqual(payload["excludedPaths"], ["docs/leak.md", "logs/Development/run.json"])
        self.assertEqual(payload["excludedFileCount"], 2)

    def test_publication_without_rescue_reports_nothing(self):
        with tempfile.TemporaryDirectory() as temporary:
            summary = Path(temporary) / "summary.md"

            exit_code, stdout, stderr = self.run_main(
                self.publication_result(()),
                {"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": os.fspath(summary)},
            )

            self.assertEqual(exit_code, 0)
            self.assertEqual(json.loads(stdout)["rescuedRefs"], [])
            self.assertEqual(stderr, "")
            self.assertFalse(summary.exists())


class DerivedRepositoryWorkflowTests(unittest.TestCase):
    def test_workflow_has_exact_matrix_authentication_and_target_concurrency(self):
        workflow_path = ROOT / ".github" / "workflows" / "publish-derived-repositories.yml"
        workflow = json.loads(workflow_path.read_text(encoding="utf-8"))

        self.assertEqual(workflow["on"]["push"]["branches"], ["main"])
        self.assertEqual(workflow["on"]["workflow_dispatch"], {})
        job = workflow["jobs"]["publish"]
        self.assertEqual(
            job["if"],
            "github.repository == 'wbl-org/agent-context' && false",
        )
        self.assertFalse(job["strategy"]["fail-fast"])
        self.assertEqual(
            job["strategy"]["matrix"]["include"],
            [
                {
                    "target_repository": "wbl-org/agent-context-main",
                    "profile": "public",
                },
            ],
        )
        self.assertEqual(
            job["concurrency"],
            {
                "group": "derived-repository-${{ matrix.target_repository }}",
                "cancel-in-progress": False,
            },
        )

        app_token_step = next(
            step
            for step in job["steps"]
            if str(step.get("uses")).startswith("actions/create-github-app-token@")
        )
        self.assertEqual(app_token_step["with"]["app-id"], "${{ secrets.PROJECTION_APP_ID }}")
        self.assertEqual(
            app_token_step["with"]["private-key"],
            "${{ secrets.PROJECTION_APP_PRIVATE_KEY }}",
        )
        self.assertEqual(app_token_step["with"]["owner"], "wbl-org")
        self.assertEqual(app_token_step["with"]["repositories"], "agent-context-main")
        self.assertEqual(app_token_step["with"]["permission-contents"], "write")
        self.assertEqual(app_token_step["with"]["permission-workflows"], "write")
        checkout_step = next(
            step for step in job["steps"] if str(step.get("uses")).startswith("actions/checkout@")
        )
        self.assertEqual(checkout_step["with"]["fetch-depth"], 0)

    def test_release_workflow_mirrors_with_the_public_profile(self):
        workflow = (
            ROOT / ".github" / "workflows" / "publish-derived-repository-releases.yml"
        ).read_text(encoding="utf-8")

        self.assertIn("--profile public \\\n", workflow)
        self.assertNotIn("company-internal", workflow)

    def _push_filter_selects(self, path: str, patterns: list[str]) -> bool:
        selected = False
        for pattern in patterns:
            negated = pattern.startswith("!")
            if fnmatch.fnmatchcase(path, pattern[1:] if negated else pattern):
                selected = not negated
        return selected

    def test_push_path_filter_skips_only_paths_every_projection_excludes(self):
        workflow_path = ROOT / ".github" / "workflows" / "publish-derived-repositories.yml"
        workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
        patterns = workflow["on"]["push"]["paths"]
        profile_rules = {
            profile: repository_sync.load_rules(
                ROOT / repository_projection.PROJECTION_PROFILE_RULE_FILES[profile]
            )
            for profile in {*repository_projection.PUBLICATION_TARGETS.values(), "company-internal"}
        }
        excluded_roots = [
            pattern[1:].removesuffix("/**")
            for pattern in patterns
            if pattern.startswith("!")
        ]
        self.assertEqual(
            excluded_roots,
            ["logs/Development", "logs/PR_Reviewer", "docs/audits"],
        )

        skipped_records = [f"{root}/nested/run.json" for root in excluded_roots]
        readmes = [
            readme
            for root in excluded_roots
            for readme in (f"{root}/README", f"{root}/nested/README.md")
        ]
        candidates = [
            *repository_sync.list_tracked_files(ROOT),
            *skipped_records,
            *readmes,
        ]

        for path in candidates:
            if self._push_filter_selects(path, patterns):
                continue
            for profile, rules in profile_rules.items():
                with self.subTest(path=path, profile=profile):
                    self.assertFalse(repository_sync.path_is_included(path, rules))

        for path in skipped_records:
            with self.subTest(skipped=path):
                self.assertFalse(self._push_filter_selects(path, patterns))
        for path in [*readmes, "README.md", "scripts/publish_repository_projection.py"]:
            with self.subTest(selected=path):
                self.assertTrue(self._push_filter_selects(path, patterns))

    def test_copied_source_workflows_are_guarded_by_repository_identity(self):
        workflow_jobs = {
            "check-agent-context.yml": "checks",
            "publish-agent-context-release.yml": "publish-release",
            "publish-derived-repository-releases.yml": "publish-derived-releases",
            "refresh-generated-files.yml": "refresh",
            "refresh-knowledge-index.yml": "refresh-index",
            "refresh-skill-sync-lock.yml": "refresh-lock",
            "test-agent-context.yml": "tests",
        }
        for filename, job_name in workflow_jobs.items():
            with self.subTest(workflow=filename):
                workflow = (
                    ROOT / ".github" / "workflows" / filename
                ).read_text(encoding="utf-8")
                guard = "github.repository == 'wbl-org/agent-context'"
                header = f"\n  {job_name}:\n"
                self.assertIn(header, workflow)
                job = workflow.split(header, 1)[1]
                job = "\n".join(line for line in job.splitlines() if not line.lstrip().startswith("#"))
                disabled_guards = {
                    "publish-agent-context-release.yml": f"{guard} && false",
                    "publish-derived-repository-releases.yml": (
                        f"{guard} && github.ref == 'refs/heads/main' && "
                        "(github.event_name != 'workflow_run' || "
                        "github.event.workflow_run.conclusion == 'success') && false"
                    ),
                    "refresh-generated-files.yml": (
                        f"{guard} && github.ref == 'refs/heads/main' && false"
                    ),
                }
                if filename in disabled_guards:
                    lines = job.splitlines()
                    self.assertEqual(lines[0], "    if: >-")
                    end = next(i for i, line in enumerate(lines) if line.startswith("    runs-on:"))
                    self.assertEqual(
                        " ".join(line.strip() for line in lines[1:end]),
                        disabled_guards[filename],
                    )
                else:
                    self.assertTrue(
                        job.startswith(f"    if: {guard}\n")
                        or job.startswith(f"    if: >-\n      {guard} &&\n"),
                        f"{job_name} is not guarded by the repository identity",
                    )


class GitCaptureTests(unittest.TestCase):
    def test_git_output_is_captured_without_starting_a_thread(self):
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary)
            repository_projection._run_git(repository, ["init", "--quiet"])
            with mock.patch.object(threading.Thread, "start", side_effect=AssertionError("a thread started")):
                written = repository_projection._run_git(repository, ["hash-object", "-w", "--stdin"], input_bytes=b"content\n")
                missing = repository_projection._run_git(repository, ["rev-parse", "--verify", "--quiet", "--end-of-options", "missing"], check=False)
                with self.assertRaisesRegex(repository_projection.PublicationError, "missing"):
                    repository_projection._run_git(repository, ["cat-file", "-p", "missing"])

        self.assertEqual(written.returncode, 0)
        self.assertEqual(written.stdout.strip().decode(), hashlib.sha1(b"blob 8\x00content\n").hexdigest())
        self.assertEqual(written.stderr, b"")
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(missing.stdout, b"")


class GitOwnershipProtectionTests(unittest.TestCase):
    def test_git_calls_keep_gits_ownership_protection(self):
        completed = subprocess.CompletedProcess([], 0, stdout=b"", stderr=b"")
        with mock.patch.object(repository_sync, "run_bounded", return_value=completed) as run:
            repository_sync._run_git(Path("repository"), ["status"])
        self.assertFalse(any("safe.directory" in part for part in run.call_args.args[0]))
        with mock.patch.object(repository_projection, "run_bounded", return_value=completed) as run:
            repository_projection._run_git(Path("repository"), ["status"])
        self.assertFalse(any("safe.directory" in part for part in run.call_args.args[0]))


if __name__ == "__main__":
    unittest.main()
