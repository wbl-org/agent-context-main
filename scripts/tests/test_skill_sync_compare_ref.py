from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "verify_skill_sync.py"


def git(repository: Path, *arguments: str) -> str:
    completed = subprocess.run(["git", "-C", str(repository), *arguments], capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise AssertionError(f"git {' '.join(arguments)} failed: {completed.stderr}")
    return completed.stdout


class CompareRefTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name).resolve()
        self.repo = self.base / "repo"
        for name in ("alpha", "alpha-extra"):
            skill = self.repo / ".agents" / "skills" / name
            (skill / "references").mkdir(parents=True)
            (skill / "SKILL.md").write_bytes(f"---\nname: {name}\n---\n".encode())
            (skill / "references" / "guide.md").write_bytes(b"one\ntwo\n")
        (self.repo / ".agents" / "manifest.yaml").write_text(
            "version: 1\n"
            "sync:\n"
            "  lock_file: .agents/skill-sync-lock.json\n"
            "skills:\n"
            "  - name: alpha\n"
            "    path: .agents/skills/alpha\n"
            "    status: mirrored-and-git-sync-enabled\n"
            "  - name: alpha-extra\n"
            "    path: .agents/skills/alpha-extra\n"
            "    status: mirrored-and-git-sync-enabled\n",
            encoding="utf-8",
        )
        git(self.base, "init", "-q", str(self.repo))
        for key, value in (("user.name", "WBLD4A"), ("user.email", "fixture@example.invalid"), ("core.autocrlf", "false")):
            git(self.repo, "config", key, value)
        self.run_sync("--write-lock")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "chore: fixture")

    def tearDown(self):
        self.temporary.cleanup()

    def run_sync(self, *arguments: str, code: int = 0) -> dict:
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--repository-root", str(self.repo), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(completed.returncode, code, completed.stderr)
        return json.loads(completed.stdout) if completed.stdout else {"stderr": completed.stderr}

    def test_committed_skills_match_even_with_crlf_line_endings(self):
        git(self.repo, "config", "core.autocrlf", "true")
        guide = self.repo / ".agents" / "skills" / "alpha" / "references" / "guide.md"
        guide.write_bytes(b"one\r\ntwo\r\n")
        result = self.run_sync("--compare-ref", "HEAD")
        self.assertEqual(result["comparisonStatus"], "match")
        self.assertEqual(result["comparisonCommit"], git(self.repo, "rev-parse", "HEAD").strip())
        self.assertEqual([item["name"] for item in result["comparison"]], ["alpha", "alpha-extra"])
        alpha = result["comparison"][0]
        self.assertEqual(
            (alpha["status"], alpha["fileCount"], alpha["missingAtRef"], alpha["extraAtRef"], alpha["changedPaths"]),
            ("match", 2, [], [], []),
        )

    def test_changed_new_and_stale_files_are_drift(self):
        skill = self.repo / ".agents" / "skills" / "alpha"
        (skill / "SKILL.md").write_bytes(b"---\nname: alpha\n---\nchanged\n")
        (skill / "references" / "guide.md").unlink()
        (skill / "scripts").mkdir()
        (skill / "scripts" / "tool.py").write_bytes(b"print('tool')\n")
        result = self.run_sync("--write-lock", "--compare-ref", "HEAD", "--skill", "alpha", code=2)
        self.assertEqual(result["comparisonStatus"], "drift")
        self.assertEqual(result["comparisonSkillCount"], 1)
        alpha = result["comparison"][0]
        self.assertEqual(alpha["status"], "drift")
        self.assertEqual(alpha["changedPaths"], ["SKILL.md"])
        self.assertEqual(alpha["missingAtRef"], ["scripts/tool.py"])
        self.assertEqual(alpha["extraAtRef"], ["references/guide.md"])
        self.assertEqual(self.run_sync("--compare-ref", "HEAD", "--allow-drift")["comparisonStatus"], "drift")

    def test_a_source_outside_the_repository_is_compared_by_skill_name(self):
        source = self.base / "source"
        shutil.copytree(self.repo / ".agents" / "skills" / "alpha", source / "alpha")
        result = self.run_sync("--compare-ref", "HEAD", "--source-root", str(source), "--skill", "alpha")
        self.assertEqual(result["comparison"][0]["source"], str(source / "alpha"))
        self.assertEqual(result["comparisonStatus"], "match")
        (source / "alpha" / "notes.md").write_bytes(b"new\n")
        self.assertEqual(
            self.run_sync("--compare-ref", "HEAD", "--source-root", str(source), "--skill", "alpha", code=2)["comparison"][0]["missingAtRef"],
            ["notes.md"],
        )
        (source / "alpha" / "notes.md").unlink()
        git(self.repo, "rm", "-q", "-r", ".agents/skills/alpha")
        git(self.repo, "commit", "-q", "-m", "chore: remove alpha")
        shutil.copytree(source / "alpha", self.repo / ".agents" / "skills" / "alpha")
        self.assertEqual(self.run_sync("--compare-ref", "HEAD", "--skill", "alpha", code=2)["comparison"][0]["status"], "missing")

    def test_summary_omits_clean_ref_matches_and_saves_full_report(self):
        full_report = self.base / "full.json"
        summary_report = self.base / "summary" / "full.json"
        full = self.run_sync("--compare-ref", "HEAD", "--comparison-report", str(full_report))
        summary = self.run_sync("--compare-ref", "HEAD", "--summary", "--comparison-report", str(summary_report))
        self.assertNotIn("comparisonSummary", full)
        self.assertEqual(len(full["comparison"]), 2)
        self.assertEqual(summary_report.read_bytes(), full_report.read_bytes())
        self.assertEqual(json.loads(summary_report.read_bytes()), full)
        self.assertEqual(summary, {
            **full,
            "comparison": [],
            "comparisonSummary": {"matched": 2, "drift": 0, "missing": 0, "omittedMatches": 2},
        })
        selected = self.run_sync("--compare-ref", "HEAD", "--skill", "alpha", "--summary")
        self.assertEqual(selected["comparisonSkillCount"], 1)
        self.assertEqual(selected["comparison"], [])
        self.assertEqual(selected["comparisonSummary"], {"matched": 1, "drift": 0, "missing": 0, "omittedMatches": 1})

    def test_summary_preserves_ref_drift_missing_and_allow_drift(self):
        alpha = self.repo / ".agents" / "skills" / "alpha"
        (alpha / "SKILL.md").write_bytes(b"changed\n")
        (alpha / "references" / "guide.md").unlink()
        (alpha / "new.md").write_bytes(b"new\n")
        git(self.repo, "rm", "--cached", "-q", "-r", ".agents/skills/alpha-extra")
        git(self.repo, "commit", "-q", "-m", "chore: remove committed skill")
        full = self.run_sync("--write-lock", "--compare-ref", "HEAD", code=2)
        report = self.base / "drift.json"
        summary = self.run_sync("--compare-ref", "HEAD", "--summary", "--comparison-report", str(report), code=2)
        self.assertEqual(summary["comparison"], full["comparison"])
        self.assertEqual(json.loads(report.read_bytes()), full)
        self.assertEqual(summary["comparisonStatus"], "drift")
        self.assertEqual(summary["comparisonSummary"], {"matched": 0, "drift": 1, "missing": 1, "omittedMatches": 0})
        self.assertEqual(self.run_sync("--compare-ref", "HEAD", "--summary", "--allow-drift"), summary)

    def test_summary_preserves_lock_only_output_and_errors(self):
        self.assertEqual(self.run_sync("--summary"), self.run_sync())
        for arguments in (("--compare-ref", "no-such-ref"), ("--compare-ref", "HEAD", "--skill", "gamma")):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.run_sync(*arguments, "--summary", code=1), self.run_sync(*arguments, code=1))
        (self.repo / ".agents" / "skill-sync-lock.json").write_text("{}\n", encoding="utf-8")
        self.assertEqual(self.run_sync("--compare-ref", "HEAD", "--summary", code=1), self.run_sync("--compare-ref", "HEAD", code=1))

    def test_unusable_selections_fail_with_exit_1(self):
        for arguments, message in (
            (("--compare-ref", "no-such-ref"), "Unknown Git ref: no-such-ref"),
            (("--source-root", str(self.base)), "--source-root requires --compare-ref"),
            (("--compare-ref", "HEAD", "--compare-root", str(self.base)), "cannot be combined"),
            (("--compare-ref", "HEAD", "--skill", "gamma"), "Unknown manifest skill name(s): gamma"),
            (("--compare-ref", "HEAD", "--source-root", str(self.base / "missing"), "--skill", "alpha"), "Skill directory does not exist"),
        ):
            with self.subTest(arguments=arguments):
                self.assertIn(message, self.run_sync(*arguments, code=1)["stderr"])

    def test_a_lock_or_manifest_outside_the_repository_is_refused_before_anything_is_written(self):
        outside_lock = self.base / "outside-lock.json"
        outside_manifest = self.base / "outside-manifest.yaml"
        outside_manifest.write_bytes((self.repo / ".agents" / "manifest.yaml").read_bytes())
        lock = self.repo / ".agents" / "skill-sync-lock.json"
        before = lock.read_bytes()
        (self.repo / ".agents" / "skills" / "alpha" / "SKILL.md").write_bytes(b"---\nname: alpha\n---\nchanged\n")
        for arguments, message in (
            (("--lock-file", "../outside-lock.json"), "The lock file must be inside the repository"),
            (("--manifest", "../outside-manifest.yaml"), "The manifest must be inside the repository"),
        ):
            with self.subTest(arguments=arguments):
                self.assertIn(message, self.run_sync("--write-lock", *arguments, code=1)["stderr"])
                self.assertFalse(outside_lock.exists())
                self.assertEqual(lock.read_bytes(), before)

    def test_unusable_selections_leave_the_lock_unwritten(self):
        lock = self.repo / ".agents" / "skill-sync-lock.json"
        before = lock.read_bytes()
        (self.repo / ".agents" / "skills" / "alpha" / "SKILL.md").write_bytes(b"---\nname: alpha\n---\nchanged\n")
        for arguments, message in (
            (("--skill", "alpha"), "--skill requires --compare-root or --compare-ref"),
            (("--compare-ref", "HEAD", "--skill", "gamma"), "Unknown manifest skill name(s): gamma"),
        ):
            with self.subTest(arguments=arguments):
                self.assertIn(message, self.run_sync("--write-lock", *arguments, code=1)["stderr"])
                self.assertEqual(lock.read_bytes(), before)
        self.run_sync("--write-lock")
        self.assertNotEqual(lock.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
