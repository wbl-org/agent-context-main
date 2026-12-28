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


class GitStateTests(unittest.TestCase):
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

    SIGNED_MAIN = "the push to main would be refused by the signed-main check: "
    NO_SIGNERS = SIGNED_MAIN + "Main pushes require one local agentcontext.allowedSignersFile setting."

    def agent_context_main_push(self) -> None:
        self.install_gate()
        run_git(self.clone, "config", "core.hooksPath", "setup/git-hooks")
        run_git(self.clone, "remote", "set-url", "--push", "origin", "https://github.com/wbl-org/agent-context.git")
        gate = self.clone / "scripts" / "review_approval.py"
        run = '{"head_sha": commit, "event": "workflow_dispatch", "conclusion": "success", "display_title": "Test Agent Context, base none"}'
        gate.write_text(gate.read_text(encoding="utf-8") + f"\n\ndef linux_test_runs(commit):\n    return [{run}]\n", encoding="utf-8")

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

    def test_push_preflight_leaves_a_task_branch_compared_with_the_remote_head_unchanged(self):
        self.agent_context_main_push()
        run_git(self.clone, "remote", "set-head", "origin", "main")
        run_git(self.clone, "checkout", "-q", "-b", "task")
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "docs: guide"))
        report = self.state("--push-preflight")
        self.assertEqual((report["branch"], report["upstream"], report["comparedWith"]), ("task", None, "origin/main"))
        self.assertEqual(report["pushPreflight"]["blockers"], [])
        self.assertTrue(self.state("--push-preflight", "--base", "origin/main")["pushPreflight"]["ready"])
        for destination in ("main", "refs/heads/main"):
            blocked = self.state("--push-preflight", "--base", "origin/main", "--push-to", destination, code=1)
            self.assertEqual(blocked["pushPreflight"]["blockers"], [self.NO_SIGNERS])
        self.assertTrue(self.state("--push-preflight", "--push-to", "task")["pushPreflight"]["ready"])

    def test_push_preflight_leaves_a_main_push_of_another_repository_unchanged(self):
        self.agent_context_main_push()
        run_git(self.clone, "remote", "set-url", "--push", "origin", "https://github.com/wbl-org/agent-context-logs.git")
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "docs: guide"))
        self.assertTrue(self.state("--push-preflight", "--base", "origin/main", "--push-to", "main")["pushPreflight"]["ready"])

    def test_push_preflight_blocks_a_commit_message_the_gate_refuses(self):
        self.agent_context_main_push()
        run_git(self.clone, "checkout", "-q", "-b", "task")
        head = self.commit(self.clone, "scripts/x.py", "print(1)\n", "wip")
        self.approve(head)
        for arguments in ((), ("--push-to", "task"), ("--push-to", "refs/heads/other")):
            with self.subTest(arguments=arguments):
                blockers = self.state("--push-preflight", "--base", "origin/main", *arguments, code=1)["pushPreflight"]["blockers"]
                self.assertEqual(len(blockers), 1, blockers)
                self.assertTrue(blockers[0].startswith("the push would be refused by the commit-messages check: "), blockers)
                self.assertIn(head[:12], blockers[0])
        run_git(self.clone, "checkout", "-q", "--detach")
        detached = self.state("--push-preflight", "--base", "origin/main", code=1)["pushPreflight"]["blockers"]
        self.assertEqual(len(detached), 1, detached)
        self.assertIn(head[:12], detached[0])
        run_git(self.clone, "checkout", "-q", "task")
        run_git(self.clone, "commit", "-q", "--amend", "-m", "feat: add x")
        self.approve(run_git(self.clone, "rev-parse", "HEAD"))
        self.assertTrue(self.state("--push-preflight", "--base", "origin/main", "--push-to", "task")["pushPreflight"]["ready"])

    def test_push_preflight_checks_commit_messages_for_every_push_url_and_only_with_the_check(self):
        self.agent_context_main_push()
        run_git(self.clone, "checkout", "-q", "-b", "task")
        head = self.commit(self.clone, "scripts/x.py", "print(1)\n", "wip")
        self.approve(head)
        other, agent_context = "https://example.com/other.git", "https://github.com/wbl-org/agent-context.git"
        for first, second in ((other, agent_context), (agent_context, other)):
            with self.subTest(first=first):
                run_git(self.clone, "config", "--replace-all", "remote.origin.pushurl", first)
                run_git(self.clone, "config", "--add", "remote.origin.pushurl", second)
                blockers = self.state("--push-preflight", "--base", "origin/main", code=1)["pushPreflight"]["blockers"]
                self.assertEqual(len(blockers), 1, blockers)
                self.assertIn(head[:12], blockers[0])
        gate = self.clone / "scripts" / "review_approval.py"
        gate.write_text(gate.read_text(encoding="utf-8") + "\n\ndel check_commit_messages\n", encoding="utf-8")
        self.assertTrue(self.state("--push-preflight", "--base", "origin/main")["pushPreflight"]["ready"])

    def test_push_preflight_blocks_a_non_fast_forward_update_of_the_destination(self):
        self.agent_context_main_push()
        other = self.other_clone()
        run_git(other, "checkout", "-q", "-b", "task")
        self.commit(other, "docs/other.md", "other\n", "docs: other")
        run_git(other, "push", "-q", "origin", "task")
        run_git(self.clone, "fetch", "-q", "origin")
        run_git(self.clone, "checkout", "-q", "-b", "task", "origin/main")
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "docs: guide"))
        for arguments in ((), ("--push-to", "task")):
            with self.subTest(arguments=arguments):
                blockers = self.state("--push-preflight", "--base", "origin/main", *arguments, code=1)["pushPreflight"]["blockers"]
                self.assertEqual(len(blockers), 1, blockers)
                self.assertTrue(blockers[0].startswith("the push would be refused by the ref-update check: Non-fast-forward"), blockers)
        self.assertTrue(self.state("--push-preflight", "--base", "origin/main", "--push-to", "fresh")["pushPreflight"]["ready"])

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

    def test_push_preflight_reads_the_destination_the_remote_deleted_as_new_after_a_fetch(self):
        self.push_to_a_destination_the_remote_deleted()
        self.assertTrue(self.state("--fetch", "--push-preflight", "--base", "origin/main")["pushPreflight"]["ready"])
        run_git(self.clone, "rev-parse", "--verify", "refs/remotes/origin/task")

    def test_push_preflight_falls_back_to_the_remote_tracking_ref_when_the_remote_cannot_be_listed(self):
        self.push_to_a_destination_the_remote_deleted()
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import git_state

        real_network_git = git_state.run_network_git

        def failing_listing(root, *arguments, **options):
            if arguments[0] == "ls-remote":
                return 128, "", "fatal: unreadable"
            return real_network_git(root, *arguments, **options)

        output = io.StringIO()
        with mock.patch.object(git_state, "run_network_git", side_effect=failing_listing), contextlib.redirect_stdout(output):
            code = git_state.main(["--repository", str(self.clone), "--fetch", "--push-preflight", "--base", "origin/main"])
        blockers = json.loads(output.getvalue())["pushPreflight"]["blockers"]
        self.assertEqual(code, 1)
        self.assertEqual(len(blockers), 1, blockers)
        self.assertTrue(blockers[0].startswith("the push would be refused by the ref-update check: Non-fast-forward"), blockers)

    def test_push_preflight_blocks_a_lease_another_session_holds_and_names_the_session_checked(self):
        self.agent_context_main_push()
        run_git(self.clone, "checkout", "-q", "-b", "task")
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "docs: guide"))
        lease = [sys.executable, str(ROOT / "scripts" / "session_lease.py")]
        name = ("--kind", "branch", "--name", "wbl-org/agent-context:task", "--session", "other-session")
        subprocess.run([*lease, "acquire", *name, "--pid", str(os.getpid())], check=True, capture_output=True)
        for session in (None, "mine"):
            with self.subTest(session=session), mock.patch.dict(os.environ, {} if session is None else {"AGENT_CONTEXT_SESSION_ID": session}):
                preflight = self.state("--push-preflight", "--base", "origin/main", code=1)["pushPreflight"]
                self.assertEqual(preflight["leaseSession"], session)
                self.assertEqual(len(preflight["blockers"]), 1, preflight["blockers"])
                self.assertTrue(preflight["blockers"][0].startswith(f"the push would be refused by the push-lease check (session {session or 'unset'}): "), preflight["blockers"])
                self.assertIn("held by session other-session", preflight["blockers"][0])
        subprocess.run([*lease, "release", *name], check=True, capture_output=True)
        with mock.patch.dict(os.environ, {"AGENT_CONTEXT_SESSION_ID": "mine"}):
            preflight = self.state("--push-preflight", "--base", "origin/main")["pushPreflight"]
        self.assertEqual((preflight["ready"], preflight["leaseSession"]), (True, "mine"))

    def test_push_preflight_accepts_a_lease_its_own_session_holds(self):
        self.agent_context_main_push()
        run_git(self.clone, "checkout", "-q", "-b", "task")
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "docs: guide"))
        lease = [sys.executable, str(ROOT / "scripts" / "session_lease.py")]
        name = ("--kind", "branch", "--name", "wbl-org/agent-context:task", "--session", "mine")
        subprocess.run([*lease, "acquire", *name], check=True, capture_output=True)
        self.addCleanup(subprocess.run, [*lease, "release", *name], check=True, capture_output=True)
        with mock.patch.dict(os.environ, {"AGENT_CONTEXT_SESSION_ID": "mine"}):
            preflight = self.state("--push-preflight", "--base", "origin/main")["pushPreflight"]
        self.assertEqual((preflight["ready"], preflight["blockers"], preflight["leaseSession"]), (True, [], "mine"))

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

    def test_push_preflight_blocks_main_code_that_no_passing_linux_run_covers(self):
        head = self.code_main_push("def linux_test_runs(commit):\n    return []\n")
        blockers = self.main_push_blockers()
        self.assertEqual(blockers[0], self.NO_SIGNERS)
        self.assertEqual(len(blockers), 2)
        self.assertTrue(blockers[1].startswith(self.LINUX_RUN + f"Main head {head[:12]} adds code that no passing Linux test run covers."))

    def test_push_preflight_accepts_main_code_covered_by_a_passing_linux_run(self):
        run = '{"head_sha": commit, "event": "workflow_dispatch", "conclusion": "success", "display_title": "Test Agent Context, base none"}'
        self.code_main_push(f"def linux_test_runs(commit):\n    return [{run}]\n")
        self.assertEqual(self.main_push_blockers(), [self.NO_SIGNERS])

    def test_push_preflight_blocks_main_code_when_the_linux_runs_cannot_be_read(self):
        self.code_main_push("def linux_test_runs(commit):\n    raise GateError('Cannot read the Linux test runs of the head: gh is missing')\n")
        self.assertEqual(self.main_push_blockers()[1], self.LINUX_RUN + "Cannot read the Linux test runs of the head: gh is missing")

    def test_push_preflight_replays_a_main_push_check_the_gate_adds(self):
        self.code_main_push(
            "def check_extra(url, lines):\n    raise GateError('extra refusal')\n\n\n"
            "MAIN_PUSH_CHECKS = MAIN_PUSH_CHECKS + ((\"extra check\", \"check_extra\"),)\n"
            "def linux_test_runs(commit):\n    return []\n"
        )
        self.assertEqual(self.main_push_blockers()[2], "the push to main would be refused by the extra check: extra refusal")

    def test_push_preflight_asks_an_older_gate_only_for_its_signed_main_check(self):
        self.code_main_push("main_push_checks = None\n")
        self.assertEqual(self.main_push_blockers(), [self.NO_SIGNERS])

    def test_a_failing_signed_main_check_exits_2_instead_of_blocking(self):
        self.agent_context_main_push()
        self.approve(self.commit(self.clone, "docs/guide.md", "guide\n", "docs: guide"))
        gate = self.clone / "scripts" / "review_approval.py"
        gate.write_text(gate.read_text(encoding="utf-8") + "\n\ndef check_main_head_signature(url, lines):\n    raise OSError('signers unreadable')\n", encoding="utf-8")
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--repository", str(self.clone), "--push-preflight", "--push-to", "main"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual((completed.returncode, completed.stdout), (2, ""))
        self.assertIn("the repository's gate failed: OSError: signers unreadable", completed.stderr)

    def test_a_broken_main_push_check_registry_exits_2_instead_of_a_traceback(self):
        self.code_main_push("MAIN_PUSH_CHECKS = MAIN_PUSH_CHECKS + ((\"missing check\", \"check_missing\"),)\n")
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--repository", str(self.clone), "--push-preflight", "--push-to", "main"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual((completed.returncode, completed.stdout), (2, ""))
        self.assertIn("the repository's gate failed: KeyError", completed.stderr)

    def test_push_to_takes_a_branch_name_with_the_preflight(self):
        for arguments in (("--push-to", "main"), ("--push-preflight", "--push-to", "origin/main"), ("--push-preflight", "--push-to", "HEAD:main"), ("--push-preflight", "--push-to", "HEAD"), ("--push-preflight", "--push-to", "heads/main")):
            with self.subTest(arguments):
                completed = subprocess.run(
                    [sys.executable, str(SCRIPT), "--repository", str(self.clone), *arguments],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                )
                self.assertEqual((completed.returncode, completed.stdout), (2, ""))
                self.assertIn("--push-to", completed.stderr)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen is required to sign the fixture commits")
    def test_push_preflight_accepts_only_a_main_head_signed_by_an_allowed_ssh_key(self):
        self.agent_context_main_push()
        key = self.base / "signing-key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True, capture_output=True)
        signers = self.base / "allowed-signers"
        signers.write_text("fixture@example.invalid " + key.with_suffix(".pub").read_text(encoding="utf-8"), encoding="utf-8")
        run_git(self.clone, "config", "--local", "agentcontext.allowedSignersFile", str(signers))
        (self.clone / "docs").mkdir()
        (self.clone / "docs" / "guide.md").write_text("guide\n", encoding="utf-8")
        run_git(self.clone, "add", "-A")
        run_git(self.clone, "-c", "gpg.format=ssh", "-c", f"user.signingkey={key}", "commit", "-q", "-S", "-m", "docs: signed guide")
        self.approve(run_git(self.clone, "rev-parse", "HEAD").strip())
        self.assertEqual(
            self.state("--push-preflight", "--base", "origin/main", "--push-to", "main")["pushPreflight"]["blockers"],
            [],
        )
        unsigned = self.commit(self.clone, "docs/guide.md", "unsigned guide\n", "docs: unsigned guide")
        self.approve(unsigned)
        self.assertEqual(
            self.state("--push-preflight", "--base", "origin/main", "--push-to", "main", code=1)["pushPreflight"]["blockers"],
            [f"{self.SIGNED_MAIN}Main head {unsigned[:12]} has no verifiable SSH signature."],
        )

    def test_expected_identity_uses_effective_author_and_committer(self):
        run_git(self.clone, "config", "user.name", "claude[bot]")
        with mock.patch.dict("os.environ", {
            "GIT_AUTHOR_NAME": "WBLD4A", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "WBLD4A", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        }):
            self.commit(self.clone, "identity.txt", "fixture\n", "fix: cloud identity")
            identity = self.state("--expected-identity", "WBLD4A")["identity"]
            self.assertEqual(identity["configured"], "claude[bot]")
            self.assertEqual((identity["effectiveAuthor"], identity["effectiveCommitter"]), ("WBLD4A", "WBLD4A"))
            self.assertEqual((identity["commitsChecked"], identity["mismatchedCommits"], identity["matches"]), (1, [], True))
            self.assertTrue(self.state("--push-preflight", "--expected-identity", "WBLD4A")["pushPreflight"]["ready"])
            for variable, role in (("GIT_AUTHOR_NAME", "author"), ("GIT_COMMITTER_NAME", "committer")):
                with self.subTest(role=role), mock.patch.dict("os.environ", {variable: "claude[bot]"}):
                    report = self.state("--push-preflight", "--expected-identity", "WBLD4A", code=1)
                    self.assertFalse(report["identity"]["matches"])
                    self.assertEqual(report["pushPreflight"]["blockers"], [
                        f"the Git identity is not WBLD4A: effective {role} is claude[bot]",
                    ])

    def test_identity_records_keep_unusual_names_whole_and_an_unreadable_range_fails_closed(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import git_state

        sha = "a" * 40
        names = ("Tab\tName \x1fSep", "Line Break")
        self.assertEqual(git_state.identity_records(f"{sha}\0{names[0]}\0{names[1]}\0\n"), [(sha, *names)])
        self.assertEqual(git_state.identity_records(""), [])
        for malformed in (f"{sha}\0A\0\n", f"{sha}\0A\0B", "abc1234\0A\0B\0\n"):
            with self.subTest(malformed=malformed):
                self.assertIsNone(git_state.identity_records(malformed))
        real_git = git_state.git

        def failing_log(root, *arguments, **options):
            if arguments[:1] == ("log",):
                return subprocess.CompletedProcess([], 128, "", "fatal: bad object")
            return real_git(root, *arguments, **options)

        head = run_git(self.clone, "rev-parse", "HEAD").strip()
        with mock.patch.object(git_state, "git", side_effect=failing_log):
            identity = git_state.identity_state(self.clone, head, "HEAD~0", "WBLD4A")
        self.assertEqual((identity["commitsChecked"], identity["mismatchedCommits"], identity["matches"]), (None, [], False))
        self.assertIn("fatal: bad object", identity["error"])
        self.assertIn("fatal: bad object", git_state.identity_problem(identity))

    def test_expected_identity_lists_commits_with_another_name(self):
        self.assertEqual(
            self.state("--expected-identity", "WBLD4A")["identity"],
            {"expected": "WBLD4A", "configured": "WBLD4A", "effectiveAuthor": "WBLD4A",
             "effectiveCommitter": "WBLD4A", "commitsChecked": 0, "mismatchedCommits": [], "matches": True},
        )
        self.install_gate()
        (self.clone / "docs").mkdir()
        (self.clone / "docs" / "guide.md").write_text("guide\n", encoding="utf-8")
        run_git(self.clone, "add", "-A")
        run_git(self.clone, "-c", "user.name=Someone Else", "commit", "-q", "-m", "feat: other author")
        other = run_git(self.clone, "rev-parse", "HEAD").strip()
        self.approve(other)
        run_git(self.clone, "config", "core.hooksPath", "setup/git-hooks")
        report = self.state("--expected-identity", "WBLD4A", code=1)
        self.assertEqual(report["identity"]["mismatchedCommits"], [{"sha": other, "author": "Someone Else", "committer": "Someone Else"}])
        self.assertEqual((report["identity"]["commitsChecked"], report["identity"]["matches"]), (1, False))
        self.assertNotIn("pushPreflight", report)
        preflight = self.state("--push-preflight", "--expected-identity", "WBLD4A", code=1)["pushPreflight"]
        self.assertEqual(preflight["blockers"], ["the Git identity is not WBLD4A: 1 commit(s) carry another author or committer"])
        self.assertTrue(self.state("--push-preflight")["pushPreflight"]["ready"])
        run_git(self.clone, "reset", "-q", "--hard", "HEAD~1")
        (self.clone / "docs").mkdir(exist_ok=True)
        (self.clone / "docs" / "bot.md").write_text("bot\n", encoding="utf-8")
        run_git(self.clone, "add", "-A")
        bot = "github-actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>"
        run_git(self.clone, "-c", "user.name=GitHub", "-c", "user.email=noreply@github.com", "commit", "-q", "-m", "chore: bot", f"--author={bot}")
        official = self.state("--expected-identity", "WBLD4A")["identity"]
        self.assertEqual((official["commitsChecked"], official["mismatchedCommits"], official["matches"]), (1, [], True))
        run_git(self.clone, "config", "user.name", "Local Name")
        identity = self.state("--expected-identity", "Someone Else", code=1)["identity"]
        self.assertEqual((identity["configured"], identity["mismatchedCommits"]), ("Local Name", []))
        worktree = self.base / "worktree"
        run_git(self.clone, "worktree", "add", "-q", "--detach", str(worktree), "HEAD")
        unchecked = self.state("--expected-identity", "Local Name", repository=worktree)
        self.assertIsNone(unchecked["comparedWith"])
        self.assertEqual((unchecked["identity"]["commitsChecked"], unchecked["identity"]["matches"]), (None, True))

    def test_agent_context_accepts_alternate_maintainer_only_in_commit_history(self):
        self.enterContext(isolated_git_config())
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import git_state
        records = self.base / "historical-commit-identities.json"
        records.write_text(json.dumps({"WBLD4A": ["Alternate Maintainer"]}), encoding="utf-8")
        self.enterContext(mock.patch.object(git_state, "HISTORICAL_IDENTITIES", records))

        def fixture_identity(*options, code=0, overrides=None):
            output = io.StringIO()
            arguments = ["--repository", str(self.clone), "--expected-identity", "WBLD4A", *options]
            with isolated_identity_cli(git_state, overrides), contextlib.redirect_stdout(output):
                self.assertEqual(git_state.main(arguments), code)
            return json.loads(output.getvalue())["identity"]

        alternate = "Alternate Maintainer <fixture@example.invalid>"
        (self.clone / "alternate-author.txt").write_text("author\n", encoding="utf-8")
        run_git(self.clone, "add", "-A")
        run_git(self.clone, "commit", "-q", "-m", "fix: alternate author", f"--author={alternate}")
        author = run_git(self.clone, "rev-parse", "HEAD").strip()
        (self.clone / "alternate-committer.txt").write_text("committer\n", encoding="utf-8")
        run_git(self.clone, "add", "-A")
        run_git(self.clone, "-c", "user.name=Alternate Maintainer", "commit", "-q", "-m", "fix: alternate committer", "--author=WBLD4A <fixture@example.invalid>")
        committer = run_git(self.clone, "rev-parse", "HEAD").strip()
        for url in ("https://github.com/wbl-org/agent-context.git", "https://github.com/WBLD4A/agent-context.git"):
            with self.subTest(url=url):
                run_git(self.clone, "remote", "set-url", "origin", url)
                identity = fixture_identity()
                self.assertEqual((identity["commitsChecked"], identity["mismatchedCommits"], identity["matches"]), (2, [], True))
        for setting, value in (("vcs", "fixture"), ("receivepack", "fixture-receive-pack")):
            with self.subTest(setting=setting):
                key = f"remote.origin.{setting}"
                run_git(self.clone, "config", key, value)
                identity = fixture_identity(code=1)
                self.assertEqual({commit["sha"] for commit in identity["mismatchedCommits"]}, {author, committer})
                run_git(self.clone, "config", "--unset", key)
        for environment in (
            {"GIT_CONFIG": str(self.clone / ".git" / "config")},
            {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "advice.detachedHead", "GIT_CONFIG_VALUE_0": "false"},
            {"GIT_CONFIG_PARAMETERS": "'advice.detachedHead=false'"},
            {"GIT_CONFIG_GLOBAL": os.devnull},
            {"GIT_CONFIG_SYSTEM": os.devnull},
            {"GIT_CONFIG_NOSYSTEM": "1"},
        ):
            with self.subTest(environment=environment), mock.patch.dict(os.environ, environment):
                identity = fixture_identity(code=1, overrides=environment)
                self.assertEqual({commit["sha"] for commit in identity["mismatchedCommits"]}, {author, committer})
        alternate_config = self.base / "alternate.gitconfig"
        run_git(self.clone, "config", "--file", str(alternate_config), "remote.origin.url", "https://github.com/WBLD4A/agent-context.git")
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(alternate_config)}):
            identity = fixture_identity(code=1)
            self.assertEqual({commit["sha"] for commit in identity["mismatchedCommits"]}, {author, committer})
        for variable in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
            with self.subTest(variable=variable), mock.patch.dict("os.environ", {variable: "Alternate Maintainer"}):
                identity = fixture_identity(code=1)
                self.assertEqual((identity["mismatchedCommits"], identity["matches"]), ([], False))
        run_git(self.clone, "remote", "set-url", "origin", "https://github.com/wbl-org/other.git")
        identity = fixture_identity(code=1)
        self.assertEqual({commit["sha"] for commit in identity["mismatchedCommits"]}, {author, committer})
        run_git(self.clone, "remote", "set-url", "origin", "https://github.com/wbl-org/agent-context.git")
        (self.clone / "other.txt").write_text("other\n", encoding="utf-8")
        run_git(self.clone, "add", "-A")
        run_git(self.clone, "-c", "user.name=Someone Else", "commit", "-q", "-m", "fix: unrelated identity")
        other = run_git(self.clone, "rev-parse", "HEAD").strip()
        identity = fixture_identity(code=1)
        self.assertEqual(identity["mismatchedCommits"], [{"sha": other, "author": "Someone Else", "committer": "Someone Else"}])
        run_git(self.clone, "reset", "-q", "--hard", "HEAD~1")
        for content in (None, "not json", json.dumps({"WBLD4A": "Alternate Maintainer"}), json.dumps({"WBLD4A": [""]}), json.dumps({"Someone Else": ["Alternate Maintainer"]})):
            with self.subTest(record=content):
                records.unlink(missing_ok=True)
                if content is not None:
                    records.write_text(content, encoding="utf-8")
                identity = fixture_identity(code=1)
                self.assertEqual({commit["sha"] for commit in identity["mismatchedCommits"]}, {author, committer})


    def test_agent_context_identity_requires_all_push_destinations(self):
        self.enterContext(isolated_git_config())
        os.environ["GIT_SSH_VARIANT"] = "ssh"
        os.environ.pop("GIT_SSH_COMMAND", None)
        os.environ.pop("GIT_SSH", None)
        ssh_version = subprocess.run(
            ["git", "-c", "alias.fixture-ssh-version=!ssh -V", "fixture-ssh-version"],
            cwd=self.clone, capture_output=True, check=False,
        )
        if ssh_version.returncode or b"OpenSSH" not in ssh_version.stderr:
            self.skipTest("OpenSSH is required in Git's environment")
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import git_state
        records = self.base / "historical-commit-identities.json"
        records.write_text(json.dumps({"WBLD4A": ["Alternate Maintainer"]}), encoding="utf-8")
        self.enterContext(mock.patch.object(git_state, "HISTORICAL_IDENTITIES", records))

        config = self.base / "ssh_config"
        config.write_text(
            "Host github-work\n  HostName github.com\n  User git\n  Port 22\n"
            "Host not-github\n  HostName github.com.example.invalid\n  User git\n  Port 22\n",
            encoding="utf-8",
        )
        run_bounded = git_state.run_bounded
        push_command = "git-receive-pack 'WBLD4A/agent-context.git'"
        uri_push_command = "git-receive-pack '/WBLD4A/agent-context.git'"

        def resolve_ssh(command, **kwargs):
            if command[3:4] == ["agent-context-ssh-config"]:
                if command[-1] == push_command and command[-2] == "git@command-dependent":
                    return subprocess.CompletedProcess(
                        command, 0, "user git\nhostname other.example.invalid\nport 22\n", "",
                    )
                if "git@github-work" in command:
                    self.assertIn(command[-1], {push_command, uri_push_command})
                if "git@command-dependent" in command or command[-1] == "command-dependent":
                    return subprocess.CompletedProcess(command, 0, "user git\nhostname github.com\nport 22\n", "")
                command = [*command[:4], "-F", str(config), *command[4:]]
            return run_bounded(command, **kwargs)

        self.commit(self.clone, "alternate.txt", "fixture\n", "fix: historical maintainer")
        run_git(self.clone, "commit", "--amend", "--no-edit", "--author=Alternate Maintainer <fixture@example.invalid>")
        canonical = "https://github.com/wbl-org/agent-context.git"
        alias = "git@github-work:WBLD4A/agent-context.git"
        foreign = "https://github.com/wbl-org/other.git"
        lookalike = "https://g\u0131thub.com/wbl-org/agent-context.git"
        unresolved = "git@not-github:wbl-org/agent-context.git"
        run_git(self.clone, "remote", "add", "publish", canonical)
        arguments = [
            "--repository", str(self.clone), "--remote", "publish", "--base", "origin/main",
            "--expected-identity", "WBLD4A",
        ]

        for urls, expected in (
            ((alias,), True),
            (("ssh://git@github-work:22/WBLD4A/agent-context.git",), True),
            (("git@command-dependent:WBLD4A/agent-context.git",), False),
            ((canonical, alias), True),
            ((canonical, foreign), False),
            ((foreign, canonical), False),
            ((lookalike,), False),
            ((canonical, lookalike), False),
            ((lookalike, canonical), False),
            ((canonical, unresolved), False),
            ((canonical, "git@unknown-host:wbl-org/agent-context.git"), False),
            ((f"{canonical}\n{canonical}",), False),
        ):
            with self.subTest(urls=urls):
                run_git(self.clone, "config", "--replace-all", "remote.publish.pushurl", urls[0])
                for url in urls[1:]:
                    run_git(self.clone, "config", "--add", "remote.publish.pushurl", url)
                output = io.StringIO()
                with (
                    isolated_identity_cli(git_state),
                    mock.patch.object(git_state, "run_bounded", side_effect=resolve_ssh),
                    contextlib.redirect_stdout(output),
                ):
                    self.assertEqual(git_state.main(arguments), 0 if expected else 1)
                identity = json.loads(output.getvalue())["identity"]
                self.assertEqual((identity["commitsChecked"], identity["matches"]), (1, expected))

        run_git(self.clone, "config", "--unset-all", "remote.publish.pushurl")
        run_git(self.clone, "remote", "set-url", "publish", foreign)
        run_git(self.clone, "config", "--add", "remote.publish.url", "fixture-prefix:agent-context.git")
        run_git(self.clone, "config", "url.https://github.com/wbl-org/.pushInsteadOf", "fixture-prefix:")
        output = io.StringIO()
        with isolated_identity_cli(git_state), contextlib.redirect_stdout(output):
            self.assertEqual(git_state.main(arguments), 0)
        self.assertTrue(json.loads(output.getvalue())["identity"]["matches"])

        run_git(self.clone, "remote", "remove", "publish")
        with (
            isolated_identity_cli(git_state),
            mock.patch.object(git_state, "git", wraps=git_state.git) as git_calls,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(git_state.main(arguments), 1)
        git_calls.assert_any_call(mock.ANY, "config", "--local", "--no-includes", "--null", "--get-regexp", mock.ANY, check=False)
        self.assertFalse(any(call.args[1:3] == ("remote", "get-url") for call in git_calls.call_args_list))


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
                self.assertEqual(Path.cwd(), Path(directory).resolve())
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
