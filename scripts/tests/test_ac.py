from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import ac as ac_module

SCRIPT = ROOT / "scripts" / "ac.py"

NOISY_JSON = (
    "import sys; sys.stderr.write('warning: noisy\\n'); "
    "print('{\"items\": [{\"name\": \"a\"}, {\"name\": \"b\"}], \"count\": 2}')"
)


def ac(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


class JsonSubcommandTests(unittest.TestCase):
    def test_selected_keys_are_printed_and_stderr_stays_apart(self) -> None:
        done = ac("json", "--key", "items.1.name", "--key", "count", "--", sys.executable, "-c", NOISY_JSON)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(json.loads(done.stdout), {"items.1.name": "b", "count": 2})
        self.assertNotIn("warning", done.stdout)
        self.assertEqual(done.stderr, "")

    def test_without_a_key_the_whole_document_is_printed(self) -> None:
        done = ac("json", "--", sys.executable, "-c", NOISY_JSON)
        self.assertEqual(json.loads(done.stdout)["count"], 2)

    def test_a_missing_key_is_reported_and_fails(self) -> None:
        done = ac("json", "--key", "nope", "--", sys.executable, "-c", NOISY_JSON)
        self.assertEqual(done.returncode, 1)
        self.assertIn("no key nope", done.stderr)

    def test_output_that_is_not_json_shows_the_command_stderr(self) -> None:
        done = ac("json", "--", sys.executable, "-c", "import sys; sys.stderr.write('boom\\n'); print('plain')")
        self.assertEqual(done.returncode, 1)
        self.assertIn("boom", done.stderr)
        self.assertIn("not JSON", done.stderr)

    def test_non_ascii_output_is_written_as_utf8_without_a_utf8_environment(self) -> None:
        env = {key: value for key, value in os.environ.items() if key not in ("PYTHONUTF8", "PYTHONIOENCODING")}
        child = "print('{\"a\": \"\\u2713\\u65e5\"}')"
        done = subprocess.run(
            [sys.executable, str(SCRIPT), "json", "--key", "a", "--", sys.executable, "-c", child],
            capture_output=True,
            env=env,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout.decode("utf-8")), {"a": "\u2713\u65e5"})

    def test_a_failing_command_keeps_its_status(self) -> None:
        done = ac("json", "--", sys.executable, "-c", "import sys; print('{}'); sys.exit(3)")
        self.assertEqual(done.returncode, 3)

    @unittest.skipUnless(os.name == "nt", "Windows .cmd shims")
    def test_a_cmd_shim_on_the_path_runs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "ac-shim-probe.cmd").write_text('@echo {"ok": true}\r\n', encoding="ascii")
            env = dict(os.environ, PATH=directory + os.pathsep + os.environ.get("PATH", ""))
            done = subprocess.run(
                [sys.executable, str(SCRIPT), "json", "--key", "ok", "--", "ac-shim-probe"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {"ok": True})

    def test_an_unknown_program_is_reported(self) -> None:
        done = ac("json", "--", "definitely-not-a-program-ac")
        self.assertEqual(done.returncode, 127)


class PySubcommandTests(unittest.TestCase):
    def test_a_file_runs_with_utf8_output_when_piped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "say.py"
            script.write_text("import sys; print('✓', *sys.argv[1:])\n", encoding="utf-8")
            done = subprocess.run(
                [sys.executable, str(SCRIPT), "py", str(script), "x"],
                capture_output=True,
                check=False,
            )
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout.decode("utf-8").strip(), "✓ x")

    def test_a_missing_file_exits_2(self) -> None:
        self.assertEqual(ac("py", "no-such-file.py").returncode, 2)


class TimeoutTests(unittest.TestCase):
    def test_json_timeout_is_not_parsed_as_json(self):
        with mock.patch.object(ac_module, "run_bounded", side_effect=subprocess.TimeoutExpired(["probe"], 120)) as run:
            self.assertEqual(ac_module.run_json([sys.executable], []), 124)
        self.assertEqual(run.call_args.kwargs["timeout"], 120)

    def test_py_timeout_preserves_streaming_and_accepts_override(self):
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "probe.py"
            script.touch()
            with mock.patch.object(ac_module, "run_bounded", side_effect=subprocess.TimeoutExpired(["probe"], 300)) as run:
                self.assertEqual(ac_module.main(["py", "--timeout", "300", str(script)]), 124)
            self.assertEqual(run.call_args.kwargs["timeout"], 300)
            self.assertTrue(run.call_args.kwargs["inherit_output"])

    def test_json_cli_timeout_override_and_invalid_values(self):
        with mock.patch.object(ac_module, "run_bounded", return_value=subprocess.CompletedProcess([], 0, "{}", "")) as run:
            self.assertEqual(ac_module.main(["json", "--timeout", "300", "--", sys.executable]), 0)
            self.assertEqual(run.call_args.kwargs["timeout"], 300)
        for value in ("0", "-1", "nan", "inf"):
            self.assertEqual(ac("json", "--timeout", value, "--", sys.executable).returncode, 2)


class CmdShimTests(unittest.TestCase):
    def run_through_shim(self, *arguments: str) -> tuple[int, mock.Mock]:
        with mock.patch.object(ac_module.shutil, "which", return_value="C:\\tools\\npm.cmd"), mock.patch.object(
            ac_module, "run_bounded"
        ) as run:
            run.return_value = mock.Mock(stdout="{}", stderr="", returncode=0)
            code = ac_module.run_json(["npm", *arguments], [])
        return code, run

    def test_a_cmd_shim_refuses_arguments_cmd_would_parse(self) -> None:
        for argument in ("a&b", "a|b", "a<b", "a>b", "a^b", "%PATH%", 'a"b', "a!b", "a\nb"):
            with self.subTest(argument=argument):
                code, run = self.run_through_shim("view", argument)
                self.assertNotEqual(code, 0)
                run.assert_not_called()

    def test_a_cmd_shim_accepts_plain_arguments(self) -> None:
        code, run = self.run_through_shim("view", "left-pad@1.3.0", "--json")
        self.assertEqual(code, 0)
        run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
