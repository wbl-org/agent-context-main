from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import check_task_creation_plan

RUN_ID = "20260930T020000Z-jira-export-task"
PLAN = f"""# Jira task-creation plan: Export the weekly report

## Plan identity
- Run ID: `{RUN_ID}`
- Jira project: `OPS`
- Issue type: `Task`
- Status: `ready`
- Approval: `approved`

## Proposed task
- Summary: `Export the weekly report as CSV`
- Description: `Add a CSV export to the weekly report page.`
- Acceptance criteria:
  - `The export holds one row per report line.`
- Priority: `not specified`
- Labels/components: `not specified`
- Parent/links: `none`

## Assignment
- Strategy: `automatic`
- Manual assignee: `not permitted`

## Source context
- User request: `Export request from the operations team`
- Repository/PR/issue context: `none`
- Jira metadata/examples used: `OPS issue types read`

## Handoff
- Creation owner: `jira-task-creator`
- Creation approval: `approved`
- Jira issue write: `not performed`
- Open questions/blockers: `none`
"""


class CheckTaskCreationPlanTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.directory = Path(self.scratch.name) / "branches" / "main" / "plans" / RUN_ID
        self.directory.mkdir(parents=True)
        (self.directory / "implementation-plan.md").write_text("# plan\n", encoding="utf-8")
        self.path = self.directory / "task-creation-plan.md"

    def check(self, text: str, for_creation: bool = False) -> dict:
        return check_task_creation_plan.check(self.path, text, for_creation)

    def test_a_ready_approved_plan_passes_both_gates(self):
        result = self.check(PLAN, for_creation=True)
        self.assertEqual(result["findings"], [])
        self.assertEqual((result["runId"], result["status"], result["approval"], result["creationReady"]), (RUN_ID, "ready", "approved", True))
        pending = PLAN.replace("Approval: `approved`", "Approval: `pending`").replace("Creation approval: `approved`", "Creation approval: `pending`")
        self.assertEqual(self.check(pending)["findings"], [])
        self.assertEqual(self.check(pending, for_creation=True)["findings"], [
            "the plan is not ready and approved for creation: Status ready and both approval fields approved are required",
        ])
        partial = pending.replace("Status: `ready`", "Status: `partial`").replace("blockers: `none`", "blockers: `the issue type is ambiguous`")
        result = self.check(partial)
        self.assertEqual((result["findings"], result["creationReady"]), ([], False))

    def test_each_contract_rule_is_reported(self):
        cases = (
            ("Status: `ready`", "Status: `done`", "the status must be draft, ready, partial, or blocked"),
            ("Approval: `approved`\n\n## Proposed", "Approval: `yes`\n\n## Proposed", "Approval must be pending or approved"),
            ("Creation approval: `approved`", "Creation approval: `pending`", "Approval and Creation approval disagree"),
            ("Jira project: `OPS`", "Jira project: `<project-key>`", "the Jira project must be a project key such as ABC"),
            ("Issue type: `Task`", "Issue type: `<verified type>`", "the issue type is not filled"),
            ("Summary: `Export the weekly report as CSV`", "Summary: `<concise summary>`", "the summary is not filled"),
            ("  - `The export holds one row per report line.`", "  - `<observable criterion>`", "no acceptance criterion is filled"),
            ("Strategy: `automatic`", "Strategy: `manual`", "the assignment strategy must be automatic"),
            ("Manual assignee: `not permitted`", "Manual assignee: `Alex`", "the manual assignee must be not permitted"),
            ("Creation owner: `jira-task-creator`", "Creation owner: `jira-task-planner`", "the creation owner must be jira-task-creator"),
            ("Jira issue write: `not performed`", "Jira issue write: `performed`", "the Jira issue write must be not performed"),
            ("blockers: `none`", "blockers: `the parent is unknown`", "a ready plan must have no open question or blocker"),
            ("blockers: `none`", "blockers: `none`\n  - `the parent is unknown`", "a ready plan must have no open question or blocker"),
            ("- Status: `ready`", "- Status: `blocked`\n- Status: `ready`", "line 8 repeats 'Status'"),
            ("- Status: `ready`", "- Status: `ready`\n  - `pending review`", "'Status' must be a single value"),
            ("Issue type: `Task`", "Issue type: `Task`\n  - `Bug`", "'Issue type' must be a single value"),
            ("Summary: `Export the weekly report as CSV`", "Summary: `Export the weekly report as CSV`\nand as PDF", "'Summary' must be a single value"),
            ("## Handoff\n", "## Handoff\n- Creation owner: `jira-task-creator`\n\n## Handoff\n", "repeats section '## Handoff'"),
            ("blockers: `none`\n", "blockers: `none`\n\nThe parent is still unknown.\n", "a ready plan must have no open question or blocker"),
            ("blockers: `none`\n", "blockers: `none`\n  * `the parent is unknown`\n", "a ready plan must have no open question or blocker"),
            ("blockers: `none`\n", "blockers: `none`\n  1. `the parent is unknown`\n", "a ready plan must have no open question or blocker"),
            ("blockers: `none`\n", "blockers: `none`\n\n## Open questions\n- `the parent is unknown`\n", "is a section the artifact does not have"),
            ("- Jira issue write: `not performed`\n", "- Jira issue write: `not performed`\n- Status: `blocked`\n", "is not a field of '## Handoff'"),
            ("## Assignment\n", "## Assignment\nAssign it to the export owner.\n", "is outside a field of '## Assignment'"),
            ("## Assignment\n", "## Assignment\n### Notes\n", "is a heading the artifact does not have"),
            ("# Jira task-creation plan: Export the weekly report\n", "", "the title '# Jira task-creation plan: <summary>' is missing"),
            ("# Jira task-creation plan: Export the weekly report\n", "# Jira task-creation plan: Export the weekly report\nStatus: blocked\n", "line 2 is outside the artifact's sections"),
            ("Run ID: `" + RUN_ID + "`", "Run ID: `20260930T020000Z-other-task`", "the Run ID does not name the plan directory"),
            ("Run ID: `" + RUN_ID + "`", "Run ID: `../escape`", "the Run ID does not match the run-ID grammar"),
            ("- Priority: `not specified`\n", "", "Proposed task: 'Priority' is missing"),
            ("## Source context\n- User request: `Export request from the operations team`\n", "", "section '## Source context' is missing"),
            ("Repository/PR/issue context: `none`", "Repository/PR/issue context: `accountId 5b10ac8d82e05b22cc7d4ef5`", "looks like a Jira account ID"),
            ("Repository/PR/issue context: `none`", "Repository/PR/issue context: `" + "ghp" + "_" + "A1b2" * 10 + "`", "holds a credential (github-token)"),
        )
        for old, new, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(old, PLAN)
                findings = self.check(PLAN.replace(old, new))["findings"]
                self.assertTrue(any(expected in finding for finding in findings), findings)

    def test_contradictory_structure_is_refused(self):
        metadata = "- Jira metadata/examples used: `OPS issue types read`\n"
        cases = (
            ("- Status: `ready`", "* Status: `blocked`\n- Status: `ready`", "line 7 is not a field of '## Plan identity'"),
            ("- Status: `ready`", "1. Status: `blocked`\n- Status: `ready`", "line 7 is not a field of '## Plan identity'"),
            ("- Status: `ready`", "  - Status: `blocked`\n- Status: `ready`", "line 7 reads as a field but is not a field line of '## Plan identity'"),
            ("- Status: `ready`", "status: blocked\n- Status: `ready`", "line 7 reads as a field"),
            ("page.`\n", "page.`\n* Approval: `pending`\n", "line 13 is not a field of '## Proposed task'"),
            (metadata, metadata + " ## Handoff\n  - Creation approval: `pending`\n", "repeats section '## Handoff'"),
            (metadata, metadata + "   ## Handoff\n", "repeats section '## Handoff'"),
            (metadata, metadata + "    ## Handoff\n", "line 27 is a heading the artifact does not have"),
            (metadata, metadata + "Handoff\n-------\n- Creation approval: `pending`\n", "line 28 is a heading underline or rule"),
            ("- Priority: `not specified`\n", "---\n- Priority: `not specified`\n", "line 15 is a heading underline or rule"),
            ("page.`\n", "page.`\n  ```\n  - Status: `blocked`\n  ```\n", "line 13 is a code fence"),
            ("- Priority: `not specified`\n", "- Priority: `not specified`\n> Approval: `pending` until the owner confirms.\n", "line 16 reads as a field"),
            ("context: `none`\n", "context: `none`\n  - **Creation approval:** `pending`\n", "line 26 reads as a field"),
            ("context: `none`\n", "context: `none`\n  - _Status_: `blocked`\n", "line 26 reads as a field"),
            ("page.`\n", "page.`\n**Approval:** `pending`\n", "line 13 reads as a field"),
            ("page.`\n", "page.`\n  `Status`: `blocked`\n", "line 13 reads as a field"),
            ("page.`\n", "page.`\n  <b>Status</b>: `blocked`\n", "line 13 reads as a field"),
            ("page.`\n", "page.`\n  - [ ] Approval: `pending`\n", "line 13 reads as a field"),
            ("page.`\n", "page.`\n  > \\*\\*Status\\*\\*: `blocked`\n", "line 13 reads as a field"),
        )
        for old, new, expected in cases:
            with self.subTest(new=new):
                self.assertIn(old, PLAN)
                result = self.check(PLAN.replace(old, new), for_creation=True)
                self.assertTrue(any(expected in finding for finding in result["findings"]), result["findings"])
                self.assertFalse(result["creationReady"])

    def test_a_credential_is_never_repeated_in_the_output(self):
        token = "ghp" + "_" + "A1b2" * 10
        for old in ("Run ID: `" + RUN_ID + "`", "Status: `ready`", "Approval: `approved`\n\n## Proposed"):
            with self.subTest(field=old.split(":")[0]):
                result = self.check(PLAN.replace(old, old.split(":")[0] + ": `" + token + "`" + old[old.index("`", old.index("`") + 1) + 1:]))
                self.assertTrue(any("holds a credential" in finding for finding in result["findings"]), result["findings"])
                self.assertNotIn(token, json.dumps(result))
        for text in (
            PLAN.replace("## Handoff\n", f"## Handoff\n- {token}: x\n- {token}: x\n"),
            PLAN.replace("## Handoff\n", f"## Handoff\n{token}\n"),
            PLAN + f"\n## {token}\n\n## {token}\n",
            f"{token}\n" + PLAN,
        ):
            with self.subTest(text=text.split(token)[0][-20:]):
                result = self.check(text)
                self.assertTrue(any("holds a credential" in finding for finding in result["findings"]), result["findings"])
                self.assertNotIn(token, json.dumps(result))

    def test_the_plan_must_sit_beside_its_implementation_plan(self):
        (self.directory / "implementation-plan.md").unlink()
        self.assertIn("the run's implementation-plan.md is not beside the plan", self.check(PLAN)["findings"])
        self.path = self.directory / "task-plan.md"
        self.assertIn("the plan must be <target-directory>/plans/<run-id>/task-creation-plan.md", self.check(PLAN)["findings"])

    def test_command_line(self):
        def run(*arguments: str) -> tuple[int, dict]:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = check_task_creation_plan.main(list(arguments))
            return code, json.loads(output.getvalue())

        self.path.write_bytes(b"\xef\xbb\xbf" + PLAN.replace("\n", "\r\n").encode("utf-8"))
        self.assertEqual(run(str(self.path), "--for-creation")[0], 0)
        self.path.write_bytes(PLAN.replace("\n", "\r").encode("utf-8"))
        self.assertEqual(run(str(self.path), "--for-creation")[0], 0)
        self.path.write_text(PLAN.replace("Status: `ready`", "Status: `draft`"), encoding="utf-8")
        self.assertEqual(run(str(self.path))[0], 0)
        code, result = run(str(self.path), "--for-creation")
        self.assertEqual((code, result["creationReady"]), (1, False))
        code, result = run(str(self.directory / "missing.md"))
        self.assertEqual((code, "error" in result), (2, True))

    def test_the_command_line_scans_every_reading_of_the_file(self):
        def run(data: bytes) -> tuple[int, dict]:
            self.path.write_bytes(data)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = check_task_creation_plan.main([str(self.path), "--for-creation"])
            return code, json.loads(output.getvalue())

        token = "ghp" + "_" + "A1b2" * 10
        with_token = PLAN.replace("## Handoff\n", f"## Handoff\n- {token}: x\n")
        self.assertEqual(run(PLAN.encode("utf-16"))[0], 0)
        self.assertEqual(run(PLAN.replace("## Handoff\n", "## Handoff\n- caf\xe9: x\n").encode("cp1252"))[0], 2)
        for label, data in (
            ("utf-16", with_token.encode("utf-16")),
            ("utf-16-le without a mark", with_token.encode("utf-16-le")),
            ("NUL inside the value", with_token.replace(token, token[:6] + "\0" + token[6:]).encode("utf-8")),
        ):
            with self.subTest(label):
                code, result = run(data)
                self.assertEqual(code, 1)
                self.assertTrue(any("holds a credential" in finding for finding in result["findings"]), result["findings"])
                self.assertNotIn(token, json.dumps(result))


if __name__ == "__main__":
    unittest.main()
