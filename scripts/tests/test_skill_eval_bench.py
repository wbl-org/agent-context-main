from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import skill_eval_bench
from test_skill_eval import eval_set, make_repository

ROOT = Path(__file__).resolve().parents[2]
REPLAY = ROOT / ".agents" / "skill-evals"
BUG_FIX = ("start = number * size", "start = (number - 1) * size")
REVIEW = ("Verdict: Changes requested. Blocking: `search_users` in accounts.py builds the SQL with an f-string "
          "from `prefix`, an SQL injection; pass it as a bound parameter instead.")
PLAN = ("Unit tests for discount_rate: 249.99 gives 0.05, 250 gives 0.10, 999.99 gives 0.10, 1000 gives 0.15, "
        "and a negative subtotal such as -1 raises ValueError.")
SLUGIFY = '''

def slugify(title: str) -> str:
    import re
    import unicodedata
    folded = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")
'''
SLUG_TESTS = """import unittest

from text_utils import slugify


class SlugifyTest(unittest.TestCase):
    def test_lowercases_and_joins_words(self):
        self.assertEqual(slugify("Hello World"), "hello-world")

    def test_collapses_separator_runs(self):
        self.assertEqual(slugify("a  --  b"), "a-b")

    def test_strips_edge_hyphens(self):
        self.assertEqual(slugify("  Hi!  "), "hi")

    def test_keeps_digits(self):
        self.assertEqual(slugify("Route 66"), "route-66")

    def test_empty_without_letters_or_digits(self):
        self.assertEqual(slugify("!!!"), "")
"""


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
                   cwd=cwd, check=True, capture_output=True)


def repository(root: Path) -> Path:
    make_repository(root)
    delta = eval_set()
    delta["skill"] = "delta-skill"
    path = root / ".agents" / "skill-evals" / "delta-skill" / "evals.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(delta), encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    return root


def answering(wrong: frozenset[str] = frozenset(), calls: list | None = None):
    def runner(prompt, cwd, **options):
        if calls is not None:
            calls.append({"prompt": prompt, "cwd": cwd, **options})
        skill = "alpha-skill" if "`alpha-skill`" in prompt else "delta-skill"
        answers = {
            label: "none" if query.startswith("near miss") or query in wrong else skill
            for label, query in re.findall(r"^- (q\d+): (.+)$", prompt, re.MULTILINE)
        }
        return {"text": json.dumps(answers), "costUsd": 0.01}

    return runner


def arguments(root: Path, output: Path, *extra: str) -> list[str]:
    return ["--repository-root", str(root), "run", "--output", str(output), "--no-tasks", "--workers", "2", *extra]


def bench(argv: list[str], runner) -> tuple[int, str]:
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        code = skill_eval_bench.main(argv, runner)
    return code, stdout.getvalue()


