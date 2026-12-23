from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "setup" / "claude-app" / "bootstrap.py"

STUB_RESOLVER = """import json
import sys
from pathlib import Path

arguments = sys.argv[1:]
Path(__file__).with_name("arguments.json").write_text(json.dumps(arguments), encoding="utf-8")
if "fail/repository" in arguments:
    print("unknown repository", file=sys.stderr)
    raise SystemExit(1)
if "partial/json" in arguments:
    print(json.dumps({"fingerprint": "sha256:" + "0" * 64}))
    raise SystemExit(0)
bundle = arguments[arguments.index("--bundle-dir") + 1]
print(json.dumps({
    "fingerprint": "sha256:" + "0" * 64,
    "fileCount": 3,
    "repositoryScopeMatched": False,
    "bundle": {"path": bundle + "/fixture.md", "reused": False, "fileCount": 3},
}))
"""


def git(repository: Path, *arguments: str) -> str:
    completed = subprocess.run(["git", "-C", str(repository), *arguments], capture_output=True, text=True, check=False)
    if completed.returncode not in (0, 1):
        raise AssertionError(f"git {' '.join(arguments)} failed: {completed.stderr}")
    return completed.stdout.strip()


class ClaudeAppBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.clone = Path(self.temporary.name).resolve() / "clone"
        self.global_config = Path(self.temporary.name).resolve() / "global.gitconfig"
        (self.clone / "scripts").mkdir(parents=True)
        (self.clone / "scripts" / "resolve_instruction_scope.py").write_text(STUB_RESOLVER, encoding="utf-8")
        git(self.clone, "init", "-q")

    def tearDown(self):
        self.temporary.cleanup()

    def bootstrap(self, *arguments: str, repository: Path | None = None, global_config: str = "") -> subprocess.CompletedProcess:
        self.global_config.write_text(global_config, encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--repository-root", str(repository or self.clone), *arguments],
            env={**os.environ, "GIT_CONFIG_GLOBAL": str(self.global_config), "GIT_CONFIG_NOSYSTEM": "1"},
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def test_gate_is_enabled_and_instructions_are_resolved_for_claude_app(self):
        completed = self.bootstrap("--source-repository", "wbl-org/agent-context", "--mode", "mutation", "--mode", "skill-maintenance")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertEqual(report["hooksPath"], {"value": "setup/git-hooks", "active": True, "changed": True})
        self.assertEqual(git(self.clone, "config", "--local", "--get", "core.hooksPath"), "setup/git-hooks")
        self.assertEqual(report["instructions"]["fingerprint"], "sha256:" + "0" * 64)
        self.assertEqual(report["instructions"]["fileCount"], 3)
        arguments = json.loads((self.clone / "scripts" / "arguments.json").read_text(encoding="utf-8"))
        self.assertEqual(arguments[arguments.index("--runtime-profile") + 1], "claude-app")
        self.assertEqual([arguments[i + 1] for i, value in enumerate(arguments) if value == "--mode"], ["mutation", "skill-maintenance"])
        self.assertNotIn("--project", arguments)
        self.assertEqual(Path(arguments[arguments.index("--bundle-dir") + 1]).resolve(), self.clone / ".cache" / "instruction-bundles")
        again = json.loads(self.bootstrap("--source-repository", "wbl-org/agent-context", "--mode", "read-only").stdout)
        self.assertFalse(again["hooksPath"]["changed"])

    def test_a_clone_path_with_accents_is_read_as_utf8(self):
        clone = Path(self.temporary.name).resolve() / "\u00c9milie repo"
        (clone / "scripts").mkdir(parents=True)
        (clone / "scripts" / "resolve_instruction_scope.py").write_text(STUB_RESOLVER, encoding="utf-8")
        git(clone, "init", "-q")
        completed = self.bootstrap("--source-repository", "wbl-org/agent-context", "--mode", "read-only", repository=clone)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(Path(json.loads(completed.stdout)["repository"]).resolve(), clone)

    def test_another_hooks_path_is_left_unchanged_and_reported(self):
        git(self.clone, "config", "--local", "core.hooksPath", "other-hooks")
        completed = self.bootstrap("--source-repository", "wbl-org/agent-context", "--mode", "read-only")
        self.assertEqual(completed.returncode, 1, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["hooksPath"], {"value": "other-hooks", "active": False, "changed": False})
        self.assertEqual(git(self.clone, "config", "--local", "--get", "core.hooksPath"), "other-hooks")

    def test_a_hooks_path_from_another_scope_is_left_unchanged(self):
        completed = self.bootstrap("--source-repository", "wbl-org/agent-context", "--mode", "read-only", global_config="[core]\n\thooksPath = global-hooks\n")
        self.assertEqual(completed.returncode, 1, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["hooksPath"], {"value": "global-hooks", "active": False, "changed": False})
        self.assertEqual(git(self.clone, "config", "--local", "--get", "core.hooksPath"), "")
        git(self.clone, "config", "extensions.worktreeConfig", "true")
        git(self.clone, "config", "--worktree", "core.hooksPath", "worktree-hooks")
        completed = self.bootstrap("--source-repository", "wbl-org/agent-context", "--mode", "read-only")
        self.assertEqual(completed.returncode, 1, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["hooksPath"], {"value": "worktree-hooks", "active": False, "changed": False})
        self.assertEqual(git(self.clone, "config", "--local", "--get", "core.hooksPath"), "")

    def test_unusable_clone_or_resolver_exits_2(self):
        failed = self.bootstrap("--source-repository", "fail/repository", "--mode", "read-only")
        self.assertEqual((failed.returncode, failed.stdout), (2, ""))
        self.assertIn("unknown repository", failed.stderr)
        partial = self.bootstrap("--source-repository", "partial/json", "--mode", "read-only")
        self.assertEqual((partial.returncode, partial.stdout), (2, ""))
        self.assertIn("no usable JSON", partial.stderr)
        self.assertNotIn("Traceback", partial.stderr)
        outside = Path(self.temporary.name).resolve() / "outside"
        outside.mkdir()
        self.assertEqual(self.bootstrap("--source-repository", "a/b", "--mode", "read-only", repository=outside).returncode, 2)
        (self.clone / "scripts" / "resolve_instruction_scope.py").unlink()
        missing = self.bootstrap("--source-repository", "a/b", "--mode", "read-only")
        self.assertEqual(missing.returncode, 2)
        self.assertIn("not an Agent Context clone", missing.stderr)


if __name__ == "__main__":
    unittest.main()
