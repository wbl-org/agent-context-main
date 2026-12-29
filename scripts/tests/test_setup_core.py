from __future__ import annotations

import atexit
import json
import os
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
SETUP_SHARED = ROOT / "setup" / "shared"
if str(SETUP_SHARED) not in sys.path:
    sys.path.insert(0, str(SETUP_SHARED))

from agent_context_setup import manifest, repository
from agent_context_setup.install import InstallOptions, run_install
from agent_context_setup.manifest import SkillEntry, tree_digest
from agent_context_setup.surfaces import surface_entry_error
from agent_context_setup.paths import MARKER_NAME, SetupError, same_lexical_path
from agent_context_setup.state import STATE_FILE
from agent_context_setup.validate import claude_agent_team_warnings, validate_setup


IS_WINDOWS = os.name == "nt"
STATUS = "mirrored-and-git-sync-enabled"
SKILLS = {
    "alpha": {
        "SKILL.md": "---\nname: alpha\ndescription: Fixture alpha skill.\n---\n\n# alpha\n",
        "Notes.md": "Alpha notes.\n",
        "references/guide.md": "Alpha guide.\n",
    },
    "beta": {"SKILL.md": "---\nname: beta\ndescription: Fixture beta skill.\n---\n\n# beta\n"},
    "delta": {"SKILL.md": "---\nname: delta\ndescription: Fixture delta skill.\n---\n\n# delta\n"},
}
UNDECLARED = {"zeta": {"SKILL.md": "---\nname: zeta\ndescription: Undeclared fixture skill.\n---\n"}}
ROUTING = {"routes": [{"id": "alpha-route", "ownerSkill": "alpha", "claudeEffort": "high"}]}
SETUP_FILES = (
    "setup/codex-local/AGENTS.fragment.md",
    "setup/codex-local/config.fragment.toml",
    "setup/codex-local/codex_config_sync.py",
    "setup/claude-local/CLAUDE.fragment.md",
    "setup/claude-local/settings.fragment.json",
    "setup/claude-local/claude_skill_sync.py",
    "setup/copilot-local/copilot-instructions.md",
    "setup/antigravity-local/GEMINI.fragment.md",
    "scripts/permission_profiles.py",
    "scripts/script_helpers.py",
)
FIXTURE_PERMISSIONS = {
    "schemaVersion": 1,
    "defaultProfile": "fixture",
    "assignments": [],
    "actionClasses": {"commit-publication": "Fixture action class."},
    "dangerousCommands": [],
    "profiles": {"fixture": {"description": "Fixture profile.", "askBefore": ["commit-publication"]}},
}
CLIENT_FILES = {
    "Codex": ("codex", "AGENTS.md"),
    "Claude": ("claude", "CLAUDE.md"),
    "Copilot": ("copilot", "instructions/COPILOT.md.instructions.md"),
    "Antigravity": ("antigravity", "GEMINI.md"),
}
STATE_KEYS = [
    "schemaVersion",
    "repositoryIdentity",
    "repositoryPath",
    "branch",
    "head",
    "manifestSha256",
    "manifestSkillCount",
    "sharedSkills",
    "claudeNativeSkills",
    "claudeRepositorySkills",
    "claudeSessionSync",
    "claudeSettingsSync",
    "codexConfigSync",
    "adapters",
]
SETTINGS_SYNC_OFF = (
    "Claude settings sync is off, so the repository's Claude settings fragment "
    "(setup/claude-local/settings.fragment.json) is not applied; rerun setup with -ClaudeSettingsSync Enable."
)


def manifest_text(entries: list[tuple[str, str]], extensions: tuple[str, ...] = (), status: str = STATUS) -> str:
    lines = ["version: 1"]
    if extensions:
        lines.append("skill_manifests:")
        lines += [f"  - {pattern}" for pattern in extensions]
    lines.append("skills:")
    for name, path in entries:
        lines += [f"  - name: {name}", f"    path: {path}", f"    status: {status}"]
    return "\n".join(lines) + "\n"


