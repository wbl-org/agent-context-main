from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "git_state.py"
AUTHORING_CHECKER = ("check_authoring_rules.py", "validate_commit_message.py", "project_development_state.py", "script_helpers.py")


def run_git(repository: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(f"git {' '.join(arguments)} failed: {completed.stderr}")
    return completed.stdout


def configure(repository: Path) -> None:
    for key, value in (("user.name", "WBLD4A"), ("user.email", "fixture@example.invalid"), ("core.autocrlf", "false")):
        run_git(repository, "config", key, value)


@contextlib.contextmanager
def isolated_git_config():
    with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}):
        for name in ("GIT_CONFIG", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_SYSTEM"):
            os.environ.pop(name, None)
        yield



@contextlib.contextmanager
def isolated_identity_cli(git_state, overrides=None):
    fixture_environment = mock.Mock(wraps=os)
    fixture_environment.environ = {
        name: value for name, value in os.environ.items()
        if name not in {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"}
    }
    fixture_environment.environ.update(overrides or {})
    with mock.patch.object(git_state, "os", fixture_environment):
        yield


class GitStateTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(mock.patch.dict(os.environ))
        for variable in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
            os.environ.pop(variable, None)
        cls.seed_directory = tempfile.TemporaryDirectory(prefix="git-state-seed-")
        cls.addClassCleanup(cls.seed_directory.cleanup)
        fixture = cls()
        with isolated_git_config():
            fixture.build_fixture(Path(cls.seed_directory.name))

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.remote = self.base / "remote.git"
        self.clone = self.base / "clone"
        seed = Path(self.seed_directory.name)
        shutil.copytree(seed / "remote.git", self.remote)
        shutil.copytree(seed / "clone", self.clone)
        with isolated_git_config():
            run_git(self.clone, "remote", "set-url", "origin", str(self.remote))
        environment = mock.patch.dict(os.environ, {"AGENT_CONTEXT_MACHINE_STATE": str(self.base / "machine-state")})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("AGENT_CONTEXT_SESSION_ID", None)

    def build_fixture(self, base):
        self.remote = base / "remote.git"
        self.clone = base / "clone"
        run_git(base, "init", "--bare", str(self.remote))
        run_git(base, "init", str(self.clone))
        run_git(self.clone, "checkout", "-b", "main")
        configure(self.clone)
        self.commit(self.clone, "README.md", "fixture\n", "chore: fixture")
        run_git(self.clone, "remote", "add", "origin", str(self.remote))
        run_git(self.clone, "push", "-q", "-u", "origin", "main")

    def tearDown(self):
        self.temporary.cleanup()

    def commit(self, repository: Path, relative: str, content: str, message: str) -> str:
        path = repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        run_git(repository, "add", "-A")
        run_git(repository, "commit", "-q", "-m", message)
        return run_git(repository, "rev-parse", "HEAD").strip()

    def state(self, *arguments: str, repository: Path | None = None, code: int = 0) -> dict:
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--repository", str(repository or self.clone), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(completed.returncode, code, completed.stderr)
        return json.loads(completed.stdout)

    def install_gate(self, scanner: bool = True) -> None:
        names = ["review_approval.py", "classify_changed_paths.py", "script_helpers.py", "repository_identity.py", "session_lease.py", "machine_lock.py", "local_checks.py", "delegation_guard.py"] + (["scan_sensitive_content.py", *AUTHORING_CHECKER] if scanner else [])
        (self.clone / "scripts").mkdir(exist_ok=True)
        for name in names:
            shutil.copy2(ROOT / "scripts" / name, self.clone / "scripts" / name)
        (self.clone / ".agents").mkdir(exist_ok=True)
        shutil.copy2(ROOT / ".agents" / "repository-aliases.json", self.clone / ".agents" / "repository-aliases.json")
        (self.clone / "setup" / "git-hooks").mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "setup" / "git-hooks" / "pre-push", self.clone / "setup" / "git-hooks" / "pre-push")

    def approve(self, commit: str) -> None:
        verdict = self.base / "verdict.txt"
        verdict.write_text("VERDICT: APPROVE\n", encoding="utf-8")
        subprocess.run(
            [sys.executable, str(self.clone / "scripts" / "review_approval.py"), "approve", commit, "--verdict-file", str(verdict), "--reviewer", "fixture"],
            cwd=self.clone,
            capture_output=True,
            check=True,
        )

    def other_clone(self) -> Path:
        other = self.base / "other"
        run_git(self.base, "clone", "-q", "-c", "core.autocrlf=false", "-b", "main", str(self.remote), str(other))
        configure(other)
        return other

    SIGNED_MAIN = "the push to main would be refused by the signed-main check: "

    NO_SIGNERS = SIGNED_MAIN + "Main pushes require one local agentcontext.allowedSignersFile setting."

    def agent_context_main_push(self) -> None:
        self.install_gate()
        run_git(self.clone, "config", "core.hooksPath", "setup/git-hooks")
        run_git(self.clone, "remote", "set-url", "--push", "origin", "https://github.com/wbl-org/agent-context.git")
        gate = self.clone / "scripts" / "review_approval.py"
        run = '{"head_sha": commit, "event": "workflow_dispatch", "conclusion": "success", "display_title": "Test Agent Context, base none"}'
        gate.write_text(gate.read_text(encoding="utf-8") + f"\n\ndef linux_test_runs(commit):\n    return [{run}]\n", encoding="utf-8")

    def push_to_a_destination_the_remote_deleted(self) -> None:
        self.agent_context_main_push()
        other = self.other_clone()
        run_git(other, "checkout", "-q", "-b", "task")
        self.commit(other, "docs/other.md", "other\n", "docs: other")
        run_git(other, "push", "-q", "origin", "task")
        run_git(self.clone, "fetch", "-q", "origin")
        run_git(other, "push", "-q", "origin", "--delete", "task")
        run_git(self.clone, "checkout", "-q", "-b", "task", "origin/main")
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "docs: guide"))

    LINUX_RUN = "the push to main would be refused by the Linux-run check: "

    def code_main_push(self, tampering: str) -> str:
        self.agent_context_main_push()
        head = self.commit(self.clone, "scripts/tool.py", "print(1)\n", "feat: tool")
        self.approve(head)
        gate = self.clone / "scripts" / "review_approval.py"
        gate.write_text(gate.read_text(encoding="utf-8") + "\n\n" + tampering, encoding="utf-8")
        return head

    def main_push_blockers(self) -> list[str]:
        return self.state("--push-preflight", "--base", "origin/main", "--push-to", "main", code=1)["pushPreflight"]["blockers"]


