from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "validate_plan.py"
TEMPLATES = ROOT / "templates" / "development"
sys.path.insert(0, str(ROOT / "scripts"))

import validate_plan

RUN_ID = "20260929T194328Z-phase3-scripts"


def run_cli(*arguments: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=cwd,
        check=False,
    )


def implementation_plan(classification: str = "new implementation", checkpoint: str = "answered", status: str = "ready") -> str:
    text = (TEMPLATES / "implementation-plan.md").read_text(encoding="utf-8")
    for placeholder, value in (
        ("`<run-id>`", f"`{RUN_ID}`"),
        ("`<owner>/<repository>`", "`owner/repo`"),
        ("`<PR, branch, Jira key, issue, or explicit request>`", "pull request 12"),
        ("`<ISO-8601 timestamp>`", "`2026-09-29T19:43:28Z`"),
    ):
        text = text.replace(placeholder, value)
    text = re.sub(r"^- Status: .*$", f"- Status: `{status}`", text, flags=re.M)
    text = re.sub(r"^- Classification: .*$", f"- Classification: `{classification}`", text, flags=re.M)
    text = re.sub(r"^- Design checkpoint: .*$", f"- Design checkpoint: `{checkpoint}`", text, flags=re.M)
    return re.sub(r"^- Questions asked to the user: .*$", "- Questions asked to the user: which layout?", text, flags=re.M)


def review_plan(review_type: str = "review") -> str:
    text = (TEMPLATES / "review-plan.md").read_text(encoding="utf-8")
    for placeholder, value in (
        ("`<run-id>`", f"`{RUN_ID}`"),
        ("`<owner/repository>`", "`owner/repo`"),
        ("`<PR, branch, commit range, or review target>`", "pull request 12"),
        ("`<review | re-review>`", f"`{review_type}`"),
        ("`<ISO-8601 timestamp>`", "`2026-09-29T19:43:28+02:00`"),
        ("`<ready | partial | blocked>`", "`ready`"),
    ):
        text = text.replace(placeholder, value)
    return text


LEDGER_HEADER = "| # | Stage | Owner | Context | Outcome | Evidence | Recorded at |\n|---|---|---|---|---|---|---|\n"


def delivery_plan(session: str = "RUNNING", used: str = "0", iterations: str = "0", rows: tuple[str, ...] = ()) -> str:
    text = (TEMPLATES / "delivery-plan.md").read_text(encoding="utf-8")
    for placeholder, value in (
        ("`<run-id>`", f"`{RUN_ID}`"),
        ("`<owner>/<repository>`", "`owner/repo`"),
        ("`<Jira key, issue, branch, or explicit request>`", "PROJ-4"),
        ("`<ISO-8601 timestamp>`", "`2026-09-29T19:43:28Z`"),
    ):
        text = text.replace(placeholder, value)
    for name, value in (
        ("Status", "ready"),
        ("Publication level", "ready"),
        ("Session status", session),
        ("Correction cycles used", used),
        ("Review iterations started", iterations),
    ):
        text = re.sub(rf"^- {name}: .*$", f"- {name}: `{value}`", text, flags=re.M)
    return text.replace(LEDGER_HEADER, LEDGER_HEADER + "".join(row + "\n" for row in rows))


COMPLETE = "2026-11-02T00:00:00Z"


def dated(text: str, created: str = COMPLETE) -> str:
    return re.sub(r"^- Created at: .*$", f"- Created at: `{created}`", text, count=1, flags=re.M)


def filled(text: str) -> str:
    text = text.replace("`<sha256 fingerprint of the controller's instruction bundle>`", "`sha256:" + "e" * 64 + "`")
    text = re.sub(r"<[^<>\n]+>", "Filled in", text.replace("`covered`, `partial`, or `blocked`", "`covered`"))
    return text.replace("## Validation strategy\n", "## Validation strategy\n- `python scripts/dev_run.py validate runs/<run-id>.json`\n")


def failing_sections(errors: list[str]) -> list[str]:
    return [re.match(r"## (.+?) (?:still holds|holds no)", error).group(1) for error in errors if error.startswith("## ")]


class PlanTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, text: str, name: str = "implementation-plan.md", run_id: str = RUN_ID) -> Path:
        path = self.root / "plans" / run_id / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def errors(self, text: str, **options: object) -> list[str]:
        return validate_plan.validate(self.write(text), **options)["errors"]


