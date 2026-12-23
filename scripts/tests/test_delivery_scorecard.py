from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import delivery_scorecard

TAGS = [
    (datetime(2026, 11, 1, tzinfo=timezone.utc), "v1.0.0"),
    (datetime(2026, 11, 10, tzinfo=timezone.utc), "v1.1.0"),
]
SHA = "a" * 40
CLI = "11111111-2222-3333-4444-555555555555"


def record(run_id: str, completed: str, **changes: object) -> dict:
    value = {
        "schemaVersion": 3,
        "runId": run_id,
        "startedAt": completed,
        "completedAt": completed,
        "workflow": "bug-fixer",
        "runtimeProfile": "claude-local",
        "repositoryStatus": "repository-complete",
        "target": {"repository": "owner/repo"},
        "sourceSnapshot": {"releaseTag": None},
        "commitsCreated": [SHA],
        "result": "completed",
    }
    value.update(changes)
    return value


def metrics(messages: int, verdicts: int, tokens: int, minutes: float | None = None) -> dict:
    return {
        "source": {"kind": "claude-transcript"},
        "tokens": {"total": tokens, "weighted": tokens, "bySkill": {}},
        "humanMessages": messages,
        "interrupts": 1,
        "reviews": {"verdicts": verdicts, "revise": 0},
        "gateRefusals": 2,
        "minutesFirstCommitToPush": minutes,
        "requiredActions": {"blocking": [], "nonBlocking": []},
    }


class ScorecardTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.development = self.root / "logs" / "Development"

    def tearDown(self):
        self.directory.cleanup()

    def write(self, target: str, value: object, name: str | None = None) -> None:
        runs = self.development / target / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        stem = name or value["runId"]
        (runs / f"{stem}.json").write_text(json.dumps(value) if not isinstance(value, str) else value, encoding="utf-8")

    def build(self, since: date | None = None, until: date | None = None) -> dict:
        runs = delivery_scorecard.load_runs(self.development, since, until, TAGS)
        return delivery_scorecard.build(runs, TAGS, since, until)

    def seed(self) -> None:
        self.write("owner__repo/pr-1", record("20261105T100000Z-a", "2026-11-05T10:00:00Z", metrics=metrics(4, 2, 1000, 10)))
        self.write("owner__repo/pr-2", record("20261112T100000Z-b", "2026-11-12T10:00:00Z", metrics=metrics(2, 1, 500, 30)))
        self.write(
            "owner__repo/pr-3",
            record("20261112T110000Z-c", "2026-11-12T11:00:00Z", repositoryStatus="partial", commitsCreated=[], metrics=metrics(6, 0, 300)),
        )
        self.write(
            "other__repo/branches/main",
            record(
                "20261113T100000Z-d",
                "2026-11-13T10:00:00Z",
                workflow="skill-updater -> agent-context-maintainer",
                target={"repository": "other/repo"},
                sourceSnapshot={"releaseTag": "v0.9.0"},
            ),
        )
        self.write("owner__repo/pr-4", "not json", name="20261113T110000Z-e")

    def test_totals_and_headline_indicators(self):
        self.seed()
        totals = self.build()["totals"]
        self.assertEqual((totals["runs"], totals["deliveries"], totals["partialRuns"]), (4, 3, 1))
        self.assertEqual(totals["partialShare"], 0.25)
        self.assertEqual(totals["withMetrics"], 3)
        self.assertEqual(totals["humanMessagesPerDelivery"], 6.0)
        self.assertEqual(totals["reviewCyclesPerDelivery"], 1.5)
        self.assertEqual(totals["tokensPerDelivery"], 900.0)
        self.assertEqual((totals["gateRefusals"], totals["interrupts"]), (6, 3))
        self.assertEqual(totals["medianMinutesFirstCommitToPush"], 20.0)

    def test_metrics_of_another_shape_count_as_absent_instead_of_aborting(self):
        foreign = {**metrics(3, 0, 0), "reviews": [], "tokens": "many", "minutesFirstCommitToPush": True}
        self.write("owner__repo/pr-1", record("20261105T100000Z-a", "2026-11-05T10:00:00Z", metrics=foreign))
        self.write("owner__repo/pr-2", record("20261112T100000Z-b", "2026-11-12T10:00:00Z", metrics=metrics(1, 2, 400, 30)))
        totals = self.build()["totals"]
        self.assertEqual((totals["withMetrics"], totals["deliveries"]), (2, 2))
        self.assertEqual(totals["reviewCyclesPerDelivery"], 1.0)
        self.assertEqual(totals["tokensPerDelivery"], 200.0)
        self.assertEqual(totals["medianMinutesFirstCommitToPush"], 30.0)

    def test_component_baseline_preserves_missing_and_zero_by_cohort(self):
        self.write("owner__repo/pr-1", record("20261105T100000Z-a", "2026-11-05T10:00:00Z",
                                             metrics={"source": {"kind": "claude-transcript", "counterCoverage": {"gateRefusals": True, "tokens": True}},
                                                      "gateRefusals": 0, "tokens": {"total": 100}}))
        self.write("owner__repo/pr-2", record("20261105T110000Z-b", "2026-11-05T11:00:00Z",
                                             metrics={"source": {"kind": "claude-transcript", "counterCoverage": {"gateRefusals": True}}, "gateRefusals": True}))
        self.write("owner__repo/pr-3", record("20261105T120000Z-c", "2026-11-05T12:00:00Z",
                                             runtimeProfile="codex-local", metrics={"source": {"kind": "other", "counterCoverage": {"gateRefusals": True}}, "gateRefusals": 2}))
        self.write("owner__repo/pr-4", record("20261112T100000Z-d", "2026-11-12T10:00:00Z"))
        groups = self.build()["componentBaseline"]
        claude, later, codex = groups
        self.assertEqual((claude["skill"], claude["runtimeProfile"], claude["release"], claude["runs"]),
                         ("bug-fixer", "claude-local", "v1.0.0", 2))
        self.assertEqual(claude["counters"]["gateRefusals"],
                         {"observedRuns": 1, "unknownRuns": 1, "total": 0, "perObservedRun": 0.0,
                          "bySource": {"claude-transcript": {"observedRuns": 1, "total": 0, "perObservedRun": 0.0}}})
        self.assertEqual(claude["counters"]["defectsAfterReview"],
                         {"observedRuns": 0, "unknownRuns": 2, "total": None, "perObservedRun": None, "bySource": {}})
        self.assertEqual(claude["counters"]["tokens"]["perObservedRun"], 100.0)
        self.assertEqual(later["counters"]["gateRefusals"]["observedRuns"], 0)
        self.assertIsNone(later["counters"]["gateRefusals"]["total"])
        self.assertEqual(codex["counters"]["gateRefusals"]["total"], 2)

    def test_component_baseline_separates_sources_and_legacy_coverage(self):
        for index, (kind, covered, value) in enumerate((
            ("claude-transcript", True, 0), ("other", True, 3),
            ("claude-transcript", False, 7), ("unknown", True, 9),
        )):
            source = {"kind": kind}
            if covered:
                source["counterCoverage"] = {"gateRefusals": True}
            self.write(f"owner__repo/pr-{index}", record(
                f"20261105T10000{index}Z-a", "2026-11-05T10:00:00Z",
                metrics={"source": source, "gateRefusals": value}))
        report = self.build()
        counter = report["componentBaseline"][0]["counters"]["gateRefusals"]
        self.assertEqual((counter["observedRuns"], counter["unknownRuns"]), (2, 2))
        self.assertIsNone(counter["total"])
        self.assertIsNone(counter["perObservedRun"])
        self.assertEqual(counter["bySource"]["claude-transcript"]["total"], 0)
        self.assertEqual(counter["bySource"]["other"]["total"], 3)
        self.assertEqual(report["totals"]["gateRefusals"], 19)
        self.assertEqual(json.loads(json.dumps(report))["componentBaseline"][0]["counters"]["gateRefusals"], counter)

    def test_transcript_window_coverage_and_observed_zero(self):
        projects = self.transcript()
        for index, (start, end) in enumerate((
            ("09:00:00", "09:15:00"), ("09:00:00", "10:00:00"),
        )):
            self.write(f"owner__repo/pr-{index}", record(
                f"20261105T09000{index}Z-a", f"2026-11-05T{end}Z",
                startedAt=f"2026-11-05T{start}Z", session={"id": CLI}))
        runs = delivery_scorecard.load_runs(self.development, None, None, TAGS)
        delivery_scorecard.measure_missing(runs, projects, [])
        counters = delivery_scorecard.build(runs, TAGS, None, None)["componentBaseline"][0]["counters"]
        self.assertEqual(counters["interrupts"]["observedRuns"], 1)
        self.assertEqual(counters["interrupts"]["unknownRuns"], 1)
        self.assertEqual(counters["interrupts"]["total"], 0)
        self.assertEqual(counters["tokens"]["observedRuns"], 0)
        self.assertIsNone(counters["tokens"]["total"])
        self.assertEqual(counters["gateRefusals"]["observedRuns"], 0)
        self.assertEqual(counters["humanMessages"]["total"], 1)

    def test_transcript_partial_tokens_and_gate_evidence(self):
        projects = self.transcript()
        transcript = projects / "C--work" / f"{CLI}.jsonl"
        complete = dict(input_tokens=0, output_tokens=0, cache_creation_input_tokens=0, cache_read_input_tokens=0)

        def assistant(usage, minute=1, model="claude-test"):
            message = {"role": "assistant", "model": model, "content": []}
            if usage is not None:
                message["usage"] = usage
            return {"type": "assistant", "timestamp": f"2026-11-05T09:{minute:02d}:00Z", "message": message}

        def command(command, output, minute=3, failed=False):
            tool_id = f"tool-{minute}"
            use = {"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": command}}
            result = {"type": "tool_result", "tool_use_id": tool_id, "content": output, "is_error": failed}
            return [
                {"type": "assistant", "timestamp": f"2026-11-05T09:{minute:02d}:00Z",
                 "message": {"role": "assistant", "model": "claude-test", "usage": complete, "content": [use]}},
                {"type": "user", "timestamp": f"2026-11-05T09:{minute + 1:02d}:00Z",
                 "message": {"role": "user", "content": [result]}},
            ]

        passed = command("git push origin HEAD", "Agent Context push gate: abcdef123456 tier full: recorded approval")
        refused = command("git push origin HEAD", "hook pre-push refused the push", failed=True)
        pending = command("git push origin HEAD", "Agent Context push gate: abcdef123456 tier full: recorded approval", 5)
        late_result = {**pending[1], "timestamp": "2026-11-05T10:01:00Z"}
        cases = [
            ("partial", [assistant({"output_tokens": 0})], None, None, 0, 0),
            ("mixed missing", [assistant({**complete, "input_tokens": 7}), assistant(None, 2)], None, None, 7, 0),
            ("mixed partial", [assistant(complete), assistant({"output_tokens": 2}, 2)], None, None, 2, 0),
            ("complete zero", [assistant(complete), assistant(None, 2, model="<synthetic>")], 0, None, 0, 0),
            ("help", command("python scripts/review_approval.py --help", "usage: review_approval.py"), 0, None, 0, 0),
            ("status", command("python scripts/review_approval.py status HEAD", '{"decision": "approved"}'), 0, None, 0, 0),
            ("checks help", command("python scripts/run_checks.py --help", "usage: run_checks.py"), 0, None, 0, 0),
            ("gate pass", passed, 0, 0, 0, 0),
            ("missing gate result", passed + pending[:1], 0, None, 0, 0),
            ("gate result after window", passed + [pending[0], late_result], 0, None, 0, 0),
            ("interrupted gate", passed + command("git push origin HEAD", "Interrupted", 5, True), 0, None, 0, 1),
            ("missing help result", passed + command("python scripts/review_approval.py --help", "", 5)[:1], 0, 0, 0, 0),
            ("missing status result", passed + command("python scripts/review_approval.py status HEAD", "", 5)[:1], 0, 0, 0, 0),
            ("missing dry-run result", passed + command("git push --dry-run origin HEAD", "", 5)[:1], 0, 0, 0, 0),
            ("missing no-verify result", passed + command("git push --no-verify origin HEAD", "", 5)[:1], 0, 0, 0, 0),
            ("missing abbreviated verify option", passed + command(
                "git push --no-verify --verif origin HEAD", "", 5)[:1], 0, None, 0, 0),
            ("missing abbreviated dry-run override", passed + command(
                "git push --dry-run --no-dry-ru origin HEAD", "", 5)[:1], 0, None, 0, 0),
            ("missing full verify override", passed + command(
                "git push --no-verify origin HEAD --verify", "", 5)[:1], 0, None, 0, 0),
            ("missing full dry-run override", passed + command(
                "git push --dry-run --no-dry-run origin HEAD", "", 5)[:1], 0, None, 0, 0),
            ("missing additional push option", passed + command(
                "git push --no-verify -q origin HEAD", "", 5)[:1], 0, None, 0, 0),
            ("missing expanded verify option", passed + command(
                'git push --no-verify "$PUSH_VERIFY" origin HEAD', "", 5)[:1], 0, None, 0, 0),
            ("missing expanded dry-run option", passed + command(
                'git push --dry-run "$PUSH_MODE" origin HEAD', "", 5)[:1], 0, None, 0, 0),
            ("missing unquoted expanded option", passed + command(
                "git push --no-verify $PUSH_VERIFY origin HEAD", "", 5)[:1], 0, None, 0, 0),
            ("missing glob-expanded option", passed + command(
                "git push --dry-run --no-dry-ru? origin HEAD", "", 5)[:1], 0, None, 0, 0),
            ("missing brace-expanded option", passed + command(
                "git push --no-verify --{verify,quiet} origin HEAD", "", 5)[:1], 0, None, 0, 0),
            ("missing literal quoted dry-run", passed + command(
                'git push "--dry-run" origin HEAD', "", 5)[:1], 0, 0, 0, 0),
            ("missing global-option push", passed + command(
                "git --git-dir=.git --work-tree=. push origin HEAD", "", 5)[:1], 0, None, 0, 0),
            ("missing quoted-path push", passed + command(
                'git -C "/tmp/project --help copy" push origin HEAD', "", 5)[:1], 0, None, 0, 0),
            ("missing option-like operand push", passed + command(
                "git -C --help push origin HEAD", "", 5)[:1], 0, None, 0, 0),
            ("missing push-option value", passed + command(
                "git push -o --no-verify origin HEAD", "", 5)[:1], 0, None, 0, 0),
            ("missing ambiguous global-option push", passed + command(
                "git --future-option=value push origin HEAD", "", 5)[:1], 0, None, 0, 0),
            ("missing global-option dry-run", passed + command(
                "git --git-dir=.git --work-tree=. push --dry-run origin HEAD", "", 5)[:1], 0, 0, 0, 0),
            ("global-option gate pass", command(
                "git --git-dir=.git --work-tree=. push origin HEAD",
                "Agent Context push gate: abcdef123456 tier full: recorded approval"), 0, 0, 0, 0),
            ("compound missing help result", passed + command(
                "git push origin HEAD && python scripts/run_checks.py --help", "", 5)[:1], 0, None, 0, 0),
            ("compound missing dry-run result", passed + command(
                "git push --dry-run origin HEAD; python scripts/run_checks.py", "", 5)[:1], 0, None, 0, 0),
            ("compound partial gate result", passed + command(
                "git push origin HEAD && python scripts/run_checks.py",
                "Agent Context push gate: abcdef123456 tier full: recorded approval", 5), 0, None, 0, 0),
            ("compound partial refusal", passed + command(
                "git push origin HEAD; python scripts/run_checks.py",
                "hook pre-push refused the push", 5, True), 0, None, 0, 1),
            ("missing checks result", passed + command("python scripts/run_checks.py", "", 5)[:1], 0, None, 0, 0),
            ("missing check-push result", passed + command("python scripts/review_approval.py check-push", "", 5)[:1], 0, None, 0, 0),
            ("gate refusal", refused, 0, 1, 0, 1),
            ("ambiguous failure", passed + command("python scripts/review_approval.py status HEAD", "Exit code 3", 5, True),
             0, None, 0, 1),
            ("no gate output", command("git push origin HEAD", "Everything up-to-date"), 0, None, 0, 0),
            ("checks pass", command("python scripts/run_checks.py", '{"valid": true, "checks": [{"status": "passed"}]}'),
             0, 0, 0, 0),
        ]
        self.write("owner__repo/pr-1", record(
            "20261105T090000Z-a", "2026-11-05T10:00:00Z",
            startedAt="2026-11-05T09:00:00Z", session={"id": CLI}))
        for name, events, token_total, gate_total, legacy_tokens, legacy_gates in cases:
            with self.subTest(name=name):
                transcript.write_text("\n".join(map(json.dumps, events)) + "\n", encoding="utf-8")
                runs = delivery_scorecard.load_runs(self.development, None, None, TAGS)
                delivery_scorecard.measure_missing(runs, projects, [])
                coverage = runs[0]["metrics"]["source"]["counterCoverage"]
                report = json.loads(json.dumps(delivery_scorecard.build(runs, TAGS, None, None)))
                counters = report["componentBaseline"][0]["counters"]
                for key, expected in (("tokens", token_total), ("gateRefusals", gate_total)):
                    observed = int(expected is not None)
                    self.assertEqual(coverage.get(key, False), bool(observed))
                    self.assertEqual(counters[key]["observedRuns"], observed)
                    self.assertEqual(counters[key]["unknownRuns"], 1 - observed)
                    self.assertEqual(counters[key]["total"], expected)
                    self.assertEqual(counters[key]["perObservedRun"], expected)
                    self.assertEqual(counters[key]["bySource"], {
                        "claude-transcript": {"observedRuns": 1, "total": expected, "perObservedRun": expected}
                    } if observed else {})
                self.assertEqual(report["totals"]["tokensPerDelivery"], legacy_tokens)
                self.assertEqual(report["totals"]["gateRefusals"], legacy_gates)

    def test_runtime_profiles_read_the_registry(self):
        registry = self.root / ".agents" / "instruction-index.json"
        registry.parent.mkdir()
        registry.write_text(json.dumps({"runtimeProfiles": {"future-profile": []}}), encoding="utf-8")
        self.assertEqual(delivery_scorecard.runtime_profiles(self.root), {"future-profile"})
        registry.unlink()
        self.assertEqual(delivery_scorecard.runtime_profiles(self.root), set())

    def test_groups_by_skill_repository_and_release(self):
        self.seed()
        report = self.build()
        self.assertEqual([group["key"] for group in report["bySkill"]], ["bug-fixer", "skill-updater"])
        self.assertEqual([group["key"] for group in report["byRepository"]], ["owner/repo", "other/repo"])
        releases = {group["key"]: group["runs"] for group in report["byRelease"]}
        self.assertEqual(releases, {"v1.0.0": 1, "v1.1.0": 2, "v0.9.0": 1})
        self.assertEqual(report["byRelease"][-1]["key"], "v1.1.0")
        unmeasured = next(group for group in report["bySkill"] if group["key"] == "skill-updater")
        self.assertIsNone(unmeasured["humanMessagesPerDelivery"])

    def test_every_workflow_separator_names_the_leading_skill(self):
        for index, workflow in enumerate(("review-follow-up/pr-reviewer", "review-follow-up → yeet", "review-follow-up, yeet", "review-follow-up + yeet")):
            self.write(f"owner__repo/pr-{index + 1}", record(f"2026110{index + 1}T100000Z-a", f"2026-11-0{index + 1}T10:00:00Z", workflow=workflow))
        self.assertEqual([(group["key"], group["runs"]) for group in self.build()["bySkill"]], [("review-follow-up", 4)])

    def test_the_latest_metrics_correction_replaces_the_record_block(self):
        run_id = "20261105T100000Z-a"
        self.write("owner__repo/pr-1", record(run_id, "2026-11-05T10:00:00Z", metrics=metrics(4, 0, 1000)))
        corrections = self.development / "owner__repo" / "pr-1" / "metrics" / run_id
        corrections.mkdir(parents=True)
        def correction(stamp: str, verdicts: int, **changes: object) -> None:
            moment = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").strftime("%Y-%m-%dT%H:%M:%SZ")
            value = {"schemaVersion": 1, "runId": run_id, "correctedAt": moment, "reason": "recount", "metrics": metrics(4, verdicts, 1000)}
            (corrections / f"{stamp}.json").write_text(json.dumps({**value, **changes}), encoding="utf-8")

        correction("20261106T000000Z", 3)
        correction("20261107T000000Z", 5)
        (corrections / "20261108T000000Z.json").write_text("not json", encoding="utf-8")
        correction("20261109T000000Z", 9, reason=" ")
        runs = delivery_scorecard.load_runs(self.development, None, None, TAGS)
        self.assertEqual((runs[0]["metrics"]["reviews"]["verdicts"], runs[0]["metricsCorrected"]), (5, True))
        self.assertEqual(self.build()["totals"]["reviewCyclesPerDelivery"], 5.0)

    def test_release_before_any_tag_is_unknown(self):
        self.write("owner__repo/pr-1", record("20261020T100000Z-a", "2026-10-20T10:00:00Z"))
        self.assertEqual([group["key"] for group in self.build()["byRelease"]], ["unknown"])

    def test_window_filters_on_completion_day(self):
        self.seed()
        self.assertEqual(self.build(since=date(2026, 11, 12), until=date(2026, 11, 12))["totals"]["runs"], 2)

    def test_command_line(self):
        self.seed()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = delivery_scorecard.main(["--logs-root", str(self.root), "--json"])
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output.getvalue())["totals"]["runs"], 4)
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            self.assertEqual(delivery_scorecard.main(["--logs-root", str(self.root / "absent")]), 2)
        self.assertIn("development logs not found", errors.getvalue())

    def test_new_counts_are_summed_and_absent_counts_are_zero(self):
        self.seed()
        self.write(
            "owner__repo/pr-5",
            record("20261114T100000Z-f", "2026-11-14T10:00:00Z", metrics={**metrics(1, 1, 100), "recoveries": 2, "defectsAfterReview": 3}),
        )
        totals = self.build()["totals"]
        self.assertEqual(totals["recoveries"], 2)
        self.assertEqual(totals["defectsAfterReviewPerDelivery"], 1.0)
        self.assertEqual(totals["measuredFromTranscripts"], 0)

    def test_desktop_session_resolution(self):
        sessions = self.root / "Claude-Data" / "profile" / "claude-code-sessions" / "org" / "env"
        sessions.mkdir(parents=True)
        (sessions / "local_abc.json").write_text(json.dumps({"cliSessionId": CLI}), encoding="utf-8")
        (sessions / "local_bad.json").write_text(json.dumps({"cliSessionId": "../x"}), encoding="utf-8")
        index = delivery_scorecard.desktop_index([sessions.parents[1], self.root / "absent"])
        self.assertEqual(index, {"local_abc": CLI})
        self.assertEqual(delivery_scorecard.resolve_session("local_abc", index), CLI)
        self.assertEqual(delivery_scorecard.resolve_session(CLI, index), CLI)
        for unresolved in ("local_unknown", "local_bad", "../../etc", None):
            self.assertIsNone(delivery_scorecard.resolve_session(unresolved, index))

    def transcript(self) -> Path:
        projects = self.root / "projects"
        (projects / "C--work").mkdir(parents=True)
        events = [
            {"type": "user", "timestamp": "2026-11-05T09:30:00Z", "message": {"role": "user", "content": "go"}},
            {"type": "user", "timestamp": "2026-11-05T10:30:00Z", "message": {"role": "user", "content": "after"}},
        ]
        (projects / "C--work" / f"{CLI}.jsonl").write_text("\n".join(map(json.dumps, events)) + "\n", encoding="utf-8")
        sessions = self.root / "desktop"
        sessions.mkdir()
        (sessions / "local_abc.json").write_text(json.dumps({"cliSessionId": CLI}), encoding="utf-8")
        return projects

    def test_measure_missing_reads_transcripts_without_changing_records(self):
        projects = self.transcript()
        unmeasured = record(
            "20261105T090000Z-m",
            "2026-11-05T10:00:00Z",
            startedAt="2026-11-05T09:00:00Z",
            session={"client": "claude-desktop", "id": "local_abc"},
        )
        self.write("owner__repo/pr-6", unmeasured)
        self.write("owner__repo/pr-7", record("20261106T090000Z-n", "2026-11-06T10:00:00Z", session={"client": "x", "id": "local_unknown"}))
        path = self.development / "owner__repo" / "pr-6" / "runs" / "20261105T090000Z-m.json"
        before = path.read_bytes()
        runs = delivery_scorecard.load_runs(self.development, None, None, TAGS)
        delivery_scorecard.measure_missing(runs, projects, [self.root / "desktop"])
        totals = delivery_scorecard.build(runs, TAGS, None, None)["totals"]
        self.assertEqual((totals["withMetrics"], totals["measuredFromTranscripts"]), (1, 1))
        self.assertEqual(totals["humanMessagesPerDelivery"], 1.0)
        self.assertEqual(path.read_bytes(), before)

    def test_compare_uses_earlier_runs_of_the_same_repository_and_skill(self):
        self.seed()
        self.write(
            "owner__repo/pr-9",
            record("20261112T120000Z-p", "2026-11-12T13:00:00Z", startedAt="2026-11-12T10:30:00Z", metrics=metrics(1, 1, 50, 5)),
        )
        self.write("owner__repo/pr-10", record("20261120T100000Z-later", "2026-11-20T10:00:00Z", metrics=metrics(9, 9, 9000)))
        runs = delivery_scorecard.load_runs(self.development, None, None, TAGS)
        comparison = delivery_scorecard.compare(runs, "20261112T120000Z-p")
        self.assertEqual(comparison["run"]["humanMessages"], 1)
        self.assertEqual(comparison["run"]["tokens"], 50)
        repository = comparison["repositoryBaseline"]
        self.assertEqual((repository["key"], repository["runs"]), ("owner/repo", 2))
        self.assertEqual(repository["tokensPerDelivery"], 750.0)
        self.assertEqual((comparison["skillBaseline"]["key"], comparison["skillBaseline"]["runs"]), ("bug-fixer", 2))
        self.assertIsNone(delivery_scorecard.compare(runs, "missing"))

    def test_command_line_measures_and_compares(self):
        projects = self.transcript()
        self.write(
            "owner__repo/pr-6",
            record("20261105T090000Z-m", "2026-11-05T10:00:00Z", startedAt="2026-11-05T09:00:00Z", session={"id": "local_abc"}),
        )
        arguments = ["--logs-root", str(self.root), "--measure-transcripts", "--projects-root", str(projects)]
        arguments += ["--desktop-sessions-root", str(self.root / "desktop"), "--json", "--compare", "20261105T090000Z-m"]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(delivery_scorecard.main(arguments), 0)
        report = json.loads(output.getvalue())
        self.assertTrue(report["comparison"]["run"]["measuredFromTranscript"])
        self.assertEqual(report["comparison"]["repositoryBaseline"]["runs"], 0)
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            self.assertEqual(delivery_scorecard.main(arguments[:-3] + ["--compare", "20261105T090000Z-m"]), 0)
        self.assertIn("Repository baseline owner/repo", text.getvalue())
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            self.assertEqual(delivery_scorecard.main(["--logs-root", str(self.root), "--compare", "missing"]), 2)
        self.assertIn("run missing not found", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