class GitStateTests(GitStateTestCase):
    def test_untracked_special_files_do_not_appear_in_the_worktree_status(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import git_state

        mount = self.clone / "sandbox-mount"
        mount.touch()
        self.assertIn("sandbox-mount", run_git(self.clone, "ls-files", "--others"))
        real_lstat = Path.lstat

        def lstat(path):
            if path.name == mount.name:
                return mock.Mock(st_mode=stat.S_IFCHR)
            return real_lstat(path)

        with mock.patch.object(Path, "lstat", lstat):
            self.assertTrue(git_state.collect(self.clone, False, "origin", None, 20)["clean"])
            (self.clone / "ordinary.txt").touch()
            state = git_state.collect(self.clone, False, "origin", None, 20)
        self.assertEqual(state["changes"]["untracked"], {"count": 1, "paths": ["ordinary.txt"]})

    def test_a_merge_of_a_commit_that_only_another_remote_holds_is_missing(self):
        upstream = self.base / "upstream.git"
        run_git(self.base, "init", "-q", "--bare", str(upstream))
        other = self.other_clone()
        self.commit(other, "docs/other.md", "other\n", "docs: other")
        run_git(other, "push", "-q", str(upstream), "main")
        self.install_gate()
        run_git(self.clone, "add", "-A")
        run_git(self.clone, "commit", "-q", "-m", "chore: gate")
        run_git(self.clone, "push", "-q", "origin", "main")
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "docs: guide"))
        run_git(self.clone, "remote", "add", "upstream", str(upstream))
        run_git(self.clone, "fetch", "-q", "upstream")
        run_git(self.clone, "merge", "-q", "--no-edit", "upstream/main")
        merge = run_git(self.clone, "rev-parse", "HEAD").strip()
        self.assertIn(merge, self.state("--base", "origin/main")["missingApprovals"])
        run_git(other, "push", "-q", "origin", "main:shared")
        run_git(self.clone, "fetch", "-q", "origin")
        self.assertNotIn(merge, self.state("--base", "origin/main")["missingApprovals"])

    def test_clean_branch_in_sync_with_its_upstream(self):
        report = self.state()
        self.assertEqual(report["branch"], "main")
        self.assertEqual(report["head"], run_git(self.clone, "rev-parse", "HEAD").strip())
        self.assertEqual(report["headSubject"], "chore: fixture")
        self.assertEqual(report["upstream"], "origin/main")
        self.assertEqual(report["comparedWith"], "origin/main")
        self.assertEqual((report["ahead"], report["behind"]), (0, 0))
        self.assertEqual(report["changes"], {})
        self.assertTrue(report["clean"])
        self.assertIsNone(report["operation"])
        self.assertFalse(report["fetch"]["requested"])
        self.assertNotIn("missingApprovals", report)

    def test_fixture_copies_keep_independent_commits_config_and_remotes(self):
        baseline = run_git(self.clone, "rev-parse", "HEAD").strip()
        self.commit(self.clone, "first.txt", "first\n", "feat: change first fixture")
        run_git(self.clone, "push", "-q", "origin", "main")
        run_git(self.clone, "config", "user.name", "Changed")
        second = type(self)()
        second.setUp()
        self.addCleanup(second.doCleanups)
        self.assertEqual(run_git(second.clone, "rev-parse", "HEAD").strip(), baseline)
        self.assertEqual(run_git(second.remote, "rev-parse", "refs/heads/main").strip(), baseline)
        self.assertEqual(run_git(second.clone, "config", "user.name").strip(), "WBLD4A")
        self.assertEqual(run_git(second.clone, "remote", "get-url", "origin").strip(), str(second.remote))
        self.assertFalse((second.clone / "first.txt").exists())

    def test_ahead_commits_and_changes_are_grouped_by_kind(self):
        first = self.commit(self.clone, "a.txt", "a\n", "feat: a")
        second = self.commit(self.clone, "b.txt", "b\n", "feat: b")
        (self.clone / "a.txt").write_text("a changed\n", encoding="utf-8")
        (self.clone / "b.txt").write_text("b staged\n", encoding="utf-8")
        run_git(self.clone, "add", "b.txt")
        (self.clone / "b.txt").write_text("b staged then changed\n", encoding="utf-8")
        (self.clone / "new.txt").write_text("new\n", encoding="utf-8")
        run_git(self.clone, "mv", "README.md", "RENAMED.md")

        report = self.state()
        self.assertEqual((report["ahead"], report["behind"]), (2, 0))
        self.assertEqual([commit["sha"] for commit in report["aheadCommits"]], [second, first])
        self.assertEqual(report["aheadCommits"][0]["subject"], "feat: b")
        changes = report["changes"]
        self.assertEqual(sorted(changes["staged"]["paths"]), ["RENAMED.md", "b.txt"])
        self.assertEqual(sorted(changes["unstaged"]["paths"]), ["a.txt", "b.txt"])
        self.assertEqual(changes["untracked"], {"count": 1, "paths": ["new.txt"]})
        self.assertNotIn("conflicted", changes)
        self.assertFalse(report["clean"])

    def test_limit_caps_lists_but_not_counts(self):
        for name in ("a", "b", "c"):
            self.commit(self.clone, f"{name}.txt", f"{name}\n", f"feat: {name}")
        for name in ("a", "b", "c"):
            (self.clone / f"{name}.new").write_text("new\n", encoding="utf-8")
        report = self.state("--limit", "2")
        self.assertEqual(report["ahead"], 3)
        self.assertEqual(len(report["aheadCommits"]), 2)
        self.assertEqual(report["changes"]["untracked"]["count"], 3)
        self.assertEqual(len(report["changes"]["untracked"]["paths"]), 2)

    def test_fetch_reveals_commits_pushed_elsewhere(self):
        other = self.other_clone()
        pushed = self.commit(other, "remote.txt", "remote\n", "feat: remote")
        run_git(other, "push", "-q", "origin", "main")

        stale = self.state()
        self.assertEqual(stale["behind"], 0)

        report = self.state("--fetch")
        self.assertEqual(report["fetch"], {"requested": True, "remote": "origin", "ok": True, "error": None})
        self.assertEqual(report["behind"], 1)
        self.assertEqual(report["behindCommits"], [{"sha": pushed, "subject": "feat: remote"}])

    def test_failed_fetch_is_reported_without_aborting(self):
        run_git(self.clone, "remote", "set-url", "origin", str(self.base / "missing.git"))
        report = self.state("--fetch")
        self.assertFalse(report["fetch"]["ok"])
        self.assertTrue(report["fetch"]["error"])
        self.assertEqual(report["branch"], "main")

    def test_only_old_ref_locks_are_reported_as_stale_and_none_is_removed(self):
        refs = self.clone / ".git" / "refs" / "remotes" / "origin"
        stale, recent = refs / "HEAD.lock", refs / "main.lock"
        stale.touch()
        recent.touch()
        two_hours_ago = time.time() - 7200
        os.utime(stale, (two_hours_ago, two_hours_ago))
        worktree = self.base / "locked-worktree"
        run_git(self.clone, "worktree", "add", "-q", "--detach", str(worktree))
        for repository in (self.clone, worktree):
            with self.subTest(repository=repository.name):
                (lock,) = self.state(repository=repository)["staleRefLocks"]
                self.assertTrue(os.path.samefile(lock["path"], stale))
                self.assertGreaterEqual(lock["ageMinutes"], 119)
                self.assertEqual(lock["action"], "report")
                self.assertTrue(lock["gitProcesses"] is None or lock["gitProcesses"] >= 0)
                self.assertTrue(lock["reportLine"].startswith(f"Stale ref lock {lock['path']}, "))
        self.assertTrue(stale.exists() and recent.exists())

    def test_the_stale_lock_report_line_names_the_action_and_its_rule(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import git_state

        lock = self.clone / ".git" / "refs" / "remotes" / "origin" / "HEAD.lock"
        lock.touch()
        cases = (
            (5 * 86400, 0, "remove", ", 5 days old: older than 24 hours, no Git process ran"),
            (5 * 86400, 2, "report", ", 5 days old, left in place (2 Git process(es) running): the user removes it"),
            (5 * 86400, None, "report", "left in place (the running Git processes could not be listed): the user"),
            (3 * 3600, 0, "report", ", 3 hours old, left in place (younger than 24 hours): the user removes it, "
                                    "or a later session does once it is 24 hours old with no Git process running"),
        )
        for age, processes, action, wording in cases:
            with self.subTest(age=age, processes=processes):
                then = time.time() - age
                os.utime(lock, (then, then))
                with mock.patch.object(git_state, "running_git_processes", return_value=processes):
                    (entry,) = git_state.stale_ref_locks(self.clone)
                self.assertEqual(entry["action"], action)
                self.assertIn(wording, entry["reportLine"])
                self.assertTrue(Path(entry["rule"]).is_file())
        with (mock.patch.object(git_state, "LOCK_REMOVAL_MIN_AGE_SECONDS", None),
              mock.patch.object(git_state, "running_git_processes", return_value=0)):
            (entry,) = git_state.stale_ref_locks(self.clone)
        self.assertEqual(entry["action"], "report")
        self.assertTrue(entry["reportLine"].endswith(", left in place: the user decides whether to remove it"))
        self.assertTrue(lock.exists())

    def test_removal_needs_the_age_set_by_the_rule_and_no_git_process(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import git_state

        self.assertEqual(git_state.LOCK_REMOVAL_MIN_AGE_SECONDS, 24 * 3600)
        self.assertEqual(git_state.lock_action(25 * 3600, 0), "remove")
        self.assertEqual(git_state.lock_action(24 * 3600, 0), "remove")
        self.assertEqual(git_state.lock_action(24 * 3600 - 1, 0), "report")
        self.assertEqual(git_state.lock_action(23 * 3600, 0), "report")
        self.assertEqual(git_state.lock_action(25 * 3600, 1), "report")
        self.assertEqual(git_state.lock_action(25 * 3600, None), "report")
        with mock.patch.object(git_state, "LOCK_REMOVAL_MIN_AGE_SECONDS", None):
            self.assertEqual(git_state.lock_action(30 * 86400, 0), "report")

    def test_git_processes_are_counted_by_image_name(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import git_state

        windows = '"git.exe","10","Console","1","5,000 K"\n"git-remote-https.exe","11","Console","1","9,000 K"\n"gitk.exe","12","",""\n'
        posix = "/usr/bin/git\ngit-remote-https\nbash\ngitk\n"
        for name, output in (("nt", windows), ("posix", posix)):
            with self.subTest(os=name), mock.patch.object(git_state.os, "name", name), \
                    mock.patch.object(git_state.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")):
                self.assertEqual(git_state.running_git_processes(), 2)
        with mock.patch.object(git_state.subprocess, "run", side_effect=OSError("no tasklist")):
            self.assertIsNone(git_state.running_git_processes())

    def test_a_git_failure_without_error_output_reports_its_exit_code(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import git_state

        silent = subprocess.CompletedProcess(["git"], 3221225794, "", "")
        with mock.patch.object(git_state, "run_git", return_value=silent):
            with self.assertRaisesRegex(git_state.StateError, "^git rev-list HEAD failed with exit code 3221225794: no error output$"):
                git_state.git(self.clone, "rev-list", "HEAD")

    def test_a_signature_display_setting_never_reaches_the_report(self):
        self.commit(self.clone, "signed.txt", "signed\n", "feat: signed")
        raw = run_git(self.clone, "cat-file", "commit", "HEAD")
        header, message = raw.split("\n\n", 1)
        signature = "gpgsig -----BEGIN SSH SIGNATURE-----\n AAAA\n -----END SSH SIGNATURE-----"
        source = self.base / "signed-commit"
        source.write_bytes(f"{header}\n{signature}\n\n{message}".encode("utf-8"))
        signed = run_git(self.clone, "hash-object", "-t", "commit", "-w", str(source)).strip()
        run_git(self.clone, "update-ref", "HEAD", signed)
        run_git(self.clone, "config", "log.showSignature", "true")
        self.assertNotEqual(run_git(self.clone, "log", "-1", "--format=%s"), "feat: signed\n")
        report = self.state("--expected-identity", "WBLD4A")
        self.assertEqual(report["headSubject"], "feat: signed")
        self.assertEqual(report["aheadCommits"], [{"sha": signed, "subject": "feat: signed"}])
        self.assertEqual(report["identity"]["commitsChecked"], 1)

    def test_stalled_fetch_is_reported_and_never_prompts(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import git_state

        real_run = subprocess.run
        fetches = []

        def stalled_fetch(command, **options):
            if command[3] != "fetch":
                return real_run(command, **options)
            fetches.append((command, options))
            raise subprocess.TimeoutExpired(command, options["timeout"])

        output = io.StringIO()
        with mock.patch.object(git_state.subprocess, "run", side_effect=stalled_fetch), contextlib.redirect_stdout(output):
            code = git_state.main(["--repository", str(self.clone), "--fetch"])
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["fetch"], {"requested": True, "remote": "origin", "ok": False, "error": f"git fetch timed out after {git_state.FETCH_TIMEOUT_SECONDS} seconds"})
        self.assertEqual(report["branch"], "main")
        ((command, options),) = fetches
        self.assertEqual(command[3:], ["fetch", "--quiet", "origin"])
        self.assertEqual((options["env"]["GIT_TERMINAL_PROMPT"], options["env"]["GCM_INTERACTIVE"], options["env"]["GIT_ASKPASS"]), ("0", "never", ""))
        self.assertEqual(options["timeout"], git_state.FETCH_TIMEOUT_SECONDS)
        self.assertIs(options["stdin"], subprocess.DEVNULL)
        self.assertNotIn("capture_output", options)
        self.assertNotEqual(options["stderr"], subprocess.PIPE)

    def test_detached_worktree_compares_with_the_given_base_or_remote_head(self):
        worktree = self.base / "worktree"
        run_git(self.clone, "worktree", "add", "-q", "--detach", str(worktree), "origin/main")
        self.commit(worktree, "w.txt", "w\n", "feat: w")

        without_default = self.state(repository=worktree)
        self.assertIsNone(without_default["branch"])
        self.assertIsNone(without_default["comparedWith"])
        self.assertIsNone(without_default["ahead"])

        explicit = self.state("--base", "origin/main", repository=worktree)
        self.assertEqual((explicit["comparedWith"], explicit["ahead"]), ("origin/main", 1))

        run_git(self.clone, "remote", "set-head", "origin", "main")
        fallback = self.state(repository=worktree)
        self.assertEqual((fallback["comparedWith"], fallback["ahead"]), ("origin/main", 1))

    def test_unknown_base_is_reported(self):
        report = self.state("--base", "origin/missing")
        self.assertEqual(report["comparedWithError"], "Unknown reference: origin/missing")
        self.assertIsNone(report["ahead"])

    def test_operation_in_progress_is_detected(self):
        other = self.other_clone()
        self.commit(other, "README.md", "remote change\n", "feat: remote")
        run_git(other, "push", "-q", "origin", "main")
        self.commit(self.clone, "README.md", "local change\n", "feat: local")
        run_git(self.clone, "fetch", "-q", "origin")
        subprocess.run(["git", "-C", str(self.clone), "merge", "origin/main"], capture_output=True, check=False)

        report = self.state()
        self.assertEqual(report["operation"], "merge")
        self.assertEqual(report["changes"]["conflicted"]["paths"], ["README.md"])

    def test_commits_to_push_carry_their_approval_state(self):
        (self.clone / "scripts").mkdir()
        shutil.copy2(ROOT / "scripts" / "review_approval.py", self.clone / "scripts" / "review_approval.py")
        shutil.copy2(ROOT / "scripts" / "classify_changed_paths.py", self.clone / "scripts" / "classify_changed_paths.py")
        shutil.copy2(ROOT / "scripts" / "script_helpers.py", self.clone / "scripts" / "script_helpers.py")
        gate = self.commit(self.clone, "scripts/placeholder.txt", "x\n", "chore: gate")
        log_only = self.commit(self.clone, "logs/run.json", "{}\n", "docs: log")
        approved = self.commit(self.clone, "docs/guide.md", "guide\n", "docs: guide")
        verdict = self.base / "verdict.txt"
        verdict.write_text("VERDICT: APPROVE\n", encoding="utf-8")
        subprocess.run(
            [sys.executable, str(self.clone / "scripts" / "review_approval.py"), "approve", approved, "--verdict-file", str(verdict), "--reviewer", "fixture"],
            cwd=self.clone,
            capture_output=True,
            check=True,
        )

        report = self.state("--limit", "2")
        states = {commit["sha"]: commit["approval"] for commit in report["aheadCommits"]}
        self.assertEqual(states, {approved: "approved", log_only: "not-required"})
        self.assertEqual(report["missingApprovals"], [gate])

    def test_path_outside_a_checkout_fails(self):
        outside = self.base / "plain"
        outside.mkdir()
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--repository", str(outside)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 2)
        self.assertIn("Not a Git checkout", completed.stderr)

    def test_push_preflight_is_ready_with_an_active_gate_and_approved_commits(self):
        self.install_gate()
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "feat: gate"))
        run_git(self.clone, "config", "core.hooksPath", "setup/git-hooks")
        report = self.state("--push-preflight")
        self.assertTrue(report["fetch"]["requested"])
        self.assertEqual(
            report["pushPreflight"],
            {"ready": True, "blockers": [], "hooksPath": {"value": "setup/git-hooks", "active": True}, "leaseSession": None, "sensitiveFindings": [], "authoringFindings": []},
        )

    def test_push_preflight_is_ready_with_a_hooks_path_elsewhere_holding_the_versioned_pre_push(self):
        self.install_gate()
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "feat: gate"))
        hooks = self.base / "main-checkout-hooks"
        hooks.mkdir()
        shutil.copy2(self.clone / "setup" / "git-hooks" / "pre-push", hooks / "pre-push")
        run_git(self.clone, "config", "core.hooksPath", str(hooks))
        self.assertEqual(
            self.state("--push-preflight")["pushPreflight"],
            {"ready": True, "blockers": [], "hooksPath": {"value": str(hooks), "active": True}, "leaseSession": None, "sensitiveFindings": [], "authoringFindings": []},
        )

    def test_push_preflight_reports_a_hooks_path_elsewhere_holding_another_pre_push_as_inactive(self):
        self.install_gate()
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "feat: gate"))
        hooks = self.base / "other-hooks"
        hooks.mkdir()
        (hooks / "pre-push").write_bytes((self.clone / "setup" / "git-hooks" / "pre-push").read_bytes() + b"exit 0\n")
        run_git(self.clone, "config", "core.hooksPath", str(hooks))
        preflight = self.state("--push-preflight", code=1)["pushPreflight"]
        self.assertEqual(preflight["blockers"], [f"the pre-push gate is inactive: core.hooksPath is {hooks}, not setup/git-hooks"])
        self.assertEqual(preflight["hooksPath"], {"value": str(hooks), "active": False})

    def test_push_preflight_lists_every_blocker(self):
        other = self.other_clone()
        self.commit(other, "remote.txt", "remote\n", "feat: remote")
        run_git(other, "push", "-q", "origin", "main")
        self.install_gate()
        unapproved = self.commit(self.clone, "docs/guide.md", "guide\n", "feat: gate")
        value = "q7" + "Lm4x9Rt2"
        leaked = self.commit(self.clone, "logs/run.env", "API_" + "TOKEN=" + value + "\n", "docs: log")
        self.commit(self.clone, "logs/run.env", "clean\n", "docs: clean log")
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--repository", str(self.clone), "--push-preflight"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(completed.returncode, 1, completed.stderr)
        self.assertNotIn(value, completed.stdout)
        preflight = json.loads(completed.stdout)["pushPreflight"]
        self.assertFalse(preflight["ready"])
        self.assertEqual(
            preflight["blockers"],
            [
                "1 commit(s) behind origin/main; integrate them first",
                "the pre-push gate is inactive: core.hooksPath is unset, not setup/git-hooks",
                f"1 commit(s) lack an independent review approval: {unapproved[:12]}",
                "the push would be refused by the ref-update check: Non-fast-forward or unverifiable update of refs/heads/main"
                " is never authorized; fetch the remote and retry a normal push.",
                "1 added line(s) match a credential or secret rule",
            ],
        )
        self.assertEqual(preflight["hooksPath"], {"value": None, "active": False})
        self.assertEqual(preflight["sensitiveFindings"], [{"commit": leaked, "path": "logs/run.env", "line": 1, "rule": "secret-assignment"}])

    def test_push_preflight_scans_replaced_commits_as_pushed(self):
        self.install_gate()
        before = self.commit(self.clone, "docs/guide.md", "guide\n", "feat: gate")
        leaked = self.commit(self.clone, "logs/run.env", "API_" + "TOKEN=" + "q7" + "Lm4x9Rt2" + "\n", "docs: log")
        head = self.commit(self.clone, "logs/run.env", "clean\n", "docs: clean log")
        for name, target, parent in (("content", leaked, before), ("parents", head, f"{before}~1")):
            clean = run_git(self.clone, "commit-tree", f"{before}^{{tree}}", "-p", parent, "-m", "docs: log").strip()
            run_git(self.clone, "replace", target, clean)
            with self.subTest(name):
                findings = self.state("--push-preflight", code=1)["pushPreflight"]["sensitiveFindings"]
                self.assertEqual([finding["commit"] for finding in findings], [leaked])
            run_git(self.clone, "replace", "-d", target)

    def test_push_preflight_without_a_scanner_or_anything_to_push(self):
        report = self.state("--push-preflight", code=1)
        self.assertEqual(
            report["pushPreflight"],
            {"ready": False, "blockers": ["nothing to push: HEAD adds no commit to origin/main"], "hooksPath": None, "leaseSession": None, "sensitiveFindings": None, "authoringFindings": None},
        )
        self.install_gate(scanner=False)
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "feat: gate"))
        run_git(self.clone, "config", "core.hooksPath", "hooks-elsewhere")
        preflight = self.state("--push-preflight", code=1)["pushPreflight"]
        self.assertEqual(
            preflight["blockers"],
            [
                "the pre-push gate is inactive: core.hooksPath is hooks-elsewhere, not setup/git-hooks",
                "the lines to push cannot be scanned: scan_sensitive_content.py is missing next to the gate, so the pushed lines cannot be scanned.",
            ],
        )
        self.assertIsNone(preflight["sensitiveFindings"])
        self.assertIsNone(preflight["authoringFindings"])

    def test_push_preflight_blocks_an_added_line_that_breaks_an_authoring_rule(self):
        self.install_gate()
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "feat: gate"))
        run_git(self.clone, "push", "-q", "origin", "main")
        run_git(self.clone, "config", "core.hooksPath", "setup/git-hooks")
        source = "def test_sample():\n    " + '"' * 3 + "Sample." + '"' * 3 + "\n    assert True\n"
        self.approve(self.commit(self.clone, "tests/test_sample.py", source, "test: sample"))
        preflight = self.state("--push-preflight", code=1)["pushPreflight"]
        self.assertEqual(preflight["blockers"], ["1 added line(s) break an authoring rule"])
        self.assertEqual(preflight["authoringFindings"], [{"path": "tests/test_sample.py", "line": 2, "rule": "test-docstring"}])
        self.assertEqual(preflight["sensitiveFindings"], [])
        self.approve(self.commit(self.clone, "tests/test_sample.py", "def test_sample():\n    assert True\n", "test: plain sample"))
        self.assertEqual(self.state("--push-preflight")["pushPreflight"]["authoringFindings"], [])

    def test_push_preflight_blocks_when_the_authoring_checker_fails(self):
        self.install_gate()
        checker = self.clone / "scripts" / "check_authoring_rules.py"
        checker.write_text("import sys\n\nprint('checker broke', file=sys.stderr)\nraise SystemExit(2)\n", encoding="utf-8")
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "feat: gate"))
        run_git(self.clone, "config", "core.hooksPath", "setup/git-hooks")
        preflight = self.state("--push-preflight", code=1)["pushPreflight"]
        self.assertEqual(
            preflight["blockers"],
            ["the lines to push cannot be checked against the authoring rules: check_authoring_rules.py failed: checker broke"],
        )
        self.assertIsNone(preflight["authoringFindings"])

    def test_push_preflight_skips_the_authoring_checker_with_nothing_to_push(self):
        self.install_gate()
        checker = self.clone / "scripts" / "check_authoring_rules.py"
        checker.write_text("import sys\n\nprint('checker broke', file=sys.stderr)\nraise SystemExit(2)\n", encoding="utf-8")
        run_git(self.clone, "config", "core.hooksPath", "setup/git-hooks")
        preflight = self.state("--push-preflight", code=1)["pushPreflight"]
        self.assertEqual(preflight["blockers"], ["nothing to push: HEAD adds no commit to origin/main"])
        self.assertIsNone(preflight["authoringFindings"])

    def test_a_failing_gate_exits_2_instead_of_blocking(self):
        self.install_gate()
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "feat: gate"))
        gate = self.clone / "scripts" / "review_approval.py"
        failing = gate.read_text(encoding="utf-8") + "\n\ndef sensitive_findings(commits):\n    raise ValueError('scanner crashed')\n"
        for label, content, message in (
            ("scan", failing, "the repository's gate failed: ValueError: scanner crashed"),
            ("load", "raise ImportError('no gate')\n", "cannot be loaded: ImportError: no gate"),
        ):
            with self.subTest(label):
                gate.write_text(content, encoding="utf-8")
                completed = subprocess.run(
                    [sys.executable, str(SCRIPT), "--repository", str(self.clone), "--push-preflight"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                )
                self.assertEqual((completed.returncode, completed.stdout), (2, ""))
                self.assertIn(message, completed.stderr)
                self.assertNotIn("Traceback", completed.stderr)

    def test_a_gate_that_cannot_load_exits_2_without_a_comparison_reference(self):
        solo = self.base / "solo"
        run_git(self.base, "init", "-q", str(solo))
        configure(solo)
        (solo / "scripts").mkdir()
        (solo / "scripts" / "review_approval.py").write_text("raise ImportError('no gate')\n", encoding="utf-8")
        run_git(solo, "add", "-A")
        run_git(solo, "commit", "-q", "-m", "chore: broken gate")
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--repository", str(solo), "--push-preflight"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual((completed.returncode, completed.stdout), (2, ""))
        self.assertIn("cannot be loaded: ImportError: no gate", completed.stderr)
        self.assertNotIn("Traceback", completed.stderr)

    def test_push_preflight_without_a_comparison_reference(self):
        worktree = self.base / "worktree"
        run_git(self.clone, "worktree", "add", "-q", "--detach", str(worktree), "origin/main")
        preflight = self.state("--push-preflight", repository=worktree, code=1)["pushPreflight"]
        self.assertEqual(preflight["blockers"], ["no comparison reference; pass --base"])

    def test_push_preflight_blocks_an_unsigned_main_push_of_agent_context(self):
        self.agent_context_main_push()
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "docs: guide"))
        preflight = self.state("--push-preflight", "--base", "origin/main", "--push-to", "main", code=1)["pushPreflight"]
        self.assertFalse(preflight["ready"])
        self.assertEqual(preflight["blockers"], [self.NO_SIGNERS])
        self.assertEqual(self.state("--push-preflight", code=1)["pushPreflight"]["blockers"], [self.NO_SIGNERS])

    def test_push_preflight_blocks_an_unsigned_main_push_from_a_detached_worktree(self):
        self.install_gate()
        self.approve(self.commit(self.clone, "docs/gate.md", "gate\n", "chore: gate"))
        run_git(self.clone, "push", "-q", "origin", "main")
        self.agent_context_main_push()
        worktree = self.base / "worktree"
        run_git(self.clone, "worktree", "add", "-q", "--detach", str(worktree), "origin/main")
        self.approve(self.commit(worktree, "docs/guide.md", "guide\n", "docs: guide"))
        preflight = self.state("--push-preflight", "--base", "origin/main", "--push-to", "main", repository=worktree, code=1)["pushPreflight"]
        self.assertEqual(preflight["blockers"], [self.NO_SIGNERS])
        self.assertTrue(self.state("--push-preflight", "--base", "origin/main", repository=worktree)["pushPreflight"]["ready"])


