import json
import re
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

REGISTER = Path(__file__).resolve().parents[2] / "claude-mods" / "shell-guard" / "hooks" / "register.ts"
RULES = REGISTER.with_name("rules.ts")


def constant(name: str) -> int:
    match = re.search(rf"export const {name} = (\d+)", RULES.read_text(encoding="utf-8"))
    assert match, f"{name} not found in {RULES}"
    return int(match.group(1))


BUDGET = constant("LARGE_FILE_BYTES")
CAP = constant("WIDE_PRINT_LINES")


def load_probe() -> str:
    source = REGISTER.read_text(encoding="utf-8")
    block = re.search(r"const PAGE = \[\n(.*?)\n\]\.join\('\\n'\)", source, re.S)
    if block is None:
        raise AssertionError("PAGE script not found in register.ts")
    lines = re.findall(r"^\s*'((?:[^'\\]|\\.)*)',?$", block.group(1), re.M)
    if not lines:
        raise AssertionError("PAGE script has no lines")
    return "\n".join(bytes(line, "utf-8").decode("unicode_escape") for line in lines)


class PageProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.probe = load_probe()
        cls.directory = TemporaryDirectory()
        cls.path = Path(cls.directory.name) / "wide.txt"
        cls.lines = [f"{number:04d} " + "x" * 95 for number in range(1, 401)]
        cls.path.write_bytes(("\n".join(cls.lines) + "\n").encode("utf-8"))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.directory.cleanup()

    def page(self, offset: int) -> dict:
        done = subprocess.run(
            [sys.executable, "-I", "-c", self.probe, str(self.path), str(offset), str(BUDGET), str(CAP)],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return json.loads(done.stdout)

    def test_pages_chain_from_the_exact_continuation_offset_to_the_last_line(self) -> None:
        offset, covered, pages = 1, [], 0
        while True:
            page = self.page(offset)
            self.assertGreater(page["limit"], 0)
            self.assertLessEqual(page["limit"], CAP)
            covered.extend(self.lines[offset - 1 : offset - 1 + page["limit"]])
            pages += 1
            if not page["more"]:
                break
            offset += page["limit"]
        self.assertGreater(pages, 1)
        self.assertEqual(covered, self.lines)

    def test_a_page_fits_the_budget_with_the_numbering_allowance(self) -> None:
        page = self.page(1)
        size = sum(len(line.encode("utf-8")) + 1 + 16 for line in self.lines[: page["limit"]])
        self.assertLessEqual(size, BUDGET)
        self.assertTrue(page["more"])

    def test_the_last_page_reports_no_more_lines(self) -> None:
        last = len(self.lines)
        self.assertEqual(self.page(last), {"limit": 1, "more": False})


if __name__ == "__main__":
    unittest.main()
