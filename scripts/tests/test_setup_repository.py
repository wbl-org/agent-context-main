from __future__ import annotations

import base64
import importlib.util
import json
import os
import py_compile
import shutil
import subprocess
import unittest
from unittest import mock
from pathlib import Path

from scripts.tests.test_setup_core import (
    ROOT,
    SetupTestCase,
    backups,
    read_marker,
    remove_all,
    run_git,
    write_files,
)
from agent_context_setup import manifest, repository
from agent_context_setup.paths import MARKER_NAME


class RepositoryTests(SetupTestCase):
    def test_git_timeout_is_strict_unless_update_is_explicitly_advisory(self):
        expired = subprocess.TimeoutExpired(["git", "fetch"], 1)
        with mock.patch.object(repository, "_git_environment", return_value={}), mock.patch.object(
            repository, "run_bounded", side_effect=expired
        ):
            with self.assertRaisesRegex(repository.SetupError, "timed out"):
                repository.git(["fetch"])
            code, output = repository.git_result(["fetch"], advisory_timeout=True)
            self.assertEqual(code, 124)
            self.assertIn("timed out", output[0])
            with self.assertRaisesRegex(repository.SetupError, "timed out"):
                repository.git_result(["config", "--get", "agentcontext.allowedSignersFile"])

    def test_update_verification_timeout_preserves_local_checkout_only_in_sync(self):
        self.clone()
        previous = run_git("-C", str(self.repo), "rev-parse", "HEAD")
        self.publish("remote update", {"remote.txt": "new\n"})
        signers = self.base / "signers"
        signers.write_text("fixture\n", encoding="utf-8")
        run_git("-C", str(self.repo), "config", "agentcontext.allowedSignersFile", str(signers))
        real_run = repository.run_bounded
        for probe in ("merge-base", "agentcontext.allowedSignersFile", "verify-commit", "agentcontext.syncSignaturePolicy"):
            for sync in (False, True):
                if probe == "agentcontext.syncSignaturePolicy" and not sync:
                    continue
                with self.subTest(probe=probe, sync=sync):
                    def timeout_probe(command, **kwargs):
                        if probe in command:
                            raise subprocess.TimeoutExpired(command, 0.1)
                        if "verify-commit" in command:
                            return subprocess.CompletedProcess(command, 1, "invalid signature", None)
                        return real_run(command, **kwargs)

                    with mock.patch.object(repository, "run_bounded", side_effect=timeout_probe):
                        if sync:
                            result = repository.prepare_repository(
                                str(self.repo), str(self.remote), "main", "Fixture",
                                allow_unrelated_local_changes=True, protected=[".agents"],
                            )
                            self.assertEqual(result["head"], previous)
                            self.assertTrue(any("fast-forward refused" in warning for warning in result["warnings"]))
                        else:
                            with self.assertRaisesRegex(repository.SetupError, "timed out"):
                                repository.prepare_repository(str(self.repo), str(self.remote), "main", "Fixture")
                    self.assertEqual(run_git("-C", str(self.repo), "rev-parse", "HEAD"), previous)

    def test_fast_forward_timeout_reconciles_clean_checkout_or_stops(self):
        self.clone()
        original = run_git("-C", str(self.repo), "rev-parse", "HEAD")
        self.publish("remote update", {"remote.txt": "new\n"})
        target = run_git("-C", str(self.seed), "rev-parse", "HEAD")
        real_run = repository.run_bounded

        def prepare():
            return repository.prepare_repository(
                str(self.repo), str(self.remote), "main", "Fixture",
                allow_unrelated_local_changes=True, protected=[".agents"],
            )

        for scenario in ("before", "partial", "dirty-before", "after"):
            with self.subTest(scenario=scenario):
                if scenario == "dirty-before":
                    (self.repo / "local.txt").write_text("local\n", encoding="utf-8")

                def interrupted(command, **kwargs):
                    if "merge" in command and "--ff-only" in command:
                        if scenario == "after":
                            result = real_run(command, **kwargs)
                            self.assertEqual(result.returncode, 0, result.stdout)
                        elif scenario == "partial":
                            (self.repo / "remote.txt").write_text("partial\n", encoding="utf-8")
                        raise subprocess.TimeoutExpired(command, 0.1)
                    return real_run(command, **kwargs)

                with mock.patch.object(repository, "run_bounded", side_effect=interrupted):
                    if scenario in ("partial", "dirty-before"):
                        with self.assertRaisesRegex(repository.SetupError, "installation was stopped"):
                            prepare()
                        self.assertEqual(run_git("-C", str(self.repo), "rev-parse", "HEAD"), original)
                        name = "remote.txt" if scenario == "partial" else "local.txt"
                        self.assertEqual((self.repo / name).read_text(encoding="utf-8"),
                                         "partial\n" if scenario == "partial" else "local\n")
                        (self.repo / name).unlink()
                    else:
                        result = prepare()
                        self.assertEqual(result["head"], target if scenario == "after" else original)
                        expected = "updated commit" if scenario == "after" else "original clean checkout"
                        self.assertTrue(any(expected in warning for warning in result["warnings"]))
                        self.assertEqual(run_git("-C", str(self.repo), "status", "--porcelain"), "")

    def test_ssh_configuration_timeout_is_not_cached_as_absent(self):
        key = str(self.base)
        with mock.patch.dict(repository._SSH_CONFIGURED, {}, clear=True), mock.patch.object(
            repository, "run_bounded", side_effect=subprocess.TimeoutExpired(["git", "config"], 1)
        ):
            with self.assertRaises(subprocess.TimeoutExpired):
                repository._ssh_command_configured(key)
            self.assertNotIn(key, repository._SSH_CONFIGURED)

    def test_the_clone_refuses_an_option_like_branch_and_ends_options_before_the_url(self):
        target = str(self.base / "fresh" / "checkout")
        with mock.patch.object(repository, "git", side_effect=repository.SetupError("stop")) as git:
            with self.assertRaises(repository.SetupError):
                repository.prepare_repository(target, "https://example.invalid/o/r.git", "--upload-pack=x", "WBLD4A")
            git.assert_not_called()
            with self.assertRaisesRegex(repository.SetupError, "stop"):
                repository.prepare_repository(target, "https://example.invalid/o/r.git", "main", "WBLD4A")
        clone = git.call_args_list[0].args[0]
        self.assertEqual(clone[clone.index("--single-branch") + 1], "--")
        self.assertEqual(clone[-2], "https://example.invalid/o/r.git")

    def test_a_dirty_checkout_is_refused_unless_the_change_is_unrelated(self):
        self.clone()
        write_files(self.repo, {"notes.txt": "Local notes.\n"})

        self.assert_setup_error("The repository has local changes. Setup will not fetch, update, or install from a dirty checkout.")
        result = self.install(allow_unrelated_local_changes=True)

        self.assert_passed(result)
        self.assertFalse(result["workingTreeClean"])

    def test_a_protected_change_is_refused_in_sync_mode(self):
        self.clone()
        write_files(self.repo, {".agents/skills/alpha/SKILL.md": "Changed.\n"})

        self.assert_setup_error(
            "Protected Agent Context installation inputs have local changes (1); setup will not fetch, update, or install from them.",
            allow_unrelated_local_changes=True,
        )

    def test_a_bytecode_cache_in_a_skill_is_not_a_protected_change(self):
        self.publish("add a skill script", {".agents/skills/alpha/scripts/tool.py": "VALUE = 1\n"})
        self.clone()
        script = self.repo / ".agents" / "skills" / "alpha" / "scripts" / "tool.py"
        py_compile.compile(str(script), cfile=importlib.util.cache_from_source(str(script)), doraise=True)
        write_files(self.repo, {".agents/skills/alpha/scripts/tool.pyc": b"legacy", ".agents/skills/alpha/scripts/tool.pyo": b"legacy"})
        self.assertEqual(len(run_git("-C", str(self.repo), "status", "--porcelain", "--untracked-files=all").splitlines()), 3)

        self.assert_passed(self.install(allow_unrelated_local_changes=True))
        self.assert_passed(self.validate(allow_unrelated_local_changes=True))

    def test_a_bytecode_cache_written_after_install_keeps_the_mirrors_current(self):
        self.publish("add a skill script", {".agents/skills/alpha/scripts/tool.py": "VALUE = 1\n"})
        self.assert_passed(self.install(claude_native_skills="enable"))
        script = self.repo / ".agents" / "skills" / "alpha" / "scripts" / "tool.py"
        py_compile.compile(str(script), cfile=importlib.util.cache_from_source(str(script)), doraise=True)
        write_files(self.repo, {".agents/skills/alpha/scripts/tool.pyc": b"legacy", ".agents/skills/alpha/scripts/tool.pyo": b"legacy"})

        self.assert_passed(self.validate(allow_unrelated_local_changes=True))

        for root in (self.shared("alpha"), self.native("alpha")):
            installed = root / "scripts" / "tool.py"
            py_compile.compile(str(installed), cfile=importlib.util.cache_from_source(str(installed)), doraise=True)
        self.assert_passed(self.validate(allow_unrelated_local_changes=True))

    def test_a_bytecode_cache_present_at_install_is_not_mirrored(self):
        self.publish("add a skill script", {".agents/skills/alpha/scripts/tool.py": "VALUE = 1\n"})
        self.clone()
        script = self.repo / ".agents" / "skills" / "alpha" / "scripts" / "tool.py"
        cache = Path(importlib.util.cache_from_source(str(script)))
        py_compile.compile(str(script), cfile=str(cache), doraise=True)
        write_files(self.repo, {".agents/skills/alpha/scripts/tool.pyc": b"legacy", ".agents/skills/alpha/scripts/tool.pyo": b"legacy"})

        self.assert_passed(self.install(allow_unrelated_local_changes=True, claude_native_skills="enable"))
        for root in (self.shared("alpha"), self.native("alpha")):
            self.assertEqual(os.listdir(root / "scripts"), ["tool.py"])

        remove_all(cache.parent)
        remove_all(script.parent / "tool.pyc")
        remove_all(script.parent / "tool.pyo")
        self.assert_passed(self.validate(allow_unrelated_local_changes=True))

    def test_a_mirror_recorded_with_copied_bytecode_caches_is_replaced_without_backup(self):
        self.publish("add a skill script", {".agents/skills/alpha/scripts/tool.py": "VALUE = 1\n"})
        self.install()
        copy = self.shared("alpha")
        installed = copy / "scripts" / "tool.py"
        py_compile.compile(str(installed), cfile=importlib.util.cache_from_source(str(installed)), doraise=True)
        marker = read_marker(copy)
        marker["treeSha256"] = manifest.tree_digest(str(copy), include_bytecode=True)[0]
        (copy / MARKER_NAME).write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")
        self.publish("change alpha", {".agents/skills/alpha/Notes.md": "Changed notes.\n"})

        self.assert_passed(self.install())
        self.assertEqual(backups(self.agents / "skills"), [])
        self.assertEqual(os.listdir(copy / "scripts"), ["tool.py"])

    def test_the_checkout_must_be_on_the_branch(self):
        self.clone()
        run_git("-C", str(self.repo), "checkout", "-q", "--detach")
        self.assert_setup_error("The repository is in detached HEAD state. Check out 'main' explicitly, then rerun.")
        run_git("-C", str(self.repo), "checkout", "-q", "-b", "work")
        self.assert_setup_error("The repository is on branch 'work', not 'main'. Switch branches explicitly, then rerun.")

    def test_a_foreign_origin_is_refused(self):
        self.clone()
        other = self.base / "other.git"
        run_git("-C", str(self.repo), "remote", "set-url", "origin", str(other))

        self.assert_setup_error(f"The checkout origin does not match the expected repository. Expected: {self.remote}.")

    def test_the_transferred_repository_keeps_its_recorded_identity(self):
        recorded = repository.remote_identity("https://github.com/WBLD4A/agent-context.git")

        self.assertEqual(recorded, "github.com/wbld4a/agent-context")
        self.assertEqual(repository.remote_identity("https://github.com/wbl-org/agent-context.git"), recorded)
        self.assertEqual(repository.remote_identity("git@github.com:wbl-org/agent-context.git"), recorded)
        self.assertEqual(repository.remote_identity("https://github.com/wbl-org/other.git"), "github.com/wbl-org/other")

    def test_user_information_in_an_origin_is_ignored_and_never_reported(self):
        token = "ghx" + "0123456789"
        for url in ("https://deploy@github.com/wbl-org/other.git", f"https://deploy:{token}@github.com/wbl-org/other.git", "ssh://git@github.com:22/wbl-org/other.git"):
            with self.subTest(url):
                self.assertEqual(repository.remote_identity(url), "github.com/wbl-org/other")
        self.clone()
        for secret in (token, "fake@tail", "fake'quote"):
            with self.subTest(secret=secret):
                run_git("-C", str(self.repo), "remote", "set-url", "origin", f"https://deploy:{secret}@example.invalid/owner/other.git")
                error = self.assert_setup_error("Current origin: https://example.invalid/owner/other.git")
                self.assertNotIn(secret, str(error))
                self.assertNotIn("tail@", str(error))

    def test_a_failed_git_command_never_reports_a_token_of_its_url(self):
        for token in ("ghx" + "0123456789", "fake'quote", 'fake"double', "fake space"):
            url = f"https://deploy:{token}@example.invalid/o/r.git"
            echoed = (128, [f"fatal: unable to access '{url}/': Could not resolve host: example.invalid"])
            with self.subTest(token=token), mock.patch.object(repository, "git_result", return_value=echoed):
                with self.assertRaises(repository.SetupError) as raised:
                    repository.git(["clone", "--", url, str(self.base / "fresh")])
                self.assertNotIn(token, str(raised.exception))
                self.assertNotIn("deploy", str(raised.exception))
                self.assertIn("git clone -- https://example.invalid/o/r.git", str(raised.exception))
                self.assertIn("unable to access 'https://example.invalid/o/r.git/'", str(raised.exception))

    def test_a_local_commit_ahead_is_refused_or_followed(self):
        self.clone()
        write_files(self.repo, {"notes.txt": "Local.\n"})
        run_git("-C", str(self.repo), "add", "-A")
        run_git("-C", str(self.repo), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "local")

        self.assert_setup_error("The local 'main' branch is ahead of origin/main. Setup will not publish, reset, or rewrite it.")
        result = self.install(allow_unrelated_local_changes=True)

        self.assert_passed(result)
        self.assertIn("The local 'main' branch is ahead of origin/main; installed skills follow the local commit.", result["warnings"])

    def test_a_diverged_branch_is_refused_or_followed(self):
        self.clone()
        write_files(self.repo, {"notes.txt": "Local.\n"})
        run_git("-C", str(self.repo), "add", "-A")
        run_git("-C", str(self.repo), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "local")
        self.publish("remote change", {"remote.txt": "Remote.\n"})

        self.assert_setup_error("The local 'main' branch has diverged from origin/main. Setup will not merge, reset, rebase, or rewrite history.")
        result = self.install(allow_unrelated_local_changes=True)

        self.assert_passed(result)
        self.assertIn("The local 'main' branch has diverged from origin/main; installed skills follow the local commit.", result["warnings"])

    def test_an_unsigned_head_is_refused_when_allowed_signers_are_configured(self):
        self.clone()
        head = run_git("-C", str(self.repo), "rev-parse", "HEAD")
        self.publish("remote change", {"remote.txt": "Remote.\n"})
        signers = self.repo.parent / "allowed-signers"
        signers.write_text("", encoding="utf-8")
        run_git("-C", str(self.repo), "config", "agentcontext.allowedSignersFile", str(signers))

        self.assert_setup_error("will not fast-forward 'main' to an unverified origin/main")
        result = self.install(allow_unrelated_local_changes=True)

        self.assert_passed(result)
        self.assertEqual(result["head"], head)
        self.assertTrue(any("was refused: commit" in warning for warning in result["warnings"]))

    def test_advisory_signature_policy_allows_sync_but_not_strict_setup(self):
        self.clone()
        self.publish("remote change", {"remote.txt": "Remote.\n"})
        signers = self.repo.parent / "allowed-signers"
        signers.write_text("", encoding="utf-8")
        run_git("-C", str(self.repo), "config", "agentcontext.allowedSignersFile", str(signers))
        run_git("-C", str(self.repo), "config", "--local", "agentcontext.syncSignaturePolicy", "warn")

        head = run_git("-C", str(self.repo), "rev-parse", "HEAD")
        self.assert_setup_error("will not fast-forward 'main' to an unverified origin/main")
        self.assertEqual(run_git("-C", str(self.repo), "rev-parse", "HEAD"), head)
        result = self.install(allow_unrelated_local_changes=True)

        self.assert_passed(result)
        self.assertEqual(result["head"], run_git("-C", str(self.seed), "rev-parse", "HEAD"))
        self.assertTrue((self.repo / "remote.txt").exists())
        self.assertTrue(any("Signature verification of origin/main failed" in warning for warning in result["warnings"]))
        self.assertFalse(any("was refused: commit" in warning for warning in result["warnings"]))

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

        # SetupTestCase isolates global and system Git configuration.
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
                # Each mode must advance a genuinely behind checkout.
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


