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
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import validate_local_handoff
import dev_run
import evidence_store
from project_development_state import render_target
from scripts.tests.support import git

RUN_ID = "20260929T200000Z-fixture-handoff"
TARGET = "logs/Development/WBLD4A__agent-context/branches/main"
PLAN = f"{TARGET}/plans/{RUN_ID}/implementation-plan.md"
RUN = f"{TARGET}/runs/{RUN_ID}.json"
SECTIONS = (
    "Objective",
    "Stable context",
    "Assumptions and open questions",
    "Scope",
    "Affected areas",
    "Implementation sequence",
    "Acceptance coverage",
    "Validation strategy",
    "Risks and safeguards",
    "Dependencies and blockers",
    "Completion conditions",
)


def plan_text(run_id: str, status: str = "ready") -> str:
    lines = [
        "# Implementation plan: fixture",
        "",
        "## Plan identity",
        f"- Run ID: `{run_id}`",
        "- Repository: `wbl-org/agent-context`",
        "- Target: `main`",
        "- Created at: `2026-09-29T20:00:00Z`",
        f"- Status: `{status}`",
        "",
        "## Design classification and checkpoint",
        "- Classification: `existing-behavior change`",
        "- Design checkpoint: `answered`",
        "- Questions asked to the user: which scope?",
        "- Recorded answers / design decisions: none",
    ]
    for section in SECTIONS:
        lines += ["", f"## {section}", "- none"]
    return "\n".join(lines) + "\n"


def record(**changes: object) -> dict:
    data = {
        "schemaVersion": 3,
        "runId": RUN_ID,
        "startedAt": "2026-09-29T20:00:00Z",
        "completedAt": "2026-09-29T20:30:00Z",
        "workflow": "agent-context-maintainer",
        "mode": "mutation",
        "runtimeProfile": "claude-local",
        "planPath": f"plans/{RUN_ID}/implementation-plan.md",
        "repositoryStatus": "local-uncommitted",
        "target": {"repository": "wbl-org/agent-context", "branch": "main"},
        "sourceSnapshot": {"instructionFingerprint": "sha256:" + "0" * 64},
        "lifecycle": {"maintainerMode": "local-agent-handoff"},
        "filesInspected": [],
        "filesModified": ["docs/a.md", PLAN, RUN],
        "commitsCreated": [],
        "validation": [],
        "result": "completed",
        "remainingItems": [],
        "limitations": [],
    }
    data.update(changes)
    return data