class PlanRuleTests(PlanTestCase):
    def test_filled_templates_are_valid(self):
        self.assertEqual(self.errors(implementation_plan()), [])
        self.assertEqual(self.errors(implementation_plan("existing-behavior change", "answered")), [])
        self.assertEqual(
            ["an implementation plan requires the task-start understanding checkpoint"],
            self.errors(implementation_plan("existing-behavior change", "not required")),
        )
        result = validate_plan.validate(self.write(review_plan(), "review-plan.md"))
        self.assertEqual((result["kind"], result["errors"]), ("review", []))

    def test_missing_section(self):
        text = implementation_plan().replace("## Objective\n", "## Goal\n")
        self.assertEqual(self.errors(text), ["missing section: ## Objective"])

    def test_identity_rules(self):
        for old, new, error in (
            (f"`{RUN_ID}`", "`20260929T000000Z-other`", "the Run ID '20260929T000000Z-other' differs from the plan directory '20260929T194328Z-phase3-scripts'"),
            (f"`{RUN_ID}`", "`a..b`", "the Run ID 'a..b' does not match the run-ID grammar"),
            ("- Status: `ready`", "- Status: `done`", "the status must be one of ready, partial, blocked"),
            ("`2026-09-29T19:43:28Z`", "`2026-09-29T19:43:28`", "Created at must be an ISO-8601 time with a timezone"),
            (
                "- Target: pull request 12",
                "- Target: `<PR, branch, Jira key, issue, or explicit request>`",
                "Plan identity field Target still holds a template placeholder",
            ),
            ("- Repository: `owner/repo`\n", "", "Plan identity lacks Repository"),
            ("- Status: `ready`", "- Status: `ready`, `partial`, or `blocked`", "the status must be one of ready, partial, blocked"),
        ):
            with self.subTest(error=error):
                self.assertIn(error, self.errors(implementation_plan().replace(old, new)))

    def test_values_may_carry_notes_and_angle_brackets(self):
        text = (
            implementation_plan()
            .replace("- Target: pull request 12", "- Target: follow-up in `tasks/<KEY>`")
            .replace("- Status: `ready`", "- Status: `ready` (all questions answered)")
        )
        text = re.sub(r"^- Design checkpoint: .*$", "- Design checkpoint: `answered` (asked because of the new `<run-id>` rule)", text, flags=re.M)
        text = re.sub(r"^- Questions asked to the user: .*$", "- Questions asked to the user: use `<owner>__<repository>`?", text, flags=re.M)
        self.assertEqual(self.errors(text), [])
        text = re.sub(r"^- Classification: .*$", "- Classification: `new implementation` or `existing-behavior change`", text, flags=re.M)
        self.assertIn("the classification must be one of new implementation, existing-behavior change", self.errors(text))

    def test_decided_checkpoint_needs_decisions_and_questions(self):
        template = (TEMPLATES / "implementation-plan.md").read_text(encoding="utf-8")
        question = re.search(r"^- Questions asked to the user: .*$", template, flags=re.M).group(0)
        text = implementation_plan(checkpoint="decided")
        self.assertIn("a decided design checkpoint must record the design decisions", self.errors(text))
        decided = re.sub(r"^- Recorded answers / design decisions: .*$", "- Recorded answers / design decisions: keep the file format.", text, flags=re.M)
        self.assertEqual(self.errors(decided), [])
        unasked = re.sub(r"^- Questions asked to the user: .*$", lambda _: question, decided, flags=re.M)
        self.assertIn("an implementation plan must record the questions asked to the user", self.errors(unasked))

    def test_design_checkpoint_rules(self):
        self.assertIn(
            "an implementation plan cannot be ready before its understanding checkpoint is answered",
            self.errors(implementation_plan(checkpoint="pending")),
        )
        self.assertEqual(self.errors(implementation_plan(checkpoint="pending", status="partial")), [])
        self.assertEqual(
            ["an implementation plan requires the task-start understanding checkpoint"],
            self.errors(implementation_plan(checkpoint="not required")),
        )
        self.assertIn(
            "the design checkpoint must be one of pending, answered, decided",
            self.errors(implementation_plan(checkpoint="done")),
        )
        template = (TEMPLATES / "implementation-plan.md").read_text(encoding="utf-8")
        unfilled = re.search(r"^- Questions asked to the user: .*$", template, flags=re.M).group(0)
        text = re.sub(r"^- Questions asked to the user: .*$", lambda _: unfilled, implementation_plan(), flags=re.M)
        self.assertIn("an implementation plan must record the questions asked to the user", self.errors(text))
        text = re.sub(r"^- Questions asked to the user: .*$", "- Questions asked to the user:", implementation_plan(), flags=re.M)
        self.assertIn("an implementation plan must record the questions asked to the user", self.errors(text))

    def test_design_questions_may_be_an_indented_list(self):
        for heading in ("- Questions asked to the user:", "- Questions asked to the user (2026-09-28):"):
            with self.subTest(heading=heading):
                listed = f"{heading}\n  1. Which layout?\n\n  2. Which owner?"
                text = re.sub(r"^- Questions asked to the user: .*$", lambda _: listed, implementation_plan(), flags=re.M)
                self.assertEqual(self.errors(text), [])
        unlisted = "- Questions asked to the user:\nThe layout was discussed.\n  1. Which layout?"
        text = re.sub(r"^- Questions asked to the user: .*$", lambda _: unlisted, implementation_plan(), flags=re.M)
        self.assertIn("an implementation plan must record the questions asked to the user", self.errors(text))

    def test_full_commit_shas_are_rejected(self):
        text = implementation_plan().replace("## Objective\n", "## Objective\nBased on " + "a" * 40 + ".\n")
        self.assertEqual(
            self.errors(text),
            ["the plan contains a full commit SHA; volatile identities belong in the run record"],
        )
        text = implementation_plan().replace("## Objective\n", "## Objective\nFingerprint sha256:" + "a" * 64 + ".\n")
        self.assertEqual(self.errors(text), [])

    def test_review_type(self):
        result = validate_plan.validate(self.write(review_plan("audit"), "review-plan.md"))
        self.assertIn("the review type must be one of review, re-review", result["errors"])

    def test_delivery_plan_rules(self):
        self.write(implementation_plan())
        row = "| {} | {} | yeet | controller | done | PR 12 | 2026-09-29T20:00:00Z |"

        def delivery_errors(text: str) -> list[str]:
            result = validate_plan.validate(self.write(text, "delivery-plan.md"))
            self.assertEqual(result["kind"], "delivery")
            return result["errors"]

        closed = (row.format(1, "intake"), row.format(2, "`close`"))
        self.assertEqual(delivery_errors(delivery_plan()), [])
        self.assertEqual(delivery_errors(delivery_plan("SUCCESS", "3", "4", closed)), [])
        self.assertEqual(delivery_errors(delivery_plan(rows=(row.format(1, "checks"), row.format(2, "`evidence`")))), [])
        self.assertEqual(delivery_errors(delivery_plan(rows=(row.format(1, "implement"), row.format(2, "`regression`")))), [])
        self.assertEqual(delivery_errors(delivery_plan(rows=(row.format(1, "test-plan"), row.format(2, "`test-author`")))), [])
        for text, error in (
            (delivery_plan("DONE"), "the session status must be one of RUNNING, SUCCESS, FAILED, NEEDS_HUMAN_DECISION, CANCELLED"),
            (delivery_plan(used="6", iterations="6"), "6 correction cycles exceed the bound of 5"),
            (delivery_plan(iterations="2"), "a review iteration starts only after publication or a correction cycle"),
            (delivery_plan(used="one"), "Correction cycles used and Review iterations started must be non-negative integers"),
            (delivery_plan().replace("bound: `5`", "bound: `0`"), "the correction cycle bound must be a positive integer"),
            (
                delivery_plan().replace("level: `ready`", "level: `merged`"),
                "the publication level must be one of ready, draft, none",
            ),
            (delivery_plan(rows=(row.format(2, "intake"),)), "ledger row 1 must be numbered 1 and hold 7 cells"),
            (delivery_plan(rows=(row.format(1, "deploy"),)), "ledger row 1 names an unknown stage 'deploy'"),
            (
                delivery_plan("FAILED", rows=(row.format(1, "intake"),)),
                "a terminal session status needs a final close row in the ledger",
            ),
            (delivery_plan("CANCELLED"), "a terminal session status needs a final close row in the ledger"),
            (delivery_plan("FAILED", rows=("| 1 |",)), "a terminal session status needs a final close row in the ledger"),
        ):
            with self.subTest(error=error):
                self.assertIn(error, delivery_errors(text))
        (self.root / "plans" / RUN_ID / "implementation-plan.md").unlink()
        self.assertEqual(
            delivery_errors(delivery_plan()),
            ["a delivery plan needs the implementation plan of its run in the same directory"],
        )

    def test_first_advisory_review_after_an_agent_context_pre_push_review(self):
        self.write(implementation_plan())
        bound_error = "a review iteration starts only after publication or a correction cycle"
        url = "https://github.com/wbl-org/agent-context/pull/12"

        def ledger(*cells: tuple[str, str]) -> tuple[str, ...]:
            return tuple(
                f"| {number} | {stage} | owner | controller | {outcome} | head abc123456789 | 2026-12-22T15:00:00Z |"
                for number, (stage, outcome) in enumerate(cells, 1)
            )

        def errors(rows: tuple[str, ...], used: str = "1", iterations: str = "3", repository: str = "wbl-org/agent-context", pull_request: str = f"`{url}`") -> list[str]:
            text = delivery_plan(used=used, iterations=iterations, rows=rows).replace("`owner/repo`", f"`{repository}`")
            text = re.sub(r"^- Pull request: .*$", f"- Pull request: {pull_request}", text, flags=re.M)
            return validate_plan.validate(self.write(text, "delivery-plan.md"))["errors"]

        rejected, approved, opened = ("review", "REQUEST_CHANGES"), ("review", "APPROVE"), ("publish", f"opened {url}")
        issue_545 = ledger(rejected, ("correct", "cycle 1"), approved, opened, ("review-plan", "advisory plan published"))
        self.assertEqual(errors(issue_545), [])
        self.assertEqual(errors(issue_545, pull_request="`#12`"), [])
        self.assertEqual(errors(ledger(approved, opened), used="0", iterations="2"), [])
        self.assertEqual(errors(ledger(("`review`", "APPROVE"), ("`publish`", f"opened {url}")), used="0", iterations="2"), [])
        self.assertEqual(errors(ledger(approved, opened, opened), used="0", iterations="2"), [])
        merged_receipt = ("publish", "branch pushed, pull request 12 opened and merged at 2026-13-45T99:00Z")
        self.assertEqual(errors(ledger(approved, merged_receipt, opened), used="0", iterations="2"), [])
        for name, rows, options in (
            ("one iteration beyond the allowance", issue_545, {"iterations": "4"}),
            ("no review before the opening", ledger(opened, approved), {"used": "0", "iterations": "2"}),
            ("a later review did not approve", ledger(approved, rejected, opened), {"used": "0", "iterations": "2"}),
            ("a later review was interrupted", ledger(approved, ("review", "interrupted"), opened), {"used": "0", "iterations": "2"}),
            ("a later review was uncertain", ledger(approved, ("review", "uncertain"), opened), {"used": "0", "iterations": "2"}),
            ("only a historical receipt", ledger(approved, merged_receipt), {"used": "0", "iterations": "2"}),
            ("an approval with a trailing note", ledger(("review", "APPROVE at abc123456789"), opened), {"used": "0", "iterations": "2"}),
            ("a pending publication", ledger(approved, ("publish", "pending approval")), {"used": "0", "iterations": "2"}),
            ("an opening in prose", ledger(approved, ("publish", "draft PR 12 opened")), {"used": "0", "iterations": "2"}),
            ("an opening with a trailing note", ledger(approved, ("publish", f"opened {url} draft")), {"used": "0", "iterations": "2"}),
            ("an opening of another pull request", ledger(approved, ("publish", f"opened {url[:-2]}13")), {"used": "0", "iterations": "2"}),
            ("an earlier opening of another pull request", ledger(approved, ("publish", f"opened {url[:-2]}13"), opened), {"used": "0", "iterations": "2"}),
            ("an opening in another repository", ledger(approved, ("publish", "opened https://github.com/owner/repo/pull/12")), {"used": "0", "iterations": "2"}),
            ("a malformed ledger row", ledger(approved, opened) + ("| 3 | review |",), {"used": "0", "iterations": "2"}),
            ("another repository", ledger(approved, opened), {"used": "0", "iterations": "2", "repository": "owner/repo"}),
            ("a contradictory pull request", ledger(approved, opened), {"used": "0", "iterations": "2", "pull_request": "`#12` and `#13`"}),
            ("a trailing note on the pull request", ledger(approved, opened), {"used": "0", "iterations": "2", "pull_request": "`#12` merged"}),
            ("another pull request", ledger(approved, opened), {"used": "0", "iterations": "2", "pull_request": "`#13`"}),
            ("no pull request", ledger(approved, opened), {"used": "0", "iterations": "2", "pull_request": "`none`"}),
            ("two pull request lines", ledger(approved, opened), {"used": "0", "iterations": "2", "pull_request": "`#13`\n- Pull request: `#12`"}),
            ("two repository lines", ledger(approved, opened), {"used": "0", "iterations": "2", "repository": "owner/repo`\n- Repository: `wbl-org/agent-context"}),
            ("an opened receipt before the opening", ledger(approved, ("publish", "opened draft PR 12"), opened), {"used": "0", "iterations": "2"}),
        ):
            with self.subTest(name):
                self.assertIn(bound_error, errors(rows, **options))

    def test_plan_location(self):
        path = self.root / "implementation-plan.md"
        path.write_text(implementation_plan(), encoding="utf-8")
        self.assertIn("the plan must sit in plans/<run-id>/", validate_plan.validate(path)["errors"])
        with self.assertRaises(validate_plan.PlanError):
            validate_plan.validate(self.write("x", "notes.md"))


