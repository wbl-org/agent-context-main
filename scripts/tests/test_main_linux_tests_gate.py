from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import review_approval

URL = "git@github.com:wbl-org/agent-context.git"
HEAD, OLD, WORK, FORK, BASE, OTHER = ("1" * 40, "2" * 40, "3" * 40, "4" * 40, "5" * 40, "6" * 40)


def dispatched(head: str, base: str = BASE, conclusion: str = "success") -> dict:
    return {"head_sha": head, "event": "workflow_dispatch", "conclusion": conclusion, "display_title": f"Test Agent Context, base {base}"}


class MainLinuxTestsGateTests(unittest.TestCase):
    def setUp(self):
        self.update = f"refs/heads/main {HEAD} refs/heads/main {OLD}"
        self.added = [HEAD]
        self.paths = {HEAD: ["scripts/tool.py"], WORK: ["scripts/tool.py"]}
        self.parents = {HEAD: [OLD]}
        self.clean: set[str] = set()
        self.written: dict[str, list[str]] = {}
        self.ancestors = {(BASE, FORK), (OLD, OLD), (FORK, FORK), (OLD, HEAD)}
        self.runs: dict[str, list[dict]] = {}
        git = mock.patch.object(review_approval, "git", side_effect=self.git_result)
        self.git = git.start()
        self.addCleanup(git.stop)
        runs = mock.patch.object(review_approval, "linux_test_runs", side_effect=lambda commit: self.runs.get(commit, []))
        self.read_runs = runs.start()
        self.addCleanup(runs.stop)
        paths = mock.patch.object(review_approval, "changed_paths", side_effect=lambda commit: self.paths.get(commit, []))
        paths.start()
        self.addCleanup(paths.stop)

    def git_result(self, *args, check=True):
        if args[:2] == ("rev-list", "--parents"):
            return subprocess.CompletedProcess(args, 0, " ".join([args[-1], *self.parents.get(args[-1], [])]) + "\n", "")
        if args[:2] == ("merge-base", "--is-ancestor"):
            return subprocess.CompletedProcess(args, 0 if (args[2], args[3]) in self.ancestors else 1, "", "")
        if args[0] == "merge-base":
            return subprocess.CompletedProcess(args, 0, FORK + "\n", "")
        if args[0] == "rev-list" and args[2] == "--not":
            return subprocess.CompletedProcess(args, 0, "\n".join(self.added) + "\n", "")
        if args[:3] == ("merge-tree", "--write-tree", "--no-messages"):
            merges = [commit for commit in self.clean if self.parents.get(commit) == list(args[3:])]
            return subprocess.CompletedProcess(args, 0 if merges else 1, f"tree-{merges[0] if merges else 'conflict'}\n", "")
        if args[0] == "show" and "--remerge-diff" in args:
            written = self.written.get(args[-1])
            return subprocess.CompletedProcess(args, 128 if written is None else 0, "".join(f"{path}\0" for path in written or []), "")
        if args[0] == "rev-parse" and args[1].endswith("^{tree}"):
            return subprocess.CompletedProcess(args, 0, f"tree-{args[1].removesuffix('^{tree}')}\n", "")
        raise AssertionError(f"unexpected git call {args}")

    def check(self, update: str | None = None, url: str = URL) -> None:
        review_approval.check_main_linux_tests(url, [update or self.update])

    def test_code_without_a_passing_run_is_refused_with_the_dispatch_command(self):
        with self.assertRaisesRegex(review_approval.GateError, r"gh workflow run test-agent-context\.yml --ref <branch>"):
            self.check()

    def test_a_dispatched_run_from_an_earlier_base_passes(self):
        self.runs[HEAD] = [dispatched(HEAD)]
        self.check()

    def test_a_dispatched_run_of_every_test_passes(self):
        self.runs[HEAD] = [dispatched(HEAD, "none")]
        self.check()

    def test_dependency_lists_and_git_hooks_are_code(self):
        for path in ("requirements-dev.txt", "package-lock.json", "setup/git-hooks/pre-push", "claude-mods/a/hooks/register.tsx"):
            with self.subTest(path):
                self.paths[HEAD] = [path]
                with self.assertRaises(review_approval.GateError):
                    self.check()

    def test_a_run_that_misses_commits_or_did_not_pass_is_refused(self):
        cases = {
            "base after the fork": [dispatched(HEAD, OTHER)],
            "another head": [dispatched(WORK)],
            "failed": [dispatched(HEAD, conclusion="failure")],
            "untitled dispatch": [{"head_sha": HEAD, "event": "workflow_dispatch", "conclusion": "success", "display_title": "x"}],
            "push run": [{"head_sha": HEAD, "event": "push", "conclusion": "success"}],
            "pull request run": [{"head_sha": HEAD, "event": "pull_request", "conclusion": "success", "pull_requests": [{"base": {"sha": BASE}}]}],
        }
        for name, runs in cases.items():
            with self.subTest(name):
                self.runs[HEAD] = runs
                with self.assertRaises(review_approval.GateError):
                    self.check()

    def test_a_conflict_free_merge_of_a_tested_head_with_the_remote_main_passes(self):
        self.parents[HEAD] = [WORK, OLD]
        self.clean.add(HEAD)
        self.added = [HEAD, WORK]
        self.runs[WORK] = [dispatched(WORK)]
        self.check()

    def test_a_merge_that_resolves_conflicts_needs_its_own_run(self):
        self.parents[HEAD] = [WORK, OLD]
        self.added = [HEAD, WORK]
        self.runs[WORK] = [dispatched(WORK)]
        with self.assertRaises(review_approval.GateError):
            self.check()

    def test_a_merge_with_a_parent_not_on_main_needs_its_own_run(self):
        self.parents[HEAD] = [WORK, OTHER]
        self.clean.add(HEAD)
        self.added = [HEAD, WORK]
        self.runs[WORK] = [dispatched(WORK)]
        with self.assertRaises(review_approval.GateError):
            self.check()

    def test_code_written_by_a_merge_under_documentation_commits_is_checked(self):
        self.parents = {HEAD: [WORK], WORK: [OTHER, OLD]}
        self.paths = {HEAD: ["docs/guide.md"], WORK: ["scripts/tool.py"], OTHER: ["docs/notes.md"]}
        self.added = [HEAD, WORK, OTHER]
        with self.assertRaises(review_approval.GateError):
            self.check()
        self.clean.add(WORK)
        self.check()
        self.read_runs.assert_called_once()

    def test_a_docs_only_conflict_resolution_over_a_moved_main_needs_no_run(self):
        self.parents[HEAD] = [WORK, OLD]
        self.paths[HEAD] = ["docs/guide.md", "scripts/tool.py"]
        self.written[HEAD] = ["docs/guide.md"]
        self.added = [HEAD]
        self.check()
        self.read_runs.assert_not_called()

    def test_code_a_conflict_resolution_writes_needs_a_run(self):
        self.parents[HEAD] = [WORK, OLD]
        self.paths[HEAD] = ["docs/guide.md"]
        self.written[HEAD] = ["docs/guide.md", "scripts/tool.py"]
        self.added = [HEAD]
        with self.assertRaises(review_approval.GateError):
            self.check()

    def test_a_merge_git_cannot_remerge_is_judged_by_its_first_parent_diff(self):
        self.parents[HEAD] = [WORK, OLD]
        self.paths[HEAD] = ["scripts/tool.py"]
        self.added = [HEAD]
        with self.assertRaises(review_approval.GateError):
            self.check()
        self.parents[HEAD] = [WORK, OLD, OTHER]
        self.written[HEAD] = ["docs/guide.md"]
        with self.assertRaises(review_approval.GateError):
            self.check()

    def test_pushes_without_code_or_outside_main_or_agent_context_are_not_checked(self):
        self.paths[HEAD] = ["docs/guide.md", "logs/run.json"]
        self.check()
        self.paths[HEAD] = ["scripts/tool.py"]
        self.check(f"refs/heads/topic {HEAD} refs/heads/topic {OLD}")
        self.check(f"refs/heads/main {'0' * 40} refs/heads/main {OLD}")
        self.check(url="git@github.com:other/repository.git")
        self.check(url="/local/mirror")
        self.read_runs.assert_not_called()

    def test_a_github_failure_refuses_the_push(self):
        self.read_runs.side_effect = review_approval.GateError("Cannot read the Linux test runs")
        with self.assertRaisesRegex(review_approval.GateError, "Cannot read the Linux test runs"):
            self.check()

    def test_the_entry_point_refuses_before_review_lookup(self):
        with mock.patch("sys.stdin", io.StringIO(self.update)), mock.patch.object(
            review_approval, "check_push_leases"
        ), mock.patch.object(review_approval, "check_main_head_signature"), mock.patch.object(
            review_approval, "check_commit_messages"
        ), mock.patch.object(
            review_approval, "evaluate_push"
        ) as evaluate, redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(review_approval.main(["check-push", "origin", URL]), 1)
        evaluate.assert_not_called()
        self.assertIn("no passing Linux test run covers", errors.getvalue())


