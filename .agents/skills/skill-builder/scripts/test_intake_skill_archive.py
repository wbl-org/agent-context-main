from __future__ import annotations

import contextlib
import io
import json
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import intake_skill_archive

SKILL = "---\nname: fixture-skill\ndescription: Build fixtures. Use when a test needs one.\n---\n\n# Fixture\n\nRead [the guide](references/guide.md).\n"
METADATA = 'interface:\n  display_name: "Fixture"\n'


def skill_entries(prefix: str = "fixture-skill/", skill: str = SKILL) -> dict[str, str]:
    return {
        f"{prefix}SKILL.md": skill,
        f"{prefix}agents/openai.yaml": METADATA,
        f"{prefix}references/guide.md": "# Guide\n",
    }


def make_archive(path: Path, entries: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, text in entries.items():
            bundle.writestr(name, text)
    return path


class Listing:
    def __init__(self, infos: list[zipfile.ZipInfo]) -> None:
        self.infos = infos

    def infolist(self) -> list[zipfile.ZipInfo]:
        return self.infos


class IntakeSkillArchiveTests(unittest.TestCase):
    def test_a_single_skill_archive_is_unpacked_validated_and_repackaged(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            entries = {**skill_entries(), "__MACOSX/fixture-skill/._SKILL.md": "fork", "fixture-skill/agents/": ""}
            archive = make_archive(root / "upload.zip", entries)
            code, result = intake_skill_archive.intake(archive, root / "work", root / "out", True)
            self.assertEqual((code, result["status"], result["skill"], result["members"]), (0, "packaged", "fixture-skill", 3), result)
            package = Path(result["package"]["path"])
            self.assertEqual(package, root / "out" / "skill.zip")
            with zipfile.ZipFile(package) as bundle:
                self.assertEqual(sorted(bundle.namelist()), sorted(skill_entries()))

            code, result = intake_skill_archive.intake(archive, root / "validate-only", None, False)
            self.assertEqual((code, result["status"]), (0, "validated"))
            self.assertFalse((root / "validate-only" / "skill.zip").exists())

            flat = make_archive(root / "flat.zip", skill_entries(prefix=""))
            code, result = intake_skill_archive.intake(flat, root / "flat", None, True)
            self.assertEqual((code, result["skill"]), (0, "fixture-skill"), result)
            self.assertEqual(Path(result["package"]["path"]), root / "flat" / "skill.zip")

    def test_unsafe_or_ambiguous_archives_are_blocked(self):
        cases = {
            "two skills": ({**skill_entries(), **skill_entries("other-skill/")}, "more than one skill"),
            "no skill": ({"notes/readme.md": "text"}, "no SKILL.md"),
            "parent path": ({**skill_entries(), "fixture-skill/../escape.txt": "x"}, "unsafe member path"),
            "absolute path": ({**skill_entries(), "/etc/escape.txt": "x"}, "unsafe member path"),
            "drive path": ({**skill_entries(), "C:/escape.txt": "x"}, "unsafe member path"),
            "case collision": ({**skill_entries(), "fixture-skill/references/Guide.md": "x"}, "collide"),
            "folder case collision": ({**skill_entries(), "fixture-skill/References/extra.md": "x"}, "collide"),
            "file and folder collision": ({**skill_entries(), "fixture-skill/Agents": "x"}, "collide"),
            "file before its folder": ({"fixture-skill/references": "x", **skill_entries()}, "collide"),
            "trailing dot": ({**skill_entries(), "fixture-skill/references/guide.md.": "x"}, "unsafe member path"),
            "trailing space": ({**skill_entries(), "fixture-skill/references /other.md": "x"}, "unsafe member path"),
            "outside the skill": ({**skill_entries(), "README.md": "x"}, "outside the skill folder"),
        }
        for label, (entries, expected) in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as scratch:
                root = Path(scratch).resolve()
                archive = make_archive(root / "upload.zip", entries)
                code, result = intake_skill_archive.intake(archive, root / "work", None, True)
                self.assertEqual((code, result["status"]), (1, "blocked"), result)
                self.assertTrue(any(expected in reason for reason in result["reasons"]), result["reasons"])
                self.assertFalse((root / "work").exists())

        link = zipfile.ZipInfo("fixture-skill/link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        locked = zipfile.ZipInfo("fixture-skill/locked.md")
        locked.flag_bits |= 0x1
        with self.assertRaises(intake_skill_archive.Blocked) as caught:
            intake_skill_archive.plan(Listing([zipfile.ZipInfo("fixture-skill/SKILL.md"), link, locked]))
        self.assertEqual(
            caught.exception.reasons,
            ["symbolic link: fixture-skill/link", "encrypted member: fixture-skill/locked.md"],
        )
        with mock.patch.object(intake_skill_archive, "MAX_MEMBERS", 2), self.assertRaises(intake_skill_archive.Blocked):
            intake_skill_archive.plan(Listing([zipfile.ZipInfo(f"s/{index}.md") for index in range(3)]))
        big = zipfile.ZipInfo("fixture-skill/SKILL.md")
        big.file_size = intake_skill_archive.MAX_UNCOMPRESSED_BYTES + 1
        with self.assertRaises(intake_skill_archive.Blocked) as caught:
            intake_skill_archive.plan(Listing([big]))
        self.assertIn("unpacks to", caught.exception.reasons[0])

    def test_an_invalid_skill_is_reported_without_a_package(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            archive = make_archive(root / "upload.zip", skill_entries(skill=SKILL.replace("Build fixtures.", "Compare a > b.")))
            code, result = intake_skill_archive.intake(archive, root / "work", None, True)
            self.assertEqual((code, result["status"]), (1, "invalid"))
            self.assertTrue(any("angle brackets" in error for error in result["errors"]), result["errors"])
            self.assertFalse((root / "work" / "skill.zip").exists())
            self.assertTrue((root / "work" / "fixture-skill" / "SKILL.md").is_file())

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            archive = make_archive(root / "upload.zip", skill_entries())

            def run(*arguments: str) -> tuple[int, dict]:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = intake_skill_archive.main(list(arguments))
                return code, json.loads(output.getvalue())

            code, result = run(str(archive), "--work-dir", str(root / "work"), "--no-package")
            self.assertEqual((code, result["status"], result["warnings"]), (0, "validated", []))
            code, result = run(str(archive), "--work-dir", str(root / "work"))
            self.assertEqual(code, 2)
            self.assertIn("must be empty", result["error"])
            (root / "broken.zip").write_bytes(b"not a zip")
            self.assertEqual(run(str(root / "broken.zip"), "--work-dir", str(root / "other"))[0], 2)
            corrupt = root / "corrupt.zip"
            with zipfile.ZipFile(corrupt, "w", zipfile.ZIP_STORED) as bundle:
                for name, text in skill_entries().items():
                    bundle.writestr(name, text)
            data = corrupt.read_bytes()
            corrupt.write_bytes(data.replace(b"# Guide", b"# Gxide", 1))
            for work in (root / "fresh", root / "empty"):
                with self.subTest(work=work.name):
                    (root / "empty").mkdir(exist_ok=True)
                    code, result = run(str(corrupt), "--work-dir", str(work), "--no-package")
                    self.assertEqual((code, result["status"]), (2, "error"))
                    self.assertNotIn("extractedTo", result)
            self.assertFalse((root / "fresh").exists())
            self.assertEqual(list((root / "empty").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
