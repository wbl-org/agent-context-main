from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def leading_text(node: ast.AST) -> str:
    if isinstance(node, ast.JoinedStr) and node.values:
        node = node.values[0]
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def unguarded_log_calls(source: str) -> list[int]:
    lines = []
    for node in ast.walk(ast.parse(source)):
        elements = node.args if isinstance(node, ast.Call) else getattr(node, "elts", [])
        texts = [leading_text(element) for element in elements]
        if "log" not in texts:
            continue
        options = texts[texts.index("log") + 1:]
        if any(option.startswith("-") for option in options) and "--no-show-signature" not in options:
            lines.append(node.lineno)
    return lines


class GitLogSignatureTests(unittest.TestCase):
    def test_the_check_tells_guarded_calls_from_unguarded_ones(self):
        self.assertEqual(unguarded_log_calls('git(root, "log", "-1")\n'), [1])
        self.assertEqual(unguarded_log_calls('git(["log", f"--max-count={limit}"])\n'), [1])
        self.assertEqual(unguarded_log_calls('git("log", "--no-show-signature", "-1")\n'), [])
        self.assertEqual(unguarded_log_calls('report.get("log")\n'), [])

    def test_every_script_reads_git_log_without_signature_text(self):
        found = {}
        for path in [*ROOT.glob("scripts/*.py"), *ROOT.glob(".agents/skills/**/scripts/*.py")]:
            relative = path.relative_to(ROOT).as_posix()
            if path.name.startswith("test_"):
                continue
            lines = unguarded_log_calls(path.read_text(encoding="utf-8"))
            if lines:
                found[relative] = lines
        self.assertEqual(found, {})

    def test_a_changed_script_selects_this_check_in_a_scoped_run(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import run_checks

        unit = (ROOT / "scripts" / "tests", Path(__file__).name)
        for stem in ("scripts/learning_loop", ".agents/skills/pr-page-explorer/scripts/find_task_history"):
            with self.subTest(stem=stem):
                self.assertEqual(run_checks.scoped_test_units(ROOT, [unit], [f"{stem}.py"]), [unit])


if __name__ == "__main__":
    unittest.main()
