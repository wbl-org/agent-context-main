from pathlib import Path
import re
import unittest

import yaml


WORKFLOW_PATH = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "check-agent-context.yml"


class CheckAgentContextWorkflowTests(unittest.TestCase):
    def test_ci_job_checks_the_repository_without_an_evidence_secret(self):
        source = WORKFLOW_PATH.read_text(encoding="utf-8")
        workflow = yaml.safe_load(source)
        checks = workflow["jobs"]["checks"]
        steps = {step["name"]: step for step in checks["steps"]}

        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(checks["runs-on"], ["self-hosted", "Linux", "ci"])
        self.assertNotIn("permissions", checks)
        self.assertIn("Run the repository checks", steps)
        self.assertNotIn("Mirror the evidence repository", steps)
        self.assertNotRegex(source, r"\bsecrets\s*(?:\.|\[)")

    def test_both_ci_jobs_admit_drafts_only_when_run_ci_is_added(self):
        cases = (
            ("pull_request", "opened", "", True, "contributor", True, True, False),
            ("pull_request", "reopened", "", False, "contributor", True, True, True),
            ("pull_request", "ready_for_review", "", False, "contributor", True, True, True),
            ("pull_request", "opened", "", False, "dependabot[bot]", True, True, False),
            ("pull_request", "labeled", "run-ci", True, "contributor", True, True, True),
            ("pull_request", "labeled", "run-ci", True, "dependabot[bot]", True, True, True),
            ("pull_request", "labeled", "run-ci", False, "dependabot[bot]", True, True, True),
            ("pull_request", "labeled", "unrelated", True, "contributor", True, True, False),
            ("pull_request", "labeled", "unrelated", False, "contributor", True, True, False),
            ("pull_request", "labeled", "run-ci", True, "contributor", False, True, False),
            ("pull_request", "labeled", "run-ci", True, "contributor", True, False, False),
            ("push", "", "", False, "", False, True, True),
            ("workflow_dispatch", "", "", False, "", False, True, True),
        )
        for filename, job_name in (
            ("check-agent-context.yml", "checks"),
            ("test-agent-context.yml", "tests"),
        ):
            workflow = yaml.safe_load(WORKFLOW_PATH.with_name(filename).read_text(encoding="utf-8"))
            condition = " ".join(workflow["jobs"][job_name]["if"].split())
            for case in cases:
                event, action, label, draft, author, same_repo, source_repo, expected = case
                with self.subTest(workflow=filename, case=case):
                    atoms = {
                        "github.repository == 'wbl-org/agent-context'": source_repo,
                        "github.event_name != 'pull_request'": event != "pull_request",
                        "github.event.pull_request.head.repo.full_name == github.repository": same_repo,
                        "github.event.pull_request.draft == false": not draft,
                        "github.event.pull_request.user.login != 'dependabot[bot]'": author != "dependabot[bot]",
                        "github.event.action == 'labeled'": action == "labeled",
                        "github.event.action != 'labeled'": action != "labeled",
                        "github.event.label.name == 'run-ci'": label == "run-ci",
                    }
                    expression = condition
                    for atom, value in atoms.items():
                        expression = expression.replace(atom, str(value))
                    expression = expression.replace("&&", " and ").replace("||", " or ")
                    self.assertIsNotNone(re.fullmatch(r"(?:True|False|and|or|[()\s])+", expression))
                    self.assertEqual(eval(expression, {"__builtins__": {}}, {}), expected)


if __name__ == "__main__":
    unittest.main()