class MainPushChecksTests(unittest.TestCase):
    def test_the_registry_names_every_check_of_a_main_push_in_hook_order(self):
        self.assertEqual(
            [(name, check.__name__) for name, check in review_approval.main_push_checks()],
            [("signed-main check", "check_main_head_signature"), ("Linux-run check", "check_main_linux_tests")],
        )

    def test_a_registered_check_is_resolved_when_called(self):
        with mock.patch.object(review_approval, "check_main_linux_tests") as replaced:
            self.assertIs(dict(review_approval.main_push_checks())["Linux-run check"], replaced)


class LinuxTestRunsTests(unittest.TestCase):
    def test_the_runs_are_read_for_the_exact_head(self):
        output = json.dumps({"workflow_runs": [dispatched(HEAD), "noise"]})
        completed = subprocess.CompletedProcess([], 0, output, "")
        with mock.patch.object(review_approval.COMMAND_HELPERS, "run_bounded", return_value=completed) as run:
            self.assertEqual([dispatched(HEAD)], review_approval.linux_test_runs(HEAD))
        command = run.call_args.args[0]
        self.assertEqual(command[:4], ["gh", "api", "--method", "GET"])
        self.assertIn(f"head_sha={HEAD}", command)
        self.assertIn("status=success", command)

    def test_a_cli_failure_or_bad_output_raises(self):
        for completed in (subprocess.CompletedProcess([], 1, "", "HTTP 401"), subprocess.CompletedProcess([], 0, "not json", "")):
            with self.subTest(completed.stdout), mock.patch.object(
                review_approval.COMMAND_HELPERS, "run_bounded", return_value=completed
            ), self.assertRaises(review_approval.GateError):
                review_approval.linux_test_runs(HEAD)
        with mock.patch.object(review_approval.COMMAND_HELPERS, "run_bounded", side_effect=OSError("gh missing")), self.assertRaises(
            review_approval.GateError
        ):
            review_approval.linux_test_runs(HEAD)


