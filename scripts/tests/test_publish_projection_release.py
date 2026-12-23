from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "tests"))

import publish_projection_release
import publish_repository_projection
from test_publish_release import FakeGitHub

TARGET = "wbl-org/agent-context-main"
PROFILE = "company-internal"
NOW = datetime(2026, 11, 10, 18, 0, tzinfo=timezone.utc)


class FakeDerivedGitHub(FakeGitHub):
    def __init__(self):
        super().__init__()
        self.repository = TARGET
        self.archives: dict[str, bytes] = {}

    def list(self, endpoint, key=None):
        if endpoint == "git/matching-refs/tags/v":
            self.calls.append(("LIST", endpoint))
            return [{"ref": ref} for ref in sorted(self.refs) if ref.startswith("refs/tags/v")]
        return super().list(endpoint, key)

    def upload(self, upload_url, name, data, content_type):
        self.archives[name] = data
        return super().upload(upload_url, name, data, content_type)


class PublishProjectionReleaseTests(unittest.TestCase):
    def setUp(self):
        # The canonical target maps to the denylist `public` profile; this suite mirrors
        # tags of the replayed company-internal profile, so it registers that mapping.
        registered = mock.patch.dict(
            publish_repository_projection.PUBLICATION_TARGETS,
            {TARGET: PROFILE},
        )
        registered.start()
        self.addCleanup(registered.stop)
        temporary = tempfile.TemporaryDirectory(prefix="projection-release-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.git(self.source, "init", "--quiet", "--initial-branch=main")
        self.git(self.source, "config", "user.name", "Release Tests")
        self.git(self.source, "config", "user.email", "release-tests@example.invalid")
        self.write(".agents/company-internal-paths.txt", (ROOT / ".agents" / "company-internal-paths.txt").read_text(encoding="utf-8"))
        self.write("README.md", "source readme\n")
        self.write(".cache/state.txt", "excluded\n")
        self.first = self.commit("feat: first release", tag="v1.0.0")

        self.target = self.root / "target.git"
        self.target.mkdir()
        self.git(self.target, "init", "--quiet", "--bare", "--initial-branch=main")
        seed = self.root / "seed"
        seed.mkdir()
        self.git(seed, "init", "--quiet", "--initial-branch=main")
        self.git(seed, "-c", "user.name=Seed", "-c", "user.email=seed@example.invalid", "commit", "--quiet", "--allow-empty", "-m", "seed")
        self.git(seed, "push", "--quiet", os.fspath(self.target), "main")
        self.api = FakeDerivedGitHub()

    def git(self, repository: Path, *arguments: str) -> str:
        completed = subprocess.run(["git", "-C", os.fspath(repository), *arguments], capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            self.fail(f"git {' '.join(arguments)} failed: {completed.stderr}")
        return completed.stdout.strip()

    def write(self, path: str, content: str) -> None:
        destination = self.source / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")

    def commit(self, message: str, tag: str | None = None) -> str:
        self.git(self.source, "add", "-A")
        self.git(self.source, "commit", "--quiet", "-m", message)
        sha = self.git(self.source, "rev-parse", "HEAD")
        if tag:
            self.git(self.source, "tag", tag)
        return sha

    def project(self, source_sha: str) -> str:
        result = publish_repository_projection.publish_projection(
            source_root=self.source,
            source_sha=source_sha,
            target_repository=self.target,
            target_name=TARGET,
            profile=PROFILE,
        )
        return result.target_head

    def run_main(self, *extra: str) -> tuple[int, dict | None, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = ["--source-root", os.fspath(self.source), "--target-repository", TARGET, "--profile", PROFILE, "--target-url", os.fspath(self.target), *extra]
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = publish_projection_release.main(argv, api=self.api, now=NOW)
        return code, json.loads(stdout.getvalue()) if stdout.getvalue() else None, stderr.getvalue()

    def test_a_projected_source_tag_is_mirrored_on_its_projection_commit(self):
        derived = self.project(self.first)

        code, payload, _ = self.run_main()

        self.assertEqual(code, 0)
        [result] = payload["releases"]
        self.assertEqual((result["tag"], result["status"], result["commit"], result["latest"]), ("v1.0.0", "created", derived, True))
        self.assertEqual(self.api.tag_target("v1.0.0"), ("commit", derived))
        [release] = self.api.releases
        self.assertFalse(release["draft"])
        self.assertEqual(release["make_latest"], "true")
        self.assertIn(self.first, release["body"])
        with zipfile.ZipFile(io.BytesIO(self.api.archives["agent-context-main-v1.0.0.zip"])) as bundle:
            self.assertEqual(bundle.comment.decode("ascii"), derived)
            self.assertIn("agent-context-main-v1.0.0/README.md", bundle.namelist())
            self.assertNotIn("agent-context-main-v1.0.0/.cache/state.txt", bundle.namelist())

    def test_a_tag_without_its_projection_is_pending_and_fails_only_when_named(self):
        self.project(self.first)
        self.write("README.md", "changed\n")
        self.commit("feat: second release", tag="v1.1.0")

        code, payload, stderr = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual([(item["tag"], item["status"]) for item in payload["releases"]], [("v1.0.0", "created"), ("v1.1.0", "pending")])
        self.assertIn("v1.1.0 has no projection commit", stderr)

        code, payload, _ = self.run_main("--tag", "v1.1.0")
        self.assertEqual(code, 1)
        self.assertEqual(payload["releases"][0]["status"], "pending")

    def test_a_rerun_leaves_the_mirrored_release_unchanged(self):
        self.project(self.first)
        self.assertEqual(self.run_main()[0], 0)
        tag_creations = self.api.calls.count(("POST", "git/tags"))

        code, payload, _ = self.run_main()

        self.assertEqual(code, 0)
        self.assertEqual(payload["releases"][0]["status"], "unchanged")
        self.assertEqual(self.api.calls.count(("POST", "git/tags")), tag_creations)
        self.assertEqual(len(self.api.releases), 1)

    def test_a_derived_tag_on_another_commit_fails_without_publishing(self):
        self.project(self.first)
        self.api.add_tag("v1.0.0", "b" * 40)

        code, payload, stderr = self.run_main()

        self.assertEqual(code, 1)
        self.assertEqual(payload["releases"][0]["status"], "failed")
        self.assertIn("expected projection commit", stderr)
        self.assertEqual(self.api.releases, [])

    def test_a_failed_tag_does_not_stop_a_newer_one(self):
        self.project(self.first)
        self.write("README.md", "second\n")
        derived = self.project(self.commit("feat: second release", tag="v1.1.0"))
        self.api.add_tag("v1.0.0", "b" * 40)

        code, payload, _ = self.run_main()

        self.assertEqual(code, 1)
        self.assertEqual(
            [(item["tag"], item["status"], item.get("commit")) for item in payload["releases"]],
            [("v1.0.0", "failed", None), ("v1.1.0", "created", derived)],
        )

    def test_an_unexpected_error_on_one_tag_is_failed_and_does_not_stop_a_newer_one(self):
        self.project(self.first)
        self.write("README.md", "second\n")
        derived = self.project(self.commit("feat: second release", tag="v1.1.0"))
        real = publish_projection_release.mirror_release

        def flaky(*args, **kwargs):
            if kwargs["tag"] == "v1.0.0":
                raise KeyError("id")
            return real(*args, **kwargs)

        with mock.patch.object(publish_projection_release, "mirror_release", flaky):
            code, payload, stderr = self.run_main()

        self.assertEqual(code, 1)
        self.assertEqual(
            [(item["tag"], item["status"], item.get("commit")) for item in payload["releases"]],
            [("v1.0.0", "failed", None), ("v1.1.0", "created", derived)],
        )
        self.assertIn("v1.0.0: 'id'", stderr)

    def test_a_tag_on_an_older_commit_with_the_recurring_tree_stays_valid(self):
        derived = self.project(self.first)
        self.assertEqual(self.run_main()[0], 0)
        self.write("README.md", "changed\n")
        self.project(self.commit("fix: change the readme"))
        self.write("README.md", "source readme\n")
        newest = self.project(self.commit("revert: restore the readme"))
        self.assertNotEqual(newest, derived)

        code, payload, _ = self.run_main("--tag", "v1.0.0")

        self.assertEqual(code, 0)
        self.assertEqual((payload["releases"][0]["status"], payload["releases"][0]["commit"]), ("unchanged", derived))

    def test_a_source_commit_with_a_no_op_projection_matches_the_earlier_commit(self):
        derived = self.project(self.first)
        self.write(".cache/state.txt", "still excluded\n")
        second = self.commit("fix: change an excluded path", tag="v1.0.1")
        self.assertEqual(self.project(second), derived)

        code, payload, _ = self.run_main()

        self.assertEqual(code, 0)
        self.assertEqual([(item["tag"], item["commit"]) for item in payload["releases"]], [("v1.0.0", derived), ("v1.0.1", derived)])
        latest = {release["tag_name"]: release["make_latest"] for release in self.api.releases}
        self.assertEqual(latest, {"v1.0.0": "true", "v1.0.1": "true"})

    def test_an_older_tag_mirrored_after_a_newer_one_is_not_latest(self):
        self.project(self.first)
        self.api.refs["refs/tags/v2.0.0"] = {"object": {"type": "commit", "sha": "c" * 40}}

        code, payload, _ = self.run_main("--tag", "v1.0.0")

        self.assertEqual(code, 0)
        self.assertFalse(payload["releases"][0]["latest"])
        self.assertEqual(self.api.releases[0]["make_latest"], "false")

    def test_a_tag_whose_commit_lacks_the_public_rules_predates_the_profile(self):
        with mock.patch.dict(publish_repository_projection.PUBLICATION_TARGETS, {TARGET: "public"}):
            self.assertFalse((self.source / ".agents" / "public-paths.txt").exists())
            argv = ["--source-root", os.fspath(self.source), "--target-repository", TARGET, "--profile", "public", "--target-url", os.fspath(self.target)]
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
                code = publish_projection_release.main(argv, api=self.api, now=NOW)

        payload = json.loads(stdout.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(
            [(item["tag"], item["status"], item["sourceSha"]) for item in payload["releases"]],
            [("v1.0.0", "predates", self.first)],
        )
        self.assertEqual(self.api.releases, [])
        self.assertNotIn(("POST", "git/tags"), self.api.calls)

    def test_only_the_highest_source_tags_are_considered(self):
        self.git(self.source, "tag", "v0.9.0", self.first)
        self.git(self.source, "tag", "not-a-version", self.first)
        self.assertEqual(publish_projection_release.source_release_tags(self.source, 1), ["v1.0.0"])
        self.assertEqual(publish_projection_release.source_release_tags(self.source, 5), ["v1.0.0", "v0.9.0"])

    def test_invalid_arguments_are_refused(self):
        self.assertEqual(self.run_main("--tag", "1.0.0")[0], 2)
        self.assertEqual(self.run_main("--latest", "0")[0], 2)


if __name__ == "__main__":
    unittest.main()
