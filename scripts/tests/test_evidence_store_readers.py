from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.tests.test_evidence_store import (
    EvidenceStoreTestCase,
    ROOT,
    RUN,
    TARGET,
    dev_run,
    evidence,
)


class EvidenceReaderTests(EvidenceStoreTestCase):
    def test_children_lists_a_fresh_head_without_a_snapshot(self):
        self.publish(self.second, self.second.sync(TARGET), TARGET + "/note.md", "hello\n")
        workspaces = self.first.cache / "workspaces"
        before = sorted(workspaces.iterdir()) if workspaces.exists() else []
        self.assertEqual(["owner__repo"], self.first.children("logs/Development"))
        self.assertEqual(before, sorted(workspaces.iterdir()) if workspaces.exists() else [])

    def test_read_files_returns_the_wanted_files_without_a_snapshot(self):
        self.publish(self.second, self.second.sync(TARGET), TARGET + "/note.md", "hello\n")
        self.publish(self.second, self.second.sync(TARGET), TARGET + "/other.txt", "skipped\n")
        workspaces = self.first.cache / "workspaces"
        before = sorted(workspaces.iterdir()) if workspaces.exists() else []
        files = self.first.read_files("logs/Development", lambda path: path.endswith(".md"))
        self.assertEqual(b"hello\n", files[TARGET + "/note.md"])
        self.assertNotIn(TARGET + "/other.txt", files)
        self.assertEqual({}, self.first.read_files("logs/Missing", lambda path: True))
        self.assertEqual(before, sorted(workspaces.iterdir()) if workspaces.exists() else [])

    def test_the_cache_lock_is_free_while_a_snapshot_is_written(self):
        self.publish(self.second, self.second.sync(TARGET), TARGET + "/note.md", "hello\n")
        unpack, taken = evidence.unpack, []

        def unpack_and_lock(archive, root):
            with evidence.CacheLock(self.first.cache / "cache.lock", timeout=0):
                taken.append(True)
            unpack(archive, root)

        with patch.object(evidence, "unpack", unpack_and_lock):
            snapshot = self.first.sync(TARGET)
        self.assertEqual([True], taken)
        self.assertEqual("hello\n", (Path(snapshot["root"]) / TARGET / "note.md").read_text())

    def test_changed_files_compare_a_snapshot_with_its_receipt_head(self):
        self.publish(self.second, self.second.sync(TARGET), TARGET + "/kept.md", "kept\n")
        self.publish(self.second, self.second.sync(TARGET), TARGET + "/edited.md", "before\n")
        snapshot = self.first.sync(TARGET)
        self.write(snapshot, TARGET + "/edited.md", "after\n")
        self.write(snapshot, TARGET + "/added.md", "new\n")
        self.assertEqual([TARGET + "/added.md", TARGET + "/edited.md"], self.first.changed_files(Path(snapshot["receipt"])))

    def test_reader_root_prefers_explicit_then_variable_then_fresh_store(self):
        self.publish(self.second, self.second.sync(TARGET), TARGET + "/note.md", "hello\n")
        with patch.dict("os.environ", {evidence.LOGS_ROOT_VARIABLE: "from-variable"}):
            self.assertEqual(Path("explicit"), evidence.reader_root(self.first.root, "explicit"))
            self.assertEqual(Path("from-variable"), evidence.reader_root(self.first.root))
        unset = {name: value for name, value in os.environ.items() if name != evidence.LOGS_ROOT_VARIABLE}
        with patch.dict("os.environ", unset, clear=True):
            with patch.object(evidence, "configured_store", return_value=self.first):
                root = evidence.reader_root(self.first.root, scope=TARGET)
            legacy = self.base / "legacy"
            legacy.mkdir()
            self.assertEqual(legacy, evidence.reader_root(legacy))
        self.assertEqual("hello\n", (root / TARGET / "note.md").read_text())

    def test_dev_run_routes_new_plans_and_pending_recovery_to_fresh_evidence(self):
        output = io.StringIO()
        with patch.object(evidence, "configured_store", return_value=self.first), contextlib.redirect_stdout(output):
            code = dev_run.main(["new", "--repository", "owner/repo", "--branch", "main", "--slug", "new", "--write-plan", "--repository-root", str(self.first.root)])
        result = json.loads(output.getvalue())
        self.assertEqual(0, code)
        self.assertTrue(Path(result["absolutePlanPath"]).is_file())
        self.assertFalse((self.first.root / result["planPath"]).exists())
        snapshot = self.first.sync(TARGET)
        plan_path = TARGET + "/plans/" + RUN + "/implementation-plan.md"
        self.publish(self.first, snapshot, plan_path, self.plan())
        output = io.StringIO()
        with patch.object(evidence, "configured_store", return_value=self.second), contextlib.redirect_stdout(output):
            code = dev_run.main(["pending", TARGET, "--run-id", RUN, "--repository-root", str(self.second.root)])
        result = json.loads(output.getvalue())
        self.assertEqual(0, code)
        self.assertEqual(RUN, result["pending"][0]["runId"])
        self.assertEqual("owner/evidence", result["evidence"]["repository"])

    def test_pending_rejects_a_stale_absolute_snapshot_instead_of_selecting_legacy_storage(self):
        plan_path = TARGET + "/plans/" + RUN + "/implementation-plan.md"
        self.publish(self.first, self.first.sync(TARGET), plan_path, self.plan())
        stale = self.second.sync(TARGET)
        record = json.loads((ROOT / "templates/development/run.json").read_text())
        record.update(runId=RUN, startedAt="2026-10-23T12:00:00Z", completedAt="2026-10-23T12:01:00Z",
                      workflow="agent-context-maintainer", mode="mutation", runtimeProfile="codex-local",
                      planPath=f"plans/{RUN}/implementation-plan.md", repositoryStatus="repository-complete",
                      target={"repository": "owner/repo", "branch": "main"}, result="completed",
                      sourceSnapshot={"instructionFingerprint": "sha256:" + "0" * 64, "processedHead": stale["head"]})
        self.publish(self.first, self.first.sync(TARGET), TARGET + "/runs/" + RUN + ".json", json.dumps(record))
        self.assertEqual(1, len(dev_run.pending_plans(Path(stale["root"]) / TARGET)))

        def configured(root):
            config = evidence.load_config(root)
            return evidence.EvidenceStore(root, config, remote=str(self.remote)) if config else None

        output, errors = io.StringIO(), io.StringIO()
        with contextlib.chdir(self.second.root), patch.object(evidence, "configured_store", side_effect=configured):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                code = dev_run.main(["pending", str(Path(stale["root"]) / TARGET), "--run-id", RUN, "--repository-root", str(self.second.root)])
            self.assertEqual(2, code)
            self.assertEqual("", output.getvalue())
            self.assertIn("logical logs/... target", errors.getvalue())
            with contextlib.redirect_stdout(output):
                code = dev_run.main(["pending", TARGET, "--run-id", RUN, "--repository-root", str(self.second.root)])
        result = json.loads(output.getvalue())
        self.assertEqual(0, code)
        self.assertEqual([], result["pending"])
        self.assertNotEqual(stale["head"], result["evidence"]["head"])

    def remote_text(self, path: str) -> str:
        return subprocess.run(self.remote_git_command("show", f"main:{path}"), capture_output=True, check=True).stdout.decode("utf-8")

    def run_record(self, head: str) -> str:
        record = json.loads((ROOT / "templates/development/run.json").read_text(encoding="utf-8"))
        record.update(runId=RUN, startedAt="2026-10-23T12:00:00Z", completedAt="2026-10-23T12:01:00Z",
                      workflow="agent-context-maintainer", mode="mutation", runtimeProfile="codex-local",
                      planPath=f"plans/{RUN}/implementation-plan.md", repositoryStatus="repository-complete",
                      target={"repository": "owner/repo", "branch": "main"}, result="completed",
                      sourceSnapshot={"instructionFingerprint": "sha256:" + "0" * 64, "processedHead": head})
        return json.dumps(record)

    def publish_with_dev_run(self, *files: Path) -> tuple[int, str]:
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(evidence, "configured_store", return_value=self.first), patch.object(dev_run, "target_checkout", return_value=None):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                code = dev_run.main(["publish", *map(str, files), "--no-handoff", "--repository-root", str(self.first.root)])
        return code, output.getvalue() + errors.getvalue()

    def test_a_moved_plan_never_replaces_a_newer_remote_version(self):
        plans = f"{TARGET}/plans/{RUN}"
        plan_path = f"{plans}/implementation-plan.md"
        snapshot = self.first.sync(plans)
        plan = self.write(snapshot, plan_path, self.plan())
        self.assertEqual(0, self.publish_with_dev_run(plan)[0])
        newer = self.plan().replace("which scope?", "which scope, and which order?")
        self.publish(self.second, self.second.sync(plans), plan_path, newer)
        record = self.write(snapshot, f"{TARGET}/runs/{RUN}.json", self.run_record(snapshot["head"]))
        code, output = self.publish_with_dev_run(plan, record)
        self.assertEqual(2, code, output)
        self.assertIn(f"concurrent evidence conflict: {plan_path}", output)
        self.assertEqual(newer, self.remote_text(plan_path))
        self.assertNotIn(f"{TARGET}/runs/{RUN}.json", self.remote_git("ls-tree", "-r", "--name-only", "main"))

    def test_a_moved_plan_that_only_this_snapshot_changed_publishes_with_its_record(self):
        plans = f"{TARGET}/plans/{RUN}"
        plan_path = f"{plans}/implementation-plan.md"
        snapshot = self.first.sync(plans)
        plan = self.write(snapshot, plan_path, self.plan())
        self.assertEqual(0, self.publish_with_dev_run(plan)[0])
        self.publish(self.second, self.second.sync(TARGET), f"{TARGET}/note.md", "unrelated\n")
        amended = self.plan().replace("which scope?", "which scope, amended here?")
        self.write(snapshot, plan_path, amended)
        record = self.write(snapshot, f"{TARGET}/runs/{RUN}.json", self.run_record(snapshot["head"]))
        code, output = self.publish_with_dev_run(plan, record)
        self.assertEqual(0, code, output)
        self.assertEqual(amended, self.remote_text(plan_path))
        again = amended.replace("amended here?", "amended twice?")
        self.write(snapshot, plan_path, again)
        code, output = self.publish_with_dev_run(plan, record)
        self.assertEqual(0, code, output)
        self.assertEqual(again, self.remote_text(plan_path))

    def test_os_lock_is_released_when_the_holding_process_exits(self):
        lock = self.base / "process.lock"
        code = "import os,sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); from evidence_store import CacheLock; lock=CacheLock(Path(sys.argv[2])); lock.__enter__(); print('locked',flush=True); sys.stdin.read(); os._exit(0)"
        process = subprocess.Popen([sys.executable, "-c", code, str(ROOT / "scripts"), str(lock)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual("locked", process.stdout.readline().strip())
            with self.assertRaisesRegex(evidence.EvidenceError, "cache busy"):
                with evidence.CacheLock(lock, timeout=0):
                    self.fail("second process acquired an active lock")
            process.stdin.close()
            process.wait(timeout=10)
            with evidence.CacheLock(lock, timeout=0):
                pass
        finally:
            if not process.stdin.closed:
                process.stdin.close()
            if process.poll() is None:
                process.wait(timeout=10)
            process.stdout.close()


if __name__ == "__main__":
    unittest.main()