MERGED_BATCH = "0cf9c0fa1cd6e1f77346330c52a91c44d0647295"
MERGE_OVER_DIRECT_PUSH = "05408a63c"
DIRECT_PUSH = "1028f64a3"


@unittest.skipUnless(os.name == "nt" or shutil.which("gpg"), "GnuPG is required")
class GitHubMergeSignatureTests(SetupTestCase):
    def setUp(self):
        super().setUp()
        keyring = self.base / "empty-keyring"
        keyring.mkdir()
        scratch = mock.patch.dict(os.environ, {"GNUPGHOME": str(keyring)})
        scratch.start()
        self.addCleanup(scratch.stop)
        self.checkout = self.base / "checkout"
        run_git("init", "-q", "-b", "main", str(self.checkout))
        objects = run_git("-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-path", "objects")
        (self.checkout / ".git/objects/info/alternates").write_text(objects + "\n", encoding="utf-8", newline="\n")
        history = subprocess.run(
            ["git", "-C", str(self.checkout), "rev-list", "--quiet", f"{DIRECT_PUSH}^", MERGE_OVER_DIRECT_PUSH, MERGED_BATCH],
            capture_output=True, check=False,
        )
        if history.returncode != 0:
            self.skipTest("the checkout does not hold the history these tests read")
        self.signers = self.base / "allowed-signers"
        self.signers.write_text("", encoding="utf-8")
        self.git("config", "agentcontext.allowedSignersFile", str(self.signers))
        self.git("config", "--local", "agentcontext.syncSignaturePolicy", "warn")

    def git(self, *arguments):
        return run_git("-C", str(self.checkout), *arguments)

    def signed(self, local, fetched, sync_mode=True):
        self.git("update-ref", "refs/heads/main", self.git("rev-parse", local))
        return repository.fetched_head_signed(str(self.checkout), self.git("rev-parse", fetched), sync_mode)

    def rewrite(self, commit, old, new):
        content = subprocess.run(
            ["git", "-C", str(self.checkout), "cat-file", "commit", commit], capture_output=True, check=True
        ).stdout
        self.assertIn(old, content)
        written = subprocess.run(
            ["git", "-C", str(self.checkout), "hash-object", "-t", "commit", "-w", "--stdin"],
            input=content.replace(old, new, 1), capture_output=True, check=True,
        )
        return written.stdout.decode().strip()

    def assert_unverified(self, result, commit):
        named = self.git("rev-parse", commit)[:12]
        self.assertEqual(result, (False, f"commit {named} has no valid signature of an allowed signer", True))

    def test_advisory_sync_accepts_a_merge_signed_by_github(self):
        self.assertEqual(self.signed(f"{MERGED_BATCH}^1", MERGED_BATCH), (True, "", False))

    def test_a_github_merge_stays_unverified_outside_advisory_sync(self):
        self.assertEqual(self.signed(f"{MERGED_BATCH}^1", MERGED_BATCH, sync_mode=False)[::2], (False, False))
        self.git("config", "--local", "--unset", "agentcontext.syncSignaturePolicy")
        self.assertEqual(self.signed(f"{MERGED_BATCH}^1", MERGED_BATCH)[::2], (False, False))

    @unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen is required to sign the fixture commit")
    def test_an_allowed_signature_covers_the_history_under_it(self):
        key = self.base / "signing-key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True, capture_output=True)
        signed = self.git(
            "-c", "gpg.format=ssh", "-c", f"user.signingkey={key}", "commit-tree", "-S", "-p", DIRECT_PUSH, "-m", "signed",
            f"{DIRECT_PUSH}^{{tree}}",
        )
        self.assertEqual(self.signed(f"{DIRECT_PUSH}^", signed, sync_mode=False)[::2], (False, False))
        self.git("update-ref", "refs/heads/main", self.git("rev-parse", f"{DIRECT_PUSH}^"))

        def unverified():
            return repository._unverified_pending_commit(str(self.checkout), signed, str(self.signers))

        self.assertEqual(unverified(), signed)
        self.signers.write_text(f"fixture@example.invalid {key.with_suffix('.pub').read_text(encoding='utf-8')}", encoding="utf-8")
        self.assertIsNone(unverified())
        self.assertEqual(self.signed(f"{DIRECT_PUSH}^", signed, sync_mode=False), (True, "", False))

    def test_an_openpgp_key_of_the_keyring_does_not_verify_a_head(self):
        keyring = self.base / "keyring"
        keyring.mkdir()
        armored = repository.GITHUB_KEY_FILE.read_text(encoding="ascii").split("\n\n", 1)[1]
        (keyring / "pubring.gpg").write_bytes(base64.b64decode(armored.split("\n=", 1)[0]))
        with mock.patch.dict(os.environ, {"GNUPGHOME": str(keyring)}):
            self.git("verify-commit", MERGED_BATCH)
            self.assertEqual(self.signed(f"{MERGED_BATCH}^1", MERGED_BATCH, sync_mode=False)[::2], (False, False))
            self.assert_unverified(self.signed(f"{DIRECT_PUSH}^", MERGE_OVER_DIRECT_PUSH), DIRECT_PUSH)
            self.git("config", "--local", "--unset", "agentcontext.syncSignaturePolicy")
            self.assertEqual(self.signed(f"{MERGED_BATCH}^1", MERGED_BATCH)[::2], (False, False))

    def test_a_gap_in_the_listed_commits_keeps_the_warning(self):
        head = self.git("rev-parse", MERGE_OVER_DIRECT_PUSH)
        parents = self.git("log", "-1", "--format=%P", head)
        github = repository.GITHUB_KEY_FINGERPRINT
        merge = f"{head}|U|{github}|{github}|{parents}"
        other = f"{MERGED_BATCH}|U|{github}|{github}|{parents}"
        for listed, reaches_head, expected in (
            ([merge], 0, None), ([merge], 1, head), ([merge, other], 0, head), ([other], 0, head),
        ):
            with self.subTest(listed=listed, reaches_head=reaches_head), mock.patch.object(
                repository, "git_result", side_effect=[(0, listed), (reaches_head, [])]
            ):
                self.assertEqual(
                    repository._unverified_pending_commit(str(self.checkout), head, str(self.signers)), expected
                )

    def test_more_pending_commits_than_the_limit_keep_the_warning(self):
        local = f"{DIRECT_PUSH}^"
        self.git("update-ref", "refs/heads/main", self.git("rev-parse", DIRECT_PUSH))
        merge = self.git("rev-parse", MERGE_OVER_DIRECT_PUSH)
        with mock.patch.object(repository, "PENDING_COMMIT_LIMIT", 1):
            self.assertEqual(self.signed(DIRECT_PUSH, merge), (True, "", False))
            self.assert_unverified(self.signed(local, merge), merge)

    def test_a_changed_merge_keeps_the_warning(self):
        forged = self.rewrite(MERGED_BATCH, b"integration batch 2", b"integration batch 3")
        self.assert_unverified(self.signed(f"{MERGED_BATCH}^1", forged), forged)

    def test_an_unsigned_direct_push_under_a_github_merge_keeps_the_warning(self):
        self.assert_unverified(self.signed(f"{DIRECT_PUSH}^", MERGE_OVER_DIRECT_PUSH), DIRECT_PUSH)
        self.assertEqual(self.signed(DIRECT_PUSH, MERGE_OVER_DIRECT_PUSH), (True, "", False))

    def test_a_github_signature_on_a_commit_that_is_not_a_merge_keeps_the_warning(self):
        (self.checkout / ".git/shallow").write_text(MERGED_BATCH + "\n", encoding="utf-8", newline="\n")
        self.assert_unverified(self.signed(DIRECT_PUSH, MERGED_BATCH), MERGED_BATCH)

    def test_a_missing_key_file_keeps_the_warning(self):
        with mock.patch.object(repository, "GITHUB_KEY_FILE", self.base / "absent.asc"):
            self.assert_unverified(self.signed(f"{MERGED_BATCH}^1", MERGED_BATCH), MERGED_BATCH)


if __name__ == "__main__":
    unittest.main()