def run(*arguments: str) -> tuple[int, dict | None, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = validate_local_handoff.main(list(arguments))
        except SystemExit as exit:
            code = exit.code
    output = stdout.getvalue()
    return code, json.loads(output) if output else None, stderr.getvalue()


class LocalHandoffTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.outside = Path(self.temporary.name)
        self.root = self.outside / "work"
        self.root.mkdir()
        git(self.root, "init", "--quiet", "-b", "main")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
            git(self.root, "config", key, value)
        for relative in (".agents/instruction-index.json", ".agents/lifecycle.json"):
            (self.root / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, self.root / relative)
        self.write(".gitignore", "logs/Development/**/state.json\n")
        self.write("docs/a.md", "a\n")
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "-m", "docs: base")
        self.base = git(self.root, "rev-parse", "HEAD")
        self.write("docs/a.md", "a2\n")
        self.write(PLAN, plan_text(RUN_ID))
        self.save(record())

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def save(self, data: dict, relative: str = RUN) -> None:
        self.write(relative, json.dumps(data, indent=2) + "\n")

    def check(self, *arguments: str, run_path: str = RUN) -> tuple[int, dict | None, str]:
        return run(str(self.root / run_path), "--repository-root", str(self.root), *arguments)

    def test_changed_paths_preserve_source_changes_and_ignore_untracked_special_files(self):
        mount = self.root / "sandbox-mount"
        mount.touch()
        self.write("docs/new.md", "new file\n")
        self.assertIn("sandbox-mount", git(self.root, "ls-files", "--others"))
        real_lstat = Path.lstat

        def lstat(path):
            if path == mount:
                return mock.Mock(st_mode=stat.S_IFCHR)
            return real_lstat(path)

        with mock.patch.object(Path, "lstat", lstat):
            changed_paths = validate_local_handoff.changed_paths(self.root, self.base)
        self.assertEqual(changed_paths, {"docs/a.md", "docs/new.md", PLAN, RUN})

    def evidence_snapshot(self, scope: str, target: str = TARGET) -> tuple[object, dict]:
        plan_path, run_path = f"{target}/plans/{RUN_ID}/implementation-plan.md", f"{target}/runs/{RUN_ID}.json"
        self.write(".gitignore", "logs/Development/**/state.json\n.cache/\n")
        git(self.root, "add", ".gitignore")
        git(self.root, "commit", "--quiet", "-m", "docs: ignore evidence cache")
        remote = self.outside / "evidence.git"
        subprocess.run(["git", "clone", "--quiet", "--bare", str(self.root), str(remote)], capture_output=True, check=True)
        config = {"schemaVersion": 1, "repository": "owner/evidence", "branch": "main"}
        store = evidence_store.EvidenceStore(self.root, config, remote=str(remote))
        initial = store.sync(target)
        plan = Path(initial["root"]) / plan_path
        plan.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.root / plan_path, plan)
        store.publish(Path(initial["receipt"]), [plan_path], "docs(logs): publish fixture plan", run_id=RUN_ID)
        snapshot = store.sync(scope)
        (self.root / plan_path).unlink()
        candidate = Path(snapshot["root"]) / run_path
        candidate.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(self.root / run_path), str(candidate))
        return store, snapshot

    def test_valid_handoff_names_its_candidate_paths(self):
        code, result, _ = self.check()
        self.assertEqual(0, code, result and result["errors"])
        self.assertTrue(result["valid"])
        self.assertEqual("pending/delegated", result["remotePersistence"])
        self.assertEqual("local-agent-handoff", result["lifecycleMode"])
        self.assertEqual(sorted(["docs/a.md", PLAN, RUN]), result["inventory"]["candidatePaths"])
        self.assertEqual([], result["inventory"]["unrelatedPaths"])
        self.assertEqual({"path": PLAN, "valid": True}, result["plan"])
        self.assertEqual("main", result["checkout"]["branch"])
        self.assertEqual(self.base, result["checkout"]["base"])
        projection = result["stateProjection"]
        self.assertEqual(("derived", [], True, RUN_ID, True), (projection["mode"], projection["trackedStateFiles"], projection["deterministic"], projection["latestRunId"], projection["coversRun"]))

    def test_snapshot_handoff_compares_with_its_receipt_head(self):
        store, receipt = self.evidence_snapshot(TARGET)
        snapshot = Path(receipt["root"])
        with mock.patch.object(validate_local_handoff, "configured_store", return_value=store), mock.patch.object(store, "changed_files", wraps=store.changed_files) as changed:
            code, result, _ = run(str(snapshot / RUN), "--repository-root", str(self.root))
        self.assertEqual(0, code, result and result["errors"])
        self.assertEqual(sorted(["docs/a.md", RUN]), result["inventory"]["candidatePaths"])
        self.assertEqual([PLAN], result["inventory"]["persistedPaths"])
        self.assertEqual({"root": str(snapshot), "head": receipt["head"]}, result["evidenceSnapshot"])
        self.assertEqual([], result["stateProjection"]["trackedStateFiles"])
        changed.assert_called_once_with(snapshot / "receipt.json")
        with mock.patch.object(validate_local_handoff, "configured_store", return_value=None):
            code, _, error = run(str(snapshot / RUN), "--repository-root", str(self.root))
        self.assertEqual(2, code)
        self.assertIn("configures no evidence store", error)

    def test_snapshot_handoff_reads_the_store_of_the_evidence_root(self):
        store, receipt = self.evidence_snapshot(TARGET)
        snapshot = Path(receipt["root"])
        stores = {self.outside / "main": store}
        with mock.patch.object(validate_local_handoff, "configured_store", side_effect=lambda root: stores.get(Path(root))) as configured:
            code, result, _ = run(str(snapshot / RUN), "--repository-root", str(self.root), "--evidence-root", str(self.outside / "main"))
        self.assertEqual(0, code, result and result["errors"])
        self.assertEqual([PLAN], result["inventory"]["persistedPaths"])
        configured.assert_called_once_with(self.outside / "main")

    def test_plan_only_snapshot_rejects_a_sibling_run_outside_its_scope(self):
        store, receipt = self.evidence_snapshot(f"{TARGET}/plans/{RUN_ID}")
        snapshot = Path(receipt["root"])
        with mock.patch.object(validate_local_handoff, "configured_store", return_value=store):
            code, result, _ = run(str(snapshot / RUN), "--repository-root", str(self.root))
        self.assertEqual(1, code)
        self.assertFalse(result["valid"])
        self.assertEqual([PLAN], result["inventory"]["persistedPaths"])
        self.assertNotIn(RUN, result["inventory"]["persistedPaths"])
        self.assertTrue(any(RUN in error and "outside the synchronized target" in error for error in result["errors"]), result["errors"])

    def test_uncommitted_snapshot_file_cannot_count_as_persisted_when_changes_are_omitted(self):
        store, receipt = self.evidence_snapshot(TARGET)
        snapshot = Path(receipt["root"])
        with mock.patch.object(validate_local_handoff, "configured_store", return_value=store), mock.patch.object(store, "changed_files", return_value=[]):
            code, result, _ = run(str(snapshot / RUN), "--repository-root", str(self.root))
        self.assertEqual(1, code)
        self.assertFalse(result["valid"])
        self.assertEqual([PLAN], result["inventory"]["persistedPaths"])
        self.assertEqual([RUN], result["inventory"]["unchangedListedPaths"])
        self.assertIn("listed but not changed from the base: " + RUN, result["errors"])

    def test_listed_path_without_a_change_fails(self):
        self.save(record(filesModified=["docs/a.md", "docs/b.md", PLAN, RUN]))
        code, result, _ = self.check()
        self.assertEqual(1, code)
        self.assertEqual(["docs/b.md"], result["inventory"]["unchangedListedPaths"])
        self.assertIn("listed but not changed from the base: docs/b.md", result["errors"])

    def test_old_agent_context_name_still_lists_its_paths(self):
        self.save(record(target={"repository": "WBLD4A/agent-context", "branch": "main"}, filesModified=["docs/a.md", "docs/b.md", PLAN, RUN]))
        code, result, _ = self.check()
        self.assertEqual(1, code)
        self.assertEqual(["docs/b.md"], result["inventory"]["unchangedListedPaths"])

    def test_unrelated_change_fails_unless_allowed(self):
        self.write("notes.txt", "other session\n")
        code, result, _ = self.check()
        self.assertEqual(1, code)
        self.assertEqual(["changed but not in the handoff: notes.txt"], result["errors"])
        code, result, _ = self.check("--allow-unrelated")
        self.assertEqual(0, code)
        self.assertEqual(["notes.txt"], result["inventory"]["unrelatedPaths"])
        self.assertNotIn("notes.txt", result["inventory"]["candidatePaths"])

    def test_removed_connector_profile_is_not_a_handoff(self):
        self.save(record(runtimeProfile="chatgpt-connector", repositoryStatus="partial"))
        code, result, _ = self.check()
        self.assertEqual(1, code)
        self.assertIsNone(result["lifecycleMode"])
        self.assertIn("runtime profile 'chatgpt-connector' uses no lifecycle mode, not local-agent-handoff", result["errors"])

    def test_legacy_or_foreign_maintainer_mode_fails(self):
        cases = {
            "codex-local-handoff": "lifecycle.maintainerMode 'codex-local-handoff' is not local-agent-handoff",
            "connector-finalization": "lifecycle.maintainerMode 'connector-finalization' is not local-agent-handoff",
            "local-handoff": "lifecycle.maintainerMode 'local-handoff' is not local-agent-handoff",
        }
        for label, message in cases.items():
            with self.subTest(label):
                self.save(record(lifecycle={"maintainerMode": label}))
                code, result, _ = self.check()
                self.assertEqual(1, code)
                self.assertIn(message, result["errors"])

    def test_tracked_state_projection_fails(self):
        self.write(f"{TARGET}/state.json", "{}\n")
        git(self.root, "add", "--force", f"{TARGET}/state.json")
        code, result, _ = self.check("--allow-unrelated")
        self.assertEqual(1, code)
        self.assertEqual([f"{TARGET}/state.json"], result["stateProjection"]["trackedStateFiles"])
        self.assertIn(f"tracked state.json; the projection is derived: {TARGET}/state.json", result["errors"])

    def test_projection_is_written_outside_the_checkout(self):
        output = self.outside / "derived-state"
        code, result, _ = self.check("--projection-dir", str(output))
        self.assertEqual(0, code)
        written = output / TARGET / "state.json"
        self.assertEqual(str(written), result["stateProjection"]["outputPath"])
        self.assertEqual(render_target(self.root / TARGET), written.read_text(encoding="utf-8"))
        self.assertFalse((self.root / TARGET / "state.json").exists())

    def test_unreadable_run_in_the_target_fails_the_projection(self):
        path = self.root / TARGET / "runs" / "20200101T000000Z-other.json"
        path.write_bytes(b"\xff\xfe{\n")
        code, result, _ = self.check("--allow-unrelated")
        self.assertEqual(1, code)
        self.assertTrue(any(error.startswith("the target projection does not render:") for error in result["errors"]), result["errors"])

    def test_projection_directory_inside_the_checkout_is_refused(self):
        code, result, error = self.check("--projection-dir", str(self.root / "derived"))
        self.assertEqual((2, None), (code, result))
        self.assertIn("--projection-dir must be outside the checkout", error)

    def test_committed_source_counts_from_the_base(self):
        git(self.root, "add", "docs/a.md")
        git(self.root, "commit", "--quiet", "-m", "docs: change a")
        code, result, _ = self.check("--base", self.base)
        self.assertEqual(0, code, result["errors"])
        self.assertIn("docs/a.md", result["inventory"]["candidatePaths"])
        code, result, _ = self.check()
        self.assertEqual(1, code)
        self.assertIn("listed but not changed from the base: docs/a.md", result["errors"])

    def commit_then_merge_base_branch(self, path: str, base_text: str, conflict_resolution: str | None = None) -> None:
        git(self.root, "add", "docs/a.md")
        git(self.root, "commit", "--quiet", "-m", "docs: change a")
        git(self.root, "switch", "--quiet", "-c", "upstream", self.base)
        self.write(path, base_text)
        git(self.root, "add", path)
        git(self.root, "commit", "--quiet", "-m", "docs: base work")
        git(self.root, "switch", "--quiet", "main")
        if conflict_resolution is None:
            git(self.root, "merge", "--quiet", "--no-edit", "upstream")
            return
        subprocess.run(["git", "-C", str(self.root), "merge", "--quiet", "--no-edit", "upstream"], capture_output=True, check=False)
        self.write(path, conflict_resolution)
        git(self.root, "add", path)
        git(self.root, "commit", "--quiet", "--no-edit")

    def test_paths_only_a_merge_of_the_base_brought_are_not_changed(self):
        self.commit_then_merge_base_branch("docs/upstream.md", "u\n")
        self.assertEqual(validate_local_handoff.changed_paths(self.root, self.base), {"docs/a.md", PLAN, RUN})
        code, result, _ = self.check("--base", self.base)
        self.assertEqual(0, code, result["errors"])
        self.assertNotIn("docs/upstream.md", result["inventory"]["candidatePaths"])

    def test_a_conflict_resolved_in_the_merge_stays_changed(self):
        self.commit_then_merge_base_branch("docs/a.md", "upstream a\n", conflict_resolution="resolved a\n")
        self.assertEqual(validate_local_handoff.changed_paths(self.root, self.base), {"docs/a.md", PLAN, RUN})
        run_commit = git(self.root, "rev-parse", "HEAD^1")
        self.assertEqual(validate_local_handoff.changed_paths(self.root, run_commit), {"docs/a.md", PLAN, RUN})

    def test_a_run_edit_of_a_merged_path_after_the_merge_stays_changed(self):
        self.commit_then_merge_base_branch("docs/upstream.md", "u\n")
        self.write("docs/upstream.md", "u2\n")
        self.assertIn("docs/upstream.md", validate_local_handoff.changed_paths(self.root, self.base))

    def land_pull_requests(self, subject: str = "Merge pull request #{} from wbl-org/work") -> None:
        git(self.root, "switch", "--quiet", "-c", "run")
        git(self.root, "add", "docs/a.md")
        git(self.root, "commit", "--quiet", "-m", "docs: change a")
        git(self.root, "switch", "--quiet", "-c", "other", self.base)
        self.write("docs/other.md", "o\n")
        git(self.root, "add", "docs/other.md")
        git(self.root, "commit", "--quiet", "-m", "docs: other work")
        git(self.root, "switch", "--quiet", "main")
        for branch, number in (("run", 7), ("other", 77)):
            git(self.root, "merge", "--quiet", "--no-ff", "-m", subject.format(number), branch)
        git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")

    def save_merged(self, pull_request: object, *files: str, head: str | None = None) -> None:
        target = {"repository": "wbl-org/agent-context", "branch": "main", "pullRequest": pull_request}
        snapshot = {**record()["sourceSnapshot"], "processedHead": head}
        self.save(record(target=target, sourceSnapshot=snapshot, filesModified=[*files, PLAN, RUN]))

    def commit_file(self, path: str) -> None:
        self.write(path, f"{path} changed\n")
        git(self.root, "add", path)
        git(self.root, "commit", "--quiet", "-m", f"docs: change {path}")

    def land_batch(self) -> str:
        git(self.root, "restore", "docs/a.md")
        self.commit_file("docs/before.md")
        git(self.root, "switch", "--quiet", "-c", "run")
        self.commit_file("docs/a.md")
        git(self.root, "switch", "--quiet", "main")
        self.commit_file("docs/synced.md")
        git(self.root, "switch", "--quiet", "run")
        git(self.root, "merge", "--quiet", "--no-ff", "-m", "chore: sync main", "main")
        run_head = git(self.root, "rev-parse", "HEAD")
        git(self.root, "switch", "--quiet", "-c", "other", "main")
        self.commit_file("docs/other.md")
        git(self.root, "switch", "--quiet", "-c", "batch", "main")
        for branch in ("run", "other"):
            git(self.root, "merge", "--quiet", "--no-ff", "-m", f"Merge {branch} into the integration batch", branch)
        git(self.root, "switch", "--quiet", "main")
        git(self.root, "merge", "--quiet", "--no-ff", "-m", "chore: integration batch (#90)", "batch")
        git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")
        return run_head

    def test_files_merged_through_the_runs_pull_request_count(self):
        for subject in ("Merge pull request #{} from wbl-org/work", "docs: work (#{})"):
            with self.subTest(subject):
                self.tearDown()
                self.setUp()
                self.land_pull_requests(subject)
                self.save_merged(7, "docs/a.md")
                code, result, _ = self.check("--base", self.base)
                self.assertEqual(0, code, result["errors"])
                self.assertIn("docs/a.md", result["inventory"]["candidatePaths"])

    def test_a_merge_on_either_origin_main_or_the_default_branch_counts(self):
        for default, holder in (("trunk", "refs/remotes/origin/trunk"), ("develop", "refs/remotes/origin/main")):
            with self.subTest(default):
                self.tearDown()
                self.setUp()
                self.land_pull_requests()
                landed = git(self.root, "rev-parse", "HEAD")
                for ref in ("refs/remotes/origin/main", f"refs/remotes/origin/{default}"):
                    git(self.root, "update-ref", ref, landed if ref == holder else self.base)
                git(self.root, "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{default}")
                self.save_merged(7, "docs/a.md")
                code, result, _ = self.check("--base", self.base)
                self.assertEqual(0, code, result["errors"])
                self.assertIn("docs/a.md", result["inventory"]["candidatePaths"])

    def test_a_merged_file_the_record_omits_is_not_unrelated_work(self):
        self.land_pull_requests()
        self.save_merged(7)
        code, result, _ = self.check("--base", self.base)
        self.assertEqual((0, []), (code, result["inventory"]["unrelatedPaths"]), result["errors"])

    def test_a_file_no_verified_merge_of_the_runs_pull_request_changed_is_refused(self):
        self.land_pull_requests()
        cases = (
            ("another pull request's file", 7, "docs/other.md", "HEAD"),
            ("a file nothing changed", 7, "docs/none.md", "HEAD"),
            ("no pull request named", None, "docs/a.md", "HEAD"),
            ("a pull request that never merged", 8, "docs/a.md", "HEAD"),
            ("a merge that is not on origin/main", 7, "docs/a.md", self.base),
        )
        for name, pull_request, path, main in cases:
            with self.subTest(name):
                git(self.root, "update-ref", "refs/remotes/origin/main", main)
                self.save_merged(pull_request, path)
                code, result, _ = self.check("--base", self.base)
                self.assertEqual((1, [f"listed but not changed from the base: {path}"]), (code, result["errors"]))

    def test_a_file_that_a_sync_merge_brought_into_the_pull_request_is_refused(self):
        git(self.root, "switch", "--quiet", "-c", "run")
        git(self.root, "add", "docs/a.md")
        git(self.root, "commit", "--quiet", "-m", "docs: change a")
        git(self.root, "switch", "--quiet", "main")
        self.write("docs/other.md", "o\n")
        git(self.root, "add", "docs/other.md")
        git(self.root, "commit", "--quiet", "-m", "docs: other work")
        git(self.root, "switch", "--quiet", "run")
        git(self.root, "merge", "--quiet", "--no-ff", "-m", "chore: sync main (#7)", "main")
        git(self.root, "switch", "--quiet", "main")
        git(self.root, "merge", "--quiet", "--no-ff", "-m", "Merge pull request #7 from wbl-org/run", "run")
        git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertEqual({"docs/a.md"}, validate_local_handoff.merged_paths(self.root, self.base, 7))

    def test_a_merged_file_restored_to_its_base_content_is_refused(self):
        self.land_pull_requests()
        self.write("docs/a.md", "a\n")
        self.save_merged(7, "docs/a.md")
        code, result, _ = self.check("--base", self.base)
        self.assertEqual((1, ["listed but not changed from the base: docs/a.md"]), (code, result["errors"]))

    def test_a_merged_file_is_refused_without_origin_main(self):
        self.land_pull_requests()
        git(self.root, "update-ref", "-d", "refs/remotes/origin/main")
        self.save_merged(7, "docs/a.md")
        code, result, _ = self.check("--base", self.base)
        self.assertEqual((1, ["listed but not changed from the base: docs/a.md"]), (code, result["errors"]))

    def test_files_of_a_pull_request_landed_through_a_batch_count(self):
        head = self.land_batch()
        self.save_merged(7, "docs/a.md", head=head)
        code, result, _ = self.check("--base", self.base, "--allow-unrelated")
        self.assertEqual(0, code, result["errors"])
        self.assertIn("docs/a.md", result["inventory"]["candidatePaths"])

    def test_files_landed_through_a_batch_count_on_the_remote_default_branch(self):
        head = self.land_batch()
        git(self.root, "update-ref", "refs/remotes/origin/trunk", "HEAD")
        git(self.root, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        for name, arguments in (("behind", ("refs/remotes/origin/main", self.base)), ("absent", ("-d", "refs/remotes/origin/main"))):
            with self.subTest(name):
                git(self.root, "update-ref", *arguments)
                self.assertEqual({"docs/a.md"}, validate_local_handoff.merged_paths(self.root, self.base, 7, head))
        git(self.root, "update-ref", "refs/remotes/origin/trunk", self.base)
        self.assertEqual(set(), validate_local_handoff.merged_paths(self.root, self.base, 7, head))

    def test_a_file_the_batched_pull_request_did_not_land_is_refused(self):
        head = self.land_batch()
        batch_parent = git(self.root, "rev-parse", "HEAD^1")
        cases = (
            ("another pull request of the batch", 7, "docs/other.md", head, "HEAD"),
            ("no pull request named", None, "docs/a.md", head, "HEAD"),
            ("no head recorded", 7, "docs/a.md", None, "HEAD"),
            ("a head this checkout does not have", 7, "docs/a.md", "1" * 40, "HEAD"),
            ("a head that is not on origin/main", 7, "docs/a.md", head, batch_parent),
        )
        for name, pull_request, path, recorded, main in cases:
            with self.subTest(name):
                git(self.root, "update-ref", "refs/remotes/origin/main", main)
                self.save_merged(pull_request, path, head=recorded)
                code, result, _ = self.check("--base", self.base, "--allow-unrelated")
                self.assertEqual((1, [f"listed but not changed from the base: {path}"]), (code, result["errors"]))

    def test_only_the_batched_pull_requests_own_commits_are_credited(self):
        head = self.land_batch()
        self.assertEqual({"docs/a.md"}, validate_local_handoff.merged_paths(self.root, self.base, 7, head))
        main_commit = git(self.root, "rev-parse", "HEAD^1")
        self.assertEqual(set(), validate_local_handoff.merged_paths(self.root, self.base, 7, main_commit))

    def test_a_batched_file_that_main_restored_is_refused(self):
        head = self.land_batch()
        self.write("docs/a.md", "a\n")
        git(self.root, "commit", "--quiet", "-am", "revert: change a")
        git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertEqual(set(), validate_local_handoff.merged_paths(self.root, self.base, 7, head))

    def test_a_batched_file_is_refused_in_a_checkout_without_the_head(self):
        head = self.land_batch()
        git(self.root, "switch", "--quiet", "--detach", "other")
        self.write("docs/a.md", "local\n")
        self.assertEqual(set(), validate_local_handoff.merged_paths(self.root, self.base, 7, head))

    def test_base_off_the_current_history_fails(self):
        git(self.root, "switch", "--quiet", "-c", "other")
        self.write("docs/other.md", "o\n")
        git(self.root, "add", "docs/other.md")
        git(self.root, "commit", "--quiet", "-m", "docs: other")
        other = git(self.root, "rev-parse", "HEAD")
        git(self.root, "switch", "--quiet", "main")
        code, result, _ = self.check("--base", other, "--allow-unrelated")
        self.assertEqual(1, code)
        self.assertIn(f"--base {other} is not an ancestor of HEAD", result["errors"])

    def test_invalid_plan_and_record_are_reported(self):
        self.write(PLAN, plan_text(RUN_ID, status="maybe"))
        self.save(record(schemaVersion=2))
        code, result, _ = self.check()
        self.assertEqual(1, code)
        self.assertFalse(result["plan"]["valid"])
        self.assertTrue(any(error.startswith("plan: ") for error in result["errors"]))
        self.assertIn("run record: schemaVersion must be 3", result["errors"])

    def test_a_compact_receipt_covers_only_its_low_risk_paths(self):
        identity = plan_text(RUN_ID).split("## Plan identity")[1].split("## Design")[0]
        receipt = "\n".join([
            "# Compact receipt: fixture", "", f"## Plan identity{identity}## Change", "- Objective: reword a.md",
            "- Decisions: the source states the behavior", "- Related logs: no related log", "", "## Affected areas",
            "| Exact file | Planned change |", "|---|---|", "| `docs/a.md` | reword |", "", "## Validation", "- light review", "",
        ])
        self.write(PLAN, receipt)
        code, result, _ = self.check()
        self.assertEqual(0, code, result and result["errors"])
        self.write("setup/x.ps1", "x\n")
        self.save(record(filesModified=["docs/a.md", "setup/x.ps1", PLAN, RUN]))
        code, result, _ = self.check()
        self.assertEqual(1, code)
        self.assertEqual(1, len(result["errors"]), result["errors"])
        self.assertIn("setup/x.ps1 needs the full review; escalate to the full lifecycle", result["errors"][0])

    def test_other_repository_target_lists_only_agent_context_paths(self):
        target = "logs/Development/Owner__app/branches/main"
        plan = f"{target}/plans/{RUN_ID}/implementation-plan.md"
        run_path = f"{target}/runs/{RUN_ID}.json"
        (self.root / PLAN).unlink()
        (self.root / RUN).unlink()
        self.write(plan, plan_text(RUN_ID))
        self.save(record(target={"repository": "Owner/app", "branch": "main"}, filesModified=["src/app.py"]), run_path)
        code, result, _ = self.check("--include", "docs\\a.md", run_path=run_path)
        self.assertEqual(0, code, result["errors"])
        self.assertEqual(sorted(["docs/a.md", plan, run_path]), result["inventory"]["candidatePaths"])
        self.assertEqual("Owner/app", result["run"]["targetRepository"])

    def application_run(self, files_modified: list[str]) -> tuple[Path, Path, str, object]:
        app = self.outside / "app"
        app.mkdir()
        git(app, "init", "--quiet", "-b", "main")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
            git(app, "config", key, value)
        git(app, "remote", "add", "origin", "https://github.com/Owner/app.git")
        (app / "src").mkdir()
        (app / "src" / "app.py").write_text("one\n", encoding="utf-8")
        git(app, "add", "--all")
        git(app, "commit", "--quiet", "-m", "feat: base")
        base = git(app, "rev-parse", "HEAD")
        (app / "src" / "app.py").write_text("two\n", encoding="utf-8")
        target = "logs/Development/Owner__app/branches/main"
        (self.root / PLAN).unlink()
        (self.root / RUN).unlink()
        self.write(f"{target}/plans/{RUN_ID}/implementation-plan.md", plan_text(RUN_ID))
        self.save(record(target={"repository": "Owner/app", "branch": "main"}, filesModified=files_modified), f"{target}/runs/{RUN_ID}.json")
        store, receipt = self.evidence_snapshot(target, target)
        return app, Path(receipt["root"]) / target / "runs" / f"{RUN_ID}.json", base, store

    def application_check(self, files_modified: list[str], *arguments: str, base: str | None = None):
        app, run_path, app_base, store = self.application_run(files_modified)
        options = ["--repository-root", str(self.root), "--base", base or app_base, "--target-root", str(app), *arguments]
        with mock.patch.object(validate_local_handoff, "configured_store", return_value=store):
            return run(str(run_path), *options) + (app, app_base)

    def test_application_handoff_inspects_the_application_checkout(self):
        code, result, _, app, base = self.application_check(["src/app.py"])
        self.assertEqual(0, code, result and result["errors"])
        self.assertEqual(str(app), result["targetRoot"])
        self.assertEqual(base, result["checkout"]["base"])
        self.assertEqual(["src/app.py"], [path for path in result["inventory"]["candidatePaths"] if not path.startswith("logs/")])
        self.assertNotIn("docs/a.md", result["inventory"]["candidatePaths"] + result["inventory"]["unrelatedPaths"])

    def test_application_file_listed_without_a_change_fails(self):
        code, result, _, _, _ = self.application_check(["src/app.py", "src/other.py"])
        self.assertEqual(1, code)
        self.assertIn("listed but not changed from the base: src/other.py", result["errors"])

    def test_application_change_missing_from_the_record_fails_unless_allowed(self):
        code, result, _, app, _ = self.application_check([])
        self.assertEqual(1, code)
        self.assertIn("changed but not in the handoff: src/app.py", result["errors"])

    def test_application_change_missing_from_the_record_passes_with_allow_unrelated(self):
        code, result, _, _, _ = self.application_check([], "--allow-unrelated")
        self.assertEqual(0, code, result and result["errors"])
        self.assertEqual(["src/app.py"], result["inventory"]["unrelatedPaths"])

    def test_application_file_under_a_logs_folder_is_an_application_path(self):
        code, result, _, app, _ = self.application_check(["src/app.py", "logs/app.log"])
        self.assertEqual(1, code)
        self.assertEqual(["listed but not changed from the base: logs/app.log"], [error for error in result["errors"] if "logs/app.log" in error])

    def test_application_handoff_refuses_a_checkout_of_another_repository(self):
        app, run_path, base, store = self.application_run(["src/app.py"])
        git(app, "remote", "set-url", "origin", "https://github.com/Owner/other.git")
        with mock.patch.object(validate_local_handoff, "configured_store", return_value=store):
            code, result, error = run(str(run_path), "--repository-root", str(self.root), "--base", base, "--target-root", str(app))
        self.assertEqual((2, None), (code, result))
        self.assertIn("is a checkout of Owner/other, not of the run's target Owner/app", error)

    def test_application_handoff_accepts_a_fork_checkout_whose_origin_is_the_upstream(self):
        app, run_path, base, store = self.application_run(["src/app.py"])
        git(app, "remote", "set-url", "origin", "https://github.com/Upstream/app.git")
        git(app, "remote", "add", "fork", "https://github.com/Owner/app.git")
        merged = mock.patch.object(validate_local_handoff, "merged_paths", wraps=validate_local_handoff.merged_paths)
        with mock.patch.object(validate_local_handoff, "configured_store", return_value=store), merged as landed:
            code, result, _ = run(str(run_path), "--repository-root", str(self.root), "--base", base, "--target-root", str(app))
        self.assertEqual(0, code, result and result["errors"])
        self.assertEqual("Owner/app", landed.call_args.args[-1])
        previous = Path.cwd()
        os.chdir(app)
        try:
            found = dev_run.target_checkout([run_path], None)
        finally:
            os.chdir(previous)
        self.assertEqual(app.resolve(), found.resolve())

    def test_application_checkout_of_another_repository_is_named_before_its_base(self):
        app, run_path, _, store = self.application_run(["src/app.py"])
        git(app, "remote", "set-url", "origin", "https://github.com/Owner/other.git")
        with mock.patch.object(validate_local_handoff, "configured_store", return_value=store):
            code, result, error = run(str(run_path), "--repository-root", str(self.root), "--base", self.base, "--target-root", str(app))
        self.assertEqual((2, None), (code, result))
        self.assertIn("not of the run's target Owner/app", error)

    def test_application_included_path_under_a_logs_folder_is_an_application_path(self):
        app, run_path, base, store = self.application_run(["src/app.py"])
        (app / "logs").mkdir()
        (app / "logs" / "app.log").write_text("one\n", encoding="utf-8")
        with mock.patch.object(validate_local_handoff, "configured_store", return_value=store):
            code, result, _ = run(str(run_path), "--repository-root", str(self.root), "--base", base, "--target-root", str(app), "--include", "logs/app.log")
        self.assertEqual(0, code, result and result["errors"])
        self.assertIn("logs/app.log", result["inventory"]["candidatePaths"])

    def test_application_included_evidence_file_published_unchanged_persists(self):
        app, run_path, base, store = self.application_run(["src/app.py"])
        plan = f"logs/Development/Owner__app/branches/main/plans/{RUN_ID}/implementation-plan.md"
        with mock.patch.object(validate_local_handoff, "configured_store", return_value=store):
            code, result, _ = run(str(run_path), "--repository-root", str(self.root), "--base", base, "--target-root", str(app), "--include", plan)
        self.assertEqual(0, code, result and result["errors"])
        self.assertIn(plan, result["inventory"]["persistedPaths"])

    def test_merges_count_on_the_remote_default_branch(self):
        app, _, _, _ = self.application_run(["src/app.py"])
        self.assertEqual([], validate_local_handoff.main_refs(app))
        git(app, "update-ref", "refs/remotes/origin/trunk", "HEAD")
        git(app, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        self.assertEqual(["refs/remotes/origin/trunk"], validate_local_handoff.main_refs(app))
        git(app, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertEqual(["refs/remotes/origin/trunk", "refs/remotes/origin/main"], validate_local_handoff.main_refs(app))

    def test_merges_count_on_the_remote_that_names_the_target_in_a_fork_checkout(self):
        app, _, _, _ = self.application_run(["src/app.py"])
        git(app, "remote", "set-url", "origin", "https://github.com/Contributor/app.git")
        git(app, "remote", "add", "upstream", "https://github.com/Owner/app.git")
        git(app, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(app, "update-ref", "refs/remotes/upstream/main", "HEAD")
        self.assertEqual(["refs/remotes/upstream/main"], validate_local_handoff.main_refs(app, "Owner/app"))
        self.assertEqual(["refs/remotes/origin/main"], validate_local_handoff.main_refs(app, "Owner/unnamed"))
        git(app, "remote", "set-url", "--push", "origin", "https://github.com/Owner/app.git")
        self.assertEqual(["refs/remotes/upstream/main"], validate_local_handoff.main_refs(app, "Owner/app"))

    def test_application_checkout_without_a_github_remote_is_refused(self):
        app, run_path, _, store = self.application_run(["src/app.py"])
        git(app, "remote", "remove", "origin")
        with mock.patch.object(validate_local_handoff, "configured_store", return_value=store):
            code, result, error = run(str(run_path), "--repository-root", str(self.root), "--base", self.base, "--target-root", str(app))
        self.assertEqual((2, None), (code, result))
        self.assertIn("is a checkout of no GitHub remote, not of the run's target Owner/app", error)

    def test_local_only_application_checkout_is_accepted_on_request_as_a_limitation(self):
        app, run_path, base, store = self.application_run(["src/app.py"])
        arguments = (str(run_path), "--repository-root", str(self.root), "--base", base, "--target-without-remote")
        with mock.patch.object(validate_local_handoff, "configured_store", return_value=store):
            code, result, error = run(*arguments, "--target-root", str(app))
            self.assertEqual((2, None), (code, result))
            self.assertIn("has origin", error)
            code, result, error = run(*arguments)
            self.assertEqual((2, None), (code, result))
            self.assertIn("--target-without-remote needs --target-root", error)
            git(app, "remote", "remove", "origin")
            code, result, _ = run(*arguments, "--target-root", str(app))
        self.assertEqual(0, code, result and result["errors"])
        self.assertEqual([f"{app} has no remote, so nothing proves that it holds Owner/app"], result["limitations"])
        self.assertIn("src/app.py", result["inventory"]["candidatePaths"])

    def test_agent_context_run_refuses_a_target_root(self):
        store, receipt = self.evidence_snapshot(TARGET)
        with mock.patch.object(validate_local_handoff, "configured_store", return_value=store):
            code, result, error = run(str(Path(receipt["root"]) / RUN), "--repository-root", str(self.root), "--target-root", str(self.root))
        self.assertEqual((2, None), (code, result))
        self.assertIn("--target-root is for a run of another repository", error)

    def test_application_base_is_a_commit_of_the_application_checkout(self):
        code, result, error, _, _ = self.application_check(["src/app.py"], base=self.base)
        self.assertEqual((2, None), (code, result))
        self.assertIn("rev-parse", error)

    def test_target_root_needs_an_evidence_snapshot(self):
        app = self.outside / "app"
        app.mkdir()
        code, result, error = self.check("--target-root", str(app))
        self.assertEqual((2, None), (code, result))
        self.assertIn("--target-root needs the run record in an evidence snapshot", error)

    def test_follow_up_run_of_an_earlier_plan_needs_no_new_plan(self):
        git(self.root, "add", PLAN)
        git(self.root, "commit", "--quiet", "-m", "docs(logs): earlier plan")
        follow_up = "20260929T210000Z-fixture-follow-up"
        run_path = f"{TARGET}/runs/{follow_up}.json"
        (self.root / RUN).unlink()
        self.save(record(runId=follow_up, filesModified=["docs/a.md", run_path]), run_path)
        code, result, _ = self.check(run_path=run_path)
        self.assertEqual(0, code, result["errors"])
        self.assertEqual(sorted(["docs/a.md", run_path]), result["inventory"]["candidatePaths"])

    def test_subdirectory_root_and_unreadable_record_are_errors(self):
        code, result, error = run(str(self.root / RUN), "--repository-root", str(self.root / "docs"))
        self.assertEqual((2, None), (code, result))
        self.assertIn("is not the top level of its Git checkout", error)
        self.write(RUN, "not json")
        code, result, error = self.check()
        self.assertEqual((2, None), (code, result))
        self.assertIn("cannot read the run record", error)


if __name__ == "__main__":
    unittest.main()
