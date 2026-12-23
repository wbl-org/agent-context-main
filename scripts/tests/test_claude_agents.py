from __future__ import annotations

import contextlib
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.tests import test_setup_core as test_setup_core
from agent_context_setup import claude_agents
from agent_context_setup.paths import SetupError
from scripts.tests.support import load_module

setup_cli = load_module("agent_context_setup_cli_under_test",
                        Path(__file__).resolve().parents[2] / "setup" / "agent_context_setup.py")


class ClaudeAgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        reject = claude_agents._reject_project_config
        root = Path(self.temp.name)
        scoped = mock.patch.object(claude_agents, "_reject_project_config",
                                   lambda parent, home: reject(parent, home) if root in (parent, *parent.parents) else None)
        scoped.start()
        self.addCleanup(scoped.stop)
        unmanaged = mock.patch.object(claude_agents, "managed_agent_dirs", lambda: [])
        unmanaged.start()
        self.addCleanup(unmanaged.stop)
        self.repo = Path(self.temp.name) / "repo"
        self.home = Path(self.temp.name) / "claude"
        self.sources = self.repo / "setup" / "claude-local" / "agents"
        self.sources.mkdir(parents=True)
        self.target = self.home / "agents"
        self.target.mkdir(parents=True)
        for name in claude_agents.NAMES:
            (self.sources / name).write_text(f"---\nname: {Path(name).stem}\ndescription: Fixture\n---\n", encoding="utf-8")

    def plan(self):
        return claude_agents.plan(str(self.repo), str(self.home))

    def current(self):
        return claude_agents.current(str(self.repo), str(self.home))

    def test_install_update_and_preserve_unrelated_agent(self):
        unrelated = self.target / "user.md"
        unrelated.write_bytes(b"user")
        self.assertFalse(self.current())
        claude_agents.install(self.plan())
        self.assertTrue(self.current())
        watched = self.target / claude_agents.NAMES[0]
        before = watched.stat().st_mtime_ns
        claude_agents.install(self.plan())
        self.assertEqual(watched.stat().st_mtime_ns, before)
        source = self.sources / watched.name
        source.write_text(source.read_text(encoding="utf-8").replace("Fixture", "Updated fixture"), encoding="utf-8")
        self.assertFalse(self.current())
        claude_agents.install(self.plan())
        self.assertTrue(self.current())
        self.assertEqual(unrelated.read_bytes(), b"user")

    def test_conflict_and_local_edit_are_not_overwritten(self):
        second = self.target / claude_agents.NAMES[1]
        second.write_bytes(b"user")
        with self.assertRaises(SetupError):
            self.plan()
        self.assertFalse((self.target / claude_agents.NAMES[0]).exists())
        second.unlink()
        claude_agents.install(self.plan())
        second.write_bytes(second.read_bytes() + b"edit")
        with self.assertRaises(SetupError):
            self.plan()
        self.assertTrue(second.read_bytes().endswith(b"edit"))

    def test_nested_identity_conflict_preserves_user_agent(self):
        nested = self.target / "custom" / "review.md"
        nested.parent.mkdir()
        content = b'---\nname: "ac-reviewer"\n---\n'
        nested.write_bytes(content)
        with self.assertRaisesRegex(SetupError, "Conflicting Claude agent identity"):
            self.plan()
        self.assertEqual(nested.read_bytes(), content)
        self.assertFalse((self.target / claude_agents.NAMES[0]).exists())

    def test_valid_yaml_names_and_unrelated_fields(self):
        variants = (
            'name: user-agent\n"description": User agent',
            '  "name": user-agent\n  description: User agent',
            'name: >-\n  user-agent\ndescription: User agent',
            r'name: "user\u002dagent"',
            'name: on',
        )
        for header in variants:
            with self.subTest(header=header):
                unrelated = self.target / "user.md"
                content = f"---\n{header}\n---\n".encode()
                unrelated.write_bytes(content)
                claude_agents.install(self.plan())
                self.assertTrue(self.current())
                self.assertEqual(unrelated.read_bytes(), content)

    def test_yaml_identity_conflicts_and_duplicate_names(self):
        variants = (
            '"name": ac-reviewer',
            '  name: ac-reviewer',
            'name: |-\n  ac-reviewer',
            r'name: "ac\u002dreviewer"',
            'name: user-agent\n"name": ac-reviewer',
            'name: user-agent\nname: user-agent',
        )
        for header in variants:
            with self.subTest(header=header):
                unrelated = self.target / "other.md"
                content = f"---\n{header}\n---\n".encode()
                unrelated.write_bytes(content)
                with self.assertRaises(SetupError):
                    self.plan()
                self.assertEqual(unrelated.read_bytes(), content)

    def test_managed_source_identity_must_match_role(self):
        (self.sources / "ac-reviewer.md").write_bytes(b"---\nname: other\n---\n")
        with self.assertRaisesRegex(SetupError, "Unexpected managed Claude agent identity"):
            self.plan()

    def test_project_override_blocks_dispatch(self):
        claude_agents.install(self.plan())
        project = self.repo / "project"
        nested = project / ".claude" / "agents" / "nested"
        nested.mkdir(parents=True)
        override = nested / "custom.md"
        override.write_bytes(b"---\nname: ac-tester\n---\n")
        with self.assertRaisesRegex(SetupError, "Conflicting Claude agent identity"):
            claude_agents.verify_for_project(str(self.repo), str(self.home), str(project))
        self.assertTrue(override.exists())
        override.unlink()
        claude_agents.verify_for_project(str(self.repo), str(self.home), str(project))

    def test_user_scope_is_not_mistaken_for_project_override(self):
        self.home = Path(self.temp.name) / ".claude"
        claude_agents.install(self.plan())
        claude_agents.verify_for_project(str(self.repo), str(self.home), str(self.repo))

    def test_managed_directory_and_added_directory_overrides_block_dispatch(self):
        claude_agents.install(self.plan())
        project = self.repo / "project"
        project.mkdir()
        managed = Path(self.temp.name) / "managed"
        extra = Path(self.temp.name) / "extra"
        for root in (managed, extra / ".claude" / "agents"):
            root.mkdir(parents=True)
            (root / "other.md").write_bytes(b"---\nname: ac-reviewer\n---\n")
        with self.assertRaisesRegex(SetupError, "Conflicting Claude agent identity"):
            claude_agents.verify_for_project(str(self.repo), str(self.home), str(project), managed_dirs=[str(managed)])
        with self.assertRaisesRegex(SetupError, "Conflicting Claude agent identity"):
            claude_agents.verify_for_project(str(self.repo), str(self.home), str(project),
                                             add_dirs=(str(extra),), managed_dirs=[])
        (extra / ".claude" / "agents" / "other.md").unlink()
        claude_agents.verify_for_project(str(self.repo), str(self.home), str(project),
                                         add_dirs=(str(extra),), managed_dirs=[])

    def test_action_installs_checks_and_preserves_conflicts(self):
        self.assertEqual(claude_agents.action("check", str(self.repo), str(self.home))["status"], "failed")
        self.assertEqual(claude_agents.action("preflight", str(self.repo), str(self.home))["status"], "passed")
        self.assertFalse((self.target / claude_agents.NAMES[0]).exists())
        installed = claude_agents.action("install", str(self.repo), str(self.home))
        self.assertEqual((installed["status"], len(installed["actions"])), ("passed", 2))
        self.assertEqual(claude_agents.action("check", str(self.repo), str(self.home))["status"], "passed")
        self.assertEqual(claude_agents.action("sync", str(self.repo), str(self.home))["actions"], [])
        (self.target / claude_agents.NAMES[1]).write_bytes(b"user")
        blocked = claude_agents.action("sync", str(self.repo), str(self.home))
        self.assertEqual(blocked["status"], "failed")
        self.assertEqual((self.target / claude_agents.NAMES[1]).read_bytes(), b"user")

    def test_action_has_nothing_to_install_without_the_projection(self):
        for name in claude_agents.NAMES:
            (self.sources / name).unlink()
        self.sources.rmdir()
        self.assertEqual(claude_agents.action("check", str(self.repo), str(self.home))["status"], "passed")

    def write_probe(self, role, *, model="claude-sonnet-5-5", effort="medium", tools=("Read", "Glob", "Grep"),
                    built_in=False, finished=True, session="session-12345678", meta_extra=None, lines=None):
        folder = self.home / "projects" / "project" / session / "subagents"
        folder.mkdir(parents=True, exist_ok=True)
        meta = {"agentType": role, "isBuiltIn": built_in, "model": model, "modelNotNamed": True,
                "finished": finished, **(meta_extra or {})}
        (folder / "agent-a1.meta.json").write_text(json.dumps(meta), encoding="utf-8")
        limits = {"tools": list(tools)}
        records = lines if lines is not None else [
            {"type": "user", "toolLimits": limits},
            {"type": "api-request", "params": {"model": model, "output_config": {"effort": effort}}},
            {"type": "assistant", "message": {"model": model}, "requestedModel": model, "effort": effort,
             "toolLimits": limits},
        ]
        (folder / "agent-a1.jsonl").write_text("\n".join(json.dumps(line) for line in records), encoding="utf-8")

    def declare(self, role, tools, model="sonnet", effort="medium", turns=20):
        (self.sources / f"{role}.md").write_text(
            f"---\nname: {role}\ndescription: Fixture\ntools: {tools}\nmodel: {model}\n"
            f"effort: {effort}\nmaxTurns: {turns}\n---\n", encoding="utf-8")
        claude_agents.install(self.plan())
        for name in claude_agents.NAMES:
            installed = self.target / name
            if installed.exists():
                os.utime(installed, (1700000000, 1700000000))

    def verify_probe(self, role="ac-reviewer"):
        return claude_agents.verify_probe(str(self.repo), str(self.home), role, "session-12345678")

    def test_runtime_probe_reports_observations_not_effective_identity(self):
        self.declare("ac-reviewer", "Read, Glob, Grep")
        self.declare("ac-tester", "Read, Glob, Grep, Bash", turns=30)
        with self.assertRaisesRegex(SetupError, r"No recorded run.*diagnostic evidence is unavailable[.] "
                                    r"Do not dispatch the role to obtain evidence[.]$"):
            self.verify_probe()
        self.write_probe("ac-reviewer", tools=("Grep", "Read", "Glob"))
        proof = self.verify_probe()
        self.assertEqual((proof["model"], proof["effort"], proof["tools"]),
                         (["claude-sonnet-5-5"], "medium", ["Glob", "Grep", "Read"]))
        self.assertEqual(proof["declaredMaxTurns"], 20)
        self.assertIsNone(proof["effectiveMaxTurns"])
        self.assertIs(proof["definitionProvenanceVerified"], False)
        self.write_probe("ac-reviewer", model="sonnet", meta_extra={"effort": "medium"})
        self.assertEqual(self.verify_probe()["model"], ["sonnet"])

    def test_runtime_probe_fails_closed_on_any_difference(self):
        self.declare("ac-reviewer", "Read, Glob, Grep")
        self.declare("ac-tester", "Read, Glob, Grep, Bash", turns=30)
        limits = {"tools": ["Read", "Glob", "Grep"]}
        for label, change in (
            ("model", {"model": "claude-opus-5-5"}), ("model alias", {"model": "opus"}),
            ("model prefix", {"model": "claude-sonnetx-5"}), ("effort", {"effort": "high"}),
            ("meta effort override", {"meta_extra": {"effort": "low"}}),
            ("extra tool", {"tools": ("Read", "Glob", "Grep", "Bash")}), ("missing tool", {"tools": ("Read", "Glob")}),
            ("built in", {"built_in": True}), ("unfinished", {"finished": False}),
            ("no tool limits", {"lines": [{"type": "assistant", "requestedModel": "claude-sonnet-5-5", "effort": "medium"}]}),
            ("no effort", {"lines": [{"type": "assistant", "requestedModel": "claude-sonnet-5-5", "toolLimits": limits}]}),
            ("later tool change", {"lines": [
                {"type": "assistant", "requestedModel": "claude-sonnet-5-5", "effort": "medium", "toolLimits": limits},
                {"type": "attachment", "toolLimits": {"tools": ["Read", "Glob", "Grep", "Bash"]}}]}),
        ):
            with self.subTest(label):
                self.write_probe("ac-reviewer", **change)
                with self.assertRaisesRegex(SetupError, "identity is not established"):
                    self.verify_probe()
        self.write_probe("ac-reviewer", lines=[["not", "an", "object"]])
        with self.assertRaisesRegex(SetupError, "Cannot read the recorded run"):
            self.verify_probe()
        for record in (self.home / "projects" / "project" / "session-12345678" / "subagents").iterdir():
            record.unlink()
        self.write_probe("ac-reviewer", session="other-12345678")
        with self.assertRaisesRegex(SetupError, r"No recorded run.*diagnostic evidence is unavailable[.] "
                                    r"Do not dispatch the role to obtain evidence[.]$"):
            self.verify_probe()

    def test_cli_blocks_dispatch_even_with_matching_probes_for_both_roles(self):
        self.declare("ac-reviewer", "Read, Glob, Grep")
        self.declare("ac-tester", "Read, Glob, Grep, Bash", turns=30)
        self.write_probe("ac-reviewer")
        tester = self.home / "projects" / "project" / "session-12345678" / "subagents"
        (tester / "agent-a1.meta.json").rename(tester / "agent-a2.meta.json")
        (tester / "agent-a1.jsonl").rename(tester / "agent-a2.jsonl")
        self.write_probe("ac-reviewer")
        meta = json.loads((tester / "agent-a2.meta.json").read_text(encoding="utf-8"))
        (tester / "agent-a2.meta.json").write_text(json.dumps({**meta, "agentType": "ac-tester"}), encoding="utf-8")
        (tester / "agent-a2.jsonl").write_text((tester / "agent-a2.jsonl").read_text(encoding="utf-8").replace(
            '["Read", "Glob", "Grep"]', '["Read", "Glob", "Grep", "Bash"]'), encoding="utf-8")
        base = ["verify-claude-agents", "--repository-path", str(self.repo), "--claude-home", str(self.home),
                "--project-path", str(self.repo), "--session-id", "session-12345678"]
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            setup_cli.main(["verify-claude-agents", "--repository-path", str(self.repo), "--claude-home",
                            str(self.home), "--project-path", str(Path(self.temp.name) / "missing"),
                            "--probe-role", "ac-reviewer"])
        for roles, allowed in (([], False), (["ac-reviewer", "ac-reviewer"], False),
                               (["ac-reviewer", "ac-tester"], False)):
            with self.subTest(roles=roles):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    status = setup_cli.main(base + [item for role in roles for item in ("--probe-role", role)])
                self.assertEqual(status, 0)
                result = json.loads(output.getvalue())
                self.assertIs(result["dispatchAllowed"], allowed)
                self.assertIn("provenance", result["dispatchBlocker"])
                self.assertEqual(len(result["observations"]), len(set(roles)))
                for observation in result["observations"]:
                    self.assertIs(observation["definitionProvenanceVerified"], False)
                    self.assertIsNone(observation["effectiveMaxTurns"])

    def test_runtime_probe_rejects_stale_records_after_definition_update(self):
        self.declare("ac-reviewer", "Read, Glob, Grep")
        self.declare("ac-tester", "Read, Glob, Grep, Bash", turns=30)
        records = self.home / "projects" / "project" / "session-12345678" / "subagents"
        installed = [self.target / name for name in claude_agents.NAMES]
        for path in installed:
            os.utime(path, (1700000000, 1700000000))
        self.write_probe("ac-reviewer")
        for path in records.iterdir():
            os.utime(path, (1700000001, 1700000001))
        self.verify_probe()
        self.declare("ac-reviewer", "Read, Glob, Grep", turns=15)
        for path in installed:
            os.utime(path, (1700000002, 1700000002))
        with self.assertRaisesRegex(SetupError, r"predates the current managed agent installation; "
                                    r"diagnostic evidence is stale[.] Do not dispatch the role to obtain evidence[.]$"):
            self.verify_probe()
        for stale in ("agent-a1.meta.json", "agent-a1.jsonl"):
            with self.subTest(stale=stale):
                for path in records.iterdir():
                    os.utime(path, (1700000003, 1700000003))
                os.utime(records / stale, (1700000001, 1700000001))
                with self.assertRaisesRegex(SetupError, r"predates the current managed agent installation; "
                                            r"diagnostic evidence is stale[.] Do not dispatch the role to obtain evidence[.]$"):
                    self.verify_probe()
        self.write_probe("ac-reviewer")
        for path in records.iterdir():
            os.utime(path, (1700000003, 1700000003))
        observation = self.verify_probe()
        self.assertEqual(observation["declaredMaxTurns"], 15)
        self.assertIsNone(observation["effectiveMaxTurns"])
        self.assertIs(observation["definitionProvenanceVerified"], False)
        self.write_probe("ac-reviewer", session="fresh-12345678")
        for path in (records.parent.parent / "fresh-12345678" / "subagents").iterdir():
            os.utime(path, (1700000003, 1700000003))
        proof = claude_agents.verify_probe(str(self.repo), str(self.home), "ac-reviewer", "fresh-12345678")
        self.assertEqual(proof["declaredMaxTurns"], 15)
        self.assertIsNone(proof["effectiveMaxTurns"])
        self.assertIs(proof["definitionProvenanceVerified"], False)

    def test_probe_disappearance_during_discovery_or_verification(self):
        self.declare("ac-reviewer", "Read, Glob, Grep")
        self.declare("ac-tester", "Read, Glob, Grep, Bash", turns=30)
        self.write_probe("ac-reviewer")
        meta = self.home / "projects" / "project" / "session-12345678" / "subagents" / "agent-a1.meta.json"
        real_stat = Path.stat

        def disappearing_stat(path, *args, **kwargs):
            if path == meta:
                raise FileNotFoundError(str(path))
            return real_stat(path, *args, **kwargs)

        with mock.patch.object(Path, "stat", disappearing_stat):
            with self.assertRaisesRegex(SetupError, "Recorded probe evidence disappeared"):
                self.verify_probe()
        meta.with_name("agent-a1.jsonl").unlink()
        with self.assertRaisesRegex(SetupError, "Recorded probe evidence disappeared"):
            self.verify_probe()

    def test_runtime_probe_requires_current_installation_and_valid_session(self):
        self.declare("ac-reviewer", "Read, Glob, Grep")
        self.declare("ac-tester", "Read, Glob, Grep, Bash", turns=30)
        self.write_probe("ac-reviewer")
        with self.assertRaisesRegex(SetupError, "session id"):
            claude_agents.verify_probe(str(self.repo), str(self.home), "ac-reviewer", "../escape")
        with self.assertRaisesRegex(SetupError, "Unknown managed"):
            claude_agents.verify_probe(str(self.repo), str(self.home), "general-purpose", "session-12345678")
        self.verify_probe()
        (self.target / claude_agents.NAMES[0]).write_bytes(b"edited")
        with self.assertRaises(SetupError):
            self.verify_probe()

    def test_versioned_definitions_have_bounded_tools(self):
        root = Path(__file__).resolve().parents[2] / "setup" / "claude-local" / "agents"
        for name, tools, turns, permission in (
            ("ac-reviewer", "Read, Glob, Grep", 50, None),
            ("ac-tester", "Read, Glob, Grep, Bash", 30, "default"),
        ):
            header = (root / f"{name}.md").read_text(encoding="utf-8").split("---", 2)[1]
            self.assertIn(f"\nname: {name}\n", header)
            self.assertIn(f"\ntools: {tools}\n", header)
            self.assertIn("\nmodel: sonnet\n", header)
            self.assertIn("\neffort: medium\n", header)
            self.assertIn(f"\nmaxTurns: {turns}\n", header)
            if permission is None:
                self.assertNotIn("\npermissionMode:", header)
            else:
                self.assertIn(f"\npermissionMode: {permission}\n", header)

    def test_reviewer_asks_for_a_short_report_and_keeps_the_full_verdict(self):
        root = Path(__file__).resolve().parents[2]
        body = (root / "setup" / "claude-local" / "agents" / "ac-reviewer.md").read_text(encoding="utf-8").split("---", 2)[2]
        self.assertIn("Keep the report short", body)
        for required in (
            "complete verdict, scorecard",
            "required exact VERDICT first line covering every commit",
            "brevity never drops the verdict, the scorecard, the findings, the check evidence, the coverage, the unreviewed scope",
        ):
            self.assertIn(required, body)
        self.assertLess(body.index("Keep the report short"), body.index("A partial review is not an approval."))

    def test_mod_roles_match_the_versioned_definitions(self):
        root = Path(__file__).resolve().parents[2]
        source = (root / "claude-mods" / "bounded-roles" / "hooks" / "roles.ts").read_text(encoding="utf-8")
        array = source.split("export const ROLES", 1)[1].split("= [", 1)[1].split("\n]", 1)[0]
        blocks = re.findall(r"^  \{\n(.*?)^  \},", array + "\n", re.M | re.S)
        self.assertEqual(2, len(blocks))
        for block in blocks:
            fields = dict(re.findall(r"^    (\w+):\s+(.+),$", block, re.M))
            role = {}
            for key, value in fields.items():
                role[key] = value[1:-1].replace("\\'", "'") if value[0] in "'\"" else value
            path = root / "setup" / "claude-local" / "agents" / f"ac-{role['name']}.md"
            _, header, body = path.read_text(encoding="utf-8").split("---", 2)
            declared = dict(line.split(": ", 1) for line in header.strip().splitlines())
            self.assertEqual(declared.pop("name"), f"ac-{role.pop('name')}")
            self.assertEqual(body.strip(), role.pop("prompt"))
            role["tools"] = ", ".join(re.findall(r"'(\w+)'", role["tools"]))
            self.assertEqual(declared, role)

    def test_powershell_protects_the_same_base_sources_as_python(self):
        from agent_context_setup.repository import BASE_PROTECTED_PATHSPECS

        module = Path(__file__).resolve().parents[2] / "setup" / "shared" / "AgentContext.Setup.psm1"
        text = module.read_text(encoding="utf-8")
        function = text.split("function Get-ProtectedSourcePathspecs", 1)[1]
        block = function.split("$pathspecs = @(", 1)[1].split("\n    )", 1)[0]
        self.assertEqual(tuple(re.findall(r"'([^']*)'", block)), BASE_PROTECTED_PATHSPECS)
