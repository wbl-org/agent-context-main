from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_repository_context.py"
sys.path.insert(0, str(ROOT / "scripts"))

import check_repository_context as rc

TODAY = date(2026, 9, 29)
CONTEXT_FILE = ".agents/repository/sample/context.md"
GUIDE_FILE = ".agents/repository/sample/testing/guide.md"
MISSING_COMMIT = "f" * 40


def git(directory: Path, *arguments: str, when: str | None = None) -> str:
    environment = dict(os.environ)
    if when:
        environment.update(GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
    completed = subprocess.run(
        ["git", "-C", str(directory), "-c", "user.name=Test", "-c", "user.email=test@example.com", *arguments],
        capture_output=True,
        text=True,
        check=True,
        env=environment,
    )
    return completed.stdout.strip()


class RepositoryContextTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "agent-context"
        self.target = Path(temporary.name) / "sample"
        self.target.mkdir(parents=True)
        git(self.target, "init", "--quiet", "-b", "main")
        self.write_target({"README.md": "old\n", "docs/guide.md": "guide\n", "src/app.js": "app\n"})
        git(self.target, "add", "--all")
        git(self.target, "commit", "--quiet", "-m", "first", when="2026-09-20T12:00:00+00:00")
        self.first = git(self.target, "rev-parse", "HEAD")
        self.old_readme = git(self.target, "rev-parse", "HEAD:README.md")
        self.write_target({"README.md": "new\n", "AGENTS.md": "agents\n", "LINKED.md": "linked\n"})
        (self.target / "docs" / "guide.md").unlink()
        git(self.target, "add", "--all")
        git(self.target, "commit", "--quiet", "-m", "second", when="2026-09-26T12:00:00+00:00")
        self.head = git(self.target, "rev-parse", "HEAD")
        self.app = git(self.target, "rev-parse", "HEAD:src/app.js")
        git(self.target, "update-ref", "refs/remotes/origin/main", self.head)
        git(self.target, "remote", "add", "origin", "https://github.com/owner/sample.git")
        self.write(".agents/repository/Company/company-context.md", "# Company\n\n- `README.md` blob `" + "0" * 40 + "`\n")
        self.write(CONTEXT_FILE, self.context())
        self.write(
            GUIDE_FILE,
            "# Guide\n\nRead `README.md` and [`LINKED.md`](LINKED.md), run `npm run dev`, keep `local/.ports.local.json`.\n"
            "Paths like `C:\\tools\\x.md`, `%LOCALAPPDATA%\\x.json`, `src\\app.js`, and `<name>/x.md` are fine.\n",
        )

    def context(self, extra: str = "", repository: str = "owner/sample") -> str:
        return (
            "# Sample repository context\n\n"
            f"- Repository: `{repository}`\n"
            "- Default branch: `main`\n"
            f"{extra}"
            "- Snapshot date: 2026-09-24\n\n"
            f"- `README.md` blob `{self.old_readme}`\n"
            f"- `src/app.js` blob `{self.app}`\n"
            f"- `gone.md` blob `{'1' * 40}`\n\n"
            "Read `docs/guide.md`. The repository has no `AGENTS.md`.\n"
        )

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def write_target(self, files: dict[str, str]) -> None:
        for relative, text in files.items():
            path = self.target / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode("utf-8"))

    def check(self, **options) -> dict:
        options.setdefault("checkouts", {"owner/sample": self.target})
        return rc.check(self.root, today=TODAY, **options)

    def rules(self, findings: list[dict]) -> list[tuple]:
        return [(item["file"], item.get("line"), item["rule"], item.get("path")) for item in findings]


