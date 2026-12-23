import fnmatch
import json
import re
import shlex
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "claude-mods" / "script-launcher" / "catalog" / "wbl-org__agent-context.json"
REQUIRED_SUBCOMMAND = re.compile(r"add_subparsers\([^)]*required\s*=\s*True")


class ScriptLauncherCatalogTests(unittest.TestCase):
    def test_every_script_that_needs_a_subcommand_is_hidden_or_catalogued(self):
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        hidden = catalog["discovered"]["hide"]
        run = {word for entry in catalog["scripts"] for word in shlex.split(entry["command"]) if word.endswith(".py")}
        shown = []
        for script in sorted((ROOT / "scripts").glob("*.py")):
            relative = script.relative_to(ROOT).as_posix()
            if not REQUIRED_SUBCOMMAND.search(script.read_text(encoding="utf-8")):
                continue
            if relative in run or any(fnmatch.fnmatchcase(relative, pattern) for pattern in hidden):
                continue
            shown.append(relative)
        self.assertEqual(shown, [])

    def test_hidden_entries_name_existing_scripts(self):
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        for pattern in catalog["discovered"]["hide"]:
            with self.subTest(pattern=pattern):
                self.assertTrue(list(ROOT.glob(pattern)))


if __name__ == "__main__":
    unittest.main()
