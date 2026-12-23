from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import dev_run
import evidence_store as evidence
import learning_loop

TARGET = "logs/Development/owner__repo/branches/main"
RUN = "20261023T120000Z-example"
CONFIG = {"schemaVersion": 1, "repository": "owner/evidence", "branch": "main"}


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True, text=True).stdout.strip()


class EvidenceStoreTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.seed = self.base / "seed"
        self.seed.mkdir()
        git(self.seed, "init", "-q", "-b", "main")
        git(self.seed, "config", "user.name", "WBLD4A")
        git(self.seed, "config", "user.email", "test@example.invalid")
        git(self.seed, "config", "core.autocrlf", "false")
        git(self.seed, "config", "commit.gpgsign", "false")
        (self.seed / "README.md").write_text("Private evidence\n", encoding="utf-8")
        git(self.seed, "add", "README.md")
        git(self.seed, "commit", "-qm", "docs: initialize")
        self.remote = self.base / "remote.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.seed), str(self.remote)], capture_output=True, check=True)
        self.first = self.store("first")
        self.second = self.store("second")

    def remote_git_command(self, *args: str) -> list[str]:
        return ["git", "--git-dir", str(self.remote), *args]

    def remote_git(self, *args: str) -> str:
        return subprocess.run(self.remote_git_command(*args), capture_output=True, check=True, text=True).stdout.strip()

    def store(self, name: str):
        root = self.base / name
        shutil.copytree(self.seed, root)
        (root / ".agents").mkdir()
        (root / ".agents/evidence-store.json").write_text(json.dumps(CONFIG), encoding="utf-8")
        shutil.copy(ROOT / ".agents/instruction-index.json", root / ".agents/instruction-index.json")
        shutil.copytree(ROOT / "templates/development", root / "templates/development")
        return evidence.EvidenceStore(root, CONFIG, remote=str(self.remote))

    def write(self, snapshot: dict, relative: str, text: str) -> Path:
        path = Path(snapshot["root"]) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return path

    def publish(self, store, snapshot, path, text, *, run_id=RUN):
        self.write(snapshot, path, text)
        return store.publish(Path(snapshot["receipt"]), [path], "docs(logs): save evidence", run_id=run_id)

    def plan(self) -> str:
        text = dev_run.render_plan((ROOT / "templates/development/implementation-plan.md").read_text(encoding="utf-8"), RUN, "owner/repo", "2026-10-23T12:00:00Z")
        text = text.replace("`<PR, branch, Jira key, issue, or explicit request>`", "main")
        for field, value in (("Status", "ready"), ("Classification", "existing-behavior change"), ("Design checkpoint", "answered"), ("Questions asked to the user", "which scope?")):
            text = re.sub(rf"^- {field}: .*$", f"- {field}: `{value}`", text, flags=re.M)
        return text