class CheckoutTests(RepositoryContextTestCase):
    def test_pins_are_errors_and_cited_paths_are_warnings(self):
        report = self.check()
        self.assertFalse(report["valid"])
        self.assertEqual(
            self.rules(report["errors"]),
            [(CONTEXT_FILE, 7, "blob-stale", "README.md"), (CONTEXT_FILE, 9, "blob-missing", "gone.md")],
        )
        self.assertEqual(
            self.rules(report["warnings"]),
            [
                (CONTEXT_FILE, 11, "cited-path-added", "AGENTS.md"),
                (GUIDE_FILE, 3, "cited-path-changed", "README.md"),
                (CONTEXT_FILE, 11, "cited-path-removed", "docs/guide.md"),
            ],
        )
        self.assertEqual(
            report["contexts"],
            [
                {
                    "context": CONTEXT_FILE,
                    "repository": "owner/sample",
                    "source": "checkout",
                    "branch": "main",
                    "head": self.head,
                    "baseline": self.first,
                    "baselineFrom": "snapshot date",
                    "snapshotDate": "2026-09-24",
                    "snapshotAgeDays": 5,
                    "pins": 3,
                    "citedPaths": 7,
                }
            ],
        )

    def test_current_pins_and_unchanged_citations_pass(self):
        readme = git(self.target, "rev-parse", "HEAD:README.md")
        self.write(CONTEXT_FILE, f"- Repository: `owner/sample`\n- Default branch: `main`\n- Snapshot date: 2026-09-27\n\n- `README.md` blob `{readme}`\n")
        self.write(GUIDE_FILE, "Read `src/app.js`, `AGENTS.md`, and `README.md`.\n")
        report = self.check()
        self.assertEqual((report["valid"], report["errors"], report["warnings"]), (True, [], []))
        self.assertEqual(report["contexts"][0]["baseline"], self.head)

    def test_verified_head_is_the_baseline(self):
        self.write(CONTEXT_FILE, self.context(f"- Verified head: `{self.head}`\n"))
        report = self.check()
        self.assertEqual(report["contexts"][0]["baselineFrom"], "verified head")
        self.assertEqual(report["warnings"], [])

    def test_compared_branch_replaces_the_default_branch(self):
        git(self.target, "update-ref", "refs/remotes/origin/dev", self.first)
        self.write(
            CONTEXT_FILE,
            "- Repository: `owner/sample`\n- Default branch: `main`\n- Compared branch: `dev`\n"
            f"- Verified head: `{self.first}`\n\n- `README.md` blob `{self.old_readme}`\n",
        )
        self.write(GUIDE_FILE, "Read `docs/guide.md`.\n")
        report = self.check()
        self.assertEqual((report["valid"], report["errors"], report["warnings"]), (True, [], []))
        self.assertEqual((report["contexts"][0]["branch"], report["contexts"][0]["head"]), ("dev", self.first))

    def test_missing_baseline_skips_cited_paths_with_a_warning(self):
        for label, extra, snapshot, reason in (
            ("unknown head", f"- Verified head: `{MISSING_COMMIT}`\n", "2026-09-24", f"the verified head {MISSING_COMMIT} is not in owner/sample"),
            ("early date", "", "2026-09-01", "no commit of main is dated on or before 2026-09-01"),
            ("no identifiers", "", None, "the context has neither a verified head nor a snapshot date"),
        ):
            with self.subTest(label):
                text = self.context(extra).replace("2026-09-24", snapshot) if snapshot else self.context(extra).replace("- Snapshot date: 2026-09-24\n", "")
                self.write(CONTEXT_FILE, text)
                report = self.check()
                self.assertEqual([item["rule"] for item in report["errors"]], ["blob-stale", "blob-missing"])
                self.assertEqual(
                    [(item["rule"], item["message"]) for item in report["warnings"]],
                    [("baseline-unknown", f"cited paths are not compared: {reason}")],
                )
                self.assertIsNone(report["contexts"][0]["baseline"])

    def test_checkout_without_the_default_branch_cannot_be_read(self):
        git(self.target, "update-ref", "-d", "refs/remotes/origin/main")
        self.assertEqual(self.check()["contexts"][0]["head"], self.head)
        git(self.target, "branch", "--quiet", "-m", "main", "trunk")
        with self.assertRaisesRegex(rc.ContextError, "neither origin/main nor main"):
            self.check()


