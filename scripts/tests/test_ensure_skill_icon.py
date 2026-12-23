from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".agents" / "skills" / "skill-updater" / "scripts"
SCRIPT = SCRIPTS / "ensure_skill_icon.py"
CANONICAL_ICON = ROOT / ".agents" / "skills" / "skill-updater" / "assets" / "icon.svg"
SCRIPT_ENV = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
HEAD = 'interface:\n  display_name: "Demo"\n  short_description: "Demo skill used by the icon tests"\n'
TAIL = '  default_prompt: "Use $demo"\npolicy:\n  allow_implicit_invocation: true\n'
ICON_SMALL = '  icon_small: "assets/icon.svg"\n'
ICON_LARGE = '  icon_large: "assets/icon.svg"\n'


@unittest.skipUnless(importlib.util.find_spec("yaml"), "PyYAML is not installed")
class EnsureSkillIconTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()

    def tearDown(self):
        self.temporary.cleanup()

    def skill(self, name: str, openai: str | None, icon: bytes | None = None, parent: str = "skills") -> Path:
        folder = self.root / parent / name
        folder.mkdir(parents=True)
        if openai is not None:
            (folder / "agents").mkdir()
            (folder / "agents" / "openai.yaml").write_bytes(openai.encode("utf-8"))
        if icon is not None:
            (folder / "assets").mkdir()
            (folder / "assets" / "icon.svg").write_bytes(icon)
        return folder

    def run_icon(self, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *arguments],
            capture_output=True, text=True, encoding="utf-8", env=SCRIPT_ENV, cwd=self.root,
        )

    def snapshot(self) -> dict[str, bytes]:
        return {path.relative_to(self.root).as_posix(): path.read_bytes() for path in sorted(self.root.rglob("*")) if path.is_file()}

    def openai(self, folder: Path) -> str:
        return (folder / "agents" / "openai.yaml").read_text(encoding="utf-8")

    def test_repairs_missing_icons_and_fields_after_the_short_description(self):
        both = self.skill("both", HEAD + TAIL)
        partial = self.skill("partial", HEAD + ICON_SMALL, icon=b"<svg/>")
        current = self.skill("current", HEAD + ICON_SMALL + ICON_LARGE + TAIL, icon=b"<svg/>")
        completed = self.run_icon(str(both), str(partial), str(current), "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertEqual((report["ok"], report["check"], report["changedSkills"]), (True, False, ["both", "partial"]))
        self.assertEqual(
            report["skills"],
            [
                {"skill": "both", "changed": ["assets/icon.svg", "agents/openai.yaml"], "errors": []},
                {"skill": "current", "changed": [], "errors": []},
                {"skill": "partial", "changed": ["agents/openai.yaml"], "errors": []},
            ],
        )
        self.assertEqual((both / "assets" / "icon.svg").read_bytes(), CANONICAL_ICON.read_bytes())
        self.assertEqual(self.openai(both), HEAD + ICON_SMALL + ICON_LARGE + TAIL)
        self.assertEqual((partial / "assets" / "icon.svg").read_bytes(), b"<svg/>")
        self.assertEqual(self.openai(partial), HEAD + ICON_LARGE + ICON_SMALL)
        self.assertEqual((current / "agents" / "openai.yaml").read_bytes(), (HEAD + ICON_SMALL + ICON_LARGE + TAIL).encode("utf-8"))
        self.assertEqual((current / "assets" / "icon.svg").read_bytes(), b"<svg/>")

    def test_check_reports_the_repairs_without_writing(self):
        fresh = self.skill("fresh", HEAD + TAIL)
        current = self.skill("current", HEAD + ICON_SMALL + ICON_LARGE, icon=b"<svg/>")
        before = self.snapshot()
        completed = self.run_icon(str(fresh), "--check", "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertEqual((report["ok"], report["check"], report["changedSkills"]), (True, True, ["fresh"]))
        self.assertEqual(report["skills"], [{"skill": "fresh", "changed": ["assets/icon.svg", "agents/openai.yaml"], "errors": []}])
        completed = self.run_icon(str(fresh), str(current), "--check")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.splitlines(), ["current: up to date", "fresh: needs assets/icon.svg, agents/openai.yaml"])
        self.assertEqual(self.snapshot(), before)

    def test_targets_come_from_arguments_or_a_manifest_in_name_order(self):
        manifest = self.root / "repository" / ".agents" / "manifest.yaml"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(
            "version: 1\nskills:\n  - name: zeta\n    path: .agents/skills/zeta\n  - name: Eta\n    path: .agents/skills/Eta\n", encoding="utf-8"
        )
        for name in ("zeta", "Eta"):
            self.skill(name, HEAD + ICON_SMALL + ICON_LARGE, icon=b"<svg/>", parent="repository/.agents/skills")
        beta = self.skill("Beta", HEAD + ICON_SMALL + ICON_LARGE, icon=b"<svg/>")
        alpha = self.skill("alpha", HEAD + ICON_SMALL + ICON_LARGE, icon=b"<svg/>")
        completed = self.run_icon("--manifest", str(manifest), str(beta), str(alpha), "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual([item["skill"] for item in json.loads(completed.stdout)["skills"]], ["alpha", "Beta", "Eta", "zeta"])
        completed = self.run_icon("--json")
        self.assertEqual(completed.returncode, 2)
        self.assertIn("provide skill directories or --manifest", completed.stderr)

    def test_a_skill_that_cannot_be_normalized_is_an_error(self):
        missing = self.root / "skills" / "missing"
        bare = self.skill("bare", None)
        plain = self.skill("plain", "policy:\n  allow_implicit_invocation: true\n")
        completed = self.run_icon(str(missing), str(bare), str(plain), "--json")
        self.assertEqual(completed.returncode, 1, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertFalse(report["ok"])
        results = {item["skill"]: item for item in report["skills"]}
        self.assertEqual(results["missing"], {"skill": "missing", "changed": [], "errors": [f"Skill folder not found: {missing}"]})
        self.assertEqual(results["bare"], {"skill": "bare", "changed": ["assets/icon.svg"], "errors": ["agents/openai.yaml is required before icon normalization"]})
        self.assertEqual((bare / "assets" / "icon.svg").read_bytes(), CANONICAL_ICON.read_bytes())
        self.assertEqual(results["plain"], {"skill": "plain", "changed": ["assets/icon.svg"], "errors": ["agents/openai.yaml must contain an interface mapping"]})


if __name__ == "__main__":
    unittest.main()
