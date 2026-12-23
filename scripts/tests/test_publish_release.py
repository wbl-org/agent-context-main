from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import publish_release
from github_api import ApiError, GitHubApi

SOURCE = "a" * 40
ARCHIVE = b"archive bytes"
NOW = datetime(2026, 9, 30, 1, 0, tzinfo=timezone.utc)


def release_plan(**changes: object) -> dict:
    plan = {
        "release": True,
        "reason": "release",
        "targetSha": SOURCE,
        "tag": "v2.22.0",
        "tagExists": False,
        "latest": True,
        "bump": "minor",
        "archiveName": "agent-context-v2.22.0.zip",
        "archiveSize": len(ARCHIVE),
        "archiveSha256": hashlib.sha256(ARCHIVE).hexdigest(),
    }
    plan.update(changes)
    return plan


class FakeGitHub(GitHubApi):
    def __init__(self):
        super().__init__("wbl-org/agent-context", runner=None)
        self.calls: list[tuple[str, str]] = []
        self.refs: dict[str, dict] = {}
        self.tag_objects: dict[str, dict] = {}
        self.releases: list[dict] = []
        self.next_id = 100
        self.corrupt_upload = False

    def new_id(self) -> int:
        self.next_id += 1
        return self.next_id

    def add_release(self, tag: str, draft: bool, assets: list[dict]) -> dict:
        release = {"id": self.new_id(), "tag_name": tag, "draft": draft, "assets": assets, "upload_url": f"https://uploads.github.com/repos/wbl-org/agent-context/releases/{self.next_id}/assets{{?name,label}}"}
        self.releases.append(release)
        return release

    def add_tag(self, tag: str, commit: str) -> None:
        self.tag_objects["t" * 40] = {"object": {"type": "commit", "sha": commit}}
        self.refs[f"refs/tags/{tag}"] = {"object": {"type": "tag", "sha": "t" * 40}}

    def get(self, endpoint):
        self.calls.append(("GET", endpoint))
        if endpoint.startswith("git/ref/tags/"):
            ref = self.refs.get("refs/tags/" + endpoint.removeprefix("git/ref/tags/"))
            if ref is None:
                raise ApiError("Not Found", 404)
            return ref
        if endpoint.startswith("git/tags/"):
            return self.tag_objects[endpoint.removeprefix("git/tags/")]
        if endpoint.startswith("releases/tags/"):
            tag = endpoint.removeprefix("releases/tags/")
            for release in self.releases:
                if release["tag_name"] == tag and not release["draft"]:
                    return release
            raise ApiError("Not Found", 404)
        raise AssertionError(endpoint)

    def list(self, endpoint, key=None):
        self.calls.append(("LIST", endpoint))
        return list(self.releases)

    def send(self, method, endpoint, body=None):
        self.calls.append((method, endpoint))
        if (method, endpoint) == ("POST", "git/tags"):
            sha = hashlib.sha1(json.dumps(body, sort_keys=True).encode()).hexdigest()
            self.tag_objects[sha] = {"object": {"type": body["type"], "sha": body["object"]}, "body": body}
            return {"sha": sha}
        if (method, endpoint) == ("POST", "git/refs"):
            if body["ref"] in self.refs:
                raise ApiError("Reference already exists", 422)
            self.refs[body["ref"]] = {"object": {"type": "tag", "sha": body["sha"]}}
            return {}
        if (method, endpoint) == ("POST", "releases"):
            return self.add_release(body["tag_name"], body["draft"], [])
        if method == "PATCH":
            release = next(item for item in self.releases if endpoint == f"releases/{item['id']}")
            release.update(body)
            return release
        if method == "DELETE":
            for release in self.releases:
                release["assets"] = [asset for asset in release["assets"] if endpoint != f"releases/assets/{asset['id']}"]
            return None
        raise AssertionError((method, endpoint))

    def upload(self, upload_url, name, data, content_type):
        self.calls.append(("UPLOAD", name))
        release = next(item for item in self.releases if upload_url == item["upload_url"])
        digest = "sha256:" + hashlib.sha256(b"other" if self.corrupt_upload else data).hexdigest()
        asset = {"id": self.new_id(), "name": name, "state": "uploaded", "size": len(data), "digest": digest}
        release["assets"].append(asset)
        return asset


class PublishReleaseTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeGitHub()

    def publish(self, plan: dict, archive: bytes = ARCHIVE) -> dict:
        return publish_release.publish(self.api, plan, "notes", archive, SOURCE, NOW)

    def test_new_tag_is_created_before_a_draft_that_is_published_after_its_upload(self):
        result = self.publish(release_plan())
        self.assertEqual(
            result,
            {"published": True, "reason": "release", "tag": "v2.22.0", "bump": "minor", "archive": "agent-context-v2.22.0.zip", "action": "created"},
        )
        self.assertEqual(
            [call for call in self.api.calls if call[0] != "GET"],
            [("POST", "git/tags"), ("POST", "git/refs"), ("LIST", "releases"), ("POST", "releases"), ("UPLOAD", "agent-context-v2.22.0.zip"), ("PATCH", f"releases/{self.api.releases[0]['id']}")],
        )
        tag_object = next(value for value in self.api.tag_objects.values() if "body" in value)["body"]
        self.assertEqual(tag_object["message"], "Agent Context v2.22.0")
        self.assertEqual(tag_object["tagger"]["date"], "2026-09-30T01:00:00Z")
        release = self.api.releases[0]
        self.assertEqual((release["draft"], release["make_latest"], release["body"]), (False, "true", "notes"))
        self.assertEqual(publish_release.verify(self.api, "v2.22.0", "agent-context-v2.22.0.zip", SOURCE)["archiveSize"], len(ARCHIVE))
        self.api.releases.clear()
        self.api.refs.clear()
        self.publish(release_plan(latest=False))
        self.assertEqual(self.api.releases[0]["make_latest"], "false")

    def test_existing_releases_are_resumed_without_edits(self):
        self.api.add_tag("v2.22.0", SOURCE)
        complete = self.api.add_release("v2.22.0", False, [{"id": 1, "name": "agent-context-v2.22.0.zip", "state": "uploaded", "size": 13}])
        result = self.publish(release_plan(tagExists=True))
        self.assertEqual(result["action"], "unchanged")
        self.assertIn("leaving it unchanged", result["notice"])
        self.assertFalse([call for call in self.api.calls if call[0] in ("POST", "PATCH", "DELETE", "UPLOAD")])

        complete["assets"] = [{"id": 2, "name": "agent-context-v2.22.0.zip", "state": "starter", "size": 0}]
        self.api.calls.clear()
        result = self.publish(release_plan(tagExists=True))
        self.assertEqual(result["action"], "archive-attached")
        self.assertEqual([call for call in self.api.calls if call[0] != "GET"], [("DELETE", "releases/assets/2"), ("UPLOAD", "agent-context-v2.22.0.zip")])
        self.assertEqual([asset["state"] for asset in complete["assets"]], ["uploaded"])

        self.api.releases.clear()
        draft = self.api.add_release("v2.22.0", True, [{"id": 3, "name": "agent-context-v2.22.0.zip", "state": "uploaded", "size": 5}])
        self.api.calls.clear()
        result = self.publish(release_plan(tagExists=True))
        self.assertEqual(result["action"], "draft-resumed")
        self.assertNotIn(("POST", "releases"), self.api.calls)
        self.assertIn(("DELETE", "releases/assets/3"), self.api.calls)
        self.assertFalse(draft["draft"])
        self.assertEqual([asset["size"] for asset in draft["assets"]], [len(ARCHIVE)])

    def test_a_concurrent_tag_creation_fails_before_any_release(self):
        self.api.add_tag("v2.22.0", SOURCE)
        with self.assertRaises(ApiError) as caught:
            self.publish(release_plan())
        self.assertEqual(caught.exception.status, 422)
        self.assertEqual(self.api.releases, [])

    def test_plan_mismatches_publish_nothing(self):
        self.assertEqual(
            self.publish(release_plan(release=False, reason="superseded")),
            {"published": False, "reason": "superseded", "notice": f"No release for {SOURCE}: superseded."},
        )
        cases = (
            (release_plan(targetSha="b" * 40), ARCHIVE, "does not match source"),
            (release_plan(tag="2.22.0"), ARCHIVE, "not a release version"),
            (release_plan(tag="v2.22.0\n"), ARCHIVE, "not a release version"),
            (release_plan(archiveName="agent-context.zip"), ARCHIVE, "does not match tag"),
            (release_plan(), ARCHIVE + b"!", "the plan recorded"),
        )
        for plan, archive, message in cases:
            with self.subTest(message):
                with self.assertRaisesRegex(publish_release.CheckFailed, message):
                    self.publish(plan, archive)
        with self.assertRaisesRegex(publish_release.CheckFailed, "does not match tag"):
            publish_release.publish(self.api, release_plan(), "notes", ARCHIVE, SOURCE, NOW, "agent-context-main")
        derived = release_plan(archiveName="agent-context-main-v2.22.0.zip")
        with self.assertRaisesRegex(publish_release.CheckFailed, "does not match tag"):
            publish_release.check_plan(derived, SOURCE)
        publish_release.check_plan(derived, SOURCE, ARCHIVE, "agent-context-main")
        self.assertEqual(self.api.calls, [])

    def test_a_plan_without_a_bump_reports_null(self):
        self.assertEqual(self.publish(release_plan(bump=None))["bump"], "null")

    def test_a_mismatched_upload_fails_before_publication(self):
        self.api.corrupt_upload = True
        with self.assertRaisesRegex(publish_release.CheckFailed, "does not match the planned archive"):
            self.publish(release_plan())
        self.assertTrue(self.api.releases[0]["draft"])

    def test_verify_checks_the_tag_release_and_archive(self):
        self.api.add_tag("v2.22.0", SOURCE)
        release = self.api.add_release("v2.22.0", False, [{"id": 1, "name": "agent-context-v2.22.0.zip", "state": "uploaded", "size": 13}])
        self.assertTrue(publish_release.verify(self.api, "v2.22.0", "agent-context-v2.22.0.zip", SOURCE)["verified"])
        cases = (
            ("b" * 40, lambda: None, "expected commit"),
            (SOURCE, lambda: release.update(draft=True), "still a draft"),
            (SOURCE, lambda: release.update(draft=False, assets=[{"id": 1, "name": "agent-context-v2.22.0.zip", "state": "starter", "size": 13}]), "does not carry"),
            (SOURCE, lambda: release.update(assets=[]), "does not carry"),
        )
        for source, change, message in cases:
            with self.subTest(message):
                change()
                with self.assertRaisesRegex(publish_release.CheckFailed, message):
                    publish_release.verify(self.api, "v2.22.0", "agent-context-v2.22.0.zip", source)

    def test_command_line_writes_step_outputs_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "plan.json").write_text(json.dumps(release_plan()), encoding="utf-8")
            (folder / "notes.md").write_text("notes", encoding="utf-8")
            (folder / "archive.zip").write_bytes(ARCHIVE)
            outputs = folder / "outputs"
            arguments = ["--repository", "wbl-org/agent-context", "--github-output", str(outputs), "publish", "--plan", str(folder / "plan.json"), "--notes", str(folder / "notes.md"), "--archive", str(folder / "archive.zip"), "--source-sha", SOURCE]
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = publish_release.main(arguments, api=self.api, now=NOW)
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(stdout.getvalue())["tag"], "v2.22.0")
            self.assertEqual(
                outputs.read_text(encoding="utf-8").splitlines(),
                ["reason=release", "published=true", "tag=v2.22.0", "bump=minor", "archive=agent-context-v2.22.0.zip"],
            )
            (folder / "plan.json").write_text(json.dumps(release_plan(targetSha="b" * 40)), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
                self.assertEqual(publish_release.main(arguments, api=self.api, now=NOW), 1)
                self.assertEqual(publish_release.main(arguments[:-1] + ["main"], api=self.api, now=NOW), 2)
                self.assertEqual(publish_release.main(arguments[:-1] + [SOURCE + "\n"], api=self.api, now=NOW), 2)
                self.assertEqual(publish_release.main(arguments[:6] + [str(folder / "missing.json")] + arguments[7:], api=self.api, now=NOW), 2)
            (folder / "notes.md").unlink()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
                self.assertEqual(publish_release.main(arguments, api=self.api, now=NOW), 1)
                (folder / "plan.json").write_text(json.dumps(release_plan()), encoding="utf-8")
                self.assertEqual(publish_release.main(arguments, api=self.api, now=NOW), 2)
            self.assertIn("::error::publish_release: ", stderr.getvalue())
            self.assertIn("does not match source", stderr.getvalue())
            self.assertIn("notes.md", stderr.getvalue())
            stderr = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
                self.assertEqual(publish_release.main(["--repository", "agent-context"] + arguments[2:], api=self.api, now=NOW), 2)
            self.assertEqual(stderr.getvalue(), "::error::publish_release: pass --repository OWNER/REPO\n")


if __name__ == "__main__":
    unittest.main()
