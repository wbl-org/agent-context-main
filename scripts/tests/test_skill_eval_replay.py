from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import skill_eval_replay


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class ChangedPathsTests(unittest.TestCase):
    def test_tracked_and_untracked_paths_with_special_names_come_back_verbatim(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            git(root, "init", "-q")
            git(root, "config", "user.name", "WBLD4A")
            git(root, "config", "user.email", "test@example.invalid")
            git(root, "config", "core.autocrlf", "false")
            (root / "résumé.md").write_text("one\n", encoding="utf-8")
            (root / "plain.md").write_text("one\n", encoding="utf-8")
            git(root, "add", "--all")
            git(root, "commit", "-q", "-m", "base")
            (root / "résumé.md").write_text("two\n", encoding="utf-8")
            (root / " leading space.md").write_text("new\n", encoding="utf-8")
            (root / "naïve.md").write_text("new\n", encoding="utf-8")

            self.assertEqual(
                skill_eval_replay.changed_paths(root, "HEAD"),
                [" leading space.md", "naïve.md", "résumé.md"],
            )


if __name__ == "__main__":
    unittest.main()
