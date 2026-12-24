import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date as calendar_date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import learning_loop

SHA_A = "a" * 40
SHA_B = "b" * 40


def miner_report(date, clusters, flagged=None, headline=None):
    since = (calendar_date.fromisoformat(date) - timedelta(days=7)).isoformat()
    return {
        "schemaVersion": 1,
        "window": {"since": f"{since}T07:30:00-05:00", "until": f"{date}T07:30:00-05:00", "days": 7},
        "humanMessages": 40,
        "pullRequestsCreated": 4,
        "humanMessagesPerPullRequest": headline,
        "headlineDelta": None,
        "clusters": clusters,
        "flagged": flagged if flagged is not None else [item["id"] for item in clusters if item.get("flag")],
    }


def cluster(cluster_id, count, routing="hook-or-check", flag=True, example=None):
    item = {"id": cluster_id, "count": count, "routing": routing, "previous": None, "delta": None, "flag": flag}
    if example is not None:
        item["example"] = example
    return item


class LearningLoopTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.reports = self.root / "correction-miner"
        self.reports.mkdir()
        self.ledger = self.reports / "ledger.json"
        self.ledger.write_text(json.dumps({"schemaVersion": 1, "entries": []}), encoding="utf-8")

    def tearDown(self):
        self.directory.cleanup()

    def write_report(self, date, clusters, **extra):
        path = self.reports / f"{date}.json"
        path.write_text(json.dumps(miner_report(date, clusters, **extra)), encoding="utf-8")
        return path

    def run_loop(self, *args):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            status = learning_loop.main([str(arg) for arg in args])
        text = output.getvalue()
        return status, json.loads(text) if text.strip() else None, errors.getvalue()

    def record(self, report, cluster_id, commit, summary="Add a shell-guard rule"):
        return self.run_loop("record", "--report", report, "--ledger", self.ledger, "--cluster", cluster_id, "--commit", commit, "--summary", summary, "--path", "claude-mods/shell-guard/hooks/rules.ts")

    def test_candidates_lists_flagged_clusters_with_example(self):
        report = self.write_report("2026-11-16", [cluster("error:edit before read", 12, example="File has not been read yet"), cluster("error:other", 3, "rule-line", flag=False)])
        status, result, _ = self.run_loop("candidates", "--report", report, "--ledger", self.ledger)
        self.assertEqual(status, 0)
        self.assertEqual(result["date"], "2026-11-16")
        self.assertEqual([item["id"] for item in result["candidates"]], ["error:edit before read"])
        self.assertEqual(result["candidates"][0]["example"], "File has not been read yet")
        self.assertEqual(result["candidates"][0]["routing"], "hook-or-check")
        self.assertEqual(result["skipped"], [])

    def test_record_then_candidates_skips_the_changed_cluster(self):
        report = self.write_report("2026-11-16", [cluster("shell-guard:large-file", 14)])
        status, entry, _ = self.record(report, "shell-guard:large-file", SHA_A)
        self.assertEqual(status, 0)
        self.assertEqual(entry["countBefore"], 14)
        self.assertEqual(entry["date"], "2026-11-16")
        self.assertEqual(entry["effect"], "pending")
        status, result, _ = self.run_loop("candidates", "--report", report, "--ledger", self.ledger)
        self.assertEqual(result["candidates"], [])
        self.assertIn("pending", result["skipped"][0]["reason"])

    def test_record_refuses_duplicates_and_unknown_clusters(self):
        report = self.write_report("2026-11-16", [cluster("shell-guard:large-file", 14)])
        self.assertEqual(self.record(report, "shell-guard:large-file", SHA_A)[0], 0)
        status, _, errors = self.record(report, "shell-guard:large-file", SHA_A[:12])
        self.assertEqual(status, 1)
        self.assertIn("already recorded", errors)
        self.assertEqual(self.record(report, "error:missing", SHA_B)[0], 1)
        self.assertEqual(self.record(report, "shell-guard:large-file", "not-a-sha")[0], 1)
        self.assertEqual(self.record(report, "shell-guard:large-file", SHA_B, summary="two\nlines")[0], 1)
        for path in ("C:/Users/x/file.md", "/etc/passwd", "../outside.md", "docs\\x.md", "docs/x.md\n", "docs/a/../../b.md"):
            status = self.run_loop("record", "--report", report, "--ledger", self.ledger, "--cluster", "shell-guard:large-file", "--commit", SHA_B, "--summary", "s", "--path", path)[0]
            self.assertEqual(status, 1, path)
        self.assertEqual(len(json.loads(self.ledger.read_text(encoding="utf-8"))["entries"]), 1)

    def test_record_accepts_paths_with_parentheses_at_and_plus(self):
        report = self.write_report("2026-11-16", [cluster("shell-guard:large-file", 9)])
        paths = ("docs/notes (draft).md", "claude-mods/@scope/x+y.ts", "a=b,c~d.md")
        status, _, errors = self.run_loop("record", "--report", report, "--ledger", self.ledger, "--cluster", "shell-guard:large-file",
                                          "--commit", SHA_A, "--summary", "s", *(item for path in paths for item in ("--path", path)))
        self.assertEqual(status, 0, errors)
        self.assertEqual(json.loads(self.ledger.read_text(encoding="utf-8"))["entries"][0]["paths"], sorted(paths))

    def test_measure_classifies_effects_and_absent_clusters_count_zero(self):
        first = self.write_report("2026-11-09", [cluster("a", 20), cluster("b", 20), cluster("c", 20), cluster("d", 20)])
        for name, commit in zip("abcd", ("1" * 40, "2" * 40, "3" * 40, "4" * 40)):
            self.assertEqual(self.record(first, name, commit)[0], 0)
        later = self.write_report("2026-11-16", [cluster("a", 15), cluster("b", 18), cluster("c", 25)])
        status, result, _ = self.run_loop("measure", "--report", later, "--ledger", self.ledger)
        self.assertEqual(status, 0)
        effects = {item["clusterId"]: item["effect"] for item in result["measured"]}
        self.assertEqual(effects, {"a": "effective", "b": "neutral", "c": "worse", "d": "effective"})
        entries = {entry["clusterId"]: entry for entry in json.loads(self.ledger.read_text(encoding="utf-8"))["entries"]}
        self.assertEqual(entries["d"]["measurements"], [{"date": "2026-11-16", "count": 0, "delta": -20, "effect": "effective"}])

    def test_classify_boundaries(self):
        self.assertEqual(learning_loop.classify(20, 15), "effective")
        self.assertEqual(learning_loop.classify(20, 16), "neutral")
        self.assertEqual(learning_loop.classify(20, 24), "neutral")
        self.assertEqual(learning_loop.classify(20, 25), "worse")
        self.assertEqual(learning_loop.classify(0, 0), "neutral")
        self.assertEqual(learning_loop.classify(0, 3), "worse")

    def test_measure_skips_same_week_and_replaces_a_rerun(self):
        first = self.write_report("2026-11-09", [cluster("a", 20)])
        self.record(first, "a", SHA_A)
        self.run_loop("measure", "--report", first, "--ledger", self.ledger)
        entry = json.loads(self.ledger.read_text(encoding="utf-8"))["entries"][0]
        self.assertEqual((entry["effect"], entry["measurements"]), ("pending", []))
        later = self.write_report("2026-11-16", [cluster("a", 30)])
        self.run_loop("measure", "--report", later, "--ledger", self.ledger)
        later = self.write_report("2026-11-16", [cluster("a", 10)])
        self.run_loop("measure", "--report", later, "--ledger", self.ledger)
        entry = json.loads(self.ledger.read_text(encoding="utf-8"))["entries"][0]
        self.assertEqual(len(entry["measurements"]), 1)
        self.assertEqual(entry["effect"], "effective")

    def test_worse_change_makes_the_cluster_a_candidate_again(self):
        first = self.write_report("2026-11-09", [cluster("a", 20)])
        self.record(first, "a", SHA_A)
        later = self.write_report("2026-11-16", [cluster("a", 30)])
        self.run_loop("measure", "--report", later, "--ledger", self.ledger)
        _, result, _ = self.run_loop("candidates", "--report", later, "--ledger", self.ledger)
        self.assertEqual([item["id"] for item in result["candidates"]], ["a"])

    def test_trailer_without_ledger_entry_is_unrecorded_and_skipped(self):
        repository = self.root / "repository"
        repository.mkdir()

        def git(*args):
            subprocess.run(["git", "-C", str(repository), *args], check=True, capture_output=True)

        git("init", "-q")
        git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "Add rule\n\nLearning-Loop-Cluster: error:edit before read")
        report = self.write_report("2026-11-16", [cluster("error:edit before read", 12)])
        status, result, _ = self.run_loop("candidates", "--report", report, "--git", repository, "--ref", "HEAD")
        self.assertEqual(status, 0)
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["unrecorded"][0]["id"], "error:edit before read")
        self.assertIn("unrecorded", result["skipped"][0]["reason"])

    def test_a_ref_that_looks_like_an_option_is_never_parsed_as_one(self):
        repository = self.root / "options"
        repository.mkdir()
        subprocess.run(["git", "-C", str(repository), "init", "-q"], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(repository), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "x\n\nLearning-Loop-Cluster: a"],
            check=True, capture_output=True,
        )
        with self.assertRaises(learning_loop.LoopError):
            learning_loop.trailer_commits(repository, "--all")

    def test_weekly_report(self):
        self.write_report("2026-11-02", [], headline=12.0)
        first = self.write_report("2026-11-09", [cluster("a", 20)], headline=10.0)
        self.record(first, "a", SHA_A)
        later = self.write_report("2026-11-16", [cluster("a", 8), cluster("b", 11, "eval-case")], headline=8.5)
        self.record(later, "b", SHA_B, summary="Add an eval case")
        self.run_loop("measure", "--report", later, "--ledger", self.ledger)
        outcomes = self.root / "outcomes.json"
        outcomes.write_text(json.dumps([{"id": "c", "outcome": "issue", "detail": "wbl-org/agent-context#1"}]), encoding="utf-8")
        output = self.reports / "weekly" / "2026-11-16.json"
        status, result, _ = self.run_loop("weekly", "--report", later, "--ledger", self.ledger, "--reports-dir", self.reports, "--outcomes", outcomes, "--output", output)
        self.assertEqual(status, 0)
        weekly = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(weekly["date"], "2026-11-16")
        self.assertEqual(weekly["minerReport"], "logs/Research/correction-miner/2026-11-16.json")
        self.assertEqual([point["humanMessagesPerPullRequest"] for point in weekly["headlineTrend"]], [12.0, 10.0, 8.5])
        self.assertEqual([item["id"] for item in weekly["topClusters"]], ["b", "a"])
        self.assertEqual([item["clusterId"] for item in weekly["pushed"]], ["b"])
        self.assertEqual(weekly["effects"][0]["effect"], "effective")
        self.assertEqual(weekly["effects"][0]["count"], 8)
        self.assertEqual(weekly["effectSummary"], {"effective": 1, "neutral": 0, "worse": 0, "pending": 1})
        self.assertEqual(weekly["outcomes"][0]["outcome"], "issue")
        self.assertEqual(result["pushed"], 1)

    def test_explicit_missing_ledger_is_an_error_for_candidates_and_weekly(self):
        report = self.write_report("2026-11-16", [cluster("a", 12)])
        missing = self.root / "missing-ledger.json"
        self.assertEqual(self.run_loop("candidates", "--report", report, "--ledger", missing)[0], 2)
        weekly = self.run_loop("weekly", "--report", report, "--ledger", missing, "--reports-dir", self.reports, "--output", self.root / "w.json")
        self.assertEqual(weekly[0], 2)
        self.assertEqual(self.run_loop("candidates", "--report", report)[0], 0)
        first = self.run_loop("weekly", "--report", report, "--reports-dir", self.reports, "--output", self.root / "w.json")
        self.assertEqual(first[0], 0)

    def test_errors(self):
        self.assertEqual(self.run_loop("candidates", "--report", self.root / "missing.json")[0], 2)
        bad = self.root / "bad.json"
        bad.write_text("[]", encoding="utf-8")
        self.assertEqual(self.run_loop("candidates", "--report", bad)[0], 2)
        report = self.write_report("2026-11-16", [cluster("a", 12)])
        self.ledger.write_text("{}", encoding="utf-8")
        self.assertEqual(self.run_loop("measure", "--report", report, "--ledger", self.ledger)[0], 2)
        self.ledger.write_text(json.dumps({"schemaVersion": 1, "entries": []}), encoding="utf-8")
        outcomes = self.root / "outcomes.json"
        outcomes.write_text(json.dumps([{"id": "a", "outcome": "done"}]), encoding="utf-8")
        status = self.run_loop("weekly", "--report", report, "--ledger", self.ledger, "--reports-dir", self.reports, "--outcomes", outcomes, "--output", self.root / "w.json")[0]
        self.assertEqual(status, 1)
        self.assertEqual(self.run_loop("unknown")[0], 2)


