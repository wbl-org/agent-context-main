from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
REGISTER = ROOT / "claude-mods" / "shell-guard" / "hooks" / "register.ts"


def git(folder: Path, *arguments: str, text: str | None = None) -> str:
    completed = subprocess.run(
        ["git", "-c", "core.symlinks=true", *arguments], cwd=folder, input=text, capture_output=True, text=True, check=True
    )
    return completed.stdout.strip()


class ShellGuardLinksTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = REGISTER.read_text(encoding="utf-8")
        lines = source.split("const LINKS = [\n", 1)[1].split("].join", 1)[0]
        cls.probe = "\n".join(ast.literal_eval(line.strip().removesuffix(",")) for line in lines.splitlines() if line.strip())

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.outside = self.base / "outside"
        self.outside.mkdir()
        self.worktree = self.base / "wt"
        self.worktree.mkdir()
        git(self.worktree, "init", "-q", "-b", "main")
        for key, value in (("user.name", "t"), ("user.email", "t@example.invalid"), ("commit.gpgsign", "false")):
            git(self.worktree, "config", key, value)
        (self.worktree / "a.txt").write_text("a\n", encoding="utf-8")
        git(self.worktree, "add", "a.txt")

    def track_symlink(self, name: str) -> None:
        blob = git(self.worktree, "hash-object", "-w", "--stdin", text=str(self.outside))
        git(self.worktree, "update-index", "--add", "--cacheinfo", f"120000,{blob},{name}")

    def link(self, name: str) -> Path:
        path = self.worktree / name
        try:
            os.symlink(self.outside, path, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"cannot create a symbolic link here: {error}")
        return path

    def links(self, folder: Path | None = None) -> list[str]:
        completed = subprocess.run(
            [sys.executable, "-c", self.probe, "20", str(folder or self.worktree)],
            capture_output=True, text=True, check=True, timeout=30,
        )
        report = json.loads(completed.stdout)
        return sorted(Path(path).relative_to(folder or self.worktree).as_posix() for path in next(iter(report.values()))["links"])

    def test_an_untracked_outside_symbolic_link_is_listed(self):
        self.link("node_modules")
        self.assertEqual(["node_modules"], self.links())

    def test_a_tracked_outside_symbolic_link_is_left_out_and_an_untracked_one_beside_it_is_not(self):
        self.track_symlink("shared")
        self.link("shared")
        self.link("node_modules")
        self.assertEqual(["node_modules"], self.links())

    def test_a_tracked_symbolic_link_in_a_subfolder_is_left_out(self):
        (self.worktree / "src").mkdir()
        self.track_symlink("src/shared")
        self.link("src/shared")
        self.assertEqual([], self.links())

    @unittest.skipIf(os.name == "nt", "Windows refuses these names in a worktree")
    def test_a_name_that_looks_like_a_pathspec_is_matched_literally(self):
        for name in (":(top)x", "a*b", "[x]", "-dash", "é space"):
            self.track_symlink(name)
            self.link(name)
        self.assertEqual([], self.links())

    def test_a_link_is_listed_when_git_cannot_answer(self):
        plain = self.base / "plain"
        plain.mkdir()
        try:
            os.symlink(self.outside, plain / "shared", target_is_directory=True)
        except OSError as error:
            self.skipTest(f"cannot create a symbolic link here: {error}")
        self.assertEqual(["shared"], self.links(plain))

    @unittest.skipUnless(os.name == "nt", "NTFS junctions exist on Windows only")
    def test_a_junction_is_listed_even_at_a_tracked_path(self):
        self.track_symlink("shared")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(self.worktree / "shared"), str(self.outside)], capture_output=True, check=True)
        self.assertEqual(["shared"], self.links())

    def test_a_link_to_a_folder_inside_the_worktree_is_not_listed(self):
        (self.worktree / "real").mkdir()
        try:
            os.symlink(self.worktree / "real", self.worktree / "alias", target_is_directory=True)
        except OSError as error:
            self.skipTest(f"cannot create a symbolic link here: {error}")
        self.assertEqual([], self.links())


if __name__ == "__main__":
    unittest.main()
