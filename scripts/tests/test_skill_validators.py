from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import yaml
from scripts.tests.support import load_module

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = ROOT / ".agents" / "skills"
VALIDATOR_PATHS = {
    "skill-builder": SKILLS_ROOT / "skill-builder" / "scripts" / "quick_validate.py",
    "skill-updater": SKILLS_ROOT / "skill-updater" / "scripts" / "quick_validate.py",
}


VALIDATORS = {
    owner: load_module(f"quick_validate_{owner.replace('-', '_')}", path)
    for owner, path in VALIDATOR_PATHS.items()
}
REFERENCE_VALIDATOR = VALIDATORS["skill-builder"]


def write_skill(base: Path, name: str, description: str, *, bom: bool = False) -> Path:
    skill = base / name
    (skill / "agents").mkdir(parents=True)
    text = f"---\nname: {name}\ndescription: {description}\n---\n\n# Fixture\n\nBody.\n"
    (skill / "SKILL.md").write_text(("\ufeff" if bom else "") + text, encoding="utf-8")
    (skill / "agents" / "openai.yaml").write_text(
        'interface:\n  display_name: "Fixture"\n', encoding="utf-8"
    )
    return skill


def manifest_skill_paths() -> list[Path]:
    manifests = [
        ROOT / ".agents" / "manifest.yaml",
        *sorted((ROOT / ".agents" / "repository").glob("*/manifest.yaml")),
    ]
    paths: list[Path] = []
    for manifest in manifests:
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        paths.extend(ROOT / entry["path"] for entry in data.get("skills", []))
    return paths


