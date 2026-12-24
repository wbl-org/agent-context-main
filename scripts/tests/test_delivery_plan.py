from __future__ import annotations

import contextlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import delivery_plan
import dev_run
import evidence_store
from scripts.tests.support import git

RUN_ID = "20261101T050000Z-deliver"
TARGET = "logs/Development/owner__repo/branches/feature%2Fx"
PLAN_DIRECTORY = f"{TARGET}/plans/{RUN_ID}"
PLAN = f"{PLAN_DIRECTORY}/delivery-plan.md"
IMPLEMENTATION_PLAN = f"{PLAN_DIRECTORY}/implementation-plan.md"
RECORD = f"{TARGET}/runs/{RUN_ID}.json"
CONFIG = {"schemaVersion": 1, "repository": "owner/evidence", "branch": "main"}
FINGERPRINT = "sha256:" + "e" * 64
NOW = "2026-11-01T06:30:00Z"
LEDGER_HEADER = "| # | Stage | Owner | Context | Outcome | Evidence | Recorded at |\n|---|---|---|---|---|---|---|\n"
INTAKE_ROW = "| 1 | intake | task-delivery-controller | controller | intake recorded | base main | 2026-11-01T05:00:00Z |"
PLAN_ROW = "| 2 | plan | implementation-planner | controller | plan ready | implementation-plan.md | 2026-11-01T05:10:00Z |"
CLOSE_ROW = f"close|agent-context-maintainer|controller|closed|runs/{RUN_ID}.json"


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def delivery_plan_text(session: str = "RUNNING", rows: tuple[str, ...] = (INTAKE_ROW, PLAN_ROW)) -> str:
    text = (ROOT / "templates" / "development" / "delivery-plan.md").read_text(encoding="utf-8")
    for placeholder, value in (
        ("`<run-id>`", f"`{RUN_ID}`"),
        ("`<owner>/<repository>`", "`owner/repo`"),
        ("`<Jira key, issue, branch, or explicit request>`", "`feature/x`"),
        ("`<ISO-8601 timestamp>`", "`2026-11-01T05:00:00Z`"),
    ):
        text = text.replace(placeholder, value)
    for name, value in (
        ("Status", "ready"),
        ("Publication level", "ready"),
        ("Session status", session),
        ("Instruction fingerprint", FINGERPRINT),
    ):
        text = re.sub(rf"^- {name}: .*$", f"- {name}: `{value}`", text, flags=re.M)
    return text.replace(LEDGER_HEADER, LEDGER_HEADER + "".join(row + "\n" for row in rows))


def implementation_plan_text() -> str:
    template = (ROOT / "templates" / "development" / "implementation-plan.md").read_text(encoding="utf-8")
    text = dev_run.render_plan(template, RUN_ID, "owner/repo", "2026-11-01T05:00:00Z")
    text = text.replace("`<PR, branch, Jira key, issue, or explicit request>`", "`feature/x`")
    for name, value in (("Status", "ready"), ("Classification", "existing-behavior change"), ("Design checkpoint", "answered"), ("Questions asked to the user", "which scope?")):
        text = re.sub(rf"^- {name}: .*$", f"- {name}: `{value}`", text, flags=re.M)
    return text


def run_record(**changes: object) -> dict:
    record = json.loads((ROOT / "templates" / "development" / "run.json").read_text(encoding="utf-8"))
    record.update(
        {
            "runId": RUN_ID,
            "startedAt": "2026-11-01T05:00:00Z",
            "completedAt": NOW,
            "workflow": "task-delivery-controller",
            "runtimeProfile": "claude-local",
            "planPath": f"plans/{RUN_ID}/implementation-plan.md",
            "repositoryStatus": "repository-complete",
            "result": "completed",
        }
    )
    record["target"] = {**record["target"], "repository": "owner/repo", "branch": "feature/x"}
    record["sourceSnapshot"] = {**record["sourceSnapshot"], "processedHead": None, "instructionFingerprint": FINGERPRINT}
    record.update(changes)
    return record


def publish_evidence(store: evidence_store.EvidenceStore, files: dict[str, str], scope: str = PLAN_DIRECTORY) -> None:
    snapshot = store.sync(scope)
    for relative, text in files.items():
        write(Path(snapshot["root"]) / relative, text)
    store.publish(Path(snapshot["receipt"]), list(files), "docs(logs): seed delivery evidence", run_id=RUN_ID)