class CompletenessTests(PlanTestCase):
    def kind_errors(self, text: str, name: str) -> list[str]:
        return validate_plan.validate(self.write(text, name))["errors"]

    def test_filled_plans_are_valid(self):
        self.assertEqual(self.errors(filled(dated(implementation_plan()))), [])
        self.assertEqual(self.kind_errors(filled(dated(review_plan())), "review-plan.md"), [])
        self.assertEqual(self.kind_errors(filled(dated(delivery_plan())), "delivery-plan.md"), [])

    def test_unfilled_plans_report_each_fill_in_section_once(self):
        self.write(filled(dated(implementation_plan())))
        for name, text, headings in (
            (
                "delivery-plan.md",
                delivery_plan(),
                ["Intake", "Authorizations", "Definition of done", "Session state"],
            ),
            (
                "review-plan.md",
                review_plan(),
                [
                    "Review objective", "Stable context", "Assumptions and open questions", "Review scope", "Review inventory",
                    "Planned review sequence", "Acceptance coverage", "Evidence strategy", "Review risks and safeguards",
                    "Dependencies and blockers", "Completion conditions",
                ],
            ),
            (
                "implementation-plan.md",
                implementation_plan(),
                [
                    "Objective", "Stable context", "Assumptions and open questions", "Design classification and checkpoint", "Scope",
                    "Affected areas", "Implementation sequence", "Acceptance coverage", "Validation strategy", "Risks and safeguards",
                    "Dependencies and blockers", "Completion conditions",
                ],
            ),
        ):
            with self.subTest(name=name):
                errors = self.kind_errors(dated(text), name)
                self.assertEqual(failing_sections(errors), headings)
                self.assertEqual(sum(error.startswith("the title still holds the template text <") for error in errors), 1)

    def test_each_unfilled_part_is_reported(self):
        plan = filled(dated(implementation_plan()))
        objective = "<Expected user-visible or system behavior and why the change is needed.>"
        options = "`covered`, `partial`, or `blocked`"
        for old, new, error in (
            ("## Objective\nFilled in\n", f"## Objective\nFilled in, except {objective}\n", f"## Objective still holds the template text {objective}"),
            ("## Objective\nFilled in\n", "## Objective\n\n", "## Objective holds no content of its own"),
            (
                "- `python scripts/dev_run.py validate runs/<run-id>.json`\n- `Filled in`\n",
                "",
                "## Validation strategy holds no content of its own",
            ),
            ("| `covered` |", f"| {options} |", f"## Acceptance coverage still holds the template text {options}"),
            ("# Implementation plan: Filled in\n", "# Implementation plan: <concise target title>\n", "the title still holds the template text <concise target title>"),
            ("# Implementation plan: Filled in\n", "", "the plan has no # title"),
        ):
            with self.subTest(error=error):
                self.assertEqual(self.errors(plan.replace(old, new)), [error])

    def test_a_filled_plan_written_with_a_byte_order_mark_is_valid(self):
        plan = filled(dated(implementation_plan()))
        self.assertEqual(self.errors(plan), [])
        path = self.write(plan)
        path.write_text(plan, encoding="utf-8-sig")
        self.assertEqual(path.read_bytes()[:3], b"\xef\xbb\xbf")
        self.assertEqual(validate_plan.validate(path)["errors"], [])

    def test_a_plan_created_before_the_cutoff_keeps_the_earlier_checks(self):
        before = "2026-11-01T23:59:59Z"
        self.assertEqual(self.errors(dated(implementation_plan(), before)), [])
        self.assertEqual(self.kind_errors(dated(review_plan(), before), "review-plan.md"), [])
        self.assertEqual(self.kind_errors(dated(delivery_plan(), before), "delivery-plan.md"), [])
        self.assertEqual(self.kind_errors(dated(review_plan(), "2026-11-02T00:59:59+01:00"), "review-plan.md"), [])
        self.assertIn("the title still holds the template text <concise target title>", self.errors(dated(implementation_plan(), "2026-11-02")))

    def test_command_line_rejects_an_unfilled_plan(self):
        completed = run_cli(str(self.write(dated(implementation_plan()))))
        self.assertEqual(completed.returncode, 1, completed.stdout)
        self.assertFalse(json.loads(completed.stdout)["valid"])
        completed = run_cli(str(self.write(filled(dated(implementation_plan())))))
        self.assertEqual(completed.returncode, 0, completed.stdout)


