from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import instruction_drift
from scripts.tests.support import git

RULE = "Every commit pushed to main needs an independent approval by a context that did not author it, recorded before the push."
EDITED_RULE = "Every commit pushed to main needs an independent approval by a context that did not author it, recorded after the push."
CLAUDE_FRAGMENT = "## Agent Context bootstrap\n\n- Profile `{{PERMISSION_PROFILE}}` from `{{REPOSITORY_PATH}}\\docs\\guide.md`.\n"
SETTINGS_FRAGMENT = {
    "theme": "dark",
    "env": {"BASH_MAX_OUTPUT_LENGTH": "16000"},
    "permissions": {"deny": ["mcp__codegraph"]},
}
DAY = 86400
NOW = 1_800_000_000


class DriftCase(unittest.TestCase):
    def repository(self, files: dict[str, str]) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        git(root, "init", "--quiet")
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text, encoding="utf-8")
        git(root, "add", "--all")
        return root

    def kinds(self, report: dict, kind: str) -> list[dict]:
        return [finding for finding in report["findings"] if finding["kind"] == kind]


class RepositoryScanTest(DriftCase):
    def test_backticked_path_naming_no_file_is_a_dead_path(self) -> None:
        root = self.repository({"docs/a.md": "Read `docs/missing.md` and `docs/b.md` first.\n", "docs/b.md": "Text.\n"})

        report = instruction_drift.scan_repository(root)

        self.assertEqual(["docs/a.md|docs/missing.md"], [finding["id"] for finding in self.kinds(report, "dead-path")])
        self.assertEqual(["docs/a.md:1"], self.kinds(report, "dead-path")[0]["locations"])

    def test_skill_relative_path_and_script_paths_are_not_reported(self) -> None:
        root = self.repository({
            ".agents/skills/tool/SKILL.md": "Run `scripts/helper.py`, then `scripts/absent.py` and `references/guide.md`.\n",
            ".agents/skills/tool/scripts/helper.py": "",
            ".agents/skills/tool/references/guide.md": "Guide.\n",
        })

        report = instruction_drift.scan_repository(root)

        self.assertEqual([], self.kinds(report, "dead-path"))

    def test_fragment_placeholder_path_is_checked_against_the_repository(self) -> None:
        root = self.repository({
            "setup/claude-local/CLAUDE.fragment.md": "- Read `{{REPOSITORY_PATH}}\\docs\\gone.md` and `{{REPOSITORY_PATH}}\\docs\\here.md`.\n",
            "docs/here.md": "Here.\n",
        })

        report = instruction_drift.scan_repository(root)

        self.assertEqual(["setup/claude-local/CLAUDE.fragment.md|docs/gone.md"], [finding["id"] for finding in self.kinds(report, "dead-path")])

    def test_placeholder_path_ignores_trailing_punctuation_and_paths_outside_the_checkout(self) -> None:
        root = self.repository({
            "setup/claude-local/CLAUDE.fragment.md": (
                "- See ({{REPOSITORY_PATH}}\\docs\\here.md). Then {{REPOSITORY_PATH}}\\docs\\here.md, "
                "{{REPOSITORY_PATH}}\\docs\\here.md; and {{REPOSITORY_PATH}}\\..\\agent-context-logs.\n"
            ),
            "docs/here.md": "Here.\n",
        })

        report = instruction_drift.scan_repository(root)

        self.assertEqual([], self.kinds(report, "dead-path"))

    def test_backticked_path_with_line_range_is_checked_without_it(self) -> None:
        root = self.repository({"docs/a.md": "See `docs/missing.md:12-20` and `docs/b.md:3`.\n", "docs/b.md": "Text.\n"})

        report = instruction_drift.scan_repository(root)

        self.assertEqual(["docs/a.md|docs/missing.md"], [finding["id"] for finding in self.kinds(report, "dead-path")])

    def test_main_exits_two_when_a_file_cannot_be_read(self) -> None:
        root = self.repository({"docs/a.md": "Text.\n"})

        with mock.patch.object(instruction_drift, "scan_repository", side_effect=PermissionError("denied")), redirect_stderr(io.StringIO()):
            status = instruction_drift.main(["repo", "--root", str(root)])

        self.assertEqual(2, status)

    def test_main_expands_home_in_local_paths(self) -> None:
        root = self.repository({"docs/a.md": "Text.\n"})
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        scan = mock.Mock(return_value=instruction_drift.build_report("local", []))
        arguments = ["local", "--root", str(root), "--claude-home", "~/.claude", "--agents-path", "~/.agents", "--history", "~/.agents/h.json"]

        with mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}), mock.patch.object(instruction_drift, "scan_local", scan), redirect_stdout(io.StringIO()):
            instruction_drift.main(arguments)

        _, claude_home, agents, allowlist, _ = scan.call_args.args
        self.assertEqual(
            (home / ".claude", home / ".agents", home / ".agents" / instruction_drift.LOCAL_ALLOWLIST_NAME, home / ".agents" / "h.json"),
            (claude_home, agents, allowlist, scan.call_args.kwargs["history"]),
        )

    def test_quoted_section_must_be_a_heading_or_bold_label_of_its_file(self) -> None:
        root = self.repository({
            "docs/target.md": "# Target\n\n## Agent teams (Claude Code)\n\n- **Reference freshness:** current.\n",
            "docs/source.md": (
                "See \"Agent teams\" in `docs/target.md`, \"Reference freshness\" of [x](target.md), "
                "and \"Lost section\" of [x](target.md).\n"
            ),
        })

        report = instruction_drift.scan_repository(root)

        self.assertEqual(["docs/source.md|docs/target.md#Lost section"], [finding["id"] for finding in self.kinds(report, "dead-section")])

    def test_routing_owner_and_named_skill_without_skill_file_are_dead_skills(self) -> None:
        root = self.repository({
            ".agents/routing.json": json.dumps({"routes": [{"id": "a", "ownerSkill": "present-skill"}, {"id": "b", "ownerSkill": "gone-skill"}]}),
            ".agents/skills/present-skill/SKILL.md": "Use the `present-skill` skill, never skill `ghost-skill`.\n",
        })

        report = instruction_drift.scan_repository(root)

        self.assertEqual(
            {".agents/routing.json|gone-skill", ".agents/skills/present-skill/SKILL.md|ghost-skill"},
            {finding["id"] for finding in self.kinds(report, "dead-skill")},
        )

    def test_rule_held_by_two_files_is_a_duplicate(self) -> None:
        root = self.repository({"docs/a.md": f"- {RULE}\n", ".agents/preferences.md": f"{RULE}\n"})

        report = instruction_drift.scan_repository(root)

        duplicates = self.kinds(report, "duplicate")
        self.assertEqual(1, len(duplicates))
        self.assertEqual(["docs/a.md:1", ".agents/preferences.md:1"], sorted(duplicates[0]["locations"], key=lambda item: item.startswith(".")))

    def test_rule_copied_only_between_client_fragments_is_not_a_duplicate(self) -> None:
        root = self.repository({
            "setup/codex-local/AGENTS.fragment.md": f"- {RULE}\n",
            "setup/copilot-local/copilot-instructions.md": f"- {RULE}\n",
        })

        report = instruction_drift.scan_repository(root)

        self.assertEqual([], self.kinds(report, "duplicate"))

    def test_edited_copy_is_a_divergent_copy(self) -> None:
        root = self.repository({"docs/a.md": f"{RULE}\n", "docs/b.md": f"{EDITED_RULE}\n"})

        report = instruction_drift.scan_repository(root)

        divergent = self.kinds(report, "divergent-copy")
        self.assertEqual(1, len(divergent))
        self.assertEqual({"docs/a.md:1", "docs/b.md:1"}, set(divergent[0]["locations"]))
        self.assertEqual([], self.kinds(report, "duplicate"))

    def test_short_units_and_tables_are_not_compared(self) -> None:
        row = f"| {RULE} |"
        root = self.repository({"docs/a.md": f"Too short to compare here.\n\n{row}\n", "docs/b.md": f"Too short to compare here.\n\n{row}\n"})

        report = instruction_drift.scan_repository(root)

        self.assertEqual([], self.kinds(report, "duplicate"))

    def test_allowlisted_finding_is_dropped_and_unmatched_entry_is_stale(self) -> None:
        files = {"docs/a.md": f"{RULE}\n", "docs/b.md": f"{RULE}\n"}
        duplicate_id = self.kinds(instruction_drift.scan_repository(self.repository(files)), "duplicate")[0]["id"]
        allowlist = {"schemaVersion": 1, "accepted": [
            {"kind": "duplicate", "id": duplicate_id, "reason": "kept on purpose"},
            {"kind": "dead-path", "id": "docs/a.md|docs/old.md", "reason": "fixed since"},
        ]}
        root = self.repository({**files, instruction_drift.ALLOWLIST_PATH: json.dumps(allowlist)})

        report = instruction_drift.scan_repository(root)

        self.assertEqual([], self.kinds(report, "duplicate"))
        self.assertEqual(["dead-path|docs/a.md|docs/old.md"], [finding["id"] for finding in self.kinds(report, "stale-allowlist")])

    def test_malformed_allowlist_stops_the_scan(self) -> None:
        root = self.repository({instruction_drift.ALLOWLIST_PATH: json.dumps({"accepted": [{"kind": "duplicate"}]})})

        with self.assertRaises(instruction_drift.DriftError):
            instruction_drift.scan_repository(root)

    def test_main_exits_one_on_errors_and_writes_report_and_summary(self) -> None:
        root = self.repository({"docs/a.md": "Read `docs/missing.md`.\n"})
        output, summary = root / "report.json", root / "summary.md"

        with redirect_stdout(io.StringIO()):
            status = instruction_drift.main(["repo", "--root", str(root), "--output", str(output), "--markdown", str(summary)])

        self.assertEqual(1, status)
        self.assertEqual(1, json.loads(output.read_text(encoding="utf-8"))["errorCount"])
        self.assertIn("`dead-path` docs/a.md:1: `docs/missing.md`", summary.read_text(encoding="utf-8"))

    def test_main_exits_zero_without_errors(self) -> None:
        root = self.repository({"docs/a.md": "Nothing to report.\n"})

        with redirect_stdout(io.StringIO()):
            status = instruction_drift.main(["repo", "--root", str(root)])

        self.assertEqual(0, status)