def main(*arguments: str, store: object = None) -> tuple[int, dict | None, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with mock.patch.object(delivery_plan, "configured_store", return_value=store), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = delivery_plan.main(list(arguments))
    output = stdout.getvalue()
    return code, json.loads(output) if output else None, stderr.getvalue()


class EditingTests(unittest.TestCase):
    def rows(self, *values: str) -> tuple[dict[str, str], ...]:
        return tuple(delivery_plan.parse_row(value) for value in values)

    def test_rows_follow_the_recorded_rows_without_changing_them(self):
        text = delivery_plan_text()
        edited, numbers = delivery_plan.append_rows(
            text, self.rows("implement|task-resolver|controller|validated|8 files", "`test-plan`|test-planner|`subagent`|ready|a \\| b"), NOW
        )
        self.assertEqual([3, 4], numbers)
        self.assertEqual(
            text
            + "| 3 | implement | task-resolver | controller | validated | 8 files | 2026-11-01T06:30:00Z |\n"
            + "| 4 | test-plan | test-planner | subagent | ready | a \\| b | 2026-11-01T06:30:00Z |\n",
            edited,
        )

    def test_an_empty_ledger_starts_at_one(self):
        edited, numbers = delivery_plan.append_rows(delivery_plan_text(rows=()), self.rows("intake|task-delivery-controller|controller|recorded|base"), NOW)
        self.assertEqual([1], numbers)
        self.assertTrue(edited.endswith(LEDGER_HEADER + "| 1 | intake | task-delivery-controller | controller | recorded | base | 2026-11-01T06:30:00Z |\n"))

    def test_line_endings_and_text_after_the_table_are_kept(self):
        text = (delivery_plan_text() + "\nNotes after the ledger.\n").replace("\n", "\r\n")
        edited, _ = delivery_plan.append_rows(text, self.rows("implement|task-resolver|controller|done|commit 1a2b3c4d5e6f"), NOW)
        self.assertEqual(
            text.replace(
                PLAN_ROW + "\r\n",
                PLAN_ROW + "\r\n| 3 | implement | task-resolver | controller | done | commit 1a2b3c4d5e6f | 2026-11-01T06:30:00Z |\r\n",
            ),
            edited,
        )
        unterminated = delivery_plan_text().rstrip("\n")
        edited, _ = delivery_plan.append_rows(unterminated, self.rows("implement|task-resolver|controller|done|tests"), NOW)
        self.assertEqual(unterminated + "\n| 3 | implement | task-resolver | controller | done | tests | 2026-11-01T06:30:00Z |\n", edited)

    def test_state_values_replace_only_their_own_lines(self):
        text = delivery_plan_text()
        state = delivery_plan.parse_state(["current-stage=implement", "Pull request=`#57`", "waiting_for=new session from handoff test"])
        edited = delivery_plan.set_state(text, state)
        self.assertEqual(
            [
                ("- Current stage: `intake`", "- Current stage: `implement`"),
                ("- Pull request: `none`", "- Pull request: `#57`"),
                ("- Waiting for: `nothing`", "- Waiting for: `new session from handoff test`"),
            ],
            [(old, new) for old, new in zip(text.splitlines(), edited.splitlines()) if old != new],
        )
        self.assertEqual(len(text.splitlines()), len(edited.splitlines()))

    def test_the_plan_structure_is_required(self):
        text = delivery_plan_text()
        row = self.rows("implement|task-resolver|controller|done|tests")
        with self.assertRaisesRegex(delivery_plan.DeliveryPlanError, "exactly one ## Stage ledger section"):
            delivery_plan.append_rows(text.replace("## Stage ledger", "## Ledger"), row, NOW)
        with self.assertRaisesRegex(delivery_plan.DeliveryPlanError, "holds no table"):
            delivery_plan.append_rows(text.split("| # |")[0], row, NOW)
        with self.assertRaisesRegex(delivery_plan.DeliveryPlanError, "lacks its separator row"):
            delivery_plan.append_rows(delivery_plan_text(rows=()).replace("|---|---|---|---|---|---|---|\n", ""), row, NOW)
        with self.assertRaisesRegex(delivery_plan.DeliveryPlanError, "exactly one Waiting for line"):
            delivery_plan.set_state(text.replace("- Waiting for: `nothing`\n", ""), {"Waiting for": "nothing"})
        with self.assertRaisesRegex(delivery_plan.DeliveryPlanError, "exactly one Pull request line"):
            delivery_plan.set_state(text.replace("- Pull request: `none`\n", "- Pull request: `none`\n- Pull request: `#1`\n"), {"Pull request": "#2"})

    def test_recorded_at_is_utc_to_the_second(self):
        self.assertEqual("2026-11-01T10:30:00Z", delivery_plan.recorded_at("2026-11-01T06:30:00-04:00"))
        self.assertEqual("2026-11-01T06:30:00Z", delivery_plan.recorded_at(None, datetime(2026, 11, 1, 6, 30, 0, 999, tzinfo=timezone.utc)))


class ArgumentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.record = write(self.directory / "run.json", json.dumps(run_record()))

    def refused(self, *arguments: str) -> str:
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(delivery_plan, "configured_store") as configured, contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = delivery_plan.main(list(arguments))
        self.assertEqual((2, ""), (code, stdout.getvalue()))
        configured.assert_not_called()
        return stderr.getvalue()

    def test_rows_with_unknown_values_or_full_shas_are_refused_before_synchronization(self):
        for row, message in (
            ("deploy|yeet|controller|done|x", "unknown ledger stage 'deploy'"),
            ("review|pr-reviewer|reviewer|done|x", "unknown ledger context 'reviewer'"),
            ("review|pr-reviewer|subagent|approved at " + "a" * 40 + "|x", "full 40-character commit SHA"),
            ("review|pr-reviewer|subagent|approved", "needs the 5 fields"),
            ("review|pr-reviewer|subagent| |x", "the row's outcome is empty"),
            ("review|pr-reviewer|subagent|line\nbreak|x", "must fit on one line"),
        ):
            with self.subTest(row=row):
                self.assertIn(message, self.refused("record", "--plan", PLAN, "--row", row))

    def test_every_line_boundary_is_refused_before_synchronization(self):
        for boundary in ("\u2028", "\u2029", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\r"):
            with self.subTest(boundary=hex(ord(boundary))):
                named = f"must fit on one line, without a line break or a line separator: it holds U+{ord(boundary):04X}"
                self.assertIn(named, self.refused("record", "--plan", PLAN, "--row", f"review|pr-reviewer|subagent|one{boundary}two|x"))
                self.assertIn(named, self.refused("record", "--plan", PLAN, "--state", f"Pull request=#1{boundary}#2"))

    def test_cells_keep_escaped_pipes_and_stage_and_context_lose_backticks(self):
        self.assertEqual(
            {"stage": "review", "owner": "`pr-reviewer`", "context": "subagent", "outcome": "a \\| b", "evidence": "PR #57"},
            delivery_plan.parse_row(" `review` | `pr-reviewer` | `subagent` | a \\| b | PR #57 "),
        )

    def test_state_fields_accept_aliases_and_refuse_unknown_values(self):
        self.assertEqual(
            {
                "Session status": "RUNNING",
                "Correction cycles used": "2",
                "Instruction fingerprint": FINGERPRINT,
                "Waiting for": "new session from handoff test",
            },
            delivery_plan.parse_state(
                ["session-status=`RUNNING`", "CORRECTION_CYCLES_USED=2", f"Instruction fingerprint={FINGERPRINT}", "waiting for=new session from handoff test"]
            ),
        )
        for value, message in (
            ("status=RUNNING", "unknown session-state field 'status'"),
            ("Session status", "needs <field>=<value>"),
            ("current-stage=deploy", "the current stage must be one of"),
            ("Session status=DONE", "the session status must be one of"),
            ("Review iterations started=-1", "must be a non-negative integer"),
            ("Instruction fingerprint=sha256:abc", "sha256:<64 lowercase hexadecimal digits>"),
            ("Waiting for=checks", "Waiting for must be nothing"),
            ("Waiting for=new session from handoff deploy", "Waiting for must be nothing"),
            ("Waiting for=successor launch from handoff deploy", "Waiting for must be nothing"),
            ("Pull request=#1 `draft`", "cannot hold a backtick"),
            ("Pull request=" + "b" * 40, "full 40-character commit SHA"),
            ("Pull request=", "the Pull request value is empty"),
        ):
            with self.subTest(value=value):
                self.assertIn(message, self.refused("record", "--plan", PLAN, "--state", value))
        self.assertIn("given twice", self.refused("record", "--plan", PLAN, "--state", "pull-request=#1", "--state", "Pull request=#2"))

    def test_coordinator_merge_turn_wait_is_accepted(self):
        state = delivery_plan.parse_state(["Waiting for=coordinator merge turn"])
        self.assertEqual({"Waiting for": "coordinator merge turn"}, state)
        self.assertIn("- Waiting for: `coordinator merge turn`", delivery_plan.set_state(delivery_plan_text(), state))
        self.assertIn("Waiting for must be nothing", self.refused("record", "--plan", PLAN, "--state", "Waiting for=coordinator merge"))

    def test_every_handoff_pause_is_accepted(self):
        for phase in delivery_plan.HANDOFF_PHASES:
            for prefix in ("new session",):
                with self.subTest(phase=phase, prefix=prefix):
                    value = f"{prefix} from handoff {phase}"
                    state = delivery_plan.parse_state([f"Waiting for={value}"])
                    self.assertEqual({"Waiting for": value}, state)
                    edited = delivery_plan.set_state(delivery_plan_text(), state)
                    self.assertIn(f"- Waiting for: `{value}`", edited)

    def test_record_leaves_the_close_to_the_close_command(self):
        for arguments in (("--row", CLOSE_ROW), ("--state", "Session status=SUCCESS")):
            with self.subTest(arguments=arguments):
                self.assertIn("record never closes a delivery", self.refused("record", "--plan", PLAN, *arguments))
        self.assertIn("nothing to record", self.refused("record", "--plan", PLAN))

    def test_close_needs_one_final_close_row_a_terminal_status_and_a_record_of_the_run(self):
        command = ("close", "--plan", PLAN, "--run-record", str(self.record))
        close_row, status = ("--row", CLOSE_ROW), ("--state", "Session status=SUCCESS")
        self.assertIn("exactly one close row", self.refused(*command, *status))
        self.assertIn("exactly one close row", self.refused(*command, *close_row, "--row", "ready|yeet|controller|ready|PR #57", *status))
        self.assertIn("exactly one close row", self.refused(*command, *close_row, *close_row, *status))
        self.assertIn("with a terminal status", self.refused(*command, *close_row))
        self.assertIn("with a terminal status", self.refused(*command, *close_row, "--state", "Session status=RUNNING"))
        other = write(self.directory / "other.json", json.dumps(run_record(runId="20261101T040000Z-other")))
        self.assertIn("belongs to run '20261101T040000Z-other'", self.refused("close", "--plan", PLAN, "--run-record", str(other), *close_row, *status))
        for path in (write(self.directory / "broken.json", "["), self.directory / "missing.json"):
            with self.subTest(path=path.name):
                self.assertIn("cannot read the run record", self.refused("close", "--plan", PLAN, "--run-record", str(path), *close_row, *status))

    def test_plan_handoff_time_and_message_are_checked(self):
        row = ("--row", "implement|task-resolver|controller|done|tests")
        for plan, message in (
            (PLAN.replace("/", "\\"), "logical evidence path with forward slashes"),
            (PLAN.replace("delivery-plan.md", "implementation-plan.md"), "plans/<run-id>/delivery-plan.md"),
            (f"logs/PR_Reviewer/owner__repo/pr-1/plans/{RUN_ID}/delivery-plan.md", "plans/<run-id>/delivery-plan.md"),
            (PLAN.replace(RUN_ID, "bad..run"), "plans/<run-id>/delivery-plan.md"),
        ):
            with self.subTest(plan=plan):
                self.assertIn(message, self.refused("record", "--plan", plan, *row))
        handoff = write(self.directory / "handoff.md", "Next stage: test.\n")
        for value, message in (
            (f"deploy={handoff}", "phase among plan, implement, test, review"),
            (str(handoff), "phase among plan, implement, test, review"),
            (f"test={self.directory / 'missing.md'}", "cannot read the handoff file"),
            (f"test={write(self.directory / 'sha.md', 'Head ' + 'c' * 40 + chr(10))}", "full 40-character commit SHA"),
            (f"test={write(self.directory / 'empty.md', chr(10))}", "is empty"),
        ):
            with self.subTest(value=value):
                self.assertIn(message, self.refused("record", "--plan", PLAN, "--handoff", value))
        self.assertIn("ISO-8601 time with a timezone", self.refused("record", "--plan", PLAN, *row, "--recorded-at", "2026-11-01T06:30:00"))
        self.assertIn("invalid commit message", self.refused("record", "--plan", PLAN, *row, "--message", "update the plan"))

    def test_close_checks_the_handoff_of_the_working_directory_worktree(self):
        worktree = Path("worktree-under-test")
        stores, closes = [], []

        def close(request, store, root, *arguments):
            closes.append(root)
            return {}, 0

        def store_of(root):
            stores.append(root)
            return object()

        with (
            mock.patch.object(delivery_plan, "handoff_checkout", return_value=worktree, create=True) as handoff_checkout,
            mock.patch.object(delivery_plan, "close", side_effect=close),
            mock.patch.object(delivery_plan, "configured_store", side_effect=store_of),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = delivery_plan.main(["close", "--plan", PLAN, "--row", CLOSE_ROW, "--state", "Session status=SUCCESS"])
        self.assertEqual(0, code)
        handoff_checkout.assert_called_once_with(None)
        self.assertEqual([delivery_plan.CHECKOUT], stores)
        self.assertEqual([worktree], closes)

    def test_a_checkout_without_evidence_configuration_is_refused(self):
        code, report, error = main("record", "--plan", PLAN, "--state", "current-stage=plan", "--repository-root", str(self.directory))
        self.assertEqual((2, None), (code, report))
        self.assertIn("no evidence-store configuration", error)


class EvidenceTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template_directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.template_directory.cleanup)
        template = Path(cls.template_directory.name)
        root = template / "root"
        root.mkdir()
        git(root, "init", "-q", "-b", "main")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
            git(root, "config", key, value)
        for relative in (".agents/instruction-index.json", ".agents/lifecycle.json"):
            write(root / relative, (ROOT / relative).read_text(encoding="utf-8"))
        write(root / ".agents/evidence-store.json", json.dumps(CONFIG))
        write(root / ".gitignore", ".cache/\nlogs/Development/**/state.json\n")
        git(root, "add", "--all")
        git(root, "commit", "-qm", "docs: base")
        subprocess.run(["git", "clone", "-q", "--bare", str(root), str(template / "evidence.git")], capture_output=True, check=True)
        store = evidence_store.EvidenceStore(root, CONFIG, remote=str(template / "evidence.git"))
        publish_evidence(store, {IMPLEMENTATION_PLAN: implementation_plan_text(), PLAN: delivery_plan_text()})
        cls.template = template

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        shutil.copytree(self.template, self.base, dirs_exist_ok=True)
        self.root = self.base / "root"
        self.remote = self.base / "evidence.git"
        self.store = evidence_store.EvidenceStore(self.root, CONFIG, remote=str(self.remote))

    def run_main(self, *arguments: str) -> tuple[int, dict | None, str]:
        return main(*arguments, "--repository-root", str(self.root), "--recorded-at", NOW, store=self.store)

    def remote_file(self, relative: str) -> str:
        return subprocess.run(["git", "-C", str(self.remote), "show", f"main:{relative}"], capture_output=True, check=True).stdout.decode("utf-8")

    def remote_head(self) -> str:
        return git(self.remote, "rev-parse", "main")

    def commit_count(self) -> int:
        return int(git(self.remote, "rev-list", "--count", "main"))


class RecordPublicationTests(EvidenceTestCase):
    def test_rows_state_and_handoff_are_published_in_one_commit(self):
        handoff = write(self.base / "handoff.md", "Phase implement left at row 3; next stage test-plan.\n")
        before = self.commit_count()
        code, report, error = self.run_main(
            "record",
            "--plan",
            PLAN,
            "--row",
            "implement|task-resolver|controller|validated|8 files changed",
            "--row",
            "test-plan|test-planner|subagent|handoff ready|3 cases",
            "--state",
            "current-stage=test-plan",
            "--handoff",
            f"implement={handoff}",
        )
        self.assertEqual(0, code, error or report)
        self.assertEqual(["implement", "test-plan"], report["appendedStages"])
        self.assertEqual((RUN_ID, PLAN_DIRECTORY, [3, 4]), (report["runId"], report["evidence"]["target"], report["appendedRows"]))
        self.assertEqual(("published", self.remote_head()), (report["publication"]["status"], report["publication"]["commit"]))
        self.assertEqual(before + 1, self.commit_count())
        self.assertEqual(sorted([PLAN, f"{PLAN_DIRECTORY}/handoff-implement.md"]), sorted(report["publication"]["paths"]))
        self.assertEqual({"phase": "implement", "path": f"{PLAN_DIRECTORY}/handoff-implement.md"}, report["phaseHandoff"])
        self.assertTrue(Path(report["evidence"]["receipt"]).is_file())
        self.assertEqual("docs(logs): record delivery stages implement, test-plan", git(self.remote, "log", "-1", "--format=%s", "main"))
        self.assertEqual(
            delivery_plan_text().replace("- Current stage: `intake`", "- Current stage: `test-plan`")
            + "| 3 | implement | task-resolver | controller | validated | 8 files changed | 2026-11-01T06:30:00Z |\n"
            + "| 4 | test-plan | test-planner | subagent | handoff ready | 3 cases | 2026-11-01T06:30:00Z |\n",
            self.remote_file(PLAN),
        )
        self.assertEqual(handoff.read_bytes().decode("utf-8"), self.remote_file(f"{PLAN_DIRECTORY}/handoff-implement.md"))

    def test_waiting_markers_survive_publication_and_resynchronization(self):
        handoff = write(self.base / "handoff.md", "Phase test left at row 3; next stage publish.\n")
        handoff_path = f"{PLAN_DIRECTORY}/handoff-test.md"
        code, report, error = self.run_main(
            "record", "--plan", PLAN, "--row", "test|implementation-tester|controller|passed|3 cases",
            "--state", "current-stage=publish", "--handoff", f"test={handoff}",
        )
        self.assertEqual(0, code, error or report)
        self.assertEqual([3], report["appendedRows"])
        expected_plan = self.remote_file(PLAN)
        expected_handoff = handoff.read_bytes()
        previous = "nothing"
        for waiting in ("new session from handoff test", "new session from handoff review"):
            with self.subTest(waiting=waiting):
                before = self.commit_count()
                code, report, error = self.run_main("record", "--plan", PLAN, "--state", f"Waiting for={waiting}")
                self.assertEqual(0, code, error or report)
                self.assertEqual([], report["appendedRows"])
                self.assertIsNone(report["phaseHandoff"])
                self.assertEqual(("published", [PLAN]), (report["publication"]["status"], report["publication"]["paths"]))
                self.assertEqual(before + 1, self.commit_count())
                expected_plan = expected_plan.replace(f"- Waiting for: `{previous}`", f"- Waiting for: `{waiting}`")
                self.assertEqual(expected_plan, self.remote_file(PLAN))
                snapshot = self.store.sync(PLAN_DIRECTORY)
                self.assertEqual(self.remote_head(), snapshot["head"])
                root = Path(snapshot["root"])
                self.assertEqual(expected_plan.encode("utf-8"), (root / PLAN).read_bytes())
                self.assertIn(f"- Waiting for: `{waiting}`", (root / PLAN).read_text(encoding="utf-8"))
                self.assertEqual(expected_handoff, (root / handoff_path).read_bytes())
                previous = waiting

    def test_a_later_handoff_replaces_the_published_one_and_an_identical_one_is_current(self):
        first = write(self.base / "first.md", "Phase test left at the test row; next stage publish.\n")
        code, report, error = self.run_main("record", "--plan", PLAN, "--row", "test|implementation-tester|controller|passed|3 cases", "--handoff", f"test={first}")
        self.assertEqual((0, "published"), (code, report["publication"]["status"]), error)
        second = write(self.base / "second.md", "Phase test left again after a correction; next stage publish.\n")
        code, report, error = self.run_main("record", "--plan", PLAN, "--row", "test|implementation-tester|controller|passed again|3 cases", "--handoff", f"test={second}")
        self.assertEqual((0, "published", [4]), (code, report["publication"]["status"], report["appendedRows"]), error)
        self.assertEqual(second.read_bytes().decode("utf-8"), self.remote_file(f"{PLAN_DIRECTORY}/handoff-test.md"))
        head = self.remote_head()
        code, report, error = self.run_main("record", "--plan", PLAN, "--handoff", f"test={second}")
        self.assertEqual(0, code, error)
        self.assertEqual(("current", 0, []), (report["publication"]["status"], report["publication"]["changedCount"], report["appendedRows"]))
        self.assertEqual(head, self.remote_head())

    def test_a_non_ascii_row_with_an_escaped_pipe_is_published_verbatim(self):
        code, report, error = self.run_main("record", "--plan", PLAN, "--row", "review|pr-reviewer|subagent|Approuvé : a \\| b — fin|lien é")
        self.assertEqual((0, "published", True), (code, report["publication"]["status"], report["valid"]), error)
        self.assertTrue(
            self.remote_file(PLAN).endswith(
                "| 3 | review | pr-reviewer | subagent | Approuvé : a \\| b — fin | lien é | 2026-11-01T06:30:00Z |\n"
            )
        )

    def test_a_dry_run_checks_and_publishes_nothing(self):
        head = self.remote_head()
        code, report, _ = self.run_main("record", "--plan", PLAN, "--row", "implement|task-resolver|controller|validated|tests", "--dry-run")
        self.assertEqual(0, code)
        self.assertEqual(("dry-run", True), (report["publication"]["status"], report["valid"]))
        self.assertEqual(head, self.remote_head())
        self.assertIn("| 3 | implement |", (Path(report["evidence"]["root"]) / PLAN).read_text(encoding="utf-8"))

    def test_an_invalid_result_is_reported_and_not_published(self):
        head = self.remote_head()
        code, report, _ = self.run_main("record", "--plan", PLAN, "--state", "Review iterations started=2")
        self.assertEqual(1, code)
        self.assertEqual((False, "not-attempted"), (report["valid"], report["publication"]["status"]))
        self.assertIn("a review iteration starts only after publication or a correction cycle", report["checks"]["deliveryPlan"]["errors"])
        self.assertEqual(head, self.remote_head())

    def test_a_closed_plan_is_never_edited(self):
        closed_row = f"| 3 | close | agent-context-maintainer | controller | closed | runs/{RUN_ID}.json | 2026-11-01T05:30:00Z |"
        publish_evidence(self.store, {PLAN: delivery_plan_text("SUCCESS", (INTAKE_ROW, PLAN_ROW, closed_row))})
        head = self.remote_head()
        code, report, error = self.run_main("record", "--plan", PLAN, "--row", "implement|task-resolver|controller|done|tests")
        self.assertEqual((1, None), (code, report))
        self.assertIn("is closed with session status SUCCESS", error)
        self.assertEqual(head, self.remote_head())

    def test_a_missing_plan_is_an_input_error(self):
        code, report, error = self.run_main("record", "--plan", PLAN.replace(RUN_ID, "20261101T040000Z-missing"), "--state", "current-stage=plan")
        self.assertEqual((2, None), (code, report))
        self.assertIn("no delivery plan at", error)

    def test_a_concurrent_edit_blocks_the_publication_and_keeps_the_candidate(self):
        contender = evidence_store.EvidenceStore(self.root, CONFIG, remote=str(self.remote))
        synchronize = self.store.sync

        def synchronize_then_race(target: str) -> dict:
            receipt = synchronize(target)
            publish_evidence(contender, {PLAN: delivery_plan_text().replace("- Pull request: `none`", "- Pull request: `#9`")})
            return receipt

        with mock.patch.object(self.store, "sync", side_effect=synchronize_then_race):
            code, report, _ = self.run_main("record", "--plan", PLAN, "--row", "implement|task-resolver|controller|done|tests")
        self.assertEqual(2, code)
        self.assertEqual("blocked", report["publication"]["status"])
        self.assertIn("concurrent evidence conflict", report["publication"]["error"])
        self.assertIn("| 3 | implement |", (Path(report["evidence"]["root"]) / PLAN).read_text(encoding="utf-8"))
        self.assertIn("- Pull request: `#9`", self.remote_file(PLAN))


class CloseTests(EvidenceTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(delivery_plan, "target_checkout", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.record = write(self.base / "run.json", json.dumps(run_record(), indent=2) + "\n")
        self.projection = self.base / "projection"

    def close(self, *arguments: str) -> tuple[int, dict | None, str]:
        return self.run_main(
            "close",
            "--plan",
            PLAN,
            "--run-record",
            str(self.record),
            "--row",
            "ready|yeet|controller|ready for review|PR #57",
            "--row",
            CLOSE_ROW,
            "--state",
            "Session status=SUCCESS",
            "--state",
            "current-stage=close",
            *arguments,
        )

    def validity(self, report: dict) -> dict[str, bool]:
        return {name: check["valid"] for name, check in report["checks"].items()}

    def test_the_plan_the_record_and_the_handoff_are_published_together(self):
        handoff = write(self.base / "handoff.md", "Review phase closed at row 4.\n")
        before = self.commit_count()
        code, report, error = self.close("--handoff", f"review={handoff}", "--projection-dir", str(self.projection))
        self.assertEqual(0, code, error or json.dumps(report, indent=2))
        self.assertEqual({"deliveryPlan": True, "runRecord": True, "localHandoff": True}, self.validity(report))
        self.assertEqual((TARGET, RECORD, [3, 4]), (report["evidence"]["target"], report["runRecordPath"], report["appendedRows"]))
        self.assertEqual(("published", self.remote_head()), (report["publication"]["status"], report["publication"]["commit"]))
        self.assertEqual(before + 1, self.commit_count())
        published = sorted([PLAN, f"{PLAN_DIRECTORY}/handoff-review.md", RECORD])
        self.assertEqual(published, sorted(report["publication"]["paths"]))
        self.assertEqual(published, report["checks"]["localHandoff"]["inventory"]["candidatePaths"])
        self.assertEqual([IMPLEMENTATION_PLAN], report["checks"]["localHandoff"]["inventory"]["persistedPaths"])
        self.assertEqual(self.record.read_bytes().decode("utf-8"), self.remote_file(RECORD))
        plan = self.remote_file(PLAN)
        self.assertIn("- Session status: `SUCCESS`", plan)
        self.assertTrue(plan.endswith(f"| 4 | close | agent-context-maintainer | controller | closed | runs/{RUN_ID}.json | 2026-11-01T06:30:00Z |\n"))
        self.assertTrue((self.projection / TARGET / "state.json").is_file())

    def test_a_dry_run_runs_every_check_and_leaves_no_temporary_projection(self):
        temporary_root = self.base / "tmp"
        temporary_root.mkdir()
        head = self.remote_head()
        with mock.patch.object(tempfile, "tempdir", str(temporary_root)):
            code, report, _ = self.close("--dry-run")
        self.assertEqual(0, code)
        self.assertEqual({"deliveryPlan": True, "runRecord": True, "localHandoff": True}, self.validity(report))
        self.assertEqual(("dry-run", None), (report["publication"]["status"], report["projectionDir"]))
        projection = report["checks"]["localHandoff"]["stateProjection"]
        self.assertEqual((True, True, None), (projection["deterministic"], projection["coversRun"], projection["outputPath"]))
        self.assertEqual([], list(temporary_root.iterdir()))
        self.assertEqual(head, self.remote_head())

    def test_a_pull_request_target_closes_too(self):
        target = "logs/Development/owner__repo/pr-12"
        directory = f"{target}/plans/{RUN_ID}"
        publish_evidence(
            self.store,
            {f"{directory}/implementation-plan.md": implementation_plan_text(), f"{directory}/delivery-plan.md": delivery_plan_text()},
            directory,
        )
        write(self.record, json.dumps(run_record(target={"repository": "owner/repo", "pullRequest": 12, "jiraKey": None, "branch": "feature/x"})))
        code, report, error = self.run_main(
            "close",
            "--plan",
            f"{directory}/delivery-plan.md",
            "--run-record",
            str(self.record),
            "--row",
            CLOSE_ROW,
            "--state",
            "Session status=SUCCESS",
            "--projection-dir",
            str(self.projection),
        )
        self.assertEqual(0, code, error or json.dumps(report, indent=2))
        record_path = f"{target}/runs/{RUN_ID}.json"
        self.assertEqual((target, record_path, [3], "published"), (report["evidence"]["target"], report["runRecordPath"], report["appendedRows"], report["publication"]["status"]))
        self.assertEqual(self.record.read_bytes().decode("utf-8"), self.remote_file(record_path))
        self.assertIn("- Session status: `SUCCESS`", self.remote_file(f"{directory}/delivery-plan.md"))
        self.assertTrue((self.projection / target / "state.json").is_file())

    def test_an_invalid_record_publishes_nothing(self):
        write(self.record, json.dumps(run_record(schemaVersion=2)))
        head = self.remote_head()
        code, report, _ = self.close("--projection-dir", str(self.projection))
        self.assertEqual(1, code)
        self.assertEqual({"deliveryPlan": True, "runRecord": False, "localHandoff": False}, self.validity(report))
        self.assertIn("schemaVersion must be 3", report["checks"]["runRecord"]["errors"])
        self.assertEqual("not-attempted", report["publication"]["status"])
        self.assertTrue((Path(report["evidence"]["root"]) / RECORD).is_file())
        self.assertEqual(head, self.remote_head())

    def test_a_record_without_its_pipeline_gates_publishes_nothing(self):
        write(self.record, json.dumps(run_record(commitsCreated=["a" * 40], validation=["python -m unittest: OK"])))
        head = self.remote_head()
        code, report, _ = self.close("--projection-dir", str(self.projection))
        self.assertEqual(1, code)
        self.assertFalse(report["checks"]["runRecord"]["valid"])
        self.assertEqual(
            ["pipeline gate regression has no evidence", "pipeline gate review has no evidence"],
            [error.split(":")[0] for error in report["checks"]["runRecord"]["errors"]],
        )
        self.assertEqual("not-attempted", report["publication"]["status"])
        self.assertTrue((Path(report["evidence"]["root"]) / RECORD).is_file())
        self.assertEqual(head, self.remote_head())

    def test_the_handoff_check_takes_the_base_and_the_unrelated_changes_option(self):
        code, report, _ = self.close("--base", "no-such-commit", "--projection-dir", str(self.projection))
        self.assertEqual(1, code)
        self.assertEqual({"deliveryPlan": True, "runRecord": True, "localHandoff": False}, self.validity(report))
        self.assertTrue(any("no-such-commit" in error for error in report["checks"]["localHandoff"]["errors"]))
        write(self.root / "notes.txt", "other session\n")
        code, report, _ = self.close("--projection-dir", str(self.projection))
        self.assertEqual(1, code)
        self.assertIn("changed but not in the handoff: notes.txt", report["checks"]["localHandoff"]["errors"])
        code, report, _ = self.close("--projection-dir", str(self.projection), "--allow-unrelated")
        self.assertEqual(0, code)
        self.assertEqual(["notes.txt"], report["checks"]["localHandoff"]["inventory"]["unrelatedPaths"])

    def test_an_application_run_is_checked_in_its_checkout(self):
        app = self.base.resolve() / "app"
        app.mkdir()
        git(app, "init", "-q", "-b", "main")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "test@example.invalid"), ("commit.gpgsign", "false")):
            git(app, "config", key, value)
        git(app, "remote", "add", "origin", "https://github.com/owner/repo.git")
        write(app / "src.py", "one\n")
        git(app, "add", "--all")
        git(app, "commit", "-qm", "feat: base")
        write(app / "src.py", "two\n")
        write(self.record, json.dumps(run_record(filesModified=["src.py"])))
        with mock.patch.object(delivery_plan, "target_checkout", dev_run.target_checkout), contextlib.chdir(app):
            code, report, error = self.close("--dry-run", "--projection-dir", str(self.projection))
        self.assertEqual(0, code, error or json.dumps(report, indent=2))
        handoff = report["checks"]["localHandoff"]
        self.assertEqual(str(app), handoff["targetRoot"])
        self.assertIn("src.py", handoff["inventory"]["candidatePaths"])
        with mock.patch.object(delivery_plan, "target_checkout", dev_run.target_checkout):
            code, report, _ = self.close("--dry-run", "--projection-dir", str(self.projection), "--target-root", str(app))
        self.assertEqual(0, code)
        self.assertEqual(str(app), report["checks"]["localHandoff"]["targetRoot"])

    def test_an_application_run_without_its_checkout_fails_the_handoff_check(self):
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        with mock.patch.object(delivery_plan, "target_checkout", dev_run.target_checkout), contextlib.chdir(elsewhere):
            code, report, _ = self.close("--dry-run", "--projection-dir", str(self.projection))
        self.assertEqual(1, code)
        errors = report["checks"]["localHandoff"]["errors"]
        self.assertTrue(any("owner/repo" in error and "run close" in error and "--target-root" in error for error in errors), errors)
        self.assertFalse(any("--no-handoff" in error for error in errors))

    def test_a_published_record_with_other_content_is_refused(self):
        publish_evidence(self.store, {RECORD: self.record.read_bytes().decode("utf-8")}, TARGET)
        write(self.record, json.dumps(run_record(result="other")))
        head = self.remote_head()
        code, report, error = self.close("--projection-dir", str(self.projection))
        self.assertEqual((1, None), (code, report))
        self.assertIn("is already published on evidence head", error)
        self.assertIn("dev_run.py metrics --correction", error)
        self.assertEqual(head, self.remote_head())

    def test_a_published_record_closes_with_the_same_record_or_none(self):
        published = self.record.read_bytes().decode("utf-8")
        publish_evidence(self.store, {RECORD: published}, TARGET)
        write(self.record, json.dumps(run_record()))
        code, report, error = self.close("--dry-run", "--projection-dir", str(self.projection))
        self.assertEqual(0, code, error or json.dumps(report, indent=2))
        self.assertEqual({"deliveryPlan": True, "runRecord": True, "localHandoff": True}, self.validity(report))
        self.assertEqual((True, [PLAN]), (report["runRecordAlreadyPublished"], report["publication"]["paths"]))
        code, report, error = self.run_main(
            "close", "--plan", PLAN, "--row", CLOSE_ROW, "--state", "Session status=SUCCESS", "--projection-dir", str(self.projection)
        )
        self.assertEqual(0, code, error or json.dumps(report, indent=2))
        self.assertEqual(("published", [PLAN]), (report["publication"]["status"], report["publication"]["paths"]))
        self.assertEqual(published, self.remote_file(RECORD))
        self.assertIn("- Session status: `SUCCESS`", self.remote_file(PLAN))

    def test_an_unpublished_record_must_be_given(self):
        head = self.remote_head()
        code, report, error = self.run_main("close", "--plan", PLAN, "--row", CLOSE_ROW, "--state", "Session status=SUCCESS")
        self.assertEqual((2, None), (code, report))
        self.assertIn("is not published yet: give it with --run-record", error)
        self.assertEqual(head, self.remote_head())


if __name__ == "__main__":
    unittest.main()