class AnchorTests(PlanTestCase):
    def setUp(self):
        super().setUp()
        self.source = self.root / "source"
        (self.source / "pkg").mkdir(parents=True)
        (self.source / "pkg" / "mod.py").write_text("".join(f"line {number}\n" for number in range(1, 10)) + "def target():\n", encoding="utf-8")

    def with_rows(self, *rows: str) -> str:
        table = "| Exact file | Current line(s) | Symbol / anchor | Stable evidence | Planned change |\n|---|---:|---|---|---|\n"
        return re.sub(
            r"## Affected areas\n.*?(?=\n## )",
            "## Affected areas\n" + table + "".join(row + "\n" for row in rows),
            implementation_plan(),
            flags=re.S,
        )

    def anchor_errors(self, *rows: str) -> list[str]:
        return self.errors(self.with_rows(*rows), check_anchors=True, source_root=self.source)

    def test_current_anchors_pass(self):
        self.assertEqual(
            self.anchor_errors(
                "| `pkg/mod.py` | 2-5, 10 | `target`, `line 3` | — | — |",
                "| `pkg/new.py` | `new file — no current lines` | `build` | — | — |",
            ),
            [],
        )

    def test_stale_anchors_fail(self):
        self.assertEqual(
            self.anchor_errors(
                "| `pkg/gone.py` | 1-2 | `x` | — | — |",
                "| `pkg/mod.py` | 8-12 | `renamed` | — | — |",
            ),
            [
                "affected file not found: pkg/gone.py",
                "line range 8-12 does not fit pkg/mod.py",
                "anchor `renamed` not found in pkg/mod.py",
            ],
        )

    def test_empty_short_and_pathless_affected_area_rows_fail(self):
        def current(*rows: str) -> list[str]:
            return self.errors(filled(dated(self.with_rows(*rows))))

        self.assertIn("## Affected areas has no data row", current())
        self.assertIn("affected-areas row 1 has 2 cells, expected at least 3", current("| `pkg/mod.py` | 2 |"))
        self.assertIn("affected-areas row 1 names no backticked file path", current("| pkg/mod.py | 2 | `target` | — | — |"))
        self.assertEqual(current("| `pkg/mod.py` | 2 | `target` | — | — |"), [])

    def test_anchors_are_checked_only_on_request(self):
        self.assertEqual(self.errors(self.with_rows("| `pkg/gone.py` | 1-2 | `x` | — | — |")), [])


class CommandLineTests(PlanTestCase):
    def test_exit_codes(self):
        valid = self.write(implementation_plan())
        completed = run_cli(str(valid))
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertTrue(json.loads(completed.stdout)["valid"])
        invalid = self.write(implementation_plan(status="done"), run_id="20260929T000000Z-other")
        self.assertEqual(run_cli(str(invalid)).returncode, 1)
        self.assertEqual(run_cli(str(self.root / "plans" / "missing" / "implementation-plan.md")).returncode, 2)
        self.assertEqual(run_cli(str(self.write("x", "notes.md"))).returncode, 2)

    def test_relative_path_from_the_plan_directory(self):
        valid = self.write(implementation_plan())
        completed = run_cli("implementation-plan.md", cwd=valid.parent)
        self.assertEqual(completed.returncode, 0, completed.stdout)


if __name__ == "__main__":
    unittest.main()
