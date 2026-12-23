from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import pr_change_inventory as inv


def pull_request(number: int, author: str = "WBLD4A", head: str = "feature", owner: str = "owner") -> dict:
    return {
        "number": number,
        "url": f"https://github.com/owner/repo/pull/{number}",
        "title": f"PR {number}",
        "isDraft": False,
        "author": {"login": author},
        "headRefName": head,
        "headRefOid": f"{number:040d}",
        "baseRefName": "main",
        "headRepositoryOwner": {"login": owner},
    }


def commit(oid: str, date: str, author: str | None = "WBLD4A", committer: str | None = "web-flow") -> dict:
    return {
        "commit": {
            "oid": oid,
            "committedDate": date,
            "author": {"user": {"login": author} if author else None},
            "committer": {"user": {"login": committer} if committer else None},
        }
    }


def page(nodes: list, cursor: str | None = None) -> dict:
    return {"pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor}, "nodes": nodes}


class FakeGitHub:
    def __init__(self, pull_request_pages: list[dict], commits: dict[int, list[dict]], rest: dict[str, object] | None = None):
        self.pull_request_pages = pull_request_pages
        self.commits = commits
        self.rest = rest or {}
        self.calls: list[list[str]] = []
        self.numbers: list[int] = []

    def __call__(self, arguments: list[str]) -> str:
        self.calls.append(arguments)
        if arguments[:2] != ["api", "graphql"]:
            endpoint = arguments[1].removeprefix("repos/owner/repo/")
            return json.dumps(self.rest[endpoint])
        variables = dict(argument.split("=", 1) for argument in arguments[3::2])
        cursor = variables.get("cursor")
        if "pullRequest(number" in variables["query"]:
            self.numbers.append(int(variables["number"]))
            pages = self.commits[int(variables["number"])]
            data = {"repository": {"pullRequest": {"commits": pages[int(cursor or 0)]}}}
        else:
            data = {"repository": {"pullRequests": self.pull_request_pages[int(cursor or 0)]}}
        return json.dumps({"data": data})


class LatestTests(unittest.TestCase):
    def test_newest_author_commit_by_commit_date_wins(self):
        runner = FakeGitHub(
            [
                page([pull_request(1), pull_request(2, author="someone")], cursor="1"),
                page([pull_request(3), pull_request(4)]),
            ],
            {
                1: [page([commit("a1", "2026-09-20T10:00:00Z")], cursor="1"), page([commit("a2", "2026-09-28T10:00:00Z")])],
                3: [page([commit("c1", "2026-09-27T10:00:00Z"), commit("c2", "2026-09-29T10:00:00Z", author="someone", committer="someone")])],
                4: [page([commit("d1", "2026-09-26T10:00:00Z", author="someone", committer="WBLD4A")])],
            },
        )
        report, status = inv.latest_reviewable(inv.GitHub("owner/repo", runner), "WBLD4A")
        self.assertEqual(status, 0)
        self.assertEqual(report["selected"]["number"], 1)
        self.assertEqual(report["selected"]["newestCommit"], {"oid": "a2", "committedDate": "2026-09-28T10:00:00Z"})
        self.assertEqual([candidate["number"] for candidate in report["candidates"]], [1, 3, 4])
        self.assertFalse(report["ambiguous"])
        self.assertEqual(runner.numbers, [1, 1, 3, 4])

    def test_shared_commit_or_equal_date_is_ambiguous(self):
        for label, second in (
            ("shared commit", commit("same", "2026-09-28T10:00:00Z")),
            ("equal date", commit("other", "2026-09-28T12:00:00+02:00")),
        ):
            with self.subTest(label):
                runner = FakeGitHub(
                    [page([pull_request(1), pull_request(2)])],
                    {1: [page([commit("same", "2026-09-28T10:00:00Z")])], 2: [page([second])]},
                )
                report, status = inv.latest_reviewable(inv.GitHub("owner/repo", runner), "wbld4a")
                self.assertEqual((status, report["selected"], report["ambiguous"]), (1, None, True))
                self.assertEqual(len(report["candidates"]), 2)

    def test_no_candidate_exits_1(self):
        runner = FakeGitHub([page([pull_request(1)])], {1: [page([commit("x", "2026-09-28T10:00:00Z", author="someone", committer=None)])]})
        report, status = inv.latest_reviewable(inv.GitHub("owner/repo", runner), "WBLD4A")
        self.assertEqual((status, report["selected"], report["candidates"]), (1, None, []))

    def test_unexpected_responses_stop(self):
        for label, output in (
            ("not json", "oops"),
            ("errors", json.dumps({"errors": [{"message": "bad"}]})),
            ("no repository", json.dumps({"data": {"repository": None}})),
        ):
            with self.subTest(label), self.assertRaises(inv.InventoryError):
                inv.latest_reviewable(inv.GitHub("owner/repo", lambda arguments: output), "WBLD4A")
        with self.assertRaises(inv.InventoryError):
            inv.GitHub("owner")


class BranchTests(unittest.TestCase):
    def test_for_branch_matches_exactly(self):
        runner = FakeGitHub(
            [page([pull_request(1, head="feature"), pull_request(2, head="feature", owner="fork"), pull_request(3, head="feature-2")])],
            {},
        )
        github = inv.GitHub("owner/repo", runner)
        report, status = inv.pull_requests_for_branch(github, "feature")
        self.assertEqual(([item["number"] for item in report["pullRequests"]], status), ([1, 2], 1))
        report, status = inv.pull_requests_for_branch(github, "Fork:feature")
        self.assertEqual(([item["number"] for item in report["pullRequests"]], status), ([2], 0))
        report, status = inv.pull_requests_for_branch(github, "missing")
        self.assertEqual((report["pullRequests"], status), ([], 0))
        self.assertIn("branch=feature", runner.calls[0])


def pr_file(name: str, status: str, additions: int, deletions: int, previous: str | None = None) -> dict:
    item = {"filename": name, "status": status, "additions": additions, "deletions": deletions}
    if previous:
        item["previous_filename"] = previous
    return item


class InventoryTests(unittest.TestCase):
    def rest(self, files: list[dict], changed: int | None = None) -> dict:
        pages = {}
        for number in range(0, max(len(files), 1), inv.PAGE_SIZE):
            pages[f"pulls/7/files?per_page={inv.PAGE_SIZE}&page={number // inv.PAGE_SIZE + 1}"] = files[number : number + inv.PAGE_SIZE]
        if len(files) % inv.PAGE_SIZE == 0:
            pages[f"pulls/7/files?per_page={inv.PAGE_SIZE}&page={len(files) // inv.PAGE_SIZE + 1}"] = []
        return {
            "pulls/7": {
                "html_url": "https://github.com/owner/repo/pull/7",
                "changed_files": len(files) if changed is None else changed,
                "commits": 3,
                "base": {"ref": "main", "sha": "b" * 40},
                "head": {"ref": "feature", "sha": "h" * 40},
            },
            **pages,
        }

    def test_pull_request_inventory(self):
        files = [
            pr_file("new.py", "added", 10, 0),
            pr_file("old.py", "removed", 0, 5),
            pr_file("kept.py", "modified", 3, 2),
            pr_file("moved.py", "renamed", 1, 1, previous="before.py"),
        ]
        report = inv.pull_request_inventory(inv.GitHub("owner/repo", FakeGitHub([], {}, self.rest(files))), 7)
        self.assertEqual((report["fileCount"], report["additions"], report["deletions"], report["changedLines"]), (4, 14, 8, 22))
        self.assertFalse(report["largeChangeMode"])
        self.assertEqual([(item["path"], item["existedOnBase"]) for item in report["files"]], [("new.py", False), ("old.py", True), ("kept.py", True), ("moved.py", False)])
        self.assertEqual(report["files"][3]["previousPath"], "before.py")
        self.assertEqual((report["base"]["sha"], report["head"]["ref"], report["commitCount"]), ("b" * 40, "feature", 3))

    def test_large_change_mode_and_pagination(self):
        files = [pr_file(f"f{index}.py", "modified", 5, 5) for index in range(inv.PAGE_SIZE)]
        report = inv.pull_request_inventory(inv.GitHub("owner/repo", FakeGitHub([], {}, self.rest(files))), 7)
        self.assertEqual((report["fileCount"], report["changedLines"], report["largeChangeMode"]), (100, 1000, True))

    def test_truncated_file_list_stops(self):
        runner = FakeGitHub([], {}, self.rest([pr_file("a.py", "modified", 1, 1)], changed=3001))
        with self.assertRaisesRegex(inv.InventoryError, "1 of 3001"):
            inv.pull_request_inventory(inv.GitHub("owner/repo", runner), 7)


def git(repository: Path, *arguments: str) -> str:
    completed = subprocess.run(["git", "-C", str(repository), *arguments], capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise AssertionError(f"git {' '.join(arguments)} failed: {completed.stderr}")
    return completed.stdout.strip()


class LocalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repository = Path(temporary.name)
        git(self.repository, "init", "-q", "-b", "main")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "fixture@example.invalid"), ("core.autocrlf", "false")):
            git(self.repository, "config", key, value)
        self.write("keep.txt", "one\ntwo\n")
        self.write("rename-me.txt", "\n".join(f"line {index}" for index in range(20)) + "\n")
        self.write("drop.txt", "gone\n")
        self.base = self.commit("chore: base")

    def write(self, relative: str, content: str | bytes) -> None:
        path = self.repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")

    def commit(self, message: str) -> str:
        git(self.repository, "add", "-A")
        git(self.repository, "commit", "-q", "-m", message)
        return git(self.repository, "rev-parse", "HEAD")

    def test_local_range_inventory(self):
        git(self.repository, "checkout", "-q", "-b", "feature")
        self.write("keep.txt", "one\nchanged\nthree\n")
        git(self.repository, "mv", "rename-me.txt", "renamed.txt")
        (self.repository / "drop.txt").unlink()
        self.write("dir/new file.txt", "new\n")
        self.write("image.bin", b"\0\1\2")
        self.commit("feat: change")
        git(self.repository, "checkout", "-q", "main")
        self.write("main-only.txt", "main\n")
        self.commit("chore: main moves on")
        report = inv.local_inventory(self.repository, "main", "feature")
        self.assertEqual(report["mergeBase"], self.base)
        self.assertEqual(report["commitCount"], 1)
        files = {item["path"]: item for item in report["files"]}
        self.assertEqual(sorted(files), ["dir/new file.txt", "drop.txt", "image.bin", "keep.txt", "renamed.txt"])
        self.assertEqual((files["keep.txt"]["status"], files["keep.txt"]["additions"], files["keep.txt"]["deletions"]), ("modified", 2, 1))
        self.assertEqual((files["renamed.txt"]["status"], files["renamed.txt"]["previousPath"], files["renamed.txt"]["existedOnBase"]), ("renamed", "rename-me.txt", False))
        self.assertEqual((files["drop.txt"]["status"], files["drop.txt"]["existedOnBase"]), ("removed", True))
        self.assertEqual((files["image.bin"]["binary"], files["image.bin"]["additions"]), (True, 0))
        self.assertFalse(files["dir/new file.txt"]["existedOnBase"])

    def test_scope_resolves_the_commit(self):
        self.write("keep.txt", "one\ntwo\nthree\n")
        touched = self.commit("feat: keep")
        self.write("other.txt", "other\n")
        last = self.commit("feat: other")
        by_path = inv.scope(self.repository, "keep.txt", "HEAD")
        self.assertEqual((by_path["scope"], by_path["commit"]["sha"], by_path["commit"]["subject"]), ("path", touched, "feat: keep"))
        self.assertEqual([item["path"] for item in by_path["inventory"]["files"]], ["keep.txt"])
        literal = inv.scope(self.repository, None, "HEAD")
        self.assertEqual((literal["scope"], literal["commit"]["sha"], literal["commit"]["parent"]), ("last-commit", last, touched))
        root = inv.scope(self.repository, "drop.txt", "HEAD")
        self.assertEqual((root["commit"]["parent"], root["inventory"]["commitCount"]), (inv.EMPTY_TREE, 1))
        self.assertEqual(root["inventory"]["fileCount"], 3)
        with self.assertRaisesRegex(inv.InventoryError, "No commit"):
            inv.scope(self.repository, "never.txt", "HEAD")

    def test_a_ref_that_looks_like_an_option_is_never_parsed_as_one(self):
        marker = self.repository / "injected.txt"

        with self.assertRaises(inv.InventoryError):
            inv.scope(self.repository, "keep.txt", f"--output={marker}")

        self.assertFalse(marker.exists())

    def run_main(self, *arguments: str) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                status = inv.main(list(arguments), runner=lambda arguments: "not json")
            except SystemExit as exit:
                status = exit.code
        return status, stdout.getvalue(), stderr.getvalue()

    def test_command_line_exit_status(self):
        status, output, _ = self.run_main("inventory", "--base", "HEAD", "--repository", str(self.repository))
        self.assertEqual((status, json.loads(output)["fileCount"]), (0, 0))
        self.assertEqual(self.run_main("inventory", "--base", "missing", "--repository", str(self.repository))[0], 2)
        self.assertEqual(self.run_main("latest", "--repo", "owner/repo")[0], 2)
        self.assertEqual(self.run_main("inventory", "--repository", str(self.repository))[0], 2)
        self.assertEqual(self.run_main("inventory", "--pr", "7", "--base", "HEAD")[0], 2)
        self.assertEqual(self.run_main("inventory", "--pr", "7")[0], 2)


if __name__ == "__main__":
    unittest.main()
