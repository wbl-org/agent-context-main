from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from scripts.tests.support import load_module


ROOT = Path(__file__).resolve().parents[2]


skill_sync = load_module("verify_skill_sync_claude_effort", ROOT / "scripts" / "verify_skill_sync.py")

ALPHA_SKILL = b"---\nname: alpha\ndescription: Fixture alpha skill.\n---\n\n# alpha\n"


class RepositoryRoutingTests(unittest.TestCase):
    def test_every_route_declares_a_supported_effort_for_an_existing_owner(self):
        routing = json.loads((ROOT / ".agents" / "routing.json").read_text(encoding="utf-8"))
        _, entries = skill_sync.parse_manifest(ROOT / ".agents" / "manifest.yaml")
        entry_paths = {entry.name.casefold(): ROOT / entry.path / "SKILL.md" for entry in entries}
        for route in routing["routes"]:
            with self.subTest(route=route["id"]):
                self.assertIn(route.get("claudeEffort"), skill_sync.CLAUDE_EFFORT_LEVELS)
                self.assertTrue(entry_paths[route["ownerSkill"].casefold()].is_file())
        efforts = skill_sync.claude_effort_map(ROOT)
        self.assertEqual(set(efforts), set(entry_paths))
        self.assertEqual(len(efforts), len(entries))

    def test_every_declared_skill_accepts_its_projection(self):
        _, entries = skill_sync.parse_manifest(ROOT / ".agents" / "manifest.yaml")
        paths = {entry.name.casefold(): ROOT / entry.path / "SKILL.md" for entry in entries}
        for owner, effort in skill_sync.claude_effort_map(ROOT).items():
            with self.subTest(owner=owner):
                source = paths[owner].read_bytes()
                projected = skill_sync.project_claude_effort(source, effort)
                added = [line for line in projected.splitlines() if line not in source.splitlines()]
                self.assertEqual(added, [f"effort: {effort}".encode()])
                newline = b"\r\n" if source.startswith(b"---\r\n") else b"\n"
                self.assertEqual(len(projected), len(source) + len(f"effort: {effort}".encode() + newline))

class ProjectionTests(unittest.TestCase):
    def test_effort_is_inserted_before_the_closing_delimiter(self):
        self.assertEqual(
            skill_sync.project_claude_effort(ALPHA_SKILL, "xhigh"),
            b"---\nname: alpha\ndescription: Fixture alpha skill.\neffort: xhigh\n---\n\n# alpha\n",
        )

    def test_crlf_newlines_are_preserved(self):
        source = ALPHA_SKILL.replace(b"\n", b"\r\n")
        self.assertEqual(
            skill_sync.project_claude_effort(source, "high"),
            b"---\r\nname: alpha\r\ndescription: Fixture alpha skill.\r\neffort: high\r\n---\r\n\r\n# alpha\r\n",
        )

    def test_a_closing_delimiter_at_end_of_file_is_supported(self):
        self.assertEqual(
            skill_sync.project_claude_effort(b"---\nname: alpha\n---", "medium"),
            b"---\nname: alpha\neffort: medium\n---",
        )

    def test_unprojectable_files_are_rejected(self):
        cases = {
            "byte-order mark": (b"\xef\xbb\xbf" + ALPHA_SKILL, "high"),
            "no frontmatter": (b"# alpha\n", "high"),
            "unclosed frontmatter": (b"---\nname: alpha\n", "high"),
            "existing effort": (b"---\nname: alpha\neffort: low\n---\n", "high"),
            "unsupported level": (ALPHA_SKILL, "extreme"),
        }
        for label, (content, effort) in cases.items():
            with self.subTest(case=label):
                with self.assertRaises(skill_sync.VerificationError):
                    skill_sync.project_claude_effort(content, effort)