class RepositoryCase(unittest.TestCase):
    def run_git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, name: str, text: str) -> None:
        Path(self.root, name).write_text(text, encoding="utf-8")
        self.run_git("add", name)
        self.run_git("commit", "-q", "-m", name)


class CleanMergeTests(RepositoryCase):
    def test_only_git_s_own_merge_of_the_parents_is_conflict_free(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = directory.name
        self.run_git("init", "-q", "-b", "main")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
            self.run_git("config", key, value)
        self.commit("a.txt", "a\n")
        self.run_git("checkout", "-q", "-b", "work")
        self.commit("b.txt", "b\n")
        self.run_git("checkout", "-q", "main")
        self.commit("c.txt", "c\n")
        self.run_git(*(("-c", "merge.default=") if key == "merge..driver" else ()), "merge", "-q", "--no-ff", "--no-edit", "work")
        clean = self.run_git("rev-parse", "HEAD")
        self.run_git("reset", "-q", "--hard", "HEAD~1")
        self.run_git("merge", "-q", "--no-ff", "--no-commit", "work")
        self.commit("tool.py", "print(1)\n")
        written = self.run_git("rev-parse", "HEAD")
        with contextlib.chdir(self.root):
            self.assertTrue(review_approval.clean_merge(clean, review_approval.commit_parents(clean)))
            self.assertFalse(review_approval.clean_merge(written, review_approval.commit_parents(written)))
            self.assertFalse(review_approval.clean_merge(written, review_approval.commit_parents(written)[:1]))


class ConflictResolutionTests(RepositoryCase):
    def test_a_docs_conflict_over_a_moved_main_is_not_code_and_a_code_change_in_it_is(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = directory.name
        self.run_git("init", "-q", "-b", "main")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
            self.run_git("config", key, value)
        self.commit("doc.md", "one\n")
        self.commit("tool.py", "print(1)\n")
        self.run_git("checkout", "-q", "-b", "work")
        self.commit("doc.md", "work\n")
        self.run_git("checkout", "-q", "main")
        self.commit("doc.md", "main\n")
        self.commit("tool.py", "print(2)\n")
        self.run_git("checkout", "-q", "work")
        subprocess.run(["git", "merge", "-q", "--no-commit", "main"], cwd=self.root, capture_output=True, text=True)
        self.commit("doc.md", "resolved\n")
        resolved = self.run_git("rev-parse", "HEAD")
        with contextlib.chdir(self.root):
            self.assertEqual(["doc.md"], review_approval.merge_written_paths(resolved))
            self.assertFalse(review_approval.adds_code(resolved))
        Path(self.root, "tool.py").write_text("print(3)\n", encoding="utf-8")
        self.run_git("commit", "-q", "-a", "--amend", "--no-edit")
        written = self.run_git("rev-parse", "HEAD")
        with contextlib.chdir(self.root):
            self.assertEqual(["doc.md", "tool.py"], sorted(review_approval.merge_written_paths(written)))
            self.assertTrue(review_approval.adds_code(written))


class MergeRenameSettingsTests(RepositoryCase):
    def test_a_user_s_rename_settings_do_not_change_which_merge_is_clean(self):
        numbered = "".join(f"line {number}\n" for number in range(1, 21))
        for key, value in (("merge.renameLimit", "1"), ("diff.renameLimit", "1")):
            with self.subTest(key=key):
                directory = tempfile.TemporaryDirectory()
                self.addCleanup(directory.cleanup)
                self.root = directory.name
                self.run_git("init", "-q", "-b", "main")
                for name, setting in (("user.name", "WBLD4A"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
                    self.run_git("config", name, setting)
                self.commit("a.txt", numbered.replace("line", "alpha"))
                self.commit("c.txt", numbered.replace("line", "gamma"))
                self.run_git("checkout", "-q", "-b", "work")
                for old, new, word in (("a.txt", "b.txt", "alpha"), ("c.txt", "d.txt", "gamma")):
                    self.run_git("mv", old, new)
                    Path(self.root, new).write_text(numbered.replace("line", word).replace(f"{word} 2\n", "moved\n"), encoding="utf-8")
                self.run_git("commit", "-q", "-a", "-m", "move")
                self.run_git("checkout", "-q", "main")
                for name, word in (("a.txt", "alpha"), ("c.txt", "gamma")):
                    Path(self.root, name).write_text(numbered.replace("line", word).replace(f"{word} 19\n", "edited\n"), encoding="utf-8")
                self.run_git("commit", "-q", "-a", "-m", "edit")
                self.run_git(*(("-c", "merge.default=") if key == "merge..driver" else ()), "merge", "-q", "--no-ff", "--no-edit", "work")
                merge = self.run_git("rev-parse", "HEAD")
                self.run_git("config", key, value)
                with contextlib.chdir(self.root):
                    clean = review_approval.clean_merge(merge, review_approval.commit_parents(merge))
                    self.assertEqual((True, []), (clean, review_approval.merge_written_paths(merge)))


class UserMergeSettingsTests(RepositoryCase):
    def merge_with(self, setting: str) -> str:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = directory.name
        self.run_git("init", "-q", "-b", "main")
        for key, value in (("user.name", "t"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
            self.run_git("config", key, value)
        attributes = Path(self.root, ".git", "user-attributes")
        attributes.write_text("*.txt merge=union\n", encoding="utf-8")
        sides = {
            "merge.directoryRenames": ({"dir/a.txt": "a\n", "dir/b.txt": "b\n"}, None, {"dir/added.txt": "x\n"}),
            "merge.renormalize": ({"f.txt": "one\r\ntwo\r\nthree\r\n"}, {".gitattributes": "*.txt text\n", "f.txt": "one\ntwo\nthree\n"}, {"f.txt": "one\r\nTWO\r\nthree\r\n"}),
            "core.attributesFile": ({"f.txt": "base\n"}, {"f.txt": "work\n"}, {"f.txt": "main\n"}),
            "merge.default": ({"f.txt": "base\n"}, {"f.txt": "work\n"}, {"f.txt": "main\n"}),
            "merge..driver": ({"f.txt": "base\n"}, {"f.txt": "work\n"}, {"f.txt": "main\n"}),
        }
        key, _, value = setting.partition("=")
        base, work, main = sides[key]
        self.write(base)
        self.run_git("checkout", "-q", "-b", "work")
        if work is None:
            self.run_git("mv", "dir", "new")
            self.run_git("commit", "-q", "-m", "move")
        else:
            self.write(work)
        self.run_git("checkout", "-q", "main")
        self.write(main)
        self.run_git("config", key, value or str(attributes))
        self.run_git(*(("-c", "merge.default=") if key == "merge..driver" else ()), "merge", "-q", "--no-ff", "--no-edit", "work")
        return self.run_git("rev-parse", "HEAD")

    def write(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            Path(self.root, name).parent.mkdir(parents=True, exist_ok=True)
            Path(self.root, name).write_bytes(text.encode("utf-8"))
        self.run_git("add", "-A")
        self.run_git("commit", "-q", "-m", ", ".join(files))

    def test_a_user_merge_setting_does_not_make_a_conflicting_merge_clean(self):
        written = {
            "merge.directoryRenames=true": [],
            "merge.directoryRenames=false": ["dir/added.txt", "new/added.txt"],
            "merge.renormalize=true": ["f.txt"],
            "core.attributesFile": ["f.txt"],
            "merge.default=union": ["f.txt"],
            "merge..driver=true": ["f.txt"],
        }
        for setting, paths in written.items():
            with self.subTest(setting=setting):
                merge = self.merge_with(setting)
                with contextlib.chdir(self.root):
                    self.assertFalse(review_approval.clean_merge(merge, review_approval.commit_parents(merge)))
                    self.assertEqual(paths, review_approval.merge_written_paths(merge))


class UserMergeAttributeTests(RepositoryCase):
    def test_a_user_merge_attribute_does_not_make_a_clean_merge_code(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = directory.name
        self.run_git("init", "-q", "-b", "main")
        for key, value in (("user.name", "t"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
            self.run_git("config", key, value)
        lines = [f"print({number})\n" for number in range(20)]
        self.commit("tool.py", "".join(lines))
        self.run_git("checkout", "-q", "-b", "work")
        self.commit("tool.py", "".join(["print('work')\n", *lines[1:]]))
        self.run_git("checkout", "-q", "main")
        self.commit("tool.py", "".join([*lines[:-1], "print('main')\n"]))
        self.run_git("merge", "-q", "-m", "merge", "work")
        merge = self.run_git("rev-parse", "HEAD")
        attributes = Path(self.root, ".git", "user-attributes")
        attributes.write_text("*.py -merge\n", encoding="utf-8")
        self.run_git("config", "core.attributesFile", str(attributes))
        with contextlib.chdir(self.root):
            self.assertTrue(review_approval.clean_merge(merge, review_approval.commit_parents(merge)))
            self.assertEqual([], review_approval.merge_written_paths(merge))
            self.assertFalse(review_approval.adds_code(merge))


class WorkflowTitleTests(unittest.TestCase):
    def test_the_workflow_titles_a_dispatched_run_as_the_gate_reads_it(self):
        workflow = (Path(__file__).resolve().parents[2] / ".github" / "workflows" / review_approval.LINUX_TESTS_WORKFLOW).read_text(encoding="utf-8")
        self.assertIn("format('Test Agent Context, base {0}', inputs.base || 'none')", workflow)


if __name__ == "__main__":
    unittest.main()
