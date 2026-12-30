from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import verify_head_freshness
from scripts.tests.support import git


def configure(repository: Path) -> None:
    for key, value in (("user.name", "WBLD4A"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
        git(repository, "config", key, value)


def commit(repository: Path, message: str, files: dict[str, str]) -> str:
    for relative, text in files.items():
        path = repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "-m", message)
    return git(repository, "rev-parse", "HEAD")


def run(*arguments: str) -> tuple[int, dict | None, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = verify_head_freshness.main(list(arguments))
        except SystemExit as exit:
            code = exit.code
    output = stdout.getvalue()
    return code, json.loads(output) if output else None, stderr.getvalue()


class HeadFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "work"
        self.root.mkdir()
        git(self.root, "init", "--quiet", "-b", "main")
        configure(self.root)
        self.base = commit(self.root, "docs: base", {"docs/a.md": "a\n", "scripts/b.py": "b\n"})

    def tearDown(self):
        self.temporary.cleanup()

    def check(self, *arguments: str) -> tuple[int, dict | None, str]:
        return run("--repository", str(self.root), *arguments)

    def test_unchanged_head_is_fresh(self):
        code, result, _ = self.check("--expected", self.base, "--current", "HEAD")
        self.assertEqual(code, 0)
        self.assertEqual(result["relation"], "unchanged")
        self.assertTrue(result["fresh"])
        self.assertEqual(result["source"], "local revision HEAD")

    def test_advanced_head_is_stale_without_allow_advance(self):
        head = commit(self.root, "docs: change a", {"docs/a.md": "a2\n"})
        code, result, _ = self.check("--expected", self.base, "--current", "HEAD")
        self.assertEqual(code, 1)
        self.assertEqual(result["relation"], "advanced")
        self.assertEqual(result["current"], head)
        self.assertEqual(result["commits"], [head])
        self.assertEqual(result["changedPaths"], ["docs/a.md"])
        self.assertEqual(result["reasons"], ["the head advanced by 1 commit(s)"])

    def test_advanced_head_that_touches_no_listed_path_is_fresh_with_allow_advance(self):
        commit(self.root, "docs: change a", {"docs/a.md": "a2\n"})
        code, result, _ = self.check("--expected", self.base, "--current", "HEAD", "--allow-advance", "--path", "scripts/b.py", "--path", "doc")
        self.assertEqual(code, 0)
        self.assertEqual(result["touchedPaths"], [])
        self.assertTrue(result["fresh"])

    def test_listed_directory_covers_changed_paths_below_it(self):
        commit(self.root, "docs: add c", {"docs/sub/c.md": "c\n"})
        code, result, _ = self.check("--expected", self.base, "--current", "HEAD", "--allow-advance", "--path", "docs/", "--path", "scripts/b.py")
        self.assertEqual(code, 1)
        self.assertEqual(result["touchedPaths"], ["docs"])
        self.assertEqual(result["reasons"], ["the new commits change docs"])

    def test_a_relative_diff_setting_hides_no_change_outside_the_named_folder(self):
        commit(self.root, "feat: change b", {"scripts/b.py": "b2\n"})
        for setting in ("false", "true"):
            with self.subTest(setting):
                git(self.root, "config", "diff.relative", setting)
                code, result, _ = run(
                    "--repository", str(self.root / "docs"), "--expected", self.base, "--current", "HEAD",
                    "--allow-advance", "--path", "scripts/b.py",
                )
                self.assertEqual((code, result["fresh"], result["touchedPaths"]), (1, False, ["scripts/b.py"]))

    def test_windows_separators_are_normalized(self):
        commit(self.root, "docs: change a", {"docs/a.md": "a2\n"})
        for entry in ("docs\\a.md", "docs\\"):
            with self.subTest(entry):
                code, result, _ = self.check("--expected", self.base, "--current", "HEAD", "--allow-advance", "--path", entry)
                self.assertEqual(code, 1)
                self.assertFalse(result["fresh"])
                self.assertEqual(len(result["touchedPaths"]), 1)

    def test_paths_that_could_never_match_are_refused(self):
        commit(self.root, "docs: change a", {"docs/a.md": "a2\n"})
        for entry in ("./docs/a.md", "/docs/a.md", "C:\\repo\\docs\\a.md", "docs/../docs/a.md", "docs//a.md", "", "docs/*.md", "docs/a.md?", "[d]ocs", " docs/a.md", "docs/a.md "):
            with self.subTest(entry):
                code, result, error = self.check("--expected", self.base, "--current", "HEAD", "--allow-advance", "--path", entry)
                self.assertEqual(code, 2)
                self.assertIsNone(result)
                self.assertIn("--path must be a repository-relative path", error)

    def test_allow_advance_needs_a_path(self):
        code, result, error = self.check("--expected", self.base, "--current", "HEAD", "--allow-advance")
        self.assertEqual(code, 2)
        self.assertIsNone(result)
        self.assertIn("--allow-advance needs at least one --path", error)

    def test_rewound_head_is_behind_and_stale(self):
        head = commit(self.root, "docs: change a", {"docs/a.md": "a2\n"})
        code, result, _ = self.check("--expected", head, "--current", self.base, "--allow-advance", "--path", "scripts")
        self.assertEqual(code, 1)
        self.assertEqual(result["relation"], "behind")
        self.assertEqual(result["reasons"], ["the head was rewritten: it is behind relative to the expected commit"])

    def test_rewritten_head_is_diverged_and_stale(self):
        expected = commit(self.root, "docs: change a", {"docs/a.md": "a2\n"})
        git(self.root, "checkout", "--quiet", "-b", "other", self.base)
        commit(self.root, "docs: change b", {"scripts/b.py": "b2\n"})
        code, result, _ = self.check("--expected", expected, "--current", "HEAD", "--allow-advance", "--path", "logs")
        self.assertEqual(code, 1)
        self.assertEqual(result["relation"], "diverged")
        self.assertEqual(result["changedPaths"], ["docs/a.md", "scripts/b.py"])

    def test_unknown_expected_commit_is_an_error(self):
        code, result, error = self.check("--expected", "f" * 40, "--current", "HEAD")
        self.assertEqual(code, 2)
        self.assertIsNone(result)
        self.assertIn("is not available locally", error)


class BaseMergeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "work"
        self.root.mkdir()
        git(self.root, "init", "--quiet", "-b", "main")
        configure(self.root)
        commit(self.root, "docs: base", {"docs/a.md": "a\n", "scripts/b.py": "b\n"})
        git(self.root, "checkout", "--quiet", "-b", "work")
        self.expected = commit(self.root, "docs: work", {"docs/w.md": "w\n"})

    def tearDown(self):
        self.temporary.cleanup()

    def advance_main(self, files: dict[str, str]) -> str:
        git(self.root, "checkout", "--quiet", "main")
        sha = commit(self.root, "docs: main moves", files)
        git(self.root, "checkout", "--quiet", "work")
        return sha

    def merge_main(self) -> str:
        git(self.root, "merge", "--quiet", "--no-ff", "--no-edit", "main")
        return git(self.root, "rev-parse", "HEAD")

    def check(self, *arguments: str) -> tuple[int, dict | None, str]:
        return run("--repository", str(self.root), "--expected", self.expected, "--current", "HEAD", *arguments)

    def test_clean_merges_of_the_base_are_a_base_merge(self):
        self.advance_main({"docs/a.md": "a2\n"})
        self.merge_main()
        self.advance_main({"scripts/b.py": "b2\n"})
        self.merge_main()
        code, result, _ = self.check("--base", "main")
        self.assertEqual(code, 1)
        self.assertEqual(result["relation"], "advanced")
        self.assertTrue(result["baseMergeOnly"])

    def test_a_commit_of_another_writer_is_not_a_base_merge(self):
        self.advance_main({"docs/a.md": "a2\n"})
        self.merge_main()
        commit(self.root, "docs: other writer", {"docs/w.md": "w2\n"})
        _, result, _ = self.check("--base", "main")
        self.assertFalse(result["baseMergeOnly"])

    def test_a_merge_with_extra_edits_is_not_a_base_merge(self):
        self.advance_main({"docs/a.md": "a2\n"})
        git(self.root, "merge", "--quiet", "--no-ff", "--no-commit", "main")
        (self.root / "docs/w.md").write_text("hidden\n", encoding="utf-8")
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "--no-edit")
        _, result, _ = self.check("--base", "main")
        self.assertFalse(result["baseMergeOnly"])

    def test_a_conflict_resolved_merge_is_not_a_base_merge(self):
        self.advance_main({"docs/w.md": "main\n"})
        conflict = subprocess.run(["git", "-C", str(self.root), "merge", "--quiet", "--no-ff", "--no-edit", "main"], capture_output=True, check=False)
        self.assertNotEqual(conflict.returncode, 0)
        (self.root / "docs/w.md").write_text("resolved\n", encoding="utf-8")
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "--no-edit")
        _, result, _ = self.check("--base", "main")
        self.assertFalse(result["baseMergeOnly"])

    def test_a_merge_of_another_branch_is_not_a_base_merge(self):
        git(self.root, "checkout", "--quiet", "-b", "side", "main")
        commit(self.root, "docs: side", {"docs/s.md": "s\n"})
        git(self.root, "checkout", "--quiet", "work")
        git(self.root, "merge", "--quiet", "--no-ff", "--no-edit", "side")
        _, result, _ = self.check("--base", "main")
        self.assertFalse(result["baseMergeOnly"])

    def test_an_unchanged_head_is_not_a_base_merge(self):
        code, result, _ = self.check("--base", "main")
        self.assertEqual(code, 0)
        self.assertFalse(result["baseMergeOnly"])

    def test_without_base_the_output_has_no_base_merge_field(self):
        self.advance_main({"docs/a.md": "a2\n"})
        self.merge_main()
        _, result, _ = self.check()
        self.assertNotIn("baseMergeOnly", result)

    def test_base_is_refused_with_a_compare_response(self):
        for option in ("--base", "--base-ref"):
            with self.subTest(option):
                code, _, error = run("--expected", "a" * 40, "--current", "b" * 40, "--compare-json", "x.json", option, "main")
                self.assertEqual(code, 2)
                self.assertIn(option, error)


