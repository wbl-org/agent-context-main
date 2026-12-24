from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from scripts.tests.support import load_module


ROOT = Path(__file__).resolve().parents[2]


def windows_short_path(path: Path) -> Path | None:
    if os.name != "nt":
        return None
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetShortPathNameW(os.fspath(path), buffer, len(buffer))
    if length == 0 or length >= len(buffer):
        return None
    return Path(buffer.value)


skill_sync = load_module("verify_skill_sync", ROOT / "scripts" / "verify_skill_sync.py")
state_projection = load_module(
    "project_development_state",
    ROOT / "scripts" / "project_development_state.py",
)


class SkillSyncTests(unittest.TestCase):
    def make_repo(self, base: Path, *, nested_alpha: bool = False) -> Path:
        repo = base / "repo"
        alpha_relative = (
            Path("repositories") / "fixture__repository" / "alpha"
            if nested_alpha
            else Path("alpha")
        )
        (repo / ".agents" / "skills" / alpha_relative).mkdir(parents=True)
        (repo / ".agents" / "skills" / "beta").mkdir(parents=True)
        (repo / ".agents" / "skills" / alpha_relative / "SKILL.md").write_text("alpha\n")
        (repo / ".agents" / "skills" / alpha_relative / "references.md").write_text("ref\n")
        (repo / ".agents" / "skills" / "beta" / "SKILL.md").write_text("beta\n")
        (repo / ".agents" / "manifest.yaml").write_text(
            "version: 1\n"
            "sync:\n"
            "  lock_file: .agents/skill-sync-lock.json\n"
            "  digest_algorithm: sha256-tree-v1\n"
            "skills:\n"
            "  - name: alpha\n"
            f"    path: .agents/skills/{alpha_relative.as_posix()}\n"
            "    status: mirrored-and-git-sync-enabled\n"
            "  - name: beta\n"
            "    path: .agents/skills/beta\n"
            "    status: mirrored-and-git-sync-enabled\n",
            encoding="utf-8",
        )
        return repo

    def test_nested_manifest_source_is_allowed_and_preserved_in_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary), nested_alpha=True)
            result = skill_sync.build_lock(repo, repo / ".agents" / "manifest.yaml")
            alpha = next(item for item in result["skills"] if item["name"] == "alpha")
            self.assertEqual(
                alpha["path"],
                ".agents/skills/repositories/fixture__repository/alpha",
            )
            self.assertEqual(alpha["fileCount"], 2)
            self.assertEqual(
                skill_sync.canonical_json(result),
                skill_sync.canonical_json(
                    skill_sync.build_lock(repo, repo / ".agents" / "manifest.yaml")
                ),
            )

    def test_manifest_extensions_preserve_complete_skill_discovery(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            extension = repo / ".agents" / "repository" / "fixture" / "manifest.yaml"
            extension.parent.mkdir(parents=True)
            extension.write_text(
                "version: 1\n"
                "skills:\n"
                "  - name: alpha\n"
                "    path: .agents/skills/alpha\n"
                "    status: mirrored-and-git-sync-enabled\n",
                encoding="utf-8",
            )
            (repo / ".agents" / "manifest.yaml").write_text(
                "version: 1\n"
                "sync:\n"
                "  lock_file: .agents/skill-sync-lock.json\n"
                "  digest_algorithm: sha256-tree-v1\n"
                "skill_manifests:\n"
                "  - .agents/repository/*/manifest.yaml\n"
                "skills:\n"
                "  - name: beta\n"
                "    path: .agents/skills/beta\n"
                "    status: mirrored-and-git-sync-enabled\n",
                encoding="utf-8",
            )

            result = skill_sync.build_lock(repo, repo / ".agents" / "manifest.yaml")

            self.assertEqual(
                [entry["name"] for entry in result["skills"]],
                ["alpha", "beta"],
            )

    def test_optional_manifest_extension_glob_may_match_no_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            manifest = repo / ".agents" / "manifest.yaml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    "skills:\n",
                    "skill_manifests:\n"
                    "  - .agents/repository/*/manifest.yaml\n"
                    "skills:\n",
                ),
                encoding="utf-8",
            )

            result = skill_sync.build_lock(repo, manifest)

            self.assertEqual(
                [entry["name"] for entry in result["skills"]],
                ["alpha", "beta"],
            )

    def test_manifest_extensions_reject_duplicate_skill_names(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            extension = repo / ".agents" / "repository" / "fixture" / "manifest.yaml"
            extension.parent.mkdir(parents=True)
            extension.write_text(
                "version: 1\n"
                "skills:\n"
                "  - name: alpha\n"
                "    path: .agents/skills/beta\n"
                "    status: mirrored-and-git-sync-enabled\n",
                encoding="utf-8",
            )
            manifest = repo / ".agents" / "manifest.yaml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    "skills:\n",
                    "skill_manifests:\n"
                    "  - .agents/repository/*/manifest.yaml\n"
                    "skills:\n",
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                skill_sync.VerificationError,
                "Duplicate skill name: alpha",
            ):
                skill_sync.build_lock(repo, manifest)

    def test_lock_generation_is_deterministic_and_detects_drift(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            manifest = repo / ".agents" / "manifest.yaml"
            lock = repo / ".agents" / "skill-sync-lock.json"
            expected = skill_sync.build_lock(repo, manifest)
            first = skill_sync.canonical_json(expected)
            lock.write_bytes(first)
            second = skill_sync.canonical_json(skill_sync.build_lock(repo, manifest))
            self.assertEqual(first, second)
            skill_sync.verify_lock(expected, lock)
            lock.write_bytes(first.replace(b"\n", b"\r\n"))
            self.assertEqual(
                skill_sync.verify_lock(expected, lock),
                skill_sync.hashlib.sha256(first).hexdigest(),
            )
            (repo / ".agents" / "skills" / "alpha" / "SKILL.md").write_text("changed\n")
            with self.assertRaises(skill_sync.VerificationError):
                skill_sync.verify_lock(skill_sync.build_lock(repo, manifest), lock)

    def test_lock_uses_git_clean_bytes_for_crlf_worktree(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            subprocess.run(
                ["git", "-C", repo, "init"],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                ["git", "-C", repo, "config", "core.autocrlf", "true"],
                check=True,
            )
            subprocess.run(["git", "-C", repo, "add", "."], check=True)
            alpha = repo / ".agents" / "skills" / "alpha"
            (alpha / "SKILL.md").write_bytes(b"alpha\r\n")
            (alpha / "references.md").write_bytes(b"ref\r\n")
            indexed_files = {
                name: subprocess.check_output(
                    [
                        "git",
                        "-C",
                        repo,
                        "show",
                        f":.agents/skills/alpha/{name}",
                    ]
                )
                for name in ("SKILL.md", "references.md")
            }

            result = skill_sync.build_lock(repo, repo / ".agents" / "manifest.yaml")

            alpha_lock = next(
                entry for entry in result["skills"] if entry["name"] == "alpha"
            )
            self.assertEqual(indexed_files["SKILL.md"], b"alpha\n")
            self.assertEqual(
                alpha_lock["digest"],
                skill_sync.tree_digest(
                    {
                        name: skill_sync.hashlib.sha256(content).hexdigest()
                        for name, content in indexed_files.items()
                    }
                ),
            )

    def test_lock_hashes_every_skill_through_one_git_batch(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            extra_names = ("gamma", "delta", "epsilon")
            for name in extra_names:
                skill = repo / ".agents" / "skills" / name
                skill.mkdir()
                (skill / "SKILL.md").write_bytes(f"{name}\r\n".encode("ascii"))
                (skill / "notes.md").write_bytes(b"notes\n")
            manifest = repo / ".agents" / "manifest.yaml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8")
                + "".join(
                    f"  - name: {name}\n"
                    f"    path: .agents/skills/{name}\n"
                    "    status: mirrored-and-git-sync-enabled\n"
                    for name in extra_names
                ),
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", repo, "init"], check=True, capture_output=True)
            subprocess.run(["git", "-C", repo, "config", "core.autocrlf", "true"], check=True)
            subprocess.run(["git", "-C", repo, "add", "."], check=True, capture_output=True)

            with mock.patch.object(
                skill_sync,
                "run_bounded",
                wraps=skill_sync.run_bounded,
            ) as run:
                result = skill_sync.build_lock(repo, manifest)

            self.assertEqual(run.call_count, 3)
            self.assertEqual(len(result["skills"]), 5)
            for entry in result["skills"]:
                with self.subTest(skill=entry["name"]):
                    individual = skill_sync.git_clean_inventories(repo, [repo / entry["path"]])[0]
                    self.assertEqual(entry["digest"], skill_sync.tree_digest(individual))
                    self.assertEqual(entry["fileCount"], len(individual))

    def test_lock_reads_git_paths_as_utf8_under_a_legacy_code_page(self):
        for directory, name in (("dépôt", "notes.md"), ("repo", "flèche→.md")):
            with self.subTest(directory=directory, name=name), tempfile.TemporaryDirectory() as temporary:
                repo = self.make_repo(Path(temporary) / directory)
                alpha = repo / ".agents" / "skills" / "alpha"
                (alpha / "SKILL.md").write_bytes(b"alpha\r\n")
                (alpha / name).write_bytes(b"note\r\n")
                subprocess.run(["git", "-C", repo, "init"], check=True, capture_output=True)
                subprocess.run(["git", "-C", repo, "config", "core.autocrlf", "true"], check=True)

                with (
                    mock.patch("locale.getencoding", return_value="cp1252"),
                    mock.patch("locale.getpreferredencoding", return_value="cp1252"),
                    mock.patch.object(subprocess, "_text_encoding", return_value="cp1252"),
                    mock.patch.object(skill_sync, "run_bounded", wraps=skill_sync.run_bounded) as run,
                ):
                    result = skill_sync.build_lock(repo, repo / ".agents" / "manifest.yaml")

                self.assertEqual(
                    [call.args[0][3:] for call in run.call_args_list],
                    [["rev-parse", "--show-toplevel"], ["rev-parse", "--show-object-format"], ["hash-object", "--stdin-paths"]],
                )
                self.assertIn(f".agents/skills/alpha/{name}\n", run.call_args_list[-1].kwargs["input_data"])
                alpha_lock = next(entry for entry in result["skills"] if entry["name"] == "alpha")
                clean = {"SKILL.md": b"alpha\n", "references.md": b"ref\n", name: b"note\n"}
                self.assertEqual(
                    alpha_lock["digest"],
                    skill_sync.tree_digest({path: skill_sync.hashlib.sha256(content).hexdigest() for path, content in clean.items()}),
                )

    def test_lock_reports_git_object_format_probe_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary)).resolve()
            manifest = repo / ".agents" / "manifest.yaml"
            discovery = ["git", "-C", str(repo), "rev-parse", "--show-toplevel"]
            probe = ["git", "-C", str(repo), "rev-parse", "--show-object-format"]
            diagnostic = "fatal: unsupported repository extension"
            for stderr, expected_suffix in ((f"{diagnostic}\n", f": {diagnostic}"), ("", "")):
                with (
                    mock.patch.object(
                        skill_sync,
                        "run_bounded",
                        side_effect=[
                            subprocess.CompletedProcess(discovery, 0, f"{repo}\n", ""),
                            subprocess.CompletedProcess(probe, 128, "", stderr),
                        ],
                    ) as run,
                    self.subTest(stderr=stderr),
                ):
                    with self.assertRaises(skill_sync.VerificationError) as failure:
                        skill_sync.build_lock(repo, manifest)

                    self.assertEqual(
                        [call.args[0] for call in run.call_args_list], [discovery, probe]
                    )
                    self.assertEqual(
                        str(failure.exception),
                        "Unable to resolve the Git object format for skill locking "
                        f"(git rev-parse --show-object-format exited with 128){expected_suffix}",
                    )

    def test_lock_accepts_non_canonical_repository_root_for_git_worktree(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            subprocess.run(
                ["git", "-C", repo, "init"],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                ["git", "-C", repo, "config", "core.autocrlf", "true"],
                check=True,
            )
            subprocess.run(["git", "-C", repo, "add", "."], check=True)
            (repo / ".agents" / "skills" / "alpha" / "SKILL.md").write_bytes(b"alpha\r\n")
            canonical = repo.resolve()
            alias = repo / ".agents" / ".."

            result = skill_sync.build_lock(alias, alias / ".agents" / "manifest.yaml")

            self.assertEqual(
                result,
                skill_sync.build_lock(canonical, canonical / ".agents" / "manifest.yaml"),
            )
            alpha_lock = next(
                entry for entry in result["skills"] if entry["name"] == "alpha"
            )
            self.assertEqual(
                alpha_lock["digest"],
                skill_sync.tree_digest(
                    {
                        "SKILL.md": skill_sync.hashlib.sha256(b"alpha\n").hexdigest(),
                        "references.md": skill_sync.hashlib.sha256(b"ref\n").hexdigest(),
                    }
                ),
            )

    @unittest.skipUnless(os.name == "nt", "8.3 short names exist only on Windows")
    def test_lock_accepts_short_name_repository_root_for_git_worktree(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary) / "long-directory-name")
            subprocess.run(
                ["git", "-C", repo, "init"],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                ["git", "-C", repo, "config", "core.autocrlf", "true"],
                check=True,
            )
            subprocess.run(["git", "-C", repo, "add", "."], check=True)
            (repo / ".agents" / "skills" / "alpha" / "SKILL.md").write_bytes(b"alpha\r\n")
            canonical = repo.resolve()
            short = windows_short_path(canonical)
            if short is None or os.fspath(short).casefold() == os.fspath(canonical).casefold():
                self.skipTest("8.3 short-name generation is unavailable on this volume")

            result = skill_sync.build_lock(short, short / ".agents" / "manifest.yaml")

            self.assertEqual(
                result,
                skill_sync.build_lock(canonical, canonical / ".agents" / "manifest.yaml"),
            )
            alpha_lock = next(
                entry for entry in result["skills"] if entry["name"] == "alpha"
            )
            self.assertEqual(
                alpha_lock["digest"],
                skill_sync.tree_digest(
                    {
                        "SKILL.md": skill_sync.hashlib.sha256(b"alpha\n").hexdigest(),
                        "references.md": skill_sync.hashlib.sha256(b"ref\n").hexdigest(),
                    }
                ),
            )

    def test_unlisted_skill_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            (repo / ".agents" / "skills" / "extra").mkdir()
            (repo / ".agents" / "skills" / "extra" / "SKILL.md").write_text("extra\n")
            with self.assertRaises(skill_sync.VerificationError):
                skill_sync.build_lock(repo, repo / ".agents" / "manifest.yaml")

    def test_unlisted_nested_skill_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary), nested_alpha=True)
            extra = (
                repo
                / ".agents"
                / "skills"
                / "repositories"
                / "fixture__repository"
                / "extra"
            )
            extra.mkdir()
            (extra / "SKILL.md").write_text("extra\n")
            with self.assertRaisesRegex(
                skill_sync.VerificationError,
                "Unlisted skill directories containing SKILL.md",
            ):
                skill_sync.build_lock(repo, repo / ".agents" / "manifest.yaml")

    def test_unsafe_nested_manifest_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            manifest = repo / ".agents" / "manifest.yaml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    ".agents/skills/alpha",
                    ".agents/skills/repositories/../alpha",
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                skill_sync.VerificationError,
                "Manifest skill path is unsafe",
            ):
                skill_sync.build_lock(repo, manifest)

    def test_reparse_like_structural_entry_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = self.make_repo(root)
            target = root / "linked-target"
            target.mkdir()
            link = repo / ".agents" / "skills" / "linked-container"
            if os.name == "nt":
                result = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", os.fspath(link), os.fspath(target)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if result.returncode != 0:
                    self.skipTest(f"directory junction unavailable: {result.stderr.strip()}")
            else:
                link.symlink_to(target, target_is_directory=True)
            try:
                with self.assertRaisesRegex(
                    skill_sync.VerificationError,
                    "Symbolic links and reparse points are not allowed",
                ):
                    skill_sync.build_lock(repo, repo / ".agents" / "manifest.yaml")
            finally:
                if link.is_symlink():
                    link.unlink()
                elif link.exists():
                    os.rmdir(link)

    def test_compare_root_reports_exact_different_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            other = Path(temporary) / "other"
            (other / "alpha").mkdir(parents=True)
            (other / "beta").mkdir(parents=True)
            (other / "alpha" / "SKILL.md").write_text("different\n")
            (other / "alpha" / "references.md").write_text("ref\n")
            (other / "beta" / "SKILL.md").write_text("beta\n")
            _, entries = skill_sync.parse_manifest(repo / ".agents" / "manifest.yaml")
            result = skill_sync.compare_root(entries, repo, other)
            alpha = next(item for item in result if item["name"] == "alpha")
            beta = next(item for item in result if item["name"] == "beta")
            self.assertEqual(alpha["status"], "drift")
            self.assertEqual(alpha["differentPaths"], ["SKILL.md"])
            self.assertEqual(beta["status"], "match")

    def write_bytecode_caches(self, skill: Path) -> None:
        cache = skill / "scripts" / "__pycache__"
        cache.mkdir(parents=True)
        (cache / "tool.cpython-314.pyc").write_bytes(b"\x00bytecode")
        (cache / "tool.cpython-314.opt-1.pyc").write_bytes(b"\x00optimized")
        (skill / "legacy.pyc").write_bytes(b"\x00legacy")
        (skill / "legacy.pyo").write_bytes(b"\x00legacy-optimized")

    def test_lock_ignores_python_bytecode_caches_written_after_locking(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            subprocess.run(["git", "-C", repo, "init"], check=True, capture_output=True)
            subprocess.run(["git", "-C", repo, "add", "."], check=True, capture_output=True)
            manifest = repo / ".agents" / "manifest.yaml"
            lock = repo / ".agents" / "skill-sync-lock.json"
            expected = skill_sync.build_lock(repo, manifest)
            lock.write_bytes(skill_sync.canonical_json(expected))
            alpha = repo / ".agents" / "skills" / "alpha"

            self.write_bytecode_caches(alpha)
            with_caches = skill_sync.build_lock(repo, manifest)

            self.assertEqual(with_caches, expected)
            skill_sync.verify_lock(with_caches, lock)
            verifier = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    os.fspath(ROOT / "scripts" / "verify_skill_sync.py"),
                    "--repository-root",
                    os.fspath(repo),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(verifier.returncode, 0, verifier.stderr)
            (alpha / "scripts" / "tool.py").write_text("print('tool')\n")
            with self.assertRaises(skill_sync.VerificationError):
                skill_sync.verify_lock(skill_sync.build_lock(repo, manifest), lock)

    def test_compare_root_ignores_python_bytecode_caches_on_either_side(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            other = Path(temporary) / "other"
            (other / "alpha").mkdir(parents=True)
            (other / "beta").mkdir(parents=True)
            (other / "alpha" / "SKILL.md").write_text("alpha\n")
            (other / "alpha" / "references.md").write_text("ref\n")
            (other / "beta" / "SKILL.md").write_text("beta\n")
            self.write_bytecode_caches(repo / ".agents" / "skills" / "alpha")
            self.write_bytecode_caches(other / "beta")
            _, entries = skill_sync.parse_manifest(repo / ".agents" / "manifest.yaml")

            result = skill_sync.compare_root(entries, repo, other)

            self.assertEqual([item["status"] for item in result], ["match", "match"])
            self.assertEqual([item["differentPaths"] for item in result], [[], []])

    def test_compare_root_rejects_link_named_like_a_bytecode_cache(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = self.make_repo(root)
            other = root / "other"
            (other / "alpha").mkdir(parents=True)
            (other / "beta").mkdir(parents=True)
            (other / "alpha" / "SKILL.md").write_text("alpha\n")
            (other / "alpha" / "references.md").write_text("ref\n")
            (other / "beta" / "SKILL.md").write_text("beta\n")
            target = root / "linked-target"
            target.mkdir()
            link = other / "alpha" / "__pycache__"
            if os.name == "nt":
                result = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", os.fspath(link), os.fspath(target)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if result.returncode != 0:
                    self.skipTest(f"directory junction unavailable: {result.stderr.strip()}")
            else:
                link.symlink_to(target, target_is_directory=True)
            _, entries = skill_sync.parse_manifest(repo / ".agents" / "manifest.yaml")
            try:
                with self.assertRaisesRegex(
                    skill_sync.VerificationError,
                    "Symbolic links and reparse points are not allowed",
                ):
                    skill_sync.compare_root(entries, repo, other)
            finally:
                if link.is_symlink():
                    link.unlink()
                elif link.exists():
                    os.rmdir(link)


class DevelopmentStateProjectionTests(unittest.TestCase):
    def add_run(self, target: Path, filename: str, data: dict) -> Path:
        runs = target / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        path = runs / filename
        path.write_text(json.dumps(data) + "\n", encoding="utf-8")
        return path

    def projection(self, target: Path) -> dict:
        return state_projection.build_projection(state_projection.load_runs(target / "runs"))

    def test_unsafe_run_id_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "target"
            self.add_run(
                target,
                "unsafe.json",
                {
                    "runId": "20260101T000000Z-/../../victim",
                    "result": "completed",
                    "target": {"repository": "owner/repo", "branch": "main"},
                },
            )
            with self.assertRaises(state_projection.ProjectionError):
                self.projection(target)

    def test_run_id_must_match_the_agent_run_ref_grammar(self):
        too_long = "20260101T000000Z-" + "a" * 112
        for run_id in ("20260101T000000Z-a:b", "20260101T000000+0000-a", too_long):
            with self.subTest(run_id=run_id), tempfile.TemporaryDirectory() as temporary:
                target = Path(temporary) / "target"
                self.add_run(
                    target,
                    "run.json",
                    {
                        "runId": run_id,
                        "completedAt": "2026-01-01T00:00:00Z",
                        "result": "completed",
                        "target": {"repository": "owner/repo", "branch": "main"},
                    },
                )
                with self.assertRaises(state_projection.ProjectionError):
                    self.projection(target)

    def test_current_run_id_shape_remains_supported(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "target"
            run_id = "20260817T182200Z-p2-review-corrections"
            self.add_run(
                target,
                "current.json",
                {
                    "runId": run_id,
                    "result": "completed",
                    "target": {"repository": "owner/repo", "branch": "main"},
                },
            )
            self.assertEqual(self.projection(target)["latest"]["runId"], run_id)

    def test_legacy_run_without_completed_at_uses_run_id_timestamp(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "target"
            self.add_run(
                target,
                "legacy.json",
                {
                    "runId": "20260727T105602-0400-legacy",
                    "result": "completed",
                    "target": {"repository": "owner/repo", "branch": "main"},
                },
            )
            projection = self.projection(target)
            self.assertEqual(projection["latest"]["repositoryStatus"], "repository-complete")
            self.assertIsNone(projection["latest"]["completedAt"])

    def test_ambiguous_v2_result_projects_legacy_unknown(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "target"
            self.add_run(
                target,
                "p1.json",
                {
                    "schemaVersion": 2,
                    "runId": "20260817T151600Z-p1-process-simplification",
                    "completedAt": "2026-08-17T15:16:00Z",
                    "result": "implemented-validation-limited",
                    "target": {"repository": "owner/repo", "branch": "main"},
                },
            )
            self.assertEqual(self.projection(target)["latest"]["repositoryStatus"], "legacy-unknown")

    def test_p1_v2_completed_result_remains_repository_complete(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "target"
            self.add_run(
                target,
                "p1.json",
                {
                    "schemaVersion": 2,
                    "runId": "20260817T155725Z-p1-archive-recovery",
                    "completedAt": "2026-08-17T15:57:25Z",
                    "result": "completed",
                    "target": {"repository": "owner/repo", "branch": "main"},
                },
            )
            self.assertEqual(self.projection(target)["latest"]["repositoryStatus"], "repository-complete")

    def test_v3_requires_valid_explicit_repository_status(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            for index, status in enumerate((None, "legacy-unknown", "invalid")):
                target = base / f"target-{index}"
                data = {
                    "schemaVersion": 3,
                    "runId": f"20260817T18220{index}Z-v3",
                    "completedAt": f"2026-08-17T18:22:0{index}Z",
                    "result": "completed",
                    "target": {"repository": "owner/repo", "branch": "main"},
                }
                if status is not None:
                    data["repositoryStatus"] = status
                self.add_run(target, "v3.json", data)
                with self.subTest(status=status):
                    with self.assertRaises(state_projection.ProjectionError):
                        state_projection.load_runs(target / "runs")

    def test_v3_valid_explicit_repository_status_is_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "target"
            self.add_run(
                target,
                "v3.json",
                {
                    "schemaVersion": 3,
                    "runId": "20260817T182205Z-v3",
                    "completedAt": "2026-08-17T18:22:05Z",
                    "result": "completed",
                    "repositoryStatus": "partial",
                    "target": {"repository": "owner/repo", "branch": "main"},
                },
            )
            self.assertEqual(self.projection(target)["latest"]["repositoryStatus"], "partial")

    def test_explicit_output_writes_projection_outside_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "target"
            self.add_run(
                target,
                "v3.json",
                {
                    "schemaVersion": 3,
                    "runId": "20260817T182206Z-v3",
                    "completedAt": "2026-08-17T18:22:06Z",
                    "result": "completed",
                    "repositoryStatus": "repository-complete",
                    "target": {"repository": "owner/repo", "branch": "main"},
                },
            )
            output = root / "derived" / "state.json"
            script = ROOT / "scripts" / "project_development_state.py"
            write = subprocess.run(
                [sys.executable, os.fspath(script), os.fspath(target), "--write", "--output", os.fspath(output)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(write.returncode, 0, write.stderr)
            self.assertTrue(output.is_file())
            self.assertFalse((target / "state.json").exists())
            check = subprocess.run(
                [sys.executable, os.fspath(script), os.fspath(target), "--check", "--output", os.fspath(output)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(check.returncode, 0, check.stderr)

    def test_materialize_root_writes_every_target_projection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "logs" / "Development"
            targets = [root / "owner__one" / "branches" / "main", root / "owner__two" / "pr-1"]
            for index, target in enumerate(targets):
                self.add_run(
                    target,
                    "v3.json",
                    {
                        "schemaVersion": 3,
                        "runId": f"20260817T18221{index}Z-v3",
                        "completedAt": f"2026-08-17T18:22:1{index}Z",
                        "result": "completed",
                        "repositoryStatus": "repository-complete",
                        "target": {"repository": f"owner/repo-{index}", "branch": "main"},
                    },
                )
            self.assertEqual(state_projection.materialize_root(root), 2)
            first = {target: (target / "state.json").read_bytes() for target in targets}
            self.assertEqual(state_projection.materialize_root(root), 2)
            for target in targets:
                state = target / "state.json"
                self.assertTrue(state.is_file())
                self.assertEqual(state.read_text(encoding="utf-8"), state_projection.render_target(target))
                self.assertEqual(state.read_bytes(), first[target])

    def test_materialize_root_cli_writes_every_target_projection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "logs" / "Development"
            target = root / "owner__one" / "branches" / "main"
            self.add_run(
                target,
                "v3.json",
                {
                    "schemaVersion": 3,
                    "runId": "20260817T182212Z-v3",
                    "completedAt": "2026-08-17T18:22:12Z",
                    "result": "completed",
                    "repositoryStatus": "repository-complete",
                    "target": {"repository": "owner/repo", "branch": "main"},
                },
            )
            script = ROOT / "scripts" / "project_development_state.py"
            result = subprocess.run(
                [sys.executable, os.fspath(script), "--materialize-root", os.fspath(root)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Materialized 1 development state projections.", result.stdout)
            self.assertTrue((target / "state.json").is_file())

    def test_materialize_root_rejects_empty_development_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaisesRegex(state_projection.ProjectionError, "No immutable development run directories"):
                state_projection.materialize_root(root)


class DerivedStateContractTests(unittest.TestCase):
    def test_development_state_is_ignored_in_source_repository(self):
        ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("logs/Development/**/state.json", ignore.splitlines())


if __name__ == "__main__":
    unittest.main()