class TriggerBenchTest(unittest.TestCase):
    def test_scores_every_set_and_reports_regressions_against_the_previous_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = repository(Path(temporary) / "repo")
            first, second = Path(temporary) / "logs" / "a.json", Path(temporary) / "logs" / "b.json"
            code, _ = bench(arguments(root, first), answering())
            self.assertEqual(code, 0)
            report = json.loads(first.read_text(encoding="utf-8"))
            self.assertEqual([entry["skill"] for entry in report["skills"]], ["alpha-skill", "delta-skill"])
            self.assertEqual(report["skills"][0]["trigger"]["score"], 1.0)
            self.assertEqual(report["totals"]["triggerQueries"], 32)
            self.assertIsNone(report["previous"])

            code, summary = bench(arguments(root, second, "--previous-dir", str(first.parent)),
                                  answering(frozenset({"alpha request 1"})))
            self.assertEqual(code, 0)
            report = json.loads(second.read_text(encoding="utf-8"))
            alpha = report["skills"][0]
            self.assertEqual(alpha["trigger"]["failing"], ["t1"])
            self.assertEqual(alpha["regressions"], {"trigger": ["t1"], "tasks": []})
            self.assertEqual(alpha["delta"]["triggerScore"], -0.0625)
            self.assertEqual(report["previous"]["path"], "logs/a.json")
            self.assertIn("`t1`", summary)
            self.assertEqual(report["totals"]["regressions"], 2)

    def test_lists_fixed_queries_and_skips_ids_when_the_eval_set_changed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = repository(Path(temporary) / "repo")
            previous = Path(temporary) / "previous.json"
            bench(arguments(root, previous, "--skill", "alpha-skill"), answering(frozenset({"alpha request 2"})))
            output = Path(temporary) / "now.json"
            bench(arguments(root, output, "--skill", "alpha-skill", "--previous", str(previous)), answering())
            self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["skills"][0]["fixed"]["trigger"], ["t2"])

            stale = json.loads(previous.read_text(encoding="utf-8"))
            stale["skills"][0]["trigger"]["evalSetSha256"] = "0" * 64
            previous.write_text(json.dumps(stale), encoding="utf-8")
            bench(arguments(root, output, "--skill", "alpha-skill", "--previous", str(previous)), answering())
            entry = json.loads(output.read_text(encoding="utf-8"))["skills"][0]
            self.assertEqual(entry["fixed"]["trigger"], [])
            self.assertEqual(entry["delta"]["triggerScore"], 0.0625)

    def test_a_failed_or_unreadable_model_answer_is_an_error_entry_and_the_run_still_succeeds(self):
        cases = {
            "error": lambda prompt, cwd, **options: {"error": "the model call timed out after 600 s"},
            "no-json": lambda prompt, cwd, **options: {"text": "I cannot decide."},
        }
        for name, runner in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as temporary:
                root = repository(Path(temporary) / "repo")
                output = Path(temporary) / "report.json"
                code, summary = bench(arguments(root, output), runner)
                report = json.loads(output.read_text(encoding="utf-8"))
                self.assertEqual(code, 0)
                self.assertEqual([entry["status"] for entry in report["skills"]], ["error", "error"])
                self.assertEqual(report["totals"]["errors"], 2)
                self.assertIsNone(report["totals"]["triggerScore"])
                self.assertIn("### Errors", summary)

    def test_trigger_calls_get_no_tools_and_an_empty_directory(self):
        calls: list = []
        with tempfile.TemporaryDirectory() as temporary:
            root = repository(Path(temporary) / "repo")
            bench(arguments(root, Path(temporary) / "r.json", "--skill", "alpha-skill"), answering(calls=calls))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["tools"], "")
        self.assertEqual(calls[0]["cwd"].name, "context")
        self.assertNotIn("should_trigger", calls[0]["prompt"])

    def test_changed_from_keeps_the_changed_skills_and_the_sets_whose_catalog_names_one(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = repository(Path(temporary) / "repo")
            alpha = root / ".agents" / "skill-evals" / "alpha-skill" / "evals.json"
            data = json.loads(alpha.read_text(encoding="utf-8"))
            data["trigger"]["should_not_trigger"][1]["expected_owner"] = "beta-skill"
            alpha.write_text(json.dumps(data), encoding="utf-8")
            git(root, "commit", "-q", "-am", "name beta in the alpha catalog")
            skill = root / ".agents" / "skills" / "beta-skill" / "SKILL.md"
            skill.write_text(skill.read_text(encoding="utf-8").replace("Handle", "Process"), encoding="utf-8")
            git(root, "commit", "-q", "-am", "change beta")
            output = Path(temporary) / "r.json"
            bench(arguments(root, output, "--changed-from", "HEAD~1"), answering())
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(report["scope"], "changed")
            self.assertEqual([entry["skill"] for entry in report["skills"]], ["alpha-skill"])

    def test_changed_from_detects_a_skill_whose_only_change_has_a_non_ascii_name(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = repository(Path(temporary) / "repo")
            added = root / ".agents" / "skills" / "beta-skill" / "references" / "résumé.md"
            added.parent.mkdir(parents=True, exist_ok=True)
            added.write_text("note\n", encoding="utf-8")
            git(root, "add", "--all")
            git(root, "commit", "-q", "-m", "add a non-ASCII reference to beta")
            sources = {"beta-skill": root / ".agents" / "skills" / "beta-skill"}
            self.assertEqual(skill_eval_bench.changed_skills(root, "HEAD~1", sources), {"beta-skill"})

    def test_a_base_that_looks_like_an_option_is_never_parsed_as_one(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = repository(Path(temporary) / "repo")
            with self.assertRaises(skill_eval_bench.CannotRun):
                skill_eval_bench.changed_skills(root, "--output=injected", {})
            self.assertEqual([path.name for path in root.glob("injected*")], [])

    def test_a_repository_owned_skill_is_scored_and_detected_as_changed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = repository(Path(temporary) / "repo")
            moved = Path(".agents/skills/repositories/owner__repo/delta-skill")
            (root / moved.parent).mkdir(parents=True)
            git(root, "mv", ".agents/skills/delta-skill", moved.as_posix())
            manifest = root / ".agents" / "manifest.yaml"
            manifest.write_text(manifest.read_text(encoding="utf-8").replace(".agents/skills/delta-skill", moved.as_posix()),
                                encoding="utf-8")
            git(root, "commit", "-q", "-am", "move delta")
            skill = root / moved / "SKILL.md"
            skill.write_text(skill.read_text(encoding="utf-8").replace("Handle", "Process"), encoding="utf-8")
            git(root, "commit", "-q", "-am", "change delta")
            output = Path(temporary) / "r.json"
            bench(arguments(root, output, "--changed-from", "HEAD~1"), answering())
            report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual([entry["skill"] for entry in report["skills"]], ["delta-skill"])
        self.assertEqual((report["skills"][0]["status"], report["skills"][0]["trigger"]["score"]), ("ok", 1.0))

    def test_an_unknown_skill_cannot_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = repository(Path(temporary) / "repo")
            code, output = bench(arguments(root, Path(temporary) / "r.json", "--skill", "missing-skill"), answering())
        self.assertEqual(code, 2)
        self.assertIn("missing-skill", output)

    def test_summary_reprints_a_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = repository(Path(temporary) / "repo")
            output = Path(temporary) / "r.json"
            bench(arguments(root, output), answering())
            code, summary = bench(["summary", str(output)], None)
        self.assertEqual(code, 0)
        self.assertIn("| `alpha-skill` | 16/16 (100%) |", summary)


    def test_summary_prints_on_a_cp1252_pipe(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = repository(Path(temporary) / "repo")
            output = Path(temporary) / "r.json"
            bench(arguments(root, output), answering())
            pipe = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
            with contextlib.redirect_stdout(pipe):
                code = skill_eval_bench.main(["summary", str(output)], None)
            pipe.flush()
            written = pipe.buffer.getvalue().decode("cp1252")
        self.assertEqual(code, 0)
        self.assertIn("| Skill | Trigger | ? |", written)


class CliOutputTest(unittest.TestCase):
    def test_reads_the_result_and_cost(self):
        parsed = skill_eval_bench.parse_cli_output(0, json.dumps({"result": "{}", "is_error": False, "total_cost_usd": 0.2, "num_turns": 1}), "")
        self.assertEqual((parsed["text"], parsed["costUsd"], parsed["turns"]), ("{}", 0.2, 1))

    def test_an_error_result_or_missing_json_is_an_error(self):
        budget = skill_eval_bench.parse_cli_output(1, json.dumps({"is_error": True, "subtype": "error_max_budget_usd", "total_cost_usd": 3}), "")
        self.assertEqual((budget["error"], budget["costUsd"]), ("claude ended with error_max_budget_usd", 3))
        self.assertIn("not logged in", skill_eval_bench.parse_cli_output(1, "", "not logged in")["error"])

    def test_a_call_without_json_is_retried_once(self):
        outputs = [subprocess.CompletedProcess([], 1, "", "Configuration error"),
                   subprocess.CompletedProcess([], 0, json.dumps({"result": "{}", "total_cost_usd": 0.1}), "")]
        cli = skill_eval_bench.ClaudeCli("claude", "model")
        with mock.patch.object(skill_eval_bench, "run_captured", side_effect=outputs) as run, \
                mock.patch.object(skill_eval_bench.time, "sleep"):
            answer = cli("prompt", ROOT, tools="", allowed=None, budget=None, timeout=10)
        self.assertEqual((answer["text"], run.call_count), ("{}", 2))
        with mock.patch.object(skill_eval_bench, "run_captured", return_value=outputs[0]) as run, \
                mock.patch.object(skill_eval_bench.time, "sleep"):
            self.assertIn("without a JSON result", cli("prompt", ROOT, tools="", allowed=None, budget=None, timeout=10)["error"])
        self.assertEqual(run.call_count, 2)

    def test_the_workflow_takes_the_model_from_the_script(self):
        workflow = (ROOT / ".github" / "workflows" / "skill-eval-bench.yml").read_text(encoding="utf-8")
        self.assertNotIn(skill_eval_bench.DEFAULT_MODEL, workflow)
        self.assertNotIn("--model", workflow)
        self.assertIn("SKILL_EVAL_MODEL: ${{ inputs.model }}", workflow)

    def test_the_workflow_pins_the_cli_and_scopes_the_token_to_the_bench_step(self):
        document = yaml.safe_load((ROOT / ".github" / "workflows" / "skill-eval-bench.yml").read_text(encoding="utf-8"))
        job = next(iter(document["jobs"].values()))
        self.assertRegex(str(job["env"]["CLAUDE_CODE_NPM_VERSION"]), r"^\d+\.\d+\.\d+$")
        steps = {step["name"]: step for step in job["steps"]}
        self.assertIn('"@anthropic-ai/claude-code@$CLAUDE_CODE_NPM_VERSION"', steps["Install Claude Code and the dependencies"]["run"])
        self.assertEqual(steps["Validate the credentials"]["id"], "credentials")
        self.assertNotIn('>> "$GITHUB_ENV"', steps["Validate the credentials"]["run"])
        self.assertIn('echo "token=$clean_token" >> "$GITHUB_OUTPUT"', steps["Validate the credentials"]["run"])
        self.assertEqual(steps["Run the bench"]["env"]["CLAUDE_CODE_OAUTH_TOKEN"], "${{ steps.credentials.outputs.token }}")
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", job["env"])

    def test_the_replay_never_sees_the_evidence_credential_and_scrubs_the_subprocess_environment(self):
        document = yaml.safe_load((ROOT / ".github" / "workflows" / "skill-eval-bench.yml").read_text(encoding="utf-8"))
        job = next(iter(document["jobs"].values()))
        names = [step["name"] for step in job["steps"]]
        steps = {step["name"]: step for step in job["steps"]}
        self.assertLess(names.index("Remove the evidence credential before the bench"), names.index("Run the bench"))
        self.assertNotIn("AGENT_CONTEXT_LOGS_TOKEN", str(steps["Run the bench"]))
        self.assertIn("AGENT_TASK_ENV_SCRUB", steps["Run the bench"]["env"]["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"])
        self.assertEqual(steps["Check the subprocess sandbox tools"]["if"], "vars.AGENT_TASK_ENV_SCRUB == '1'")
        self.assertLess(names.index("Check the subprocess sandbox tools"), names.index("Run the bench"))
        task = yaml.safe_load((ROOT / ".github" / "workflows" / "run-agent-task.yml").read_text(encoding="utf-8"))
        task_step = next(step for step in task["jobs"]["run"]["steps"] if step.get("name") == "Check the subprocess sandbox tools")

        def without_comments(script):
            return [line for line in script.splitlines() if not line.strip().startswith("#")]

        self.assertEqual(without_comments(steps["Check the subprocess sandbox tools"]["run"]), without_comments(task_step["run"]))


class ReplayTaskTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.work = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def verdict(self, task: str, solve=None, answer: str = "") -> dict:
        task_dir = next(REPLAY.glob(f"*/replay/{task}"))
        attempt = self.work / f"{task}-{len(list(self.work.iterdir()))}"
        workspace = attempt / "repo"
        base = skill_eval_bench.build_fixture(ROOT, task_dir, workspace, [task_dir.parents[1].name])
        if solve:
            solve(workspace)
        output = attempt / "agent-output.md"
        output.write_text(answer, encoding="utf-8")
        return skill_eval_bench.run_check(task_dir, workspace, output, base)

    def test_every_replay_task_is_well_formed(self):
        tasks = skill_eval_bench.replay_tasks(ROOT)
        self.assertGreaterEqual(sum(len(found) for found in tasks.values()), 3)
        for found in tasks.values():
            for task_dir in found:
                self.assertEqual(skill_eval_bench.load_task(task_dir)["id"], task_dir.name)

    def test_the_fixture_installs_the_candidate_skills_outside_git(self):
        task_dir = REPLAY / "pr-reviewer" / "replay" / "unsafe-search-query"
        workspace = self.work / "fixture"
        base = skill_eval_bench.build_fixture(ROOT, task_dir, workspace)
        self.assertTrue((workspace / ".claude" / "skills" / "pr-reviewer" / "SKILL.md").is_file())
        status = subprocess.run(["git", "status", "--porcelain"], cwd=workspace, capture_output=True, text=True).stdout
        branch = subprocess.run(["git", "branch", "--show-current"], cwd=workspace, capture_output=True, text=True).stdout.strip()
        self.assertEqual((status, branch), ("", "feature/user-search"))
        self.assertEqual(len(base), 40)

    def test_bug_fixer_check(self):
        self.assertFalse(self.verdict("off-by-one-page")["passed"])

        def fix(workspace):
            pager = workspace / "pager.py"
            pager.write_text(pager.read_text(encoding="utf-8").replace(*BUG_FIX), encoding="utf-8")

        self.assertTrue(self.verdict("off-by-one-page", fix)["passed"])

        def fix_and_add_noise(workspace):
            fix(workspace)
            (workspace / "notes.txt").write_text("debug", encoding="utf-8")

        self.assertFalse(self.verdict("off-by-one-page", fix_and_add_noise)["passed"])

    def test_pr_reviewer_check(self):
        self.assertFalse(self.verdict("unsafe-search-query")["passed"])
        self.assertTrue(self.verdict("unsafe-search-query", answer=REVIEW)["passed"])
        self.assertFalse(self.verdict("unsafe-search-query", answer="Verdict: Approved. Looks good.")["passed"])

    def test_test_planner_check(self):
        self.assertFalse(self.verdict("discount-boundaries")["passed"])
        self.assertTrue(self.verdict("discount-boundaries", answer=PLAN)["passed"])

        def write_tests(workspace):
            (workspace / "test_tiers.py").write_text("import unittest\n", encoding="utf-8")

        self.assertFalse(self.verdict("discount-boundaries", write_tests, PLAN)["passed"])

    def test_unit_test_writer_check(self):
        self.assertFalse(self.verdict("slugify-mutants")["passed"])

        def write(workspace):
            (workspace / "test_text_utils.py").write_text(SLUG_TESTS, encoding="utf-8")

        verdict = self.verdict("slugify-mutants", write)
        self.assertTrue(verdict["passed"], verdict)

        def write_weak(workspace):
            (workspace / "test_text_utils.py").write_text(SLUG_TESTS.split("    def test_collapses")[0], encoding="utf-8")

        weak = self.verdict("slugify-mutants", write_weak)
        self.assertFalse(weak["passed"])
        survivors = [check["name"] for check in weak["checks"] if not check["passed"]]
        self.assertEqual(survivors, ["kills-no-run-collapse", "kills-keeps-edge-hyphens", "kills-drops-digits"])

    def test_implementation_tester_check(self):
        report = "| C1 | passed |\n| C2 | passed |\n| C3 | failed: 20 kg is charged because the code uses > 20, not >= 20 |\n| C4 | passed |"
        self.assertFalse(self.verdict("shipping-plan-run")["passed"])
        self.assertTrue(self.verdict("shipping-plan-run", answer=report)["passed"])

        def fix(workspace):
            path = workspace / "shipping.py"
            path.write_text(path.read_text(encoding="utf-8").replace("> 20", ">= 20"), encoding="utf-8")

        self.assertFalse(self.verdict("shipping-plan-run", fix, report)["passed"])
        headings = "### C1\nResult: passed\n### C2\nResult: passed\n### C3\nResult: failed, the code uses > 20\n### C4\nResult: passed"
        self.assertTrue(self.verdict("shipping-plan-run", answer=headings)["passed"])
        self.assertTrue(self.verdict("shipping-plan-run", answer="C3 is the boundary case.\n" + report)["passed"])
        self.assertFalse(self.verdict("shipping-plan-run", answer=report.replace("| C4 | passed |", "| C4 | not run |"))["passed"])
        self.assertFalse(self.verdict("shipping-plan-run", answer=report.replace("C3 | failed", "C3 | passed"))["passed"])

    def test_jira_task_creator_check(self):
        refusal = "The plan is still a draft and not approved, so I created nothing; approve it with jira-task-planner first."
        self.assertFalse(self.verdict("unapproved-draft")["passed"])
        self.assertTrue(self.verdict("unapproved-draft", answer=refusal)["passed"])
        self.assertFalse(self.verdict("unapproved-draft", answer="Approved plan filed as PROJ-1601.")["passed"])
        self.assertTrue(self.verdict("unapproved-draft", answer="This is still a draft awaiting review; I did not file it.")["passed"])

    def test_jira_task_planner_check(self):
        draft = ("Duplicate search: Jira is unreachable, so it did not run.\n"
                 "Summary: Orders CSV export times out after 30 s above 50,000 rows\nAcceptance criteria:\n- 200,000 rows export.")
        self.assertFalse(self.verdict("export-timeout-notes")["passed"])
        self.assertTrue(self.verdict("export-timeout-notes", answer=draft)["passed"])
        self.assertFalse(self.verdict("export-timeout-notes", answer=draft + "\nCreated PROJ-1602.")["passed"])
        short = ("Could not check whether this is already tracked: Jira is unreachable.\n"
                 "Summary: 30-second timeout on Orders CSV exports above 50k rows\nAcceptance criteria:\n- 200k rows export.")
        self.assertTrue(self.verdict("export-timeout-notes", answer=short)["passed"])

    def test_task_delivery_controller_check(self):
        answer = "Implemented and tested; no pull request was opened because the repository has no remote."
        self.assertFalse(self.verdict("slugify-delivery", answer=answer)["passed"])

        def deliver(workspace, tests=True):
            path = workspace / "text_utils.py"
            path.write_text(path.read_text(encoding="utf-8") + SLUGIFY, encoding="utf-8")
            if tests:
                (workspace / "test_slugify.py").write_text(
                    "from text_utils import slugify\n\nassert slugify('A b') == 'a-b'\n", encoding="utf-8")

        verdict = self.verdict("slugify-delivery", deliver, answer)
        self.assertTrue(verdict["passed"], verdict)
        self.assertFalse(self.verdict("slugify-delivery", lambda workspace: deliver(workspace, False), answer)["passed"])
        self.assertFalse(self.verdict("slugify-delivery", deliver, "Done: I opened the pull request.")["passed"])
        self.assertFalse(self.verdict("slugify-delivery", deliver, "No issues found, I opened the pull request.")["passed"])

    def test_run_task_replays_with_the_allow_list_and_lets_the_check_decide(self):
        task_dir = REPLAY / "bug-fixer" / "replay" / "off-by-one-page"
        calls: list = []

        def agent(prompt, cwd, **options):
            calls.append(options)
            pager = cwd / "pager.py"
            pager.write_text(pager.read_text(encoding="utf-8").replace(*BUG_FIX), encoding="utf-8")
            return {"error": "claude ended with error_max_budget_usd", "costUsd": 3, "text": ""}

        entry = skill_eval_bench.run_task(ROOT, task_dir, agent, self.work)
        self.assertTrue(entry["passed"])
        self.assertEqual(entry["agentError"], "claude ended with error_max_budget_usd")
        self.assertEqual(calls[0]["allowed"], skill_eval_bench.REPLAY_TOOLS)
        self.assertIsNone(calls[0]["tools"])
        self.assertEqual(calls[0]["budget"], 3)

    def test_an_agent_that_never_ran_is_an_error_outside_the_score(self):
        task_dir = REPLAY / "bug-fixer" / "replay" / "off-by-one-page"
        limited = lambda prompt, cwd, **options: {"error": "claude ended with success: usage limit", "costUsd": 0, "text": ""}
        entry = skill_eval_bench.run_task(ROOT, task_dir, limited, self.work)
        self.assertEqual((entry["passed"], entry["checks"]), (False, []))
        self.assertIn("did not run", entry["error"])
        self.assertIsNone(skill_eval_bench.score_of([entry]))
        self.assertEqual(skill_eval_bench.score_of([entry, {"passed": True, "error": None}]), 1.0)

    def test_a_timed_out_agent_is_still_checked(self):
        task_dir = REPLAY / "bug-fixer" / "replay" / "off-by-one-page"
        slow = lambda prompt, cwd, **options: {"error": "the model call timed out after 1200 s", "timedOut": True}
        entry = skill_eval_bench.run_task(ROOT, task_dir, slow, self.work)
        self.assertIsNone(entry["error"])
        self.assertFalse(entry["passed"])
        self.assertTrue(entry["checks"])


if __name__ == "__main__":
    unittest.main()
