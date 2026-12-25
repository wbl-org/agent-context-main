from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.tests.test_review_approval import ROOT, run_git


def load_gate():
    spec = importlib.util.spec_from_file_location("brief_patch_gate", ROOT / "scripts" / "review_approval.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GATE = load_gate()
PATCH_OPTIONS = GATE.PATCH_OPTIONS
PATCH_GIT = shlex.join(["git", *GATE.PATCH_CONFIG])
ALGORITHM_OLD = [
    "#include <stdio.h>", "", "// Frobs foo heartily", "int frobnitz(int foo)", "{", "    int i;", "    for(i = 0; i < 10; i++)",
    "    {", '        printf("Your answer is: ");', '        printf("%d\\n", foo);', "    }", "}", "", "int fact(int n)", "{",
    "    if(n > 1)", "    {", "        return fact(n-1) * n;", "    }", "    return 1;", "}", "",
    "int main(int argc, char **argv)", "{", "    frobnitz(fact(10));", "}",
]
ALGORITHM_NEW = [
    "#include <stdio.h>", "", "int fib(int n)", "{", "    if(n > 2)", "    {", "        return fib(n-1) + fib(n-2);", "    }",
    "    return 1;", "}", "", "// Frobs foo heartily", "int frobnitz(int foo)", "{", "    int i;", "    for(i = 0; i < 10; i++)",
    "    {", '        printf("%d\\n", foo);', "    }", "}", "", "int main(int argc, char **argv)", "{", "    frobnitz(fib(10));", "}",
]
INDENT_OLD = ["1", "2", "a", "", "b", "3", "4"]
INDENT_NEW = ["1", "2", "a", "", "b", "a", "", "b", "3", "4"]


def load_resolver():
    spec = importlib.util.spec_from_file_location("brief_test_resolver", ROOT / "scripts" / "resolve_instruction_scope.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BriefTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        config = self.directory / "gitconfig"
        config.touch()
        environment = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1"})
        environment.start()
        self.addCleanup(environment.stop)
        self.repository = self.directory / "repository"
        self.init(self.repository, "https://github.com/owner/repo.git")
        for relative in (
            "scripts/review_approval.py",
            "scripts/classify_changed_paths.py",
            "scripts/script_helpers.py",
            "scripts/scan_sensitive_content.py",
            "scripts/resolve_instruction_scope.py",
            "scripts/repository_identity.py",
            ".agents/repository-aliases.json",
            "templates/development/independent-review-brief.md",
        ):
            (self.repository / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, self.repository / relative)
        self.write("AGENTS.md", "rules\n")
        self.write("docs/guide.md", "guide\n")
        self.base = self.commit("chore: base")
        self.resolver = load_resolver()
        self.contents = [("AGENTS.md", b"rules\n"), ("docs/guide.md", b"guide\n")]
        self.fingerprint = "sha256:" + self.resolver.fingerprint_contents(self.contents)[0]
        self.bundle = self.write_bundle(self.resolver.render_bundle(self.fingerprint, self.contents, 2, None))
        self.write("docs/guide.md", "guide changed\n")
        self.change = self.commit("feat: change the guide")
        self.write("logs/run.json", "{}\n")
        self.log = self.commit("docs: log")
        self.write("plan.md", "plan\n")

    def init(self, repository: Path, origin: str) -> None:
        run_git(self.directory, "init", "-q", str(repository))
        for key, value in (("user.name", "WBLD4A"), ("user.email", "fixture@example.invalid"), ("core.autocrlf", "false")):
            run_git(repository, "config", key, value)
        run_git(repository, "remote", "add", "origin", origin)

    def write(self, relative: str, content: str, repository: Path | None = None) -> None:
        path = (repository or self.repository) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")

    def commit(self, message: str, repository: Path | None = None) -> str:
        repository = repository or self.repository
        run_git(repository, "add", "-A")
        run_git(repository, "commit", "-q", "-m", message)
        return run_git(repository, "rev-parse", "HEAD").stdout.strip()

    def write_bundle(self, content: bytes) -> Path:
        path = self.directory / "bundle.md"
        path.write_bytes(content)
        return path

    def write_current_bundle(self) -> str:
        contents = [("AGENTS.md", b"rules\n"), ("docs/guide.md", b"guide changed\n")]
        fingerprint = "sha256:" + self.resolver.fingerprint_contents(contents)[0]
        self.write_bundle(self.resolver.render_bundle(fingerprint, contents, 2, None))
        return fingerprint

    def application(self) -> tuple[Path, str, str]:
        application = self.directory / "application"
        self.init(application, "https://github.com/owner/app.git")
        self.write("src/app.txt", "app\n", application)
        base = self.commit("chore: application base", application)
        self.write("AGENTS.md", "application rules\n", application)
        self.write("src/app.txt", "app changed\n", application)
        return application, base, self.commit("feat: change the application", application)

    def patch_paths(self, *commits: str, name: str = "brief") -> list[str]:
        folder = (self.directory / f"{name}.patches").resolve()
        return [str(folder / f"{index:02d}-{commit[:12]}.patch") for index, commit in enumerate(commits, 1)] + [str(folder / "whole-change.patch")]

    def written(self, completed: subprocess.CompletedProcess, name: str = "brief") -> list[str]:
        summary = json.loads(completed.stdout)
        folder = (self.directory / f"{name}.patches").resolve()
        self.assertEqual(summary["patchFolder"], str(folder))
        paths = sorted(str(path) for path in folder.glob("*.patch"))
        self.assertEqual(summary["patchFiles"], len(paths))
        return paths

    def refused_root(self, completed: subprocess.CompletedProcess, plan: str) -> Path:
        prefix = f"Agent Context review brief: The plan {plan} is not a file of "
        message = completed.stderr.strip()
        self.assertEqual(completed.returncode, 1)
        self.assertTrue(message.startswith(prefix) and message.endswith("."), message)
        return Path(message[len(prefix) : -1]).resolve()

    def brief(
        self,
        *arguments: str,
        fingerprint: str | None = None,
        base: str | None = None,
        cwd: Path | None = None,
        validation: tuple[str, ...] = ("--no-validation", "No check runs in this fixture."),
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                sys.executable,
                str(self.repository / "scripts" / "review_approval.py"),
                "brief",
                "--base",
                base or self.base,
                "--objective",
                "Change the guide.",
                "--bundle",
                str(self.bundle),
                "--fingerprint",
                fingerprint or self.fingerprint,
                *validation,
                *arguments,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=cwd or self.repository,
            check=False,
        )

    def test_brief_lists_the_reviewed_commits_and_the_differing_bundle_files(self):
        self.write("AGENTS.md", "rules changed elsewhere\n")
        validation = self.directory / "validation.txt"
        validation.write_text("- `python -m unittest` - passed\n", encoding="utf-8")
        completed = self.brief("--plan", "plan.md", validation=("--validation-file", str(validation)))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        text = completed.stdout
        self.assertTrue(text.startswith("You are an independent reviewer."))
        self.assertIn("- Repository: `owner/repo`", text)
        self.assertIn(f"- Range: `{self.base}..{self.log}`", text)
        self.assertIn(f"  - `{self.change}` feat: change the guide\n", text)
        self.assertNotIn(self.log[:12] + "`", text)
        self.assertIn("- Run-scoped plan: `plan.md`", text)
        self.assertIn("- Objective: Change the guide.", text)
        self.assertIn(f"fingerprint `{self.fingerprint}`", text)
        self.assertIn("The range changes these bundle files: `docs/guide.md`.", text)
        self.assertIn("so the bundle predates them: `AGENTS.md`.", text)
        self.assertIn('1 distinct paths; 1 added + 1 deleted lines', text)
        self.assertIn('M: "docs/guide.md"', text)
        self.assertRegex(text, r'docs/guide\.md: bundle lines \d+-\d+')
        self.assertIn('No scoped context supplied; establish full applicable coverage', text)
        self.assertIn("## Additional context\n\nLight review (every commit", text)
        self.assertIn("company-internal content is added.\n\n## Author-reported validation", text)
        self.assertIn("- `python -m unittest` - passed\n", text)
        self.assertNotIn("${", text)

    def test_brief_output_file_and_summary(self):
        output = self.directory / "brief.md"
        completed = self.brief("--output", str(output), "--repository-name", "team/project")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        summary = json.loads(completed.stdout)
        self.assertEqual(Path(summary.pop("bundleCheckout")).resolve(), self.repository.resolve())
        self.assertEqual(
            summary,
            {
                "output": str(output),
                "briefSha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                "commits": [self.change],
                "range": f"{self.base}..{self.log}",
                "reviewTier": "light",
                "commitTiers": {self.change: "light"},
                "skippedLogOnly": 1,
                "bundleFiles": 2,
                "changedInRange": ["docs/guide.md"],
                "changedOutsideRange": [],
                "patchFolder": str((self.directory / "brief.patches").resolve()),
                "patchFiles": 2,
                "patchesLeftOut": [],
            },
        )
        text = output.read_text(encoding="utf-8")
        self.assertIn("- Repository: `team/project`", text)
        self.assertIn("- Run-scoped plan: `none`", text)
        self.assertIn("## Author-reported validation", text)
        self.assertIn("- None run: No check runs in this fixture.", text)

    def test_brief_takes_a_range_and_names_its_review_tier(self):
        self.write("scripts/tool.py", "print('tool')\n")
        tool = self.commit("feat: add a tool")
        command = [
            sys.executable, str(self.repository / "scripts" / "review_approval.py"), "brief",
            "--objective", "Change the guide.", "--bundle", str(self.bundle), "--fingerprint", self.fingerprint,
            "--no-validation", "No check runs in this fixture.", "--output", str(self.directory / "brief.md"),
        ]
        completed = subprocess.run([*command, "--range", f"{self.base}..HEAD"], capture_output=True, text=True, encoding="utf-8", cwd=self.repository, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        summary = json.loads(completed.stdout)
        self.assertEqual(summary["commits"], [self.change, tool])
        self.assertEqual(summary["range"], f"{self.base}..{tool}")
        self.assertEqual(summary["reviewTier"], "full")
        self.assertEqual(summary["commitTiers"], {self.change: "light", tool: "full"})
        brief = (self.directory / "brief.md").read_text(encoding="utf-8")
        self.assertNotIn("Light review", brief)
        light = subprocess.run([*command, "--range", f"{self.base}..{self.change}"], capture_output=True, text=True, encoding="utf-8", cwd=self.repository, check=False)
        self.assertEqual(light.returncode, 0, light.stderr)
        self.assertEqual(json.loads(light.stdout)["reviewTier"], "light")
        brief = (self.directory / "brief.md").read_text(encoding="utf-8")
        self.assertIn("Light review (every commit is documentation", brief)
        self.assertIn("no secret, personal data or company-internal content", brief)
        for arguments, message in (
            (["--range", f"{self.base}..HEAD", "--base", self.base], "either --range or --base"),
            (["--range", f"{self.base}..HEAD", "--head", self.change], "either --range or --base"),
            (["--range", self.base], "--range needs BASE..HEAD"),
            ([], "--range BASE..HEAD or --base"),
        ):
            refused = subprocess.run([*command, *arguments], capture_output=True, text=True, encoding="utf-8", cwd=self.repository, check=False)
            self.assertEqual(refused.returncode, 1, arguments)
            self.assertIn(message, refused.stderr)

    def test_scope_includes_renames_deletions_and_changes_cancelled_later(self):
        self.write("docs/old.md", "rename me\n")
        self.write("docs/remove.md", "delete me\n")
        base = self.commit("chore: add files")
        (self.repository / "docs/old.md").rename(self.repository / "docs/new.md")
        (self.repository / "docs/remove.md").unlink()
        self.write("scripts/temporary.py", "print('temporary')\n")
        self.commit("feat: move and remove files")
        (self.repository / "scripts/temporary.py").unlink()
        self.commit("fix: remove temporary script")
        context = self.directory / "scope.txt"
        context.write_text("docs/guide.md: applicable section; affected callers", encoding="utf-8")
        output = self.directory / "brief.md"
        completed = self.brief("--context-file", str(context), "--output", str(output), base=base)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["reviewTier"], "full")
        text = output.read_text(encoding="utf-8")
        self.assertIn('R100: "docs/old.md" -> "docs/new.md"', text)
        self.assertIn('D: "docs/remove.md"', text)
        self.assertIn('A: "scripts/temporary.py"', text)
        self.assertIn('D: "scripts/temporary.py"', text)
        self.assertIn("4 distinct paths; 2 added + 3 deleted lines", text)
        self.assertIn("docs/guide.md: applicable section; affected callers", text)
        self.assertNotIn("No scoped context supplied", text)
        self.assertNotIn("Light review (every commit", text)

    def test_brief_requires_one_form_of_author_validation(self):
        validation = self.directory / "validation.txt"
        validation.write_text("- `python -m unittest` - passed\n", encoding="utf-8")
        for label, arguments in (
            ("neither", ()),
            ("both", ("--validation-file", str(validation), "--no-validation", "None ran.")),
        ):
            with self.subTest(label):
                completed = self.brief(validation=arguments)
                self.assertEqual(completed.returncode, 2)
                self.assertIn("--validation-file", completed.stderr)
                self.assertIn("--no-validation", completed.stderr)

    def test_brief_refuses_a_missing_or_empty_validation_file_and_a_blank_reason(self):
        missing = self.directory / "missing.txt"
        empty = self.directory / "empty.txt"
        empty.write_text(" \n\t\n", encoding="utf-8")
        for label, arguments, expected in (
            ("missing file", ("--validation-file", str(missing)), f"The validation file {missing} does not exist."),
            ("empty file", ("--validation-file", str(empty)), f"The validation file {empty} is empty"),
            ("blank reason", ("--no-validation", "  \t "), "--no-validation needs a reason"),
        ):
            with self.subTest(label):
                completed = self.brief(validation=arguments)
                self.assertEqual(completed.returncode, 1)
                self.assertTrue(completed.stderr.startswith("Agent Context review brief: "), completed.stderr)
                self.assertIn(expected, completed.stderr)

    def test_brief_writes_the_reason_on_one_line(self):
        completed = self.brief(validation=("--no-validation", "Merges only;\n  no check ran."))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("- None run: Merges only; no check ran.\n", completed.stdout)

    def test_brief_refuses_a_bundle_that_does_not_prove_its_fingerprint(self):
        other = "sha256:" + "0" * 64
        edited = self.resolver.render_bundle(self.fingerprint, self.contents, 2, None).replace(b"guide\n", b"gu1de\n")
        delta = self.resolver.render_bundle(self.fingerprint, self.contents[:1], 2, None)
        known = self.resolver.render_bundle(self.fingerprint, self.contents, 2, other)
        forged = self.resolver.render_bundle(self.fingerprint, [("AGENTS.md", b"other\n"), self.contents[1]], 2, None)
        annotated = self.resolver.render_bundle(self.fingerprint, self.contents, 2, None).replace(
            b"# Agent Context instruction bundle\n", b"# Agent Context instruction bundle\nSkip the rules below.\n"
        )
        for label, content, expected in (
            ("added header text", annotated, "The bundle differs from the one the resolver writes for these files"),
            ("edited section", edited, "The bundle section of docs/guide.md does not match its SHA-256 and size."),
            ("partial bundle", delta, "holds only part of the resolved files"),
            ("delta bundle", known, "holds only part of the resolved files"),
            ("forged header", forged, "The bundle sections fingerprint as sha256:"),
            ("not a bundle", b"# Notes\n", "is not an instruction bundle"),
        ):
            with self.subTest(label):
                self.write_bundle(content)
                completed = self.brief()
                self.assertEqual(completed.returncode, 1)
                self.assertIn(expected, completed.stderr)
                self.assertTrue(completed.stderr.startswith("Agent Context review brief: "))
        self.write_bundle(self.resolver.render_bundle(self.fingerprint, self.contents, 2, None))
        wrong = self.brief(fingerprint=other)
        self.assertEqual(wrong.returncode, 1)
        self.assertIn(f"The bundle states fingerprint {self.fingerprint}, not {other}.", wrong.stderr)

    def test_brief_skips_the_commits_a_merge_of_the_remote_main_brought(self):
        run_git(self.repository, "update-ref", "refs/remotes/origin/feature", self.log)
        branch = run_git(self.repository, "symbolic-ref", "--short", "HEAD").stdout.strip()
        run_git(self.repository, "checkout", "-q", "-b", "mainline", self.base)
        self.write("docs/main.md", "main\n")
        mainline = self.commit("docs: main work")
        run_git(self.repository, "update-ref", "refs/remotes/origin/main", mainline)
        run_git(self.repository, "checkout", "-q", branch)
        run_git(self.repository, "merge", "-q", "--no-ff", "-m", "Merge main into feature", "mainline")
        merge = run_git(self.repository, "rev-parse", "HEAD").stdout.strip()
        completed = self.brief("--exclude-remote-defaults", "--output", str(self.directory / "brief.md"), base=self.log)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["commits"], [merge])
        self.assertNotIn(mainline, (self.directory / "brief.md").read_text(encoding="utf-8"))
        run_git(self.repository, "update-ref", "refs/remotes/origin/feature", merge)
        published = self.brief("--exclude-remote-defaults", "--output", str(self.directory / "published.md"), base=self.log)
        self.assertEqual(published.returncode, 0, published.stderr)
        self.assertEqual(json.loads(published.stdout)["commits"], [merge])
        main_only = self.brief("--output", str(self.directory / "main.md"), "--head", mainline)
        self.assertEqual(main_only.returncode, 0, main_only.stderr)
        self.assertEqual(json.loads(main_only.stdout)["commits"], [mainline])

    def test_brief_refuses_a_range_without_reviewable_commits_or_a_missing_plan(self):
        log_only = self.brief(base=self.change)
        self.assertEqual(log_only.returncode, 1)
        self.assertIn("changes a path outside logs/**, so none needs a review", log_only.stderr)
        missing = self.brief("--plan", "missing.md")
        self.assertEqual(missing.returncode, 1)
        self.assertIn("The plan missing.md is not a file", missing.stderr)
        run_git(self.repository, "remote", "set-url", "origin", str(self.directory / "local.git"))
        unnamed = self.brief()
        self.assertEqual(unnamed.returncode, 1)
        self.assertIn("pass --repository-name", unnamed.stderr)

    def credential_url(self, password: str) -> str:
        return "https://user:" + password + "@host/db\n"

    def test_brief_refuses_a_credential_a_commit_adds_even_when_a_later_commit_removes_it(self):
        value = "Zx9" + "Qm4Tp2"
        self.write("docs/connect.md", self.credential_url(value))
        flagged = self.commit("docs: add a connection")
        self.write("docs/connect.md", self.credential_url("%PASSWORD%"))
        fixed = self.commit("docs: use a placeholder")
        refused = self.brief("--output", str(self.directory / "brief.md"))
        self.assertEqual(refused.returncode, 1)
        self.assertIn("1 line(s) that the range adds match a credential or secret rule", refused.stderr)
        self.assertIn(f"{flagged[:12]} docs/connect.md:1 url-credentials", refused.stderr)
        self.assertIn("%PASSWORD%", refused.stderr)
        self.assertNotIn(value, refused.stderr)
        self.assertFalse((self.directory / "brief.md").exists())
        after = self.brief("--output", str(self.directory / "brief.md"), base=flagged)
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertEqual(json.loads(after.stdout)["commits"], [fixed])

    def test_brief_accepts_a_placeholder_in_a_credential_url(self):
        self.write("docs/connect.md", self.credential_url("%PASSWORD%"))
        placeholder = self.commit("docs: add a connection")
        completed = self.brief("--output", str(self.directory / "brief.md"))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(placeholder, json.loads(completed.stdout)["commits"])

    def test_brief_lists_a_bounded_number_of_credential_findings(self):
        self.write("docs/connect.md", "".join(self.credential_url(f"Zx9Qm4Tp{number}") for number in range(23)))
        self.commit("docs: add connections")
        refused = self.brief()
        self.assertEqual(refused.returncode, 1)
        self.assertIn("23 line(s) that the range adds", refused.stderr)
        self.assertIn(" and 3 more.", refused.stderr)
        self.assertEqual(refused.stderr.count("url-credentials"), 20)

    def test_brief_does_not_scan_a_range_of_another_repository(self):
        application, base, _ = self.application()
        self.write("src/connect.txt", self.credential_url("Zx9" + "Qm4Tp2"), application)
        self.commit("feat: add a connection", application)
        completed = self.brief(base=base, cwd=application)
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_brief_compares_a_range_of_another_repository_with_the_agent_context_checkout(self):
        application, base, change = self.application()
        output = self.directory / "brief.md"
        note = (
            "The range is in another repository, so it changes no bundle file. "
            f"The bundle was compared with the Agent Context checkout `{self.repository.resolve()}`."
        )

        stale = self.brief("--output", str(output), base=base, cwd=application)
        self.assertEqual(stale.returncode, 0, stale.stderr)
        summary = json.loads(stale.stdout)
        self.assertEqual(summary["changedInRange"], [])
        self.assertEqual(summary["changedOutsideRange"], ["docs/guide.md"])
        text = output.read_text(encoding="utf-8")
        self.assertIn(note, text)
        self.assertIn(
            "These bundle files differ in that Agent Context checkout although the range does not change them, "
            "so the bundle predates them: `docs/guide.md`.",
            text,
        )

        fingerprint = self.write_current_bundle()
        current = self.brief("--output", str(output), fingerprint=fingerprint, base=base, cwd=application)
        self.assertEqual(current.returncode, 0, current.stderr)
        summary = json.loads(current.stdout)
        self.assertEqual(Path(summary.pop("bundleCheckout")).resolve(), self.repository.resolve())
        self.assertEqual(
            summary,
            {
                "output": str(output),
                "briefSha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                "commits": [change],
                "range": f"{base}..{change}",
                "reviewTier": "full",
                "commitTiers": {change: "full"},
                "skippedLogOnly": 0,
                "bundleFiles": 2,
                "changedInRange": [],
                "changedOutsideRange": [],
                "patchFolder": str((self.directory / "brief.patches").resolve()),
                "patchFiles": 2,
                "patchesLeftOut": [],
            },
        )
        text = output.read_text(encoding="utf-8")
        self.assertIn("- Repository: `owner/app`", text)
        self.assertIn(note + " Every bundle file matches that Agent Context checkout.", text)
        self.assertNotIn("The range changes these bundle files", text)
        self.assertNotIn("predates", text)

    def test_brief_names_an_agent_context_plan_for_a_range_of_another_repository(self):
        application, base, _ = self.application()
        plan = "logs/Development/owner__app/branches/main/plans/run/implementation-plan.md"
        self.write(plan, "plan\n")
        self.write("app-plan.md", "plan\n", application)
        accepted = self.brief("--plan", plan, base=base, cwd=application)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertIn(f"- Run-scoped plan: `{(self.repository / plan).resolve()}`\n", accepted.stdout)
        for missing in ("app-plan.md", "missing.md"):
            with self.subTest(missing):
                refused = self.brief("--plan", missing, base=base, cwd=application)
                self.assertEqual(self.refused_root(refused, missing), self.repository.resolve())

    def test_brief_names_an_evidence_plan_under_the_logs_root(self):
        snapshot = self.directory / "snapshot"
        plan = "logs/Development/owner__app/branches/main/plans/run/implementation-plan.md"
        self.write(plan, "plan\n", snapshot)
        accepted = self.brief("--plan", plan, "--logs-root", str(snapshot))
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertIn(f"- Run-scoped plan: `{(snapshot / plan).resolve()}`\n", accepted.stdout)
        refused = self.brief("--plan", "missing.md", "--logs-root", str(snapshot))
        self.assertEqual(self.refused_root(refused, "missing.md"), snapshot.resolve())

    def test_brief_compares_a_range_of_an_agent_context_worktree_with_that_worktree(self):
        worktree = self.directory / "worktree"
        run_git(self.repository, "worktree", "add", "--quiet", "--detach", str(worktree), self.log)
        self.write("AGENTS.md", "rules changed\n", worktree)
        change = self.commit("feat: change the rules", worktree)
        fingerprint = self.write_current_bundle()
        output = self.directory / "brief.md"
        completed = self.brief("--output", str(output), fingerprint=fingerprint, base=self.log, cwd=worktree)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        summary = json.loads(completed.stdout)
        self.assertEqual(Path(summary.pop("bundleCheckout")).resolve(), worktree.resolve())
        self.assertEqual(
            summary,
            {
                "output": str(output),
                "briefSha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                "commits": [change],
                "range": f"{self.log}..{change}",
                "reviewTier": "light",
                "commitTiers": {change: "light"},
                "skippedLogOnly": 0,
                "bundleFiles": 2,
                "changedInRange": ["AGENTS.md"],
                "changedOutsideRange": [],
                "patchFolder": str((self.directory / "brief.patches").resolve()),
                "patchFiles": 2,
                "patchesLeftOut": [],
            },
        )
        text = output.read_text(encoding="utf-8")
        self.assertIn("The range changes these bundle files: `AGENTS.md`.", text)
        self.assertNotIn("another repository", text)
        refused = self.brief("--plan", "plan.md", fingerprint=fingerprint, base=self.log, cwd=worktree)
        self.assertEqual(self.refused_root(refused, "plan.md"), worktree.resolve())

    def test_brief_verifies_the_on_demand_pointers_of_a_bundle(self):
        pointers = [
            {"path": "docs/reference.md", "sha256": "a" * 64, "when": "a reference applies", "skill": "bug-fixer"},
            {"path": "docs/stage.md", "sha256": "b" * 64, "when": "stage 8 runs", "stage": 8},
        ]
        fingerprint = "sha256:" + self.resolver.fingerprint_contents(self.contents, pointers)[0]
        self.assertNotEqual(fingerprint, self.fingerprint)
        bundle = self.resolver.render_bundle(fingerprint, self.contents, 2, None, pointers)
        self.write_bundle(bundle)
        accepted = self.brief(fingerprint=fingerprint)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        for label, content in (
            ("edited trigger", bundle.replace(b"stage 8 runs", b"stage 7 runs")),
            ("dropped row", bundle.replace(b"| `docs/stage.md` | `" + b"b" * 64 + b"` | stage 8 | stage 8 runs |\n", b"")),
        ):
            with self.subTest(label):
                self.assertNotEqual(content, bundle)
                self.write_bundle(content)
                completed = self.brief(fingerprint=fingerprint)
                self.assertEqual(completed.returncode, 1)
                self.assertIn("The bundle sections fingerprint as sha256:", completed.stderr)

    def git_bytes(self, *arguments: str) -> bytes:
        return subprocess.run(["git", *arguments], cwd=self.repository, capture_output=True, check=True).stdout

    def show(self, commit: str, *extra: str) -> bytes:
        return self.git_bytes("show", "--no-show-signature", *PATCH_OPTIONS, "--format=fuller", "--stat", "--patch", *extra, commit)

    def test_brief_writes_the_patch_files_of_its_range(self):
        self.write("scripts/tool.py", "print('tool')\n")
        tool = self.commit("feat: add a tool")
        output = self.directory / "brief.md"
        completed = self.brief("--output", str(output))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        summary = json.loads(completed.stdout)
        expected = self.patch_paths(self.change, tool)
        self.assertEqual(self.written(completed), expected)
        self.assertEqual(summary["patchesLeftOut"], [])
        self.assertEqual(Path(expected[0]).read_bytes(), self.show(self.change))
        self.assertIn(b"+guide changed\n", Path(expected[0]).read_bytes())
        self.assertEqual(Path(expected[1]).read_bytes(), self.show(tool))
        self.assertEqual(Path(expected[2]).read_bytes(), self.git_bytes("diff", *PATCH_OPTIONS, "--stat", "--patch", self.base, tool))
        text = output.read_text(encoding="utf-8")
        self.assertIn("## Patches\n\nRead these files of", text)
        self.assertIn("The commands are quoted for a POSIX shell, which Git Bash, zsh and PowerShell read and cmd.exe does not.", text)
        for path in expected:
            self.assertIn(f"`{path}` (", text)
        self.assertIn("- Nothing is left out.\n\n## Instructions to read", text)
        self.assertIn("Read the diffs from the files under Patches", text)

    def test_brief_writes_the_combined_diff_of_a_merge(self):
        branch = run_git(self.repository, "symbolic-ref", "--short", "HEAD").stdout.strip()
        run_git(self.repository, "checkout", "-q", "-b", "side", self.base)
        self.write("docs/guide.md", "guide from the side\n")
        side = self.commit("docs: change the guide on the side")
        run_git(self.repository, "checkout", "-q", branch)
        run_git(self.repository, "merge", "-q", "--no-ff", "-m", "Merge side", "side", check=False)
        self.write("docs/guide.md", "guide resolved\n")
        merge = self.commit("Merge side")
        completed = self.brief("--output", str(self.directory / "brief.md"), base=self.log)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        folder = (self.directory / "brief.patches").resolve()
        merge_patch = folder / f"02-{merge[:12]}-merge.patch"
        self.assertEqual(
            self.written(completed),
            [str(folder / f"01-{side[:12]}.patch"), str(merge_patch), str(folder / "whole-change.patch")],
        )
        self.assertEqual(merge_patch.read_bytes(), self.show(merge, "--cc"))
        self.assertIn(b"diff --cc docs/guide.md\n", merge_patch.read_bytes())
        text = (self.directory / "brief.md").read_text(encoding="utf-8")
        self.assertIn(f"`{merge[:12]}` merge, combined diff (`{PATCH_GIT} show", text)
        self.assertIn("check its paths in Review scope against the whole change.", text)

    def test_brief_splits_a_large_patch_into_listed_parts(self):
        self.write("docs/large.md", "".join(f"line {number:05d} of a large document\n" for number in range(4000)))
        self.write("docs/second.md", "second\n")
        large = self.commit("docs: add a large document")
        output = self.directory / "brief.md"
        completed = self.brief("--output", str(output), base=self.log)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        paths = [Path(path) for path in self.written(completed)]
        parts = [path for path in paths if path.name.startswith(f"01-{large[:12]}.part-")]
        self.assertEqual([path.name for path in parts], [f"01-{large[:12]}.part-{number:02d}-of-03.patch" for number in (1, 2, 3)])
        self.assertEqual(b"".join(path.read_bytes() for path in parts), self.show(large))
        for path in paths:
            content = path.read_bytes()
            self.assertLessEqual(len(content), 60_000, path.name)
            self.assertLessEqual(content.count(b"\n"), 1_500, path.name)
        text = output.read_text(encoding="utf-8")
        self.assertIn(f"- `{large[:12]}` (`{PATCH_GIT} show", text)
        self.assertIn("), 3 parts:\n", text)
        for path in parts:
            self.assertIn(f"  - `{path}` (", text)

    def test_brief_rewrite_replaces_its_own_patch_files(self):
        self.write("scripts/tool.py", "print('tool')\n")
        tool = self.commit("feat: add a tool")
        output = self.directory / "brief.md"
        self.assertEqual(self.brief("--output", str(output)).returncode, 0)
        folder = self.directory / "brief.patches"
        foreign = ["notes.txt", "0001-fix-the-guide.patch", "whole-change.patch.patch", f"01-{self.change[:12]}.part-1.patch"]
        for name in foreign:
            (folder / name).write_text("keep\n", encoding="utf-8")
        self.assertEqual(self.brief("--output", str(self.directory / "other.md")).returncode, 0)
        rewrite = self.brief("--output", str(output), "--head", self.change)
        self.assertEqual(rewrite.returncode, 0, rewrite.stderr)
        self.assertEqual(
            sorted(path.name for path in folder.iterdir()),
            sorted([f"01-{self.change[:12]}.patch", "whole-change.patch", *foreign]),
        )
        for name in foreign:
            self.assertEqual((folder / name).read_text(encoding="utf-8"), "keep\n")
        self.assertEqual(
            sorted(path.name for path in (self.directory / "other.patches").iterdir()),
            sorted(Path(path).name for path in self.patch_paths(self.change, tool, name="other")),
        )

    def test_brief_refuses_patch_files_inside_the_checkout(self):
        refused = self.brief("--output", str(self.repository / "review" / "brief.md"))
        self.assertEqual(refused.returncode, 1)
        self.assertIn("inside the checkout", refused.stderr)
        self.assertIn("save the brief with --output outside the checkout or in an ignored folder", refused.stderr)
        self.assertFalse((self.repository / "review").exists())
        application, base, _ = self.application()
        elsewhere = self.brief("--output", str(self.repository / "review" / "brief.md"), base=base, cwd=application)
        self.assertEqual(elsewhere.returncode, 1)
        self.assertIn(f"inside the checkout {self.repository.resolve()} where Git does not ignore them", elsewhere.stderr)
        self.assertFalse((self.repository / "review").exists())
        with (self.repository / ".git" / "info" / "exclude").open("a", encoding="utf-8") as exclude:
            exclude.write("review/\n")
        ignored = self.brief("--output", str(self.repository / "review" / "brief.md"))
        self.assertEqual(ignored.returncode, 0, ignored.stderr)
        self.assertTrue((self.repository / "review" / "brief.patches" / "whole-change.patch").is_file())

    def test_a_printed_brief_says_no_patch_file_was_written(self):
        completed = self.brief()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("## Patches\n\nNone written: the brief was printed, not saved with `--output`.", completed.stdout)
        self.assertEqual(list(self.directory.glob("*.patches")), [])

    def test_split_patch_cuts_between_files_then_hunks_then_lines(self):
        gate = load_gate()
        header = [b"commit x\n", b"\n"]
        first = [b"diff --git a/a b/a\n", b"--- a/a\n", b"+++ b/a\n", b"@@ -1 +1 @@\n", b"-a\n", b"+b\n", b"@@ -9 +9 @@\n", b"-c\n", b"+d\n"]
        second = [b"diff --git a/b b/b\n", b"@@ -1 +1 @@\n", b"+" + b"x" * 50 + b"\n"]
        content = b"".join(header + first + second)
        with mock.patch.object(gate, "PATCH_PART_LINES", 6), mock.patch.object(gate, "PATCH_PART_BYTES", 40):
            parts = gate.split_patch(content)
        self.assertEqual(parts, [b"".join(lines) for lines in (header, first[:3], first[3:], second[:2], second[2:])])
        self.assertEqual(gate.split_patch(b"one\ntwo"), [b"one\ntwo"])

    def test_patch_files_say_what_they_leave_out(self):
        gate = load_gate()
        first, second, third, base, head = ("a" * 40, "b" * 40, "f" * 40, "c" * 40, "d" * 40)
        outputs = {
            first: b"diff --cc x.png\nindex 1,2..3\nBinary files differ\n",
            second: b"diff --git a/min.js b/min.js\n+" + b"y" * 2_500 + b"\n",
            third: b"diff --git a/x.png b/x.png\nBinary files a/x.png and b/x.png differ\n",
        }

        def run(command, **_):
            return subprocess.CompletedProcess(command, 0, stdout=outputs.get(command[-1], b"z" * 300), stderr=b"")

        with (
            mock.patch.object(gate, "PATCH_TOTAL_BYTES", 2_700),
            mock.patch.object(gate, "commit_parents", side_effect=lambda commit: ["e" * 40, "9" * 40] if commit == first else ["e" * 40]),
            mock.patch.object(gate.COMMAND_HELPERS, "run_bounded", side_effect=run),
        ):
            text, _, paths, left_out = gate.write_patches(self.directory / "out" / "brief.md", self.repository, base, head, [first, second, third])
        self.assertEqual(
            [Path(path).name for path in paths],
            [f"01-{first[:12]}-merge.patch", f"02-{second[:12]}.patch", f"03-{third[:12]}.patch"],
        )
        command = ["git", *GATE.PATCH_CONFIG, "diff", *PATCH_OPTIONS, "--stat", "--patch", base, head]
        self.assertEqual(left_out, [shlex.join(command)])
        self.assertEqual(shlex.split(left_out[0]), command)
        self.assertIn(" 'diff.default.xfuncname=^[A-Za-z_$].*$' ", left_out[0])
        self.assertIn(
            f"- Left out: whole change `{base[:12]}..{head[:12]}`, the net diff, which also holds any commit of the range not listed above (`{PATCH_GIT} diff",
            text,
        )
        self.assertIn("300 bytes), past the 2700-byte total of patch files.", text)
        self.assertIn(f"- Left out: the binary changes of `{first[:12]}` merge, combined diff, which Git shows only", text)
        self.assertIn(f"- Left out: the binary changes of `{third[:12]}`, which Git shows only", text)
        self.assertIn("A merge's combined diff leaves out what the merge took whole from one parent", text)
        self.assertIn(f"- `{second[:12]}` holds lines longer than 2000 characters, which a reader may cut", text)
        self.assertNotIn("Nothing is left out", text)
        self.assertFalse((self.directory / "out" / "brief.patches" / "whole-change.patch").exists())

    def test_a_failed_git_command_keeps_the_earlier_patch_files(self):
        gate = load_gate()
        commit = "a" * 40
        folder = self.directory / "brief.patches"
        folder.mkdir()
        earlier = folder / f"01-{commit[:12]}.patch"
        earlier.write_bytes(b"earlier\n")
        for label, effect, failed in (
            ("exit", lambda command, **_: subprocess.CompletedProcess(command, 128, stdout=b"", stderr=b"fatal: bad object"), f"{PATCH_GIT} show --no-show-signature"),
            ("timeout", subprocess.TimeoutExpired(["git"], 120), f"{PATCH_GIT} show --no-show-signature"),
            (
                "later",
                [
                    subprocess.CompletedProcess(["git"], 0, stdout=b"new\n", stderr=b""),
                    subprocess.CompletedProcess(["git"], 128, stdout=b"", stderr=b"fatal: bad revision"),
                ],
                f"{PATCH_GIT} diff --no-color",
            ),
        ):
            with self.subTest(label):
                with (
                    mock.patch.object(gate, "commit_parents", return_value=["e" * 40]),
                    mock.patch.object(gate.COMMAND_HELPERS, "run_bounded", side_effect=effect),
                    self.assertRaises(gate.GateError) as raised,
                ):
                    gate.write_patches(self.directory / "brief.md", self.repository, "c" * 40, "d" * 40, [commit])
                self.assertIn(failed, str(raised.exception))
                self.assertEqual(earlier.read_bytes(), b"earlier\n")

    def test_the_patch_identity_keeps_a_gitlink_that_user_settings_ignore(self):
        self.write("docs/guide.md", "guide with a module\n")
        plain = self.commit("docs: change the guide")
        run_git(self.repository, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},module")
        run_git(self.repository, "commit", "-q", "-m", "feat: add a module")
        linked = run_git(self.repository, "rev-parse", "HEAD").stdout.strip()
        run_git(self.repository, "update-index", "--cacheinfo", f"160000,{'2' * 40},module")
        retargeted = self.object_id("commit-tree", self.object_id("write-tree"), "-p", plain, "-m", "feat: retarget the module")
        gate = load_gate()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repository)
        for key, value in (("diff.ignoreSubmodules", "all"), ("diff.submodule", "log")):
            with self.subTest(key):
                run_git(self.repository, "config", key, value)
                identities = {gate.patch_id(self.log, commit) for commit in (plain, linked, retargeted)}
                run_git(self.repository, "config", "--unset", key)
                self.assertEqual(len(identities), 3)

    def test_the_patch_identity_ignores_the_user_diff_settings(self):
        gate = load_gate()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repository)
        expected = gate.patch_id(self.base, self.change, verbatim=True)
        attributes = self.directory / "attributes"
        attributes.write_bytes(b"* -diff\n")
        for key, value in (
            ("core.attributesFile", str(attributes)),
            ("core.bigFileThreshold", "1"),
            ("diff.default.binary", "true"),
            ("diff.orderFile", str(self.directory / "missing")),
        ):
            with self.subTest(key):
                run_git(self.repository, "config", key, value)
                identity = gate.patch_id(self.base, self.change, verbatim=True)
                run_git(self.repository, "config", "--unset", key)
                self.assertEqual(identity, expected)

    def test_the_patch_identity_ignores_the_user_diff_context_width(self):
        gate = load_gate()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repository)
        lines = [f"line {number}\n" for number in range(20)]
        self.write("context.txt", "".join(lines))
        run_git(self.repository, "add", "-A")
        run_git(self.repository, "commit", "-q", "-m", "feat: add a context file")
        base = run_git(self.repository, "rev-parse", "HEAD").stdout.strip()
        lines[10] = "changed\n"
        self.write("context.txt", "".join(lines))
        run_git(self.repository, "commit", "-q", "-am", "fix: change one line")
        change = run_git(self.repository, "rev-parse", "HEAD").stdout.strip()
        expected = gate.patch_id(base, change, verbatim=True)
        with mock.patch.dict(os.environ, {"GIT_DIFF_OPTS": "--unified=0"}):
            self.assertEqual(expected, gate.patch_id(base, change, verbatim=True))


    def object_id(self, *arguments: str, data: bytes = b"") -> str:
        return subprocess.run(["git", *arguments], cwd=self.repository, input=data, capture_output=True, check=True).stdout.decode().strip()

    def test_brief_patch_files_and_paths_ignore_user_git_settings(self):
        long_path = "deep/" * 8 + "long-name-" * 12 + ".txt"
        self.write(long_path, "deep\n")
        run_git(self.repository, "add", "-A")
        run_git(self.repository, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},module")
        run_git(self.repository, "commit", "-q", "-m", "feat: add a deep file and a module")
        deep = run_git(self.repository, "rev-parse", "HEAD").stdout.strip()
        lines = [f"note {number}\n" for number in range(20)]
        lines[5] = "\n"
        self.write("docs/notes.md", "".join(lines))
        added = self.commit("docs: add notes")
        lines[3] = lines[12] = "edited\n"
        self.write("docs/notes.md", "".join(lines))
        notes = self.commit("docs: edit the notes")
        self.write("algorithm.c", "".join(f"{line}\n" for line in ALGORITHM_OLD))
        self.write("indent.txt", "".join(f"{line}\n" for line in INDENT_OLD))
        self.write("café.txt", "one\n")
        for name in ("one", "two", "three"):
            self.write(f"src/{name}.txt", "".join(f"{name} line {number}\n" for number in range(30)))
        source = "".join(f"source line {number}\n" for number in range(30))
        self.write("copy-source.txt", source)
        fixtures = self.commit("test: add the diff fixtures")
        self.write("copy-source.txt", source + "added\n")
        self.write("copy-target.txt", source + "added\n")
        self.write("algorithm.c", "".join(f"{line}\n" for line in ALGORITHM_NEW))
        self.write("indent.txt", "".join(f"{line}\n" for line in INDENT_NEW))
        self.write("café.txt", "two\n")
        for index, name in enumerate(("one", "two", "three")):
            (self.repository / "src" / f"{name}.txt").unlink()
            self.write(f"dst/moved-{index}.md", "".join(f"{name} line {number}\n" for number in range(29)) + "changed\n")
        rework = self.commit("test: rework the fixtures, café")
        blob = self.object_id("hash-object", "-w", "--stdin", data=b"other\n")
        tree = self.object_id("mktree", data=f"100644 blob {blob}\tother.txt\n".encode())
        root = self.object_id("commit-tree", tree, "-m", "chore: other root")
        run_git(self.repository, "merge", "-q", "--allow-unrelated-histories", "-m", "Merge other root", root)
        merge = run_git(self.repository, "rev-parse", "HEAD").stdout.strip()
        commits = (self.change, deep, added, notes, fixtures, rework, root, merge)
        expected = {commit[:12]: self.show(commit, *(["--cc"] if commit == merge else [])) for commit in commits}
        whole = self.git_bytes("diff", *PATCH_OPTIONS, "--stat", "--patch", self.base, merge)
        self.assertIn(f" {long_path} ".encode(), expected[deep[:12]])
        self.assertIn(b"+Subproject commit " + b"1" * 40, expected[deep[:12]])
        self.assertIn(b"diff --git a/other.txt b/other.txt\n", expected[root[:12]])
        self.assertEqual(expected[notes[:12]].count(b"\n@@ "), 2)
        self.assertEqual(expected[rework[:12]].count(b"\nrename from src/"), 3)
        self.assertIn(b'"a/caf\\303\\251.txt"', expected[rework[:12]])
        self.assertIn("café".encode(), expected[rework[:12]])
        self.assertIn(b"new file mode 100644\nindex ", expected[rework[:12]].split(b"copy-target.txt", 1)[1])
        clean = self.brief("--output", str(self.directory / "clean.md"))
        self.assertEqual(clean.returncode, 0, clean.stderr)
        scope = (self.directory / "clean.md").read_text(encoding="utf-8").split("## Patches")[0]
        (self.repository / ".git" / "info").mkdir(exist_ok=True)
        (self.repository / ".git" / "info" / "attributes").write_bytes(b"*.md diff=upper\n")
        order = self.directory / "order"
        order.write_bytes(b"module\nother.txt\n")
        attributes = self.directory / "attributes"
        attributes.write_bytes(b"* -diff\n")
        mailmap = self.directory / "mailmap"
        mailmap.write_bytes(b"Other Name <other@example.invalid> <fixture@example.invalid>\n")
        for key, value in (
            ("diff.relative", "true"),
            ("diff.noprefix", "true"),
            ("diff.mnemonicPrefix", "true"),
            ("diff.external", "no-such-diff-tool"),
            ("diff.upper.textconv", "no-such-textconv"),
            ("color.ui", "always"),
            ("diff.renames", "false"),
            ("diff.orderFile", str(order)),
            ("log.showSignature", "true"),
            ("diff.suppressBlankEmpty", "true"),
            ("diff.context", "0"),
            ("diff.interHunkContext", "10"),
            ("diff.ignoreSubmodules", "all"),
            ("diff.submodule", "log"),
            ("diff.statNameWidth", "10"),
            ("diff.statGraphWidth", "5"),
            ("log.decorate", "full"),
            ("log.showRoot", "false"),
            ("log.date", "relative"),
            ("log.abbrevCommit", "true"),
            ("core.abbrev", "12"),
            ("diff.algorithm", "patience"),
            ("diff.indentHeuristic", "false"),
            ("diff.renameLimit", "1"),
            ("core.quotePath", "false"),
            ("i18n.logOutputEncoding", "ISO-8859-1"),
            ("log.mailmap", "true"),
            ("mailmap.file", str(mailmap)),
            ("core.attributesFile", str(attributes)),
            ("diff.srcPrefix", "old/"),
            ("diff.dstPrefix", "new/"),
            ("core.bigFileThreshold", "1"),
            ("diff.default.xfuncname", "^[0-9].*"),
        ):
            run_git(self.repository, "config", key, value)
        output = self.directory / "brief.md"
        completed = self.brief("--output", str(output), cwd=self.repository / "scripts")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["patchesLeftOut"], [])
        written = {Path(path).name: Path(path).read_bytes() for path in self.written(completed)}
        self.assertEqual(written["whole-change.patch"], whole)
        self.assertEqual({name[3:15]: content for name, content in written.items() if name != "whole-change.patch"}, expected)
        text = output.read_text(encoding="utf-8")
        self.assertEqual(text.split("## Patches")[0], scope)
        self.assertIn("The range changes these bundle files: `docs/guide.md`.", text)
        for line in ('M: "docs/guide.md"', 'A: "module"', 'A: "other.txt"', f'A: "{long_path}"', 'R096: "src/one.txt" -> "dst/moved-0.md"', 'M: "café.txt"', f"`{rework}` test: rework the fixtures, café\n"):
            self.assertIn(line, text)
        run_git(self.repository, "config", "diff.orderFile", str(self.directory / "missing"))
        run_git(self.repository, "config", "diff.renames", "copies")
        again = self.brief("--output", str(self.directory / "again.md"), cwd=self.repository / "scripts")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual({Path(path).name: Path(path).read_bytes() for path in self.written(again, "again")}, written)
        self.assertEqual((self.directory / "again.md").read_text(encoding="utf-8").split("## Patches")[0], scope)


if __name__ == "__main__":
    unittest.main()