class UserMergeSettingsTests(unittest.TestCase):
    def write(self, files: dict[str, str]) -> str:
        for relative, text in files.items():
            (self.root / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.root / relative).write_bytes(text.encode("utf-8"))
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "-m", ", ".join(files))
        return git(self.root, "rev-parse", "HEAD")

    def test_a_user_merge_setting_does_not_make_a_conflicting_merge_a_base_merge(self):
        sides = {
            "merge.directoryRenames": ({"dir/a.txt": "a\n", "dir/b.txt": "b\n"}, {"dir/added.txt": "x\n"}, None),
            "merge.renormalize": ({"f.txt": "one\r\ntwo\r\nthree\r\n"}, {".gitattributes": "*.txt text\n", "f.txt": "one\ntwo\nthree\n"}, {"f.txt": "one\r\nTWO\r\nthree\r\n"}),
            "core.attributesFile": ({"f.txt": "base\n"}, {"f.txt": "work\n"}, {"f.txt": "main\n"}),
            "merge.default": ({"f.txt": "base\n"}, {"f.txt": "work\n"}, {"f.txt": "main\n"}),
                "merge..driver": ({"f.txt": "base\n"}, {"f.txt": "work\n"}, {"f.txt": "main\n"}),
        }
        for setting in ("merge.directoryRenames=true", "merge.directoryRenames=false", "merge.renormalize=true", "core.attributesFile", "merge.default=union", "merge..driver=true"):
            with self.subTest(setting=setting):
                temporary = tempfile.TemporaryDirectory()
                self.addCleanup(temporary.cleanup)
                self.root = Path(temporary.name)
                git(self.root, "init", "--quiet", "-b", "main")
                configure(self.root)
                attributes = self.root / ".git" / "user-attributes"
                attributes.write_text("*.txt merge=union\n", encoding="utf-8")
                key, _, value = setting.partition("=")
                base, work, main = sides[key]
                self.write(base)
                git(self.root, "checkout", "--quiet", "-b", "work")
                expected = self.write(work)
                git(self.root, "checkout", "--quiet", "main")
                if main is None:
                    git(self.root, "mv", "dir", "new")
                    git(self.root, "commit", "--quiet", "-m", "move")
                else:
                    self.write(main)
                git(self.root, "checkout", "--quiet", "work")
                git(self.root, "config", key, value or str(attributes))
                git(self.root, *(("-c", "merge.default=") if key == "merge..driver" else ()), "merge", "--quiet", "--no-ff", "--no-edit", "main")
                _, result, _ = run("--repository", str(self.root), "--expected", expected, "--current", "HEAD", "--base", "main")
                self.assertFalse(result["baseMergeOnly"])

    def test_the_merge_pins_match_the_review_gate(self):
        import review_approval

        self.assertEqual(verify_head_freshness.MERGE_CONFIG, review_approval.MERGE_CONFIG)


class RemoteRefTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        base = Path(self.temporary.name)
        self.remote = base / "remote.git"
        git(base, "init", "--quiet", "--bare", "-b", "main", str(self.remote))
        self.work = base / "work"
        self.other = base / "other"
        git(base, "clone", "--quiet", str(self.remote), str(self.work))
        configure(self.work)
        self.base = commit(self.work, "docs: base", {"docs/a.md": "a\n"})
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        git(base, "clone", "--quiet", str(self.remote), str(self.other))
        configure(self.other)

    def tearDown(self):
        self.temporary.cleanup()

    def test_remote_head_is_read_and_its_missing_commit_fetched(self):
        head = commit(self.other, "docs: change a", {"docs/a.md": "a2\n"})
        git(self.other, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        code, result, _ = run("--repository", str(self.work), "--expected", self.base, "--ref", "main")
        self.assertEqual(code, 1)
        self.assertEqual(result["source"], "refs/heads/main on origin")
        self.assertEqual(result["current"], head)
        self.assertEqual(result["relation"], "advanced")
        self.assertEqual(result["changedPaths"], ["docs/a.md"])

    def publish_work_and_merge_remote_base(self) -> tuple[str, str, str, str]:
        git(self.work, "checkout", "--quiet", "-b", "work")
        published = commit(self.work, "docs: work", {"docs/w.md": "w\n"})
        git(self.work, "push", "--quiet", "origin", "HEAD:refs/heads/work")
        local = commit(self.work, "docs: local correction", {"docs/local.md": "local\n"})
        git(self.other, "fetch", "--quiet", "origin")
        base = commit(self.other, "docs: main moves", {"docs/a.md": "a2\n"})
        git(self.other, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        git(self.other, "checkout", "--quiet", "-b", "work", "origin/work")
        git(self.other, "merge", "--quiet", "--no-ff", "--no-edit", "main")
        merged = git(self.other, "rev-parse", "HEAD")
        git(self.other, "push", "--quiet", "origin", "HEAD:refs/heads/work")
        return published, local, base, merged

    def test_live_base_after_remote_head_accepts_merge_despite_unpushed_local_commit(self):
        published, local, base, merged = self.publish_work_and_merge_remote_base()
        self.assertEqual(git(self.work, "rev-parse", "origin/main"), self.base)
        self.assertEqual(git(self.work, "rev-parse", "HEAD"), local)
        args = ("--repository", str(self.work), "--ref", "work")
        code, stale, _ = run(*args, "--expected", published, "--base", self.base)
        self.assertEqual(code, 1)
        self.assertFalse(stale["baseMergeOnly"])
        code, wrong, _ = run(*args, "--expected", local, "--base-ref", "main")
        self.assertEqual(code, 1)
        self.assertEqual(wrong["relation"], "diverged")
        self.assertFalse(wrong["baseMergeOnly"])
        with mock.patch.object(verify_head_freshness, "remote_head", wraps=verify_head_freshness.remote_head) as read_head:
            code, result, error = run(*args, "--expected", published, "--base-ref", "main")
        self.assertEqual(read_head.call_args_list, [
            mock.call(self.work, "origin", "refs/heads/work"),
            mock.call(self.work, "origin", "refs/heads/main"),
        ])
        self.assertEqual(code, 1, error)
        self.assertEqual(result["expected"], published)
        self.assertEqual(result["current"], merged)
        self.assertEqual(result["baseCommit"], base)
        self.assertEqual(result["relation"], "advanced")
        self.assertTrue(result["complete"])
        self.assertTrue(result["baseMergeOnly"])
        self.assertFalse(result["fresh"])
        self.assertEqual(git(self.work, "rev-parse", "HEAD"), local)
        git(self.work, "merge", "--quiet", "--no-ff", "--no-edit", merged)
        self.assertEqual(git(self.work, "rev-parse", "HEAD^1"), local)
        self.assertEqual(git(self.work, "rev-parse", "HEAD^2"), merged)

    def test_live_base_rejects_competing_remote_writer(self):
        published, local, base, _ = self.publish_work_and_merge_remote_base()
        competing = commit(self.other, "docs: other writer", {"docs/other.md": "other\n"})
        git(self.other, "push", "--quiet", "origin", "HEAD:refs/heads/work")
        code, result, error = run("--repository", str(self.work), "--expected", published, "--ref", "work", "--base-ref", "main")
        self.assertEqual(code, 1, error)
        self.assertEqual(result["current"], competing)
        self.assertEqual(result["baseCommit"], base)
        self.assertFalse(result["baseMergeOnly"])
        self.assertEqual(git(self.work, "rev-parse", "HEAD"), local)

    def capture_race(self, published: str, *, ref: str = "refs/heads/work", confirmation: str = "moved"):
        """Simulate the first advertisement becoming unavailable before a successful fetch."""
        real_network = verify_head_freshness._network_git
        advertised = "f" * 40
        reads = 0

        def network(root, *arguments):
            nonlocal reads
            if arguments[0] == "ls-remote" and arguments[-1] == ref:
                reads += 1
                if reads == 1:
                    return f"{advertised}\t{ref}\n"
                if confirmation == "missing":
                    return ""
                if confirmation == "unchanged":
                    return f"{advertised}\t{ref}\n"
                if confirmation == "failure":
                    raise verify_head_freshness.FreshnessError("authentication failed")
            return real_network(root, *arguments)

        with mock.patch.object(verify_head_freshness, "_network_git", side_effect=network):
            result = run("--repository", str(self.work), "--expected", published, "--ref", "work", "--base-ref", "main")
        self.assertEqual(reads, 2)
        return result

    def test_confirmed_capture_race_allows_fresh_classification_from_same_published_head(self):
        published, local, base, merged = self.publish_work_and_merge_remote_base()
        for ref, observed in (("refs/heads/work", merged), ("refs/heads/main", base)):
            with self.subTest(ref=ref):
                code, result, error = self.capture_race(published, ref=ref)
                self.assertEqual(code, 2)
                self.assertIn("moved", error)
                self.assertEqual(result, {
                    "expected": published, "complete": False, "captureRace": True,
                    "remote": "origin", "ref": ref, "advertised": "f" * 40, "observed": observed,
                })
                code, result, error = run("--repository", str(self.work), "--expected", published, "--ref", "work", "--base-ref", "main")
                self.assertEqual(code, 1, error)
                self.assertEqual((result["expected"], result["current"], result["baseCommit"]), (published, merged, base))
                self.assertTrue(result["baseMergeOnly"])
                self.assertEqual(git(self.work, "rev-parse", "HEAD"), local)

    def test_second_capture_race_still_returns_no_classification_evidence(self):
        published, local, _, merged = self.publish_work_and_merge_remote_base()
        for _ in range(2):
            code, result, _ = self.capture_race(published)
            self.assertEqual(code, 2)
            self.assertTrue(result["captureRace"])
            self.assertFalse(result["complete"])
            self.assertEqual(result["expected"], published)
            self.assertEqual(result["observed"], merged)
            self.assertNotIn("baseMergeOnly", result)
        self.assertEqual(git(self.work, "rev-parse", "HEAD"), local)

    def test_unconfirmed_capture_race_is_not_retryable(self):
        published, local, _, _ = self.publish_work_and_merge_remote_base()
        for confirmation, message in (
            ("failure", "authentication failed"),
            ("missing", "has no ref named"),
            ("unchanged", "unavailable after fetch"),
        ):
            with self.subTest(confirmation=confirmation):
                code, result, error = self.capture_race(published, confirmation=confirmation)
                self.assertEqual(code, 2)
                self.assertIsNone(result)
                self.assertIn(message, error)
        self.assertEqual(git(self.work, "rev-parse", "HEAD"), local)

    def test_missing_live_base_is_an_error(self):
        code, result, error = run("--repository", str(self.work), "--expected", self.base, "--ref", "main", "--base-ref", "missing")
        self.assertEqual(code, 2)
        self.assertIsNone(result)
        self.assertIn("has no ref named refs/heads/missing", error)

    def test_unchanged_remote_head_is_fresh(self):
        code, result, _ = run("--repository", str(self.work), "--expected", self.base, "--ref", "refs/heads/main")
        self.assertEqual(code, 0)
        self.assertTrue(result["fresh"])

    def test_missing_remote_ref_is_an_error(self):
        code, _, error = run("--repository", str(self.work), "--expected", self.base, "--ref", "refs/pull/7/head")
        self.assertEqual(code, 2)
        self.assertIn("has no ref named refs/pull/7/head", error)

    def test_remote_reads_never_prompt_and_a_stalled_fetch_is_an_error(self):
        commit(self.other, "docs: change a", {"docs/a.md": "a2\n"})
        git(self.other, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        real_run = subprocess.run
        network = []

        def stalled_fetch(command, **options):
            if command[3] in ("ls-remote", "fetch"):
                network.append((command[3], options))
            if command[3] == "fetch":
                raise subprocess.TimeoutExpired(command, options["timeout"])
            return real_run(command, **options)

        with mock.patch.object(verify_head_freshness.subprocess, "run", side_effect=stalled_fetch):
            code, result, error = run("--repository", str(self.work), "--expected", self.base, "--ref", "main")
        self.assertEqual(code, 2)
        self.assertIsNone(result)
        self.assertIn(f"git fetch --quiet --no-tags --no-write-fetch-head -- origin refs/heads/main timed out after {verify_head_freshness.NETWORK_TIMEOUT_SECONDS} seconds", error)
        self.assertEqual([name for name, _ in network], ["ls-remote", "fetch"])
        for name, options in network:
            with self.subTest(name):
                self.assertEqual((options["env"]["GIT_TERMINAL_PROMPT"], options["env"]["GCM_INTERACTIVE"], options["env"]["GIT_ASKPASS"]), ("0", "never", ""))
                self.assertEqual(options["timeout"], verify_head_freshness.NETWORK_TIMEOUT_SECONDS)
                self.assertIs(options["stdin"], subprocess.DEVNULL)
                self.assertNotIn("capture_output", options)
                self.assertNotIn(subprocess.PIPE, (options["stdout"], options["stderr"]))


EXPECTED = "a" * 40
CURRENT = "b" * 40


def compare(status: str = "ahead", commits: list[str] | None = None, total: int | None = None, files: list[dict] | None = None, base: str = EXPECTED) -> dict:
    commits = [CURRENT] if commits is None else commits
    return {
        "status": status,
        "base_commit": {"sha": base},
        "merge_base_commit": {"sha": base},
        "commits": [{"sha": sha} for sha in commits],
        "total_commits": len(commits) if total is None else total,
        "files": [{"filename": "docs/a.md", "status": "modified", "sha": "c" * 40}] if files is None else files,
    }


class CompareResponseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name) / "compare.json"

    def tearDown(self):
        self.temporary.cleanup()

    def check(self, response: dict, *arguments: str, current: str = CURRENT) -> tuple[int, dict | None, str]:
        self.path.write_text(json.dumps(response), encoding="utf-8")
        return run("--expected", EXPECTED, "--current", current, "--compare-json", str(self.path), *arguments)

    def test_identical_comparison_is_fresh(self):
        code, result, _ = self.check(compare("identical", commits=[], files=[]), current=EXPECTED)
        self.assertEqual(code, 0)
        self.assertEqual(result["relation"], "unchanged")

    def test_ahead_comparison_is_advanced(self):
        code, result, _ = self.check(compare(), "--allow-advance", "--path", "scripts")
        self.assertEqual(code, 0)
        self.assertEqual(result["relation"], "advanced")
        self.assertEqual(result["commits"], [CURRENT])
        self.assertEqual(result["changedPaths"], ["docs/a.md"])

    def test_renamed_file_touches_its_previous_path(self):
        files = [{"filename": "docs/new.md", "previous_filename": "scripts/old.md", "status": "renamed"}]
        code, result, _ = self.check(compare(files=files), "--allow-advance", "--path", "scripts")
        self.assertEqual(code, 1)
        self.assertEqual(result["touchedPaths"], ["scripts"])

    def test_three_hundred_files_are_incomplete(self):
        files = [{"filename": f"logs/{index}.json"} for index in range(300)]
        code, result, _ = self.check(compare(files=files), "--allow-advance", "--path", "scripts")
        self.assertEqual(code, 1)
        self.assertFalse(result["complete"])
        self.assertIn("the comparison lists 300 files, the most GitHub returns, so it may be incomplete", result["reasons"])

    def test_truncated_commit_list_cannot_confirm_the_head(self):
        code, result, _ = self.check(compare(commits=["d" * 40], total=251), "--allow-advance", "--path", "scripts")
        self.assertEqual(code, 1)
        self.assertEqual(result["reasons"], ["the comparison lists 1 of 251 commits, so it cannot confirm the current head"])

    def test_diverged_comparison_is_stale(self):
        code, result, _ = self.check(compare("diverged"), "--allow-advance", "--path", "scripts")
        self.assertEqual(code, 1)
        self.assertEqual(result["relation"], "diverged")

    def test_comparison_from_another_base_is_an_error(self):
        code, _, error = self.check(compare(base="e" * 40))
        self.assertEqual(code, 2)
        self.assertIn("not at the expected commit", error)

    def test_comparison_ending_elsewhere_is_an_error(self):
        code, _, error = self.check(compare(commits=["d" * 40]))
        self.assertEqual(code, 2)
        self.assertIn(f"not at {CURRENT}", error)

    def test_identical_comparison_of_another_head_is_an_error(self):
        code, _, error = self.check(compare("identical", commits=[], files=[]))
        self.assertEqual(code, 2)
        self.assertIn("is identical", error)

    def test_missing_or_mistyped_fields_are_errors(self):
        response = compare()
        del response["files"]
        self.assertEqual(self.check(response)[0], 2)
        self.assertEqual(self.check({**compare(), "total_commits": "1"})[0], 2)

    def test_compare_response_needs_full_shas(self):
        self.path.write_text(json.dumps(compare()), encoding="utf-8")
        code, _, error = run("--expected", "abc", "--current", CURRENT, "--compare-json", str(self.path))
        self.assertEqual(code, 2)
        self.assertIn("full lowercase SHAs", error)
        code, _, error = run("--expected", EXPECTED, "--ref", "main", "--compare-json", str(self.path))
        self.assertEqual(code, 2)
        self.assertIn("needs --current", error)


if __name__ == "__main__":
    unittest.main()