def write_files(root: Path, files: dict[str, str | bytes]) -> None:
    for relative, content in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))


def skill_files(skills: dict[str, dict[str, str]], prefix: str = ".agents/skills") -> dict[str, str]:
    return {f"{prefix}/{name}/{relative}": text for name, files in skills.items() for relative, text in files.items()}


def setup_files(relatives: tuple[str, ...] = SETUP_FILES) -> dict[str, bytes]:
    return {relative: (ROOT / relative).read_bytes() for relative in relatives}


def make_dir_link(link: Path, target: Path) -> None:
    if IS_WINDOWS:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(str(target), str(link), target_is_directory=True)


def remove_all(path: Path) -> None:
    def clear(function, target, _error):
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
        function(target)

    if not os.path.lexists(path):
        return
    if os.path.isfile(path):
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        os.unlink(path)
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=clear)
    else:
        shutil.rmtree(path, onerror=clear)


def run_git(*arguments: str) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(f"git {' '.join(arguments)} failed:\n{completed.stdout}{completed.stderr}")
    return completed.stdout.strip()


def backups(directory: Path) -> list[str]:
    if not directory.is_dir():
        return []
    return sorted(name for name in os.listdir(directory) if ".backup-" in name)


def skill_backup_folder(root: Path) -> Path:
    return root.parent / ".agent-context-skill-backups"


def skill_backups(root: Path) -> list[str]:
    return backups(skill_backup_folder(root))


def read_marker(directory: Path) -> dict[str, object]:
    return json.loads((directory / MARKER_NAME).read_text(encoding="utf-8"))


