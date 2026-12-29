from __future__ import annotations

import os
import unittest
from unittest import mock

from scripts.tests.test_setup_core import SetupTestCase, run_git, write_files
from agent_context_setup import repository


class GitVersionTests(unittest.TestCase):
    def test_the_version_is_read_from_every_form_git_prints(self):
        for code, line, expected in (
            (0, "git version 2.45.1.windows.1", (2, 45, 1)),
            (0, "git version 2.47.1 (Apple Git-155)", (2, 47, 1)),
            (0, "git version 3.0", (3, 0, 0)),
            (0, "unreadable", None),
            (1, "git version 2.47.1", None),
        ):
            with self.subTest(line=line), mock.patch.object(repository, "git_result", return_value=(code, [line])):
                self.assertEqual(repository.git_version(), expected)
        with mock.patch.object(repository, "git_result", return_value=(0, [])):
            self.assertIsNone(repository.git_version())

    def test_the_filesystem_monitor_is_safe_from_git_2_47_1(self):
        versions = [None, (2, 45, 1), (2, 47, 0), (2, 47, 1), (2, 48, 0), (3, 0, 0)]
        self.assertEqual([repository.fsmonitor_is_safe(version) for version in versions], [False, False, False, True, True, True])


class RepositorySignatureTests(SetupTestCase):
    def test_invalid_or_ambiguous_signature_policy_keeps_sync_strict(self):
        self.clone()
        head = run_git("-C", str(self.repo), "rev-parse", "HEAD")
        self.publish("remote change", {"remote.txt": "Remote.\n"})
        signers = self.repo.parent / "allowed-signers"
        signers.write_text("", encoding="utf-8")
        run_git("-C", str(self.repo), "config", "agentcontext.allowedSignersFile", str(signers))
        def assert_refused():
            result = self.install(allow_unrelated_local_changes=True)
            self.assert_passed(result)
            self.assertEqual(result["head"], head)
            self.assertEqual(run_git("-C", str(self.repo), "rev-parse", "HEAD"), head)
            self.assertTrue(any("was refused: commit" in warning for warning in result["warnings"]))

        run_git("-C", str(self.repo), "config", "--global", "agentcontext.syncSignaturePolicy", "warn")
        assert_refused()
        run_git("-C", str(self.repo), "config", "--global", "--unset", "agentcontext.syncSignaturePolicy")

        for values in (("unknown",), ("unknown", "warn"), ("warn", "warn")):
            with self.subTest(values=values):
                for value in values:
                    run_git("-C", str(self.repo), "config", "--local", "--add", "agentcontext.syncSignaturePolicy", value)
                assert_refused()
                run_git("-C", str(self.repo), "config", "--local", "--unset-all", "agentcontext.syncSignaturePolicy")

    def test_a_missing_allowed_signers_file_refuses_the_fast_forward(self):
        self.clone()
        self.publish("remote change", {"remote.txt": "Remote.\n"})
        run_git("-C", str(self.repo), "config", "agentcontext.allowedSignersFile", str(self.repo.parent / "absent-signers"))

        self.assert_setup_error("the allowed signers file")
        head = run_git("-C", str(self.repo), "rev-parse", "HEAD")
        run_git("-C", str(self.repo), "config", "--local", "agentcontext.syncSignaturePolicy", "warn")
        result = self.install(allow_unrelated_local_changes=True)
        self.assert_passed(result)
        self.assertEqual(result["head"], head)
        self.assertTrue(any("the allowed signers file" in warning for warning in result["warnings"]))

    def test_a_verified_head_is_fast_forwarded_and_no_setting_verifies_nothing(self):
        self.clone()
        self.assertIsNone(repository.fetched_head_signed(str(self.repo), "0" * 40))
        self.publish("remote change", {"remote.txt": "Remote.\n"})
        run_git("-C", str(self.repo), "config", "agentcontext.allowedSignersFile", str(self.repo.parent / "signers"))

        with mock.patch.object(repository, "fetched_head_signed", return_value=(True, "", False)):
            result = self.install()

        self.assert_passed(result)
        self.assertTrue((self.repo / "remote.txt").exists())

    def test_skip_repository_update_installs_the_local_commit(self):
        self.clone()
        head = run_git("-C", str(self.repo), "rev-parse", "HEAD")
        self.publish("remote change", {"remote.txt": "Remote.\n"})

        result = self.install(skip_repository_update=True)

        self.assert_passed(result)
        self.assertEqual(result["head"], head)

    def test_the_checkout_enables_fsmonitor_and_the_untracked_cache(self):
        self.clone()

        result = self.install()

        self.assert_passed(result)
        self.assertEqual(run_git("-C", str(self.repo), "config", "--local", "--get", "core.fsmonitor"), "true")
        self.assertEqual(run_git("-C", str(self.repo), "config", "--local", "--get", "core.untrackedCache"), "true")

    def test_an_old_or_unreadable_git_turns_fsmonitor_off_and_warns(self):
        self.clone()
        self.assert_passed(self.install())
        for version, found in (((2, 47, 0), "Git 2.47.0 is too old"), (None, "The Git version could not be read")):
            with self.subTest(version=version), mock.patch.object(repository, "FSMONITOR_PLATFORM", True):
                self.use_git_version(version)
                result = self.install()
                self.assert_passed(result)
                self.assertEqual(run_git("-C", str(self.repo), "config", "--local", "--get", "core.fsmonitor"), "false")
                self.assertEqual(len([w for w in self.validate()["warnings"] if w.startswith(found) and "Update Git" in w]), 1)
                with mock.patch.object(repository, "FSMONITOR_PLATFORM", False):
                    self.assertIsNone(repository.fsmonitor_warning())
        self.use_git_version((2, 47, 1))
        self.assert_passed(self.install())
        self.assertEqual(run_git("-C", str(self.repo), "config", "--local", "--get", "core.fsmonitor"), "true")
        self.assertFalse([w for w in self.validate()["warnings"] if "core.fsmonitor" in w])

    def test_no_git_command_of_the_setup_starts_the_filesystem_monitor(self):
        self.clone()
        commands = []
        real_run = repository.run_bounded

        def record(command, **options):
            commands.append(list(command))
            return real_run(command, **options)

        with mock.patch.object(repository, "run_bounded", side_effect=record):
            self.assert_passed(self.install())
            self.assert_passed(self.install())
            self.assert_passed(self.validate())

        self.assertTrue([command for command in commands if "status" in command])
        self.assertTrue([command for command in commands if "ls-files" in command])
        exposed = [command for command in commands if command[:3] != ["git", "-c", "core.fsmonitor=false"]]
        self.assertEqual([command for command in exposed if command[-3:] != ["config", "--get", "core.sshCommand"]], [])

    def test_validation_names_the_missing_main_signing_setup_of_the_agent_context_checkout(self):
        self.clone()
        self.assert_passed(self.install(claude_session_sync="disable"))
        marker = "pre-push gate refuses direct pushes to main until these are set"
        self.assertFalse(any(marker in w for w in self.validate()["warnings"]))

        run_git("-C", str(self.repo), "remote", "set-url", "origin", "https://github.com/wbl-org/agent-context.git")
        warning = next(w for w in self.validate()["warnings"] if marker in w)
        signers_item = "one agentcontext.allowedSignersFile naming an existing file by its absolute path"
        self.assertIn(f"{signers_item}, SSH commit signing (gpg.format ssh, user.signingkey, commit.gpgsign true)", warning)
        self.assertIn("push the task branch and report a blocker", warning)

        signers = self.repo.parent / "allowed-signers"
        for value in ("allowed-signers", str(signers)):
            run_git("-C", str(self.repo), "config", "--replace-all", "agentcontext.allowedSignersFile", value)
            self.assertIn(signers_item, next(w for w in self.validate()["warnings"] if marker in w))
        signers.write_text("", encoding="utf-8")
        run_git("-C", str(self.repo), "config", "--add", "agentcontext.allowedSignersFile", str(signers))
        self.assertIn(signers_item, next(w for w in self.validate()["warnings"] if marker in w))
        run_git("-C", str(self.repo), "config", "--replace-all", "agentcontext.allowedSignersFile", "~/allowed-signers")
        with mock.patch.dict(os.environ, {"HOME": str(signers.parent), "USERPROFILE": str(signers.parent)}):
            self.assertIn("until these are set: SSH commit signing", next(w for w in self.validate()["warnings"] if marker in w))
        run_git("-C", str(self.repo), "config", "--replace-all", "agentcontext.allowedSignersFile", str(signers))
        self.assertIn("until these are set: SSH commit signing", next(w for w in self.validate()["warnings"] if marker in w))

        for key, value in (("gpg.format", "ssh"), ("user.signingkey", str(signers)), ("commit.gpgsign", "true")):
            run_git("-C", str(self.repo), "config", "--local", key, value)
        self.assertFalse(any(marker in w for w in self.validate()["warnings"]))

    def test_validation_skips_the_main_signing_warning_for_an_scp_form_ssh_github_com_origin(self):
        self.clone()
        self.assert_passed(self.install(claude_session_sync="disable"))
        marker = "pre-push gate refuses direct pushes to main until these are set"
        for url, warns in (
            ("git@ssh.github.com:wbl-org/agent-context.git", False),
            ("ssh://git@ssh.github.com:443/wbl-org/agent-context.git", True),
        ):
            run_git("-C", str(self.repo), "remote", "set-url", "origin", url)
            self.assertEqual(any(marker in w for w in self.validate()["warnings"]), warns, url)

    def test_session_sync_warns_when_allowed_signers_are_not_configured(self):
        self.clone()
        self.assert_passed(self.install(claude_session_sync="disable"))
        self.assertFalse(any("without agentcontext.allowedSignersFile" in w for w in self.validate()["warnings"]))

        result = self.install(claude_session_sync="enable")
        self.assert_passed(result)
        warning = "Claude session sync is enabled without agentcontext.allowedSignersFile; fetched commits can execute without signature verification. Configure an external SSH allowed-signers file (see setup/README.md)."
        self.assertIn(warning, result["warnings"])

        run_git("-C", str(self.repo), "config", "agentcontext.allowedSignersFile", " ")
        self.assertIn(warning, self.validate()["warnings"])

        signers = self.base / "allowed-signers"
        signers.write_text("", encoding="utf-8")
        run_git("-C", str(self.repo), "config", "agentcontext.allowedSignersFile", str(signers))
        result = self.validate()
        self.assert_passed(result)
        self.assertNotIn(warning, result["warnings"])

    def test_session_sync_warns_when_allowed_signers_configuration_cannot_be_read(self):
        from agent_context_setup import validate
        from agent_context_setup.paths import SetupError
        from agent_context_setup.state import INSTALLED_MANIFEST_FILE, STATE_FILE

        self.clone()
        self.assert_passed(self.install(claude_session_sync="enable"))
        lookup = ["-C", str(self.repo), "config", "--get", "agentcontext.allowedSignersFile"]
        read_failure = "The Agent Context allowed-signers configuration could not be read"
        paths = (
            self.repo / ".git" / "config",
            self.agents / STATE_FILE,
            self.agents / INSTALLED_MANIFEST_FILE,
            self.claude / "settings.json",
        )
        before = {path: path.read_bytes() for path in paths}
        head = run_git("-C", str(self.repo), "rev-parse", "HEAD")
        status = run_git("-C", str(self.repo), "status", "--porcelain", "--untracked-files=all")
        original_git_result = validate.git_result

        for failure, expected in (
            ((2, ["injected signers lookup failure"]), read_failure + "."),
            (SetupError("injected signers lookup failure"), read_failure + ": injected signers lookup failure"),
        ):
            with self.subTest(failure=failure):
                def fail_signers(args, cwd):
                    if args == lookup:
                        if isinstance(failure, SetupError):
                            raise failure
                        return failure
                    return original_git_result(args, cwd)

                with mock.patch.object(validate, "git_result", side_effect=fail_signers) as git:
                    result = self.validate()
                    git.assert_any_call(lookup, str(self.repo))
                self.assert_passed(result)
                self.assertIn(expected, result["warnings"])
                self.assertFalse(any("without agentcontext.allowedSignersFile" in w for w in result["warnings"]))
                self.assertEqual({path: path.read_bytes() for path in paths}, before)
                self.assertEqual(run_git("-C", str(self.repo), "rev-parse", "HEAD"), head)
                self.assertEqual(run_git("-C", str(self.repo), "status", "--porcelain", "--untracked-files=all"), status)

    def test_an_overridden_hooks_path_is_kept_and_reported(self):
        self.clone()
        run_git("-C", str(self.repo), "config", "core.hooksPath", "custom-hooks")

        result = self.install()

        self.assert_passed(result)
        self.assertEqual(result["pushApprovalGate"], "overridden")
        self.assertEqual(run_git("-C", str(self.repo), "config", "--get", "core.hooksPath"), "custom-hooks")
        self.assertIn(
            "core.hooksPath is 'custom-hooks', so the Agent Context pre-push approval gate in setup/git-hooks is not active.",
            result["warnings"],
        )

    def test_an_absolute_hooks_path_to_the_versioned_gate_is_active(self):
        self.clone()
        absolute = str(self.repo / "setup" / "git-hooks")
        run_git("-C", str(self.repo), "config", "core.hooksPath", absolute)

        result = self.install()

        self.assert_passed(result)
        self.assertEqual(result["pushApprovalGate"], "active")
        self.assertEqual(run_git("-C", str(self.repo), "config", "--get", "core.hooksPath"), absolute)
        self.assertFalse([warning for warning in result["warnings"] if "core.hooksPath" in warning])

    def test_ignored_bytecode_caches_under_skills_are_not_refused(self):
        self.clone()
        exclude = self.repo / ".git" / "info" / "exclude"
        exclude.write_text("__pycache__/\n*.py[co]*\n*.PYC\nsecret.txt\n", encoding="utf-8")
        run_git("-C", str(self.repo), "config", "core.quotePath", "true")
        write_files(self.repo, {
            ".agents/skills/alpha/scripts/__pycache__/tool.cpython-314.pyc": b"cache",
            ".agents/skills/alpha/scripts/tool.pyo": b"cache",
            ".agents/skills/alpha/scripts/é.pyc": b"cache",
            ".agents/skills/alpha/scripts/upper.PYC": b"cache",
        })

        repository.assert_no_ignored_skill_files(str(self.repo))

        names = ["secret.txt", "secret.pyc.txt", ".pyc", "é.pyc.txt"]
        if os.name != "nt":
            names.extend(["secret.pyc ", "secret.pyc\n", "secret.pyc\r"])
        for name in names:
            with self.subTest(name=name):
                relative = f".agents/skills/alpha/{name}"
                write_files(self.repo, {relative: "ignored\n"})
                with self.assertRaisesRegex(repository.SetupError, "Ignored files exist"):
                    repository.assert_no_ignored_skill_files(str(self.repo))
                (self.repo / relative).unlink()

    def test_the_fetched_head_resolves_without_fetch_head(self):
        self.clone()
        run_git("-C", str(self.repo), "config", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other")
        real_run = repository.run_bounded
        invalidated = []

        def concurrent_fetch(command, **kwargs):
            result = real_run(command, **kwargs)
            if "fetch" in command and result.returncode == 0:
                (self.repo / ".git" / "FETCH_HEAD").write_bytes(b"")
                invalidated.append(True)
            return result

        for sync in (False, True):
            with self.subTest(sync=sync):
                self.publish(f"remote update {sync}", {"remote.txt": f"new {sync}\n"})
                target = run_git("-C", str(self.seed), "rev-parse", "HEAD")
                previous = run_git("-C", str(self.repo), "rev-parse", "HEAD")
                self.assertNotEqual(previous, target)
                invalidated.clear()
                with mock.patch.object(repository, "run_bounded", side_effect=concurrent_fetch):
                    result = repository.prepare_repository(
                        str(self.repo), str(self.remote), "main", "Fixture",
                        allow_unrelated_local_changes=sync, protected=[".agents"] if sync else None,
                    )
                self.assertEqual(invalidated, [True])
                self.assertTrue(result["fetched"])
                self.assertEqual(result["previousHead"], previous)
                self.assertEqual(result["head"], target)
                self.assertEqual(run_git("-C", str(self.repo), "rev-parse", "HEAD"), target)
                self.assertFalse([warning for warning in result["warnings"] if "origin/main" in warning])


if __name__ == "__main__":
    unittest.main()
