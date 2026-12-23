from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import register_skill

ROOT_MANIFEST = """version: 1
context:
  instruction_index: .agents/instruction-index.json
  routing_registry: .agents/routing.json
  runtime_profiles: docs/runtime-profiles.md
skill_manifests:
  - .agents/repository/*/manifest.yaml
sync:
  required: true
  lock_file: .agents/skill-sync-lock.json
skill_groups:
  development:
    policy: .agents/development-comment-policy.md
    members:
      - alpha
  review:
    members:
      - beta
skills:
  - name: alpha
    path: .agents/skills/alpha
    status: mirrored-and-git-sync-enabled
  - name: beta
    path: .agents/skills/beta
    status: mirrored-and-git-sync-enabled
"""
EXTENSION = """version: 1
skill_groups:
  development:
    members:
      - gamma
skills:
  - name: gamma
    path: .agents/skills/repositories/Example/gamma
    status: mirrored-and-git-sync-enabled
"""
EXTENSION_PATH = ".agents/repository/Example/manifest.yaml"
INSTRUCTION_FILES = ("README.md", "docs/mutation.md", "docs/runtime-profiles.md", ".agents/development-comment-policy.md")
LIFECYCLE_FILES = (
    ".agents/lifecycle.json",
    ".gitignore",
    "scripts/project_development_state.py",
)


class RegisterSkillTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        for relative in LIFECYCLE_FILES:
            (self.root / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, self.root / relative)
        profiles = json.loads((self.root / ".agents/lifecycle.json").read_text(encoding="utf-8"))["runtimeProfiles"]
        for relative in INSTRUCTION_FILES:
            self.write(relative, "# Fixture\n")
        for skill in (".agents/skills/alpha", ".agents/skills/beta", ".agents/skills/repositories/Example/gamma"):
            self.write(f"{skill}/SKILL.md", f"---\nname: {Path(skill).name}\n---\n")
        self.write(".agents/skills/delta/SKILL.md", "---\nname: delta\ndescription: fixture\n---\n# Delta\n")
        self.write(".agents/manifest.yaml", ROOT_MANIFEST)
        self.write(EXTENSION_PATH, EXTENSION)
        index = {
            "schemaVersion": 2,
            "always": ["README.md"],
            "modes": {"mutation": ["docs/mutation.md"]},
            "runtimeProfiles": {profile: ["docs/runtime-profiles.md"] for profile in profiles},
        }
        self.write(".agents/instruction-index.json", json.dumps(index))
        self.routes = [{"id": "skills", "ownerSkill": "alpha", "claudeEffort": "high"}]
        self.write(".agents/routing.json", json.dumps({"routes": self.routes}))

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def read(self, relative: str) -> str:
        return (self.root / relative).read_text(encoding="utf-8")

    def run_register(self, *arguments: str) -> tuple[int, dict | None, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = register_skill.main([*arguments, "--repository-root", str(self.root)])
        output = stdout.getvalue()
        return code, json.loads(output) if output else None, stderr.getvalue()

    def test_registers_a_development_skill_with_an_eval_set(self):
        code, result, stderr = self.run_register("delta", "--group", "development", "--eval-set", "--no-lock")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(
            self.read(".agents/manifest.yaml"),
            ROOT_MANIFEST.replace("      - alpha\n", "      - alpha\n      - delta\n")
            + "  - name: delta\n    path: .agents/skills/delta\n    status: mirrored-and-git-sync-enabled\n",
        )
        self.assertEqual(
            json.loads(self.read(".agents/skill-evals/delta/evals.json")),
            {"skill": "delta", "version": 1, "trigger": {"should_trigger": [], "should_not_trigger": []}, "tasks": []},
        )
        self.assertEqual(len(result["changes"]), 3)
        self.assertEqual(result["governance"], {"valid": True, "errors": []})
        self.assertEqual(result["lock"], {"status": "skipped"})
        self.assertEqual(result["routes"], [])
        self.assertEqual(len(result["notes"]), 2)
        before = self.read(".agents/manifest.yaml")
        code, result, _ = self.run_register("delta", "--group", "development", "--eval-set", "--no-lock")
        self.assertEqual(code, 0)
        self.assertEqual(result["changes"], [])
        self.assertFalse(result["evalSet"]["created"])
        self.assertEqual(self.read(".agents/manifest.yaml"), before)

    def test_a_member_after_a_comment_is_not_added_twice(self):
        commented = ROOT_MANIFEST.replace("      - alpha\n", "      - alpha\n      # added later\n\n      - delta\n")
        self.write(".agents/manifest.yaml", commented)
        code, result, stderr = self.run_register("delta", "--group", "development", "--no-lock")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(
            self.read(".agents/manifest.yaml"),
            commented + "  - name: delta\n    path: .agents/skills/delta\n    status: mirrored-and-git-sync-enabled\n",
        )
        self.assertEqual(len(result["changes"]), 1)
        trailing = ROOT_MANIFEST.replace("      - beta\n", "      - beta\n      # reviewers\n")
        self.write(".agents/manifest.yaml", trailing)
        self.assertEqual(self.run_register("delta", "--group", "review", "--no-lock")[0], 0)
        self.assertIn("      - beta\n      - delta\n      # reviewers\n", self.read(".agents/manifest.yaml"))

    def test_joins_a_group_of_an_extension_manifest(self):
        self.write(".agents/skills/repositories/Example/delta/SKILL.md", "---\nname: delta\n---\n")
        shutil.rmtree(self.root / ".agents/skills/delta")
        self.routes.append({"id": "delta", "ownerSkill": "delta", "claudeEffort": "low"})
        self.write(".agents/routing.json", json.dumps({"routes": self.routes}))
        code, result, stderr = self.run_register(
            "delta", "--manifest", EXTENSION_PATH, "--path", ".agents/skills/repositories/Example/delta", "--group", "development", "--no-lock"
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(
            self.read(EXTENSION_PATH),
            EXTENSION.replace("      - gamma\n", "      - gamma\n      - delta\n")
            + "  - name: delta\n    path: .agents/skills/repositories/Example/delta\n    status: mirrored-and-git-sync-enabled\n",
        )
        self.assertEqual(self.read(".agents/manifest.yaml"), ROOT_MANIFEST)
        self.assertEqual(result["routes"], ["delta"])
        self.assertEqual(result["notes"], [])

    def test_invalid_input_writes_nothing(self):
        self.write(".agents/skills/Upper/SKILL.md", "---\nname: Upper\n---\n")
        self.write(".agents/skills/mismatch/SKILL.md", "---\nname: other\n---\n")
        cases = {
            "uppercase name": (["Upper"], "lowercase hyphen-case"),
            "frontmatter name": (["mismatch"], "frontmatter name is 'other'"),
            "missing directory": (["epsilon"], "has no SKILL.md"),
            "declared elsewhere": (["gamma", "--path", ".agents/skills/gamma"], "already declared"),
            "unknown manifest": (["delta", "--manifest", ".agents/other.yaml"], "is not .agents/manifest.yaml or one of its extensions"),
            "unknown group": (["delta", "--group", "missing"], "no skill group missing"),
            "outside the skills root": (["delta", "--path", "skills/delta"], "not under .agents/skills/"),
            "skills root itself": (["delta", "--path", ".agents/skills/"], "not under .agents/skills/"),
            "parent segment": (["delta", "--path", ".agents/skills/../outside/delta"], "is unsafe"),
            "empty segment": (["delta", "--path", ".agents/skills//delta"], "is unsafe"),
            "current segment": (["delta", "--path", ".agents/skills/./delta"], "is unsafe"),
            "absolute path": (["delta", "--path", "/.agents/skills/delta"], "is unsafe"),
            "drive": (["delta", "--path", "C:/.agents/skills/delta"], "is unsafe"),
        }
        self.write("skills/delta/SKILL.md", "---\nname: delta\n---\n")
        for label, (arguments, message) in cases.items():
            with self.subTest(label):
                code, result, stderr = self.run_register(*arguments, "--no-lock")
                self.assertEqual((code, result), (2, None))
                self.assertIn(message, stderr)
                self.assertEqual(self.read(".agents/manifest.yaml"), ROOT_MANIFEST)
                self.assertEqual(self.read(EXTENSION_PATH), EXTENSION)
        self.assertFalse((self.root / ".agents/skill-evals").exists())

    def test_dry_run_reports_without_writing(self):
        code, result, _ = self.run_register("delta", "--group", "review", "--eval-set", "--dry-run")
        self.assertEqual(code, 0)
        self.assertTrue(result["dryRun"])
        self.assertEqual(
            result["changes"],
            [
                ".agents/manifest.yaml: skills entry delta at .agents/skills/delta",
                ".agents/manifest.yaml: review member delta",
                ".agents/skill-evals/delta/evals.json: empty eval set",
            ],
        )
        self.assertNotIn("governance", result)
        self.assertEqual(self.read(".agents/manifest.yaml"), ROOT_MANIFEST)
        self.assertFalse((self.root / ".agents/skill-evals").exists())

    def test_crlf_manifest_keeps_its_line_endings(self):
        (self.root / ".agents/manifest.yaml").write_bytes(ROOT_MANIFEST.replace("\n", "\r\n").encode("utf-8"))
        code, _, stderr = self.run_register("delta", "--group", "review", "--no-lock")
        self.assertEqual(code, 0, stderr)
        raw = (self.root / ".agents/manifest.yaml").read_bytes()
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertIn(b"      - beta\r\n      - delta\r\n", raw)

    def test_mixed_line_endings_are_kept_and_an_eval_set_alone_leaves_the_manifest(self):
        lines = ROOT_MANIFEST.split("\n")
        prefix = ("\r\n".join(lines[:3]) + "\r\n").encode("utf-8")
        (self.root / ".agents/manifest.yaml").write_bytes(prefix + "\n".join(lines[3:]).encode("utf-8"))
        code, _, stderr = self.run_register("delta", "--group", "review", "--no-lock")
        self.assertEqual(code, 0, stderr)
        raw = (self.root / ".agents/manifest.yaml").read_bytes()
        self.assertTrue(raw.startswith(prefix))
        self.assertEqual(raw.count(b"\r\n"), 3)
        self.assertIn(b"      - delta\n", raw)
        code, result, stderr = self.run_register("delta", "--eval-set", "--no-lock")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(result["changes"], [".agents/skill-evals/delta/evals.json: empty eval set"])
        self.assertEqual((self.root / ".agents/manifest.yaml").read_bytes(), raw)

    def test_unreadable_lock_output_is_a_failed_lock(self):
        fake = self.root / "fake_sync.py"
        fake.write_text("print('not a report')\n", encoding="utf-8")
        original = register_skill.SYNC_SCRIPT
        register_skill.SYNC_SCRIPT = fake
        try:
            code, result, stderr = self.run_register("delta")
        finally:
            register_skill.SYNC_SCRIPT = original
        self.assertEqual(code, 1, stderr)
        self.assertEqual(result["lock"]["status"], "failed")
        self.assertIn("printed no lock report", result["lock"]["error"])

    def test_an_inconsistent_registry_after_the_edit_exits_1(self):
        self.write(".agents/routing.json", json.dumps({"routes": [{"id": "x", "ownerSkill": "nobody"}]}))
        code, result, _ = self.run_register("delta", "--no-lock")
        self.assertEqual(code, 1)
        self.assertFalse(result["governance"]["valid"])
        self.assertIn("ownerSkill nobody is not a declared skill", result["governance"]["errors"][0])
        self.assertIn("  - name: delta\n", self.read(".agents/manifest.yaml"))

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "the skill-sync lock needs PyYAML")
    def test_regenerates_the_skill_sync_lock(self):
        code, result, stderr = self.run_register("delta")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(result["lock"], {"status": "verified", "skillCount": 4})
        lock = json.loads(self.read(".agents/skill-sync-lock.json"))
        self.assertEqual([entry["name"] for entry in lock["skills"]], ["alpha", "beta", "delta", "gamma"])


if __name__ == "__main__":
    unittest.main()
