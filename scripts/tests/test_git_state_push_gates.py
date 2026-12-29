from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from scripts.tests.support import load_module


git_state_tests = load_module("test_git_state", Path(__file__).resolve().with_name("test_git_state.py"))
ROOT = git_state_tests.ROOT
SCRIPT = git_state_tests.SCRIPT
GitStateTestCase = git_state_tests.GitStateTestCase
isolated_git_config = git_state_tests.isolated_git_config
isolated_identity_cli = git_state_tests.isolated_identity_cli
run_git = git_state_tests.run_git


class GitStatePushGateTests(GitStateTestCase):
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


if __name__ == "__main__":
    unittest.main()
