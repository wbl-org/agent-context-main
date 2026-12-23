#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).with_name("fetch-review-context.py")
SPEC = importlib.util.spec_from_file_location("fetch_review_context", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def make_context() -> dict:
    return {
        "pull_request": {"head_sha": "head-a"},
        "conversation_comments": [
            {
                "id": "comment-1",
                "url": "https://example.test/comment-1",
                "body": "First",
                "createdAt": "2026-07-20T10:00:00Z",
                "updatedAt": "2026-07-20T10:00:00Z",
                "author": {"login": "reviewer"},
            }
        ],
        "reviews": [
            {
                "id": "review-1",
                "url": "https://example.test/review-1",
                "body": "Review",
                "state": "COMMENTED",
                "submittedAt": "2026-07-20T10:05:00Z",
                "author": {"login": "reviewer"},
            }
        ],
        "review_threads": [
            {
                "id": "thread-1",
                "isResolved": False,
                "isOutdated": False,
                "path": "src/file.ts",
                "line": 10,
                "diffSide": "RIGHT",
                "startLine": None,
                "startDiffSide": None,
                "originalLine": 10,
                "originalStartLine": None,
                "resolvedBy": None,
                "comments": {
                    "nodes": [
                        {
                            "id": "thread-comment-1",
                            "url": "https://example.test/thread-comment-1",
                            "body": "Fix this",
                            "createdAt": "2026-07-20T10:10:00Z",
                            "updatedAt": "2026-07-20T10:10:00Z",
                            "author": {"login": "reviewer"},
                            "replyTo": None,
                        }
                    ]
                },
            }
        ],
    }


def edited_context() -> dict:
    context = make_context()
    context["conversation_comments"][0]["body"] = "Edited"
    return context


class FeedbackSnapshotTests(unittest.TestCase):
    def make_context(self) -> dict:
        return make_context()

    def test_anchor_side_changes_feedback_fingerprint(self) -> None:
        baseline = MODULE.build_feedback_snapshot(make_context())
        for field, value in (("diffSide", "LEFT"), ("startDiffSide", "RIGHT")):
            current_context = make_context()
            current_context["review_threads"][0][field] = value
            current = MODULE.build_feedback_snapshot(current_context)
            with self.subTest(field=field):
                self.assertFalse(MODULE.compare_feedback_snapshots(baseline, current)["stable"])

    def test_head_change_does_not_change_feedback_fingerprint(self) -> None:
        baseline_context = self.make_context()
        current_context = deepcopy(baseline_context)
        current_context["pull_request"]["head_sha"] = "head-b"

        baseline = MODULE.build_feedback_snapshot(baseline_context)
        current = MODULE.build_feedback_snapshot(current_context)
        comparison = MODULE.compare_feedback_snapshots(baseline, current)

        self.assertTrue(comparison["stable"])
        self.assertTrue(comparison["head_changed"])

    def test_new_top_level_comment_changes_feedback_fingerprint(self) -> None:
        baseline_context = self.make_context()
        current_context = deepcopy(baseline_context)
        current_context["conversation_comments"].append(
            {
                "id": "comment-2",
                "url": "https://example.test/comment-2",
                "body": "New blocking feedback",
                "createdAt": "2026-07-20T10:15:00Z",
                "updatedAt": "2026-07-20T10:15:00Z",
                "author": {"login": "reviewer"},
            }
        )

        baseline = MODULE.build_feedback_snapshot(baseline_context)
        current = MODULE.build_feedback_snapshot(current_context)

        self.assertFalse(MODULE.compare_feedback_snapshots(baseline, current)["stable"])
        self.assertEqual(current["counts"]["conversation_comments"], 2)
        self.assertEqual(current["latest"]["conversation_comment"]["id"], "comment-2")

    def test_updated_comment_body_changes_feedback_fingerprint(self) -> None:
        baseline_context = self.make_context()
        current_context = deepcopy(baseline_context)
        current_context["conversation_comments"][0]["body"] = "Updated request"
        current_context["conversation_comments"][0]["updatedAt"] = (
            "2026-07-20T10:20:00Z"
        )

        baseline = MODULE.build_feedback_snapshot(baseline_context)
        current = MODULE.build_feedback_snapshot(current_context)

        self.assertFalse(MODULE.compare_feedback_snapshots(baseline, current)["stable"])

    def test_thread_state_change_changes_feedback_fingerprint(self) -> None:
        baseline_context = self.make_context()
        current_context = deepcopy(baseline_context)
        current_context["review_threads"][0]["isResolved"] = True
        current_context["review_threads"][0]["resolvedBy"] = {"login": "maintainer"}

        baseline = MODULE.build_feedback_snapshot(baseline_context)
        current = MODULE.build_feedback_snapshot(current_context)

        self.assertFalse(MODULE.compare_feedback_snapshots(baseline, current)["stable"])

    def test_collection_order_does_not_change_feedback_fingerprint(self) -> None:
        context = self.make_context()
        context["conversation_comments"].append(
            {
                "id": "comment-2",
                "url": "https://example.test/comment-2",
                "body": "Second",
                "createdAt": "2026-07-20T10:15:00Z",
                "updatedAt": "2026-07-20T10:15:00Z",
                "author": {"login": "reviewer"},
            }
        )
        reordered = deepcopy(context)
        reordered["conversation_comments"].reverse()

        self.assertEqual(
            MODULE.build_feedback_snapshot(context)["feedback_fingerprint"],
            MODULE.build_feedback_snapshot(reordered)["feedback_fingerprint"],
        )


class FetchTests(unittest.TestCase):
    def test_gh_output_is_read_as_utf8(self) -> None:
        completed = subprocess.CompletedProcess(["gh"], 0, stdout="Déjà vu — ✓", stderr="")
        with mock.patch.object(MODULE, "run_captured", return_value=completed) as run:
            self.assertEqual(MODULE.run(["gh", "api"]), "Déjà vu — ✓")
        self.assertEqual(run.call_args.kwargs["encoding"], "utf-8")
        self.assertEqual(run.call_args.kwargs["errors"], "replace")

    def test_pull_request_url(self) -> None:
        url = "https://github.com/Owner/Repo/pull/39"
        self.assertEqual(MODULE.resolve_target(None, url), ("Owner", "Repo", 39))
        self.assertEqual(
            MODULE.resolve_target("owner/repo", f"{url}/files#diff-1"), ("Owner", "Repo", 39)
        )
        self.assertEqual(MODULE.resolve_target("owner/repo", "12"), ("owner", "repo", 12))
        self.assertIsNone(MODULE.resolve_target(None, None))
        for repo, pr in (
            ("other/repo", url),
            (None, "12"),
            ("owner/repo", "twelve"),
            ("owner/repo", "https://github.com/owner/repo/issues/12"),
            ("owner/repo", None),
            ("owner", "12"),
        ):
            with self.subTest(repo=repo, pr=pr), self.assertRaises(ValueError):
                MODULE.resolve_target(repo, pr)

    def test_until_stable(self) -> None:
        cases = (
            ([make_context(), make_context()], {"stable": True, "attempts": 2}),
            ([make_context(), edited_context(), edited_context()], {"stable": True, "attempts": 3}),
            ([make_context(), edited_context(), make_context()], {"stable": False, "attempts": 3}),
        )
        for contexts, expected in cases:
            with self.subTest(expected=expected), mock.patch.object(
                MODULE, "fetch_review_context", side_effect=contexts
            ) as fetch:
                result, stability = MODULE.fetch_until_stable("owner", "repo", 1, 3, 0)
                self.assertEqual(stability, expected)
                self.assertIs(result, contexts[expected["attempts"] - 1])
                self.assertEqual(fetch.call_count, expected["attempts"])

    def test_object_read(self) -> None:
        node = {
            "__typename": "PullRequestReviewComment",
            "id": "PRRC_1",
            "url": "https://example.test/review-comment",
            "body": "Fix this",
            "createdAt": "2026-07-20T10:10:00Z",
            "updatedAt": "2026-07-20T10:12:00Z",
            "path": "src/file.ts",
            "line": 10,
            "originalLine": 9,
            "author": {"login": "reviewer"},
            "replyTo": {"id": "PRRC_0"},
        }
        with mock.patch.object(MODULE, "run_json", return_value={}) as run_json:
            MODULE.graphql("query", {"cursor": "@notes.txt", "owner": "123", "number": 7, "after": None})
        self.assertEqual(
            run_json.call_args.args[0],
            ["gh", "api", "graphql", "-f", "query=query", "-f", "cursor=@notes.txt", "-f", "owner=123", "-F", "number=7"],
        )
        with mock.patch.object(MODULE, "graphql", return_value={"data": {"node": node}}) as graphql:
            result = MODULE.fetch_object("PRRC_1")
        self.assertEqual(graphql.call_args.args[1], {"id": "PRRC_1"})
        self.assertEqual(result["type"], "PullRequestReviewComment")
        self.assertEqual(result["author"], "reviewer")
        self.assertEqual(result["replyTo"], "PRRC_0")
        self.assertEqual((result["path"], result["line"], result["originalLine"]), ("src/file.ts", 10, 9))
        self.assertEqual(list(result)[-1], "body")
        self.assertNotIn("state", result)
        for bad in (None, {**node, "id": "PRRC_2"}, {"__typename": "PullRequest", "id": "PRRC_1"}):
            with self.subTest(node=bad), mock.patch.object(
                MODULE, "graphql", return_value={"data": {"node": bad}}
            ), self.assertRaises(MODULE.GitHubCliError):
                MODULE.fetch_object("PRRC_1")

    def test_the_context_names_the_viewer_that_fetched_it(self):
        page = {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}
        pull_request = {
            "number": 7, "url": "https://github.com/o/r/pull/7", "title": "t", "state": "OPEN",
            "headRefName": "h", "baseRefName": "main", "headRefOid": "a" * 40,
            "comments": page, "reviews": page, "reviewThreads": page,
        }
        payload = {"data": {"viewer": {"login": "WBLD4A"}, "repository": {"pullRequest": pull_request}}}
        with mock.patch.object(MODULE, "graphql", return_value=payload):
            context = MODULE.fetch_review_context("o", "r", 7)
        self.assertEqual(context["pull_request"]["viewer"], "WBLD4A")
        self.assertIn("viewer { login }", MODULE.PR_QUERY)


class CommandLineTests(unittest.TestCase):
    def run_main(self, argv: list[str], contexts: list[dict] | None = None) -> tuple[int, str]:
        stdout = io.StringIO()
        with mock.patch.object(MODULE, "ensure_authenticated") as authenticate, mock.patch.object(
            MODULE, "fetch_review_context", side_effect=contexts or []
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            status = MODULE.main(argv)
        self.authenticated = authenticate.called
        return status, stdout.getvalue()

    def test_invalid_arguments_exit_2(self) -> None:
        for argv in (
            ["--pr", "12"],
            ["--repo", "owner/repo"],
            ["--repo", "other/repo", "--pr", "https://github.com/owner/repo/pull/1"],
            ["--object", "PRRC_1", "--pr", "12"],
            ["--object", "PRRC_1", "--until-stable"],
            ["--until-stable", "--attempts", "1"],
            ["--interval", "-1"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_main(argv)[0], 2)
                self.assertFalse(self.authenticated)

    def test_until_stable_exit_status(self) -> None:
        argv = ["--pr", "https://github.com/owner/repo/pull/1", "--until-stable", "--attempts", "2"]
        status, output = self.run_main([*argv, "--snapshot-only"], [make_context(), edited_context()])
        self.assertEqual(status, 3)
        self.assertEqual(json.loads(output)["stability"], {"stable": False, "attempts": 2})
        status, output = self.run_main(argv, [make_context(), make_context()])
        self.assertEqual(status, 0)
        payload = json.loads(output)
        self.assertEqual(payload["stability"], {"stable": True, "attempts": 2})
        self.assertIn("feedback_snapshot", payload)

    def test_verify_snapshot_exits_3_when_the_head_changed(self) -> None:
        moved = make_context()
        moved["pull_request"]["head_sha"] = "head-b"
        with tempfile.TemporaryDirectory() as directory:
            baseline = Path(directory) / "baseline.json"
            baseline.write_text(json.dumps(MODULE.build_feedback_snapshot(make_context())), encoding="utf-8")
            argv = ["--pr", "https://github.com/owner/repo/pull/1", "--verify-snapshot", str(baseline)]
            self.assertEqual(self.run_main(argv, [make_context()])[0], 0)
            status, output = self.run_main(argv, [moved])
        self.assertEqual(status, 3)
        self.assertTrue(json.loads(output)["head_changed"])

    def test_object_errors_exit_1(self) -> None:
        with mock.patch.object(MODULE, "graphql", return_value={"data": {"node": None}}):
            self.assertEqual(self.run_main(["--object", "PRRC_1"])[0], 1)
        self.assertTrue(self.authenticated)


if __name__ == "__main__":
    unittest.main()