class GateAnswersTests(unittest.TestCase):
    def test_a_run_shares_the_gate_answers_and_drops_them_at_its_end(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import git_state

        given = []

        @contextlib.contextmanager
        def kept_answers(answers):
            given.append(answers)
            yield

        gate = mock.Mock(spec=["kept_answers"], kept_answers=kept_answers)
        with tempfile.TemporaryDirectory() as directory:
            def run(argv):
                for _ in range(2):
                    with git_state.inside(Path(directory), gate):
                        pass
                return 0

            with mock.patch.object(git_state, "run", side_effect=run):
                git_state.main([])
                git_state.main([])
            with git_state.inside(Path(directory), mock.Mock(spec=[])):
                self.assertEqual(Path.cwd().resolve(), Path(directory).resolve())
        self.assertIs(given[0], given[1])
        self.assertIs(given[2], given[3])
        self.assertIsNot(given[0], given[2])
        self.assertIsNone(git_state._GATE_ANSWERS)


class GitStateTimeoutTests(unittest.TestCase):
    def test_authoring_findings_propagate_a_git_timeout(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import git_state

        expired = subprocess.TimeoutExpired(["git"], 120)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checker = root / "scripts" / git_state.AUTHORING_CHECKER
            checker.parent.mkdir()
            checker.touch()
            with mock.patch.object(git_state, "git", return_value=subprocess.CompletedProcess(["git"], 0, "base", "")):
                with mock.patch.object(git_state, "run_bounded", side_effect=expired):
                    with self.assertRaises(git_state.StateError):
                        git_state.authoring_findings(root, "main")


class GitStateGitHubTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import git_state

        self.module = git_state
        self.temporary = tempfile.TemporaryDirectory()
        self.clone = Path(self.temporary.name) / "clone"
        run_git(Path(self.temporary.name), "init", "-q", str(self.clone))
        run_git(self.clone, "checkout", "-q", "-b", "feature/state")
        configure(self.clone)
        (self.clone / "README.md").write_text("fixture\n", encoding="utf-8")
        run_git(self.clone, "add", "-A")
        run_git(self.clone, "commit", "-q", "-m", "chore: fixture")
        self.head = run_git(self.clone, "rev-parse", "HEAD").strip()
        self.calls = []
        self.original = git_state.run_gh

    def tearDown(self):
        self.module.run_gh = self.original
        sys.path.remove(str(ROOT / "scripts"))
        self.temporary.cleanup()

    def report(self, responses):
        def fake(root, *arguments):
            self.calls.append(arguments[:2])
            response = responses[arguments[:2]]
            if isinstance(response, Exception):
                raise response
            return response

        self.module.run_gh = fake
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = self.module.main(["--repository", str(self.clone), "--github"])
        return code, json.loads(output.getvalue())["github"]

    def test_pull_request_checks_and_runs_are_summarized(self):
        rollup = [
            {"__typename": "CheckRun", "name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"__typename": "CheckRun", "name": "unit-tests", "status": "COMPLETED", "conclusion": "FAILURE"},
            {"__typename": "CheckRun", "name": "build", "status": "IN_PROGRESS", "conclusion": ""},
            {"__typename": "StatusContext", "context": "deploy", "state": "PENDING"},
            {"__typename": "CheckRun", "name": "docs", "status": "COMPLETED", "conclusion": "SKIPPED"},
        ]
        code, github = self.report(
            {
                ("pr", "view"): {
                    "number": 12,
                    "url": "https://github.com/example/app/pull/12",
                    "state": "OPEN",
                    "isDraft": False,
                    "reviewDecision": "",
                    "mergeable": "MERGEABLE",
                    "mergeStateStatus": "BLOCKED",
                    "headRefName": "feature/state",
                    "headRefOid": self.head,
                    "baseRefName": "main",
                    "statusCheckRollup": rollup,
                },
                ("pr", "list"): [{"number": 12, "headRefName": "feature/state", "isDraft": False, "title": "ignored"}],
                ("run", "list"): [{"name": "checks", "status": "completed", "conclusion": "failure", "databaseId": 7}],
            }
        )
        self.assertEqual(code, 0)
        self.assertEqual(github["errors"], [])
        pull_request = github["pullRequest"]
        self.assertEqual(pull_request["checks"], {"passed": 1, "failed": 1, "pending": 2, "skipped": 1})
        self.assertEqual(pull_request["failingChecks"], ["unit-tests"])
        self.assertTrue(pull_request["headIsLocalHead"])
        self.assertIsNone(pull_request["reviewDecision"])
        self.assertEqual(github["openPullRequests"], [{"number": 12, "headRefName": "feature/state", "isDraft": False}])
        self.assertEqual(github["runs"], [{"name": "checks", "status": "completed", "conclusion": "failure", "id": 7}])

    def test_github_cli_failures_are_reported_in_the_json(self):
        failure = self.module.StateError("HTTP 401: Bad credentials")
        code, github = self.report({("pr", "view"): failure, ("pr", "list"): failure, ("run", "list"): []})
        self.assertEqual(code, 0)
        self.assertEqual((github["pullRequest"], github["openPullRequests"], github["runs"]), (None, None, []))
        self.assertEqual(github["errors"], ["pull request: HTTP 401: Bad credentials", "open pull requests: HTTP 401: Bad credentials"])
        missing = self.module.StateError('no pull requests found for branch "main"')
        code, github = self.report({("pr", "view"): missing, ("pr", "list"): [], ("run", "list"): []})
        self.assertEqual((code, github["pullRequest"], github["openPullRequests"], github["errors"]), (0, None, [], []))
        run_git(self.clone, "checkout", "-q", "--detach")
        self.calls.clear()
        code, github = self.report({("pr", "list"): [], ("run", "list"): []})
        self.assertEqual(github["errors"], ["no branch is checked out, so no pull request is looked up"])
        self.assertNotIn(("pr", "view"), self.calls)


class PushSessionVariableTests(unittest.TestCase):
    def test_the_preflight_and_the_lease_check_read_the_same_variable(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import git_state
        import session_lease

        self.assertEqual(git_state.LEASE_SESSION_VARIABLE, session_lease.PUSH_SESSION_VARIABLE)

if __name__ == "__main__":
    unittest.main()