def git_environment(config: Path) -> dict[str, str]:
    return {
        "GIT_CONFIG_GLOBAL": str(config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.fsmonitor",
        "GIT_CONFIG_VALUE_0": "false",
        "GIT_AUTHOR_NAME": "Fixture",
        "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_NAME": "Fixture",
        "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    }


_TEMPLATE: Path | None = None


def fixture_template() -> Path:
    global _TEMPLATE
    if _TEMPLATE is None:
        template = Path(tempfile.mkdtemp(prefix="acs-template-"))
        config = template / "gitconfig"
        config.write_bytes(b"")
        seed = template / "seed"
        write_files(
            seed,
            {
                ".agents/manifest.yaml": manifest_text([(name, f".agents/skills/{name}") for name in SKILLS]),
                ".agents/routing.json": json.dumps(ROUTING, indent=2) + "\n",
                ".agents/permissions.json": json.dumps(FIXTURE_PERMISSIONS, indent=2) + "\n",
                "setup/git-hooks/pre-push": "#!/bin/sh\nexit 0\n",
                **setup_files(),
                **skill_files(SKILLS),
                **skill_files(UNDECLARED),
            },
        )
        with mock.patch.dict(os.environ, git_environment(config)):
            run_git("init", "-q", "-b", "main", str(seed))
            run_git("-C", str(seed), "add", "-A")
            run_git("-C", str(seed), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "seed the fixture")
            run_git("clone", "-q", "--bare", str(seed), str(template / "remote.git"))
            run_git("-C", str(seed), "remote", "add", "origin", "../remote.git")
        config.unlink()
        _TEMPLATE = template
    return _TEMPLATE


def remove_template() -> None:
    if _TEMPLATE is not None:
        remove_all(_TEMPLATE)


atexit.register(remove_template)


@unittest.skipUnless(shutil.which("git"), "Git is required")
class SetupTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="acs-"))
        self.addCleanup(remove_all, self.base)
        config = self.base / "gitconfig"
        config.write_bytes(b"")
        environment = mock.patch.dict(os.environ, {**git_environment(config), "AGENT_CONTEXT_CODEX": "none"})
        environment.start()
        self.addCleanup(environment.stop)
        self.use_git_version((2, 47, 1))
        self.seed = self.base / "seed"
        self.remote = self.base / "remote.git"
        self.set_home(self.base / "home")
        template = fixture_template()
        shutil.copytree(template / "seed", self.seed)
        shutil.copytree(template / "remote.git", self.remote)

    def use_git_version(self, version: tuple[int, int, int] | None) -> None:
        patched = mock.patch.object(repository, "git_version", return_value=version)
        patched.start()
        self.addCleanup(patched.stop)

    def set_home(self, home: Path) -> None:
        self.home = home
        self.repo = home / "agent-context"
        self.agents = home / ".agents"
        self.claude = home / ".claude"
        self.codex = home / ".codex"
        self.copilot = home / ".copilot"
        self.antigravity = home / ".gemini" / "config"

    def commit(self, message: str) -> None:
        run_git("-C", str(self.seed), "add", "-A")
        run_git("-C", str(self.seed), "-c", "commit.gpgsign=false", "commit", "-q", "-m", message)

    def publish(self, message: str, files: dict[str, str | bytes] | None = None, removed: tuple[str, ...] = ()) -> None:
        write_files(self.seed, files or {})
        for relative in removed:
            remove_all(self.seed / relative)
        self.commit(message)
        run_git("-C", str(self.seed), "push", "-q", "origin", "main")

    def clone(self) -> None:
        run_git("clone", "-q", "--branch", "main", str(self.remote), str(self.repo))

    def options(self, **overrides: object) -> InstallOptions:
        values: dict[str, object] = {
            "clients": list(CLIENT_FILES),
            "repository_url": str(self.remote),
            "branch": "main",
            "repository_path": str(self.repo),
            "agents_path": str(self.agents),
            "codex_home": str(self.codex),
            "claude_home": str(self.claude),
            "copilot_home": str(self.copilot),
            "antigravity_home": str(self.antigravity),
            "git_user_name": "Fixture",
        }
        values.update(overrides)
        return InstallOptions(**values)

    def install(self, **overrides: object) -> dict[str, object]:
        return run_install(self.options(**overrides))

    def validate(self, **overrides: object) -> dict[str, object]:
        values: dict[str, object] = {
            "claude_home": str(self.claude),
            "codex_home": str(self.codex),
            "copilot_home": str(self.copilot),
            "antigravity_home": str(self.antigravity),
        }
        values.update(overrides)
        return validate_setup(str(self.repo), str(self.agents), **values)

    def client_file(self, client: str) -> Path:
        home, relative = CLIENT_FILES[client]
        return getattr(self, home) / relative

    def assert_setup_error(self, fragment: str, **overrides: object) -> SetupError:
        with self.assertRaises(SetupError) as raised:
            self.install(**overrides)
        self.assertIn(fragment, str(raised.exception))
        return raised.exception

    def shared(self, name: str) -> Path:
        return self.agents / "skills" / name

    def native(self, name: str) -> Path:
        return self.claude / "skills" / name

    def state(self) -> dict[str, object]:
        return json.loads((self.agents / STATE_FILE).read_text(encoding="utf-8"))

    def assert_passed(self, result: dict[str, object]) -> None:
        self.assertEqual(result["status"], "passed", result["errors"])


