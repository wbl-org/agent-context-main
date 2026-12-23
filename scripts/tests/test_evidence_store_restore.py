from __future__ import annotations

import contextlib
import io
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.tests.test_evidence_store import (
    EvidenceStoreTestCase,
    RUN,
    TARGET,
    evidence,
    git,
)


class EvidenceRestoreImportTests(EvidenceStoreTestCase):
    def restore_history(self, originals: dict[str, bytes], canonical: dict[str, bytes]) -> str:
        for relative, raw in originals.items():
            path = self.first.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        git(self.first.root, "add", "logs")
        git(self.first.root, "commit", "-qm", "docs: committed historical bytes")
        source = git(self.first.root, "rev-parse", "HEAD")
        snapshot = self.second.sync("logs")
        for relative, raw in canonical.items():
            path = Path(snapshot["root"]) / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        self.second.publish(Path(snapshot["receipt"]), list(canonical), "docs(logs): historical import", run_id=None)
        return source

    def remote_bytes(self, path: str) -> bytes:
        return subprocess.run(self.remote_git_command("show", "main:" + path), capture_output=True, check=True).stdout

    def test_restore_import_preview_detects_committed_lf_without_remote_changes(self):
        path = TARGET + "/runs/legacy.json"
        raw = b'{\n  "legacy": true\n}\n'
        converted = raw.replace(b"\n", b"\r\n")
        source = self.restore_history({path: raw}, {path: converted})
        (self.first.root / path).write_bytes(b"uncommitted local change\n")
        git(self.first.root, "config", "core.autocrlf", "true")
        before = self.remote_git("rev-parse", "main")
        output = io.StringIO()
        with patch.object(evidence, "configured_store", return_value=self.first), contextlib.redirect_stdout(output):
            code = evidence.main(["--repository-root", str(self.first.root), "restore-import", "--source-ref", source])
        result = json.loads(output.getvalue())
        self.assertEqual(0, code)
        self.assertEqual(("preview", source, 1, 0), (result["status"], result["sourceHead"], result["selectedCount"], result["changedCount"]))
        self.assertEqual(before, self.remote_git("rev-parse", "main"))
        self.assertEqual(converted, self.remote_bytes(path))
        self.assertEqual(b"uncommitted local change\n", (self.first.root / path).read_bytes())

    def test_restore_import_applies_exact_bytes_preserves_other_files_and_is_idempotent(self):
        path, unrelated = TARGET + "/runs/legacy.json", TARGET + "/unrelated.md"
        raw = b'{\n  "legacy": true\n}\n'
        source = self.restore_history({path: raw}, {path: raw.replace(b"\n", b"\r\n"), unrelated: b"canonical only\r\n"})
        result = self.first.restore_import(source, apply=True)
        self.assertEqual(("published", 1, 1), (result["status"], result["selectedCount"], result["changedCount"]))
        self.assertEqual(raw, self.remote_bytes(path))
        self.assertEqual(b"canonical only\r\n", self.remote_bytes(unrelated))
        self.assertEqual("Private evidence", self.remote_git("show", "main:README.md"))
        head = self.remote_git("rev-parse", "main")
        repeated = self.first.restore_import(source, apply=True)
        self.assertEqual(("current", 0, 0, head), (repeated["status"], repeated["selectedCount"], repeated["changedCount"], repeated["head"]))
        self.assertEqual(head, self.remote_git("rev-parse", "main"))

    def test_restore_import_preserves_divergent_and_original_crlf_files_and_reports_missing(self):
        repaired, divergent, crlf, missing = (TARGET + "/" + name for name in ("legacy.md", "edited.md", "crlf.md", "missing.md"))
        originals = {repaired: b"first\nsecond\n", divergent: b"historical\n", crlf: b"original\r\nbytes\r\n", missing: b"missing\n"}
        canonical = {repaired: b"first\r\nsecond\r\n", divergent: b"new canonical content\n", crlf: b"original\r\r\nbytes\r\r\n"}
        source = self.restore_history(originals, canonical)
        result = self.first.restore_import(source, apply=True)
        self.assertEqual(1, result["selectedCount"])
        self.assertEqual(sorted([divergent, crlf]), result["preservedPaths"])
        self.assertEqual([missing], result["missingPaths"])
        self.assertEqual(originals[repaired], self.remote_bytes(repaired))
        for path in (divergent, crlf):
            with self.subTest(path=path):
                self.assertEqual(canonical[path], self.remote_bytes(path))
        self.assertEqual("", self.remote_git("ls-tree", "main", "--", missing))

    def test_restore_import_refuses_selected_path_changed_during_push(self):
        path = TARGET + "/legacy.md"
        source = self.restore_history({path: b"historical\n"}, {path: b"historical\r\n"})
        contender = self.second.sync(TARGET)
        original = self.first.push
        calls = []
        def racing_push(commit):
            if not calls:
                self.publish(self.second, contender, path, "concurrent canonical edit\n")
            calls.append(commit)
            return original(commit)
        with patch.object(self.first, "push", side_effect=racing_push):
            with self.assertRaisesRegex(evidence.EvidenceError, "concurrent evidence conflict"):
                self.first.restore_import(source, apply=True)
        self.assertEqual(1, len(calls))
        self.assertEqual(b"concurrent canonical edit\n", self.remote_bytes(path))

    def test_restore_import_retries_an_unrelated_remote_advance(self):
        path, unrelated = TARGET + "/runs/legacy.json", TARGET + "/concurrent.md"
        raw = b'{\n  "legacy": true\n}\n'
        source = self.restore_history({path: raw}, {path: raw.replace(b"\n", b"\r\n")})
        contender = self.second.sync(TARGET)
        original = self.first.push
        calls = []
        def racing_push(commit):
            if not calls:
                self.publish(self.second, contender, unrelated, "concurrent addition\n")
            calls.append(commit)
            return original(commit)
        with patch.object(self.first, "push", side_effect=racing_push):
            result = self.first.restore_import(source, apply=True)
        self.assertEqual(("published", 2, 1), (result["status"], result["attempts"], result["selectedCount"]))
        self.assertEqual(raw, self.remote_bytes(path))
        self.assertEqual(b"concurrent addition\n", self.remote_bytes(unrelated))

    def test_restore_import_does_not_relax_ordinary_run_immutability(self):
        path = TARGET + "/runs/legacy.json"
        raw = b'{\n  "legacy": true\n}\n'
        converted = raw.replace(b"\n", b"\r\n")
        self.restore_history({path: raw}, {path: converted})
        snapshot = self.first.sync(TARGET)
        self.write(snapshot, path, raw.decode("utf-8"))
        before = self.remote_git("rev-parse", "main")
        with self.assertRaisesRegex(evidence.EvidenceError, "immutable evidence"):
            self.first.publish(Path(snapshot["receipt"]), [path], "fix(logs): restore original bytes", run_id=None)
        with self.assertRaisesRegex(evidence.EvidenceError, "only available for historical imports"):
            self.first.publish(Path(snapshot["receipt"]), [path], "fix(logs): restore original bytes", run_id=RUN, restore_import=True)
        self.assertEqual(before, self.remote_git("rev-parse", "main"))
        self.assertEqual(converted, self.remote_bytes(path))


if __name__ == "__main__":
    unittest.main()