class LocalScanTest(DriftCase):
    def workstation(self, claude_md: str, settings: dict) -> tuple[Path, Path, Path]:
        root = self.repository({
            instruction_drift.CLAUDE_FRAGMENT: CLAUDE_FRAGMENT,
            instruction_drift.SETTINGS_FRAGMENT: json.dumps(SETTINGS_FRAGMENT),
            "docs/guide.md": f"{RULE}\n",
        })
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name) / ".claude"
        home.mkdir()
        (home / "CLAUDE.md").write_text(claude_md, encoding="utf-8")
        (home / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        return root, home, Path(temporary.name) / ".agents"

    def managed(self, root: Path, agents: Path) -> str:
        rendered = instruction_drift.render_claude_fragment(root, str(agents), "trusted")
        return f"{instruction_drift.CLAUDE_START}\n{rendered}\n{instruction_drift.CLAUDE_END}\n"

    def scan(self, root: Path, home: Path, agents: Path) -> dict:
        return instruction_drift.scan_local(root, home, agents, agents / "allowlist.json", NOW, permission_profile="trusted")

    def memory(self, home: Path, project: str, name: str, text: str, index: str | None = None) -> None:
        folder = home / "projects" / project / "memory"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
        (folder / "MEMORY.md").write_text(index if index is not None else f"- [{name}]({name}) — hook\n", encoding="utf-8")

    def test_current_workstation_has_no_finding(self) -> None:
        root, home, agents = self.workstation("", {**SETTINGS_FRAGMENT, "permissions": {"deny": ["Bash(git push --force)", "mcp__codegraph"], "allow": []}})
        (home / "CLAUDE.md").write_text(self.managed(root, agents) + "\n## CodeGraph\n\nInstaller text.\n", encoding="utf-8")

        report = self.scan(root, home, agents)

        self.assertEqual([], report["findings"])

    def test_edited_managed_block_and_unmanaged_section_are_reported(self) -> None:
        root, home, agents = self.workstation("", SETTINGS_FRAGMENT)
        edited = self.managed(root, agents).replace("Profile", "Profil")
        (home / "CLAUDE.md").write_text(edited + "\n## My rules\n\nAlways do X.\n", encoding="utf-8")

        report = self.scan(root, home, agents)

        self.assertEqual(["CLAUDE.md|block"], [finding["id"] for finding in self.kinds(report, "claude-md-block")])
        self.assertEqual(["CLAUDE.md|My rules"], [finding["id"] for finding in self.kinds(report, "claude-md-unmanaged")])

    def test_settings_value_drift_and_unmanaged_keys_are_reported(self) -> None:
        root, home, agents = self.workstation("", {"theme": "light", "env": {"BASH_MAX_OUTPUT_LENGTH": "16000", "MY_VAR": "1"}, "permissions": {"deny": []}, "custom": True})
        (home / "CLAUDE.md").write_text(self.managed(root, agents), encoding="utf-8")

        report = self.scan(root, home, agents)

        self.assertEqual({"settings.json|/theme", "settings.json|/permissions/deny"}, {finding["id"] for finding in self.kinds(report, "settings-drift")})
        self.assertEqual({"settings.json|/custom", "settings.json|/env/MY_VAR"}, {finding["id"] for finding in self.kinds(report, "settings-unmanaged")})

    def test_a_marketplace_entry_is_compared_whole(self) -> None:
        entry = {"source": {"source": "directory", "path": "{{repositoryPath}}"}}
        root = self.repository({instruction_drift.SETTINGS_FRAGMENT: json.dumps({"extraKnownMarketplaces": {"example": entry}})})
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        cases = (
            ({"source": {"source": "directory", "path": str(root)}}, []),
            ({"source": {"source": "directory", "path": str(root), "repo": "example-owner/example-repo"}}, ["settings.json|/extraKnownMarketplaces/example"]),
            ({"source": {"source": "directory", "path": str(root)}, "autoUpdate": True}, ["settings.json|/extraKnownMarketplaces/example"]),
            ({"source": {"source": "directory", "path": "D:/elsewhere"}}, ["settings.json|/extraKnownMarketplaces/example"]),
        )
        for installed, expected in cases:
            with self.subTest(installed=installed):
                (home / "settings.json").write_text(json.dumps({"extraKnownMarketplaces": {"example": installed}}), encoding="utf-8")
                findings = instruction_drift.settings_findings(root, home)
                self.assertEqual(expected, [finding["id"] for finding in findings if finding["kind"] == "settings-drift"])

    def test_per_model_value_of_a_fragment_key_is_shadowed(self) -> None:
        root, home, agents = self.workstation("", {**SETTINGS_FRAGMENT, "modelSettings": {"model-a": {"theme": "auto", "effortLevel": "high"}}})
        (home / "CLAUDE.md").write_text(self.managed(root, agents), encoding="utf-8")

        report = self.scan(root, home, agents)

        self.assertEqual(["settings.json|/modelSettings/model-a/theme"], [finding["id"] for finding in self.kinds(report, "settings-shadowed")])

    def test_startup_context_is_the_median_first_call_and_history_keeps_the_trend(self) -> None:
        root, home, agents = self.workstation("", SETTINGS_FRAGMENT)
        (home / "CLAUDE.md").write_text(self.managed(root, agents), encoding="utf-8")
        project = home / "projects" / "C--repo"
        project.mkdir(parents=True)
        for name, tokens in (("a", 1000), ("b", 3000), ("c", 2000)):
            events = [
                {"type": "user", "message": {"content": "hi"}},
                {"type": "assistant", "isSidechain": True, "message": {"model": "m", "usage": {"input_tokens": 99}}},
                {"type": "assistant", "message": {"model": "m", "usage": {"input_tokens": 10, "cache_creation_input_tokens": tokens - 10, "cache_read_input_tokens": 0}}},
                {"type": "assistant", "message": {"model": "m", "usage": {"input_tokens": 50000}}},
            ]
            transcript = project / f"{name}.jsonl"
            transcript.write_text("\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8")
            os.utime(transcript, (NOW - DAY, NOW - DAY))
        history = agents / "history.json"
        history.parent.mkdir()
        history.write_text(json.dumps({"schemaVersion": 1, "entries": [{"date": "2000-01-01", "medianTokens": 1500, "sessions": 2}]}), encoding="utf-8")

        report = instruction_drift.scan_local(root, home, agents, agents / "allowlist.json", NOW, permission_profile="trusted", history=history)

        startup = report["metrics"]["startupContext"]
        self.assertEqual((3, 2000, 500), (startup["sessions"], startup["medianTokens"], startup["deltaTokens"]))
        self.assertEqual(2, len(json.loads(history.read_text(encoding="utf-8"))["entries"]))

    def test_memories_are_classified(self) -> None:
        root, home, agents = self.workstation("", SETTINGS_FRAGMENT)
        (home / "CLAUDE.md").write_text(self.managed(root, agents), encoding="utf-8")
        self.memory(home, "C--repo-one", "rule.md", f"---\nname: rule\nmetadata:\n  type: feedback\n---\n\n{RULE}\n")
        self.memory(home, "C--repo-two", "taste.md", "---\nname: taste\ntype: feedback\n---\n\nPrefer tabs over spaces in generated tables of quarterly invoices.\n", index="- [gone](gone.md)\n")
        self.memory(home, "C--repo-three", "who.md", "---\nname: who\ntype: user\n---\n\nThe user reads reports on a phone between meetings.\n")
        self.memory(home, "C--Users-x-AppData-Local-Temp-skill-eval-case", "noise.md", "---\nname: noise\n---\n\nTemporary.\n")

        report = self.scan(root, home, agents)

        self.assertEqual(["docs/guide.md:1 (1.00)"], self.kinds(report, "memory-overlaps-rule")[0]["matches"])
        promotions = {finding["locations"][0]: finding["type"] for finding in self.kinds(report, "memory-promotion")}
        self.assertEqual({"C--repo-two/taste.md": "feedback", "C--repo-three/who.md": "user"}, promotions)
        self.assertEqual({"C--repo-two/gone.md|missing", "C--repo-two/taste.md|unlisted"}, {finding["id"] for finding in self.kinds(report, "memory-index")})
        self.assertEqual(1, self.kinds(report, "temporary-project-memory")[0]["files"])

    def test_same_memory_in_two_projects_is_a_memory_duplicate(self) -> None:
        root, home, agents = self.workstation("", SETTINGS_FRAGMENT)
        (home / "CLAUDE.md").write_text(self.managed(root, agents), encoding="utf-8")
        text = "---\nname: style\ntype: user\n---\n\nThe user reviews dashboards weekly and wants charts sorted by quarterly revenue.\n"
        self.memory(home, "C--repo-one", "style.md", text)
        self.memory(home, "C--repo-two", "style.md", text)

        report = self.scan(root, home, agents)

        self.assertEqual(1, len(self.kinds(report, "memory-duplicate")))

    def test_backups_are_counted_per_file(self) -> None:
        root, home, agents = self.workstation("", SETTINGS_FRAGMENT)
        (home / "CLAUDE.md").write_text(self.managed(root, agents), encoding="utf-8")
        for stamp, age in (("20261101-100000000", 30), ("20261120-100000000", 10)):
            backup = home / f"CLAUDE.md.backup-{stamp}"
            backup.write_text("old", encoding="utf-8")
            os.utime(backup, (NOW - age * DAY, NOW - age * DAY))
        (home / "settings.json.bak-doctor").write_text("{}", encoding="utf-8")

        report = self.scan(root, home, agents)

        self.assertEqual([{"kind": "backups", "id": "CLAUDE.md.backup-*", "locations": [str(home)], "count": 2, "oldestDays": 30}], self.kinds(report, "backups"))

    def test_accepted_memory_is_silent_until_its_content_changes(self) -> None:
        root, home, agents = self.workstation("", SETTINGS_FRAGMENT)
        (home / "CLAUDE.md").write_text(self.managed(root, agents), encoding="utf-8")
        self.memory(home, "C--repo", "taste.md", "---\nname: taste\ntype: feedback\n---\n\nPrefer short project-specific labels in the sidebar.\n")
        identifier = self.kinds(self.scan(root, home, agents), "memory-promotion")[0]["id"]
        agents.mkdir()
        (agents / "allowlist.json").write_text(json.dumps({"accepted": [{"kind": "memory-promotion", "id": identifier, "reason": "project-specific"}]}), encoding="utf-8")

        silent = self.scan(root, home, agents)
        self.memory(home, "C--repo", "taste.md", "---\nname: taste\ntype: feedback\n---\n\nPrefer long labels in the sidebar.\n")
        changed = self.scan(root, home, agents)

        self.assertEqual([], self.kinds(silent, "memory-promotion"))
        self.assertEqual(1, len(self.kinds(changed, "memory-promotion")))


if __name__ == "__main__":
    unittest.main()