class EvidenceIntegrationTests(EvidenceStoreTestCase):
    def test_scoped_sync_does_not_copy_unrelated_history_or_source(self):
        snapshot = self.first.sync(TARGET)
        path = TARGET + "/note.md"
        self.publish(self.first, snapshot, path, "hello\n")
        unrelated = self.first.sync("logs/PR_Reviewer")
        self.publish(self.first, unrelated, "logs/PR_Reviewer/old.md", "old\n")
        current = self.second.sync(TARGET)
        self.assertEqual("hello\n", (Path(current["root"]) / path).read_text())
        self.assertFalse((Path(current["root"]) / "README.md").exists())
        self.assertFalse((Path(current["root"]) / "logs/PR_Reviewer").exists())
        self.assertEqual(1, current["fileCount"])
        self.assertLess(len(json.dumps(current)), 1200)

    def test_a_path_outside_the_synchronized_target_is_refused_with_the_way_to_publish_it(self):
        plans = f"{TARGET}/plans/{RUN}"
        snapshot = self.first.sync(plans)
        other = "logs/Development/owner__repo/pr-7"
        head = self.remote_git("rev-parse", "main")
        single_target = f"synchronize a target that holds every selected path with `evidence_store.py sync --target {TARGET}`"
        unplaced = "logs/Development/owner__repo/note.md is outside every target layout (outside the pr-<number>"
        for paths, guidance, evidence_file, run_record in (
            ([f"{TARGET}/runs/{RUN}.json"], [single_target], True, True),
            ([f"{TARGET}/plans/20261023T130000Z-other/implementation-plan.md"], [single_target], True, False),
            ([f"{TARGET}/note.md"], [single_target], False, False),
            ([f"{TARGET}/runs/{RUN}.json", f"{other}/note.md"], [f"the selected paths belong to different targets ({TARGET}, {other})"], True, True),
            (["logs/PR_Reviewer/a/x.md", "logs/PR_Reviewer/b/y.md"], ["`evidence_store.py sync --target logs/PR_Reviewer`"], False, False),
            (["logs/PR_Reviewer/a/x.md", "logs/QA/y.md"], ["the selected paths belong to different targets (logs/PR_Reviewer/a, logs/QA)"], False, False),
            ([f"{TARGET}/runs/{RUN}.json", "logs/PR_Reviewer/a/x.md"], [f"the selected paths belong to different targets ({TARGET}, logs/PR_Reviewer/a)"], True, True),
            ([f"{TARGET}/note.md", "logs/Development/owner__repo/note.md"], [unplaced, f"synchronize a target that holds every other selected path with `evidence_store.py sync --target {TARGET}`"], False, False),
            (["logs/Development/other__repo/note.md", "logs/Development/owner__repo/note.md"], ["logs/Development/other__repo/note.md is outside every target layout (", f"), {unplaced}"], False, False),
            ([f"{other}/runs/{RUN}.json", f"{other}/x/y/z.md"], [f"{other}/x/y/z.md is outside every target layout (outside the pr-<number>", f"every other selected path with `evidence_store.py sync --target {other}`"], True, True),
            ([f"{TARGET}/note.md", "logs/top.md"], ["logs/top.md is outside every target layout (a file directly in logs)", f"every other selected path with `evidence_store.py sync --target {TARGET}`"], False, False),
            ([f"logs/QA/plans/{RUN}/review-plan.md"], [f"`evidence_store.py sync --target logs/QA/plans/{RUN}`"], True, False),
        ):
            with self.subTest(paths=paths):
                for path in paths:
                    self.write(snapshot, path, "{}\n")
                with self.assertRaises(evidence.EvidenceError) as raised:
                    self.first.publish(Path(snapshot["receipt"]), paths, "docs(logs): save evidence", run_id=RUN)
                message = str(raised.exception)
                self.assertIn(f"selected path is outside the synchronized target {plans}: {', '.join(paths)};", message)
                for fragment in guidance:
                    self.assertIn(fragment, message)
                self.assertNotRegex(message, r"sync --target logs(/Development(/[^/`]+)?)?`")
                self.assertEqual(evidence_file, "`dev_run.py publish <files>`" in message)
                self.assertEqual(run_record, "`delivery_plan.py close --run-record <file>`" in message)
        self.assertEqual(head, self.remote_git("rev-parse", "main"))

    def test_receipt_naming_the_old_name_of_a_moved_store_is_accepted(self):
        config = {**CONFIG, "repository": "wbl-org/agent-context-logs"}
        store = evidence.EvidenceStore(self.first.root, config, remote=str(self.remote))
        snapshot = store.sync(TARGET)
        receipt = Path(snapshot["receipt"])
        self.write(snapshot, TARGET + "/note.md", "hello\n")
        for name, accepted in (("owner/evidence", False), ("WBLD4A/agent-context-logs", True)):
            with self.subTest(name=name):
                receipt.write_text(json.dumps({**json.loads(receipt.read_text(encoding="utf-8")), "repository": name}), encoding="utf-8")
                if accepted:
                    self.assertEqual([TARGET + "/note.md"], store.changed_files(receipt))
                else:
                    with self.assertRaisesRegex(evidence.EvidenceError, "receipt does not match"):
                        store.changed_files(receipt)
        store.publish(receipt, [TARGET + "/note.md"], "docs(logs): save evidence", run_id=RUN)
        self.assertEqual("hello\n", (Path(self.second.sync(TARGET)["root"]) / TARGET / "note.md").read_text())

    def test_fresh_sync_observes_a_newer_plan_and_preserves_prior_snapshot(self):
        path = TARGET + "/plans/" + RUN + "/implementation-plan.md"
        first = self.first.sync(TARGET)
        self.publish(self.first, first, path, self.plan())
        before = self.second.sync(TARGET)
        fresh = self.first.sync(TARGET)
        self.publish(self.first, fresh, path, self.plan() + "\nAdditional coverage.\n")
        after = self.second.sync(TARGET)
        self.assertNotEqual(before["head"], after["head"])
        self.assertNotEqual((Path(before["root"]) / path).read_bytes(), (Path(after["root"]) / path).read_bytes())

    def test_publication_stages_evidence_that_a_global_exclude_ignores(self):
        excludes = self.base / "global-excludes"
        excludes.write_text("logs/\n", encoding="utf-8")
        configuration = self.base / "global-config"
        configuration.write_text(f"[core]\n\texcludesFile = {excludes.as_posix()}\n", encoding="utf-8")
        with patch.dict("os.environ", {"GIT_CONFIG_GLOBAL": str(configuration)}):
            result = self.publish(self.first, self.first.sync(TARGET), TARGET + "/first.md", "one\n")
        self.assertEqual("published", result["status"])
        self.assertEqual("one", self.remote_git("show", "main:" + TARGET + "/first.md"))

    def test_disjoint_writers_preserve_both_paths_and_unrelated_remote_tree(self):
        first, second = self.first.sync(TARGET), self.second.sync(TARGET)
        self.publish(self.first, first, TARGET + "/first.md", "one\n")
        result = self.publish(self.second, second, TARGET + "/second.md", "two\n")
        self.assertEqual("published", result["status"])
        snapshot = self.first.sync(TARGET)
        self.assertEqual(2, snapshot["fileCount"])
        self.assertEqual("Private evidence", self.remote_git("show", "main:README.md"))

    def test_push_race_rebuilds_from_the_new_parent(self):
        initial = self.first.sync(TARGET)
        contender = self.second.sync(TARGET)
        original = self.first.push
        calls = []
        def racing_push(commit):
            if not calls:
                self.publish(self.second, contender, TARGET + "/theirs.md", "theirs\n")
            calls.append(commit)
            return original(commit)
        with patch.object(self.first, "push", side_effect=racing_push):
            result = self.publish(self.first, initial, TARGET + "/ours.md", "ours\n")
        self.assertEqual(2, result["attempts"])
        self.assertEqual(2, self.second.sync(TARGET)["fileCount"])

    def test_same_path_conflict_preserves_remote_and_local_candidate(self):
        first, second = self.first.sync(TARGET), self.second.sync(TARGET)
        path = TARGET + "/shared.md"
        self.publish(self.first, first, path, "winner\n")
        with self.assertRaisesRegex(evidence.EvidenceError, "concurrent evidence conflict"):
            self.publish(self.second, second, path, "candidate\n")
        self.assertEqual("candidate\n", (Path(second["root"]) / path).read_text())
        self.assertEqual("winner", self.remote_git("show", "main:" + path))

    def test_correction_miner_retry_preserves_first_decisive_report(self):
        self.first.repository = self.second.repository = "wbl-org/agent-context-logs"
        target = learning_loop.REPORTS_PATH
        date = "2026-12-14"
        miner_path = f"{target}/{date}.json"
        weekly_path = f"{target}/weekly/{date}.json"
        ledger_path = f"{target}/ledger.json"
        first, second = self.first.sync(target), self.second.sync(target)
        window = {"since": "2026-12-07T07:30:00-05:00", "until": "2026-12-14T07:30:00-05:00", "days": 7}
        miner = {"window": window, "shellGuardSubagentEntries": {"large-file-printed-through-a-shell": 74}}
        decisive = {"date": date, "window": window, "subagentLesson": {
            "decision": "revise", "pendingReasons": [], "baselineCount": 98, "count": 74,
            "evidence": {"baselineSince": "2026-11-16T07:30:00-05:00",
                         "baselineUntil": "2026-11-23T07:30:00-05:00"},
        }}
        pending = {**decisive, "subagentLesson": {"decision": "pending", "pendingReasons": ["baseline-unverified"]}}
        ledger = {"schemaVersion": 1, "entries": []}
        paths = [miner_path, weekly_path, ledger_path]
        for snapshot, report in ((first, decisive), (second, pending)):
            for path, value in ((miner_path, miner), (weekly_path, report), (ledger_path, ledger)):
                self.write(snapshot, path, json.dumps(value))
        published = self.first.publish(Path(first["receipt"]), paths, "docs(logs): weekly learning-loop report", run_id=RUN)
        self.assertEqual("published", published["status"])
        with self.assertRaisesRegex(evidence.EvidenceError, "concurrent evidence conflict"):
            self.second.publish(Path(second["receipt"]), paths, "docs(logs): weekly learning-loop report", run_id=RUN)

        # A fresh receipt must not let the losing run replace either report.
        retry = self.second.sync(target)
        self.assertEqual(decisive, json.loads((Path(retry["root"]) / weekly_path).read_text(encoding="utf-8")))
        self.assertEqual("current", self.second.publish(Path(retry["receipt"]), paths,
                         "docs(logs): weekly learning-loop report", run_id=RUN)["status"])
        for path, value in ((weekly_path, pending), (miner_path, {**miner, "shellGuardSubagentEntries": {}})):
            with self.subTest(path=path):
                retry = self.second.sync(target)
                self.write(retry, path, json.dumps(value))
                with self.assertRaisesRegex(evidence.EvidenceError, "immutable evidence cannot be replaced"):
                    self.second.publish(Path(retry["receipt"]), [path],
                                        "docs(logs): weekly learning-loop report", run_id=RUN)
                self.assertEqual(published["head"], self.remote_git("rev-parse", "main"))

        # Resume the published decision and reconcile the ledger separately.
        retry = self.second.sync(target)
        root = Path(retry["root"])
        receipt = Path(retry["receipt"])
        gate = learning_loop.subagent_closeout(root / weekly_path, receipt)
        self.assertEqual("action-required", gate["status"])
        self.assertIn(published["head"], gate["reportUrl"])
        self.assertEqual(decisive, json.loads(self.remote_git("show", f'{published["head"]}:{weekly_path}')))
        self.assertEqual(miner, json.loads((root / miner_path).read_text(encoding="utf-8")))
        self.write(retry, ledger_path, json.dumps(ledger, indent=2))
        self.assertEqual("published", self.second.publish(receipt, [ledger_path],
                         "docs(logs): reconcile learning-loop ledger", run_id=RUN)["status"])
        fresh = self.second.sync(target)
        correction = "b" * 40
        ready = learning_loop.subagent_closeout(Path(fresh["root"]) / weekly_path, Path(fresh["receipt"]), correction)
        self.assertEqual("ready-to-close", ready["status"])
        self.assertEqual("revise", ready["decision"])
        self.assertIn(correction, ready["correctionUrl"])
        self.assertEqual(decisive, json.loads(self.remote_git("show", "main:" + weekly_path)))

    def test_subagent_closeout_reservation_serializes_independent_runs(self):
        self.first.repository = self.second.repository = "wbl-org/agent-context-logs"
        target = learning_loop.REPORTS_PATH
        path = f"{target}/weekly/2026-12-14.json"
        report = {"date": "2026-12-14", "window": {
            "since": "2026-12-07T07:30:00-05:00", "until": "2026-12-14T07:30:00-05:00", "days": 7},
            "subagentLesson": {"decision": "revise", "pendingReasons": [], "evidence": {
                "baselineSince": "2026-11-16T07:30:00-05:00", "baselineUntil": "2026-11-23T07:30:00-05:00"}}}
        self.publish(self.first, self.first.sync(target), path, json.dumps(report))
        for store in (self.first, self.second):
            fresh = store.sync(target)
            self.assertEqual("action-required", learning_loop.subagent_closeout(
                Path(fresh["root"]) / path, Path(fresh["receipt"]))["status"])

        # Both have read the same decisive report before any correction exists.
        # Interleave a real competing Git push after A's free-state read.
        first_push = self.first.push
        winner = {}

        def interleave(commit):
            winner.update(self.second.subagent_closeout_lock("acquire"))
            return first_push(commit)

        with patch.object(self.first, "push", side_effect=interleave):
            loser = self.first.subagent_closeout_lock("acquire")
        self.assertEqual("acquired", winner["status"])
        self.assertEqual({"status": "held", "owner": winner["owner"]}, loser)
        self.assertEqual(loser, self.first.subagent_closeout_lock("acquire"))
        self.assertEqual("not-owner", self.first.subagent_closeout_lock(
            "release", "00000000-0000-0000-0000-000000000000")["status"])

        # The winner performs the simulated external correction and release
        # once, using actual Git objects in the fixture's governance checkout.
        # The loser was refused before either of these objects existed.
        git(self.seed, "commit", "--allow-empty", "-m", "fix: guidance for issue 263")
        correction = git(self.seed, "rev-parse", "HEAD")
        git(self.seed, "tag", "subagent-guidance-release", correction)

        # A simulated interruption leaves durable ownership, including after
        # another fresh sync. Recovery releases only after the owner is stopped.
        self.assertEqual(loser, self.first.subagent_closeout_lock("status"))
        self.assertEqual("released", self.second.subagent_closeout_lock("release", winner["owner"])["status"])
        resumed = self.first.subagent_closeout_lock("acquire")
        self.assertEqual("acquired", resumed["status"])
        self.assertNotEqual(winner["owner"], resumed["owner"])
        self.assertEqual("not-owner", self.second.subagent_closeout_lock("release", winner["owner"])["status"])
        self.assertEqual({"status": "held", "owner": resumed["owner"]}, self.second.subagent_closeout_lock("status"))

        # Once acquired, a recovering run rereads the existing release and
        # correction rather than repeating them. No second commit/tag is made.
        fresh = self.first.sync(target)
        existing = git(self.seed, "rev-parse", "subagent-guidance-release^{commit}")
        self.assertEqual(correction, existing)
        self.assertEqual("2", git(self.seed, "rev-list", "--count", "HEAD"))
        self.assertEqual("subagent-guidance-release", git(self.seed, "tag", "--list"))
        ready = learning_loop.subagent_closeout(Path(fresh["root"]) / path, Path(fresh["receipt"]), existing)
        self.assertEqual("ready-to-close", ready["status"])
        self.assertIn(correction, ready["correctionUrl"])
        self.assertEqual(report, json.loads(self.remote_git("show", "main:" + path)))
        self.assertEqual("released", self.first.subagent_closeout_lock("release", resumed["owner"])["status"])

    def test_a_snapshot_republishes_a_path_it_published(self):
        snapshot = self.first.sync(TARGET)
        path = TARGET + "/plans/" + RUN + "/implementation-plan.md"
        self.publish(self.first, snapshot, path, self.plan())
        result = self.publish(self.first, snapshot, path, self.plan() + "\nApproved.\n")
        self.assertEqual(("published", 1), (result["status"], result["changedCount"]))
        self.assertTrue(self.remote_git("show", "main:" + path).endswith("Approved."))

    def test_a_write_after_this_snapshot_published_a_path_still_conflicts(self):
        snapshot = self.first.sync(TARGET)
        path = TARGET + "/shared.md"
        self.publish(self.first, snapshot, path, "ours\n")
        self.publish(self.second, self.second.sync(TARGET), path, "theirs\n")
        with self.assertRaisesRegex(evidence.EvidenceError, "concurrent evidence conflict"):
            self.publish(self.first, snapshot, path, "ours again\n")
        self.assertEqual("theirs", self.remote_git("show", "main:" + path))

    def test_equal_concurrent_bytes_are_idempotent(self):
        first, second = self.first.sync(TARGET), self.second.sync(TARGET)
        path = TARGET + "/shared.md"
        head = self.publish(self.first, first, path, "same\n")["head"]
        result = self.publish(self.second, second, path, "same\n")
        self.assertEqual(("current", head, 0), (result["status"], result["head"], result["changedCount"]))

    def test_lost_push_acknowledgement_is_verified_without_duplicate_commit(self):
        snapshot = self.first.sync(TARGET)
        original = self.first.push
        def lost_ack(commit):
            result = original(commit)
            return subprocess.CompletedProcess(result.args, 1, result.stdout, result.stderr)
        with patch.object(self.first, "push", side_effect=lost_ack):
            result = self.publish(self.first, snapshot, TARGET + "/one.md", "one\n")
        self.assertEqual(1, result["attempts"])
        self.assertEqual("2", self.remote_git("rev-list", "--count", "main"))

    def test_a_push_that_lands_then_times_out_is_verified_as_published(self):
        snapshot = self.first.sync(TARGET)
        run = evidence.run_bounded

        def landed_then_timed_out(arguments, *positional, **options):
            completed = run(arguments, *positional, **options)
            if "push" in arguments:
                raise subprocess.TimeoutExpired(arguments, options.get("timeout"))
            return completed

        with patch.object(evidence, "run_bounded", side_effect=landed_then_timed_out):
            result = self.publish(self.first, snapshot, TARGET + "/one.md", "one\n")
        self.assertEqual(("published", 1), (result["status"], result["attempts"]))
        self.assertEqual("one", self.remote_git("show", "main:" + TARGET + "/one.md"))

    def test_equal_race_does_not_claim_an_unpublished_candidate_commit(self):
        initial = self.first.sync(TARGET)
        contender = self.second.sync(TARGET)
        path = TARGET + "/same.md"
        original = self.first.push
        def equal_race(commit):
            self.write(contender, path, "same\n")
            self.second.publish(Path(contender["receipt"]), [path], "docs(logs): concurrent equal evidence", run_id=RUN)
            return original(commit)
        with patch.object(self.first, "push", side_effect=equal_race):
            result = self.publish(self.first, initial, path, "same\n")
        self.assertEqual("current", result["status"])
        self.assertNotIn("commit", result)


