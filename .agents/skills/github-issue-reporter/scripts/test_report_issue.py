from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import report_issue as ri

AGENT_CONTEXT = str(Path(__file__).resolve().parents[4])
REPOSITORY = "wbl-org/agent-context"
KEY = "scripts/dev_run.py publish: KeyError 'evidence'"


class FakeGh:
    def __init__(self, issues: list[dict] | None = None, recent: list[dict] | None = None) -> None:
        self.issues = issues or []
        self.recent = self.issues if recent is None else recent
        self.calls: list[list[str]] = []
        self.bodies: list[str] = []

    def __call__(self, arguments: list[str]) -> str:
        self.calls.append(arguments)
        if arguments[:2] == ["issue", "list"]:
            return json.dumps(self.issues if "--search" in arguments else self.recent)
        if arguments[:3] == ["api", "--method", "POST"]:
            body_file = next(value for value in arguments if value.startswith("body=@"))[len("body=@"):]
            self.bodies.append(Path(body_file).read_text(encoding="utf-8"))
            return "https://github.com/wbl-org/agent-context/issues/42\n"
        return ""

    def commands(self) -> list[tuple[str, str]]:
        return [(call[0], call[1]) for call in self.calls]


class ReportIssueTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.body = Path(self.folder.name) / "body.md"
        self.body.write_text("## Problem\n\n`dev_run.py publish` fails.\n", encoding="utf-8")

    def run_main(self, fake: FakeGh, *extra: str, command: str = "report", agent_context: str | None = AGENT_CONTEXT) -> tuple[int, dict]:
        arguments = [command]
        if command == "report":
            arguments += [
                "--repository", REPOSITORY, "--type", "Bug", "--area", "scripts", "--priority", "medium",
                "--title", "dev_run.py publish fails on a missing evidence key", "--body-file", str(self.body),
                "--key", KEY,
            ]
            if agent_context is not None:
                arguments += ["--agent-context", agent_context]
        arguments += list(extra)
        output = io.StringIO()
        with mock.patch.object(ri, "run_gh", fake), contextlib.redirect_stdout(output):
            code = ri.main(arguments)
        return code, json.loads(output.getvalue())

    def test_uses_the_cloud_runner_checkout_when_no_explicit_checkout_is_supplied(self) -> None:
        with mock.patch.dict(ri.os.environ, {"AGENT_CONTEXT_REPOSITORY": "", "AGENT_CONTEXT_PATH": AGENT_CONTEXT}):
            code, result = self.run_main(FakeGh(), "--dry-run", agent_context=None)
        self.assertEqual((code, result["status"]), (0, "dry-run"))

    def test_existing_checkout_configuration_takes_priority_over_the_runner_path(self) -> None:
        with mock.patch.dict(ri.os.environ, {"AGENT_CONTEXT_REPOSITORY": AGENT_CONTEXT, "AGENT_CONTEXT_PATH": self.folder.name}):
            code, result = self.run_main(FakeGh(), "--dry-run", agent_context=None)
        self.assertEqual((code, result["status"]), (0, "dry-run"))

    def test_explicit_checkout_takes_priority_over_the_configured_checkout(self) -> None:
        with mock.patch.dict(ri.os.environ, {"AGENT_CONTEXT_REPOSITORY": self.folder.name, "AGENT_CONTEXT_PATH": self.folder.name}):
            code, result = self.run_main(FakeGh(), "--dry-run")
        self.assertEqual((code, result["status"]), (0, "dry-run"))

    def test_new_problem_creates_one_typed_labelled_issue(self) -> None:
        fake = FakeGh()
        code, result = self.run_main(fake, "--run-id", "20261109T000000Z-x")
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "created")
        self.assertEqual(result["number"], 42)
        create = next(call for call in fake.calls if call[:2] == ["api", "--method"])
        self.assertEqual(create[3], f"repos/{REPOSITORY}/issues")
        self.assertIn("type=Bug", create)
        self.assertEqual(
            [value[len("labels[]="):] for value in create if value.startswith("labels[]=")],
            ["area:scripts", "priority:medium", "source:agent", "status:needs-triage"],
        )
        fingerprint = ri.fingerprint(REPOSITORY, KEY)
        self.assertIn(f"Fingerprint: `{fingerprint}`", fake.bodies[0])
        self.assertIn("Run: `20261109T000000Z-x`", fake.bodies[0])
        self.assertEqual(fake.commands().count(("label", "create")), 4)

    def test_user_input_flag_adds_the_user_input_label(self) -> None:
        fake = FakeGh()
        code, result = self.run_main(fake, "--user-input")
        self.assertEqual((code, result["status"]), (0, "created"))
        create = next(call for call in fake.calls if call[:2] == ["api", "--method"])
        labels = [value[len("labels[]="):] for value in create if value.startswith("labels[]=")]
        self.assertEqual(labels[-1], "user-input")
        self.assertEqual(fake.commands().count(("label", "create")), 5)

    def test_open_duplicate_files_nothing(self) -> None:
        fingerprint = ri.fingerprint(REPOSITORY, KEY)
        fake = FakeGh([{"number": 7, "state": "OPEN", "url": "u7", "title": "t", "body": f"x {fingerprint}"}])
        code, result = self.run_main(fake)
        self.assertEqual((code, result["status"], result["number"]), (0, "duplicate", 7))
        self.assertNotIn(("api", "--method"), fake.commands())
        self.assertNotIn(("label", "create"), fake.commands())

    def test_search_hit_without_the_fingerprint_is_not_a_duplicate(self) -> None:
        fake = FakeGh([{"number": 7, "state": "OPEN", "url": "u7", "title": "t", "body": "unrelated"}])
        code, result = self.run_main(fake)
        self.assertEqual((code, result["status"]), (0, "created"))

    def test_closed_match_files_a_regression(self) -> None:
        fingerprint = ri.fingerprint(REPOSITORY, KEY)
        fake = FakeGh([
            {"number": 3, "state": "CLOSED", "url": "u3", "title": "t", "body": fingerprint},
            {"number": 9, "state": "CLOSED", "url": "u9", "title": "t", "body": fingerprint},
        ])
        code, result = self.run_main(fake)
        self.assertEqual((code, result["status"], result["regressionOf"]), (0, "created", 9))
        self.assertIn("Possible regression of #9 (closed).", fake.bodies[0])

    def test_secret_in_body_is_refused_before_any_call(self) -> None:
        token = "ghp_" + hashlib.sha256(b"report-issue-test").hexdigest()[:36]
        self.body.write_text(f"token={token}\n", encoding="utf-8")
        fake = FakeGh()
        code, result = self.run_main(fake)
        self.assertEqual((code, result["status"]), (3, "refused"))
        self.assertNotIn(token, result["error"])
        self.assertEqual(fake.calls, [])

    def test_missing_scanner_fails_before_any_call(self) -> None:
        fake = FakeGh()
        code, result = self.run_main(fake, "--agent-context", self.folder.name)
        self.assertEqual((code, result["status"]), (1, "failed"))
        self.assertEqual(fake.calls, [])

    def test_scanner_loads_from_the_skill_directory_without_pythonpath(self) -> None:
        skill = Path(__file__).resolve().parents[1]
        environment = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
        completed = subprocess.run(
            [
                sys.executable, "-B", "-c",
                "import sys\n"
                "from unittest import mock\n"
                "sys.path.insert(0, 'scripts')\n"
                "import report_issue\n"
                "with mock.patch.object(report_issue, 'run_gh', return_value='[]'):\n"
                "    sys.exit(report_issue.main())\n",
                "report", "--repository", REPOSITORY,
                "--type", "Bug", "--area", "scripts", "--priority", "medium",
                "--title", "dev_run.py publish fails on a missing evidence key", "--body-file", str(self.body),
                "--key", KEY, "--agent-context", AGENT_CONTEXT, "--dry-run",
            ],
            cwd=skill, env=environment, capture_output=True, text=True, encoding="utf-8", timeout=120, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["status"], "dry-run")

    def test_scanner_loads_its_sibling_helpers_without_a_configured_path(self) -> None:
        scripts = str(Path(AGENT_CONTEXT) / "scripts")
        path = [entry for entry in sys.path if Path(entry or ".").resolve() != Path(scripts).resolve()]
        modules = {name: module for name, module in sys.modules.items() if name != "script_helpers"}
        with mock.patch.object(sys, "path", list(path)), mock.patch.dict(sys.modules, modules, clear=True):
            scanner = ri.load_scanner(Path(AGENT_CONTEXT))
            self.assertEqual(sys.path, path)
            self.assertNotIn("script_helpers", sys.modules)
        self.assertEqual(Path(scanner.run_bounded.__code__.co_filename).resolve(), Path(scripts).resolve() / "script_helpers.py")
        self.assertEqual(scanner.scan_lines("issue", [(1, "A harmless report.")]), [])

    def test_scanner_failure_restores_the_path_and_drops_its_siblings(self) -> None:
        scripts = Path(self.folder.name) / "scripts"
        scripts.mkdir()
        (scripts / "report_issue_test_sibling.py").write_text("VALUE = 1\n", encoding="utf-8")
        (scripts / "scan_sensitive_content.py").write_text(
            "import report_issue_test_sibling\nraise RuntimeError('broken scanner')\n", encoding="utf-8",
        )
        path = list(sys.path)
        with mock.patch.object(sys, "path", list(path)), mock.patch.dict(sys.modules):
            with self.assertRaisesRegex(RuntimeError, "broken scanner"):
                ri.load_scanner(Path(self.folder.name))
            self.assertEqual(sys.path, path)
            self.assertNotIn("report_issue_test_sibling", sys.modules)

    def test_unknown_repository_is_refused(self) -> None:
        fake = FakeGh()
        code, result = self.run_main(fake, "--repository", "example-org/example-app")
        self.assertEqual((code, result["status"]), (3, "refused"))
        self.assertEqual(fake.calls, [])

    def test_old_repository_name_is_normalized(self) -> None:
        self.assertEqual(ri.normalize_repository("WBLD4A/agent-context"), REPOSITORY)
        self.assertEqual(ri.normalize_repository("WBLD4A/agent-context-logs"), "wbl-org/agent-context-logs")
        self.assertEqual(ri.normalize_repository("wbld4a/Agent-Context-UI"), "wbl-org/agent-context-ui")
        self.assertEqual(ri.fingerprint("wbl-org/agent-context", "A  b"), ri.fingerprint(REPOSITORY, "a b"))

    def test_invalid_values_exit_2(self) -> None:
        for extra in (("--type", "Epic"), ("--area", "misc"), ("--priority", "urgent"), ("--title", "short")):
            with self.subTest(extra=extra):
                code, result = self.run_main(FakeGh(), *extra)
                self.assertEqual((code, result["status"]), (2, "invalid"))

    def test_dry_run_creates_nothing(self) -> None:
        fake = FakeGh()
        code, result = self.run_main(fake, "--dry-run")
        self.assertEqual((code, result["status"]), (0, "dry-run"))
        self.assertEqual(fake.commands(), [("issue", "list"), ("issue", "list")])

    def test_recent_issue_missing_from_the_search_index_is_a_duplicate(self) -> None:
        fingerprint = ri.fingerprint(REPOSITORY, KEY)
        fake = FakeGh([], recent=[{"number": 11, "state": "OPEN", "url": "u11", "title": "t", "body": fingerprint}])
        code, result = self.run_main(fake)
        self.assertEqual((code, result["status"], result["number"]), (0, "duplicate", 11))
        recent = [call for call in fake.calls if call[:2] == ["issue", "list"] and "--search" not in call]
        self.assertEqual(recent[0][recent[0].index("--limit") + 1], str(ri.RECENT_ISSUES))

    def test_run_id_is_validated_and_scanned(self) -> None:
        for value in ("", "-x", "a b", "x/../y", "a\nb", "x" * 129):
            with self.subTest(value=value):
                fake = FakeGh()
                code, result = self.run_main(fake, f"--run-id={value}")
                self.assertEqual((code, result["status"]), (2, "invalid"))
                self.assertEqual(fake.calls, [])
        token = "ghp_" + hashlib.sha256(b"report-issue-run-id").hexdigest()[:36]
        fake = FakeGh()
        code, result = self.run_main(fake, "--run-id", token)
        self.assertEqual((code, result["status"]), (3, "refused"))
        self.assertEqual(fake.calls, [])

    def test_ensure_labels_uses_force_and_never_deletes(self) -> None:
        fake = FakeGh()
        output = io.StringIO()
        with mock.patch.object(ri, "run_gh", fake), contextlib.redirect_stdout(output):
            code = ri.main(["ensure-labels", "--repository", "wbl-org/agent-context-ui"])
        self.assertEqual(code, 0)
        self.assertEqual(len(fake.calls), len(ri.catalog()))
        self.assertTrue(all(call[:2] == ["label", "create"] and "--force" in call for call in fake.calls))

    def test_gh_failure_exits_1(self) -> None:
        def failing(arguments: list[str]) -> str:
            raise ri.ReportError("failed", "gh issue list failed: HTTP 401", 1)

        code, result = self.run_main(failing)
        self.assertEqual((code, result["status"]), (1, "failed"))


if __name__ == "__main__":
    unittest.main()