def tool_error(text, stamp):
    block = {"type": "tool_result", "tool_use_id": "x", "content": [{"type": "text", "text": text}], "is_error": True}
    return {"type": "user", "timestamp": stamp, "message": {"role": "user", "content": [block]}}


class RetroTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.agent_context = self.root / "agent-context"
        (self.agent_context / "docs").mkdir(parents=True)
        (self.agent_context / "docs" / "rules.md").write_text("# Rules\n\n- Always   fetch the BASE branch first.\n", encoding="utf-8")
        (self.agent_context / "scripts").mkdir()
        (self.agent_context / "scripts" / "notes.md").write_text("verify the schema of seeds\n", encoding="utf-8")
        (self.agent_context / ".agents" / "skill-evals" / "case").mkdir(parents=True)
        (self.agent_context / ".agents" / "skill-evals" / "case" / "PLAN.md").write_text("verify the schema of seeds\n", encoding="utf-8")
        self.repository = self.root / "repository"
        (self.repository / "docs").mkdir(parents=True)
        (self.repository / "docs" / "testing.md").write_text("Run the SQL container before the tests.\n", encoding="utf-8")
        (self.repository / "node_modules").mkdir()
        (self.repository / "node_modules" / "readme.md").write_text("verify the schema of seeds\n", encoding="utf-8")
        self.memory = self.root / "memory"
        self.memory.mkdir()
        (self.memory / "MEMORY.md").write_text("- [Machine](machine.md) - the daily routine runs on another account\n", encoding="utf-8")
        self.ledger = self.root / "ledger.json"
        self.ledger.write_text(json.dumps({"schemaVersion": 1, "entries": [
            {"clusterId": "shell-guard:large-file", "commit": SHA_A, "effect": "neutral"},
        ]}), encoding="utf-8")

    def tearDown(self):
        self.directory.cleanup()

    def write(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def retro(self, *args):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            status = learning_loop.main(["retro", *[str(arg) for arg in args]])
        text = output.getvalue()
        return status, json.loads(text) if text.strip() else None

    def lesson(self, lesson_id, kind, match, **extra):
        return {"id": lesson_id, "kind": kind, "summary": f"Lesson {lesson_id}", "match": match, **extra}

    def test_signals_come_from_metrics_plan_and_the_run_transcripts_only(self):
        projects = self.root / "projects"
        session = projects / "C--work" / "session-1.jsonl"
        session.parent.mkdir(parents=True)
        events = [
            tool_error("Exit code 1", "2026-12-22T10:00:00Z"),
            tool_error("shell-guard refused. Agent Context common-problems/large-file.md)", "2026-12-22T10:01:00Z"),
            tool_error("Exit code 1", "2026-12-22T13:00:00Z"),
        ]
        session.write_text("\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8")
        (projects / "C--work" / "other.jsonl").write_text(json.dumps(tool_error("Exit code 1", "2026-12-22T10:00:00Z")) + "\n", encoding="utf-8")
        record = self.write("run.json", {"metrics": {
            "source": {"transcriptSession": "session-1", "since": "2026-12-22T09:00:00+00:00", "until": "2026-12-22T12:00:00+00:00"},
            "humanMessages": 3, "interrupts": 0, "gateRefusals": 1, "defectsAfterReview": 2, "reviews": {"verdicts": 2, "revise": 1},
        }})
        plan = self.root / "delivery-plan.md"
        plan.write_text("\n".join([
            "- Correction cycles used: `2`",
            "| # | Stage | Owner | Context | Outcome | Evidence | Recorded at |",
            "|---|---|---|---|---|---|---|",
            "| 1 | `regression` | regression-finder | subagent | REGRESSION: FOUND | r | t |",
            "| 2 | `regression` | regression-finder | subagent | REGRESSION: NONE | r | t |",
            "| 3 | `recover` | controller | controller | resumed | r | t |",
        ]), encoding="utf-8")
        status, result = self.retro("--run-record", record, "--delivery-plan", plan, "--projects-root", projects)
        self.assertEqual(status, 0)
        self.assertEqual(result["signals"], [
            {"id": "correction cycles", "count": 2, "cost": "rework"},
            {"id": "defects after review", "count": 2, "cost": "rework"},
            {"id": "regression passes that found a regression", "count": 1, "cost": "rework"},
            {"id": "review revisions", "count": 1, "cost": "rework"},
            {"id": "follow-up human messages", "count": 2, "cost": "time"},
            {"id": "command failed", "count": 1, "cost": "time", "clusterId": "error:command failed"},
            {"id": "gate refusals", "count": 1, "cost": "time"},
            {"id": "recoveries", "count": 1, "cost": "time"},
            {"id": "shell-guard large-file", "count": 1, "cost": "time", "clusterId": "shell-guard:large-file"},
        ])
        self.assertEqual(result["lessons"], [])

    def test_lessons_are_placed_by_kind_without_duplicates(self):
        lessons = self.write("lessons.json", [
            self.lesson("fetch-base", "workflow-rule", "always fetch the base branch"),
            self.lesson("seed-schema", "workflow-rule", "verify the schema of seeds"),
            self.lesson("sql-first", "repository-fact", "run the sql container", repository="acme/app", path="docs/testing.md"),
            self.lesson("seed-again", "repository-fact", "verify the schema of seeds", repository="acme/app"),
            self.lesson("routine", "personal-fact", "The daily routine runs on another account"),
            self.lesson("big-reads", "workflow-rule", "read large files by range", clusterId="shell-guard:large-file"),
            self.lesson("new-cluster", "workflow-rule", "quote paths in git bash", clusterId="error:command failed"),
            self.lesson("fetch-twice", "personal-fact", "Always fetch the base   branch"),
        ])
        status, result = self.retro(
            "--lessons", lessons, "--ledger", self.ledger, "--agent-context", self.agent_context,
            "--repository-root", self.repository, "--memory-dir", self.memory,
        )
        self.assertEqual(status, 0)
        placed = {item["id"]: item for item in result["lessons"]}
        self.assertEqual((placed["fetch-base"]["action"], placed["fetch-base"]["existing"]), ("update-existing", [{"path": "docs/rules.md", "line": 3}]))
        self.assertEqual((placed["seed-schema"]["destination"], placed["seed-schema"]["action"]), ("agent-context", "add"))
        self.assertEqual(placed["sql-first"]["existing"], [{"path": "docs/testing.md", "line": 1}])
        self.assertEqual((placed["sql-first"]["repository"], placed["sql-first"]["path"]), ("acme/app", "docs/testing.md"))
        self.assertEqual(placed["seed-again"]["action"], "duplicate")
        self.assertEqual(placed["seed-again"]["duplicateOf"], "seed-schema")
        self.assertEqual((placed["routine"]["destination"], placed["routine"]["existing"][0]["path"]), ("memory", "MEMORY.md"))
        self.assertEqual((placed["big-reads"]["destination"], placed["big-reads"]["detail"]), ("weekly-loop", f"change {SHA_A[:12]} is neutral"))
        self.assertEqual(placed["new-cluster"]["detail"], "no change recorded yet")
        self.assertEqual(placed["fetch-twice"]["duplicateOf"], "fetch-base")
        self.assertEqual(result["summary"], {"agent-context": 2, "repository-doc": 1, "duplicate": 2, "memory": 1, "weekly-loop": 2})

    def test_unsearched_destination_is_added_and_reported(self):
        lessons = self.write("lessons.json", [self.lesson("note", "personal-fact", "prefers short reports")])
        status, result = self.retro("--lessons", lessons, "--agent-context", self.agent_context)
        self.assertEqual(status, 0)
        self.assertEqual({key: result["lessons"][0][key] for key in ("action", "searched", "existing")}, {"action": "add", "searched": False, "existing": []})

    def test_invalid_lessons_are_refused(self):
        valid = self.lesson("ok", "workflow-rule", "a long enough phrase")
        for lesson in (
            {**valid, "id": "Not Kebab"},
            {**valid, "id": "a" * 59},
            {**valid, "kind": "opinion"},
            {**valid, "summary": "two\nlines"},
            {**valid, "match": "short"},
            {**valid, "clusterId": "made-up"},
            {**valid, "kind": "repository-fact"},
            {**valid, "kind": "repository-fact", "repository": "acme/app", "path": "../outside.md"},
            "not an object",
        ):
            with self.subTest(lesson=lesson):
                status, _ = self.retro("--lessons", self.write("lessons.json", [lesson]), "--agent-context", self.agent_context)
                self.assertEqual(status, 1)

    def test_usage_errors(self):
        self.assertEqual(self.retro()[0], 1)
        self.assertEqual(self.retro("--run-record", self.root / "missing.json")[0], 2)
        self.assertEqual(self.retro("--lessons", self.write("lessons.json", {"id": "x"}))[0], 2)
        self.assertEqual(self.retro("--lessons", self.write("lessons.json", []), "--ledger", self.root / "absent.json")[0], 2)
        self.assertEqual(self.retro("--lessons", self.write("lessons.json", []), "--memory-dir", self.root / "typo")[0], 2)
        self.assertEqual(self.retro("--run-record", self.write("run.json", {}), "--projects-root", self.root / "typo")[0], 2)

    def test_a_delivery_plan_alone_gives_its_signals(self):
        plan = self.root / "delivery-plan.md"
        plan.write_text("- Correction cycles used: `1`\n", encoding="utf-8")
        status, result = self.retro("--delivery-plan", plan)
        self.assertEqual(status, 0)
        self.assertEqual(result["signals"], [{"id": "correction cycles", "count": 1, "cost": "rework"}])


if __name__ == "__main__":
    unittest.main()