class SettingsSyncWarningTests(SetupTestCase):
    @mock.patch("agent_context_setup.validate.claude_agent_team_warnings", return_value=[])
    def test_an_enabled_settings_sync_leaves_no_warning(self, _team_warnings):
        result = self.install(claude_settings_sync="enable")

        self.assert_passed(result)
        self.assertEqual(result["warnings"], [])

    @mock.patch("agent_context_setup.validate.claude_agent_team_warnings", return_value=["fixture team warning"])
    def test_validation_reports_the_agent_team_warnings(self, team_warnings):
        result = self.install(claude_settings_sync="enable")

        self.assert_passed(result)
        self.assertIn("fixture team warning", result["warnings"])
        self.assertTrue(str(team_warnings.call_args.args[0]).endswith("settings.fragment.json"))

    def test_a_shared_junction_to_its_source_passes_only_in_junction_mode(self):
        self.assert_passed(self.install())
        state = self.state()
        name = state["sharedSkills"]["entries"][0]["name"]
        remove_all(self.shared(name))
        make_dir_link(self.shared(name), self.repo / ".agents" / "skills" / name)
        state["sharedSkills"]["mode"] = "Junction"
        (self.agents / STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
        self.assert_passed(self.validate())

        state["sharedSkills"]["mode"] = "Mirror"
        (self.agents / STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
        self.assertTrue(any("symbolic link or junction" in error for error in self.validate()["errors"]))

    def test_a_native_junction_to_its_source_passes_only_in_junction_mode(self):
        self.assert_passed(self.install(claude_native_skills="enable"))
        state = self.state()
        name = next(entry["name"] for entry in state["claudeNativeSkills"]["entries"] if "skillSha256" not in entry)
        remove_all(self.native(name))
        make_dir_link(self.native(name), self.repo / ".agents" / "skills" / name)
        state["claudeNativeSkills"]["mode"] = "Junction"
        (self.agents / STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
        self.assert_passed(self.validate())

        state["claudeNativeSkills"]["mode"] = "Mirror"
        (self.agents / STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
        self.assertTrue(any("symbolic link or junction" in error for error in self.validate()["errors"]))

    def test_a_disabled_settings_sync_is_a_warning_only_when_claude_is_validated(self):
        self.install(claude_settings_sync="enable")

        result = self.install(claude_settings_sync="disable")

        self.assert_passed(result)
        self.assertIn(SETTINGS_SYNC_OFF, result["warnings"])
        self.assertEqual(self.validate()["warnings"], [SETTINGS_SYNC_OFF])
        self.assertEqual(self.validate(clients=["Codex", "Copilot"])["warnings"], [])

    def test_a_checkout_without_the_settings_fragment_has_no_warning(self):
        self.publish("drop the Claude settings fragment", removed=("setup/claude-local/settings.fragment.json",))

        result = self.install()

        self.assert_passed(result)
        self.assertEqual(result["warnings"], [])


class ManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(tempfile.mkdtemp(prefix="acs-manifest-"))
        self.addCleanup(remove_all, self.repo)
        write_files(self.repo, skill_files(SKILLS))

    def parse(self, text: str, extensions: dict[str, str] | None = None) -> list[manifest.SkillEntry]:
        write_files(self.repo, {".agents/manifest.yaml": text, **(extensions or {})})
        return manifest.parse_manifest(str(self.repo / ".agents" / "manifest.yaml"), str(self.repo), require_sources=True)

    def assert_manifest_error(self, fragment: str, text: str, extensions: dict[str, str] | None = None) -> None:
        with self.assertRaises(SetupError) as raised:
            self.parse(text, extensions)
        self.assertIn(fragment, str(raised.exception))

    def test_extension_manifests_follow_the_root_entries(self):
        write_files(self.repo, skill_files({"epsilon": {"SKILL.md": "---\nname: epsilon\n---\n"}}, ".agents/skills/repositories/ext"))
        entries = self.parse(
            manifest_text([("alpha", ".agents/skills/alpha")], extensions=(".agents/repository/*/manifest.yaml",)),
            {".agents/repository/ext/manifest.yaml": manifest_text([("epsilon", ".agents/skills/repositories/ext/epsilon")])},
        )

        self.assertEqual([entry.name for entry in entries], ["alpha", "epsilon"])
        self.assertEqual(entries[1].relative_path, ".agents/skills/repositories/ext/epsilon")

    def test_extension_manifests_are_found_under_a_root_with_glob_characters(self):
        self.repo = Path(tempfile.mkdtemp(prefix="acs-manifest-")) / "repo [1]"
        self.addCleanup(remove_all, self.repo.parent)
        write_files(self.repo, skill_files(SKILLS))
        write_files(self.repo, skill_files({"epsilon": {"SKILL.md": "---\nname: epsilon\n---\n"}}, ".agents/skills/repositories/ext"))
        entries = self.parse(
            manifest_text([("alpha", ".agents/skills/alpha")], extensions=(".agents/repository/*/manifest.yaml",)),
            {".agents/repository/ext/manifest.yaml": manifest_text([("epsilon", ".agents/skills/repositories/ext/epsilon")])},
        )

        self.assertEqual([entry.name for entry in entries], ["alpha", "epsilon"])

    def test_invalid_manifests_are_refused_with_the_module_messages(self):
        alpha = (".agents/skills/alpha",)
        cases = {
            "duplicate name": ("Duplicate manifest skill name: Alpha", manifest_text([("alpha", alpha[0]), ("Alpha", ".agents/skills/x/Alpha")])),
            "unsafe path": ("Manifest skill path is unsafe: .agents/skills/../alpha", manifest_text([("alpha", ".agents/skills/../alpha")])),
            "rooted path": ("Manifest skill path must be repository-relative: /skills/alpha", manifest_text([("alpha", "/skills/alpha")])),
            "outside skills": ("Manifest skill path is outside .agents/skills: .agents/other/alpha", manifest_text([("alpha", ".agents/other/alpha")])),
            "name mismatch": ("Manifest skill name 'beta' does not match its directory '.agents/skills/alpha'.", manifest_text([("beta", alpha[0])])),
            "status": ("Manifest skill 'alpha' has unsupported status 'draft'.", manifest_text([("alpha", alpha[0])], status="draft")),
            "version": ("The repository manifest must declare exactly version: 1.", "skills:\n  - name: alpha\n"),
            "missing source": ("Manifest skill directory does not exist:", manifest_text([("gamma", ".agents/skills/gamma")])),
        }
        for label, (fragment, text) in cases.items():
            with self.subTest(case=label):
                self.assert_manifest_error(fragment, text)

    def test_extensions_cannot_nest_or_duplicate(self):
        root = manifest_text([("alpha", ".agents/skills/alpha")], extensions=(".agents/repository/*/manifest.yaml",))
        nested = manifest_text([("beta", ".agents/skills/beta")], extensions=("x/*.yaml",))
        self.assert_manifest_error("Manifest extensions cannot declare nested skill_manifests lists:", root, {".agents/repository/ext/manifest.yaml": nested})
        duplicate = manifest_text([("alpha", ".agents/skills/alpha")])
        self.assert_manifest_error("Duplicate manifest skill name: alpha", root, {".agents/repository/ext/manifest.yaml": duplicate})

    def test_sources_with_markers_or_links_are_refused(self):
        text = manifest_text([("alpha", ".agents/skills/alpha")])
        skill = self.repo / ".agents" / "skills" / "alpha"
        (skill / MARKER_NAME).write_bytes(b"{}")
        self.assert_manifest_error(f"Manifest skill contains the reserved installer marker '{MARKER_NAME}':", text)
        (skill / MARKER_NAME).unlink()
        write_files(skill, {f"references/{MARKER_NAME}": "{}"})
        self.assert_manifest_error(f"Manifest skill source contains the reserved installer marker '{MARKER_NAME}':", text)
        (skill / "references" / MARKER_NAME).unlink()
        make_dir_link(skill / "linked", self.repo / ".agents" / "skills" / "beta")
        self.assert_manifest_error(f"Manifest skill source contains a symbolic link or junction: {skill / 'linked'}", text)


class DigestTests(unittest.TestCase):
    NAMES = ("a.md", "B.md", "_under.md", "a-b.md", "ab.md", "Éclair.md", "sub/Readme.md", "sub-dir/x.md", "subdir/y.md")

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="acs-digest-"))
        self.addCleanup(remove_all, self.root)
        write_files(self.root, {name: f"{name}\n" for name in self.NAMES})
        write_files(self.root, {MARKER_NAME: "{}", f"sub/{MARKER_NAME}": "{}"})

    def test_the_canonical_digest_sorts_paths_ordinally(self):
        import hashlib

        files = sorted([*self.NAMES, f"sub/{MARKER_NAME}"])
        lines = []
        for relative in files:
            data = (self.root / relative).read_bytes()
            lines.append(f"{relative}\0{len(data)}\0{hashlib.sha256(data).hexdigest()}")
        expected = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()

        self.assertEqual(manifest.tree_digest(str(self.root)), (expected, len(files)))

    def test_the_legacy_digest_exists_only_on_windows(self):
        with mock.patch.object(manifest, "IS_WINDOWS", False):
            self.assertIsNone(manifest.legacy_tree_digest(str(self.root)))
            self.assertFalse(manifest.digest_matches_recorded(str(self.root), "0" * 64))

    def test_bytecode_caches_are_left_out_of_the_digests(self):
        canonical = manifest.tree_digest(str(self.root))
        legacy = manifest.legacy_tree_digest(str(self.root))
        write_files(
            self.root,
            {"__pycache__/notes.txt": "cache\n", "sub/__pycache__/Readme.cpython-312.pyc": b"cache", "tool.PYC": b"cache", "sub/tool.pyo": b"cache"},
        )

        self.assertEqual(manifest.tree_digest(str(self.root)), canonical)
        self.assertEqual(manifest.legacy_tree_digest(str(self.root)), legacy)
        self.assertEqual(manifest.tree_digest(str(self.root), include_bytecode=True)[1], canonical[1] + 4)
        write_files(self.root, {"__pycache___/kept.md": "kept\n", "tool.pyc.md": "kept\n"})
        self.assertEqual(manifest.tree_digest(str(self.root))[1], canonical[1] + 2)

    def powershell_digest(self, *switches: str) -> str:
        module = ROOT / "setup" / "shared" / "AgentContext.Setup.psm1"
        if not module.is_file():
            self.skipTest("The PowerShell setup module is not present.")
        script = (
            "$module = Import-Module -Name $env:ACS_MODULE -PassThru -Force; "
            f"& $module {{ (Get-TreeDigest -Root $env:ACS_ROOT -ExcludeName '.agent-context-managed.json' {' '.join(switches)}).Sha256 }}"
        )
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            env={**os.environ, "ACS_MODULE": str(module), "ACS_ROOT": str(self.root)},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return completed.stdout.strip().lower()

    @unittest.skipUnless(IS_WINDOWS and shutil.which("powershell"), "Windows PowerShell is required")
    def test_the_legacy_digest_matches_the_powershell_module(self):
        legacy = manifest.legacy_tree_digest(str(self.root))
        self.assertEqual(legacy, self.powershell_digest())
        self.assertNotEqual(legacy, manifest.tree_digest(str(self.root))[0])

    @unittest.skipUnless(IS_WINDOWS and shutil.which("powershell"), "Windows PowerShell is required")
    def test_the_powershell_module_leaves_out_the_same_bytecode_caches(self):
        write_files(self.root, {"sub/__pycache__/Readme.cpython-312.pyc": b"cache", "tool.PYC": b"cache", "sub/tool.pyo": b"cache"})

        self.assertEqual(self.powershell_digest(), manifest.legacy_tree_digest(str(self.root)))
        self.assertEqual(self.powershell_digest("-IncludeBytecodeCaches"), manifest.legacy_tree_digest(str(self.root), include_bytecode=True))


class JunctionModeEntryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.source = base / "repository" / "demo"
        self.elsewhere = base / "elsewhere" / "demo"
        for folder in (self.source, self.elsewhere):
            write_files(folder, {"SKILL.md": "---\nname: demo\n---\n"})
        self.root = base / "skills"
        self.root.mkdir()
        self.entry = SkillEntry("demo", "demo", str(self.source), tree_digest(str(self.source))[0])

    def error(self, target: Path, junction_mode: bool, entry: SkillEntry | None = None) -> str | None:
        make_dir_link(self.root / "demo", target)
        return surface_entry_error(entry or self.entry, str(self.root), "identity", junction_mode)

    def test_a_junction_to_the_source_is_exact_in_junction_mode(self):
        self.assertIsNone(self.error(self.source, True))

    def test_a_junction_is_still_refused_outside_junction_mode(self):
        self.assertIn("symbolic link or junction", self.error(self.source, False))

    def test_a_junction_elsewhere_is_refused_in_junction_mode(self):
        self.assertIn("symbolic link or junction", self.error(self.elsewhere, True))

    def test_a_junction_through_another_link_is_refused_in_junction_mode(self):
        intermediate = self.root.parent / "intermediate"
        make_dir_link(intermediate, self.source)
        self.assertIn("symbolic link or junction", self.error(intermediate, True))

    def test_a_link_differing_only_in_case_passes_only_where_the_os_ignores_case(self):
        upper = str(self.source).upper()
        with mock.patch("agent_context_setup.paths.IS_WINDOWS", True):
            self.assertTrue(same_lexical_path(upper, str(self.source)))
        with mock.patch("agent_context_setup.paths.IS_WINDOWS", False), mock.patch("sys.platform", "linux"):
            self.assertFalse(same_lexical_path(upper, str(self.source)))
            self.assertTrue(same_lexical_path(str(self.source), str(self.source)))

    def test_a_windows_symbolic_link_is_refused_in_junction_mode(self):
        with mock.patch("agent_context_setup.surfaces.IS_WINDOWS", True), mock.patch("os.path.islink", return_value=True):
            self.assertIn("symbolic link or junction", self.error(self.source, True))

    def test_a_junction_for_a_projected_entry_is_refused_in_junction_mode(self):
        projected = SkillEntry("demo", "demo", str(self.source), self.entry.tree_sha256, skill_text="---\nname: demo\n---\n")
        self.assertIn("symbolic link or junction", self.error(self.source, True, projected))


class PythonGuardTests(unittest.TestCase):
    def test_the_setup_core_refuses_python_older_than_3_11(self):
        with mock.patch.object(sys, "version_info", (3, 10, 14, "final", 0)), self.assertRaises(SystemExit) as raised:
            runpy.run_path(str(ROOT / "setup" / "agent_context_setup.py"), run_name="guarded")

        self.assertEqual(
            raised.exception.code,
            "Agent Context setup requires Python 3.11 or later (it imports tomllib); this is Python 3.10.14.",
        )

    def test_the_setup_core_loads_on_python_3_11(self):
        with mock.patch.object(sys, "version_info", (3, 11, 0, "final", 0)):
            namespace = runpy.run_path(str(ROOT / "setup" / "agent_context_setup.py"), run_name="guarded")

        self.assertTrue(callable(namespace.get("main")))


class AgentTeamWarningTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.fragment = self.root / "fragment.json"
        self.fragment.write_text(json.dumps({"env": {"CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS": "1"}}), encoding="utf-8")
        self.msys2 = self.root / "msys64"
        self.cli = self.root / "claude.exe"

    def warnings(self, windows_host=True):
        return claude_agent_team_warnings(str(self.fragment), str(self.msys2), str(self.cli), windows_host)

    def test_enabled_teams_without_tmux_or_cli_warn_twice(self):
        found = self.warnings()
        self.assertEqual(2, len(found))
        self.assertIn("MSYS2 tmux is missing", found[0])
        self.assertIn("Claude Code CLI is not installed", found[1])

    def test_installed_prerequisites_do_not_warn(self):
        (self.msys2 / "usr" / "bin").mkdir(parents=True)
        (self.msys2 / "usr" / "bin" / "tmux.exe").write_text("", encoding="utf-8")
        self.cli.write_text("", encoding="utf-8")
        self.assertEqual([], self.warnings())

    def test_teams_off_or_another_host_do_not_warn(self):
        self.assertEqual([], self.warnings(windows_host=False))
        self.fragment.write_text(json.dumps({"env": {}}), encoding="utf-8")
        self.assertEqual([], self.warnings())


if __name__ == "__main__":
    unittest.main()