class ContextParsingTests(RepositoryContextTestCase):
    def test_cited_path_keeps_only_path_like_tokens(self):
        for token, expected in (
            ("src/app.js", "src/app.js"),
            ("./docs/", "docs"),
            ("LegacyServices\\Old", "LegacyServices/Old"),
            ("npm run dev", None),
            ("C:\\tools", None),
            ("%LOCALAPPDATA%\\x", None),
            ("<CODE>_Rules.sql", None),
            ("-p", None),
            ("/etc/hosts", None),
            ("src/...", None),
            ("@types/node", None),
        ):
            with self.subTest(token):
                self.assertEqual(rc.cited_path(token), expected)

    def test_invalid_contexts_cannot_be_read(self):
        for label, text, message in (
            ("branch", "- Repository: `owner/sample`\n", "names no default branch"),
            ("head", "- Repository: `owner/sample`\n- Default branch: `main`\n- Verified head: `abc1234`\n", "not a 40-character commit SHA"),
            ("date", "- Repository: `owner/sample`\n- Default branch: `main`\n- Snapshot date: 2026-9-3x\n", "snapshot date is not YYYY-MM-DD"),
            ("short date", "- Repository: `owner/sample`\n- Default branch: `main`\n- Snapshot date: 2026-9-3\n", "snapshot date is not YYYY-MM-DD"),
        ):
            with self.subTest(label):
                self.write(CONTEXT_FILE, text)
                with self.assertRaisesRegex(rc.ContextError, message):
                    rc.load_contexts(self.root)
        (self.root / CONTEXT_FILE).write_bytes(b"- Repository: \xff\n")
        with self.assertRaisesRegex(rc.ContextError, "cannot read"):
            rc.load_contexts(self.root)
        with self.assertRaisesRegex(rc.ContextError, "is not a directory"):
            rc.load_contexts(self.target)

    def test_context_without_an_exact_repository_line_is_an_error(self):
        self.write(CONTEXT_FILE, "- Repository owner/sample\n- Default branch: `main`\n")
        report = self.check(checkouts={})
        self.assertFalse(report["valid"])
        self.assertEqual([(item["rule"], item["file"]) for item in report["errors"]], [("context-unparsable", CONTEXT_FILE)])

    def test_an_instructions_only_context_is_listed_unchecked(self):
        self.write(CONTEXT_FILE, "# sample repository context\n\n> Repository: `owner/sample`\n> Scope: instructions only\n")
        report = self.check(checkouts={})
        self.assertEqual([item["rule"] for item in report["errors"]], ["no-contexts"])
        self.assertEqual(report["instructionsOnly"], [CONTEXT_FILE])

    def test_zero_contexts_are_invalid(self):
        (self.root / CONTEXT_FILE).unlink()
        report = self.check(checkouts={})
        self.assertFalse(report["valid"])
        self.assertEqual([item["rule"] for item in report["errors"]], ["no-contexts"])

    def test_checkout_must_be_a_clone_of_the_repository(self):
        for url in (
            "https://github.com/Owner/Sample",
            "git@github.com:owner/sample.git",
            "ssh://git@github.com/OWNER/sample.git",
            "https://user:token@github.com/owner/sample.git/",
        ):
            with self.subTest(url):
                git(self.target, "remote", "set-url", "origin", url)
                self.assertEqual(self.check()["contexts"][0]["repository"], "owner/sample")
        for url in ("https://github.com/owner/other.git", "git@github.com:other/sample.git", "https://example.com/owner/sample.git"):
            with self.subTest(url):
                git(self.target, "remote", "set-url", "origin", url)
                with self.assertRaisesRegex(rc.ContextError, "is not a clone of owner/sample"):
                    self.check()
        git(self.target, "remote", "remove", "origin")
        with self.assertRaisesRegex(rc.ContextError, "no origin remote"):
            self.check()

    def test_repository_selection_is_case_insensitive_and_strict(self):
        self.write(".agents/repository/other/context.md", self.context(repository="owner/other"))
        report = self.check(repositories=["Owner/Sample"], checkouts={"OWNER/sample": self.target})
        self.assertEqual([summary["repository"] for summary in report["contexts"]], ["owner/sample"])
        with self.assertRaisesRegex(rc.ContextError, "no context names owner/missing"):
            self.check(repositories=["owner/missing"])
        with self.assertRaisesRegex(rc.ContextError, "no context names owner/missing"):
            self.check(checkouts={"owner/sample": self.target, "owner/missing": self.target})


