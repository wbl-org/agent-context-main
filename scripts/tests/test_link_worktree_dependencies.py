from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import link_worktree_dependencies as links

FAKE_INSTALLER = """\
import pathlib
import sys

# Like a `prepare` lifecycle script, the install needs a repository file beside the package.
if not (pathlib.Path.cwd() / "README.md").is_file():
    sys.exit("README.md is missing: the install ran outside the repository")
folder = pathlib.Path.cwd() / "node_modules"
folder.mkdir(exist_ok=True)
(folder / "installed.txt").write_text("installed", encoding="utf-8")
with open(sys.argv[1], "a", encoding="utf-8") as log:
    log.write(str(pathlib.Path.cwd()) + "\\n")
"""


def run_git(repository: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(f"git {' '.join(arguments)} failed: {completed.stderr}")
    return completed.stdout


class LinkWorktreeDependenciesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="link-deps-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.main = self.base / "main"
        self.worktree = self.base / "worktree"
        self.main.mkdir()
        run_git(self.main, "init", "-q")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "fixture@example.invalid"), ("core.autocrlf", "false")):
            run_git(self.main, "config", key, value)
        (self.main / ".gitignore").write_text("node_modules/\npackage-lock.json\n", encoding="utf-8")
        (self.main / "package.json").write_text('{"dependencies": {"left-pad": "1.3.0"}}\n', encoding="utf-8")
        (self.main / "README.md").write_text("fixture\n", encoding="utf-8")
        (self.main / "tools").mkdir()
        (self.main / "tools" / "package.json").write_text('{"name": "tools"}\n', encoding="utf-8")
        run_git(self.main, "add", "-A")
        run_git(self.main, "commit", "-q", "-m", "chore: fixture")
        (self.main / "package-lock.json").write_text("{}\n", encoding="utf-8")
        self.main_folder = self.main / "node_modules"
        self.main_folder.mkdir()
        (self.main_folder / "kept.txt").write_text("main", encoding="utf-8")
        run_git(self.main, "worktree", "add", "-q", "--detach", str(self.worktree))
        self.worktree_folder = self.worktree / "node_modules"
        self.installer = self.base / "fake_installer.py"
        self.installer.write_text(FAKE_INSTALLER, encoding="utf-8")
        self.install_log = self.base / "install.log"
        self.store_root = self.base / "store"

    def tearDown(self):
        if links.is_link(self.worktree_folder):
            links.remove_link(self.worktree_folder)

    def install_command(self) -> str:
        return " ".join(f'"{part}"' for part in (sys.executable, self.installer, self.install_log))

    def call(self, *arguments: str) -> tuple[int, dict]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            code = links.main([*arguments, "--store-root", str(self.store_root)])
        return code, json.loads(output.getvalue()) if output.getvalue() else {}

    def run_script(self, command: str, *extra: str, code: int = 0, worktree: Path | None = None) -> dict:
        exit_code, report = self.call(command, "--worktree", str(worktree or self.worktree), "--install-command", self.install_command(), *extra)
        self.assertEqual(exit_code, code, json.dumps(report, indent=2))
        return report

    def folder(self, report: dict, package: str = ".") -> dict:
        return next(entry for entry in report["folders"] if entry["package"] == package)

    def entry(self, report: dict, package: str = ".") -> Path:
        return Path(self.folder(report, package)["storeEntry"])

    def installs(self) -> list[str]:
        return self.install_log.read_text(encoding="utf-8").splitlines() if self.install_log.exists() else []

    def add_worktree(self, name: str) -> Path:
        path = self.base / name
        run_git(self.main, "worktree", "add", "-q", "--detach", str(path))
        self.addCleanup(lambda: links.is_link(path / "node_modules") and links.remove_link(path / "node_modules"))
        return path

    def test_git_and_install_timeouts_keep_link_error_contract(self):
        expired = subprocess.TimeoutExpired(["command"], 1)
        with mock.patch.object(links, "run_bounded", side_effect=expired) as runner:
            with self.assertRaisesRegex(links.LinkError, "git status failed"):
                links.git(self.worktree, "status")
            runner.assert_called_once_with(["git", "-C", str(self.worktree), "status"])
        with mock.patch.object(links, "run_bounded", side_effect=expired) as runner:
            with self.assertRaisesRegex(links.LinkError, "failed in .* within 30 minutes.*--install-timeout-minutes` up to 150"):
                links.run_install(self.worktree, self.worktree, self.install_command())
            runner.assert_called_once_with(self.install_command(), shell=True, cwd=self.worktree, timeout=links.INSTALL_TIMEOUT_SECONDS)

    def test_the_install_limit_can_be_raised_below_the_stale_lock_age(self):
        with mock.patch.object(links, "run_bounded", side_effect=links.run_bounded) as runner:
            self.run_script("apply", "--install-timeout-minutes", "90")
        limits = [call.kwargs["timeout"] for call in runner.call_args_list if call.kwargs.get("shell")]
        self.assertEqual(limits, [90 * 60])
        self.assertLess(links.MAX_INSTALL_TIMEOUT_MINUTES * 60, links.STALE_LOCK_SECONDS)
        for minutes in ("0", str(links.MAX_INSTALL_TIMEOUT_MINUTES + 1), "long"):
            with self.subTest(minutes=minutes), self.assertRaises(SystemExit):
                self.call("apply", "--worktree", str(self.worktree), "--install-timeout-minutes", minutes)

    def test_a_folder_inside_the_worktree_is_refused(self):
        with self.assertRaisesRegex(links.LinkError, "name the worktree root"):
            links.main_checkout(self.worktree / "tools")

    def test_plan_decides_without_changing_anything(self):
        report = self.run_script("plan")

        self.assertEqual(Path(report["mainCheckout"]), self.main)
        self.assertEqual(self.folder(report)["decision"], "install-store-then-link")
        self.assertEqual(self.folder(report, "tools")["decision"], "skip")
        self.assertFalse(self.worktree_folder.exists())
        self.assertFalse(self.store_root.exists())
        self.assertEqual(self.installs(), [])

    def test_first_apply_installs_the_store_entry_once_then_links(self):
        report = self.run_script("apply")

        self.assertEqual(self.folder(report)["result"], "installed-store-and-linked")
        store_entry = self.entry(report)
        self.assertTrue(store_entry.is_relative_to(self.store_root))
        self.assertEqual([Path(line) for line in self.installs()], [self.worktree])
        self.assertTrue((store_entry / "node_modules" / "installed.txt").is_file())
        self.assertTrue((store_entry / links.MARKER).is_file())
        self.assertFalse((store_entry / links.LOCK).exists())
        self.assertTrue((store_entry / "package.json").is_file())
        self.assertTrue(links.is_link(self.worktree_folder))
        self.assertTrue((self.worktree_folder / "installed.txt").is_file())
        self.assertEqual(sorted(path.name for path in self.main_folder.iterdir()), ["kept.txt"])

    def test_ignored_lock_file_is_not_part_of_the_fingerprint(self):
        report = self.run_script("plan")

        self.assertEqual(self.folder(report)["manifests"], ["package.json"])

    def test_second_worktree_with_the_same_manifests_links_without_installing(self):
        first = self.run_script("apply")
        other = self.add_worktree("other")

        entry = self.folder(self.run_script("apply", worktree=other))

        self.assertEqual(entry["decision"], "link")
        self.assertEqual(entry["result"], "linked")
        self.assertEqual(entry["storeEntry"], self.folder(first)["storeEntry"])
        self.assertEqual(len(self.installs()), 1)

    def test_already_linked_folder_is_left_unchanged(self):
        self.run_script("apply")

        report = self.run_script("apply")

        self.assertEqual(self.folder(report)["decision"], "already-linked")
        self.assertEqual(self.folder(report)["result"], "unchanged")
        self.assertEqual(len(self.installs()), 1)

    def test_unneeded_package_is_skipped(self):
        shutil.rmtree(self.main_folder)

        report = self.run_script("apply")

        self.assertEqual(self.folder(report)["decision"], "skip")
        self.assertEqual(self.installs(), [])
        self.assertFalse(self.worktree_folder.exists())

    def test_named_package_is_installed_without_a_main_folder(self):
        shutil.rmtree(self.main_folder)

        report = self.run_script("apply", "--only", ".")

        self.assertEqual([entry["package"] for entry in report["folders"]], ["."])
        self.assertEqual(self.folder(report)["result"], "installed-store-and-linked")
        self.assertFalse(self.main_folder.exists())

    def test_manifest_change_relinks_to_a_new_entry(self):
        first = self.run_script("apply")
        (self.worktree / "package.json").write_text('{"dependencies": {"left-pad": "1.3.0", "is-odd": "3.0.1"}}\n', encoding="utf-8")

        entry = self.folder(self.run_script("apply"))

        self.assertEqual(entry["decision"], "relink")
        self.assertEqual(entry["result"], "installed-store-and-relinked")
        self.assertNotEqual(entry["storeEntry"], self.folder(first)["storeEntry"])
        self.assertTrue(links.points_to(self.worktree_folder, Path(entry["storeEntry"]) / "node_modules"))
        self.assertTrue((self.entry(first) / "node_modules" / "installed.txt").is_file())

    def test_link_to_the_main_checkout_is_relinked_to_the_store(self):
        links.create_link(self.worktree_folder, self.main_folder)

        report = self.run_script("apply")

        self.assertEqual(self.folder(report)["decision"], "relink")
        self.assertTrue(links.points_to(self.worktree_folder, self.entry(report) / "node_modules"))
        self.assertEqual(sorted(path.name for path in self.main_folder.iterdir()), ["kept.txt"])

    def test_own_installed_folder_is_replaced_by_the_link(self):
        self.worktree_folder.mkdir()
        (self.worktree_folder / "own.txt").write_text("worktree", encoding="utf-8")

        entry = self.folder(self.run_script("apply"))

        self.assertEqual(entry["decision"], "replace-own-folder")
        self.assertEqual(entry["result"], "installed-store-and-replaced-and-linked")
        self.assertTrue(links.is_link(self.worktree_folder))
        self.assertEqual([path.name for path in self.worktree.iterdir() if path.name.startswith("node_modules.")], [])

    def test_own_folder_deletion_never_follows_a_link_inside_it(self):
        self.worktree_folder.mkdir()
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "kept.txt").write_text("outside", encoding="utf-8")
        links.create_link(self.worktree_folder / "linked", outside)

        self.run_script("apply")

        self.assertEqual((outside / "kept.txt").read_text(encoding="utf-8"), "outside")

    def test_entry_being_installed_by_another_process_is_blocked(self):
        store_entry = self.entry(self.run_script("plan"))
        store_entry.mkdir(parents=True)
        (store_entry / links.LOCK).write_text("{}", encoding="utf-8")

        report = self.run_script("apply", code=1)

        self.assertEqual(self.folder(report)["decision"], "blocked")
        self.assertEqual(self.installs(), [])
        self.assertFalse(self.worktree_folder.exists())

    def test_incomplete_entry_without_a_live_lock_is_reinstalled(self):
        store_entry = self.entry(self.run_script("plan"))
        (store_entry / "node_modules").mkdir(parents=True)
        (store_entry / "node_modules" / "partial.txt").write_text("partial", encoding="utf-8")

        report = self.run_script("apply")

        self.assertEqual(self.folder(report)["result"], "installed-store-and-linked")
        self.assertFalse((store_entry / "node_modules" / "partial.txt").exists())

    def held_entry(self) -> Path:
        store_entry = self.entry(self.run_script("plan"))
        (store_entry / "node_modules").mkdir(parents=True)
        (store_entry / "node_modules" / "binding.node").write_text("loaded", encoding="utf-8")
        return store_entry

    @contextlib.contextmanager
    def holding(self, *entries: Path):
        delete_tree = links.delete_tree

        def held(path: Path, root: Path) -> None:
            if path.parent in entries:
                raise PermissionError(errno.EACCES, "Access denied", str(path / "binding.node"))
            delete_tree(path, root)

        with mock.patch.object(links, "delete_tree", held):
            yield

    def test_held_incomplete_entry_installs_into_a_sibling_entry(self):
        store_entry = self.held_entry()
        sibling = store_entry.with_name(store_entry.name + "+1")

        with self.holding(store_entry):
            report = self.run_script("apply")

        self.assertEqual(self.folder(report)["result"], "installed-store-and-linked")
        self.assertEqual(self.entry(report), sibling)
        self.assertTrue(links.points_to(self.worktree_folder, sibling / "node_modules"))
        self.assertTrue((self.worktree_folder / "installed.txt").is_file())
        self.assertTrue((store_entry / "node_modules" / "binding.node").is_file())
        self.assertFalse((store_entry / links.LOCK).exists())
        self.assertFalse((sibling / links.LOCK).exists())

    def test_next_worktree_links_to_the_complete_sibling_without_installing(self):
        store_entry = self.held_entry()
        with self.holding(store_entry):
            self.run_script("apply")
        other = self.add_worktree("other")

        report = self.run_script("apply", "--only", ".", worktree=other)

        sibling = store_entry.with_name(store_entry.name + "+1")
        self.assertEqual(self.folder(report)["decision"], "link")
        self.assertEqual(self.entry(report), sibling)
        self.assertTrue(links.points_to(other / "node_modules", sibling / "node_modules"))
        self.assertEqual(len(self.installs()), 1)

    def test_every_held_entry_fails_and_names_them(self):
        store_entry = self.held_entry()
        candidates = links.entry_candidates(store_entry)
        for sibling in candidates[1:]:
            (sibling / "node_modules").mkdir(parents=True)

        with self.holding(*candidates):
            report = self.run_script("apply", code=1)

        entry = self.folder(report)
        self.assertEqual(entry["result"], "failed")
        self.assertIn(store_entry.name + ":", entry["error"])
        self.assertIn(candidates[-1].name + ":", entry["error"])
        self.assertEqual(self.installs(), [])
        self.assertFalse(os.path.lexists(self.worktree_folder))
        self.assertTrue(all(not (candidate / links.LOCK).exists() for candidate in candidates))

    def test_locked_sibling_is_passed_over_for_the_next_one(self):
        store_entry = self.held_entry()
        sibling = store_entry.with_name(store_entry.name + "+1")
        sibling.mkdir()
        (sibling / links.LOCK).write_text("{}", encoding="utf-8")

        with self.holding(store_entry):
            report = self.run_script("apply")

        self.assertEqual(self.entry(report), store_entry.with_name(store_entry.name + "+2"))
        self.assertTrue((sibling / links.LOCK).is_file())
        self.assertTrue(links.points_to(self.worktree_folder, self.entry(report) / "node_modules"))

    def test_store_purges_an_unreferenced_sibling_entry(self):
        store_entry = self.held_entry()
        with self.holding(store_entry):
            self.run_script("apply")
        links.remove_link(self.worktree_folder)
        sibling = store_entry.with_name(store_entry.name + "+1")

        code, report = self.call("store", "--repository", str(self.main), "--apply", "--min-age-hours", "0")

        self.assertEqual(code, 0)
        decisions = {Path(row["entry"]).name: row["decision"] for row in report["entries"]}
        self.assertEqual(decisions, {store_entry.name: "purge", sibling.name: "purge"})
        self.assertFalse(store_entry.exists())
        self.assertFalse(sibling.exists())

    def lock_entry(self, lock_age=None, guard_age=None) -> Path:
        store_entry = self.base / "entry"
        store_entry.mkdir()
        for name, age in ((links.LOCK, lock_age), (links.TAKEOVER, guard_age)):
            if age is not None:
                (store_entry / name).write_text("{}", encoding="utf-8")
                stamp = time.time() - age
                os.utime(store_entry / name, (stamp, stamp))
        return store_entry

    def test_stale_lock_is_taken_over(self):
        store_entry = self.lock_entry(lock_age=links.STALE_LOCK_SECONDS + 60)

        links.take_lock(store_entry)

        self.assertLess(links.lock_age(store_entry), 60)
        self.assertFalse((store_entry / links.TAKEOVER).exists())

    def test_stale_lock_is_kept_while_another_process_takes_it_over(self):
        store_entry = self.lock_entry(lock_age=links.STALE_LOCK_SECONDS + 60, guard_age=0)

        with self.assertRaises(links.LinkError):
            links.take_lock(store_entry)

        self.assertGreater(links.lock_age(store_entry), links.STALE_LOCK_SECONDS)
        self.assertTrue((store_entry / links.TAKEOVER).exists())

    def test_takeover_keeps_a_lock_replaced_meanwhile(self):
        store_entry = self.lock_entry(lock_age=0)

        self.assertTrue(links.replace_stale_lock(store_entry))

        self.assertTrue((store_entry / links.LOCK).exists())
        self.assertFalse((store_entry / links.TAKEOVER).exists())

    def test_guard_left_by_a_dead_process_is_replaced(self):
        store_entry = self.lock_entry(lock_age=links.STALE_LOCK_SECONDS + 60, guard_age=links.STALE_TAKEOVER_SECONDS + 60)

        links.take_lock(store_entry)

        self.assertLess(links.lock_age(store_entry), 60)
        self.assertFalse((store_entry / links.TAKEOVER).exists())

    def test_guard_replaced_while_held_is_kept(self):
        store_entry = self.lock_entry(lock_age=links.STALE_LOCK_SECONDS + 60)
        guard = store_entry / links.TAKEOVER
        real_age = links.lock_age

        def another_process_takes_the_guard(entry):
            guard.write_text("other", encoding="utf-8")
            return real_age(entry)

        with mock.patch.object(links, "lock_age", side_effect=another_process_takes_the_guard):
            self.assertTrue(links.replace_stale_lock(store_entry))

        self.assertEqual(guard.read_text(encoding="utf-8"), "other")

    def test_stale_guard_replaced_before_its_deletion_is_kept(self):
        store_entry = self.lock_entry(lock_age=links.STALE_LOCK_SECONDS + 60, guard_age=links.STALE_TAKEOVER_SECONDS + 60)
        guard = store_entry / links.TAKEOVER
        real_token = links.guard_token
        reads = []

        def replaced_before_the_deletion(path):
            if reads:
                guard.write_text("fresh", encoding="utf-8")
            reads.append(path)
            return real_token(path)

        with mock.patch.object(links, "guard_token", side_effect=replaced_before_the_deletion):
            self.assertTrue(links.replace_stale_lock(store_entry))

        self.assertEqual(guard.read_text(encoding="utf-8"), "fresh")

    def test_stale_guard_with_a_corrupt_token_is_replaced(self):
        store_entry = self.lock_entry(lock_age=links.STALE_LOCK_SECONDS + 60, guard_age=links.STALE_TAKEOVER_SECONDS + 60)
        guard = store_entry / links.TAKEOVER
        stamp = guard.stat().st_mtime
        guard.write_bytes(b"\xff\xfe")
        os.utime(guard, (stamp, stamp))

        links.take_lock(store_entry)

        self.assertLess(links.lock_age(store_entry), 60)
        self.assertFalse(guard.exists())

    def test_fresh_guard_is_not_read(self):
        store_entry = self.lock_entry(lock_age=links.STALE_LOCK_SECONDS + 60, guard_age=0)

        with mock.patch.object(links, "guard_token") as read:
            self.assertFalse(links.replace_stale_lock(store_entry))

        read.assert_not_called()

    def test_stale_guard_refreshed_during_its_read_is_kept(self):
        store_entry = self.lock_entry(lock_age=links.STALE_LOCK_SECONDS + 60, guard_age=links.STALE_TAKEOVER_SECONDS + 60)
        guard = store_entry / links.TAKEOVER
        real_token = links.guard_token

        def refreshed_during_the_read(path):
            token = real_token(path)
            guard.write_text("fresh", encoding="utf-8")
            return token

        with mock.patch.object(links, "guard_token", side_effect=refreshed_during_the_read):
            self.assertFalse(links.replace_stale_lock(store_entry))

        self.assertEqual(guard.read_text(encoding="utf-8"), "fresh")

    def test_guard_read_by_another_process_is_deleted_once_free(self):
        guard = self.base / links.TAKEOVER
        guard.write_text("mine", encoding="utf-8")
        real_unlink = Path.unlink
        failures = [PermissionError(32, "in use"), PermissionError(32, "in use")]

        def held_twice(path, *args, **kwargs):
            if failures:
                raise failures.pop()
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", held_twice), mock.patch.object(links.time, "sleep"):
            links.delete_guard(guard, "mine")

        self.assertFalse(guard.exists())

    def test_guard_unreadable_for_a_moment_is_deleted_once_readable(self):
        guard = self.base / links.TAKEOVER
        guard.write_text("mine", encoding="utf-8")
        real_token = links.guard_token
        reads = [None, None]

        def unreadable_twice(path):
            return reads.pop() if reads else real_token(path)

        with mock.patch.object(links, "guard_token", side_effect=unreadable_twice), mock.patch.object(links.time, "sleep"):
            links.delete_guard(guard, "mine")

        self.assertFalse(guard.exists())

    def test_guard_that_stays_unreadable_is_left_in_place(self):
        guard = self.base / links.TAKEOVER
        guard.write_text("mine", encoding="utf-8")

        with mock.patch.object(links, "guard_token", return_value=None) as read, mock.patch.object(links.time, "sleep"):
            links.delete_guard(guard, "mine")

        self.assertTrue(guard.exists())
        self.assertEqual(read.call_count, links.GUARD_DELETE_ATTEMPTS)

    def test_stale_guard_held_through_its_first_deletion_is_taken_over(self):
        store_entry = self.lock_entry(lock_age=links.STALE_LOCK_SECONDS + 60, guard_age=links.STALE_TAKEOVER_SECONDS + 60)
        real_unlink = Path.unlink
        refusals = [PermissionError(32, "in use")] * links.GUARD_DELETE_ATTEMPTS

        def held_once(path, *args, **kwargs):
            if path.name == links.TAKEOVER and refusals:
                raise refusals.pop()
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", held_once), mock.patch.object(links.time, "sleep"):
            links.take_lock(store_entry)

        self.assertLess(links.lock_age(store_entry), 60)
        self.assertFalse((store_entry / links.TAKEOVER).exists())

    def test_unreadable_stale_guard_is_not_taken_over(self):
        store_entry = self.lock_entry(lock_age=links.STALE_LOCK_SECONDS + 60, guard_age=links.STALE_TAKEOVER_SECONDS + 60)

        with mock.patch.object(links, "guard_token", return_value=None):
            self.assertFalse(links.replace_stale_lock(store_entry))

        self.assertTrue((store_entry / links.TAKEOVER).exists())
        self.assertTrue((store_entry / links.LOCK).exists())

    def test_guard_held_by_another_process_never_fails_the_takeover(self):
        store_entry = self.lock_entry(lock_age=links.STALE_LOCK_SECONDS + 60)
        real_unlink = Path.unlink

        def guard_held(path, *args, **kwargs):
            if path.name == links.TAKEOVER:
                raise PermissionError(32, "in use")
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", guard_held), mock.patch.object(links.time, "sleep"):
            self.assertTrue(links.replace_stale_lock(store_entry))

        self.assertFalse((store_entry / links.LOCK).exists())
        self.assertTrue((store_entry / links.TAKEOVER).exists())

    def test_remove_link_refuses_a_real_directory(self):
        real = self.base / "real"
        real.mkdir()
        (real / "kept.txt").write_text("real", encoding="utf-8")

        with self.assertRaises(links.InstallRefused):
            links.remove_link(real)

        self.assertEqual((real / "kept.txt").read_text(encoding="utf-8"), "real")

    def test_workspaces_block_every_install(self):
        (self.worktree / "package.json").write_text('{"workspaces": ["tools"], "dependencies": {"left-pad": "1.3.0"}}\n', encoding="utf-8")

        entry = self.folder(self.run_script("apply", code=1))

        self.assertEqual(entry["decision"], "blocked")
        self.assertIn("workspaces", entry["reason"])
        self.assertEqual(self.installs(), [])
        self.assertFalse(self.worktree_folder.exists())

    def test_a_pnpm_workspace_blocks_every_install(self):
        (self.worktree / "pnpm-workspace.yaml").write_text("packages:\n  - tools\n", encoding="utf-8")
        run_git(self.worktree, "add", "pnpm-workspace.yaml")

        entry = self.folder(self.run_script("apply", code=1))

        self.assertEqual(entry["decision"], "blocked")
        self.assertIn("pnpm-workspace.yaml", entry["reason"])
        self.assertEqual(self.installs(), [])
        self.assertFalse(self.worktree_folder.exists())

    def test_a_pnpm_settings_file_without_packages_blocks_nothing(self):
        (self.worktree / "pnpm-workspace.yaml").write_text("onlyBuiltDependencies:\n  - esbuild\n", encoding="utf-8")
        run_git(self.worktree, "add", "pnpm-workspace.yaml")

        entry = self.folder(self.run_script("plan"))

        self.assertNotEqual(entry["decision"], "blocked")

    def pnpm_package(self, settings: str) -> None:
        (self.worktree / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
        (self.worktree / "pnpm-workspace.yaml").write_text(settings, encoding="utf-8")
        run_git(self.worktree, "add", "pnpm-lock.yaml", "pnpm-workspace.yaml")

    def test_pnpm_settings_are_part_of_the_store_entry(self):
        self.pnpm_package("onlyBuiltDependencies:\n  - esbuild\n")

        first = self.entry(self.run_script("apply"))
        self.assertEqual((first / "pnpm-workspace.yaml").read_text(encoding="utf-8"), "onlyBuiltDependencies:\n  - esbuild\n")
        (self.worktree / "pnpm-workspace.yaml").write_text("nodeLinker: hoisted\n", encoding="utf-8")

        self.assertNotEqual(self.entry(self.run_script("plan")), first)

    def test_pnpm_settings_naming_local_files_block(self):
        for settings in (
            "overrides:\n  shared: file:../shared\n",
            "patchedDependencies:\n  a: patches/a.patch\n",
            "overrides:\n  shared: '../shared'\n",
            "overrides: {shared: vendor/shared.tgz}\n",
            "pnpmfile: hooks.cjs\n",
            'overrides: {"shared":"file:../shared"}\n',
            "overrides:\n  shared: &local file:../shared\n",
            "storeDir: //server/share/store\n",
            "nodeOptions: --require=D:/hooks/x.js\n",
            "overrides:\n  a: vendor/k=v/x\n",
            "overrides:\n  a: vendor/bobs's/x\n",
            "vendor/: 1\n",
            "overrides:\n  a: FILE://server/share\n",
        ):
            with self.subTest(settings):
                self.pnpm_package(settings)

                entry = self.folder(self.run_script("plan", code=1))

                self.assertEqual(entry["decision"], "blocked")
                self.assertIn("pnpm-workspace.yaml", entry["reason"])

    def test_pnpm_settings_with_urls_and_comments_block_nothing(self):
        self.pnpm_package("# see https://pnpm.io/settings, not file: or patchedDependencies\nregistry: https://registry.npmjs.org/\nsymlink: false\n\"//registry.example/:_authToken\": token\n")

        self.assertNotEqual(self.folder(self.run_script("plan"))["decision"], "blocked")

    def test_the_nearest_pnpm_settings_at_or_above_a_package_are_read(self):
        tracked = {"pnpm-workspace.yaml", "apps/pnpm-workspace.yaml"}

        self.assertEqual(links.pnpm_settings("apps/web", tracked), "apps/pnpm-workspace.yaml")
        self.assertEqual(links.pnpm_settings("tools", tracked), "pnpm-workspace.yaml")
        self.assertIsNone(links.pnpm_settings("tools", set()))

    def test_a_local_path_dependency_blocks_every_install(self):
        cases = [(spec, {"devDependencies": {"shared": spec}}) for spec in (
            "file:../shared", "link:./lib", "../shared", "portal:../shared", "/opt/shared", "~/shared", "C:\\shared",
            "shared-1.0.0.tgz", "vendor/libs/shared", ".yalc/shared", "shared/",
        )]
        cases += [
            ("overrides", {"overrides": {"shared": "file:../shared"}}),
            ("resolutions", {"resolutions": {"shared": "file:../shared"}}),
            ("pnpm.overrides", {"pnpm": {"overrides": {"shared": "file:../shared"}}}),
            ("nested overrides", {"overrides": {"left-pad": {"shared": "file:../shared"}}}),
        ]
        for case, fragment in cases:
            with self.subTest(case=case):
                manifest = {"dependencies": {"left-pad": "~1.3.0"}, **fragment}
                (self.worktree / "package.json").write_text(json.dumps(manifest) + "\n", encoding="utf-8")

                entry = self.folder(self.run_script("apply", code=1))

                self.assertEqual(entry["decision"], "blocked")
                self.assertIn("takes shared from a local path", entry["reason"])
                self.assertEqual(self.installs(), [])
                self.assertFalse(self.worktree_folder.exists())

    def test_a_registry_git_or_url_dependency_is_not_local(self):
        specs = ("~1.3.0", "latest", "user/repo", "user/repo#v1.0.0", "github:user/repo", "npm:@scope/pkg@1",
                 "https://example.com/pkg-1.0.0.tgz", "git+ssh://git@example.com/user/repo.git", "@scope/pkg")
        manifest = self.worktree / "package.json"
        manifest.write_text(json.dumps({"dependencies": {f"dep{index}": spec for index, spec in enumerate(specs)}}), encoding="utf-8")

        self.assertEqual(links.local_dependencies(manifest), [])

    @unittest.skipUnless(os.name == "nt", "junctions are Windows only")
    def test_a_link_path_with_cmd_metacharacters_is_created_and_removed_literally(self):
        target = self.worktree / "real & target"
        target.mkdir()
        link = self.worktree / "link & ^ %PATH%"

        links.create_link(link, target)
        self.assertTrue(links.points_to(link, target))
        links.remove_link(link)

        self.assertFalse(os.path.lexists(link))
        self.assertTrue(target.is_dir())

    def test_install_through_a_link_is_refused(self):
        links.create_link(self.worktree_folder, self.main_folder)

        with self.assertRaises(links.InstallRefused):
            links.run_install(self.worktree, self.worktree, self.install_command())

        self.assertEqual(self.installs(), [])
        self.assertEqual(sorted(path.name for path in self.main_folder.iterdir()), ["kept.txt"])

    def test_store_purges_only_unreferenced_entries(self):
        kept = self.entry(self.run_script("apply"))
        unrelated = kept.parent / "unrelated"
        unrelated.mkdir()
        (unrelated / "keep.txt").write_text("unrelated", encoding="utf-8")
        other = self.add_worktree("other")
        (other / "package.json").write_text('{"dependencies": {"is-even": "1.0.0"}}\n', encoding="utf-8")
        self.run_script("apply", worktree=other)
        links.remove_link(other / "node_modules")

        code, report = self.call("store", "--repository", str(self.main), "--apply", "--min-age-hours", "0")

        self.assertEqual(code, 0)
        decisions = {Path(row["entry"]).name: row["decision"] for row in report["entries"]}
        self.assertEqual(decisions[kept.name], "keep")
        self.assertEqual(sorted(decisions.values()), ["keep", "purge"])
        self.assertIn(kept.name, [path.name for path in kept.parent.iterdir() if path.is_dir()])
        self.assertTrue((self.worktree_folder / "installed.txt").is_file())
        self.assertTrue((unrelated / "keep.txt").is_file())

    def test_store_lock_blocks_scan_and_apply_until_released(self):
        report = self.run_script("apply")
        store_entry = self.entry(report)
        links.remove_link(self.worktree_folder)

        with links.store_write_lock(self.store_root, store_entry.parent):
            with self.assertRaises(links.StoreBusy):
                links.build_store_report([self.main], self.store_root, True, 0)
            with self.assertRaises(links.StoreBusy):
                links.build_report("apply", self.worktree, [], None, self.store_root)
            self.assertTrue(store_entry.is_dir())

        purge = links.build_store_report([self.main], self.store_root, True, 0)
        row = next(item for item in purge["entries"] if item["entry"] == str(store_entry))
        self.assertEqual(row["result"], "purged")
        self.assertFalse(store_entry.exists())

    def test_missing_contents_marker_reinstalls_and_legacy_metadata_reuses(self):
        report = self.run_script("apply")
        store_entry = self.entry(report)
        (store_entry / links.DEPENDENCY_FOLDER / links.CONTENTS_MARKER).unlink()
        install_count = len(self.installs())

        retried = self.run_script("apply")
        self.assertTrue((store_entry / links.DEPENDENCY_FOLDER / links.CONTENTS_MARKER).is_file())
        self.assertTrue(links.is_link(self.worktree_folder))
        self.assertGreater(len(self.installs()), install_count)
        self.assertEqual(self.folder(retried)["result"], "installed-store-and-relinked")

        metadata = json.loads((store_entry / links.MARKER).read_text(encoding="utf-8"))
        metadata.pop("contentsMarker", None)
        (store_entry / links.MARKER).write_text(json.dumps(metadata), encoding="utf-8")
        links.remove_link(self.worktree_folder)
        install_count = len(self.installs())
        reused = self.run_script("apply")
        self.assertTrue(links.is_link(self.worktree_folder))
        self.assertEqual(len(self.installs()), install_count)
        self.assertEqual(self.folder(reused)["result"], "linked")

    def test_missing_worktree_with_missing_parent_keeps_entries_unverified(self):
        report = self.run_script("apply")
        store_entry = self.entry(report)
        missing = self.base / "missing-parent" / "worktree"
        removed = self.base / "removed-worktree"
        with mock.patch.object(links, "worktree_paths", return_value=[missing, removed]):
            result = links.build_store_report([self.main], self.store_root, True, 0)
        row = next(item for item in result["entries"] if item["entry"] == str(store_entry))
        self.assertEqual(row["decision"], "keep-unverified")
        self.assertEqual(set(row["unreadable"]), {str(missing), str(removed)})

    def test_ignored_nested_link_keeps_entry(self):
        report = self.run_script("apply")
        store_entry = self.entry(report)
        links.remove_link(self.worktree_folder)
        exclude = self.main / run_git(self.main, "rev-parse", "--git-path", "info/exclude").strip()
        exclude.write_text(exclude.read_text(encoding="utf-8") + "hidden/\n", encoding="utf-8")
        nested = self.worktree / "hidden" / "nested" / "node_modules"
        nested.parent.mkdir(parents=True)
        links.create_link(nested, store_entry / "node_modules")
        self.addCleanup(links.remove_link, nested)

        result = links.build_store_report([self.main], self.store_root, True, 0)
        row = next(item for item in result["entries"] if item["entry"] == str(store_entry))
        self.assertEqual(row["decision"], "keep")
        self.assertIn(str(nested), row["linkedBy"])

    def test_npm_install_never_reads_an_ignored_lock(self):
        (self.worktree / "package-lock.json").write_text("{}\n", encoding="utf-8")

        code, report = self.call("plan", "--worktree", str(self.worktree))

        self.assertEqual(code, 0, json.dumps(report, indent=2))
        self.assertIn("--no-package-lock", self.folder(report)["installCommand"].split())

    def test_an_install_linking_to_another_store_entry_is_never_complete(self):
        other = self.entry(self.run_script("plan")).parent / "root-0000000000000000" / "node_modules" / "left-pad"
        other.mkdir(parents=True)
        elsewhere = self.store_root / "another-repository" / "root-0000000000000000" / "node_modules" / "left-pad"
        elsewhere.mkdir(parents=True)
        for name, target in (("left-pad", other), ("@scope/left-pad", other), ("left-pad", elsewhere)):
            with self.subTest(name=name, target=target):
                self.installer.write_text(
                    "import pathlib, sys\n"
                    f"sys.path.insert(0, {str(Path(links.__file__).parent)!r})\n"
                    "import link_worktree_dependencies as links\n"
                    f"link = pathlib.Path('node_modules', {name!r})\n"
                    "link.parent.mkdir(parents=True, exist_ok=True)\n"
                    f"links.create_link(link, pathlib.Path({str(target)!r}))\n", encoding="utf-8")

                entry = self.folder(self.run_script("apply", code=1))

                self.assertEqual(entry["result"], "failed")
                self.assertIn("outside its store entry", entry["error"])
                self.assertFalse((Path(entry["storeEntry"]) / links.MARKER).exists())
                self.assertFalse(links.is_link(self.worktree_folder))
                self.assertTrue(target.is_dir())

    def test_failed_install_gives_the_worktree_its_own_folder_back(self):
        self.worktree_folder.mkdir()
        (self.worktree_folder / "own.txt").write_text("worktree", encoding="utf-8")
        (self.worktree / "README.md").unlink()

        entry = self.folder(self.run_script("apply", code=1))

        self.assertEqual(entry["result"], "failed")
        self.assertFalse(links.is_link(self.worktree_folder))
        self.assertEqual((self.worktree_folder / "own.txt").read_text(encoding="utf-8"), "worktree")
        self.assertFalse((self.entry({"folders": [entry]}) / links.LOCK).exists())

    def test_store_counts_the_links_of_every_clone_sharing_the_store_folder(self):
        clone = self.base / "clone" / "main"
        run_git(self.base, "clone", "-q", str(self.main), str(clone))
        clone_worktree = self.base / "clone-worktree"
        run_git(clone, "worktree", "add", "-q", "--detach", str(clone_worktree))
        self.addCleanup(lambda: links.is_link(clone_worktree / "node_modules") and links.remove_link(clone_worktree / "node_modules"))
        store_entry = self.entry(self.run_script("apply", "--only", ".", worktree=clone_worktree))
        self.assertTrue(links.is_link(clone_worktree / "node_modules"))
        self.assertEqual(Path(self.run_script("plan")["store"]), store_entry.parent)

        for named in ([self.main, clone], [self.main]):
            arguments = [item for checkout in named for item in ("--repository", str(checkout))]
            _code, report = self.call("store", *arguments, "--apply", "--min-age-hours", "0")

            self.assertEqual([row["decision"] for row in report["entries"]], ["keep"])
            self.assertTrue(any(links.same_path(path, clone) for path in report["checkouts"]))
            self.assertTrue(store_entry.is_dir())

    def test_failed_relink_keeps_the_working_link(self):
        links.create_link(self.worktree_folder, self.main_folder)
        (self.worktree / "README.md").unlink()

        entry = self.folder(self.run_script("apply", code=1))

        self.assertEqual(entry["result"], "failed")
        self.assertTrue(links.points_to(self.worktree_folder, self.main_folder))

    def test_failed_relink_deletes_a_partial_install_and_keeps_the_working_link(self):
        links.create_link(self.worktree_folder, self.main_folder)
        failing = self.base / "partial_installer.py"
        failing.write_text("import os, sys\nos.makedirs('node_modules', exist_ok=True)\nopen(os.path.join('node_modules', 'partial.txt'), 'w').close()\nsys.exit(1)\n", encoding="utf-8")

        entry = self.folder(self.run_script("apply", "--install-command", f'"{sys.executable}" "{failing}"', code=1))

        self.assertEqual(entry["result"], "failed")
        self.assertTrue(links.points_to(self.worktree_folder, self.main_folder))
        self.assertEqual(sorted(path.name for path in self.main_folder.iterdir()), ["kept.txt"])

    def test_store_counts_a_link_in_an_untracked_folder(self):
        store_entry = self.entry(self.run_script("apply"))
        links.remove_link(self.worktree_folder)
        (self.worktree / "extra").mkdir()
        links.create_link(self.worktree / "extra" / "node_modules", store_entry / "node_modules")
        self.addCleanup(links.remove_link, self.worktree / "extra" / "node_modules")

        _code, report = self.call("store", "--repository", str(self.main), "--apply", "--min-age-hours", "0")

        self.assertEqual([row["decision"] for row in report["entries"]], ["keep"])

    def test_store_keeps_recent_entries(self):
        store_entry = self.entry(self.run_script("apply"))
        links.remove_link(self.worktree_folder)

        _code, report = self.call("store", "--repository", str(self.main), "--apply")

        self.assertEqual(report["entries"][0]["decision"], "keep-recent")
        self.assertTrue(store_entry.is_dir())

    def test_main_checkout_is_refused_as_worktree(self):
        code, _report = self.call("plan", "--worktree", str(self.main))

        self.assertEqual(code, 2)


SOLUTION = """\
Microsoft Visual Studio Solution File, Format Version 12.00
Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Core", "Core\\Core.csproj", "{11111111-1111-1111-1111-111111111111}"
EndProject
Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Web", "web\\Web.csproj", "{22222222-2222-2222-2222-222222222222}"
EndProject
Project("{2150E333-8FDC-42A3-9474-1A3956D46DE8}") = "Docs", "Docs", "{33333333-3333-3333-3333-333333333333}"
EndProject
"""

FAKE_RESTORER = """\
import pathlib
import sys

folder = pathlib.Path.cwd() / "packages" / "C.3.0.0"
folder.mkdir(parents=True)
(folder / "restored.txt").write_text("restored", encoding="utf-8")
with open(sys.argv[1], "a", encoding="utf-8") as log:
    log.write(str(pathlib.Path.cwd()) + "\\n")
"""


def packages_config(*packages: tuple[str, str]) -> str:
    lines = "".join(f'  <package id="{identifier}" version="{version}" targetFramework="net48" />\n' for identifier, version in packages)
    return f'<?xml version="1.0" encoding="utf-8"?>\n<packages>\n{lines}</packages>\n'


class NuGetPackagesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="link-nuget-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.main = self.base / "main"
        self.worktree = self.base / "worktree"
        self.store_root = self.base / "store"
        self.install_log = self.base / "restore.log"
        source = self.main / "src"
        for folder in ("Core", "Web", "Tools"):
            (source / folder).mkdir(parents=True)
        run_git(self.main, "init", "-q")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "fixture@example.invalid"), ("core.autocrlf", "false")):
            run_git(self.main, "config", key, value)
        (self.main / ".gitignore").write_text("packages/\n", encoding="utf-8")
        (source / "App.sln").write_text(SOLUTION, encoding="utf-8")
        (source / "Core" / "packages.config").write_text(packages_config(("A", "1.0.0"), ("B", "2.0.0")), encoding="utf-8")
        (source / "Web" / "packages.Web.config").write_text(packages_config(("b", "2.0.0"), ("C", "3.0.0")), encoding="utf-8")
        (source / "Web" / "packages.config").write_text(packages_config(("Shadowed", "9.9.9")), encoding="utf-8")
        (source / "Tools" / "packages.config").write_text(packages_config(("NotInSolution", "1.0.0")), encoding="utf-8")
        run_git(self.main, "add", "-A")
        run_git(self.main, "commit", "-q", "-m", "chore: fixture")
        self.main_packages = source / "packages"
        for name in ("A.1.0.0", "B.2.0.0", "C.3.0.0", "Old.0.1.0"):
            (self.main_packages / name / "lib").mkdir(parents=True)
            (self.main_packages / name / "lib" / "assembly.dll").write_text(name, encoding="utf-8")
        run_git(self.main, "worktree", "add", "-q", "--detach", str(self.worktree))
        self.worktree_packages = self.worktree / "src" / "packages"
        self.addCleanup(lambda: links.is_link(self.worktree_packages) and links.remove_link(self.worktree_packages))
        self.restorer = self.base / "fake_restorer.py"
        self.restorer.write_text(FAKE_RESTORER, encoding="utf-8")

    def call(self, *arguments: str, worktree: Path | None = None, code: int = 0) -> dict:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            exit_code = links.main([arguments[0], "--worktree", str(worktree or self.worktree), *arguments[1:], "--store-root", str(self.store_root)])
        report = json.loads(output.getvalue()) if output.getvalue() else {}
        self.assertEqual(exit_code, code, json.dumps(report, indent=2))
        return report

    def nuget(self, report: dict) -> dict:
        return next(entry for entry in report["folders"] if entry["kind"] == "nuget")

    def restore_command(self) -> str:
        return " ".join(f'"{part}"' for part in (sys.executable, self.restorer, self.install_log))

    def test_plan_lists_the_packages_of_the_solution_projects_without_changing_anything(self):
        entry = self.nuget(self.call("plan"))

        self.assertEqual(entry["package"], "src")
        self.assertEqual(entry["folder"], "src/packages")
        self.assertEqual(entry["decision"], "install-store-then-link")
        self.assertEqual(entry["packages"], ["A.1.0.0", "B.2.0.0", "C.3.0.0"])
        self.assertEqual(entry["packagesConfigs"], ["src/Core/packages.config", "src/Web/packages.Web.config"])
        self.assertEqual(Path(entry["copySource"]), self.main_packages)
        self.assertTrue(Path(entry["storeEntry"]).name.startswith(links.NUGET_ENTRY_PREFIX + "src-"))
        self.assertFalse(os.path.lexists(self.worktree_packages))
        self.assertFalse(self.store_root.exists())

    def test_apply_copies_only_the_listed_packages_then_links(self):
        entry = self.nuget(self.call("apply"))

        self.assertEqual(entry["result"], "installed-store-and-linked")
        store_packages = Path(entry["storeEntry"]) / "packages"
        self.assertEqual(sorted(path.name for path in store_packages.iterdir()), [links.CONTENTS_MARKER, "A.1.0.0", "B.2.0.0", "C.3.0.0"])
        self.assertTrue(links.is_link(self.worktree_packages))
        self.assertEqual((self.worktree_packages / "C.3.0.0" / "lib" / "assembly.dll").read_text(encoding="utf-8"), "C.3.0.0")
        marker = json.loads((Path(entry["storeEntry"]) / links.MARKER).read_text(encoding="utf-8"))
        self.assertEqual(marker["folder"], "packages")
        self.assertEqual(marker["packages"], ["A.1.0.0", "B.2.0.0", "C.3.0.0"])
        self.assertEqual(sorted(path.name for path in self.main_packages.iterdir()), ["A.1.0.0", "B.2.0.0", "C.3.0.0", "Old.0.1.0"])

    def test_held_entry_copies_the_packages_into_a_sibling_entry(self):
        store_entry = Path(self.nuget(self.call("plan"))["storeEntry"])
        (store_entry / "packages" / "A.1.0.0").mkdir(parents=True)
        delete_tree = links.delete_tree

        def held(path: Path, root: Path) -> None:
            if path.parent == store_entry:
                raise PermissionError(errno.EACCES, "Access denied", str(path))
            delete_tree(path, root)

        with mock.patch.object(links, "delete_tree", held):
            entry = self.nuget(self.call("apply"))

        sibling = store_entry.with_name(store_entry.name + "+1")
        self.assertEqual(entry["result"], "installed-store-and-linked")
        self.assertEqual(Path(entry["storeEntry"]), sibling)
        self.assertEqual(sorted(path.name for path in (sibling / "packages").iterdir()), [links.CONTENTS_MARKER, "A.1.0.0", "B.2.0.0", "C.3.0.0"])
        self.assertTrue(links.points_to(self.worktree_packages, sibling / "packages"))

    def test_package_listed_in_another_case_is_found_and_copied_with_the_folder_case(self):
        (self.worktree / "src" / "Core" / "packages.config").write_text(packages_config(("a", "1.0.0")), encoding="utf-8")

        entry = self.nuget(self.call("apply"))

        self.assertEqual(entry["result"], "installed-store-and-linked")
        self.assertEqual(entry["packages"], ["a.1.0.0", "b.2.0.0", "C.3.0.0"])
        store_packages = Path(entry["storeEntry"]) / "packages"
        self.assertEqual(sorted(path.name for path in store_packages.iterdir()), [links.CONTENTS_MARKER, "A.1.0.0", "B.2.0.0", "C.3.0.0"])

    def test_second_worktree_with_the_same_packages_links_without_copying(self):
        first = self.nuget(self.call("apply"))
        marker = Path(first["storeEntry"]) / links.MARKER
        completed = marker.read_text(encoding="utf-8")
        other = self.base / "other"
        run_git(self.main, "worktree", "add", "-q", "--detach", str(other))
        self.addCleanup(lambda: links.is_link(other / "src" / "packages") and links.remove_link(other / "src" / "packages"))

        entry = self.nuget(self.call("apply", worktree=other))

        self.assertEqual(entry["decision"], "link")
        self.assertEqual(entry["result"], "linked")
        self.assertEqual(entry["storeEntry"], first["storeEntry"])
        self.assertEqual(marker.read_text(encoding="utf-8"), completed)
        self.assertEqual(self.nuget(self.call("plan"))["decision"], "already-linked")

    def test_package_missing_from_the_main_checkout_is_blocked_with_the_restore(self):
        shutil.rmtree(self.main_packages / "C.3.0.0")

        entry = self.nuget(self.call("apply", code=1))

        self.assertEqual(entry["decision"], "blocked")
        self.assertEqual(entry["result"], "blocked")
        self.assertIn("C.3.0.0", entry["reason"])
        self.assertIn('--only src --restore-command "nuget restore App.sln"', entry["reason"])
        self.assertFalse(os.path.lexists(self.worktree_packages))
        self.assertFalse(Path(entry["storeEntry"]).exists())

    def test_restore_command_restores_in_the_worktree_solution_folder(self):
        shutil.rmtree(self.main_packages / "C.3.0.0")

        entry = self.nuget(self.call("apply", "--only", "src", "--restore-command", self.restore_command()))

        self.assertEqual(entry["result"], "installed-store-and-linked")
        self.assertNotIn("copySource", entry)
        self.assertEqual([Path(line) for line in self.install_log.read_text(encoding="utf-8").splitlines()], [self.worktree / "src"])
        self.assertTrue((self.worktree_packages / "C.3.0.0" / "restored.txt").is_file())
        self.assertTrue(links.is_link(self.worktree_packages))

    def test_install_command_keeps_the_copy_for_the_solution(self):
        entry = self.nuget(self.call("apply", "--only", "src", "--install-command", self.restore_command()))

        self.assertEqual(entry["result"], "installed-store-and-linked")
        self.assertNotIn("installCommand", entry)
        self.assertEqual(Path(entry["copySource"]), self.main_packages)
        self.assertFalse(self.install_log.exists())
        self.assertEqual((self.worktree_packages / "C.3.0.0" / "lib" / "assembly.dll").read_text(encoding="utf-8"), "C.3.0.0")

    def test_install_command_never_restores_a_missing_package(self):
        shutil.rmtree(self.main_packages / "C.3.0.0")

        entry = self.nuget(self.call("apply", "--only", "src", "--install-command", self.restore_command(), code=1))

        self.assertEqual(entry["result"], "blocked")
        self.assertFalse(self.install_log.exists())
        self.assertFalse(os.path.lexists(self.worktree_packages))

    def test_solution_and_config_names_match_without_regard_to_case(self):
        run_git(self.main, "mv", "src/App.sln", "src/App.SLN")
        run_git(self.main, "mv", "src/Core/packages.config", "src/Core/Packages.config")
        run_git(self.main, "commit", "-q", "-m", "chore: rename")
        other = self.base / "other"
        run_git(self.main, "worktree", "add", "-q", "--detach", str(other))

        entry = self.nuget(self.call("plan", worktree=other))

        self.assertEqual(entry["packagesConfigs"], ["src/Core/Packages.config", "src/Web/packages.Web.config"])
        self.assertEqual(entry["packages"], ["A.1.0.0", "B.2.0.0", "C.3.0.0"])

    def test_malformed_packages_config_is_blocked(self):
        (self.worktree / "src" / "Core" / "packages.config").write_text("<packages>", encoding="utf-8")

        entry = self.nuget(self.call("plan", code=1))

        self.assertEqual(entry["decision"], "blocked")
        self.assertIn("src/Core/packages.config cannot be read", entry["reason"])

    def test_own_folder_holding_every_package_is_kept_when_the_main_checkout_lacks_one(self):
        shutil.rmtree(self.main_packages / "C.3.0.0")
        for name in ("A.1.0.0", "B.2.0.0", "C.3.0.0"):
            (self.worktree_packages / name).mkdir(parents=True)

        entry = self.nuget(self.call("apply"))

        self.assertEqual(entry["decision"], "skip")
        self.assertIn("holds every listed package", entry["reason"])
        self.assertFalse(links.is_link(self.worktree_packages))
        self.assertTrue((self.worktree_packages / "C.3.0.0").is_dir())

    def test_prerelease_and_build_metadata_versions_are_accepted(self):
        (self.worktree / "src" / "Core" / "packages.config").write_text(packages_config(("Paquet.Ete", "1.0.0-beta.2+build.5")), encoding="utf-8")
        (self.main_packages / "Paquet.Ete.1.0.0-beta.2+build.5").mkdir()

        entry = self.nuget(self.call("plan"))

        self.assertEqual(entry["decision"], "install-store-then-link")
        self.assertIn("Paquet.Ete.1.0.0-beta.2+build.5", entry["packages"])

    def test_package_id_or_version_that_is_not_a_plain_name_is_blocked(self):
        for identifier, version in (("..\\..\\outside", "1.0.0"), ("A", ".."), ("...", "..."), ("A", "1.0."), ("A.", "1.0"), ("Paquet.\u00c9t\u00e9", "1.0.0"), ("\u212aelvin", "1.0")):
            with self.subTest(identifier=identifier, version=version):
                (self.worktree / "src" / "Core" / "packages.config").write_text(packages_config((identifier, version)), encoding="utf-8")

                entry = self.nuget(self.call("apply", code=1))

                self.assertEqual(entry["decision"], "blocked")
                self.assertIn("is not a plain ASCII name", entry["reason"])
                self.assertFalse(os.path.lexists(self.worktree_packages))

    def test_own_folder_is_replaced_by_the_link_once_the_store_entry_is_complete(self):
        first = self.nuget(self.call("apply"))
        links.remove_link(self.worktree_packages)
        shutil.rmtree(self.main_packages / "C.3.0.0")
        for name in ("A.1.0.0", "B.2.0.0", "C.3.0.0"):
            (self.worktree_packages / name).mkdir(parents=True)

        entry = self.nuget(self.call("apply"))

        self.assertEqual(entry["decision"], "replace-own-folder")
        self.assertEqual(entry["storeEntry"], first["storeEntry"])
        self.assertTrue(links.is_link(self.worktree_packages))

    def test_unreadable_config_of_an_unneeded_solution_is_skipped(self):
        shutil.rmtree(self.main_packages)
        (self.worktree / "src" / "Core" / "packages.config").unlink()
        (self.worktree / "src" / "Web" / "packages.Web.config").write_text(packages_config(("NoVersion", "")), encoding="utf-8")

        entry = self.nuget(self.call("plan"))

        self.assertEqual(entry["decision"], "skip")
        self.assertIn("nothing shows the package is needed", entry["reason"])

    def test_only_names_a_solution_directory(self):
        report = self.call("plan", "--only", "src")

        self.assertEqual([entry["kind"] for entry in report["folders"]], ["nuget"])

    def mixed_worktree(self) -> Path:
        source = self.main / "src"
        (source / "package.json").write_text('{"dependencies": {"left-pad": "1.3.0"}}\n', encoding="utf-8")
        (source / "README.md").write_text("fixture\n", encoding="utf-8")
        run_git(self.main, "add", "-A")
        run_git(self.main, "commit", "-q", "-m", "chore: npm package beside the solution")
        (source / "node_modules").mkdir()
        other = self.base / "mixed"
        run_git(self.main, "worktree", "add", "-q", "--detach", str(other))
        for folder in ("node_modules", "packages"):
            self.addCleanup(lambda path=other / "src" / folder: links.is_link(path) and links.remove_link(path))
        return other

    def test_install_command_on_a_directory_that_is_also_a_solution_installs_npm_once(self):
        other = self.mixed_worktree()
        installer = self.base / "fake_installer.py"
        installer.write_text(FAKE_INSTALLER, encoding="utf-8")
        command = " ".join(f'"{part}"' for part in (sys.executable, installer, self.install_log))

        report = self.call("apply", "--only", "src", "--install-command", command, worktree=other)

        npm = next(entry for entry in report["folders"] if entry["kind"] == "npm")
        self.assertEqual(npm["result"], "installed-store-and-linked")
        self.assertEqual([Path(line) for line in self.install_log.read_text(encoding="utf-8").splitlines()], [other / "src"])
        entry = self.nuget(report)
        self.assertEqual(entry["result"], "installed-store-and-linked")
        self.assertEqual(Path(entry["copySource"]), self.main_packages)

    def test_only_on_a_directory_that_is_also_a_solution_does_not_require_its_packages(self):
        other = self.mixed_worktree()
        shutil.rmtree(self.main_packages)

        entry = self.nuget(self.call("plan", "--only", "src", worktree=other))

        self.assertEqual(entry["decision"], "skip")

    def test_packages_folder_tracked_by_git_is_skipped(self):
        vendored = self.main / "src" / "packages" / "Vendored.1.0.0" / "tool.txt"
        vendored.parent.mkdir(parents=True)
        vendored.write_text("vendored", encoding="utf-8")
        run_git(self.main, "add", "-f", "src/packages/Vendored.1.0.0/tool.txt")
        run_git(self.main, "commit", "-q", "-m", "chore: vendored package")
        other = self.base / "tracked"
        run_git(self.main, "worktree", "add", "-q", "--detach", str(other))
        self.addCleanup(lambda: links.is_link(other / "src" / "packages") and links.remove_link(other / "src" / "packages"))

        entry = self.nuget(self.call("apply", "--only", "src", worktree=other))

        self.assertEqual(entry["decision"], "skip")
        self.assertIn("Git tracks files", entry["reason"])
        self.assertFalse(links.is_link(other / "src" / "packages"))
        self.assertEqual(run_git(other, "status", "--porcelain"), "")

    def test_store_keeps_a_linked_nuget_entry_and_purges_it_once_unlinked(self):
        store_entry = Path(self.nuget(self.call("apply"))["storeEntry"])

        kept = links.build_store_report([self.main], self.store_root, True, 0)
        row = next(item for item in kept["entries"] if item["entry"] == str(store_entry))
        self.assertEqual(row["decision"], "keep")
        self.assertTrue(row["complete"])
        self.assertIn(str(self.worktree_packages), row["linkedBy"])

        links.remove_link(self.worktree_packages)
        purged = links.build_store_report([self.main], self.store_root, True, 0)
        row = next(item for item in purged["entries"] if item["entry"] == str(store_entry))
        self.assertEqual(row["result"], "purged")
        self.assertFalse(store_entry.exists())
        self.assertTrue((self.main_packages / "A.1.0.0").is_dir())


if __name__ == "__main__":
    unittest.main()
