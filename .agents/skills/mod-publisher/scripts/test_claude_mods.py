from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import claude_mods as cm

CLI = "claude-test"
CANARY = "canary-4e1d"
PLAIN_SOURCE = "https://example.test/acme/marketplace.git"
GIT_SOURCE = f"https://someone:{CANARY}@example.test/acme/marketplace.git"
REAL_TIME_REDACTION_DEADLINE = 2


def make_mod(folder: Path, name: str = "steps-band", description: str = "A band.") -> Path:
    mod = folder / name
    (mod / ".claude-plugin" / "types" / "claude-code").mkdir(parents=True)
    (mod / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": name, "version": "0.1.0", "description": description}), encoding="utf-8"
    )
    (mod / ".claude-plugin" / "types" / "claude-code" / "index.d.ts").write_text("export {}", encoding="utf-8")
    (mod / "tsconfig.json").write_text('{"extends": "./.claude-plugin/types/tsconfig.json"}', encoding="utf-8")
    (mod / "hooks").mkdir()
    (mod / "hooks" / "hooks.json").write_text('{"modules": ["./register.tsx"]}', encoding="utf-8")
    (mod / "hooks" / "register.tsx").write_text("export const register = () => {}", encoding="utf-8")
    (mod / "tests").mkdir()
    (mod / "tests" / "band.test.tsx").write_text("test('x', () => {})", encoding="utf-8")
    return mod


def list_external(root: Path, name: str = "radar", repo: str = "acme/radar") -> None:
    marketplace_path = root / ".claude-plugin" / "marketplace.json"
    marketplace = json.loads(marketplace_path.read_text(encoding="utf-8"))
    marketplace["plugins"].append({"name": name, "source": {"source": "github", "repo": repo}})
    marketplace_path.write_text(json.dumps(marketplace), encoding="utf-8")


def list_skills_plugin(root: Path, skills: list[str] | None = None) -> None:
    for folder in ("bug-fixer", "repositories/acme__app/app-map"):
        skill = root / ".agents" / "skills" / folder
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: x\n---\n", encoding="utf-8")
    manifest = {
        "name": "agent-context",
        "skills": skills if skills is not None else ["./.agents/skills/", "./.agents/skills/repositories/acme__app/"],
    }
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    marketplace_path = root / ".claude-plugin" / "marketplace.json"
    marketplace = json.loads(marketplace_path.read_text(encoding="utf-8"))
    marketplace["plugins"].insert(0, {"name": "agent-context", "source": "./"})
    marketplace_path.write_text(json.dumps(marketplace), encoding="utf-8")


def parse_reports(text: str) -> list[dict]:
    decoder = json.JSONDecoder()
    reports, rest = [], text.strip()
    while rest:
        report, end = decoder.raw_decode(rest)
        reports.append(report)
        rest = rest[end:].lstrip()
    return reports


class FakeRunner:
    def __init__(self, answers: dict[tuple[str, ...], tuple[int, str]] | None = None) -> None:
        self.answers = answers or {}
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, args):
        call = tuple(args[1:])
        self.calls.append(call)
        code, stdout = self.answers.get(call, (0, ""))
        return subprocess.CompletedProcess(list(args), code, stdout, "")

    def writes(self) -> list[tuple[str, ...]]:
        return [call for call in self.calls if "--json" not in call]


class StageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.dev = base / "dev-mods"
        self.root = base / "agent-context"
        self.root.mkdir()
        self.source = make_mod(self.dev)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_stage_copies_the_source_without_generated_files_and_lists_the_mod(self) -> None:
        report = cm.stage(self.source, self.root)

        target = self.root / "claude-mods" / "steps-band"
        self.assertEqual(report["marketplaceEntry"], "added")
        self.assertEqual(
            report["files"],
            [".claude-plugin/plugin.json", "hooks/hooks.json", "hooks/register.tsx", "tests/band.test.tsx"],
        )
        self.assertFalse((target / "tsconfig.json").exists())
        self.assertFalse((target / ".claude-plugin" / "types").exists())
        marketplace = json.loads((self.root / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(marketplace["name"], "agent-context")
        self.assertEqual(
            marketplace["plugins"],
            [{"name": "steps-band", "source": "./claude-mods/steps-band", "description": "A band."}],
        )

    def test_staging_again_replaces_the_folder_and_keeps_one_entry(self) -> None:
        cm.stage(self.source, self.root)
        (self.source / "tests" / "band.test.tsx").unlink()

        report = cm.stage(self.source, self.root)

        self.assertEqual(report["marketplaceEntry"], "unchanged")
        self.assertFalse((self.root / "claude-mods" / "steps-band" / "tests" / "band.test.tsx").exists())
        marketplace = json.loads((self.root / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(len(marketplace["plugins"]), 1)

    def test_a_new_description_updates_the_entry_and_entries_stay_sorted(self) -> None:
        cm.stage(self.source, self.root)
        cm.stage(make_mod(self.dev, "a-first", "First."), self.root)
        manifest = self.source / ".claude-plugin" / "plugin.json"
        manifest.write_text(json.dumps({"name": "steps-band", "description": "Better band."}), encoding="utf-8")

        report = cm.stage(self.source, self.root)

        marketplace = json.loads((self.root / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(report["marketplaceEntry"], "updated")
        self.assertEqual([entry["name"] for entry in marketplace["plugins"]], ["a-first", "steps-band"])
        self.assertEqual(marketplace["plugins"][1]["description"], "Better band.")

    def test_a_name_that_is_not_kebab_case_is_refused_before_any_write(self) -> None:
        manifest = self.source / ".claude-plugin" / "plugin.json"
        manifest.write_text(json.dumps({"name": "Steps_Band"}), encoding="utf-8")

        with self.assertRaises(cm.Refused):
            cm.stage(self.source, self.root)
        self.assertFalse((self.root / "claude-mods").exists())
        self.assertFalse((self.root / ".claude-plugin").exists())

    def test_a_name_with_a_trailing_newline_is_refused_before_any_write(self) -> None:
        manifest = self.source / ".claude-plugin" / "plugin.json"
        manifest.write_text(json.dumps({"name": "steps-band\n"}), encoding="utf-8")

        with self.assertRaises(cm.Refused):
            cm.stage(self.source, self.root)
        self.assertFalse((self.root / "claude-mods").exists())

    def test_version_control_environment_and_dependency_files_are_not_published(self) -> None:
        for relative in (".git/config", ".env", ".env.local", "node_modules/dep/index.js", "hooks/__pycache__/x.pyc"):
            leaked = self.source / relative
            leaked.parent.mkdir(parents=True, exist_ok=True)
            leaked.write_text("secret", encoding="utf-8")

        report = cm.stage(self.source, self.root)

        self.assertEqual(
            report["files"],
            [".claude-plugin/plugin.json", "hooks/hooks.json", "hooks/register.tsx", "tests/band.test.tsx"],
        )
        target = self.root / "claude-mods" / "steps-band"
        for relative in (".git", ".env", ".env.local", "node_modules"):
            self.assertFalse((target / relative).exists())

    def test_a_symbolic_link_is_refused_and_the_published_mod_is_kept(self) -> None:
        cm.stage(self.source, self.root)
        target = self.root / "claude-mods" / "steps-band"
        outside = Path(self.temp.name) / "outside.txt"
        outside.write_text("private", encoding="utf-8")
        link = self.source / "hooks" / "link.txt"
        try:
            link.symlink_to(outside)
            is_symlink = Path.is_symlink
        except (OSError, NotImplementedError):
            link.write_text("private", encoding="utf-8")

            def is_symlink(path: Path) -> bool:
                return path.name == "link.txt"

        with mock.patch.object(Path, "is_symlink", is_symlink):
            with self.assertRaises(cm.Refused) as refusal:
                cm.stage(self.source, self.root)

        self.assertIn("symbolic link", str(refusal.exception))
        self.assertTrue((target / "hooks" / "register.tsx").is_file())
        self.assertFalse((target / "hooks" / "link.txt").exists())

    @unittest.skipUnless(os.name == "nt", "Windows junction")
    def test_a_junction_is_refused_before_it_is_entered(self) -> None:
        import _winapi

        cm.stage(self.source, self.root)
        target = self.root / "claude-mods" / "steps-band"
        outside = Path(self.temp.name) / "private"
        outside.mkdir()
        (outside / "private.txt").write_text("private", encoding="utf-8")
        _winapi.CreateJunction(str(outside), str(self.source / "data"))
        entered = []
        scandir = os.scandir

        def recording_scandir(path):
            entered.append(Path(path))
            return scandir(path)

        with mock.patch.object(cm.os, "scandir", recording_scandir), self.assertRaises(cm.Refused) as refusal:
            cm.mod_files(self.source)
        self.assertIn("junction", str(refusal.exception))
        self.assertNotIn(self.source / "data", entered)
        with self.assertRaises(cm.Refused):
            cm.stage(self.source, self.root)
        self.assertFalse((target / "data").exists())
        self.assertTrue((outside / "private.txt").is_file())

    def test_a_failed_copy_leaves_the_published_mod_intact(self) -> None:
        cm.stage(self.source, self.root)
        target = self.root / "claude-mods" / "steps-band"
        (self.source / "hooks" / "register.tsx").write_text("export const changed = 1", encoding="utf-8")
        copies = []
        real_copy = shutil.copyfile

        def failing_copy(source: Path, destination: Path) -> None:
            copies.append(destination)
            if len(copies) > 1:
                raise OSError("disk full")
            real_copy(source, destination)

        with mock.patch.object(cm.shutil, "copyfile", failing_copy):
            with self.assertRaises(cm.CommandError):
                cm.stage(self.source, self.root)

        self.assertEqual((target / "hooks" / "register.tsx").read_text(encoding="utf-8"), "export const register = () => {}")
        self.assertEqual(sorted(path.name for path in (self.root / "claude-mods").iterdir()), ["steps-band"])

    def test_staging_the_published_folder_onto_itself_is_refused(self) -> None:
        cm.stage(self.source, self.root)

        with self.assertRaises(cm.Refused):
            cm.stage(self.root / "claude-mods" / "steps-band", self.root)

    def test_a_source_inside_the_published_folder_is_refused_and_kept(self) -> None:
        cm.stage(self.source, self.root)
        inner = make_mod(self.root / "claude-mods" / "steps-band" / "nested")

        with self.assertRaises(cm.Refused):
            cm.stage(inner, self.root)
        self.assertTrue((inner / ".claude-plugin" / "plugin.json").is_file())


    def test_a_mod_listed_from_its_own_github_repository_is_refused_without_changes(self) -> None:
        cm.stage(self.source, self.root)
        list_external(self.root)
        marketplace_path = self.root / ".claude-plugin" / "marketplace.json"
        before = marketplace_path.read_text(encoding="utf-8")

        with self.assertRaises(cm.Refused) as refusal:
            cm.stage(make_mod(self.dev, "radar"), self.root)

        self.assertIn("acme/radar", str(refusal.exception))
        self.assertIn("change and test it in acme/radar", str(refusal.exception))
        self.assertFalse((self.root / "claude-mods" / "radar").exists())
        self.assertEqual(marketplace_path.read_text(encoding="utf-8"), before)

    def test_a_mod_named_after_the_skills_plugin_is_refused_without_changes(self) -> None:
        cm.stage(self.source, self.root)
        list_skills_plugin(self.root)
        marketplace_path = self.root / ".claude-plugin" / "marketplace.json"
        before = marketplace_path.read_text(encoding="utf-8")

        with self.assertRaises(cm.Refused) as refusal:
            cm.stage(make_mod(self.dev, "agent-context"), self.root)

        self.assertIn("skills plugin", str(refusal.exception))
        self.assertFalse((self.root / "claude-mods" / "agent-context").exists())
        self.assertEqual(marketplace_path.read_text(encoding="utf-8"), before)


class CheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.root = base / "agent-context"
        self.root.mkdir()
        cm.stage(make_mod(base / "dev-mods"), self.root)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_a_staged_mod_passes_and_the_cli_validates_and_tests_it(self) -> None:
        runner = FakeRunner()

        report, ok = cm.check(self.root, [], CLI, runner)

        self.assertTrue(ok, report["problems"])
        self.assertEqual(report["untested"], [])
        self.assertEqual(
            runner.calls,
            [
                ("plugin", "validate", str(self.root)),
                ("plugin", "test", str(self.root / "claude-mods" / "steps-band")),
            ],
        )

    def test_a_mod_without_tests_is_listed_as_untested_without_failing(self) -> None:
        shutil.rmtree(self.root / "claude-mods" / "steps-band" / "tests")
        runner = FakeRunner()

        report, ok = cm.check(self.root, [], CLI, runner)

        self.assertTrue(ok, report["problems"])
        self.assertEqual(report["untested"], ["steps-band"])
        self.assertEqual(runner.calls, [("plugin", "validate", str(self.root))])

    def test_a_mod_listed_from_its_own_github_repository_has_no_folder_and_no_tests_here(self) -> None:
        marketplace_path = self.root / ".claude-plugin" / "marketplace.json"
        marketplace = json.loads(marketplace_path.read_text(encoding="utf-8"))
        marketplace["plugins"].append({"name": "radar", "source": {"source": "github", "repo": "acme/radar"}})
        marketplace_path.write_text(json.dumps(marketplace), encoding="utf-8")
        runner = FakeRunner()

        report, ok = cm.check(self.root, ["radar"], CLI, runner)

        self.assertTrue(ok, report["problems"])
        self.assertEqual(report["external"], ["radar"])
        self.assertEqual(report["untested"], [])
        self.assertEqual(runner.calls, [("plugin", "validate", str(self.root))])

        (self.root / "claude-mods" / "radar").mkdir()
        report, ok = cm.check(self.root, [], None, FakeRunner())

        self.assertFalse(ok)
        self.assertIn("radar: lives in acme/radar, so claude-mods/radar must not exist", report["problems"])

    def test_the_skills_plugin_at_the_root_passes_without_a_mod_folder(self) -> None:
        list_skills_plugin(self.root)
        runner = FakeRunner()

        report, ok = cm.check(self.root, ["agent-context"], CLI, runner)

        self.assertTrue(ok, report["problems"])
        self.assertEqual(report["skillsPlugin"], "agent-context")
        self.assertEqual(report["untested"], [])
        self.assertEqual(runner.calls, [("plugin", "validate", str(self.root))])

    def test_a_skill_folder_missing_from_the_skills_plugin_is_a_problem(self) -> None:
        list_skills_plugin(self.root, ["./.agents/skills", "./.agents/skills/repositories/gone/"])

        report, ok = cm.check(self.root, [], None, FakeRunner())

        self.assertFalse(ok)
        self.assertEqual(
            report["problems"],
            [
                "agent-context: skills path ./.agents/skills/repositories/gone/ does not exist",
                "agent-context: skills must list ./.agents/skills/repositories/acme__app/, which holds skills",
            ],
        )

    def test_a_skill_md_inside_a_skill_is_not_a_skill_folder(self) -> None:
        list_skills_plugin(self.root)
        nested = self.root / ".agents" / "skills" / "bug-fixer" / "assets" / "template"
        nested.mkdir(parents=True)
        (nested / "SKILL.md").write_text("---\nname: t\n---\n", encoding="utf-8")

        report, ok = cm.check(self.root, [], None, FakeRunner())

        self.assertTrue(ok, report["problems"])

    def test_a_skills_plugin_manifest_with_another_name_is_a_problem(self) -> None:
        list_skills_plugin(self.root)
        manifest_path = self.root / ".claude-plugin" / "plugin.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["name"] = "other"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        report, ok = cm.check(self.root, [], None, FakeRunner())

        self.assertFalse(ok)
        self.assertIn("agent-context: .claude-plugin/plugin.json names other", report["problems"])

    def test_unlisted_and_missing_folders_and_generated_files_are_problems(self) -> None:
        (self.root / "claude-mods" / "stray").mkdir()
        (self.root / "claude-mods" / "steps-band" / "tsconfig.json").write_text("{}", encoding="utf-8")
        marketplace_path = self.root / ".claude-plugin" / "marketplace.json"
        marketplace = json.loads(marketplace_path.read_text(encoding="utf-8"))
        marketplace["plugins"].append({"name": "ghost", "source": "./mods/ghost"})
        marketplace_path.write_text(json.dumps(marketplace), encoding="utf-8")

        report, ok = cm.check(self.root, [], None, FakeRunner())

        self.assertFalse(ok)
        problems = "\n".join(report["problems"])
        self.assertIn("claude-mods/stray is not listed", problems)
        self.assertIn("ghost: source must be ./claude-mods/ghost", problems)
        self.assertIn("ghost has no .claude-plugin/plugin.json", problems)
        self.assertIn("claude-mods/steps-band/tsconfig.json is generated", problems)
        self.assertEqual(report["cli"], "skipped")

    def test_a_failing_test_run_names_each_failed_test_and_keeps_its_details(self) -> None:
        passed = [f"(pass) case {number} [1.00ms]" for number in range(60)]
        lines = ["error: expected true", "(fail) guard > blocks a push [3.00ms]", *passed, "(fail) guard > times out [5000.00ms]", *passed, " 2 fail"]
        folder = str(self.root / "claude-mods" / "steps-band")
        runner = FakeRunner({("plugin", "test", folder): (1, "\n".join(lines))})

        report, ok = cm.check(self.root, ["steps-band"], CLI, runner)

        self.assertFalse(ok)
        failed = ["guard > blocks a push [3.00ms]", "guard > times out [5000.00ms]"]
        self.assertEqual(report["cli"][-1]["failedTests"], failed)
        self.assertEqual(report["cli"][-1]["output"].splitlines(), [lines[0], lines[1], lines[62], lines[-1]])
        self.assertEqual(report["problems"], [f"`claude plugin test {folder}` exited 1" + "".join(f"\n  failed: {name}" for name in failed)])

    def test_a_test_run_that_crashes_keeps_its_last_passed_test(self) -> None:
        folder = str(self.root / "claude-mods" / "steps-band")
        output = "(pass) first [1.00ms]\n(pass) last [1.00ms]\npanic: crashed"
        runner = FakeRunner({("plugin", "test", folder): (3, output)})

        report, ok = cm.check(self.root, ["steps-band"], CLI, runner)

        self.assertFalse(ok)
        self.assertNotIn("failedTests", report["cli"][-1])
        self.assertEqual(report["cli"][-1]["output"], output)
        self.assertEqual(report["problems"], [f"`claude plugin test {folder}` exited 3"])

    def test_a_failing_cli_run_fails_the_check(self) -> None:
        runner = FakeRunner({("plugin", "validate", str(self.root)): (1, "plugins[0]: bad hooks module")})

        report, ok = cm.check(self.root, [], CLI, runner)

        self.assertFalse(ok)
        self.assertEqual(report["cli"][0]["output"], "plugins[0]: bad hooks module")
        self.assertIn("`claude plugin validate", report["problems"][0])

    def test_an_unknown_mod_name_is_a_problem(self) -> None:
        report, ok = cm.check(self.root, ["nope"], None, FakeRunner())

        self.assertFalse(ok)
        self.assertIn("nope is not a listed mod", report["problems"])


class InstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.checkout = base / "agent-context"
        self.checkout.mkdir()
        cm.stage(make_mod(base / "dev-mods"), self.checkout)
        self.plugin_id = "steps-band@agent-context"
        self.published = str(self.checkout / "claude-mods" / "steps-band")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def listing(self, marketplaces: list, plugins: list) -> dict:
        return {
            ("plugin", "marketplace", "list", "--json"): (0, json.dumps(marketplaces)),
            ("plugin", "list", "--json"): (0, json.dumps(plugins)),
        }

    def registered(self, path: Path) -> list:
        return [{"name": "agent-context", "source": "directory", "path": str(path)}]

    def git_source(self, url: str) -> list:
        return [{"name": "agent-context", "source": "git", "url": url}]

    def test_a_fresh_install_registers_the_checkout_and_installs_each_mod(self) -> None:
        runner = FakeRunner(self.listing([], []))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner)

        self.assertTrue(ok)
        self.assertEqual(report["marketplace"], "added")
        self.assertEqual(report["mods"], [{"id": self.plugin_id, "state": "installed"}])
        self.assertEqual(
            runner.writes(),
            [
                ("plugin", "marketplace", "add", str(self.checkout)),
                ("plugin", "install", self.plugin_id, "--scope", "user"),
            ],
        )

    def test_a_current_installation_is_left_alone(self) -> None:
        installed = [{"id": self.plugin_id, "enabled": True, "readFromFolder": self.published}]
        runner = FakeRunner(self.listing(self.registered(self.checkout), installed))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner)

        self.assertTrue(ok)
        self.assertEqual(report["marketplace"], "current")
        self.assertEqual(report["mods"][0]["state"], "current")
        self.assertEqual(runner.writes(), [])

    def test_an_installed_copy_at_the_checkout_version_is_current(self) -> None:
        installed = [{"id": self.plugin_id, "enabled": True, "version": "0.1.0", "scope": "user"}]
        runner = FakeRunner(self.listing(self.registered(self.checkout), installed))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner)

        self.assertTrue(ok)
        self.assertEqual(report["mods"], [{"id": self.plugin_id, "state": "current", "readFrom": None}])
        self.assertNotIn("claude plugin update", report["next"])
        self.assertEqual(runner.writes(), [])

    def test_an_installed_copy_at_another_version_is_stale_with_its_update_command(self) -> None:
        installed = [{"id": self.plugin_id, "enabled": True, "version": "0.0.9", "scope": "project"}]
        runner = FakeRunner(self.listing(self.registered(self.checkout), installed))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner)

        update = f"claude plugin update {self.plugin_id} --scope project"
        self.assertTrue(ok)
        self.assertEqual(
            report["mods"],
            [{
                "id": self.plugin_id,
                "state": "stale",
                "reason": "version 0.0.9 installed, the checkout holds 0.1.0",
                "updateWith": update,
            }],
        )
        self.assertIn(update, report["next"])
        self.assertEqual(runner.writes(), [])

    def test_a_mod_read_from_another_folder_is_stale_with_that_folder(self) -> None:
        elsewhere = str(self.checkout.parent / "worktree" / "claude-mods" / "steps-band")
        installed = [{"id": self.plugin_id, "enabled": True, "readFromFolder": elsewhere}]
        runner = FakeRunner(self.listing(self.registered(self.checkout), installed))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner)

        self.assertTrue(ok)
        self.assertEqual(report["mods"][0]["state"], "stale")
        self.assertIn(elsewhere, report["mods"][0]["reason"])
        self.assertEqual(report["mods"][0]["updateWith"], f"claude plugin update {self.plugin_id} --scope user")
        self.assertEqual(runner.writes(), [])

    def test_an_installed_copy_is_current_when_the_checkout_version_is_unknown(self) -> None:
        manifest_path = self.checkout / "claude-mods" / "steps-band" / ".claude-plugin" / "plugin.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        del manifest["version"]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        installed = [{"id": self.plugin_id, "enabled": True, "version": "0.0.9", "scope": "user"}]
        runner = FakeRunner(self.listing(self.registered(self.checkout), installed))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner)

        self.assertTrue(ok)
        self.assertEqual(report["mods"][0]["state"], "current")
        self.assertEqual(runner.writes(), [])

    def test_the_skills_plugin_is_skipped_and_the_mods_are_installed(self) -> None:
        list_skills_plugin(self.checkout)
        runner = FakeRunner(self.listing(self.registered(self.checkout), []))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner)

        self.assertTrue(ok)
        self.assertEqual([mod["state"] for mod in report["mods"]], ["skipped", "installed"])
        self.assertEqual(report["mods"][0]["id"], "agent-context@agent-context")
        self.assertEqual(runner.writes(), [("plugin", "install", self.plugin_id, "--scope", "user")])

    def test_an_installed_skills_plugin_is_reported_as_a_duplicate_and_left_alone(self) -> None:
        list_skills_plugin(self.checkout)
        installed = [
            {"id": "agent-context@agent-context", "enabled": True, "readFromFolder": "x"},
            {"id": self.plugin_id, "enabled": True, "readFromFolder": self.published},
        ]
        runner = FakeRunner(self.listing(self.registered(self.checkout), installed))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner)

        self.assertTrue(ok)
        self.assertEqual([mod["state"] for mod in report["mods"]], ["duplicate", "current"])
        self.assertEqual(report["mods"][0]["disableWith"], "claude plugin disable agent-context@agent-context")
        self.assertEqual(runner.writes(), [])

    def test_a_disabled_skills_plugin_is_skipped_without_advice_to_enable_it(self) -> None:
        list_skills_plugin(self.checkout)
        installed = [
            {"id": "agent-context@agent-context", "enabled": False, "readFromFolder": "x"},
            {"id": self.plugin_id, "enabled": True, "readFromFolder": self.published},
        ]
        runner = FakeRunner(self.listing(self.registered(self.checkout), installed))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner)

        self.assertTrue(ok)
        self.assertEqual(report["mods"][0]["state"], "skipped")
        self.assertNotIn("enableWith", report["mods"][0])
        self.assertEqual(runner.writes(), [])

    def test_a_current_external_mod_reports_its_repository_not_a_folder(self) -> None:
        list_external(self.checkout)
        installed = [
            {"id": self.plugin_id, "enabled": True, "readFromFolder": self.published},
            {"id": "radar@agent-context", "enabled": True, "readFromFolder": "gone/claude-mods/radar"},
        ]
        runner = FakeRunner(self.listing(self.registered(self.checkout), installed))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner)

        self.assertTrue(ok)
        self.assertIn(
            {"id": "radar@agent-context", "state": "current", "external": True, "source": "github:acme/radar"},
            report["mods"],
        )
        self.assertIn({"id": self.plugin_id, "state": "current", "readFrom": self.published}, report["mods"])

    def test_a_marketplace_pointing_elsewhere_is_refused_without_changes(self) -> None:
        runner = FakeRunner(self.listing(self.registered(self.checkout.parent / "worktree"), []))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner)

        self.assertFalse(ok)
        self.assertEqual(report["marketplace"], "conflict")
        self.assertEqual(report["previous"], str(self.checkout.parent / "worktree"))
        self.assertNotIn("credentials", report)
        self.assertIn("--repoint", report["problems"][0])
        self.assertEqual(runner.writes(), [])

    def test_a_conflict_with_a_credential_bearing_git_source_leaves_the_credentials_out(self) -> None:
        runner = FakeRunner(self.listing(self.git_source(GIT_SOURCE), []))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner)

        self.assertFalse(ok)
        self.assertEqual(report["marketplace"], "conflict")
        self.assertEqual(report["previous"], PLAIN_SOURCE)
        self.assertIn(f"`claude plugin marketplace add {PLAIN_SOURCE}` undoes it", report["problems"][0])
        self.assertIn("revoke them", report["credentials"])
        self.assertNotIn(CANARY, json.dumps(report))
        self.assertNotIn("someone", json.dumps(report))
        self.assertEqual(runner.writes(), [])

    def test_a_repoint_dry_run_from_a_credential_bearing_git_source_leaves_the_credentials_out(self) -> None:
        runner = FakeRunner(self.listing(self.git_source(GIT_SOURCE), []))

        report, ok = cm.install(self.checkout, self.checkout, True, CLI, runner, repoint=True)

        self.assertTrue(ok)
        self.assertEqual(report["marketplace"], "planned")
        self.assertEqual(report["previous"], PLAIN_SOURCE)
        self.assertEqual(report["undo"], f"claude plugin marketplace add {PLAIN_SOURCE}")
        self.assertIn("revoke them", report["credentials"])
        self.assertNotIn(CANARY, json.dumps(report))
        self.assertEqual(runner.writes(), [])

    def test_a_repoint_from_a_credential_bearing_git_source_leaves_the_credentials_out(self) -> None:
        installed = [{"id": self.plugin_id, "enabled": True, "readFromFolder": self.published}]
        runner = FakeRunner(self.listing(self.git_source(GIT_SOURCE), installed))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner, repoint=True)

        self.assertTrue(ok)
        self.assertEqual(report["marketplace"], "repointed")
        self.assertEqual(report["previous"], PLAIN_SOURCE)
        self.assertEqual(report["undo"], f"claude plugin marketplace add {PLAIN_SOURCE}")
        self.assertIn("revoke them", report["credentials"])
        self.assertNotIn(CANARY, json.dumps(report))
        self.assertEqual(runner.writes(), [("plugin", "marketplace", "add", str(self.checkout))])

    def test_repoint_adds_the_checkout_over_the_previous_source_and_keeps_installed_mods(self) -> None:
        previous = self.checkout.parent / "worktree"
        installed = [{"id": self.plugin_id, "enabled": True, "readFromFolder": self.published}]
        runner = FakeRunner(self.listing(self.registered(previous), installed))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner, repoint=True)

        self.assertTrue(ok)
        self.assertEqual(report["marketplace"], "repointed")
        self.assertEqual(report["undo"], f"claude plugin marketplace add {previous}")
        self.assertEqual(report["mods"][0]["state"], "current")
        self.assertEqual(runner.writes(), [("plugin", "marketplace", "add", str(self.checkout))])
        self.assertNotIn("remove", [part for call in runner.calls for part in call])

    def test_a_repoint_dry_run_changes_nothing(self) -> None:
        runner = FakeRunner(self.listing([{"name": "agent-context", "source": "github", "repo": "wbl-org/agent-context"}], []))

        report, ok = cm.install(self.checkout, self.checkout, True, CLI, runner, repoint=True)

        self.assertTrue(ok)
        self.assertEqual(report["marketplace"], "planned")
        self.assertEqual(report["previous"], "wbl-org/agent-context")
        self.assertNotIn("credentials", report)
        self.assertEqual(runner.writes(), [])

    def test_a_disabled_mod_is_reported_and_left_disabled(self) -> None:
        installed = [{"id": self.plugin_id, "enabled": False}, {"id": "gone@agent-context", "enabled": True}]
        runner = FakeRunner(self.listing(self.registered(self.checkout), installed))

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner)

        self.assertTrue(ok)
        self.assertEqual(report["mods"][0]["enableWith"], f"claude plugin enable {self.plugin_id}")
        self.assertEqual(report["unlisted"], ["gone@agent-context"])
        self.assertEqual(runner.writes(), [])

    def test_a_dry_run_changes_nothing(self) -> None:
        runner = FakeRunner(self.listing([], []))

        report, ok = cm.install(self.checkout, self.checkout, True, CLI, runner)

        self.assertTrue(ok)
        self.assertEqual(report["marketplace"], "planned")
        self.assertEqual(report["mods"][0]["state"], "planned")
        self.assertEqual(runner.writes(), [])

    def test_a_failed_install_fails_the_command(self) -> None:
        answers = self.listing([], [])
        answers[("plugin", "install", self.plugin_id, "--scope", "user")] = (1, "network down")
        runner = FakeRunner(answers)

        report, ok = cm.install(self.checkout, self.checkout, False, CLI, runner)

        self.assertFalse(ok)
        self.assertEqual(report["mods"][0]["state"], "failed")

    def test_a_checkout_without_the_marketplace_is_refused(self) -> None:
        empty = self.checkout.parent / "old-checkout"
        empty.mkdir()

        with self.assertRaises(cm.Refused):
            cm.install(empty, empty, False, CLI, FakeRunner())

    def test_a_marketplace_with_another_name_is_refused_before_any_cli_call(self) -> None:
        other = self.checkout.parent / "other-repository"
        (other / ".claude-plugin").mkdir(parents=True)
        (other / ".claude-plugin" / "marketplace.json").write_text(
            json.dumps({"name": "someone-else", "plugins": []}), encoding="utf-8"
        )
        runner = FakeRunner()

        with self.assertRaises(cm.Refused):
            cm.install(other, other, False, CLI, runner)
        self.assertEqual(runner.calls, [])

    def test_unparsable_cli_output_is_a_command_error(self) -> None:
        runner = FakeRunner({("plugin", "marketplace", "list", "--json"): (0, "not json")})

        with self.assertRaises(cm.CommandError):
            cm.install(self.checkout, self.checkout, False, CLI, runner)


