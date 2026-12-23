from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".agents" / "skills" / "skill-builder" / "scripts" / "init_skill.py"
NEXT_STEP = "Complete all TODO fields, add only justified resources, then validate and package."


def load_initializer():
    spec = importlib.util.spec_from_file_location("init_skill_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


INITIALIZER = load_initializer()


class InitSkillTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.parent = Path(self.temporary.name).resolve() / "skills"
        self.parent.mkdir()

    def tearDown(self):
        self.temporary.cleanup()

    def run_init(self, *arguments: str) -> SimpleNamespace:
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", [str(SCRIPT), *arguments]), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = INITIALIZER.main()
        return SimpleNamespace(returncode=code, stdout=stdout.getvalue(), stderr=stderr.getvalue())

    def files(self, directory: Path) -> list[str]:
        return sorted(path.relative_to(directory).as_posix() for path in directory.rglob("*") if path.is_file())

    def openai_yaml(self, skill: str) -> str:
        return (self.parent / skill / "agents" / "openai.yaml").read_text(encoding="utf-8")

    def test_creates_the_minimal_skill(self):
        completed = self.run_init("demo-skill", "--path", str(self.parent))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        skill = self.parent / "demo-skill"
        self.assertEqual(completed.stdout.splitlines(), [f"Created minimal skill: {skill}", NEXT_STEP])
        self.assertEqual(self.files(skill), ["SKILL.md", "agents/openai.yaml"])
        text = (skill / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\nname: demo-skill\ndescription: "), text)
        self.assertIn("\n# Demo Skill\n", text)
        self.assertEqual(
            self.openai_yaml("demo-skill"),
            'interface:\n  display_name: "Demo Skill"\n  short_description: "Build and package reusable workflows for Demo Skill"\n',
        )

    def test_adds_only_the_requested_placeholders(self):
        completed = self.run_init("demo-skill", "--path", str(self.parent), "--with-scripts", "--with-references", "--with-assets")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        skill = self.parent / "demo-skill"
        self.assertEqual(self.files(skill), ["SKILL.md", "agents/openai.yaml", "assets/README.txt", "references/workflow.md", "scripts/main.py"])
        script = (skill / "scripts" / "main.py").read_text(encoding="utf-8")
        self.assertIn('"""Deterministic helper for demo-skill. Replace or delete this file."""', script)
        self.assertIn("raise NotImplementedError", script)
        self.assertTrue((skill / "references" / "workflow.md").read_text(encoding="utf-8").startswith("# Workflow Guide\n"))
        self.assertTrue((skill / "assets" / "README.txt").read_text(encoding="utf-8").startswith("Replace this placeholder"))

    @unittest.skipIf(os.name == "nt", "Windows has no executable mode bit")
    def test_the_script_placeholder_is_executable(self):
        completed = self.run_init("demo-skill", "--path", str(self.parent), "--with-scripts")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual((self.parent / "demo-skill" / "scripts" / "main.py").stat().st_mode & 0o777, 0o755)

    def test_a_long_title_is_cut_to_fit_the_short_description(self):
        completed = self.run_init("a-very-long-skill-name-for-the-description", "--path", str(self.parent))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(
            '  short_description: "Build and package reusable workflows for A Very Long Skill Name"\n',
            self.openai_yaml("a-very-long-skill-name-for-the-description"),
        )

    def test_interface_overrides_are_written_in_fixed_order(self):
        completed = self.run_init(
            "demo-skill",
            "--path", str(self.parent),
            "--interface", "default_prompt=Use $demo-skill now",
            "--interface", "brand_color=#A1B2C3",
            "--interface", "icon_small=assets/icon.svg",
            "--interface", "display_name=Demo",
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(
            self.openai_yaml("demo-skill"),
            "interface:\n"
            '  display_name: "Demo"\n'
            '  short_description: "Build and package reusable workflows for Demo"\n'
            '  icon_small: "assets/icon.svg"\n'
            '  brand_color: "#A1B2C3"\n'
            '  default_prompt: "Use $demo-skill now"\n',
        )

    def test_an_invalid_request_exits_1_and_leaves_no_new_skill(self):
        cases = {
            "name uppercase": (["Demo"], "Skill name must use lowercase letters, digits, and single hyphens"),
            "name leading hyphen": (["--", "-demo"], "Skill name must use lowercase letters, digits, and single hyphens"),
            "name double hyphen": (["demo--x"], "Skill name must use lowercase letters, digits, and single hyphens"),
            "name too long": (["a" * 65], "Skill name must be 1-64 characters."),
            "no-equals": (["demo-skill", "--interface", "display_name"], "Invalid --interface value 'display_name'; use key=value."),
            "unknown-key": (["demo-skill", "--interface", "color=red"], "Unknown interface field 'color'"),
            "empty-value": (["demo-skill", "--interface", "display_name="], "Interface field 'display_name' must not be empty."),
            "short-description short": (["demo-skill", "--interface", "short_description=" + "s" * 24], "must be 25-64 characters (got 24)"),
            "short-description long": (["demo-skill", "--interface", "short_description=" + "s" * 65], "must be 25-64 characters (got 65)"),
            "brand-color": (["demo-skill", "--interface", "brand_color=red"], "interface.brand_color must use #RRGGBB hexadecimal format."),
            "default-prompt": (["demo-skill", "--interface", "default_prompt=Use the skill"], "must explicitly mention the skill as $demo-skill."),
        }
        for variant, (arguments, message) in cases.items():
            with self.subTest(variant):
                completed = self.run_init("--path", str(self.parent), *arguments)
                self.assertEqual(completed.returncode, 1, completed.stderr)
                self.assertTrue(completed.stderr.startswith("Error: "), completed.stderr)
                self.assertIn(message, completed.stderr)
                self.assertEqual(list(self.parent.iterdir()), [])

    def test_an_existing_skill_directory_is_left_untouched(self):
        existing = self.parent / "demo-skill"
        existing.mkdir()
        (existing / "keep.txt").write_text("kept\n", encoding="utf-8")
        completed = self.run_init("demo-skill", "--path", str(self.parent))
        self.assertEqual(completed.returncode, 1, completed.stderr)
        self.assertIn(f"Error: Skill directory already exists: {existing}", completed.stderr)
        self.assertEqual(self.files(existing), ["keep.txt"])


if __name__ == "__main__":
    unittest.main()