class SkillValidatorFrontmatterTests(unittest.TestCase):
    def assert_each_validator(self, skill: Path, valid: bool, fragment: str | None = None) -> None:
        for owner, validator in VALIDATORS.items():
            with self.subTest(validator=owner):
                ok, message = validator.validate_skill(skill)
                self.assertEqual(ok, valid, message)
                if fragment is not None:
                    self.assertIn(fragment, message)

    def test_well_formed_skill_is_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = write_skill(Path(tmp), "fixture-skill", "Build fixtures. Use when a test needs one.")
            self.assert_each_validator(skill, True)

    def test_a_link_out_of_the_skill_is_refused_and_not_entered(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "outside"
            outside.mkdir()
            (outside / "SKILL.md").write_text("not this skill\n", encoding="utf-8")
            skill = write_skill(Path(tmp), "fixture-skill", "Build fixtures. Use when a test needs one.")
            link = skill / "assets"
            if sys.platform == "win32":
                import _winapi

                _winapi.CreateJunction(str(outside), str(link))
                self.assertFalse(link.is_symlink())
            else:
                link.symlink_to(outside, target_is_directory=True)
            self.assert_each_validator(skill, False, "Symlinks and junctions are not allowed in packaged skills: assets")
            for validator in VALIDATORS.values():
                _, message = validator.validate_skill(skill)
                self.assertNotIn("exactly one root SKILL.md", message)
                self.assertEqual(set(validator.walk_files(skill)), {skill / "SKILL.md", skill / "agents" / "openai.yaml", link})

    def test_byte_order_mark_is_reported_by_cause(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = write_skill(
                Path(tmp), "fixture-skill", "Build fixtures. Use when a test needs one.", bom=True
            )
            self.assert_each_validator(skill, False, "byte-order mark")
            for validator in VALIDATORS.values():
                _, message = validator.validate_skill(skill)
                self.assertNotIn("must start with valid YAML frontmatter", message)

    def test_angle_brackets_in_description_are_rejected(self):
        for description in (
            "Generate Example_Setup<Name> procedures. Use when a page needs a menu entry.",
            "Compare values a > b. Use when sorting.",
        ):
            with self.subTest(description=description), tempfile.TemporaryDirectory() as tmp:
                skill = write_skill(Path(tmp), "fixture-skill", description)
                self.assert_each_validator(skill, False, "angle brackets")

    def test_reserved_words_in_name_are_rejected(self):
        for name in ("claude-helper", "anthropic-tools"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                skill = write_skill(Path(tmp), name, "Help with fixtures. Use when a test needs one.")
                self.assert_each_validator(skill, False, "reserved word")

    def test_long_reference_without_contents_is_warned(self):
        body = "\n".join(f"Line {index}." for index in range(101))
        cases = {
            "without contents": ("# Guide\n\n## First\n\n" + body + "\n", True),
            "with contents": ("# Guide\n\n## Contents\n\n- First\n\n## First\n\n" + body + "\n", False),
            "contents after a section": ("# Guide\n\n## First\n\n## Contents\n\n- First\n\n" + body + "\n", True),
            "contents only in a code fence": ("# Guide\n\n```\n## Contents\n```\n\n## First\n\n" + body + "\n", True),
            "short": ("# Guide\n\n## First\n\nOne line.\n", False),
        }
        for label, (text, warned) in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                skill = write_skill(Path(tmp), "fixture-skill", "Build fixtures. Use when a test needs one.")
                (skill / "references").mkdir()
                (skill / "references" / "guide.md").write_text(text, encoding="utf-8")
                for owner, validator in VALIDATORS.items():
                    with self.subTest(validator=owner):
                        ok, message = validator.validate_skill(skill)
                        self.assertTrue(ok, message)
                        self.assertEqual("references/guide.md has" in message, warned, message)

    def test_skill_md_over_the_size_cap_is_rejected(self):
        for owner, validator in VALIDATORS.items():
            limit = validator.SKILL_MD_MAX_BYTES
            self.assertEqual(limit, 20000)
            for label, padding, valid in (("at the cap", 0, True), ("over the cap", 1, False)):
                with self.subTest(validator=owner, case=label), tempfile.TemporaryDirectory() as tmp:
                    skill = write_skill(Path(tmp), "fixture-skill", "Build fixtures. Use when a test needs one.")
                    path = skill / "SKILL.md"
                    current = path.read_bytes().replace(b"\r\n", b"\n")
                    path.write_bytes(current + b"x" * (limit - len(current) + padding))
                    ok, message = validator.validate_skill(skill)
                    self.assertEqual(ok, valid, message)
                    self.assertEqual("bytes; the maximum is" in message, not valid, message)

    def test_reference_not_reached_from_the_skill_is_warned(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = write_skill(Path(tmp), "fixture-skill", "Build fixtures. Use when a test needs one.")
            text = (skill / "SKILL.md").read_text(encoding="utf-8")
            (skill / "SKILL.md").write_text(text + "\nRead [the guide](references/guide.md).\n", encoding="utf-8")
            (skill / "references").mkdir()
            (skill / "references" / "guide.md").write_text("# Guide\n\nThen read `detail.md`.\n", encoding="utf-8")
            (skill / "references" / "detail.md").write_text("# Detail\n\nSee `deeper.md`.\n", encoding="utf-8")
            (skill / "references" / "deeper.md").write_text("# Deeper\n", encoding="utf-8")
            (skill / "references" / "orphan.md").write_text("# Orphan\n", encoding="utf-8")
            for owner, validator in VALIDATORS.items():
                with self.subTest(validator=owner):
                    self.assertEqual(
                        [warning.split(" ", 1)[0] for warning in validator.reference_reachability_warnings(skill)],
                        ["references/deeper.md", "references/orphan.md"],
                    )
                    ok, message = validator.validate_skill(skill)
                    self.assertTrue(ok, message)
                    self.assertIn("references/orphan.md is not reached", message)
                    self.assertNotIn("references/detail.md is not reached", message)


class SkillValidatorCommandLineTests(unittest.TestCase):
    def run_validator(self, validator, *arguments: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            code = validator.main(list(arguments))
        return code, output.getvalue()

    def test_manifest_skills_are_validated_with_json_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skills = root / ".agents" / "skills"
            write_skill(skills, "good-skill", "Build fixtures. Use when a test needs one.")
            write_skill(skills, "bad-skill", "Compare a > b. Use when sorting.")
            extension = root / ".agents" / "repository" / "Extra" / "manifest.yaml"
            extension.parent.mkdir(parents=True)
            extension.write_text(
                "skills:\n  - name: bad-skill\n    path: .agents/skills/bad-skill\n", encoding="utf-8"
            )
            manifest = root / ".agents" / "manifest.yaml"
            manifest.write_text(
                "skill_manifests:\n  - .agents/repository/*/manifest.yaml\n"
                "skills:\n  - name: good-skill\n    path: .agents/skills/good-skill\n",
                encoding="utf-8",
            )
            for owner, validator in VALIDATORS.items():
                with self.subTest(validator=owner):
                    code, output = self.run_validator(validator, "--manifest", str(manifest), "--json")
                    result = json.loads(output)
                    self.assertEqual((code, result["valid"]), (1, False))
                    self.assertEqual([skill["skill"] for skill in result["skills"]], ["good-skill", "bad-skill"])
                    self.assertEqual([skill["valid"] for skill in result["skills"]], [True, False])
                    self.assertIn("angle brackets", result["skills"][1]["errors"][0])
                    code, output = self.run_validator(validator, str(skills / "good-skill"))
                    self.assertEqual((code, output.strip()), (0, "Skill is valid."))
                    code, output = self.run_validator(validator, "--manifest", str(manifest))
                    self.assertEqual(code, 1)
                    self.assertTrue(output.startswith("good-skill: Skill is valid.\nbad-skill: Validation failed:"), output)

    def test_unusable_arguments_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / ".agents" / "manifest.yaml"
            manifest.parent.mkdir()
            outside = Path(tmp).parent.as_posix()
            unsafe = {
                "skills:\n  - name: escape\n    path: ../outside\n": "Unsafe manifest skill path",
                "skills:\n  - name: escape\n    path: '/outside/skill'\n": "Unsafe manifest skill path",
                "skills:\n  - name: escape\n    path: '\\outside\\skill'\n": "Unsafe manifest skill path",
                f"skills:\n  - name: escape\n    path: '{outside}'\n": "Unsafe manifest skill path",
                "skill_manifests:\n  - '/outside/*.yaml'\n": "Unsafe skill_manifests pattern",
            }
            for owner, validator in VALIDATORS.items():
                with self.subTest(validator=owner):
                    self.assertEqual(self.run_validator(validator)[0], 2)
                    for text, message in unsafe.items():
                        manifest.write_text(text, encoding="utf-8")
                        code, output = self.run_validator(validator, "--manifest", str(manifest), "--json")
                        self.assertEqual(code, 2, text)
                        self.assertIn(message, json.loads(output)["error"])
                    self.assertEqual(self.run_validator(validator, "--manifest", str(Path(tmp) / "missing.yaml"))[0], 2)


class SkillScriptCopyTests(unittest.TestCase):
    def test_skill_updater_scripts_match_skill_builder(self):
        for script in ("quick_validate.py", "package_skill.py"):
            with self.subTest(script=script):
                builder = (SKILLS_ROOT / "skill-builder" / "scripts" / script).read_bytes()
                updater = (SKILLS_ROOT / "skill-updater" / "scripts" / script).read_bytes()
                self.assertEqual(
                    builder.replace(b"\r\n", b"\n"), updater.replace(b"\r\n", b"\n")
                )


class StandaloneSkillPackagingTests(unittest.TestCase):
    def test_each_skill_can_validate_and_package_without_its_sibling(self):
        for owner in VALIDATOR_PATHS:
            with self.subTest(skill=owner), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                skill = root / owner
                shutil.copytree(SKILLS_ROOT / owner, skill, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                output = root / "output"
                for script, arguments in (
                    ("quick_validate.py", [str(skill)]),
                    ("package_skill.py", [str(skill), str(output)]),
                ):
                    result = subprocess.run(
                        [sys.executable, "-B", str(skill / "scripts" / script), *arguments],
                        cwd=root,
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                with zipfile.ZipFile(output / "skill.zip") as archive:
                    for script in ("quick_validate.py", "package_skill.py"):
                        self.assertEqual(
                            archive.read(f"{owner}/scripts/{script}"),
                            (skill / "scripts" / script).read_bytes(),
                        )
                    self.assertEqual({name.split("/")[0] for name in archive.namelist()}, {owner})


class ManifestSkillFrontmatterTests(unittest.TestCase):
    def test_manifest_skills_satisfy_upload_frontmatter_rules(self):
        paths = manifest_skill_paths()
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(skill=path.name):
                raw = (path / "SKILL.md").read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
                match = REFERENCE_VALIDATOR.FRONTMATTER_RE.match(raw.decode("utf-8"))
                self.assertIsNotNone(match)
                frontmatter = yaml.safe_load(match.group(1))
                self.assertNotRegex(frontmatter["description"], "[<>]")
                for word in REFERENCE_VALIDATOR.RESERVED_NAME_WORDS:
                    self.assertNotIn(word, frontmatter["name"])


class ManifestSkillReferenceContentsTests(unittest.TestCase):
    def test_long_manifest_skill_references_have_contents(self):
        for path in manifest_skill_paths():
            with self.subTest(skill=path.name):
                self.assertEqual(REFERENCE_VALIDATOR.reference_contents_warnings(path), [])


class SkillEvalSetTests(unittest.TestCase):
    def test_eval_sets_are_well_formed_for_manifest_skills(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import skill_eval

        names = {path.name for path in manifest_skill_paths()}
        eval_sets = sorted((ROOT / ".agents" / "skill-evals").glob("*/evals.json"))
        self.assertTrue(eval_sets)
        for eval_set in eval_sets:
            with self.subTest(eval_set=eval_set.parent.name):
                data = json.loads(eval_set.read_text(encoding="utf-8"))
                self.assertEqual(skill_eval.check(eval_set, data, names), ([], []))

    def test_every_manifest_skill_has_an_eval_set(self):
        evals = ROOT / ".agents" / "skill-evals"
        missing = sorted(path.name for path in manifest_skill_paths() if not (evals / path.name / "evals.json").is_file())
        self.assertEqual(missing, [], "add a trigger eval set for each manifest skill")

    def test_every_replay_task_belongs_to_its_set(self):
        for task in sorted((ROOT / ".agents" / "skill-evals").glob("*/replay/*/task.json")):
            with self.subTest(task=f"{task.parents[2].name}/{task.parent.name}"):
                data = json.loads(task.read_text(encoding="utf-8"))
                self.assertEqual((data.get("id"), data.get("skill")), (task.parent.name, task.parents[2].name))
                self.assertTrue((task.parents[2] / "evals.json").is_file())
                self.assertTrue((task.parent / "check.py").is_file())

    def test_every_replay_check_fails_on_its_untouched_fixture(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import skill_eval_bench

        for task in sorted((ROOT / ".agents" / "skill-evals").glob("*/replay/*/task.json")):
            with self.subTest(task=f"{task.parents[2].name}/{task.parent.name}"), tempfile.TemporaryDirectory() as temporary:
                workspace = Path(temporary) / "repo"
                base = skill_eval_bench.build_fixture(ROOT, task.parent, workspace, [])
                output = Path(temporary) / "agent-output.md"
                output.write_text("", encoding="utf-8")
                verdict = skill_eval_bench.run_check(task.parent, workspace, output, base)
                self.assertIsNone(verdict["error"])
                self.assertFalse(verdict["passed"])


if __name__ == "__main__":
    unittest.main()
