from __future__ import annotations

import ast
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
REGISTER = ROOT / "claude-mods" / "shell-guard" / "hooks" / "register.ts"


class ShellGuardPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = REGISTER.read_text(encoding="utf-8")
        lines = source.split("const PAGE = [\n", 1)[1].split("].join", 1)[0]
        cls.probe = "\n".join(ast.literal_eval(line.strip().removesuffix(",")) for line in lines.splitlines() if line.strip())

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "fixture.txt"

    def page(self, offset):
        completed = subprocess.run(
            [sys.executable, "-c", self.probe, str(self.path), str(offset), "8000", "150"],
            capture_output=True, text=True, check=True, timeout=5,
        )
        return json.loads(completed.stdout)

    def test_exact_byte_budget_and_oversized_line(self):
        self.path.write_bytes(b"x" * 7983 + b"\n" + b"y" * 7984 + b"\n")
        self.assertEqual(self.page(1), {"limit": 1, "more": True})
        self.assertEqual(self.page(2), {"limit": 0, "more": True})

    def test_multibyte_wide_pages_have_no_gaps(self):
        lines = [f"{i:04d}:".encode() + ("é" * 500).encode() + b"\n" for i in range(24)]
        lines[-1] = lines[-1].removesuffix(b"\n")
        self.path.write_bytes(b"".join(lines))
        offset, collected = 1, []
        while offset <= len(lines):
            page = self.page(offset)
            self.assertGreater(page["limit"], 0)
            self.assertLessEqual(page["limit"], 150)
            selected = lines[offset - 1:offset - 1 + page["limit"]]
            self.assertLessEqual(sum(len(line) + 16 for line in selected), 8000)
            collected.extend(selected)
            offset += page["limit"]
            self.assertEqual(page["more"], offset <= len(lines))
        self.assertEqual(collected, lines)
        self.assertEqual(self.page(offset), {"limit": 0, "more": False})

    def test_line_cap_and_nonzero_offset(self):
        self.path.write_bytes(b"a\n" * 151)
        self.assertEqual(self.page(1), {"limit": 150, "more": True})
        self.assertEqual(self.page(151), {"limit": 1, "more": False})
        self.assertEqual(self.page(152), {"limit": 0, "more": False})

    def test_prefix_scan_work_is_bounded_without_stale_offsets(self):
        self.path.write_bytes(b"a\n" * (4 * 1024 * 1024) + b"last\n")
        self.assertEqual(self.page(4 * 1024 * 1024 + 1), {"limit": 1, "more": False})
        self.assertEqual(self.page(4 * 1024 * 1024 + 2), {"limit": 0, "more": True, "scanLimited": True})
        self.path.write_bytes(b"a\nlast\n")
        self.assertEqual(self.page(2), {"limit": 1, "more": False})

    def test_offset_across_multiple_blocks_and_long_line(self):
        self.path.write_bytes(b"x" * 200000 + b"\n" + b"a\n" * 100000 + b"last")
        self.assertEqual(self.page(100002), {"limit": 1, "more": False})
        self.assertEqual(self.page(100003), {"limit": 0, "more": False})
        self.assertEqual(self.page(2), {"limit": 150, "more": True})


if __name__ == "__main__":
    unittest.main()