class DevelopmentLayoutTests(unittest.TestCase):
    def test_new_development_paths_follow_the_target_layout(self):
        run = "20261118T000000Z-x"
        for path in (
            f"logs/Development/owner__repo/pr-12/plans/{run}/implementation-plan.md",
            f"logs/Development/owner__repo/tasks/PROJ-4/runs/{run}.json",
            f"logs/Development/WBLD4A__agent-context/branches/agent%2Fx/metrics/{run}/20261118T000000Z.json",
            "logs/PR_Reviewer/owner__repo/branches/main/plans/x/review-plan.md",
        ):
            with self.subTest(path=path):
                self.assertIsNone(evidence.development_layout_error(evidence.PurePosixPath(path)))
        for path, reason in (
            (f"logs/Development/wbl-org__agent-context/plans/{run}/implementation-plan.md", "the evidence directory of wbl-org/agent-context is WBLD4A__agent-context"),
            (f"logs/Development/owner__repo/plans/{run}/implementation-plan.md", "outside the pr-<number>, tasks/<jira-key>, or branches/<encoded-branch> target layout"),
            (f"logs/Development/owner__repo/branches/agent/x/runs/{run}.json", "outside the pr-<number>"),
            (f"logs/Development/owner__repo/tasks/proj-4/runs/{run}.json", "outside the pr-<number>"),
            (f"logs/Development/repo/pr-1/runs/{run}.json", "not under logs/Development/<owner>__<repository>"),
        ):
            with self.subTest(path=path):
                self.assertIn(reason, evidence.development_layout_error(evidence.PurePosixPath(path)))

    def test_sections_are_read_from_the_target_position(self):
        run = "20261118T000000Z-x"
        for path, section in (
            (f"logs/Development/owner__repo/branches/metrics/runs/{run}.json", ("runs", run)),
            (f"logs/Development/owner__repo/branches/runs/plans/{run}/implementation-plan.md", ("plans", run)),
            (f"logs/Development/owner__repo/branches/plans/metrics/{run}/20261118T000000Z.json", ("metrics", run)),
            ("logs/Development/owner__repo/branches/metrics/state.json", None),
            (f"logs/Development/owner__repo/plans/{run}/implementation-plan.md", ("plans", run)),
            (f"logs/PR_Reviewer/owner__repo/runs/{run}.json", ("runs", run)),
            (f"logs/PR_Reviewer/owner__repo/metrics/{run}/sub/20261118T000000Z.json", ("metrics", "sub")),
        ):
            with self.subTest(path=path):
                self.assertEqual(evidence.evidence_section(evidence.PurePosixPath(path)), section)

    def test_earlier_evidence_keeps_its_place(self):
        run = "20261118T000000Z-x"
        relative = f"logs/Development/wbl-org__agent-context/plans/{run}/notes.json"
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / relative).parent.mkdir(parents=True)
            (workspace / relative).write_text("{}\n", encoding="utf-8")
            store = type("Store", (), {"cache": workspace, "root": ROOT})()
            with self.assertRaisesRegex(evidence.EvidenceError, "the evidence directory of wbl-org/agent-context"):
                evidence.EvidenceStore.validate_candidates(store, workspace, [relative], run)
            sibling = f"logs/Development/wbl-org__agent-context/plans/{run}/implementation-plan.md"
            hashes = evidence.EvidenceStore.validate_candidates(store, workspace, [relative], run, frozenset({sibling}))
            self.assertEqual(list(hashes), [relative])
            deeper = f"logs/Development/wbl-org__agent-context/plans/{run}/extra/notes.json"
            (workspace / deeper).parent.mkdir(parents=True)
            (workspace / deeper).write_text("{}\n", encoding="utf-8")
            with self.assertRaisesRegex(evidence.EvidenceError, "the evidence directory of wbl-org/agent-context"):
                evidence.EvidenceStore.validate_candidates(store, workspace, [deeper], run, frozenset({sibling}))


