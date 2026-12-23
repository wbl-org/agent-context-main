from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import repository_identity


class RepositoryIdentityTests(unittest.TestCase):
    def test_old_names_resolve_to_the_canonical_name(self):
        for old in ("WBLD4A/agent-context", "wbld4a/agent-context", "WBLD4A/Agent-Context"):
            with self.subTest(old=old):
                self.assertEqual(repository_identity.canonical_repository(old), "wbl-org/agent-context")
        self.assertEqual(repository_identity.canonical_repository("WBLD4A/agent-context-logs"), "wbl-org/agent-context-logs")
        self.assertEqual(repository_identity.canonical_repository("WBL-ORG/agent-context"), "wbl-org/agent-context")

    def test_other_repositories_are_unchanged(self):
        for repository in ("WBLD4A/unrelated-tool", "example-org/example-app", "WBLD4A/other-project"):
            with self.subTest(repository=repository):
                self.assertEqual(repository_identity.canonical_repository(repository), repository)

    def test_same_repository_accepts_either_name_in_any_case(self):
        self.assertTrue(repository_identity.same_repository("WBLD4A/agent-context", "wbl-org/agent-context"))
        self.assertTrue(repository_identity.same_repository("Owner/App", "owner/app"))
        self.assertFalse(repository_identity.same_repository("WBLD4A/agent-context", "wbl-org/agent-context-ui"))
        self.assertFalse(repository_identity.same_repository("WBLD4A/unrelated-tool", "wbl-org/agent-context"))

    def test_repository_names_list_the_canonical_name_then_its_old_names(self):
        for repository in ("wbld4a/agent-context", "WBL-ORG/agent-context"):
            with self.subTest(repository=repository):
                self.assertEqual(repository_identity.repository_names(repository), ["wbl-org/agent-context", "WBLD4A/agent-context"])
        self.assertEqual(repository_identity.repository_names("Owner/App"), ["Owner/App"])

    def test_evidence_directories_stay_under_their_old_keys(self):
        for repository in ("wbl-org/agent-context", "WBLD4A/agent-context"):
            with self.subTest(repository=repository):
                self.assertEqual(repository_identity.evidence_directory_name(repository), "WBLD4A__agent-context")
        self.assertEqual(repository_identity.evidence_directory_name("wbl-org/agent-context-ui"), "WBLD4A__agent-context-ui")
        self.assertEqual(repository_identity.evidence_directory_name("WBLD4A/agent-context-logs"), "wbl-org__agent-context-logs")
        self.assertEqual(repository_identity.evidence_directory_name("Owner/App"), "Owner__App")

    def test_registry_maps_each_old_name_once_to_a_moved_name(self):
        data = json.loads(repository_identity.REGISTRY_PATH.read_text(encoding="utf-8"))
        self.assertEqual(data["schemaVersion"], 1)
        sources = [transfer["from"].casefold() for transfer in data["transfers"]]
        self.assertEqual(len(sources), len(set(sources)))
        for transfer in data["transfers"]:
            self.assertEqual(transfer["from"].split("/")[1], transfer["to"].split("/")[1])
            self.assertNotEqual(transfer["from"].split("/")[0].casefold(), transfer["to"].split("/")[0].casefold())


if __name__ == "__main__":
    unittest.main()