class GitHubTests(RepositoryContextTestCase):
    def tree_response(self, commit: str, truncated: bool = False) -> str:
        entries = rc.Checkout(self.target).tree(commit)
        return json.dumps({"tree": [{"path": path, "type": kind, "sha": sha} for path, (kind, sha) in entries.items()], "truncated": truncated})

    def runner(self, responses: dict[str, object]):
        calls = []

        def run(arguments: list[str]) -> str:
            calls.append(arguments)
            self.assertEqual(arguments[:4], ["gh", "api", "--method", "GET"])
            response = responses[arguments[4]]
            if isinstance(response, Exception):
                raise response
            return response

        return run, calls

    def responses(self) -> dict[str, object]:
        return {
            "repos/owner/sample/branches/main": json.dumps({"commit": {"sha": self.head}}),
            f"repos/owner/sample/git/trees/{self.head}?recursive=1": self.tree_response(self.head),
            f"repos/owner/sample/commits?sha={self.head}&until=2026-09-24T23:59:59Z&per_page=1": json.dumps([{"sha": self.first}]),
            f"repos/owner/sample/git/trees/{self.first}?recursive=1": self.tree_response(self.first),
        }

    def test_github_source_matches_the_checkout(self):
        run, calls = self.runner(self.responses())
        report = self.check(checkouts={}, runner=run)
        expected = self.check()
        self.assertEqual((report["errors"], report["warnings"]), (expected["errors"], expected["warnings"]))
        self.assertEqual(report["contexts"][0]["source"], "github")
        self.assertEqual(len(calls), 4)

    def test_branch_names_are_quoted(self):
        run, calls = self.runner({"repos/owner/sample/branches/release%2F4.x": json.dumps({"commit": {"sha": self.head}})})
        self.assertEqual(rc.GitHub("owner/sample", run).head("release/4.x"), self.head)

    def test_unknown_verified_head_is_a_warning_and_other_failures_stop(self):
        self.write(CONTEXT_FILE, self.context(f"- Verified head: `{MISSING_COMMIT}`\n"))
        responses = self.responses()
        responses[f"repos/owner/sample/git/commits/{MISSING_COMMIT}"] = rc.SourceError("HTTP 404", not_found=True)
        run, _ = self.runner(responses)
        self.assertEqual([item["rule"] for item in self.check(checkouts={}, runner=run)["warnings"]], ["baseline-unknown"])
        responses[f"repos/owner/sample/git/commits/{MISSING_COMMIT}"] = rc.SourceError("HTTP 401: Bad credentials")
        run, _ = self.runner(responses)
        with self.assertRaisesRegex(rc.SourceError, "Bad credentials"):
            self.check(checkouts={}, runner=run)

    def test_truncated_tree_stops(self):
        responses = self.responses()
        responses[f"repos/owner/sample/git/trees/{self.head}?recursive=1"] = self.tree_response(self.head, truncated=True)
        run, _ = self.runner(responses)
        with self.assertRaisesRegex(rc.ContextError, "truncated.*use --checkout"):
            self.check(checkouts={}, runner=run)

    def test_unexpected_responses_stop(self):
        for endpoint, body in (
            ("repos/owner/sample/branches/main", "not json"),
            ("repos/owner/sample/branches/main", json.dumps({"message": "Moved Permanently"})),
            ("repos/owner/sample/branches/main", json.dumps([])),
            ("repos/owner/sample/branches/main", json.dumps({"commit": {"sha": None}})),
            (f"repos/owner/sample/git/trees/{self.head}?recursive=1", json.dumps([])),
            (f"repos/owner/sample/commits?sha={self.head}&until=2026-09-24T23:59:59Z&per_page=1", json.dumps({})),
        ):
            responses = self.responses()
            responses[endpoint] = body
            run, _ = self.runner(responses)
            with self.subTest(endpoint=endpoint, body=body), self.assertRaisesRegex(rc.ContextError, "unexpected response"):
                self.check(checkouts={}, runner=run)

    def test_run_command_marks_not_found_statuses(self):
        for status, not_found in (("404", True), ("422", True), ("500", False)):
            with self.subTest(status):
                script = f"import sys; sys.stderr.write('gh: Not Found (HTTP {status})'); sys.exit(1)"
                with self.assertRaises(rc.SourceError) as caught:
                    rc.run_command([sys.executable, "-c", script])
                self.assertEqual(caught.exception.not_found, not_found)
        with self.assertRaisesRegex(rc.SourceError, "cannot run"):
            rc.run_command([str(self.root / "missing-executable")])
        self.assertEqual(rc.run_command([sys.executable, "-c", "print('ok')"]).strip(), "ok")


class CommandLineTests(RepositoryContextTestCase):
    def run_script(self, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--repository-root", str(self.root), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def test_exit_status(self):
        stale = self.run_script("--checkout", f"owner/sample={self.target}")
        self.assertEqual(stale.returncode, 1, stale.stderr)
        self.assertEqual([item["rule"] for item in json.loads(stale.stdout)["errors"]], ["blob-stale", "blob-missing"])
        self.write(CONTEXT_FILE, "- Repository: `owner/sample`\n- Default branch: `main`\n- Snapshot date: 2026-09-27\n")
        self.write(GUIDE_FILE, "Nothing cited.\n")
        self.assertEqual(self.run_script("--checkout", f"owner/sample={self.target}").returncode, 0)
        unknown = self.run_script("--repository", "owner/missing")
        self.assertEqual((unknown.returncode, unknown.stdout), (2, ""))
        self.assertIn("no context names owner/missing", unknown.stderr)
        self.assertEqual(self.run_script("--checkout", "owner-sample").returncode, 2)


if __name__ == "__main__":
    unittest.main()