class SnapshotStoreRootTests(unittest.TestCase):
    def test_a_snapshot_names_the_checkout_whose_cache_holds_it(self):
        with tempfile.TemporaryDirectory() as temporary:
            main = Path(temporary).resolve() / "main"
            snapshot = main / ".cache" / "evidence-store" / "workspaces" / "snapshot-1"
            self.assertEqual(main, evidence.snapshot_store_root(snapshot))
            self.assertEqual(main, evidence.snapshot_store_root(snapshot / "logs" / "Development"))
            self.assertIsNone(evidence.snapshot_store_root(main / "logs"))


class NetworkPromptTests(EvidenceStoreTestCase):
    def test_only_the_commands_that_reach_the_remote_run_without_a_prompt(self):
        store = self.store("prompt-guard")
        done = subprocess.CompletedProcess([], 0, b"", b"")
        with patch.object(evidence, "run_bounded", return_value=done) as run:
            store.git("fetch", "--quiet")
            store.git("push", "--porcelain")
            store.git("rev-parse", "HEAD")
            store.git("fetch", env={"FIXTURE_TOKEN_HEADER": "fixture-value"})
        fetch, push, local, supplied = (call.kwargs["env"] for call in run.call_args_list)
        for environment in (fetch, push, supplied):
            self.assertEqual(environment["GIT_ASKPASS"], "")
            self.assertEqual(environment["GIT_LITERAL_PATHSPECS"], "1")
        self.assertNotEqual(local.get("GIT_ASKPASS"), "")
        self.assertEqual(supplied["FIXTURE_TOKEN_HEADER"], "fixture-value")


if __name__ == "__main__":
    unittest.main()