class ModelProjectionTests(unittest.TestCase):
    def test_model_follows_effort_before_the_closing_delimiter(self):
        self.assertEqual(
            skill_sync.project_claude_effort(ALPHA_SKILL, "high", "opus"),
            b"---\nname: alpha\ndescription: Fixture alpha skill.\neffort: high\nmodel: opus\n---\n\n# alpha\n",
        )

    def test_model_alone_keeps_crlf_newlines(self):
        source = ALPHA_SKILL.replace(b"\n", b"\r\n")
        self.assertEqual(
            skill_sync.project_claude_effort(source, None, "sonnet"),
            b"---\r\nname: alpha\r\ndescription: Fixture alpha skill.\r\nmodel: sonnet\r\n---\r\n\r\n# alpha\r\n",
        )

    def test_unprojectable_models_are_rejected(self):
        cases = {
            "existing model": (b"---\nname: alpha\nmodel: haiku\n---\n", "high", "opus"),
            "unsupported model": (ALPHA_SKILL, "high", "fable"),
            "nothing to add": (ALPHA_SKILL, None, None),
        }
        for label, (content, effort, model) in cases.items():
            with self.subTest(case=label):
                with self.assertRaises(skill_sync.VerificationError):
                    skill_sync.project_claude_effort(content, effort, model)

    def test_repository_models_name_declared_skills(self):
        _, entries = skill_sync.parse_manifest(ROOT / ".agents" / "manifest.yaml")
        names = {entry.name.casefold() for entry in entries}
        models = skill_sync.claude_model_map(ROOT)
        self.assertEqual(
            models, {"bug-fixer": "opus", "task-delivery-controller": "opus", "task-resolver": "opus"}
        )
        self.assertLessEqual(set(models), names)

    def test_invalid_model_maps_fail_closed(self):
        cases = {
            "not a mapping": ["alpha"],
            "unsupported": {"alpha": "Opus"},
            "invalid owner": {"../alpha": "opus"},
            "duplicate owner": {"alpha": "opus", "Alpha": "opus"},
        }
        for label, models in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as temporary:
                repo = Path(temporary)
                (repo / ".agents").mkdir()
                (repo / ".agents" / "routing.json").write_text(
                    json.dumps({"routes": [], "skillModels": models}), encoding="utf-8"
                )
                with self.assertRaises(skill_sync.VerificationError):
                    skill_sync.claude_model_map(repo)


