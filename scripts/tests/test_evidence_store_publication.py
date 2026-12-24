from __future__ import annotations

import io
import json
import re
import subprocess
import tarfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.tests.test_evidence_store import (
    EvidenceStoreTestCase,
    ROOT,
    RUN,
    TARGET,
    dev_run,
    evidence,
    git,
)
from scripts.tests.test_validate_plan import filled


def delivery_plan(session: str = "RUNNING", created: str = "2026-10-23T12:00:00Z") -> str:
    text = dev_run.render_plan((ROOT / "templates/development/delivery-plan.md").read_text(encoding="utf-8"), RUN, "owner/repo", created)
    text = text.replace("`<Jira key, issue, branch, or explicit request>`", "main")
    for field, value in (("Status", "ready"), ("Publication level", "ready"), ("Session status", session)):
        text = re.sub(rf"^- {field}: .*$", f"- {field}: `{value}`", text, flags=re.M)
    return text


class EvidencePublicationTests(EvidenceStoreTestCase):
    def test_bytes_changed_after_validation_are_not_published(self):
        snapshot = self.first.sync(TARGET)
        path = TARGET + "/note.md"
        original = self.first.validate_candidates
        def mutate_after_validation(*args):
            hashes = original(*args)
            self.write(snapshot, path, "unvalidated\n")
            return hashes
        with patch.object(self.first, "validate_candidates", side_effect=mutate_after_validation):
            with self.assertRaisesRegex(evidence.EvidenceError, "changed after validation"):
                self.publish(self.first, snapshot, path, "validated\n")
        self.assertEqual("1", self.remote_git("rev-list", "--count", "main"))

    def test_archives_refuse_links_and_case_colliding_directories(self):
        for names in (("logs/link",), ("logs/Folder/a.md", "logs/folder/b.md")):
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w") as archive:
                for name in names:
                    member = tarfile.TarInfo(name)
                    if name == "logs/link":
                        member.type = tarfile.SYMTYPE
                        member.linkname = "../../outside"
                    archive.addfile(member, io.BytesIO())
            with self.subTest(names=names), self.assertRaises(evidence.EvidenceError):
                evidence.unpack(buffer.getvalue(), self.base / "extracted")

    def test_a_push_the_remote_refuses_is_reported_once_as_a_refusal(self):
        hook = self.remote / "hooks" / "update"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        snapshot = self.first.sync(TARGET)
        original = self.first.push
        pushed = []
        def counted_push(commit):
            pushed.append(commit)
            return original(commit)
        with patch.object(self.first, "push", side_effect=counted_push):
            with self.assertRaises(evidence.EvidenceError) as raised:
                self.publish(self.first, snapshot, TARGET + "/refused.md", "refused\n")
        message = str(raised.exception)
        self.assertEqual(1, len(pushed))
        self.assertIn("push was refused while the remote did not move ([remote rejected] (hook declined))", message)
        self.assertIn("local candidate preserved", message)
        self.assertNotIn("retry limit", message)
        self.assertNotIn(str(self.remote), message)
        self.assertEqual("1", self.remote_git("rev-list", "--count", "main"))

    def test_a_remote_that_moves_at_every_attempt_reaches_the_retry_limit(self):
        snapshot = self.first.sync(TARGET)
        original = self.first.push
        pushed = []
        def racing_push(commit):
            pushed.append(commit)
            self.publish(self.second, self.second.sync(TARGET), TARGET + f"/theirs-{len(pushed)}.md", "theirs\n")
            return original(commit)
        with patch.object(self.first, "push", side_effect=racing_push):
            with self.assertRaisesRegex(evidence.EvidenceError, "concurrent publication retry limit reached"):
                self.publish(self.first, snapshot, TARGET + "/ours.md", "ours\n")
        self.assertEqual(4, len(pushed))
        self.assertEqual("5", self.remote_git("rev-list", "--count", "main"))

    def test_push_ref_status_keeps_only_the_short_status_of_the_ref(self):
        cases = (
            (b"To remote\n!\tabc:refs/heads/main\t[remote rejected] (hook declined)\nDone\n", "[remote rejected] (hook declined)"),
            (b"!\tabc:refs/heads/main\t[rejected] (fetch first)\r\n", "[rejected] (fetch first)"),
            (b"!\tabc:refs/heads/main\t[remote rejected] (see https://user:secret@example.invalid/x)\n", None),
            (b"fatal: unable to access 'https://user:secret@example.invalid/'\n", None),
            (b"", None),
        )
        for output, expected in cases:
            with self.subTest(output=output):
                self.assertEqual(expected, evidence.push_ref_status(output))

    def test_a_failed_push_without_ref_status_and_a_fetch_failure_do_not_claim_publication_or_freshness(self):
        snapshot = self.first.sync(TARGET)
        with patch.object(self.first, "push", return_value=subprocess.CompletedProcess([], 1, b"", b"")) as push:
            with self.assertRaisesRegex(evidence.EvidenceError, r"push failed or was refused while the remote did not move \(no ref status reported\)"):
                self.publish(self.first, snapshot, TARGET + "/blocked.md", "blocked\n")
        self.assertEqual(1, push.call_count)
        self.first.remote = str(self.base / "missing.git")
        with self.assertRaisesRegex(evidence.EvidenceError, "fetch failed"):
            self.first.sync(TARGET)
        self.assertEqual("1", self.remote_git("rev-list", "--count", "main"))

    def test_immutable_legacy_run_cannot_be_replaced(self):
        path = TARGET + "/runs/old.json"
        snapshot = self.first.sync(TARGET)
        self.publish(self.first, snapshot, path, '{"legacy": 1}\n', run_id=None)
        fresh = self.second.sync(TARGET)
        with self.assertRaisesRegex(evidence.EvidenceError, "immutable"):
            self.publish(self.second, fresh, path, '{"legacy": 2}\n', run_id=None)

    def test_valid_new_run_is_published_and_cannot_be_replaced(self):
        plan_path = TARGET + "/plans/" + RUN + "/implementation-plan.md"
        self.publish(self.first, self.first.sync(TARGET), plan_path, self.plan())
        snapshot = self.first.sync(TARGET)
        record = json.loads((ROOT / "templates/development/run.json").read_text())
        record.update(runId=RUN, startedAt="2026-10-23T12:00:00Z", completedAt="2026-10-23T12:01:00Z",
                      workflow="agent-context-maintainer", mode="mutation", runtimeProfile="codex-local",
                      planPath=f"plans/{RUN}/implementation-plan.md", repositoryStatus="repository-complete",
                      target={"repository": "owner/repo", "branch": "main"}, result="completed",
                      sourceSnapshot={"instructionFingerprint": "sha256:" + "0" * 64, "processedHead": snapshot["head"]})
        path = TARGET + "/runs/" + RUN + ".json"
        self.publish(self.first, snapshot, path, json.dumps(record))
        record["result"] = "partial"
        with self.assertRaisesRegex(evidence.EvidenceError, "immutable"):
            self.publish(self.second, self.second.sync(TARGET), path, json.dumps(record))

    def test_a_new_run_record_without_its_pipeline_gates_is_refused(self):
        plan_path = TARGET + "/plans/" + RUN + "/implementation-plan.md"
        self.publish(self.first, self.first.sync(TARGET), plan_path, self.plan())
        snapshot = self.first.sync(TARGET)
        record = json.loads((ROOT / "templates/development/run.json").read_text())
        record.update(runId=RUN, startedAt="2026-10-23T12:00:00Z", completedAt="2026-10-23T12:01:00Z",
                      workflow="agent-context-maintainer", mode="mutation", runtimeProfile="codex-local",
                      planPath=f"plans/{RUN}/implementation-plan.md", repositoryStatus="repository-complete",
                      target={"repository": "owner/repo", "branch": "main"}, result="completed",
                      commitsCreated=["a" * 40], validation=["regression-finder: REGRESSION: NONE", "python -m unittest: OK"],
                      sourceSnapshot={"instructionFingerprint": "sha256:" + "0" * 64, "processedHead": snapshot["head"]})
        path = TARGET + "/runs/" + RUN + ".json"
        with self.assertRaisesRegex(evidence.EvidenceError, f"invalid run {path}: .*pipeline gate review has no evidence"):
            self.publish(self.first, snapshot, path, json.dumps(record))
        record["validation"].append("independent review: VERDICT: APPROVE")
        self.publish(self.first, snapshot, path, json.dumps(record))
        published = Path(self.second.sync(TARGET)["root"]) / path
        self.assertEqual(record, json.loads(published.read_text(encoding="utf-8")))

    def test_republishing_an_earlier_record_without_gates_is_not_refused(self):
        snapshot = self.first.sync(TARGET)
        record = json.loads((ROOT / "templates/development/run.json").read_text())
        record.update(runId=RUN, startedAt="2026-10-23T12:00:00Z", completedAt="2026-10-23T12:01:00Z",
                      workflow="agent-context-maintainer", mode="mutation", runtimeProfile="codex-local",
                      planPath=f"plans/{RUN}/implementation-plan.md", repositoryStatus="repository-complete",
                      target={"repository": "owner/repo", "branch": "main"}, result="completed", commitsCreated=["a" * 40],
                      sourceSnapshot={"instructionFingerprint": "sha256:" + "0" * 64, "processedHead": snapshot["head"]})
        path = TARGET + "/runs/" + RUN + ".json"
        self.publish(self.first, snapshot, path, json.dumps(record), run_id=None)
        plan_path = TARGET + "/plans/" + RUN + "/implementation-plan.md"
        self.publish(self.second, self.second.sync(TARGET), plan_path, self.plan())
        result = self.publish(self.second, self.second.sync(TARGET), path, json.dumps(record))
        self.assertEqual("current", result["status"])

    def test_unsafe_paths_and_out_of_scope_publication_are_refused(self):
        for path in (".", "../logs/a", "logs/../secret", "logs/a:stream", "logs/NUL.txt", "logs/state.json", "logs//a", "logs/a\nb"):
            with self.subTest(path=path), self.assertRaises(evidence.EvidenceError):
                evidence.logical_path(path)
        snapshot = self.first.sync(TARGET)
        with self.assertRaisesRegex(evidence.EvidenceError, "outside"):
            self.publish(self.first, snapshot, "logs/PR_Reviewer/outside.md", "no\n")

    def test_wrong_receipt_identity_another_run_and_invalid_plan_are_refused(self):
        snapshot = self.first.sync(TARGET)
        path = TARGET + "/plans/other/implementation-plan.md"
        with self.assertRaisesRegex(evidence.EvidenceError, "another run"):
            self.publish(self.first, snapshot, path, "wrong\n")
        with self.assertRaisesRegex(evidence.EvidenceError, "invalid plan"):
            self.publish(self.first, snapshot, path.replace("other", RUN), "wrong\n")
        receipt_path = Path(snapshot["receipt"])
        receipt = json.loads(receipt_path.read_text())
        receipt["repository"] = "another/repository"
        receipt_path.write_text(json.dumps(receipt))
        with self.assertRaisesRegex(evidence.EvidenceError, "does not match"):
            self.publish(self.first, snapshot, TARGET + "/note.md", "wrong\n")

    def test_a_delivery_plan_is_validated_beside_its_implementation_plan(self):
        directory = TARGET + "/plans/" + RUN
        delivery = directory + "/delivery-plan.md"
        snapshot = self.first.sync(TARGET)
        with self.assertRaisesRegex(evidence.EvidenceError, "invalid plan .*needs the implementation plan of its run"):
            self.publish(self.first, snapshot, delivery, delivery_plan())
        self.assertEqual("1", self.remote_git("rev-list", "--count", "main"))
        self.publish(self.first, snapshot, directory + "/implementation-plan.md", self.plan())
        snapshot = self.first.sync(TARGET)
        with self.assertRaisesRegex(evidence.EvidenceError, "invalid plan .*the session status must be one of"):
            self.publish(self.first, snapshot, delivery, delivery_plan("DONE"))
        self.assertEqual("2", self.remote_git("rev-list", "--count", "main"))
        self.publish(self.first, snapshot, delivery, delivery_plan())
        self.assertEqual("3", self.remote_git("rev-list", "--count", "main"))
        self.assertEqual(delivery_plan().strip(), self.remote_git("show", f"main:{delivery}"))

    def test_a_delivery_plan_created_from_the_cutoff_is_published_only_once_filled(self):
        directory = TARGET + "/plans/" + RUN
        delivery = directory + "/delivery-plan.md"
        self.publish(self.first, self.first.sync(TARGET), directory + "/implementation-plan.md", self.plan())
        snapshot = self.first.sync(TARGET)
        unfilled = delivery_plan(created="2026-11-02T00:00:00Z")
        with self.assertRaisesRegex(evidence.EvidenceError, "invalid plan .*still holds the template text"):
            self.publish(self.first, snapshot, delivery, unfilled)
        self.assertEqual("2", self.remote_git("rev-list", "--count", "main"))
        self.publish(self.first, snapshot, delivery, filled(unfilled))
        self.assertEqual("3", self.remote_git("rev-list", "--count", "main"))
        self.assertEqual(filled(unfilled).strip(), self.remote_git("show", f"main:{delivery}"))

    def test_secret_shapes_never_reach_remote(self):
        snapshot = self.first.sync(TARGET)
        with self.assertRaisesRegex(evidence.EvidenceError, "sensitive-content"):
            self.publish(self.first, snapshot, TARGET + "/secret.md", "gh" + "p_" + "a" * 36)
        self.assertEqual("1", self.remote_git("rev-list", "--count", "main"))

    def publish_bytes(self, snapshot, path, data, run_id):
        target = Path(snapshot["root"]) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return self.first.publish(Path(snapshot["receipt"]), [path], "docs(logs): save evidence", run_id=run_id)

    def test_wide_and_nul_bearing_secrets_never_reach_remote(self):
        token = "gh" + "p_" + "a" * 36
        encoded = {
            "utf-16-le": b"\xff\xfe" + token.encode("utf-16-le"),
            "utf-16-be": b"\xfe\xff" + token.encode("utf-16-be"),
            "utf-32-le": b"\xff\xfe\0\0" + token.encode("utf-32-le"),
            "trailing-nul": token.encode() + b"\0\n",
            "binary-with-control": b"\0\x01" + token.encode(),
            "utf-16-bom-bel": b"\xff\xfe" + ("\x07" + token).encode("utf-16-le"),
            "utf-16-backspace": ("\x08" + token + "\n").encode("utf-16-le"),
            "utf-16-bom-u0000": b"\xff\xfe" + ("\0" + token).encode("utf-16-le"),
            "utf-16-terminal-title": b"\xff\xfe" + ("\x1b]0;title\x07" + token + "\n").encode("utf-16-le"),
            "utf-32-bom-bel": b"\xff\xfe\0\0" + ("\x07" + token).encode("utf-32-le"),
            "nul-inside-token": token[:10].encode() + b"\0" + token[10:].encode(),
            "ascii-then-utf-16": ("export PASSWORD=" + token + "\r\n").encode() + "listing\r\n".encode("utf-16-le"),
            "utf-16-then-ascii": "listing\r\n".encode("utf-16-le") + ("export PASSWORD=" + token + "\r\n").encode(),
            "utf-16-mark-then-ascii": b"\xff\xfe" + "listing\r\n".encode("utf-16-le") + ("export PASSWORD=" + token + "\r\n").encode(),
            "ascii-then-utf-16-mark": ("export PASSWORD=" + token + "\r\n").encode() + b"\xff\xfe" + "listing\r\n".encode("utf-16-le"),
        }
        snapshot = self.first.sync(TARGET)
        for run_id in (RUN, None):
            for name, data in encoded.items():
                with self.subTest(name=name, run_id=run_id):
                    with self.assertRaisesRegex(evidence.EvidenceError, "sensitive-content"):
                        self.publish_bytes(snapshot, TARGET + "/" + name + ".md", data, run_id)
        self.assertEqual("1", self.remote_git("rev-list", "--count", "main"))

    def test_clean_binary_bytes_are_accepted_by_a_historical_import(self):
        snapshot = self.first.sync(TARGET)
        data = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + bytes(range(1, 64)) * 3
        self.publish_bytes(snapshot, TARGET + "/picture.png", data, None)
        self.assertEqual("2", self.remote_git("rev-list", "--count", "main"))

    def test_clean_binary_evidence_outside_plans_and_runs_is_published_for_a_run(self):
        snapshot = self.first.sync(TARGET)
        data = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + bytes(range(1, 64)) * 3
        self.publish_bytes(snapshot, TARGET + "/picture.png", data, RUN)
        self.assertEqual("2", self.remote_git("rev-list", "--count", "main"))

    def test_wide_plan_evidence_without_a_secret_is_not_valid_utf_8_for_a_run(self):
        snapshot = self.first.sync(TARGET)
        data = b"\xff\xfe" + "clean\n".encode("utf-16-le")
        with self.assertRaisesRegex(evidence.EvidenceError, "not valid UTF-8"):
            self.publish_bytes(snapshot, TARGET + "/plans/" + RUN + "/clean.md", data, RUN)
        self.assertEqual("1", self.remote_git("rev-list", "--count", "main"))

    def test_json_is_parsed_from_the_exact_bytes_not_the_scanned_text(self):
        snapshot = self.first.sync(TARGET)
        for name, data in (("bom", b"\xef\xbb\xbf{}"), ("stray", b'{"a":\0 1}')):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.publish_bytes(snapshot, TARGET + "/" + name + ".json", data, RUN)
        self.assertEqual("1", self.remote_git("rev-list", "--count", "main"))

    def test_source_index_and_dirty_files_are_untouched(self):
        (self.first.root / "unrelated.txt").write_text("unrelated\n")
        git(self.first.root, "add", "unrelated.txt")
        before = (self.first.root / ".git/index").read_bytes()
        snapshot = self.first.sync(TARGET)
        self.publish(self.first, snapshot, TARGET + "/new.md", "evidence\n")
        self.assertEqual(before, (self.first.root / ".git/index").read_bytes())
        self.assertEqual("unrelated\n", (self.first.root / "unrelated.txt").read_text())


if __name__ == "__main__":
    unittest.main()