class GitTests(unittest.TestCase):
    def test_the_main_checkout_is_found_from_a_linked_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            repository = Path(temp) / "main"
            repository.mkdir()
            git = ["git", "-C", str(repository), "-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], check=True)
            worktree = Path(temp) / "linked"
            subprocess.run([*git, "worktree", "add", "-q", "--detach", str(worktree)], check=True)

            self.assertTrue(cm.same_path(str(cm.main_checkout(worktree)), repository))

    def test_a_checkout_path_with_accents_is_read_as_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            repository = Path(temp) / "H\u00e9l\u00e8ne repo"
            repository.mkdir()
            git = ["git", "-C", str(repository), "-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], check=True)

            found = cm.main_checkout(repository)
            self.assertTrue(found.exists(), ascii(str(found)))
            self.assertTrue(cm.same_path(str(found), repository))
            self.assertRegex(cm.checkout_head(repository) or "", r"^[0-9a-f]{4,}$")

    def test_ignored_generated_files_are_not_problems_in_a_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / "agent-context"
            root.mkdir()
            subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
            cm.stage(make_mod(base / "dev-mods"), root)
            (root / ".gitignore").write_text("claude-mods/*/tsconfig.json\n", encoding="utf-8")
            (root / "claude-mods" / "steps-band" / "tsconfig.json").write_text("{}", encoding="utf-8")

            report, ok = cm.check(root, [], None, FakeRunner())

            self.assertTrue(ok, report["problems"])


class EditTests(unittest.TestCase):
    def test_edit_copies_the_mod_and_refuses_to_overwrite_a_copy(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / "agent-context"
            root.mkdir()
            cm.stage(make_mod(base / "dev-mods"), root)
            session = base / "session-mods"

            report = cm.edit(root, "steps-band", session)

            self.assertTrue((session / "steps-band" / "hooks" / "register.tsx").is_file())
            self.assertIn("claude plugin disable steps-band@agent-context", report["next"])
            with self.assertRaises(cm.Refused):
                cm.edit(root, "steps-band", session)

    def test_edit_of_a_mod_listed_from_its_own_github_repository_names_that_repository(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / "agent-context"
            root.mkdir()
            cm.stage(make_mod(base / "dev-mods"), root)
            list_external(root)

            with self.assertRaises(cm.Refused) as refusal:
                cm.edit(root, "radar", base / "session-mods")

            self.assertIn("acme/radar", str(refusal.exception))
            self.assertFalse((base / "session-mods").exists())

    def test_edit_of_the_skills_plugin_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / "agent-context"
            root.mkdir()
            cm.stage(make_mod(base / "dev-mods"), root)
            list_skills_plugin(root)

            with self.assertRaises(cm.Refused) as refusal:
                cm.edit(root, "agent-context", base / "session-mods")

            self.assertIn("skills plugin", str(refusal.exception))
            self.assertFalse((base / "session-mods").exists())


class ReleaseWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.mod = make_mod(Path(self.temp.name))
        self.workflow = self.mod / ".github" / "workflows" / "release.yml"
        self.remote = ("-C", str(self.mod), "remote", "get-url", "origin")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_every_action_of_the_template_is_pinned_by_commit(self) -> None:
        uses = [line.split("uses:", 1)[1].strip() for line in cm.RELEASE_TEMPLATE.read_text(encoding="utf-8").splitlines() if "uses:" in line]

        self.assertTrue(uses)
        for action in uses:
            with self.subTest(action=action):
                self.assertRegex(action, r"^[\w.-]+/[\w.-]+@[0-9a-f]{40} # v\d+$")

    def test_the_workflow_names_the_origin_repository_and_the_mod(self) -> None:
        runner = FakeRunner({self.remote: (0, f"https://someone:{CANARY}@github.com/acme/steps-band.git\n")})

        report = cm.release_workflow(self.mod, None, "2.1.319", runner)

        text = self.workflow.read_text(encoding="utf-8")
        self.assertEqual((report["state"], report["repository"]), ("written", "acme/steps-band"))
        self.assertIn("github.repository == 'acme/steps-band'", text)
        self.assertIn('--title "steps-band $TAG"', text)
        self.assertIn("@anthropic-ai/claude-code@2.1.319", text)
        self.assertNotIn("__", text)
        self.assertNotIn(CANARY, json.dumps(report))

    def test_the_repo_option_needs_no_remote_and_a_ssh_remote_is_read(self) -> None:
        report = cm.release_workflow(self.mod, "acme/other", "2.1.319", FakeRunner())
        self.assertEqual(report["repository"], "acme/other")

        self.workflow.unlink()
        runner = FakeRunner({self.remote: (0, "git@github.com:acme/steps-band.git\n")})
        self.assertEqual(cm.release_workflow(self.mod, None, "2.1.319", runner)["repository"], "acme/steps-band")

    def test_a_missing_or_foreign_remote_is_refused(self) -> None:
        for answer in ((2, ""), (0, "https://example.test/acme/steps-band.git\n")):
            with self.assertRaises(cm.Refused) as refusal:
                cm.release_workflow(self.mod, None, "2.1.319", FakeRunner({self.remote: answer}))
            self.assertIn("--repo", str(refusal.exception))
        self.assertFalse(self.workflow.exists())

    def test_an_identical_workflow_is_unchanged_and_another_one_is_kept(self) -> None:
        cm.release_workflow(self.mod, "acme/steps-band", "2.1.319", FakeRunner())

        self.assertEqual(cm.release_workflow(self.mod, "acme/steps-band", "2.1.319", FakeRunner())["state"], "unchanged")
        self.workflow.write_text("name: Mine\n", encoding="utf-8")
        with self.assertRaises(cm.Refused):
            cm.release_workflow(self.mod, "acme/steps-band", "2.1.319", FakeRunner())
        self.assertEqual(self.workflow.read_text(encoding="utf-8"), "name: Mine\n")

    def test_a_version_the_workflow_cannot_tag_is_refused(self) -> None:
        manifest = self.mod / ".claude-plugin" / "plugin.json"
        manifest.write_text(json.dumps({"name": "steps-band", "version": "1.0"}), encoding="utf-8")

        with self.assertRaises(cm.Refused):
            cm.release_workflow(self.mod, "acme/steps-band", "2.1.319", FakeRunner())
        self.assertFalse(self.workflow.exists())

    def test_the_command_prints_the_report(self) -> None:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cm.main(["release-workflow", str(self.mod), "--repo", "acme/steps-band"], runner=FakeRunner())

        self.assertEqual(code, 0)
        self.assertEqual(parse_reports(output.getvalue())[0]["state"], "written")


class CliDiscoveryTests(unittest.TestCase):
    def test_the_newest_bundled_cli_wins_by_numeric_version(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for version in ("2.1.9", "2.1.288", "2.1.10"):
                build = root / version / "abc123"
                build.mkdir(parents=True)
                (build / "claude.exe").write_text("", encoding="utf-8")
            (root / "latest").mkdir()

            self.assertEqual(cm.newest_bundled_cli(root), root / "2.1.288" / "abc123" / "claude.exe")
            self.assertIsNone(cm.newest_bundled_cli(root / "missing"))

    def test_the_store_install_under_claude_data_is_searched_with_appdata(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            roaming = root / "Roaming" / "Claude" / "claude-code" / "2.1.9" / "old"
            store = root / "Local" / "Claude-Data" / "claude_profile" / "claude-code" / "2.1.309" / "new"
            for build in (roaming, store):
                build.mkdir(parents=True)
                (build / "claude.exe").write_text("", encoding="utf-8")
            roots = cm.bundled_cli_roots({"APPDATA": str(root / "Roaming"), "LOCALAPPDATA": str(root / "Local")})

            self.assertEqual(roots, [root / "Roaming" / "Claude" / "claude-code", root / "Local" / "Claude-Data" / "claude_profile" / "claude-code"])
            self.assertEqual(cm.newest_bundled_cli(*roots), store / "claude.exe")
            self.assertEqual(cm.bundled_cli_roots({}), [])

    def test_an_explicit_cli_is_used_as_given(self) -> None:
        self.assertEqual(cm.find_claude("C:/tools/claude.exe"), "C:/tools/claude.exe")


class RedactionTests(unittest.TestCase):
    def test_an_ssh_url_keeps_its_user_name(self) -> None:
        url = "ssh://git@example.test/acme/marketplace.git"

        self.assertEqual(cm.redact_credentials(url), url)

    def test_an_ssh_url_loses_its_password_and_keeps_its_user_name(self) -> None:
        self.assertEqual(
            cm.redact_credentials(f"ssh://someone:{CANARY}@example.test/acme/marketplace.git"),
            "ssh://someone@example.test/acme/marketplace.git",
        )

    def test_an_https_user_name_alone_is_removed_as_a_possible_token(self) -> None:
        self.assertEqual(
            cm.redact_credentials(f"cloning https://{CANARY}@example.test/acme/marketplace.git failed"),
            f"cloning {PLAIN_SOURCE} failed",
        )

    def test_a_url_glued_to_a_word_loses_its_credentials(self) -> None:
        self.assertEqual(
            cm.redact_credentials(f"x_https://someone:{CANARY}@example.test/acme/marketplace.git"),
            f"x_{PLAIN_SOURCE}",
        )

    def test_a_scheme_longer_than_the_bound_still_loses_its_credentials(self) -> None:
        redacted = cm.redact_credentials(f"{'a' * 40}https://someone:{CANARY}@example.test/acme/marketplace.git")

        self.assertNotIn(CANARY, redacted)
        self.assertNotIn("someone", redacted)

    def test_a_scheme_the_bound_does_not_reach_still_loses_its_credentials(self) -> None:
        redacted = cm.redact_credentials(f"a{'1' * 32}://someone:{CANARY}@example.test/acme/marketplace.git")

        self.assertNotIn(CANARY, redacted)
        self.assertNotIn("someone", redacted)
        self.assertIn("example.test/acme/marketplace.git", redacted)

    def test_a_long_dotted_run_is_redacted_in_linear_time(self) -> None:
        text = "a." * 50_000
        started = time.perf_counter()

        self.assertEqual(cm.redact_credentials(text), text)
        self.assertLess(time.perf_counter() - started, REAL_TIME_REDACTION_DEADLINE)


class MainTests(unittest.TestCase):
    def test_main_never_prints_the_credentials_of_a_git_source(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / "agent-context"
            root.mkdir()
            cm.stage(make_mod(base / "dev-mods"), root)
            listing = ("plugin", "marketplace", "list", "--json")
            registered = json.dumps([{"name": "agent-context", "source": "git", "url": GIT_SOURCE}])
            arguments = ["--repository-root", str(root), "--claude", CLI, "install", "--checkout", str(root)]
            output = io.StringIO()

            with contextlib.redirect_stdout(output):
                conflict = cm.main(arguments, FakeRunner({listing: (0, registered)}))
                failed = cm.main(arguments, FakeRunner({listing: (1, f"fatal: cannot read {GIT_SOURCE}")}))

            self.assertEqual((conflict, failed), (1, 2))
            self.assertNotIn(CANARY, output.getvalue())
            reports = parse_reports(output.getvalue())
            self.assertEqual(reports[0]["previous"], PLAIN_SOURCE)
            self.assertIn(PLAIN_SOURCE, reports[1]["error"])

    def test_main_leaves_the_credentials_out_of_any_report_it_prints(self) -> None:
        output = io.StringIO()
        report = {"commands": [{"output": f"from {GIT_SOURCE}"}]}

        with mock.patch.object(cm, "dispatch", return_value=(report, True)):
            with contextlib.redirect_stdout(output):
                code = cm.main(["--claude", CLI, "install", "--dry-run"], FakeRunner())

        self.assertEqual(code, 0)
        self.assertNotIn(CANARY, output.getvalue())
        self.assertEqual(parse_reports(output.getvalue())[0]["commands"][0]["output"], f"from {PLAIN_SOURCE}")

    def test_main_prints_one_json_report_and_exits_by_outcome(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / "agent-context"
            root.mkdir()
            source = make_mod(base / "dev-mods")
            output = io.StringIO()

            with contextlib.redirect_stdout(output):
                staged = cm.main(["--repository-root", str(root), "stage", str(source)], FakeRunner())
                refused = cm.main(["--repository-root", str(root), "edit", "missing", "--to", str(base)], FakeRunner())

            self.assertEqual((staged, refused), (0, 1))
            reports = parse_reports(output.getvalue())
            self.assertTrue(reports[0]["ok"])
            self.assertIn("has no .claude-plugin/plugin.json", reports[1]["refused"])

    def test_a_missing_git_is_a_json_failure_not_a_traceback(self) -> None:
        output = io.StringIO()

        with mock.patch.object(cm, "run_captured", side_effect=FileNotFoundError("git")):
            with contextlib.redirect_stdout(output):
                code = cm.main(["--claude", CLI, "install", "--dry-run"], FakeRunner())

        self.assertEqual(code, 2)
        self.assertFalse(parse_reports(output.getvalue())[0]["ok"])


if __name__ == "__main__":
    unittest.main()
