from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SETUP_SHARED = ROOT / "setup" / "shared"
if str(SETUP_SHARED) not in sys.path:
    sys.path.insert(0, str(SETUP_SHARED))

from agent_context_setup import required_env


class RequiredEnvironmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)

    def write_registry(self, body: object) -> None:
        path = self.repo / required_env.REGISTRY
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(body), encoding="utf-8")

    def test_the_repository_registry_lists_named_variables(self):
        names = required_env.registry_names(str(ROOT))
        self.assertIn("JIRA_API_TOKEN", names)
        registry = json.loads((ROOT / required_env.REGISTRY).read_text(encoding="utf-8"))
        token = next(entry for entry in registry["variables"] if entry["name"] == "JIRA_API_TOKEN")
        self.assertTrue(token["secret"])

    def test_a_checkout_without_registry_gives_no_warning(self):
        self.assertIsNone(required_env.missing_warning(str(self.repo), lambda name: False))

    def test_unset_variables_are_named_without_values(self):
        self.write_registry({"variables": [{"name": "AC_T_SET"}, {"name": "AC_T_USER"}, {"name": "AC_T_MISSING"}]})
        with mock.patch.dict(os.environ, {"AC_T_SET": "secret-value"}, clear=False):
            os.environ.pop("AC_T_MISSING", None)
            os.environ.pop("AC_T_USER", None)
            warning = required_env.missing_warning(str(self.repo), lambda name: name == "AC_T_USER")
        self.assertEqual(
            warning,
            "Required environment variables are not set: AC_T_MISSING. Run the 'required:env' script (setup/required/set-user-environment.ps1).",
        )
        self.assertNotIn("secret-value", warning)

    def test_all_set_gives_no_warning(self):
        self.write_registry({"variables": [{"name": "AC_T_USER"}]})
        os.environ.pop("AC_T_USER", None)
        self.assertIsNone(required_env.missing_warning(str(self.repo), lambda name: True))

    def test_an_invalid_registry_is_a_warning(self):
        self.write_registry({"variables": [{"prompt": "no name"}]})
        warning = required_env.missing_warning(str(self.repo), lambda name: False)
        self.assertIn("could not be checked", warning)


if __name__ == "__main__":
    unittest.main()
