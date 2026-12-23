from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

from scripts.tests.test_evidence_store import (
    EvidenceStoreTestCase,
    TARGET,
    evidence,
    git,
)


class EvidenceMigrationTests(EvidenceStoreTestCase):
    def test_non_destructive_import_verifies_original_bytes_and_is_idempotent(self):
        path = self.first.root / TARGET / "legacy.md"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"historical\r\nbytes\x81\r\n")
        git(self.first.root, "add", "logs")
        git(self.first.root, "commit", "-qm", "docs: legacy history")
        result = self.first.migrate("HEAD")
        self.assertEqual(1, result["verifiedFileCount"])
        self.assertEqual("current", self.first.migrate("HEAD")["status"])
        current = self.second.sync(TARGET)
        self.assertEqual(path.read_bytes(), (Path(current["root"]) / path.relative_to(self.first.root)).read_bytes())
        self.assertTrue(path.is_file())

    def test_import_keeps_lf_bytes_from_an_autocrlf_checkout(self):
        git(self.first.root, "config", "core.autocrlf", "true")
        path = self.first.root / TARGET / "legacy.md"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"first\nsecond\n")
        git(self.first.root, "add", "logs")
        git(self.first.root, "commit", "-qm", "docs: legacy history")
        self.first.migrate("HEAD")
        self.assertEqual(b"first\nsecond\n", subprocess.run(
            self.remote_git_command("show", "main:" + TARGET + "/legacy.md"), capture_output=True, check=True
        ).stdout)

    def test_undecodable_legacy_bytes_do_not_bypass_the_secret_scanner(self):
        path = self.first.root / TARGET / "legacy.md"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"historical\x81 " + b"gh" + b"p_" + b"a" * 36)
        git(self.first.root, "add", "logs")
        git(self.first.root, "commit", "-qm", "docs: legacy history")
        with self.assertRaisesRegex(evidence.EvidenceError, "sensitive-content"):
            self.first.migrate("HEAD")
        self.assertEqual("1", self.remote_git("rev-list", "--count", "main"))

    def test_import_refuses_divergent_destination(self):
        path = TARGET + "/legacy.md"
        self.publish(self.second, self.second.sync(TARGET), path, "remote\n")
        local = self.first.root / path
        local.parent.mkdir(parents=True)
        local.write_text("different\n")
        git(self.first.root, "add", "logs")
        git(self.first.root, "commit", "-qm", "docs: legacy history")
        with self.assertRaisesRegex(evidence.EvidenceError, "legacy import conflict"):
            self.first.migrate("HEAD")
        self.assertEqual("remote", self.remote_git("show", "main:" + path))

    def test_explicit_readme_preservation_retains_canonical_guidance_and_imports_evidence(self):
        readme = TARGET + "/README.md"
        self.publish(self.second, self.second.sync(TARGET), readme, "canonical guidance\n")
        local = self.first.root / readme
        local.parent.mkdir(parents=True)
        local.write_text("legacy guidance\n")
        (local.parent / "legacy.md").write_text("evidence\n")
        git(self.first.root, "add", "logs")
        git(self.first.root, "commit", "-qm", "docs: legacy evidence")
        result = self.first.migrate("HEAD", preserve_readmes=True)
        self.assertEqual([readme], result["preservedReadmes"])
        self.assertEqual(1, result["verifiedFileCount"])
        self.assertEqual("canonical guidance", self.remote_git("show", "main:" + readme))
        self.assertEqual("legacy guidance\n", local.read_text())


if __name__ == "__main__":
    unittest.main()
