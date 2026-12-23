from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import github_api
from github_api import ApiError, GitHubApi


class Recorder:
    def __init__(self, *answers: object):
        self.answers = list(answers)
        self.calls: list[tuple[list[str], bytes | None]] = []

    def __call__(self, arguments: list[str], data: bytes | None) -> bytes:
        self.calls.append((arguments, data))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, bytes) else json.dumps(answer).encode("utf-8")


class GitHubApiTests(unittest.TestCase):
    def api(self, *answers: object) -> tuple[GitHubApi, Recorder]:
        recorder = Recorder(*answers)
        return GitHubApi("wbl-org/agent-context", runner=recorder), recorder

    def test_reads_are_relative_to_the_repository(self):
        api, recorder = self.api({"tag_name": "v1.0.0"})
        self.assertEqual(api.get("releases/latest"), {"tag_name": "v1.0.0"})
        self.assertEqual(recorder.calls, [(["api", "--method", "GET", "repos/wbl-org/agent-context/releases/latest"], None)])

    def test_find_returns_none_only_for_404(self):
        api, _ = self.api(ApiError("Not Found", 404), ApiError("Server Error", 502))
        self.assertIsNone(api.find("releases/tags/v9.9.9"))
        with self.assertRaises(ApiError) as caught:
            api.find("releases/tags/v9.9.9")
        self.assertEqual(caught.exception.status, 502)

    def test_lists_join_every_page(self):
        api, recorder = self.api(b"[1, 2]\n[3]", b'{"total_count": 3, "artifacts": ["a", "b"]}{"total_count": 3, "artifacts": ["c"]}\n', b"")
        self.assertEqual(api.list("releases"), [1, 2, 3])
        self.assertEqual(api.list("actions/artifacts?name=x.zip", key="artifacts"), ["a", "b", "c"])
        self.assertEqual(api.list("releases"), [])
        self.assertEqual(recorder.calls[0][0], ["api", "--method", "GET", "repos/wbl-org/agent-context/releases?per_page=100", "--paginate"])
        self.assertEqual(recorder.calls[1][0][3], "repos/wbl-org/agent-context/actions/artifacts?name=x.zip&per_page=100")
        api, _ = self.api({"artifacts": "none"}, b"[1][2")
        with self.assertRaisesRegex(ApiError, "did not return a list"):
            api.list("actions/artifacts", key="artifacts")
        with self.assertRaisesRegex(ApiError, "invalid JSON"):
            api.list("releases")

    def test_writes_send_json_and_accept_an_empty_answer(self):
        api, recorder = self.api({"sha": "1" * 40}, b"")
        self.assertEqual(api.send("POST", "git/refs", {"ref": "refs/tags/v1.0.0", "sha": "1" * 40}), {"sha": "1" * 40})
        self.assertIsNone(api.send("DELETE", "git/refs/heads/agent-run/r"))
        arguments, data = recorder.calls[0]
        self.assertEqual(arguments, ["api", "--method", "POST", "repos/wbl-org/agent-context/git/refs", "-H", "Content-Type: application/json", "--input", "-"])
        self.assertEqual(json.loads(data), {"ref": "refs/tags/v1.0.0", "sha": "1" * 40})
        self.assertEqual(recorder.calls[1], (["api", "--method", "DELETE", "repos/wbl-org/agent-context/git/refs/heads/agent-run/r"], None))

    def test_binary_download_and_upload_to_the_release_upload_url(self):
        api, recorder = self.api(b"PK\x03\x04", {"state": "uploaded", "size": 4})
        self.assertEqual(api.download("releases/assets/7"), b"PK\x03\x04")
        self.assertEqual(recorder.calls[0][0][-2:], ["-H", "Accept: application/octet-stream"])
        answer = api.upload("https://uploads.github.com/repos/wbl-org/agent-context/releases/9/assets{?name,label}", "agent-context-v1.0.0.zip", b"PK\x03\x04", "application/zip")
        self.assertEqual(answer["state"], "uploaded")
        self.assertEqual(
            recorder.calls[1],
            (
                ["api", "--method", "POST", "https://uploads.github.com/repos/wbl-org/agent-context/releases/9/assets?name=agent-context-v1.0.0.zip", "-H", "Content-Type: application/zip", "-H", "Content-Length: 4", "--input", "-"],
                b"PK\x03\x04",
            ),
        )

    def test_tag_target_follows_an_annotated_tag(self):
        api, recorder = self.api({"object": {"type": "tag", "sha": "2" * 40}}, {"object": {"type": "commit", "sha": "3" * 40}}, {"object": {"type": "commit", "sha": "4" * 40}})
        self.assertEqual(api.tag_target("v1.0.0"), ("commit", "3" * 40))
        self.assertEqual(recorder.calls[1][0][3], "repos/wbl-org/agent-context/git/tags/" + "2" * 40)
        self.assertEqual(api.tag_target("v1.0.1"), ("commit", "4" * 40))

    def test_invalid_json_and_failed_commands_raise_api_errors(self):
        api, _ = self.api(b"<html>")
        with self.assertRaisesRegex(ApiError, "invalid JSON"):
            api.get("releases/latest")
        failed = subprocess.CompletedProcess([], 1, b'{"message":"Not Found"}', b"gh: Not Found (HTTP 404)\n")
        with mock.patch.object(github_api, "run_bounded", return_value=failed):
            with self.assertRaises(ApiError) as caught:
                github_api.run_gh(["api", "repos/wbl-org/agent-context/releases/tags/v9.9.9"])
        self.assertEqual(caught.exception.status, 404)
        with mock.patch.object(github_api, "run_bounded", side_effect=FileNotFoundError("gh")):
            with self.assertRaisesRegex(ApiError, "gh cannot run"):
                github_api.run_gh(["api", "user"])

    def test_timeout_is_unavailable_not_not_found(self):
        expired = subprocess.TimeoutExpired(["gh"], 120)
        with mock.patch.object(github_api, "run_bounded", side_effect=expired) as run:
            with self.assertRaises(ApiError) as caught:
                GitHubApi("wbl-org/agent-context").find("releases/latest")
            self.assertIsNone(caught.exception.status)
            self.assertIn("timed out", str(caught.exception))
            self.assertEqual(run.call_args.kwargs["timeout"], 120)
            with self.assertRaises(subprocess.TimeoutExpired):
                github_api.gh_process(["api", "user"], timeout=3)
            self.assertEqual(run.call_args.kwargs["timeout"], 3)

    def test_step_outputs_are_single_lines(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "outputs"
            github_api.write_outputs(str(path), {"published": True, "tag": "v1.0.0", "reason": None})
            github_api.write_outputs(None, {"ignored": 1})
            self.assertEqual(path.read_text(encoding="utf-8"), "published=true\ntag=v1.0.0\nreason=\n")
            with self.assertRaisesRegex(ValueError, "line break"):
                github_api.write_outputs(str(path), {"notes": "a\nb"})

    def test_annotations_escape_line_breaks_and_percent_signs(self):
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            github_api.error("50% done\r\nnext", True)
            github_api.notice("kept as is: 50%", False)
            github_api.notice("done", True)
        self.assertEqual(stderr.getvalue().splitlines(), ["::error::50%25 done%0D%0Anext", "kept as is: 50%", "::notice::done"])


if __name__ == "__main__":
    unittest.main()
