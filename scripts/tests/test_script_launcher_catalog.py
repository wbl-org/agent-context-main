import ast
import fnmatch
import json
import shlex
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "claude-mods" / "script-launcher" / "catalog" / "wbl-org__agent-context.json"


def needs_subcommand(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "add_subparsers":
            if any(k.arg == "required" and getattr(k.value, "value", None) is True for k in node.keywords):
                return True
        if isinstance(node, ast.Assign) and getattr(node.value, "value", None) is True:
            if any(getattr(target, "attr", None) == "required" for target in node.targets):
                return True
    return False


class ScriptLauncherCatalogTests(unittest.TestCase):
    def test_every_script_that_needs_a_subcommand_is_hidden_or_catalogued(self):
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        hidden = catalog["discovered"]["hide"]
        run = {word for entry in catalog["scripts"] for word in shlex.split(entry["command"]) if word.endswith(".py")}
        shown = []
        for script in sorted((ROOT / "scripts").glob("*.py")):
            relative = script.relative_to(ROOT).as_posix()
            if not needs_subcommand(script.read_text(encoding="utf-8")):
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