class SetupModelProjectionTests(unittest.TestCase):
    """The Python setup projects the same bytes as verify_skill_sync and records the model."""

    @classmethod
    def setUpClass(cls):
        import sys

        shared = str(ROOT / "setup" / "shared")
        if shared not in sys.path:
            sys.path.insert(0, shared)
        from agent_context_setup import manifest, surfaces

        cls.manifest = manifest
        cls.surfaces = surfaces

    def make_repo(self, base: Path) -> Path:
        repo = base / "repo"
        for name in ("alpha", "beta", "gamma"):
            source = repo / ".agents" / "skills" / name
            source.mkdir(parents=True)
            (source / "SKILL.md").write_bytes(ALPHA_SKILL.replace(b"alpha", name.encode()))
        (repo / ".agents" / "routing.json").write_text(
            json.dumps(
                {
                    "routes": [{"id": "alpha-route", "ownerSkill": "alpha", "claudeEffort": "high"}],
                    "skillModels": {"alpha": "opus", "beta": "haiku"},
                }
            ),
            encoding="utf-8",
        )
        return repo

    def entries(self, repo: Path) -> list:
        return [
            self.manifest.SkillEntry(name=name, relative_path=f".agents/skills/{name}",
                                     source_path=str(repo / ".agents" / "skills" / name))
            for name in ("alpha", "beta", "gamma")
        ]

    def test_native_entries_project_effort_and_model_like_verify(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            native = {entry.name: entry for entry in self.manifest.claude_native_entries(self.entries(repo), str(repo), True)}
            for name, effort, model in (("alpha", "high", "opus"), ("beta", None, "haiku")):
                with self.subTest(skill=name):
                    source = (repo / ".agents" / "skills" / name / "SKILL.md").read_bytes()
                    self.assertEqual(native[name].skill_text.encode(), skill_sync.project_claude_effort(source, effort, model))
                    self.assertEqual((native[name].skill_effort, native[name].skill_model), (effort, model))
            self.assertIsNone(native["gamma"].skill_text)
            self.assertIsNone(native["gamma"].skill_model)

    def test_disabled_bridge_projects_nothing(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            native = self.manifest.claude_native_entries(self.entries(repo), str(repo), False)
            self.assertTrue(all(entry.skill_text is None for entry in native))
            self.assertTrue(all(entry.skill_model is None for entry in native))

    def test_a_model_for_an_undeclared_skill_fails_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            with self.assertRaises(self.manifest.SetupError):
                self.manifest.claude_native_entries(self.entries(repo)[:1], str(repo), True)


class RoutingEffortMapTests(unittest.TestCase):
    def write_routing(self, repo: Path, routes: list[dict[str, object]]) -> None:
        (repo / ".agents").mkdir(parents=True, exist_ok=True)
        (repo / ".agents" / "routing.json").write_text(json.dumps({"routes": routes}), encoding="utf-8")

    def test_a_missing_registry_yields_no_efforts(self):
        with tempfile.TemporaryDirectory() as temporary:
            self.assertEqual(skill_sync.claude_effort_map(Path(temporary)), {})

    def test_routes_without_effort_are_skipped_and_owners_are_case_folded(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            self.write_routing(
                repo,
                [
                    {"id": "one", "ownerSkill": "Alpha", "claudeEffort": "xhigh"},
                    {"id": "two", "ownerSkill": "alpha", "claudeEffort": "xhigh"},
                    {"id": "three", "ownerSkill": "beta"},
                ],
            )
            self.assertEqual(skill_sync.claude_effort_map(repo), {"alpha": "xhigh"})

    def test_invalid_registries_fail_closed(self):
        cases = {
            "unsupported level": [{"id": "one", "ownerSkill": "alpha", "claudeEffort": "High"}],
            "invalid owner": [{"id": "one", "ownerSkill": "../alpha", "claudeEffort": "high"}],
            "conflicting levels": [
                {"id": "one", "ownerSkill": "alpha", "claudeEffort": "high"},
                {"id": "two", "ownerSkill": "alpha", "claudeEffort": "medium"},
            ],
        }
        for label, routes in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as temporary:
                repo = Path(temporary)
                self.write_routing(repo, routes)
                with self.assertRaises(skill_sync.VerificationError):
                    skill_sync.claude_effort_map(repo)


    def test_skill_efforts_cover_unrouted_skills(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            self.write_routing(repo, [{"id": "one", "ownerSkill": "alpha", "claudeEffort": "high"}])
            routing_path = repo / ".agents" / "routing.json"
            registry = json.loads(routing_path.read_text(encoding="utf-8"))
            registry["skillEfforts"] = {"beta": "low"}
            routing_path.write_text(json.dumps(registry), encoding="utf-8")
            self.assertEqual(skill_sync.claude_effort_map(repo), {"alpha": "high", "beta": "low"})

    def test_invalid_fallbacks_fail_closed(self):
        cases = {
            "unsupported": {"beta": "Low"},
            "invalid owner": {"../beta": "low"},
            "owner collision": {"alpha": "medium"},
        }
        for label, defaults in cases.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as temporary:
                repo = Path(temporary)
                (repo / ".agents").mkdir()
                (repo / ".agents" / "routing.json").write_text(
                    json.dumps({"routes": [{"id": "one", "ownerSkill": "alpha", "claudeEffort": "high"}],
                                "skillEfforts": defaults}), encoding="utf-8")
                with self.assertRaises(skill_sync.VerificationError):
                    skill_sync.claude_effort_map(repo)


class NativeCopyComparisonTests(unittest.TestCase):
    def make_repo(self, base: Path) -> Path:
        repo = base / "repo"
        for name in ("alpha", "beta"):
            source = repo / ".agents" / "skills" / name
            source.mkdir(parents=True)
            (source / "SKILL.md").write_bytes(ALPHA_SKILL.replace(b"alpha", name.encode()))
        (repo / ".agents" / "manifest.yaml").write_text(
            "version: 1\n"
            "skills:\n"
            "  - name: alpha\n"
            "    path: .agents/skills/alpha\n"
            "    status: mirrored-and-git-sync-enabled\n"
            "  - name: beta\n"
            "    path: .agents/skills/beta\n"
            "    status: mirrored-and-git-sync-enabled\n",
            encoding="utf-8",
        )
        (repo / ".agents" / "routing.json").write_text(
            json.dumps({"routes": [{"id": "alpha-route", "ownerSkill": "alpha", "claudeEffort": "xhigh"}]}),
            encoding="utf-8",
        )
        return repo

    def make_native_root(self, repo: Path, root: Path, alpha_skill: bytes) -> None:
        for name in ("alpha", "beta"):
            shutil.copytree(repo / ".agents" / "skills" / name, root / name)
            (root / name / ".agent-context-managed.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "repositoryIdentity": "github.com/fixture/repository",
                        "relativePath": f".agents/skills/{name}",
                        "treeSha256": "0" * 64,
                        "fileCount": 1,
                    }
                ),
                encoding="utf-8",
            )
        (root / "alpha" / "SKILL.md").write_bytes(alpha_skill)

    def compare(self, repo: Path, root: Path, profile: str) -> dict[str, dict[str, object]]:
        _, entries = skill_sync.parse_manifest(repo / ".agents" / "manifest.yaml")
        return {item["name"]: item for item in skill_sync.compare_root(entries, repo, root, profile)}

    def test_the_exact_projection_matches_under_claude_local(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            root = Path(temporary) / "native"
            self.make_native_root(repo, root, skill_sync.project_claude_effort(ALPHA_SKILL, "xhigh"))
            result = self.compare(repo, root, "claude-local")
            self.assertEqual(result["alpha"]["status"], "match")
            self.assertEqual(result["alpha"]["runtimeIgnoredPaths"], [".agent-context-managed.json", "SKILL.md"])
            self.assertEqual(result["beta"]["status"], "match")
            self.assertEqual(result["beta"]["runtimeIgnoredPaths"], [".agent-context-managed.json"])

    def test_an_unrecognised_marker_file_stays_drift(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            root = Path(temporary) / "native"
            self.make_native_root(repo, root, skill_sync.project_claude_effort(ALPHA_SKILL, "xhigh"))
            (root / "beta" / ".agent-context-managed.json").write_text("not a marker\n", encoding="utf-8")
            result = self.compare(repo, root, "claude-local")["beta"]
            self.assertEqual(result["status"], "drift")
            self.assertEqual(result["blockingDifferentPaths"], [".agent-context-managed.json"])

    def test_the_projection_is_drift_for_the_default_profile(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            root = Path(temporary) / "native"
            self.make_native_root(repo, root, skill_sync.project_claude_effort(ALPHA_SKILL, "xhigh"))
            result = self.compare(repo, root, "default")
            self.assertEqual(result["alpha"]["status"], "drift")
            self.assertEqual(result["alpha"]["blockingDifferentPaths"], ["SKILL.md"])
            self.assertEqual(result["alpha"]["runtimeIgnoredPaths"], [".agent-context-managed.json"])
            self.assertEqual(result["beta"]["status"], "match")
            self.assertEqual(result["beta"]["runtimeIgnoredPaths"], [".agent-context-managed.json"])

    def test_an_unrecognised_marker_file_stays_drift_for_the_default_profile(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            root = Path(temporary) / "native"
            self.make_native_root(repo, root, ALPHA_SKILL)
            (root / "beta" / ".agent-context-managed.json").write_text("not a marker\n", encoding="utf-8")
            result = self.compare(repo, root, "default")
            self.assertEqual(result["alpha"]["status"], "match")
            self.assertEqual(result["beta"]["status"], "drift")
            self.assertEqual(result["beta"]["blockingDifferentPaths"], [".agent-context-managed.json"])

    def test_a_stale_level_or_another_edit_stays_drift(self):
        cases = {
            "stale level": skill_sync.project_claude_effort(ALPHA_SKILL, "high"),
            "other edit": skill_sync.project_claude_effort(ALPHA_SKILL + b"edited\n", "xhigh"),
        }
        for label, alpha_skill in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as temporary:
                repo = self.make_repo(Path(temporary))
                root = Path(temporary) / "native"
                self.make_native_root(repo, root, alpha_skill)
                result = self.compare(repo, root, "claude-local")["alpha"]
                self.assertEqual(result["status"], "drift")
                self.assertEqual(result["blockingDifferentPaths"], ["SKILL.md"])

    def test_an_effort_on_a_skill_without_a_route_stays_drift(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            root = Path(temporary) / "native"
            self.make_native_root(repo, root, ALPHA_SKILL)
            beta_skill = (repo / ".agents" / "skills" / "beta" / "SKILL.md").read_bytes()
            (root / "beta" / "SKILL.md").write_bytes(skill_sync.project_claude_effort(beta_skill, "xhigh"))
            self.assertEqual(self.compare(repo, root, "claude-local")["beta"]["status"], "drift")

    def set_models(self, repo: Path, models: dict[str, str]) -> None:
        routing_path = repo / ".agents" / "routing.json"
        registry = json.loads(routing_path.read_text(encoding="utf-8"))
        registry["skillModels"] = models
        routing_path.write_text(json.dumps(registry), encoding="utf-8")

    def test_the_effort_and_model_projection_matches_under_claude_local(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = self.make_repo(Path(temporary))
            self.set_models(repo, {"alpha": "opus", "beta": "haiku"})
            root = Path(temporary) / "native"
            self.make_native_root(repo, root, skill_sync.project_claude_effort(ALPHA_SKILL, "xhigh", "opus"))
            beta_skill = (repo / ".agents" / "skills" / "beta" / "SKILL.md").read_bytes()
            (root / "beta" / "SKILL.md").write_bytes(skill_sync.project_claude_effort(beta_skill, None, "haiku"))
            result = self.compare(repo, root, "claude-local")
            self.assertEqual(result["alpha"]["status"], "match")
            self.assertEqual(result["beta"]["status"], "match")
            self.assertIn("SKILL.md", result["beta"]["runtimeIgnoredPaths"])

    def test_a_missing_or_stale_model_stays_drift(self):
        cases = {
            "missing model": skill_sync.project_claude_effort(ALPHA_SKILL, "xhigh"),
            "stale model": skill_sync.project_claude_effort(ALPHA_SKILL, "xhigh", "sonnet"),
        }
        for label, alpha_skill in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as temporary:
                repo = self.make_repo(Path(temporary))
                self.set_models(repo, {"alpha": "opus"})
                root = Path(temporary) / "native"
                self.make_native_root(repo, root, alpha_skill)
                self.assertEqual(self.compare(repo, root, "claude-local")["alpha"]["status"], "drift")


if __name__ == "__main__":
    unittest.main()
