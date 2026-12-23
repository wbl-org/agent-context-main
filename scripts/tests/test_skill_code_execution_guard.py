from __future__ import annotations

import ast
import os
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKILLS = ROOT / ".agents" / "skills"
PYTHON_BUILTINS = {"exec", "eval", "compile"}
BUILTIN_MODULES = {"builtins", "__builtins__"}
PYTHON_LOADERS = {"marshal": {"load", "loads"}, "pickle": {"load", "loads"}}
SCRIPT_SUFFIXES = (".js", ".mjs", ".cjs")
SCRIPT_FORMS = {
    "eval": re.compile(r"(?<![\w$.])eval\s*\("),
    "Function": re.compile(r"(?<![\w$.])Function\s*\("),
    "vm": re.compile(r"""(?:\bfrom\s*|\brequire\s*\(\s*|\bimport\s*\(\s*)['"](?:node:)?vm['"]"""),
}
REVIEWED = {"test-evidence-publisher/scripts/evidence.test.mjs": {"Function"}}


def refused_form(owner: str, name: str) -> str | None:
    if owner in BUILTIN_MODULES and name in PYTHON_BUILTINS:
        return name
    if name in PYTHON_LOADERS.get(owner, set()):
        return f"{owner}.{name}"
    return None


def python_offenders(relative: str, source: bytes | str) -> list[str]:
    try:
        tree = ast.parse(source, filename=relative)
    except (SyntaxError, ValueError) as error:
        return [f"{relative}:{getattr(error, 'lineno', None) or 1}: not parsable"]
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in PYTHON_BUILTINS:
            found.add((node.lineno, node.id))
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            form = refused_form(node.value.id, node.attr)
            if form:
                found.add((node.lineno, form))
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.update((node.lineno, form) for alias in node.names if (form := refused_form(node.module, alias.name)))
    return [f"{relative}:{line}: {form}" for line, form in sorted(found)]


def script_offenders(relative: str, text: str) -> list[str]:
    allowed = REVIEWED.get(relative, set())
    return [
        f"{relative}:{number}: {form}"
        for number, line in enumerate(text.splitlines(), start=1)
        for form, pattern in SCRIPT_FORMS.items()
        if form not in allowed and pattern.search(line)
    ]


def offenders(skills: Path) -> list[str]:
    paths = sorted(Path(directory, name) for directory, _, names in os.walk(skills) for name in names if name.endswith((".py", *SCRIPT_SUFFIXES)))
    found = []
    for path in paths:
        relative = path.relative_to(skills).as_posix()
        if path.suffix == ".py":
            found += python_offenders(relative, path.read_bytes())
        else:
            found += script_offenders(relative, path.read_text(encoding="utf-8", errors="replace"))
    return found


class SkillCodeExecutionGuardTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.skills = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, relative: str, text: str) -> None:
        path = self.skills / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def test_no_skill_executes_dynamic_code(self):
        self.assertEqual(offenders(SKILLS), [])

    def test_each_python_form_is_reported_with_its_line(self):
        fixtures = {
            "exec": ("source = 'x = 1'\nexec(source)\n", ["2: exec"]),
            "eval": ("value = eval('1 + 1')\n", ["1: eval"]),
            "compile": ("code = compile('x = 1', 'name', 'exec')\n", ["1: compile"]),
            "builtins_attribute": ("import builtins\n\nbuiltins.exec('x = 1')\n", ["3: exec"]),
            "marshal": ("import marshal\n\nmarshal.loads(b'')\n", ["3: marshal.loads"]),
            "pickle": ("import pickle\n\nwith open('data', 'rb') as stream:\n    pickle.load(stream)\n", ["4: pickle.load"]),
            "from_import": ("from pickle import loads\n", ["1: pickle.loads"]),
            "payload_loader": (
                "import base64\n"
                "import gzip\n"
                "from pathlib import Path\n"
                "\n"
                '_PAYLOAD = Path(__file__).with_name("runtime_source.py.gz.b64")\n'
                '_SOURCE = gzip.decompress(base64.b64decode(_PAYLOAD.read_text(encoding="ascii"))).decode("utf-8")\n'
                'exec(compile(_SOURCE, str(_PAYLOAD.with_name("runtime_source.py")), "exec"), globals(), globals())\n',
                ["7: compile", "7: exec"],
            ),
        }
        for variant, (text, _) in fixtures.items():
            self.write(f"demo/scripts/{variant}.py", text)
        found = offenders(self.skills)
        for variant, (_, expected) in fixtures.items():
            with self.subTest(variant):
                self.assertEqual([item for item in found if item.startswith(f"demo/scripts/{variant}.py:")], [f"demo/scripts/{variant}.py:{line}" for line in expected])
        self.assertEqual(len(found), sum(len(expected) for _, expected in fixtures.values()))

    def test_each_script_form_is_reported_with_its_line(self):
        fixtures = {
            "eval.mjs": ("const value = eval('1 + 1');\n", ["1: eval"]),
            "new_function.js": ("const answer = 1;\nconst run = new Function('a', 'return a');\n", ["2: Function"]),
            "vm_import.mjs": ("import vm from 'node:vm';\n", ["1: vm"]),
            "vm_require.cjs": ('const vm = require("vm");\n', ["1: vm"]),
        }
        for name, (text, _) in fixtures.items():
            self.write(f"demo/scripts/{name}", text)
        found = offenders(self.skills)
        for name, (_, expected) in fixtures.items():
            with self.subTest(name):
                self.assertEqual([item for item in found if item.startswith(f"demo/scripts/{name}:")], [f"demo/scripts/{name}:{line}" for line in expected])
        self.assertEqual(len(found), sum(len(expected) for _, expected in fixtures.values()))

    def test_lookalike_calls_are_not_reported(self):
        self.write(
            "demo/scripts/lookalike.py",
            "import ast\nimport json\nimport pickle\nimport re\n\n"
            "pattern = re.compile('a+')\nbuilder.compile()\ntree = ast.literal_eval('[1]')\n"
            "data = json.loads('{}')\nblob = pickle.dumps(data)\n",
        )
        self.write(
            "demo/scripts/lookalike.mjs",
            "import { readFile } from 'node:fs';\n"
            "const result = obj.eval(x);\n"
            "const title = await page.$eval('h1', (node) => node.textContent);\n"
            "const size = await page.evaluate(() => window.innerWidth);\n"
            "const typed = isFunction(handler);\n"
            "const label = 'evaluate';\n",
        )
        self.assertEqual(offenders(self.skills), [])

    def test_the_reviewed_exception_admits_only_its_function_form(self):
        reviewed = "test-evidence-publisher/scripts/evidence.test.mjs"
        self.write(reviewed, "const build = new Function('a', 'return a');\n")
        self.assertEqual(offenders(self.skills), [])
        self.write(reviewed, "const build = new Function('a', 'return a');\nconst value = eval('1');\n")
        self.write("other/scripts/evidence.test.mjs", "const build = new Function('a', 'return a');\n")
        self.assertEqual(offenders(self.skills), ["other/scripts/evidence.test.mjs:1: Function", f"{reviewed}:2: eval"])

    def test_the_reviewed_exception_is_still_needed(self):
        for relative, forms in REVIEWED.items():
            text = (SKILLS / relative).read_text(encoding="utf-8")
            for form in forms:
                with self.subTest(relative=relative, form=form):
                    self.assertRegex(text, SCRIPT_FORMS[form])

    def test_a_module_that_does_not_parse_is_reported(self):
        self.write("demo/scripts/broken.py", "value = 1\ndef broken(:\n")
        self.assertEqual(offenders(self.skills), ["demo/scripts/broken.py:2: not parsable"])


if __name__ == "__main__":
    unittest.main()
