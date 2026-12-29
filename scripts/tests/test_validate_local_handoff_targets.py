from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

from scripts.tests.support import git
from scripts.tests.test_validate_local_handoff import (
    PLAN,
    RUN,
    RUN_ID,
    TARGET,
    LocalHandoffTestCase,
    plan_text,
    record,
    run,
)
import dev_run
import validate_local_handoff


class LocalHandoffTargetTests(LocalHandoffTestCase):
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
