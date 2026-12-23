from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from scripts.tests.support import load_module


ROOT = Path(__file__).resolve().parents[2]


skill_sync = load_module("verify_skill_sync_runtime", ROOT / "scripts" / "verify_skill_sync.py")


class RuntimeCompatibilityTests(unittest.TestCase):
    def make_repo(self, base: Path) -> Path:
        repo = base / "repo"
        alpha = (
            repo
            / ".agents"
            / "skills"
            / "repositories"
            / "fixture__repository"
            / "alpha"
        )
        beta = repo / ".agents" / "skills" / "beta"
        alpha.mkdir(parents=True)
        beta.mkdir(parents=True)
        (alpha / "SKILL.md").write_text("alpha\n", encoding="utf-8")
        (beta / "SKILL.md").write_text("beta\n", encoding="utf-8")
        (repo / ".agents" / "manifest.yaml").write_text(
            "version: 1\n"
            "sync:\n"
            "  lock_file: .agents/skill-sync-lock.json\n"
            "  digest_algorithm: sha256-tree-v1\n"
            "skills:\n"
            "  - name: alpha\n"
            "    path: .agents/skills/repositories/fixture__repository/alpha\n"
            "    status: mirrored-and-git-sync-enabled\n"
            "  - name: beta\n"
            "    path: .agents/skills/beta\n"
            "    status: mirrored-and-git-sync-enabled\n",
            encoding="utf-8",
        )
        return repo

    def alpha_source(self, repo: Path) -> Path:
        return (
            repo
            / ".agents"
            / "skills"
            / "repositories"
            / "fixture__repository"
            / "alpha"
        )

    def make_flat_runtime(self, repo: Path, root: Path) -> None:
        shutil.copytree(self.alpha_source(repo), root / "alpha")
        shutil.copytree(repo / ".agents" / "skills" / "beta", root / "beta")

    def run_sync(self, repo: Path, *arguments: str, code: int = 0) -> dict:
        completed = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "verify_skill_sync.py"), "--repository-root", str(repo), "--write-lock", *arguments],
            capture_output=True,
            check=False,
        )
        self.assertEqual(completed.returncode, code, completed.stderr.decode())
        return json.loads(completed.stdout)

    def test_summary_reports_clean_and_mixed_root_results(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            repo = self.make_repo(base)
            other = base / "other"
            self.make_flat_runtime(repo, other)
            full = self.run_sync(repo, "--compare-root", str(other))
            summary = self.run_sync(repo, "--compare-root", str(other), "--summary")
            self.assertEqual(summary, {
                **full,
                "comparison": [],
                "comparisonSummary": {"matched": 2, "drift": 0, "missing": 0, "omittedMatches": 2},
            })
            (other / "alpha" / "SKILL.md").write_text("changed\n", encoding="utf-8")
            full = self.run_sync(repo, "--compare-root", str(other), code=2)
            summary = self.run_sync(repo, "--compare-root", str(other), "--summary", code=2)
            self.assertEqual(summary["comparison"], [full["comparison"][0]])
            self.assertEqual(summary["comparisonSummary"], {"matched": 1, "drift": 1, "missing": 0, "omittedMatches": 1})
            shutil.rmtree(other / "beta")
            full = self.run_sync(repo, "--compare-root", str(other), code=2)
            summary = self.run_sync(repo, "--compare-root", str(other), "--summary", code=2)
            self.assertEqual(summary["comparison"], full["comparison"])
            self.assertEqual(summary["comparisonSummary"], {"matched": 0, "drift": 1, "missing": 1, "omittedMatches": 0})

    def test_runtime_ui_normalization_is_non_blocking(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            alpha = self.alpha_source(repo)
            (alpha / "agents").mkdir()
            (alpha / "agents" / "openai.yaml").write_text(
                "interface:\n"
                "  display_name: Alpha Skill\n"
                "  short_description: Alpha runtime comparison example.\n"
                "  default_prompt: Use $alpha for this example.\n"
                "policy:\n"
                "  products: [chatgpt, codex]\n"
                "  allow_implicit_invocation: true\n",
                encoding="utf-8",
            )

            other = Path(temporary) / "other"
            other.mkdir()
            self.make_flat_runtime(repo, other)
            other_alpha = other / "alpha"
            (other_alpha / "assets").mkdir()
            (other_alpha / "assets" / "icon.svg").write_text("<svg/>\n", encoding="utf-8")
            (other_alpha / "agents" / "openai.yaml").write_text(
                "interface:\n"
                "  display_name: Alpha Skill\n"
                "  short_description: Alpha runtime comparison example.\n"
                "  default_prompt: Use $alpha for this example.\n"
                "  icon_small: assets/icon.svg\n"
                "  icon_large: assets/icon.svg\n"
                "policy:\n"
                "  products:\n"
                "  - chatgpt\n"
                "  - codex\n"
                "  allow_implicit_invocation: true\n",
                encoding="utf-8",
            )

            _, entries = skill_sync.parse_manifest(repo / ".agents" / "manifest.yaml")
            result = skill_sync.compare_root(entries, repo, other)
            alpha_result = next(item for item in result if item["name"] == "alpha")
            self.assertEqual(alpha_result["status"], "match")
            self.assertEqual(alpha_result["blockingDifferentPaths"], [])
            self.assertEqual(
                alpha_result["uiDifferentPaths"],
                ["agents/openai.yaml", "assets/icon.svg"],
            )

            lock_path = repo / ".agents" / "skill-sync-lock.json"
            lock_path.write_bytes(
                skill_sync.canonical_json(
                    skill_sync.build_lock(repo, repo / ".agents" / "manifest.yaml")
                )
            )
            completed = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "verify_skill_sync.py"),
                    "--repository-root",
                    str(repo),
                    "--compare-root",
                    str(other),
                    "--skill",
                    "alpha",
                ],
                capture_output=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr.decode())
            payload = json.loads(completed.stdout)
            self.assertEqual(payload["comparisonStatus"], "match")
            self.assertEqual(payload["comparison"][0]["status"], "match")
            self.assertEqual(
                payload["comparison"][0]["uiDifferentPaths"],
                ["agents/openai.yaml", "assets/icon.svg"],
            )
            summary = self.run_sync(repo, "--compare-root", str(other), "--skill", "alpha", "--summary")
            self.assertEqual(summary["comparison"], payload["comparison"])
            self.assertEqual(summary["comparisonStatus"], "match")
            self.assertEqual(summary["comparisonSummary"], {"matched": 1, "drift": 0, "missing": 0, "omittedMatches": 0})

    def test_operational_metadata_drift_remains_blocking(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            alpha = self.alpha_source(repo)
            (alpha / "agents").mkdir()
            source = (
                "interface:\n"
                "  display_name: Alpha Skill\n"
                "  default_prompt: Use $alpha for this example.\n"
                "policy:\n"
                "  allow_implicit_invocation: true\n"
            )
            (alpha / "agents" / "openai.yaml").write_text(source, encoding="utf-8")

            other = Path(temporary) / "other"
            other.mkdir()
            self.make_flat_runtime(repo, other)
            (other / "alpha" / "agents" / "openai.yaml").write_text(
                source.replace(
                    "allow_implicit_invocation: true",
                    "allow_implicit_invocation: false",
                ),
                encoding="utf-8",
            )

            _, entries = skill_sync.parse_manifest(repo / ".agents" / "manifest.yaml")
            result = skill_sync.compare_root(entries, repo, other)
            alpha_result = next(item for item in result if item["name"] == "alpha")
            self.assertEqual(alpha_result["status"], "drift")
            self.assertEqual(alpha_result["blockingDifferentPaths"], ["agents/openai.yaml"])
            self.assertEqual(alpha_result["uiDifferentPaths"], [])

    def make_claude_upload_fixture(self, base: Path) -> tuple[Path, Path]:
        repo = self.make_repo(base)
        alpha = self.alpha_source(repo)
        (alpha / "agents").mkdir()
        (alpha / "agents" / "openai.yaml").write_text(
            "interface:\n"
            "  display_name: Alpha Skill\n"
            "policy:\n"
            "  allow_implicit_invocation: true\n",
            encoding="utf-8",
        )
        (alpha / "assets").mkdir()
        (alpha / "assets" / "orphan.png").write_bytes(b"\x89PNG orphan")
        (alpha / "assets" / "diagram.svg").write_text("<svg/>\n", encoding="utf-8")
        (alpha / "SKILL.md").write_text("alpha\nSee assets/diagram.svg.\n", encoding="utf-8")

        other = base / "claude-ai"
        other.mkdir()
        self.make_flat_runtime(repo, other)
        shutil.rmtree(other / "alpha" / "agents")
        (other / "alpha" / "assets" / "orphan.png").unlink()
        return repo, other

    def test_claude_local_profile_ignores_openai_metadata_and_orphan_assets(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo, other = self.make_claude_upload_fixture(Path(temporary))

            _, entries = skill_sync.parse_manifest(repo / ".agents" / "manifest.yaml")
            default_result = skill_sync.compare_root(entries, repo, other)
            claude_result = skill_sync.compare_root(entries, repo, other, "claude-local")

            default_alpha = next(item for item in default_result if item["name"] == "alpha")
            claude_alpha = next(item for item in claude_result if item["name"] == "alpha")
            self.assertEqual(default_alpha["status"], "drift")
            self.assertEqual(claude_alpha["status"], "match")
            self.assertEqual(claude_alpha["blockingDifferentPaths"], [])
            self.assertEqual(
                claude_alpha["runtimeIgnoredPaths"],
                ["agents/openai.yaml", "assets/orphan.png"],
            )

    def test_claude_local_profile_keeps_referenced_asset_drift_blocking(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo, other = self.make_claude_upload_fixture(Path(temporary))
            (other / "alpha" / "assets" / "diagram.svg").unlink()
            (other / "beta" / "SKILL.md").write_text("beta changed\n", encoding="utf-8")

            _, entries = skill_sync.parse_manifest(repo / ".agents" / "manifest.yaml")
            result = skill_sync.compare_root(entries, repo, other, "claude-local")

            alpha_result = next(item for item in result if item["name"] == "alpha")
            beta_result = next(item for item in result if item["name"] == "beta")
            self.assertEqual(alpha_result["status"], "drift")
            self.assertEqual(alpha_result["blockingDifferentPaths"], ["assets/diagram.svg"])
            self.assertEqual(beta_result["status"], "drift")
            self.assertEqual(beta_result["blockingDifferentPaths"], ["SKILL.md"])

    def test_claude_local_profile_cli_reports_runtime_profile(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo, other = self.make_claude_upload_fixture(Path(temporary))
            lock_path = repo / ".agents" / "skill-sync-lock.json"
            lock_path.write_bytes(
                skill_sync.canonical_json(
                    skill_sync.build_lock(repo, repo / ".agents" / "manifest.yaml")
                )
            )
            completed = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "verify_skill_sync.py"),
                    "--repository-root",
                    str(repo),
                    "--compare-root",
                    str(other),
                    "--runtime-profile",
                    "claude-local",
                ],
                capture_output=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr.decode())
            payload = json.loads(completed.stdout)
            self.assertEqual(payload["runtimeProfile"], "claude-local")
            self.assertEqual(payload["comparisonStatus"], "match")
            summary = self.run_sync(repo, "--compare-root", str(other), "--runtime-profile", "claude-local", "--summary")
            self.assertEqual(summary["runtimeProfile"], "claude-local")
            self.assertEqual(summary["comparisonStatus"], "match")
            self.assertEqual(summary["comparison"], [payload["comparison"][0]])
            self.assertEqual(summary["comparison"][0]["runtimeIgnoredPaths"], ["agents/openai.yaml", "assets/orphan.png"])
            self.assertEqual(summary["comparisonSummary"], {"matched": 2, "drift": 0, "missing": 0, "omittedMatches": 1})


if __name__ == "__main__":
    unittest.main()
