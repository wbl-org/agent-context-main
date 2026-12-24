from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "scripts" / "run_optional_hook.py"


class RunOptionalHookTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="optional-hook-")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name) / "scripts"
        self.folder.mkdir()
        shutil.copy2(LAUNCHER, self.folder / LAUNCHER.name)
        self.cwd = Path(temporary.name) / "session"
        self.cwd.mkdir()

    def launch(self, *arguments):
        return subprocess.run(
            [sys.executable, os.fspath(self.folder / LAUNCHER.name), *arguments],
            cwd=self.cwd, capture_output=True, text=True, timeout=60,
        )

    def test_a_missing_script_ends_quietly(self):
        result = self.launch("finisher_check.py", "--client", "codex")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_a_present_script_runs_as_main_with_its_arguments_and_exit_status(self):
        (self.folder / "helper_module.py").write_text("VALUE = 'sibling'\n", encoding="utf-8")
        (self.folder / "hook.py").write_text(
            "import sys\n"
            "import helper_module\n"
            "if __name__ == '__main__':\n"
            "    print(helper_module.VALUE, sys.argv[1:], sys.argv[0].endswith('hook.py'))\n"
            "    raise SystemExit(3)\n",
            encoding="utf-8",
        )
        result = self.launch("hook.py", "--client", "codex")
        self.assertEqual(result.returncode, 3)
        self.assertEqual(result.stdout.strip(), "sibling ['--client', 'codex'] True")

    def test_a_module_in_the_session_folder_does_not_shadow_a_sibling(self):
        (self.folder / "helper_module.py").write_text("VALUE = 'sibling'\n", encoding="utf-8")
        (self.cwd / "helper_module.py").write_text("VALUE = 'session'\n", encoding="utf-8")
        (self.folder / "hook.py").write_text("import helper_module\nprint(helper_module.VALUE)\n", encoding="utf-8")
        self.assertEqual(self.launch("hook.py").stdout.strip(), "sibling")

    def test_a_path_or_a_missing_name_is_refused(self):
        outside = self.cwd / "outside.py"
        outside.write_text("print('ran')\n", encoding="utf-8")
        for arguments in ((), ("",), ("../session/outside.py",), (os.fspath(outside),), ("hook.txt",)):
            with self.subTest(arguments=arguments):
                result = self.launch(*arguments)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
