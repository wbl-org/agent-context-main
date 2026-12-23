from __future__ import annotations

import json
import unittest
from pathlib import Path
from scripts.tests.support import load_module


ROOT = Path(__file__).resolve().parents[2]
LOCAL_PROFILES = ("chatgpt-local", "codex-local", "claude-local", "copilot-local", "antigravity-local", "claude-app")


resolver = load_module("resolve_instruction_scope", ROOT / "scripts" / "resolve_instruction_scope.py")


class MultiRuntimeAgentContextContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = json.loads((ROOT / ".agents" / "instruction-index.json").read_text(encoding="utf-8"))

    def read(self, relative: str) -> str:
        return (ROOT / relative).read_text(encoding="utf-8")

    def bundle_paths(self, profile: str | None, modes=("read-only",), project: str | None = None) -> list[str]:
        return resolver.resolve(self.index, list(modes), project, profile)

    def bundle_text(self, profile: str | None, modes=("read-only",), project: str | None = None) -> str:
        return "\n".join(self.read(path) for path in self.bundle_paths(profile, modes, project))

    def resolvable_paths(self) -> list[str]:
        paths = set(self.index["always"])
        for group in ("modes", "runtimeProfiles"):
            for entries in self.index[group].values():
                paths.update(entries)
        paths.update(entry["path"] for entry in self.index["onDemand"])
        return sorted(paths)

    def test_chatgpt_and_claude_profiles_are_registered(self):
        index = json.loads(self.read(".agents/instruction-index.json"))
        profiles = index["runtimeProfiles"]
        self.assertNotIn("chatgpt-connector", profiles)
        self.assertIn("chatgpt-local", profiles)
        self.assertIn("claude-local", profiles)
        # The client injects its fragment as global instructions; the bundle never repeats it.
        self.assertNotIn("setup/claude-local/CLAUDE.fragment.md", profiles["claude-local"])

    def test_claude_app_profile_is_registered_with_gated_main_publication(self):
        index = json.loads(self.read(".agents/instruction-index.json"))
        self.assertEqual(
            [
                "docs/runtime-profiles/claude-app.md",
                "docs/runtime-profiles/local-agent-workspace.md",
                "setup/claude-app/README.md",
            ],
            index["runtimeProfiles"]["claude-app"],
        )
        runtime = self.bundle_text("claude-app")
        self.assertIn("# `claude-app` runtime profile", runtime)
        self.assertIn("The `claude-app` profile also maps to this mode", runtime)
        self.assertIn("pushes those commits directly to `main` from the session clone", runtime)
        self.assertIn("it never pushes `main` or merges", runtime)
        self.assertIn("core.hooksPath=setup/git-hooks", runtime)
        self.assertIn("Never fork the skill body into a Claude-app copy", runtime)
        skill = self.read(".agents/skills/agent-context-maintainer/SKILL.md")
        self.assertIn("`claude-app` cloud-clone profile", skill)

    def test_runtime_contract_uses_capability_based_lifecycle_modes(self):
        for profile in (None, *sorted(self.index["runtimeProfiles"])):
            with self.subTest(profile=profile):
                runtime = self.bundle_text(profile)
                self.assertNotIn("connector-finalization", runtime)
                self.assertIn("`local-agent-handoff`", runtime)
                self.assertIn("`chatgpt-local`, `codex-local`, `claude-local`, `copilot-local`, and `antigravity-local` profiles map to this mode", runtime)
                self.assertIn("`.agents/skills` remains authoritative", runtime)

    def test_each_local_profile_reaches_its_own_agent_context_publication_rule(self):
        baseline_rule = "**Agent Context publication:** the `chatgpt-local`, `codex-local`, `claude-local`, `copilot-local`, and `antigravity-local` profiles commit and push"
        for profile in LOCAL_PROFILES:
            for modes in (("read-only",), ("mutation",), ("planning",)):
                with self.subTest(profile=profile, modes=modes):
                    bundle = self.bundle_text(profile, modes)
                    self.assertIn("follows the profile's Agent Context publication rule", bundle)
                    if profile == "claude-app":
                        self.assertNotIn("docs/runtime-profiles/local-agent-baseline.md", self.bundle_paths(profile, modes))
                        self.assertIn("pushes those commits directly to `main` from the session clone", bundle)
                        self.assertIn("the commit and publication permission of [`claude-app.md`](claude-app.md)", bundle)
                    else:
                        self.assertIn(baseline_rule, bundle)

    def test_chatgpt_local_has_local_capabilities_without_codex_or_connector_bootstrap(self):
        paths = self.bundle_paths("chatgpt-local")
        self.assertIn("docs/runtime-profiles/local-agent-workspace.md", paths)
        self.assertIn("docs/runtime-profiles/local-agent-baseline.md", paths)
        self.assertIn("docs/permission-profiles.md", paths)
        self.assertNotIn("setup/codex-local/AGENTS.fragment.md", paths)
        self.assertNotIn("setup/codex-local/preferences/README.md", paths)
        profile = self.read("docs/runtime-profiles/chatgpt-local.md")
        self.assertIn("follow the [permission profile's rule](../permission-profiles.md#commits-reviews-and-follow-ups)", profile)
        self.assertIn("**Jira mutation:** read-only", profile)
        self.assertIn("another task's local executor is insufficient", profile)
        self.assertIn("does not install a ChatGPT-native instruction adapter", profile)

    def test_codex_startup_checks_native_instructions_separately_from_skill_trees(self):
        fragment = self.read("setup/codex-local/AGENTS.fragment.md")
        self.assertIn("scripts\\verify_codex_instructions.py", fragment)
        self.assertIn("require `status: match`", fragment)
        self.assertIn("ignores unrelated setup-state head or other-client drift", fragment)
        self.assertIn("setup/codex-local/AGENTS.fragment.md`", fragment)

    def test_cleanup_discovery_and_runtime_guard_allow_local_chatgpt_only(self):
        skill = self.read(".agents/skills/cleanup/SKILL.md")
        metadata = self.read(".agents/skills/cleanup/agents/openai.yaml")
        self.assertIn("ChatGPT local", skill.split("---")[1])
        self.assertNotIn("never ChatGPT", skill)
        self.assertIn("Run only under the `chatgpt-local`", skill)
        self.assertIn("Under `claude-app` or any runtime without a local checkout, stop", skill)
        self.assertIn('products: ["chatgpt", "codex"]', metadata)

    def test_plan_handoff_states_have_no_staged_plan(self):
        contract = self.read("docs/workspace-consumption-contract.md")
        self.assertIn("plan state (`local-uncommitted`)", contract)
        self.assertNotIn("remote-verified", contract)
        self.assertNotIn("staged-verified", contract)
        self.assertNotIn("agent-run/", contract)

    def test_claude_native_discovery_is_a_bridge_not_a_fork(self):
        setup = self.read("setup/claude-local/README.md")
        runtime = self.bundle_text("claude-local")
        self.assertIn("Do not create a second independently maintained skill copy", setup)
        self.assertIn(".claude\\skills", setup)
        self.assertIn("never fork the skill body", runtime)
        self.assertIn("`agents/openai.yaml` stays optional OpenAI/ChatGPT UI metadata", runtime)

    def test_skill_routes_declare_portable_canonical_skill_source(self):
        project = self.read("docs/route-rules.md")
        self.assertIn("portable Agent Skills", project)
        self.assertIn("canonical `SKILL.md` portable", project)
        self.assertIn("`agents/openai.yaml` metadata", project)
        self.assertIn("never a second canonical skill source", project)
        self.assertIn(
            "Do not create independently maintained ChatGPT-, Claude-, Codex-, Copilot-, or Antigravity-specific forks",
            project,
        )

    def test_maintainer_routes_claude_through_local_agent_handoff(self):
        skill = self.read(".agents/skills/agent-context-maintainer/SKILL.md")
        guide = self.read(".agents/skills/agent-context-maintainer/references/maintenance-guide.md")
        self.assertIn("`claude-local`", skill)
        self.assertNotIn("connector-finalization", skill)
        self.assertIn("`local-agent-handoff`", skill)
        self.assertIn("shared local-agent profiles `chatgpt-local`, `codex-local`, `claude-local`, `copilot-local`, and `antigravity-local`", skill)
        self.assertIn("including `claude-local`", guide)

    def test_provider_named_mode_labels_are_legacy_only(self):
        paths = [path for path in self.resolvable_paths() if path.endswith(".md")] + [
            ".agents/skills/agent-context-maintainer/SKILL.md",
            ".agents/skills/agent-context-maintainer/references/maintenance-guide.md",
        ]
        old_labels = ("chatgpt-finalization", "codex-local-handoff")
        for relative in paths:
            for number, line in enumerate(self.read(relative).splitlines(), start=1):
                if any(label in line for label in old_labels):
                    lowered = line.lower()
                    self.assertTrue(
                        "legacy" in lowered or "older" in lowered,
                        f"{relative}:{number} uses a provider-named canonical mode: {line}",
                    )

    def test_only_chatgpt_obtains_the_release_archive(self):
        bootstrap_rule = (
            "Read and change Agent Context only through this checkout; never download an Agent Context release archive."
        )
        for relative in (
            "setup/codex-local/AGENTS.fragment.md",
            "setup/claude-local/CLAUDE.fragment.md",
            "setup/copilot-local/copilot-instructions.md",
            "setup/antigravity-local/GEMINI.fragment.md",
        ):
            self.assertIn(bootstrap_rule, self.read(relative), relative)
        self.assertIn(
            "this profile never downloads an Agent Context release archive",
            self.read("docs/runtime-profiles/claude-app.md"),
        )
        workspace = self.read("docs/runtime-profiles/local-agent-workspace.md")
        self.assertIn("Never download an Agent Context release archive", workspace)
        self.assertNotIn("chatgpt-connector` obtains", workspace)
        self.assertIn("[`local-agent-workspace.md`](local-agent-workspace.md)", self.read("docs/runtime-profiles/local-agent-baseline.md"))
        self.assertFalse((ROOT / ".agents/skills/repository-workspace-setup").exists())
        maintainer = self.read(".agents/skills/agent-context-maintainer/SKILL.md")
        self.assertIn("Never download an Agent Context release archive", maintainer)
        guide = self.read(".agents/skills/agent-context-maintainer/references/maintenance-guide.md")
        self.assertIn("In `local-agent-handoff`, reread the local checkout", guide)
        self.assertIn("never download an Agent Context release archive", self.read("setup/claude-app/README.md"))
        for profile in LOCAL_PROFILES:
            with self.subTest(profile=profile):
                bundle = self.bundle_text(profile)
                self.assertIn("Never download an Agent Context release archive", bundle)

    def test_manifest_does_not_declare_vendor_fork_skills(self):
        manifest = self.read(".agents/manifest.yaml")
        for suffix in ("-claude", "-chatgpt", "-codex", "-copilot", "-antigravity"):
            self.assertNotIn(f"- name: agent-context-maintainer{suffix}", manifest)


if __name__ == "__main__":
    unittest.main()
