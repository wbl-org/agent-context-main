from __future__ import annotations

import gzip
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import instruction_rule_ledger as ledger
from scripts.tests.support import git

BASELINE = "docs/audits/instruction-context-budget/baseline-units.json"
DISPOSITIONS = "docs/audits/instruction-context-budget/dispositions.json"
INDEX = {
    "schemaVersion": 3,
    "always": ["docs/core.md"],
    "modes": {"read-only": [], "mutation": ["docs/mutation.md"]},
    "projects": {"Alpha": ["docs/alpha.md"], "Beta": []},
    "runtimeProfiles": {"codex-local": ["docs/local.md"], "chatgpt-connector": []},
}
BUDGET = {
    "schemaVersion": 1,
    "enforcement": "warn",
    "maxBundleBytes": 100000,
    "bytesPerTokenEstimate": 4,
    "modeSets": [["read-only"], ["mutation"]],
    "coverage": {
        "runtimeAliases": {"codex-local": ["Codex"], "chatgpt-connector": ["ChatGPT"]},
        "guardUnits": [{"name": "transition", "path": "docs/core.md", "contains": "stop before the first write"}],
    },
}
CORE = """# Core

> Version: 1
> Last updated: 2026-10-01

Agents must stop before the first write and switch to the mutation lifecycle.

- Never push without review.
- Never push before an approved review.
- Codex agents run the setup script after cloning.
- Agents run the cleanup script after cloning.
- Read the [mutation guide](mutation.md#mutation) before editing.

Background paragraph about the history of this guide.

| Topic | Note |
|---|---|
| Limit | ten files |
"""
FILES = {
    "docs/core.md": CORE,
    "docs/mutation.md": "# Mutation\n\n- Record every changed path.\n",
    "docs/alpha.md": "# Alpha\n\n- Alpha builds use the nightly cache.\n",
    "docs/local.md": "# Local\n\n- Keep the local checkout clean.\n",
    ".agents/skills/editor/SKILL.md": "---\nname: editor\ndescription: Edit files.\n---\n\n# Editor\n\nFollow the steps.\n",
}
PUSH_RULE = "Never push without review."
APPROVAL = {"date": "2026-10-06", "quote": "Drop the rule."}
SCRIPT_ERROR = "{where} changes {path}, which can change the code that decides reach; commit that change without the Instruction-Migration trailer"


def unit(path: str, text: str) -> str:
    return ledger.unit_hash(ledger.normalize(path, text))


def regenerate_error(commit: str) -> str:
    return (
        f"{BASELINE} is not the baseline that commit {commit[:12]} regenerates: its files or units differ, either from a hand edit "
        "or from running code that segments or normalizes that tree differently; never edit it by hand, and no later change "
        "may alter how that tree resolves"
    )


class SegmentationTests(unittest.TestCase):
    def test_markdown_splits_into_paragraphs_items_rows_quotes_and_fences(self):
        text = "\n".join([
            "# Title",
            "",
            "> Version: 2",
            "> Owner: team",
            "> Note: keep this.",
            "",
            "Paragraph line one",
            "continues here.",
            "",
            "- Item one",
            "  continues.",
            "  - Nested item.",
            "1. Numbered item.",
            "",
            "| A | B |",
            "|---|---|",
            "| x | y |",
            "",
            "```bash",
            "echo hi",
            "",
            "```",
            "",
            "> Quoted rule must hold.",
            "",
        ])
        units = ledger.segment("docs/a.md", text.encode("utf-8"))
        self.assertEqual(
            [
                (3, "Owner: team Note: keep this."),
                (7, "Paragraph line one continues here."),
                (10, "Item one continues."),
                (12, "Nested item."),
                (13, "Numbered item."),
                (15, "| A | B |"),
                (17, "| x | y |"),
                (19, "```bash echo hi ```"),
                (24, "Quoted rule must hold."),
            ],
            [(item["line"], item["text"]) for item in units],
        )

    def test_read_only_transition_guard_rejects_missing_lifecycle_transition(self):
        budget = json.loads((ROOT / ".agents/instruction-budget.json").read_text(encoding="utf-8"))
        guard = next(item for item in budget["coverage"]["guardUnits"] if item["name"] == "read-only-transition")
        path = guard["path"]
        source = (ROOT / path).read_text(encoding="utf-8")
        transition = " and enter the mutation lifecycle below"
        self.assertIn(transition, source)
        tree = mock.Mock(name="transition_fixture")
        tree.name = "transition fixture"
        resolver = mock.Mock()

        def file_units(text):
            return [item | {"hash": unit(path, item["text"])} for item in ledger.segment(path, text.encode("utf-8"))]

        resolver.file_units.return_value = file_units(source)
        self.assertEqual(1, len(ledger.guard_units(resolver, tree, [guard])))
        resolver.file_units.return_value = file_units(source.replace(transition, "", 1))
        with self.assertRaisesRegex(ledger.LedgerError, "guard unit read-only-transition matches 0 units"):
            ledger.guard_units(resolver, tree, [guard])

    def test_relative_links_normalize_to_repository_paths(self):
        moved = ledger.segment("docs/core.md", b"- See [guide](mutation.md#x) and [here](#y).\n")
        rooted = ledger.segment("README.md", b"- See [guide](docs/mutation.md#x) and [here](docs/core.md#y).\n")
        self.assertEqual("See [guide](docs/mutation.md#x) and [here](docs/core.md#y).", moved[0]["text"])
        self.assertEqual(moved[0]["text"], rooted[0]["text"])
        self.assertEqual("[web](https://example.com/a.md)", ledger.normalize("docs/a.md", "[web](https://example.com/a.md)"))

    def test_line_endings_do_not_change_units_and_other_files_are_whole(self):
        self.assertEqual(ledger.segment("a.md", b"- Rule one.\r\n- Rule two.\r\n"), ledger.segment("a.md", b"- Rule one.\n- Rule two.\n"))
        whole = ledger.segment("a.json", b'{\n  "a": 1\n}\n')
        self.assertEqual([{"line": 1, "text": '{ "a": 1 }'}], whole)

    def test_a_fence_closes_only_on_its_own_marker(self):
        text = "\n".join([
            "````markdown", "```", "[inside](docs/a.md)", "# Inside", "```", "````",
            "~~~", "```", "~~~", "[after](docs/b.md)", "# After", "```", "[code](docs/c.md)", "```python", "````  ",
            "[last](docs/d.md)", "",
        ])
        self.assertEqual({"docs/b.md", "docs/d.md"}, ledger.linked_paths("README.md", text.encode("utf-8")))
        self.assertEqual({"after"}, ledger.heading_anchors(text))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            git(root, "init", "--quiet")
            (root / "README.md").write_text(text, encoding="utf-8")
            self.assertEqual(2, ledger.link_findings(root)["linkCount"])

    def test_a_committed_crlf_file_has_the_identity_of_its_unchanged_working_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            git(root, "init", "--quiet")
            with (root / ".git" / "config").open("a", encoding="utf-8") as config:
                config.write("[user]\n\tname = WBLD4A\n\temail = test@example.invalid\n[core]\n\tautocrlf = false\n[commit]\n\tgpgsign = false\n")
            (root / "scripts").mkdir()
            (root / "scripts" / "crlf.py").write_bytes(b"a = 1\r\nb = 2\r\n")
            (root / "scripts" / "lf.py").write_bytes(b"a = 1\n")
            git(root, "add", ".")
            git(root, "commit", "--quiet", "-m", "chore: line endings")
            repository = ledger.Git(root)
            try:
                commit, working = ledger.CommitTree(repository, git(root, "rev-parse", "HEAD")), ledger.WorkingTree(repository)
                self.assertEqual(working.identity("scripts/crlf.py"), commit.identity("scripts/crlf.py"))
                self.assertEqual(commit.blobs["scripts/lf.py"], commit.identity("scripts/lf.py"))
                self.assertEqual([], ledger.changed_paths(commit, working))
                (root / "scripts" / "crlf.py").write_bytes(b"a = 1\r\nb = 3\r\n")
                self.assertEqual(["scripts/crlf.py"], ledger.changed_paths(commit, ledger.WorkingTree(repository)))
            finally:
                repository.close()


class LedgerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.root = Path(cls.directory.name).resolve()
        git(cls.root, "init", "--quiet")
        with (cls.root / ".git" / "config").open("a", encoding="utf-8") as config:
            config.write("[user]\n\tname = WBLD4A\n\temail = test@example.invalid\n[core]\n\tautocrlf = false\n[commit]\n\tgpgsign = false\n")
        fixture = cls()
        for path, text in FILES.items():
            fixture.write(path, text)
        fixture.write_json(".agents/instruction-index.json", INDEX)
        fixture.write_json(".agents/instruction-budget.json", BUDGET)
        fixture.dispose()
        fixture.commit("initial")
        cls.baseline_run = fixture.run_main("baseline")
        fixture.commit("baseline")
        cls.baseline_commit = fixture.head()

    def setUp(self):
        git(self.root, "checkout", "--quiet", "--force", "-B", "main", self.baseline_commit)
        git(self.root, "clean", "--quiet", "-fdx")

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")

    def write_json(self, path: str, data: object) -> None:
        self.write(path, json.dumps(data, indent=2) + "\n")

    def read(self, path: str) -> str:
        return (self.root / path).read_text(encoding="utf-8")

    def edit(self, path: str, old: str, new: str) -> None:
        text = self.read(path)
        self.assertIn(old, text)
        self.write(path, text.replace(old, new, 1))

    def on_demand(self, *entries: dict) -> None:
        self.write_json(".agents/instruction-index.json", INDEX | {"onDemand": list(entries)})

    def dispose(self, *entries: dict) -> None:
        self.write_json(DISPOSITIONS, {"schemaVersion": 1, "dispositions": list(entries)})

    def spec(self, data: object) -> str:
        self.write_json("spec.json", data)
        return str(self.root / "spec.json")

    def commit(self, message: str) -> None:
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "-m", message)

    def head(self) -> str:
        return git(self.root, "rev-parse", "HEAD")

    def test_history_and_anchor_read_paths_git_quotes_verbatim(self):
        on_disk = ["docs/résumé.md", "docs/with space.md"]
        index_only = ['docs/q"uote.md', "docs/tab\there.md"]
        for name in on_disk:
            self.write(name, "text\n")
        git(self.root, "add", "--all")
        blob = git(self.root, "hash-object", "-w", str(self.root / on_disk[0]))
        for name in index_only:
            git(self.root, "-c", "core.protectNTFS=false", "update-index", "--add", "--cacheinfo", f"100644,{blob},{name}")
        git(self.root, "commit", "--quiet", "-m", "docs: add special names")
        added = self.head()
        repository = ledger.Git(self.root)
        try:
            commits, head = ledger.history(repository, self.baseline_commit)
            self.assertEqual(head, added)
            self.assertEqual([commit["paths"] for commit in commits], [sorted(on_disk + index_only)])
            for name in index_only:
                self.assertEqual(ledger.baseline_anchor(repository, name), (added, []))
        finally:
            repository.close()

    def test_history_reads_a_message_holding_record_and_unit_separators(self):
        self.write("docs/one.md", "one\n")
        self.write("docs/two.md", "two\n")
        self.commit("docs: add\n\nbody\x1etext\x1fmore\n\nInstruction-Migration: 20261006T000000Z-test")
        added = self.head()
        repository = ledger.Git(self.root)
        try:
            commits, head = ledger.history(repository, self.baseline_commit)
        finally:
            repository.close()
        self.assertEqual(head, added)
        self.assertEqual([(commit["sha"], commit["migration"], commit["paths"]) for commit in commits], [(added, True, ["docs/one.md", "docs/two.md"])])

    def test_history_batches_paths_without_confusing_sha_names_or_empty_commits(self):
        self.write("docs/old.md", "old\n")
        self.commit("docs: add old")
        first = self.head()
        self.write(first, "a file named after a commit\n")
        self.commit("docs: add SHA-like path")
        second = self.head()
        git(self.root, "commit", "--quiet", "--allow-empty", "-m", "chore: empty")
        empty = self.head()
        git(self.root, "checkout", "--quiet", "-B", "batch-side")
        self.write("docs/side.md", "side\n")
        self.commit("docs: side")
        side = self.head()
        git(self.root, "checkout", "--quiet", "main")
        git(self.root, "mv", "docs/old.md", "docs/new.md")
        self.commit("docs: rename")
        renamed = self.head()
        git(self.root, "merge", "--quiet", "--no-ff", "batch-side", "-m", "merge side")
        merged = self.head()
        repository = ledger.Git(self.root)
        self.addCleanup(repository.close)
        with mock.patch.object(repository, "run", wraps=repository.run) as run:
            commits, head = ledger.history(repository, self.baseline_commit)
        self.assertEqual(3, run.call_count)
        self.assertEqual(merged, head)
        self.assertEqual({
            first: ["docs/old.md"],
            second: [first],
            empty: [],
            side: ["docs/side.md"],
            renamed: ["docs/new.md", "docs/old.md"],
            merged: [],
        }, {commit["sha"]: commit["paths"] for commit in commits})

    def test_history_paths_rejects_incomplete_git_output(self):
        repository = mock.Mock()
        sha = "a" * 40
        repository.run.return_value = sha + "\0:raw\0"
        with self.assertRaises(ledger.LedgerError):
            ledger.history_paths(repository, [sha])
        repository.run.return_value = ""
        with self.assertRaises(ledger.LedgerError):
            ledger.history_paths(repository, [sha])

    def migrate(self, message: str = "refactor: move rules") -> None:
        self.commit(f"{message}\n\nInstruction-Migration: 20261006T000000Z-test")

    def run_main(self, *arguments: str) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = ledger.main(["--repository-root", str(self.root), *arguments])
        return code, stdout.getvalue(), stderr.getvalue()

    def check(self, migration: bool = True) -> dict:
        return ledger.coverage(self.root, migration)

    def move_push_rule(self, target: str = "docs/review.md") -> None:
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.write(target, f"# Review\n\n- {PUSH_RULE}\n")

    def registry(self, *skills: str) -> None:
        self.write_json("docs/registry.json", {"skills": list(skills)})

    def merge_registry(self) -> tuple[list[str], str]:
        self.write_json(".agents/instruction-index.json", INDEX | {"always": ["docs/core.md", "docs/registry.json"]})
        self.registry("a")
        self.commit("docs: add the registry")
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.registry("a", "b")
        self.commit("docs: register b")
        git(self.root, "checkout", "--quiet", "main")
        self.registry("a", "c")
        self.commit("docs: register c")
        git(self.root, "merge", "--quiet", "--no-ff", "--no-commit", "-s", "ours", "side")
        self.registry("a", "b", "c")
        self.commit("merge side")
        sides = [unit("docs/registry.json", json.dumps({"skills": ["a", name]}, indent=2) + "\n") for name in "bc"]
        return sides, unit("docs/registry.json", json.dumps({"skills": ["a", "b", "c"]}, indent=2) + "\n")

    def record_merge(self, sides: list[str], merged: str) -> None:
        self.dispose(*({"unit": side, "kind": "deduplicated", "survivor": merged, "justification": "Merged."} for side in sides))

    def test_baseline_is_deterministic(self):
        code, output, _ = self.baseline_run
        self.assertEqual(0, code)
        self.assertEqual({"fileCount": 4, "unitCount": 12, "combinationCount": 18, "path": BASELINE}, json.loads(output))
        committed = self.read(BASELINE)
        self.run_main("baseline")
        self.assertEqual(committed, self.read(BASELINE))
        baseline = json.loads(committed)
        self.assertEqual(["docs/alpha.md", "docs/core.md", "docs/local.md", "docs/mutation.md"], [item["path"] for item in baseline["files"]])
        self.assertEqual(["projects.Alpha"], baseline["files"][0]["layers"])
        core = baseline["files"][1]["units"]
        self.assertEqual([6, 8, 9, 10, 11, 12, 14, 16, 18], [row[0] for row in core])
        self.assertEqual({2}, {len(row) for row in core})
        self.assertEqual(unit("docs/core.md", PUSH_RULE), core[1][1])
        self.assertEqual([{"name": "transition", "path": "docs/core.md", "hash": core[0][1]}], baseline["guardUnits"])
        reaches = {item["path"]: item["reach"] for item in baseline["files"]}
        self.assertEqual(4, len(set(reaches.values())))
        self.assertEqual(16, len(baseline["combinations"]))

    def test_unchanged_tree_passes(self):
        code, output, _ = self.run_main("check")
        self.assertEqual(0, code)
        report = json.loads(output)
        self.assertEqual([], report["errors"])
        self.assertEqual((12, 18, 0), (report["unitCount"], report["combinationCount"], report["dispositionCount"]))
        self.assertEqual(self.baseline_commit, report["baselineCommit"])

    def test_edited_baseline_is_rejected(self):
        self.edit(BASELINE, '"unitCount": 12', '"unitCount": 13')
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn("differs from the copy commit", errors[0])
        self.commit("chore: edit baseline")
        changed = self.head()
        errors = self.check()["errors"]
        self.assertIn(f"changed after commit {self.baseline_commit[:12]} added it: {changed[:12]}", errors[0])

    def test_baseline_that_its_commit_does_not_regenerate_is_rejected(self):
        stale = self.read(BASELINE)
        git(self.root, "checkout", "--quiet", "--force", "-B", "main", f"{self.baseline_commit}~1")
        self.write(BASELINE, stale)
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.commit("chore: add a stale baseline")
        added = self.head()
        errors = self.check()["errors"]
        self.assertEqual([regenerate_error(added)], errors)

    def test_code_that_segments_the_anchor_tree_differently_names_both_causes(self):
        normalize = ledger.normalize
        with mock.patch.object(ledger, "normalize", lambda path, text: normalize(path, text).lower()):
            errors = self.check(migration=False)["errors"]
        self.assertEqual([regenerate_error(self.baseline_commit)], errors)
        self.assertEqual([], self.check(migration=False)["errors"])

    def test_regenerated_baseline_never_moves_the_first_anchor(self):
        git(self.root, "rm", "--quiet", BASELINE)
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.migrate()
        deleted = self.head()
        self.run_main("baseline")
        self.commit("chore: regenerate the baseline")
        added = self.head()
        report = self.check(migration=False)
        self.assertEqual(self.baseline_commit, report["baselineCommit"])
        self.assertEqual(
            [
                f"{BASELINE} was deleted by commit {deleted[:12]} after commit {self.baseline_commit[:12]} added it",
                f"{BASELINE} was added again by commit {added[:12]} after commit {self.baseline_commit[:12]} added it",
                f"{BASELINE} in the working tree differs from the copy commit {self.baseline_commit[:12]} added",
            ],
            report["errors"],
        )

    def test_code_that_resolves_the_anchor_tree_differently_is_rejected(self):
        resolve = ledger.resolver.resolve

        def without_mutation(*arguments, **options):
            return [path for path in resolve(*arguments, **options) if path != "docs/mutation.md"]

        self.edit("docs/mutation.md", "- Record every changed path.\n", "")
        self.migrate()
        with mock.patch.object(ledger.resolver, "resolve", without_mutation):
            errors = self.check(migration=False)["errors"]
        self.assertEqual(
            [
                f"the running code resolves the tree of commit {self.baseline_commit[:12]} differently from the code that froze "
                f"{BASELINE} (the reach of docs/mutation.md); no later change may alter how that tree resolves"
            ],
            errors,
        )
        self.assertEqual(1, len(self.check(migration=False)["errors"]))

    def test_baseline_path_is_not_configurable(self):
        self.write_json(".agents/instruction-budget.json", BUDGET | {"coverage": BUDGET["coverage"] | {"baseline": "docs/other-baseline.json"}})
        for command in ("baseline", "check"):
            with self.subTest(command=command):
                code, _, stderr = self.run_main(command)
                self.assertEqual(2, code)
                self.assertIn("coverage.baseline is not a coverage setting; the baseline and dispositions paths are fixed", stderr)
        self.assertFalse((self.root / "docs/other-baseline.json").exists())

    def test_dropping_one_of_two_copies_is_a_loss(self):
        copy = "Never push before an approved review."
        self.edit("docs/mutation.md", "- Record", f"- {copy}\n- Record")
        self.commit("docs: repeat the review rule for mutations")
        self.assertEqual([], self.check(migration=False)["errors"])
        self.edit("docs/mutation.md", f"- {copy}\n", "")
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn(f"docs/core.md:9 unit {unit('docs/core.md', copy)} loses a copy in 9 of 18 combinations it needs", errors[0])
        self.dispose({"unit": unit("docs/core.md", copy), "kind": "deduplicated", "survivor": unit("docs/core.md", copy), "justification": "The core copy covers mutations."})
        self.assertEqual([], self.check()["errors"])

    def test_uncommitted_removal_is_upstream_unless_checked_as_a_migration(self):
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.assertEqual([], self.check(migration=False)["errors"])
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertTrue(errors[0].startswith(f"docs/core.md:8 unit {unit('docs/core.md', PUSH_RULE)} is lost in 18 of 18 combinations"))
        self.assertIn(PUSH_RULE, errors[0])
        code, _, _ = self.run_main("check", "--migration")
        self.assertEqual(1, code)

    def test_migration_commit_that_drops_a_unit_fails_and_upstream_commit_does_not(self):
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.migrate()
        report = self.check(migration=False)
        self.assertEqual(1, len(report["errors"]))
        self.assertEqual((0, 1), (report["replayedCommits"], report["migrationCommits"]))
        git(self.root, "reset", "--quiet", "--hard", self.baseline_commit)
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.commit("docs: drop the push rule")
        report = self.check(migration=False)
        self.assertEqual([], report["errors"])
        self.assertEqual((1, 0, 11), (report["replayedCommits"], report["migrationCommits"], report["unitCount"]))

    def test_migration_never_changes_the_check_code_or_its_coverage_settings(self):
        resolver_path = "scripts/resolve_instruction_scope.py"
        widened = BUDGET | {"coverage": BUDGET["coverage"] | {"runtimeAliases": {"codex-local": ["agents"]}}}
        self.write(resolver_path, "FILTERED = ['docs/core.md']\n")
        self.write_json(".agents/instruction-budget.json", widened)
        expected = [
            SCRIPT_ERROR.format(where="the uncommitted migration", path=resolver_path),
            "the uncommitted migration changes the coverage settings of .agents/instruction-budget.json; commit that change without the Instruction-Migration trailer",
        ]
        self.assertEqual(expected, self.check()["errors"])
        self.assertEqual([], self.check(migration=False)["errors"])
        self.migrate()
        migrated = self.head()
        self.assertEqual(
            [error.replace("the uncommitted migration", f"migration commit {migrated[:12]}") for error in expected],
            self.check(migration=False)["errors"],
        )
        git(self.root, "reset", "--quiet", "--hard", self.baseline_commit)
        self.write_json(".agents/instruction-budget.json", BUDGET | {"maxBundleBytes": 90000})
        self.migrate()
        self.assertEqual([], self.check(migration=False)["errors"])
        self.write(resolver_path, "FILTERED = ['docs/core.md']\n")
        self.commit("fix(scripts): filter the resolver")
        self.assertEqual([], self.check(migration=False)["errors"])

    def test_migration_never_changes_the_alias_registry(self):
        aliases = ".agents/repository-aliases.json"
        self.write_json(aliases, {"schemaVersion": 1, "transfers": []})
        self.assertEqual([SCRIPT_ERROR.format(where="the uncommitted migration", path=aliases)], self.check()["errors"])
        self.commit("chore: add the alias registry")
        self.assertEqual([], self.check(migration=False)["errors"])

    def test_migration_never_changes_a_script_the_check_can_import(self):
        shadow = "scripts/fnmatch.py"
        self.write(shadow, "fnmatchcase = None\n")
        self.write("scripts/tests/test_shadow.py", "VALUE = 1\n")
        self.assertEqual([SCRIPT_ERROR.format(where="the uncommitted migration", path=shadow)], self.check()["errors"])
        self.migrate()
        migrated = self.head()
        self.assertEqual([SCRIPT_ERROR.format(where=f"migration commit {migrated[:12]}", path=shadow)], self.check(migration=False)["errors"])
        git(self.root, "reset", "--quiet", "--hard", self.baseline_commit)
        self.write(shadow, "fnmatchcase = None\n")
        self.commit("feat(scripts): add a helper")
        self.assertEqual([], self.check(migration=False)["errors"])
        git(self.root, "rm", "--quiet", shadow)
        self.write("Scripts/glob.py", "glob = None\n")
        changed = ("Scripts/glob.py", shadow)
        self.assertEqual([SCRIPT_ERROR.format(where="the uncommitted migration", path=path) for path in changed], self.check()["errors"])
        self.migrate()
        migrated = self.head()
        self.assertEqual(
            [SCRIPT_ERROR.format(where=f"migration commit {migrated[:12]}", path=path) for path in changed],
            self.check(migration=False)["errors"],
        )

    def test_verbatim_move_behind_a_mandatory_skill_pointer_passes(self):
        self.move_push_rule()
        self.on_demand({"path": "docs/review.md", "skill": "editor", "when": "Before pushing"})
        self.assertEqual(1, len(self.check()["errors"]))
        self.edit(".agents/skills/editor/SKILL.md", "Follow the steps.", "Follow the [review rules](../../../docs/review.md).")
        self.assertEqual([], self.check()["errors"])
        self.migrate()
        self.assertEqual([], self.check(migration=False)["errors"])

    def test_reference_without_a_linking_owner_reaches_nothing(self):
        background = "Background paragraph about the history of this guide."
        self.move_push_rule()
        self.edit("docs/core.md", f"{background}\n\n", "")
        self.write("docs/history.md", f"# History\n\n{background}\n")
        self.on_demand(
            {"path": "docs/review.md", "when": "Before pushing"},
            {"path": "docs/history.md", "stage": 7, "when": "When the history matters"},
        )
        errors = self.check()["errors"]
        self.assertEqual(2, len(errors))
        self.assertIn(unit("docs/core.md", PUSH_RULE), errors[0])
        self.assertIn(unit("docs/core.md", background), errors[1])

    def test_migration_that_removes_a_project_or_a_mode_set_fails(self):
        self.write_json(".agents/instruction-index.json", INDEX | {"projects": {"Alpha": ["docs/alpha.md"]}})
        self.migrate()
        self.edit("docs/core.md", "- Never push before", "- Always tag releases.\n- Never push before")
        self.commit("docs: add the tag rule")
        errors = self.check(migration=False)["errors"]
        self.assertEqual(12, len(errors))
        self.assertEqual(
            "the working tree no longer resolves 6 expected combinations, e.g. read-only / Beta / - / generic/unregistered; "
            "read-only / Beta / codex-local / generic/unregistered; read-only / Beta / chatgpt-connector / generic/unregistered; "
            "and 3 more; only an upstream change may remove one",
            errors[0],
        )
        self.assertTrue(all("is lost in" in error for error in errors[1:]))
        git(self.root, "reset", "--quiet", "--hard", self.baseline_commit)
        self.write_json(".agents/instruction-budget.json", BUDGET | {"modeSets": [["mutation"]]})
        self.migrate()
        self.assertIn("no longer resolves 9 expected combinations, e.g. read-only / - / - / generic/unregistered", self.check(migration=False)["errors"][0])
        git(self.root, "reset", "--quiet", "--hard", self.baseline_commit)
        self.write_json(".agents/instruction-index.json", INDEX | {"projects": {"Alpha": ["docs/alpha.md"]}})
        self.commit("chore: retire the Beta project")
        report = self.check(migration=False)
        self.assertEqual([], report["errors"])
        self.assertEqual(12, report["combinationCount"])

    def test_stage_pointer_is_mandatory_only_where_an_inline_file_links_it(self):
        self.move_push_rule()
        self.on_demand({"path": "docs/review.md", "stage": 7, "when": "Before pushing"})
        self.edit("docs/mutation.md", "- Record every changed path.", "- Record every changed path.\n- Read the [review rules](review.md) before pushing.")
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn("is lost in 9 of 18 combinations it needs, e.g. read-only / - / - / generic/unregistered", errors[0])
        rule = unit("docs/core.md", PUSH_RULE)
        self.dispose({"unit": rule, "kind": "mode-scoped", "modes": ["mutation"], "justification": "Pushing happens only while mutating."})
        self.assertEqual([], self.check()["errors"])
        self.dispose({"unit": rule, "kind": "mode-scoped", "modes": ["read-only"], "justification": "Wrong mode."})
        self.assertIn("the unit is lost inside its modes: read-only / - / - / generic/unregistered", self.check()["errors"][0])
        guard = unit("docs/core.md", "Agents must stop before the first write and switch to the mutation lifecycle.")
        self.edit("docs/core.md", "Agents must stop before the first write and switch to the mutation lifecycle.\n\n", "")
        self.dispose(
            {"unit": rule, "kind": "mode-scoped", "modes": ["mutation"], "justification": "Pushing happens only while mutating."},
            {"unit": guard, "kind": "removed", "justification": "Test.", "userApproval": APPROVAL},
        )
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn(f"guard unit {guard} no longer reaches every combination it needs", errors[0])

    def test_narrowing_to_one_project_needs_a_project_scoped_disposition(self):
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.edit("docs/alpha.md", "- Alpha builds", f"- {PUSH_RULE}\n- Alpha builds")
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn("is lost in 12 of 18 combinations", errors[0])
        rule = unit("docs/core.md", PUSH_RULE)
        self.dispose({"unit": rule, "kind": "project-scoped", "projects": ["Alpha"], "justification": "Only Alpha pushes."})
        report = self.check()
        self.assertEqual([], report["errors"])
        self.assertEqual(1, report["dispositionCount"])
        self.dispose({"unit": rule, "kind": "project-scoped", "projects": ["Beta"], "justification": "Wrong project."})
        self.assertIn("the unit is lost inside its projects: read-only / Beta / - / generic/unregistered", self.check()["errors"][0])
        self.dispose({"unit": rule, "kind": "project-scoped", "projects": ["Gamma"], "justification": "Unknown."})
        self.assertIn("it names unknown project Gamma", self.check()["errors"][0])

    def test_deduplicated_unit_needs_a_survivor_that_reaches_every_combination(self):
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        rule = unit("docs/core.md", PUSH_RULE)
        survivor = unit("docs/core.md", "Never push before an approved review.")
        self.dispose({"unit": rule, "kind": "deduplicated", "survivor": survivor, "justification": "Same rule."})
        self.assertEqual([], self.check()["errors"])
        narrow = unit("docs/mutation.md", "Record every changed path.")
        self.dispose({"unit": rule, "kind": "deduplicated", "survivor": narrow, "justification": "Not the same."})
        self.assertIn(f"its survivor {narrow} does not reach read-only / - / - / generic/unregistered", self.check()["errors"][0])
        self.dispose({"unit": rule, "kind": "deduplicated", "survivor": "0" * 16, "justification": "Missing."})
        self.assertIn("is not a unit of the working tree", self.check()["errors"][0])

    def test_deduplicated_unit_with_several_rules_needs_every_survivor_to_reach_every_combination(self):
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        rule = unit("docs/core.md", PUSH_RULE)
        review = unit("docs/core.md", "Never push before an approved review.")
        transition = unit("docs/core.md", "Agents must stop before the first write and switch to the mutation lifecycle.")
        self.dispose({"unit": rule, "kind": "deduplicated", "survivors": [review, transition], "justification": "Two rules."})
        self.assertEqual([], self.check()["errors"])
        code, _, _ = self.run_main("report", "--output", "packet.md", "--migration")
        self.assertEqual(0, code)
        packet = self.read("packet.md")
        self.assertIn(f"Survivor `{review}`:\n\n> Never push before an approved review.", packet)
        self.assertIn(f"Survivor `{transition}`:\n\n> Agents must stop before the first write", packet)
        narrow = unit("docs/mutation.md", "Record every changed path.")
        self.dispose({"unit": rule, "kind": "deduplicated", "survivors": [review, narrow], "justification": "One is narrower."})
        self.assertIn(f"its survivor {narrow} does not reach read-only / - / - / generic/unregistered", self.check()["errors"][0])
        self.dispose({"unit": rule, "kind": "deduplicated", "survivors": [review, "0" * 16], "justification": "One is missing."})
        self.assertIn(f"its survivor {'0' * 16} is not a unit of the working tree", self.check()["errors"][0])

    def test_deduplicated_disposition_names_one_survivor_form(self):
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        rule = unit("docs/core.md", PUSH_RULE)
        review = unit("docs/core.md", "Never push before an approved review.")
        shapes = [
            ({"survivor": review, "survivors": [review]}, "names either a survivor or survivors, not both"),
            ({"survivors": []}, "survivors must be a non-empty list of distinct unit hashes"),
            ({"survivors": [review, review]}, "survivors must be a non-empty list of distinct unit hashes"),
            ({"survivors": ["xyz"]}, "survivors must be a non-empty list of distinct unit hashes"),
            ({"survivors": review}, "survivors must be a non-empty list of distinct unit hashes"),
            ({}, "needs the survivor unit hash"),
        ]
        for fields, message in shapes:
            with self.subTest(fields=fields):
                self.dispose({"unit": rule, "kind": "deduplicated", "justification": "Shape."} | fields)
                errors = self.check()["errors"]
                self.assertEqual(f"disposition 0 (deduplicated) {message}", errors[0])
                self.assertTrue(any(error.startswith(f"docs/core.md:8 unit {rule} is lost") for error in errors[1:]))

    def test_runtime_scoped_unit_must_name_its_runtime(self):
        codex = "Codex agents run the setup script after cloning."
        generic = "Agents run the cleanup script after cloning."
        self.edit("docs/core.md", f"- {codex}\n- {generic}\n", "")
        self.edit("docs/local.md", "- Keep", f"- {codex}\n- {generic}\n- Keep")
        errors = self.check()["errors"]
        self.assertEqual(2, len(errors))
        self.assertTrue(all("is lost in 12 of 18 combinations" in error for error in errors))
        self.dispose(
            {"unit": unit("docs/core.md", codex), "kind": "runtime-scoped", "runtimeProfiles": ["codex-local"], "justification": "Codex only."},
            {"unit": unit("docs/core.md", generic), "kind": "runtime-scoped", "runtimeProfiles": ["codex-local"], "justification": "Codex only."},
        )
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn(f"unit {unit('docs/core.md', generic)}: the runtime-scoped disposition does not hold: the unit text does not name runtime codex-local", errors[0])

    def test_runtime_loaded_loss_must_stay_inside_the_listed_runtimes(self):
        local = "Keep the local checkout clean."
        self.edit("docs/local.md", f"- {local}\n", "")
        self.dispose({"unit": unit("docs/local.md", local), "kind": "runtime-loaded", "runtimeProfiles": ["codex-local"], "justification": "The client loads it."})
        self.assertEqual([], self.check()["errors"])
        self.dispose({"unit": unit("docs/local.md", local), "kind": "runtime-loaded", "runtimeProfiles": ["chatgpt-connector"], "justification": "Wrong client."})
        self.assertIn("the unit is lost where no listed runtime loads it: read-only / - / codex-local / generic/unregistered", self.check()["errors"][0])

    def test_removed_unit_needs_the_user_approval(self):
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        rule = unit("docs/core.md", PUSH_RULE)
        self.dispose({"unit": rule, "kind": "removed", "justification": "Obsolete."})
        errors = self.check()["errors"]
        self.assertIn("disposition 0 (removed) needs userApproval with the date and the user's words", errors)
        self.assertTrue(any(error.startswith("docs/core.md:8") for error in errors))
        self.dispose({"unit": rule, "kind": "removed", "justification": "Obsolete.", "userApproval": APPROVAL})
        self.assertEqual([], self.check()["errors"])
        code, _, _ = self.run_main("report", "--output", "packet.md", "--migration")
        self.assertEqual(0, code)
        packet = self.read("packet.md")
        self.assertIn(f"## `{rule}` — removed", packet)
        self.assertIn("- User approval (2026-10-06): Drop the rule.", packet)
        self.assertIn(f"> {PUSH_RULE}", packet)

    def test_report_links_resolve_from_the_report_location(self):
        detail = {
            "disposition": {"unit": "0" * 16, "kind": "deduplicated", "survivor": "1" * 16, "justification": "Same."},
            "valid": True, "path": "docs/core.md", "line": 8, "lost": 1, "needed": 1,
            "text": "See [core](docs/core.md#core), [web](https://example.com), and [self](#top).",
            "survivors": [["1" * 16, "See [local](docs/local.md)."]],
        }
        packet = ledger.render_report({"details": [detail]}, "docs/audits/report.md")
        self.assertIn("> See [core](../core.md#core), [web](https://example.com), and [self](#top).", packet)
        self.assertIn("> See [local](../local.md).", packet)
        self.edit("docs/core.md", "- Read the [mutation guide](mutation.md#mutation) before editing.\n", "")
        self.dispose({
            "unit": unit("docs/core.md", "Read the [mutation guide](mutation.md#mutation) before editing."),
            "kind": "removed",
            "justification": "Obsolete.",
            "userApproval": APPROVAL,
        })
        code, _, _ = self.run_main("report", "--output", "docs/audits/packet.md", "--migration")
        self.assertEqual(0, code)
        self.assertIn("> Read the [mutation guide](../mutation.md#mutation) before editing.", self.read("docs/audits/packet.md"))
        code, output, _ = self.run_main("links")
        self.assertEqual(0, code, output)

    def test_upstream_additions_and_edits_are_protected_from_later_migrations(self):
        self.edit("docs/core.md", "- Never push before", "- Always tag releases.\n- Never push before")
        self.commit("docs: add the tag rule")
        self.edit("docs/core.md", PUSH_RULE, "Never push without two reviews.")
        self.commit("docs: tighten the push rule")
        self.write("logs/run.md", "# Run\n")
        self.commit("docs(logs): record a run")
        report = self.check(migration=False)
        self.assertEqual([], report["errors"])
        self.assertEqual((2, 13), (report["replayedCommits"], report["unitCount"]))
        self.edit("docs/core.md", "- Always tag releases.\n", "")
        self.edit("docs/core.md", "- Never push without two reviews.\n", "")
        self.migrate()
        errors = self.check(migration=False)["errors"]
        self.assertEqual(2, len(errors))
        self.assertIn(unit("docs/core.md", "Never push without two reviews."), errors[0])
        self.assertIn(unit("docs/core.md", "Always tag releases."), errors[1])

    def test_late_branch_edit_does_not_revive_a_retired_combination(self):
        active, retired = 0b01, 0b10
        both = active | retired
        protected = {}
        older_branch = {"universe": both, "reach": {}}
        removal = {"universe": active, "reach": {}}
        after_branch_edit = {"universe": both, "reach": {"new": ([both], "docs/core.md", 1)}}

        expected = ledger.apply_upstream(protected, both, older_branch, removal)
        expected = ledger.apply_upstream(protected, expected, older_branch, after_branch_edit)

        self.assertEqual(expected, active)
        self.assertEqual(protected["new"]["levels"], [active])

        active_branch = {"universe": active, "reach": {"new": ([active], "docs/core.md", 1)}}
        expected = ledger.apply_upstream(protected, expected, active_branch, after_branch_edit)

        self.assertEqual(expected, both)
        self.assertEqual(protected["new"]["levels"], [both])

    def test_merge_resolution_that_drops_an_upstream_unit_is_a_loss(self):
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", "- Never push before", "- Always tag releases.\n- Never push before")
        self.commit("docs: add the tag rule")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/alpha.md", "nightly", "weekly")
        self.commit("docs: change the Alpha cache")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        errors = self.check(migration=False)["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn(unit("docs/core.md", "Always tag releases."), errors[0])

    def rewrite_push_rule_on_both_sides(self) -> None:
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", PUSH_RULE, "Never push without a recorded review.")
        self.commit("docs: shorten the push rule")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/core.md", PUSH_RULE, "Never push without two reviews.")
        self.commit("docs: narrow the push rule")

    def test_merge_that_keeps_one_concurrent_rewrite_of_a_rule_needs_no_disposition(self):
        rewrites = {
            "main": ("side", "Never push without a recorded review.", "Never push without two reviews."),
            "side": ("main", "Never push without two reviews.", "Never push without a recorded review."),
        }
        for branch, (other, dropped, kept) in rewrites.items():
            with self.subTest(merged_into=branch):
                self.setUp()
                self.rewrite_push_rule_on_both_sides()
                git(self.root, "checkout", "--quiet", branch)
                git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", f"merge {other}", other)
                report = self.check(migration=False)
                self.assertEqual([], report["errors"])
                self.assertEqual(1, len(report["warnings"]))
                self.assertIn(f"unit {unit('docs/core.md', dropped)} was dropped by merge", report["warnings"][0])
                self.assertIn(unit("docs/core.md", kept), report["warnings"][0])

    def test_unrelated_history_merged_into_the_range_does_not_crash_the_replay(self):
        git(self.root, "checkout", "--quiet", "--orphan", "unrelated-root")
        git(self.root, "rm", "--quiet", "-rf", ".")
        self.write("notes.md", "# Notes\n")
        self.commit("docs: start an unrelated history")
        git(self.root, "checkout", "--quiet", "main")
        git(self.root, "merge", "--quiet", "--no-ff", "--allow-unrelated-histories", "-m", "merge unrelated-root", "unrelated-root")
        report = self.check(migration=False)
        self.assertEqual([], report["errors"])
        self.assertEqual(0, report["replayedCommits"])

    def test_rewrites_in_unrelated_histories_are_reported_as_a_loss_not_a_crash(self):
        git(self.root, "checkout", "--quiet", "--orphan", "unrelated-rewrite")
        (self.root / BASELINE).unlink()
        self.commit("docs: copy the tree into an unrelated history")
        self.edit("docs/core.md", PUSH_RULE, "Never push without a recorded review.")
        self.commit("docs: shorten the push rule")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/core.md", PUSH_RULE, "Never push without two reviews.")
        self.commit("docs: narrow the push rule")
        git(self.root, "merge", "--quiet", "--no-ff", "--allow-unrelated-histories", "-s", "ours", "-m", "merge unrelated-rewrite", "unrelated-rewrite")
        errors = self.check(migration=False)["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn(unit("docs/core.md", "Never push without a recorded review."), errors[0])

    def test_dropped_rewrite_held_again_in_another_file_and_lost_by_a_later_merge_is_a_loss(self):
        dropped = "Never push without a recorded review."
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        self.write("docs/review.md", f"# Review\n\n- {dropped}\n")
        self.commit("docs: restore the recorded-review rule")
        git(self.root, "checkout", "--quiet", "-B", "later")
        self.write("docs/later.md", "# Later\n")
        self.commit("docs: add a later page")
        git(self.root, "checkout", "--quiet", "main")
        self.write("docs/main.md", "# Main\n")
        self.commit("docs: add a main page")
        git(self.root, "merge", "--quiet", "--no-ff", "--no-commit", "later")
        self.edit("docs/review.md", f"- {dropped}\n", "")
        self.commit("merge later")
        errors = self.check(migration=False)["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn(unit("docs/review.md", dropped), errors[0])

    def test_merge_bases_tell_unrelated_histories_from_a_failure(self):
        git(self.root, "checkout", "--quiet", "--orphan", "unrelated-bases")
        self.commit("docs: copy the tree into an unrelated history")
        repository = ledger.Git(self.root)
        self.assertEqual([], repository.merge_bases(self.head(), self.baseline_commit))
        self.assertEqual([self.baseline_commit], repository.merge_bases(self.baseline_commit, self.baseline_commit))
        with self.assertRaises(ledger.LedgerError):
            repository.merge_bases(self.baseline_commit, "0" * 40)

    def test_edit_of_a_file_that_already_held_a_copy_of_the_dropped_rewrite_keeps_the_resolution(self):
        self.write("docs/notes.md", "# Notes\n\n- Never push without a recorded review.\n- Keep notes short.\n")
        self.commit("docs: add notes")
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        self.edit("docs/notes.md", "Keep notes short.", "Keep notes brief.")
        self.commit("docs: edit the notes")
        self.assertEqual([], self.check(migration=False)["errors"])

    def test_later_edit_of_the_kept_concurrent_rewrite_needs_no_disposition(self):
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        self.edit("docs/core.md", "Never push without two reviews.", "Never push without three reviews.")
        self.commit("docs: widen the push rule")
        report = self.check(migration=False)
        self.assertEqual([], report["errors"])
        self.assertEqual(1, len(report["warnings"]))
        self.assertIn(f"which commit {self.head()[:12]} later changed", report["warnings"][0])

    def test_any_later_upstream_edit_of_the_kept_concurrent_rewrite_needs_no_disposition(self):
        two = "Never push without two reviews."
        edits = {
            "with its neighbor": (f"- {two}\n- Never push before", "- Never push without two signed reviews.\n- Always push after"),
            "into an unrelated text": (two, "Use the release checklist."),
        }
        for name, (old, new) in edits.items():
            for committed in (True, False):
                with self.subTest(name, committed=committed):
                    self.setUp()
                    self.rewrite_push_rule_on_both_sides()
                    git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
                    self.edit("docs/core.md", old, new)
                    if committed:
                        self.commit("docs: change the push rule")
                    report = self.check(migration=False)
                    self.assertFalse([error for error in report["errors"] if unit("docs/core.md", "Never push without a recorded review.") in error], report)
                    self.assertTrue(any("later changed" in warning for warning in report["warnings"]), report)

    def test_later_edit_of_a_kept_rule_with_less_reach_does_not_excuse_the_loss(self):
        weekly = "Alpha builds use the weekly cache."
        for committed in (True, False):
            with self.subTest(committed=committed):
                self.setUp()
                git(self.root, "checkout", "--quiet", "-B", "side")
                self.edit("docs/alpha.md", "nightly", "weekly")
                self.edit("docs/core.md", "- Never push before", f"- {weekly}\n- Never push before")
                self.commit("docs: use the weekly Alpha cache everywhere")
                git(self.root, "checkout", "--quiet", "main")
                self.edit("docs/alpha.md", "nightly", "hourly")
                self.commit("docs: use the hourly Alpha cache")
                git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
                self.assertTrue(any(unit("docs/core.md", weekly) in error for error in self.check(migration=False)["errors"]))
                self.edit("docs/alpha.md", "hourly cache", "hourly shared cache")
                if committed:
                    self.commit("docs: share the Alpha cache")
                errors = self.check(migration=False)["errors"]
                self.assertTrue(any(unit("docs/core.md", weekly) in error for error in errors), errors)

    def test_merge_keeping_a_revert_to_replaced_text_over_a_concurrent_rewrite_is_a_loss(self):
        rewritten = "Never push without a review."
        self.edit("docs/core.md", PUSH_RULE, rewritten)
        self.commit("docs: reword the push rule")
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", rewritten, "Never push without a recorded review.")
        self.commit("docs: record the review")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/core.md", rewritten, PUSH_RULE)
        self.commit("docs: restore the push rule")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        report = self.check(migration=False)
        self.assertTrue(any(unit("docs/core.md", "Never push without a recorded review.") in error for error in report["errors"]), report)
        self.assertFalse(report["warnings"], report)

    def test_branch_resolution_does_not_excuse_the_rule_its_merge_back_kept(self):
        two, recorded = "Never push without two reviews.", "Never push without a recorded review."
        for keep_both in (False, True):
            with self.subTest(keep_both=keep_both):
                self.setUp()
                self.rewrite_push_rule_on_both_sides()
                git(self.root, "checkout", "--quiet", "side")
                git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge main into side", "main")
                self.edit("docs/core.md", recorded, "Never push without a recorded peer review.")
                self.commit("docs: name the peer review")
                git(self.root, "checkout", "--quiet", "main")
                git(self.root, "merge", "--quiet", "--no-ff", "--no-commit", "-s", "ours", "side")
                if keep_both:
                    self.edit("docs/core.md", f"- {two}\n", f"- {two}\n- Never push without a recorded peer review.\n")
                self.commit("merge side")
                self.edit("docs/core.md", f"- {two}\n", "")
                self.migrate()
                errors = self.check(migration=False)["errors"]
                self.assertTrue(any(unit("docs/core.md", two) in error for error in errors), errors)

    def test_rule_restored_on_main_and_removed_by_a_branch_that_merges_main_is_a_loss(self):
        rule = f"- {PUSH_RULE}\n"
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", rule, "")
        self.commit("docs: drop the push rule on the side")
        git(self.root, "checkout", "--quiet", "main")
        original = (self.root / "docs/core.md").read_text(encoding="utf-8")
        self.edit("docs/core.md", rule, "")
        self.commit("docs: drop the push rule")
        self.write("docs/core.md", original)
        self.commit("docs: restore the push rule")
        git(self.root, "checkout", "--quiet", "side")
        git(self.root, "merge", "--quiet", "--no-ff", "-m", "merge main", "main")
        git(self.root, "checkout", "--quiet", "main")
        git(self.root, "merge", "--quiet", "--no-ff", "-m", "merge side", "side")
        errors = self.check(migration=False)["errors"]
        self.assertTrue(any(unit("docs/core.md", PUSH_RULE) in error for error in errors), errors)

    def test_rule_restored_after_the_merge_that_dropped_it_stays_protected(self):
        recorded = "Never push without a recorded review."
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        self.edit("docs/core.md", "- Never push without two reviews.\n", f"- Never push without two reviews.\n- {recorded}\n")
        self.commit("docs: restore the recorded review rule")
        self.edit("docs/core.md", f"- {recorded}\n", "")
        self.migrate()
        report = self.check(migration=False)
        self.assertTrue(any(unit("docs/core.md", recorded) in error for error in report["errors"]), report)
        self.assertFalse(report["warnings"], report)

    def test_merge_dropping_the_refinement_of_a_cherry_picked_rewrite_is_a_loss(self):
        refined = "Never push without two recorded reviews."
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/alpha.md", "nightly", "weekly")
        self.commit("docs: change the Alpha cache")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/core.md", PUSH_RULE, "Never push without two reviews.")
        self.commit("docs: narrow the push rule")
        rewrite = self.head()
        git(self.root, "checkout", "--quiet", "side")
        git(self.root, "cherry-pick", "--quiet", rewrite)
        self.assertNotEqual(rewrite, self.head())
        self.edit("docs/core.md", "Never push without two reviews.", refined)
        self.commit("docs: record the two reviews")
        git(self.root, "checkout", "--quiet", "main")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        report = self.check(migration=False)
        self.assertTrue(any(unit("docs/core.md", refined) in error for error in report["errors"]), report)
        self.assertFalse(report["warnings"], report)

    def test_merge_keeping_a_reverted_rule_over_a_concurrent_rewrite_is_a_loss(self):
        cases = {
            "the kept side reverted": ("main", "Never push without two reviews.", "Never push without a recorded review."),
            "the dropped side reverted": ("side", "Never push without a recorded review.", "Never push without two reviews."),
        }
        for name, (reverting, reverted, lost) in cases.items():
            with self.subTest(name):
                self.setUp()
                self.rewrite_push_rule_on_both_sides()
                git(self.root, "checkout", "--quiet", reverting)
                self.edit("docs/core.md", reverted, PUSH_RULE)
                self.commit("docs: restore the push rule")
                git(self.root, "checkout", "--quiet", "main")
                git(self.root, "merge", "--quiet", "--no-ff", "--no-commit", "-s", "ours", "side")
                self.write("docs/core.md", CORE)
                self.commit("merge side, keeping the original push rule")
                report = self.check(migration=False)
                self.assertTrue(any(unit("docs/core.md", lost) in error for error in report["errors"]), report)
                self.assertFalse(report["warnings"], report)

    def test_opposite_resolutions_of_a_criss_cross_merge_cannot_drop_the_rule(self):
        self.rewrite_push_rule_on_both_sides()
        main_rewrite = self.head()
        git(self.root, "checkout", "--quiet", "side")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge main into side", main_rewrite)
        git(self.root, "checkout", "--quiet", "main")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side into main", "side~1")
        git(self.root, "merge", "--quiet", "--no-ff", "--no-commit", "-s", "ours", "side")
        self.edit("docs/core.md", "- Never push without two reviews.\n", "")
        self.commit("merge side again, dropping the push rule")
        errors = self.check(migration=False)["errors"]
        for text in ("Never push without a recorded review.", "Never push without two reviews."):
            self.assertTrue(any(unit("docs/core.md", text) in error for error in errors), errors)

    def test_merge_keeping_a_superseded_step_of_the_other_rewrite_is_a_loss(self):
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", PUSH_RULE, "Never push without a review.")
        self.commit("docs: reword the push rule")
        self.edit("docs/core.md", "Never push without a review.", "Never push without a recorded review.")
        self.commit("docs: apply the review note to the push rule")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/core.md", PUSH_RULE, "Never push without two reviews.")
        self.commit("docs: narrow the push rule")
        git(self.root, "merge", "--quiet", "--no-ff", "--no-commit", "-s", "ours", "side")
        self.edit("docs/core.md", "Never push without two reviews.", "Never push without a review.")
        self.commit("merge side, keeping its first wording")
        errors = self.check(migration=False)["errors"]
        self.assertTrue(any(unit("docs/core.md", "Never push without two reviews.") in error for error in errors), errors)

    def test_rule_kept_by_ours_after_its_rewrite_was_dropped_elsewhere_stays_protected(self):
        dropped = "Never push without two reviews."
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "checkout", "--quiet", "side")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge main into side", "main")
        git(self.root, "checkout", "--quiet", "main")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        self.edit("docs/core.md", f"- {dropped}\n", "")
        self.migrate()
        errors = self.check(migration=False)["errors"]
        self.assertTrue(any(unit("docs/core.md", dropped) in error for error in errors), errors)

    def test_merge_keeping_one_rewrite_still_loses_what_else_the_other_side_changed(self):
        added = "Never delete the audit log."
        cases = {
            "a rule added elsewhere": (
                ("- Agents run the cleanup script after cloning.\n", f"- Agents run the cleanup script after cloning.\n- {added}\n"),
                added,
            ),
            "a rule added beside the rewrite": (
                ("- Never push before", f"- {added}\n- Never push before"),
                added,
            ),
            "a second rule rewritten": (
                ("Agents run the cleanup script after cloning.", "Agents run the cleanup script before pushing."),
                "Agents run the cleanup script before pushing.",
            ),
        }
        for name, ((old, new), lost) in cases.items():
            with self.subTest(name):
                self.setUp()
                git(self.root, "checkout", "--quiet", "-B", "side")
                self.edit("docs/core.md", PUSH_RULE, "Never push without a recorded review.")
                self.edit("docs/core.md", old, new)
                self.commit("docs: shorten the push rule and change another")
                git(self.root, "checkout", "--quiet", "main")
                self.edit("docs/core.md", PUSH_RULE, "Never push without two reviews.")
                self.commit("docs: narrow the push rule")
                git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
                errors = self.check(migration=False)["errors"]
                self.assertTrue(any(unit("docs/core.md", lost) in error for error in errors), errors)

    def test_merge_keeping_one_side_of_a_rule_rewritten_twice_on_the_other_needs_no_disposition(self):
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", PUSH_RULE, "Never push without a review.")
        self.commit("docs: reword the push rule")
        self.edit("docs/core.md", "Never push without a review.", "Never push without a recorded review.")
        self.commit("docs: apply the review note to the push rule")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/core.md", PUSH_RULE, "Never push without two reviews.")
        self.commit("docs: narrow the push rule")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        report = self.check(migration=False)
        self.assertEqual([], report["errors"])
        self.assertEqual(1, len(report["warnings"]))
        self.assertIn(unit("docs/core.md", "Never push without a recorded review."), report["warnings"][0])

    def test_merge_dropping_an_unrelated_rule_put_in_place_of_a_rewritten_one_is_a_loss(self):
        added = "Never delete the audit log."
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", PUSH_RULE, added)
        self.commit("docs: replace the push rule with the audit rule")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/core.md", PUSH_RULE, "Never push without two reviews.")
        self.commit("docs: narrow the push rule")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        errors = self.check(migration=False)["errors"]
        self.assertTrue(any(unit("docs/core.md", added) in error for error in errors), errors)

    def test_rewrite_dropped_after_the_merge_that_kept_both_sides_is_a_loss(self):
        recorded = "Never push without a recorded review."
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "merge", "--quiet", "--no-ff", "--no-commit", "-s", "ours", "side")
        self.edit("docs/core.md", "- Never push without two reviews.\n", f"- Never push without two reviews.\n- {recorded}\n")
        self.commit("merge side, keeping both rules")
        git(self.root, "checkout", "--quiet", "-B", "other", "HEAD~1")
        self.edit("docs/alpha.md", "nightly", "weekly")
        self.commit("docs: change the Alpha cache")
        git(self.root, "checkout", "--quiet", "main")
        for name, drop in (("by a migration", self.migrate), ("by a later merge", None)):
            with self.subTest(name):
                git(self.root, "checkout", "--quiet", "-B", "attempt", "main")
                self.edit("docs/core.md", f"- {recorded}\n", "")
                if drop is not None:
                    drop()
                    git(self.root, "merge", "--quiet", "--no-ff", "-m", "merge other", "other")
                else:
                    git(self.root, "merge", "--quiet", "--no-ff", "--no-commit", "other")
                    self.commit("merge other, dropping a rule")
                report = self.check(migration=False)
                self.assertTrue(any(unit("docs/core.md", recorded) in error for error in report["errors"]), report)
                self.assertFalse(report["warnings"], report)

    def test_a_release_restored_from_a_checkpoint_reports_what_a_full_replay_reports(self):
        self.checkpoints()
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        cold = ledger.coverage(self.root, False, cache=True)
        self.assertEqual(1, len(cold["warnings"]))
        self.edit("docs/core.md", "Never push without two reviews.", "Never push without three reviews.")
        self.commit("docs: widen the push rule")
        self.assertEqual(self.check(migration=False), ledger.coverage(self.root, False, cache=True))

    def test_merge_dropping_a_rule_put_in_place_of_a_line_both_sides_deleted_is_a_loss(self):
        added = "Never delete the audit log."
        codex = "- Codex agents run the setup script after cloning.\n"
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", codex, f"- {added}\n")
        self.commit("docs: replace the setup rule with the audit rule")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/core.md", codex, "")
        self.commit("docs: drop the setup rule")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        errors = self.check(migration=False)["errors"]
        self.assertTrue(any(unit("docs/core.md", added) in error for error in errors), errors)

    def test_merge_that_replaces_both_concurrent_rewrites_is_a_loss(self):
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "merge", "--quiet", "--no-ff", "--no-commit", "-s", "ours", "side")
        self.edit("docs/core.md", "Never push without two reviews.", "Never push.")
        self.commit("merge side")
        errors = self.check(migration=False)["errors"]
        self.assertEqual(2, len(errors))
        lost = {unit("docs/core.md", "Never push without a recorded review."), unit("docs/core.md", "Never push without two reviews.")}
        self.assertEqual(lost, {next(item for item in lost if item in error) for error in errors})

    def test_merge_that_drops_a_rewrite_with_no_concurrent_rewrite_is_a_loss(self):
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", PUSH_RULE, "Never push without a recorded review.")
        self.commit("docs: shorten the push rule")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/core.md", "- Never push before", "- Always tag releases.\n- Never push before")
        self.commit("docs: add the tag rule")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        errors = self.check(migration=False)["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn(unit("docs/core.md", "Never push without a recorded review."), errors[0])

    def test_side_commit_merged_after_an_upstream_removal_needs_only_live_combinations(self):
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", "- Never push before", "- Always tag releases.\n- Never push before")
        self.commit("docs: add the tag rule")
        git(self.root, "checkout", "--quiet", "main")
        self.write_json(".agents/instruction-index.json", INDEX | {"projects": {"Alpha": ["docs/alpha.md"]}})
        self.commit("refactor: drop the Beta project")
        git(self.root, "merge", "--quiet", "--no-ff", "-m", "merge side", "side")
        report = self.check(migration=False)
        self.assertEqual([], report["errors"])
        combinations = report["combinationCount"]
        self.edit("docs/core.md", "- Always tag releases.\n", "")
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn(f"{unit('docs/core.md', 'Always tag releases.')} is lost in {combinations} of {combinations}", errors[0])

    def scope(self, repository: str) -> None:
        self.write_json(".agents/repository/agent-context/instruction-scope.json", {
            "schemaVersion": 1, "repository": repository, "default": False, "always": ["docs/scope.md"],
        })

    def test_moved_repository_scope_keeps_its_combinations_for_a_concurrent_edit(self):
        self.write_json(".agents/instruction-index.json", INDEX | {"repositoryScopeDiscovery": {"glob": ".agents/repository/*/instruction-scope.json"}})
        self.write("docs/scope.md", "# Scope\n\n- Scope rule.\n")
        self.scope("WBLD4A/agent-context")
        self.commit("docs: add the agent-context scope")
        combinations = self.check(migration=False)["combinationCount"]
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", PUSH_RULE, "Never push without two reviews.")
        self.commit("docs: tighten the push rule")
        git(self.root, "checkout", "--quiet", "main")
        self.scope("wbl-org/agent-context")
        self.commit("refactor: name the moved repository")
        git(self.root, "merge", "--quiet", "--no-ff", "-m", "merge side", "side")
        report = self.check(migration=False)
        self.assertEqual(([], combinations), (report["errors"], report["combinationCount"]))
        self.edit("docs/core.md", "- Never push without two reviews.\n", "")
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertIn(f"{unit('docs/core.md', 'Never push without two reviews.')} is lost in {combinations} of {combinations}", errors[0])

    def test_upstream_edit_of_a_merged_registry_hands_its_merge_losses_to_the_survivor(self):
        sides, merged = self.merge_registry()
        errors = self.check(migration=False)["errors"]
        self.assertEqual(2, len(errors))
        self.assertIn(sides[0], errors[0])
        self.assertIn(sides[1], errors[1])
        self.record_merge(sides, merged)
        self.commit("docs(audits): record the merged registry")
        self.assertEqual(([], []), tuple(self.check(migration=False)[key] for key in ("errors", "warnings")))
        consumed = [f"disposition for unit {side} covers no current loss" for side in sides]
        self.registry("a", "b", "c", "d")
        report = self.check(migration=False)
        self.assertEqual(([], consumed), (report["errors"], report["warnings"]))
        self.commit("docs: register d")
        report = self.check(migration=False)
        self.assertEqual(([], consumed), (report["errors"], report["warnings"]))

    def test_consumed_merge_dispositions_can_be_deleted(self):
        sides, merged = self.merge_registry()
        self.record_merge(sides, merged)
        self.commit("docs(audits): record the merged registry")
        self.registry("a", "b", "c", "d")
        self.commit("docs: register d")
        self.dispose()
        self.assertEqual(([], []), tuple(self.check(migration=False)[key] for key in ("errors", "warnings")))
        self.commit("docs(audits): drop the consumed dispositions")
        self.registry("a", "b", "c", "d", "e")
        self.assertEqual(([], []), tuple(self.check(migration=False)[key] for key in ("errors", "warnings")))

    def test_migration_that_replaces_a_merge_survivor_needs_a_repoint(self):
        sides, merged = self.merge_registry()
        self.record_merge(sides, merged)
        self.commit("docs(audits): record the merged registry")
        self.registry("a", "b", "c", "d")
        hint = (
            f"the deduplicated disposition does not hold: its survivor {merged} is not a unit of the working tree; name the unit "
            "that now holds its text with a repoint entry of `instruction_rule_ledger.py dispose --spec`"
        )
        uncommitted = self.check()["errors"]
        self.migrate()
        for errors in (uncommitted, self.check(migration=False)["errors"]):
            self.assertEqual(2, len(errors))
            for side, error in zip(sides, errors):
                self.assertTrue(error.startswith(f"docs/registry.json:1 unit {side}: "), error)
                self.assertIn(hint, error)

    def test_hand_over_keeps_the_remaining_survivors_of_a_split_rule_required(self):
        rule = unit("docs/core.md", PUSH_RULE)
        first, second = "Never push a branch without review.", "Never push a tag without review."
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", f"- {first}\n- {second}\n")
        survivors = [unit("docs/core.md", first), unit("docs/core.md", second)]
        self.dispose({"unit": rule, "kind": "deduplicated", "survivors": survivors, "justification": "Split by target."})
        self.migrate()
        self.assertEqual([], self.check(migration=False)["errors"])
        self.edit("docs/core.md", f"- {first}\n", "")
        self.commit("docs: drop the branch rule")
        report = self.check(migration=False)
        self.assertEqual(([], [f"disposition for unit {rule} covers no current loss"]), (report["errors"], report["warnings"]))
        self.edit("docs/core.md", f"- {second}\n", "")
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertTrue(errors[0].startswith(f"docs/core.md:9 unit {survivors[1]} is lost in 18 of 18 combinations"), errors[0])

    def test_hand_over_of_a_lost_copy_keeps_the_remaining_copy_required(self):
        rule = unit("docs/core.md", PUSH_RULE)
        review = "Never push before an approved review."
        self.edit("docs/mutation.md", "- Record", f"- {PUSH_RULE}\n- Record")
        self.commit("docs: repeat the push rule for mutations")
        self.edit("docs/mutation.md", f"- {PUSH_RULE}\n", "")
        self.dispose({"unit": rule, "kind": "deduplicated", "survivor": unit("docs/core.md", review), "justification": "The review rule covers mutations."})
        self.migrate()
        self.assertEqual([], self.check(migration=False)["errors"])
        self.edit("docs/core.md", f"- {review}\n", "")
        self.commit("docs: drop the review rule")
        report = self.check(migration=False)
        self.assertEqual(([], [f"disposition for unit {rule} covers no current loss"]), (report["errors"], report["warnings"]))
        self.dispose()
        self.commit("docs(audits): drop the consumed disposition")
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        errors = self.check()["errors"]
        self.assertEqual(1, len(errors))
        self.assertTrue(errors[0].startswith(f"docs/core.md:8 unit {rule} is lost in 18 of 18 combinations"), errors[0])

    def test_disposition_recorded_after_its_survivor_was_replaced_does_not_hold(self):
        sides, merged = self.merge_registry()
        self.registry("a", "b", "c", "d")
        self.commit("docs: register d")
        self.record_merge(sides, merged)
        errors = self.check(migration=False)["errors"]
        self.assertEqual(2, len(errors))
        for side, error in zip(sides, errors):
            self.assertIn(f"docs/registry.json:1 unit {side}: the deduplicated disposition does not hold: its survivor {merged}", error)
        self.commit("docs(audits): record the merged registry")
        self.registry("a", "b", "c", "d", "e")
        self.assertEqual(errors, self.check(migration=False)["errors"])

    def test_disposition_shape_and_stale_dispositions(self):
        self.dispose(
            {"unit": "xyz", "kind": "forgotten", "justification": ""},
            {"unit": unit("docs/core.md", PUSH_RULE), "kind": "removed", "justification": "Kept.", "userApproval": APPROVAL},
        )
        report = self.check()
        self.assertEqual(
            [
                "disposition 0 unit must be a 16-digit unit hash",
                f"disposition 0 kind must be one of {', '.join(ledger.DISPOSITION_KINDS)}",
                "disposition 0 needs a justification",
            ],
            report["errors"],
        )
        self.assertEqual([f"disposition for unit {unit('docs/core.md', PUSH_RULE)} covers no current loss"], report["warnings"])

    def test_dispose_adds_and_repoints_deduplicated_dispositions(self):
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.write_json(DISPOSITIONS, {"schemaVersion": 1, "note": "Gardé tel quel.", "dispositions": []})
        rule = unit("docs/core.md", PUSH_RULE)
        review = unit("docs/core.md", "Never push before an approved review.")
        add = {"add": [{"unit": rule, "survivors": [{"path": "docs/core.md", "startsWith": "Never push  before"}], "justification": "Same rule."}]}
        code, output, _ = self.run_main("dispose", "--spec", self.spec(add))
        self.assertEqual(0, code)
        self.assertEqual(
            {"path": DISPOSITIONS, "written": True, "repointed": [], "added": [{"unit": rule, "survivors": [review]}], "dispositionCount": 1, "errors": []},
            json.loads(output),
        )
        written = {"schemaVersion": 1, "note": "Gardé tel quel.", "dispositions": [{"unit": rule, "kind": "deduplicated", "survivor": review, "justification": "Same rule."}]}
        self.assertEqual((json.dumps(written, indent=2, ensure_ascii=False) + "\n").encode("utf-8"), (self.root / DISPOSITIONS).read_bytes())
        self.assertEqual([], list((self.root / DISPOSITIONS).parent.glob(".*.tmp")))
        self.assertEqual([], self.check()["errors"])
        self.edit("docs/core.md", "- Never push before an approved review.\n", "- Never push before a review approves the change.\n")
        self.assertTrue(any(f"its survivor {review} is not a unit of the working tree" in error for error in self.check()["errors"]))
        reworded = unit("docs/core.md", "Never push before a review approves the change.")
        target = {"path": "docs/core.md", "startsWith": "Never push before a review"}
        both = {
            "repoint": [{"unit": rule, "replace": [{"from": review, "to": target}], "note": "Reworded."}],
            "add": [{"unit": review, "survivors": [target], "justification": "Reworded."}],
        }
        code, output, _ = self.run_main("dispose", "--spec", self.spec(both))
        self.assertEqual(0, code)
        self.assertEqual([{"unit": rule, "from": review, "to": [reworded]}], json.loads(output)["repointed"])
        self.assertEqual(
            [
                {"unit": rule, "kind": "deduplicated", "survivor": reworded, "justification": "Same rule. Reworded."},
                {"unit": review, "kind": "deduplicated", "survivor": reworded, "justification": "Reworded."},
            ],
            json.loads(self.read(DISPOSITIONS))["dispositions"],
        )
        self.assertEqual([], self.check()["errors"])
        transition = unit("docs/core.md", "Agents must stop before the first write and switch to the mutation lifecycle.")
        split = {"repoint": [{"unit": rule, "replace": [{"from": reworded, "to": [target, {"path": "docs/core.md", "startsWith": "Agents must stop"}]}], "note": "Split."}]}
        code, _, _ = self.run_main("dispose", "--spec", self.spec(split))
        self.assertEqual(0, code)
        self.assertEqual(
            {"unit": rule, "kind": "deduplicated", "survivors": [reworded, transition], "justification": "Same rule. Reworded. Split."},
            json.loads(self.read(DISPOSITIONS))["dispositions"][0],
        )
        self.assertEqual([], self.check()["errors"])

    def test_dispose_reads_a_spec_saved_with_a_byte_order_mark(self):
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.write_json(DISPOSITIONS, {"schemaVersion": 1, "dispositions": []})
        rule = unit("docs/core.md", PUSH_RULE)
        review = unit("docs/core.md", "Never push before an approved review.")
        spec = self.root / "spec.json"
        add = {"add": [{"unit": rule, "survivors": [{"path": "docs/core.md", "startsWith": "Never push  before"}], "justification": "Same rule."}]}
        spec.write_text(json.dumps(add), encoding="utf-8-sig")
        code, output, stderr = self.run_main("dispose", "--spec", str(spec))
        self.assertEqual(0, code, stderr)
        self.assertEqual([{"unit": rule, "survivors": [review]}], json.loads(output)["added"])

    def test_dispose_writes_nothing_unless_every_entry_holds(self):
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        rule = unit("docs/core.md", PUSH_RULE)
        review = unit("docs/core.md", "Never push before an approved review.")
        transition = unit("docs/core.md", "Agents must stop before the first write and switch to the mutation lifecycle.")
        scoped = "5" * 16
        self.dispose(
            {"unit": rule, "kind": "deduplicated", "survivors": [review, transition], "justification": "Same rule."},
            {"unit": scoped, "kind": "mode-scoped", "modes": ["mutation"], "justification": "Only while mutating."},
        )
        before = self.read(DISPOSITIONS)
        spec = {
            "add": [
                {"unit": rule, "survivors": [{"path": "docs/core.md", "startsWith": "Never push"}], "justification": "Again."},
                {"unit": "0" * 16, "survivors": [{"path": "docs/core.md", "startsWith": "Agents"}], "justification": "Two match."},
                {"unit": "1" * 16, "survivors": [{"path": "docs/missing.md", "startsWith": "Rule"}], "justification": "No file."},
                {"unit": "xyz", "survivors": [{"path": "docs/core.md", "startsWith": "Never"}], "justification": "Bad hash."},
                {"unit": "4" * 16, "survivors": [{"path": "docs/core.md", "startsWith": "Nothing starts like this"}], "justification": "No match."},
            ],
            "repoint": [
                {"unit": "2" * 16, "replace": [{"from": review, "to": {"path": "docs/core.md", "startsWith": "Never"}}], "note": "No disposition."},
                {"unit": rule, "replace": [{"from": "3" * 16, "to": {"path": "docs/core.md", "startsWith": "Never"}}], "note": "Not a survivor."},
                {"unit": rule, "replace": [{"from": review, "to": []}], "note": "No target."},
                {"unit": [rule], "replace": [{"from": review, "to": {"path": "docs/core.md", "startsWith": "Never"}}], "note": "A list."},
                {"unit": {"hash": rule}, "replace": [{"from": review, "to": {"path": "docs/core.md", "startsWith": "Never"}}], "note": "An object."},
                {"unit": scoped, "replace": [{"from": review, "to": {"path": "docs/core.md", "startsWith": "Never"}}], "note": "Another kind."},
                {"unit": rule, "replace": [{"from": transition, "to": {"path": "docs/core.md", "startsWith": "Never push before"}}], "note": "Repeat."},
            ],
        }
        code, output, _ = self.run_main("dispose", "--spec", self.spec(spec))
        self.assertEqual(1, code)
        report = json.loads(output)
        self.assertEqual(
            [
                f"repoint 0: unit {'2' * 16} has no valid deduplicated disposition",
                f"repoint 1 replace 0: from must name a current survivor of unit {rule}",
                "repoint 2 replace 0 to must name a survivor",
                "repoint 3 unit must be a 16-digit unit hash",
                "repoint 4 unit must be a 16-digit unit hash",
                f"repoint 5: unit {scoped} has no valid deduplicated disposition",
                f"repoint 6: the survivors of unit {rule} repeat after repointing",
                f"add 0: unit {rule} already has a disposition; repoint it instead",
                "add 1 survivor 0: 2 units of docs/core.md start with 'Agents'; name exactly one",
                "add 2 survivor 0: docs/missing.md is not a file",
                "add 3 unit must be a 16-digit unit hash",
                "add 4 survivor 0: 0 units of docs/core.md start with 'Nothing starts like this'; name exactly one",
            ],
            report["errors"],
        )
        self.assertEqual((False, 2), (report["written"], report["dispositionCount"]))
        self.assertEqual(before, self.read(DISPOSITIONS))
        self.write("spec.json", "{")
        code, _, stderr = self.run_main("dispose", "--spec", str(self.root / "spec.json"))
        self.assertEqual(2, code)
        self.assertIn("cannot read the spec", stderr)
        code, _, stderr = self.run_main("dispose", "--spec", self.spec({"remove": []}))
        self.assertEqual(2, code)
        self.assertIn("must be an object with optional add and repoint lists", stderr)

    def test_unreadable_inputs_exit_2(self):
        self.write(DISPOSITIONS, "{")
        code, _, stderr = self.run_main("check")
        self.assertEqual(2, code)
        self.assertIn("cannot parse", stderr)
        self.dispose()
        self.write_json(".agents/instruction-budget.json", BUDGET | {"modeSets": [["writing"]]})
        code, _, stderr = self.run_main("check")
        self.assertEqual(2, code)
        self.assertIn("modeSets entry", stderr)

    def test_links_report_missing_files_anchors_and_escapes(self):
        self.write("docs/dup.md", "# Dup\n\n## Step\n\n## Step\n")
        self.write(
            "docs/links.md",
            "\n".join([
                "# Links",
                "",
                "See [core](core.md#core), [dir](../docs/), [web](https://example.com), `[code](nowhere.md)`, [self](#links).",
                "See [missing](missing.md) and [bad](core.md#nope).",
                "See [outside](../../outside.md), [second](dup.md#step-1), and [third](dup.md#step-2).",
                "",
                "```text",
                "[fenced](nowhere.md)",
                "```",
                "",
            ]),
        )
        self.write("logs/broken.md", "[broken](nowhere.md)\n")
        code, output, _ = self.run_main("links")
        self.assertEqual(1, code)
        report = json.loads(output)
        self.assertEqual(
            [
                "docs/links.md:4 link missing.md names no file or directory",
                "docs/links.md:4 link core.md#nope names no heading of docs/core.md",
                "docs/links.md:5 link ../../outside.md leaves the repository",
                "docs/links.md:5 link dup.md#step-2 names no heading of docs/dup.md",
            ],
            report["errors"],
        )
        self.assertEqual(9, report["linkCount"])

    def checkpoints(self) -> Path:
        directory = ledger.ReplayCache(ledger.Git(self.root), BASELINE, self.baseline_commit).directory
        shutil.rmtree(directory, ignore_errors=True)
        return directory

    def poison(self, directory: Path) -> None:
        [path] = directory.glob("*.json.gz")
        state = json.loads(gzip.decompress(path.read_bytes()))
        path.write_bytes(gzip.compress(json.dumps(state | {"errors": ["poisoned"]}).encode("utf-8")))

    def test_commit_trees_match_ls_tree(self):
        self.write("docs/nested/deeper/é.md", "# Accent\n")
        self.write("a b.txt", "space\n")
        self.commit("docs: nested files")
        git(self.root, "update-index", "--add", "--cacheinfo", f"160000,{self.baseline_commit},vendor/module")
        git(self.root, "commit", "--quiet", "-m", "chore: gitlink")
        repository = ledger.Git(self.root)
        self.addCleanup(repository.close)
        listed = {}
        for entry in filter(None, repository.run("ls-tree", "-r", "-z", "--full-tree", "HEAD").split("\0")):
            meta, _, path = entry.partition("\t")
            if meta.split()[1] == "blob":
                listed[path] = meta.split()[2]
        tree = ledger.CommitTree(repository, self.head())
        self.assertEqual(list(listed.items()), list(tree.blobs.items()))
        self.assertIn("docs/nested/deeper/é.md", tree.blobs)
        self.assertNotIn("vendor/module", tree.blobs)

    def test_a_replay_restored_from_a_checkpoint_reports_what_a_full_replay_reports(self):
        directory = self.checkpoints()
        self.edit("docs/mutation.md", "- Record", "- Name every changed file.\n- Record")
        self.commit("docs: name changed files")
        self.write("logs/run.md", "run\n")
        self.commit("docs(logs): run")
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.commit("docs: drop the push rule")
        self.assertEqual(self.check(migration=False), ledger.coverage(self.root, False, cache=True))
        self.assertEqual(1, len(list(directory.glob("*.json.gz"))))
        self.edit("docs/alpha.md", "- Alpha builds use the nightly cache.\n", "")
        self.migrate()
        self.write("logs/run.md", "run again\n")
        self.commit("docs(logs): run again")
        for migration in (False, True):
            with self.subTest(migration=migration):
                cold = self.check(migration)
                with mock.patch.object(ledger, "CommitTree", wraps=ledger.CommitTree) as trees:
                    warm = ledger.coverage(self.root, migration, cache=True)
                self.assertEqual(cold, warm)
                self.assertTrue(cold["errors"])
                self.assertEqual(3, trees.call_count)

    def test_a_replay_killed_after_a_progress_checkpoint_is_continued(self):
        directory = self.checkpoints()
        self.edit("docs/mutation.md", "- Record", "- Name every changed file.\n- Record")
        self.commit("docs: name changed files")
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.migrate()
        self.edit("docs/mutation.md", "- Name every changed file.", "- Name each changed file.")
        self.commit("docs: reword")
        cold = self.check(migration=False)
        self.assertTrue(cold["errors"])
        follow, calls = ledger.follow_survivors, []

        def killed(*arguments):
            calls.append(arguments)
            if len(calls) == 2:
                raise KeyboardInterrupt
            follow(*arguments)

        with mock.patch.object(ledger.ReplayCache, "SAVE_SECONDS", 0):
            with mock.patch.object(ledger, "follow_survivors", killed), self.assertRaises(KeyboardInterrupt):
                ledger.coverage(self.root, False, cache=True)
            self.assertEqual(1, len(list(directory.glob("*.json.gz"))))
            with mock.patch.object(ledger, "follow_survivors", wraps=follow) as resumed:
                self.assertEqual(cold, ledger.coverage(self.root, False, cache=True))
            self.assertEqual(2, resumed.call_count)

    def test_a_long_replay_keeps_only_its_last_checkpoint(self):
        directory = self.checkpoints()
        for step in range(4):
            self.write("docs/core.md", (self.root / "docs/core.md").read_text(encoding="utf-8") + f"- Step {step} is new.\n")
            self.commit(f"docs: step {step}")
        with mock.patch.object(ledger.ReplayCache, "SAVE_SECONDS", 0):
            report = ledger.coverage(self.root, False, cache=True)
        self.assertEqual(self.check(migration=False), report)
        self.assertEqual(1, len(list(directory.glob("*.json.gz"))))

    def resume_after_every_save(self, directory: Path) -> tuple[dict, int]:
        cold = self.check(migration=False)
        save, stops = ledger.ReplayCache.save, 0
        with mock.patch.object(ledger.ReplayCache, "SAVE_SECONDS", 0):
            while True:
                shutil.rmtree(directory, ignore_errors=True)
                saves = []

                def killed(cache, name, state):
                    save(cache, name, state)
                    saves.append(name)
                    if len(saves) > stops:
                        raise KeyboardInterrupt

                with mock.patch.object(ledger.ReplayCache, "save", killed):
                    try:
                        ledger.coverage(self.root, False, cache=True)
                        return cold, stops
                    except KeyboardInterrupt:
                        stops += 1
                with self.subTest(saves=stops):
                    self.assertEqual(cold, ledger.coverage(self.root, False, cache=True))

    def test_a_replay_killed_after_any_commit_continues_with_the_merge_resolutions(self):
        directory = self.checkpoints()
        git(self.root, "checkout", "--quiet", "-B", "side")
        self.edit("docs/core.md", PUSH_RULE, "Never push without a review.")
        self.commit("docs: reword the push rule")
        self.edit("docs/core.md", "Never push without a review.", "Never push without a recorded review.")
        self.commit("docs: apply the review note to the push rule")
        git(self.root, "checkout", "--quiet", "main")
        self.edit("docs/core.md", PUSH_RULE, "Never push without two reviews.")
        self.commit("docs: narrow the push rule")
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        self.edit("docs/mutation.md", "- Record", "- Name every changed file.\n- Record")
        self.commit("docs: name changed files")
        cold, stops = self.resume_after_every_save(directory)
        self.assertEqual([], cold["errors"])
        self.assertEqual(1, len(cold["warnings"]))
        self.assertIn("was dropped by merge", cold["warnings"][0])
        self.assertGreater(stops, 2)

    def test_a_replay_killed_after_any_commit_continues_with_the_migration_errors(self):
        directory = self.checkpoints()
        recorded = "Never push without a recorded review."
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        self.edit("docs/core.md", "- Never push without two reviews.\n", f"- Never push without two reviews.\n- {recorded}\n")
        self.commit("docs: restore the recorded review rule")
        self.edit("docs/core.md", f"- {recorded}\n", "")
        self.migrate()
        cold, stops = self.resume_after_every_save(directory)
        self.assertTrue(cold["errors"])
        self.assertGreater(stops, 4)

    def test_a_progress_checkpoint_of_another_run_is_kept(self):
        directory = self.checkpoints()
        first, second = (ledger.ReplayCache(ledger.Git(self.root), BASELINE, self.baseline_commit) for _ in range(2))
        first.save("a", {})
        second.save("a", {})
        second.save("b", {})
        second.save("b", {})
        self.assertEqual(["a.json.gz", "b.json.gz"], sorted(path.name for path in directory.iterdir()))
        second.save("c", {})
        self.assertEqual(["a.json.gz", "c.json.gz"], sorted(path.name for path in directory.iterdir()))

    def test_a_changed_module_changes_the_checkpoint_key_and_an_unrelated_script_does_not(self):
        def seed() -> bytes:
            return ledger.ReplayCache(ledger.Git(self.root), BASELINE, self.baseline_commit).seed

        with tempfile.TemporaryDirectory() as name:
            entry = Path(name).resolve() / "instruction_rule_ledger.py"
            for file in ledger.code_files(Path(ledger.__file__).resolve()):
                shutil.copy(file, entry.parent)
            original = seed()
            with mock.patch.object(ledger, "__file__", str(entry)):
                self.assertEqual(original, seed())
                (entry.parent / "unrelated.py").write_text("value = 1\n", encoding="utf-8")
                self.assertEqual(original, seed())
                for module in ("script_helpers.py", "repository_identity.py"):
                    with self.subTest(module=module):
                        content = (entry.parent / module).read_bytes()
                        (entry.parent / module).write_bytes(content + b"\n")
                        self.assertNotEqual(original, seed())
                        (entry.parent / module).write_bytes(content)

    def test_the_checkpoint_key_follows_the_imported_modules_only(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            files = {
                "entry.py": "import json\nimport direct\n",
                "direct.py": "def late():\n    from nested import value\n    return value\n",
                "nested.py": "import entry\nvalue = 1\n",
                "unrelated.py": "import entry\n",
            }
            for file, content in files.items():
                (directory / file).write_text(content, encoding="utf-8")
            self.assertEqual(
                ["direct.py", "entry.py", "nested.py"],
                [file.name for file in ledger.code_files(directory / "entry.py")],
            )

    def test_the_checkpoint_key_covers_every_loaded_module_of_the_scripts_directory(self):
        code = (
            "import sys; from pathlib import Path; import instruction_rule_ledger as ledger; "
            "home = Path(ledger.__file__).resolve().parent; "
            "files = {Path(m.__file__).resolve() for m in list(sys.modules.values()) if getattr(m, '__file__', None)}; "
            "print(sorted(f.name for f in files if f.parent == home and f not in ledger.code_files(Path(ledger.__file__).resolve())))"
        )
        loaded = subprocess.run(
            [sys.executable, "-c", code], cwd=Path(ledger.__file__).resolve().parent, capture_output=True, text=True, check=True,
        )
        self.assertEqual("[]", loaded.stdout.strip())

    def test_a_changed_registry_file_gives_each_tree_its_own_registry(self):
        first = self.head()
        budget = json.loads((self.root / ledger.BUDGET_PATH).read_text(encoding="utf-8"))
        budget["modeSets"] = budget["modeSets"][:-1]
        self.write(ledger.BUDGET_PATH, json.dumps(budget))
        self.commit("docs: fewer mode sets")
        book = ledger.Ledger(self.root)
        self.addCleanup(book.close)
        before, after, again = (
            book.registry(ledger.CommitTree(book.git, commit), None) for commit in (first, self.head(), first)
        )
        self.assertIs(before, again)
        self.assertEqual(before["modeSets"][:-1], after["modeSets"])
        self.assertNotEqual(before["universe"], after["universe"])

    def test_a_checkpoint_of_other_code_or_another_history_is_not_restored(self):
        directory = self.checkpoints()
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.commit("docs: drop the push rule")
        first = self.head()
        self.edit("docs/mutation.md", "- Record", "- Name every changed file.\n- Record")
        self.commit("docs: name changed files")
        ledger.coverage(self.root, False, cache=True)
        self.poison(directory)
        cold = self.check(migration=False)
        self.assertEqual(["poisoned"], ledger.coverage(self.root, False, cache=True)["errors"])
        with mock.patch.object(ledger.sys, "version", "another interpreter"):
            self.assertEqual(cold, ledger.coverage(self.root, False, cache=True))
        registry = self.root / "aliases.json"
        registry.write_text('{"schemaVersion": 1, "transfers": []}\n', encoding="utf-8")
        with mock.patch.object(ledger, "REGISTRY_PATH", registry):
            self.assertEqual(cold, ledger.coverage(self.root, False, cache=True))
        self.write("logs/run.md", "run\n")
        self.commit("docs(logs): run")
        self.assertEqual(["poisoned"], ledger.coverage(self.root, False, cache=True)["errors"])
        git(self.root, "reset", "--quiet", "--hard", first)
        self.edit("docs/mutation.md", "- Record", "- Name each changed file.\n- Record")
        self.commit("docs: name changed files")
        self.assertEqual(self.check(migration=False), ledger.coverage(self.root, False, cache=True))
        for path in directory.glob("*.json.gz"):
            path.write_bytes(b"not gzip")
        self.assertEqual(self.check(migration=False), ledger.coverage(self.root, False, cache=True))
        for path in directory.glob("*.json.gz"):
            path.write_bytes(gzip.compress(b"{}")[:10] + b"\xff" * 8)
        self.assertEqual(self.check(migration=False), ledger.coverage(self.root, False, cache=True))

    def check_out_pull_request_merge(self, base: str, name: str) -> None:
        git(self.root, "checkout", "--quiet", "-b", name, f"{base}~1")
        self.write(f"{name}.txt", f"{name}\n")
        self.commit(f"docs: {name}")
        git(self.root, "merge", "--quiet", "--no-ff", "-m", "merge main", base)
        git(self.root, "checkout", "--quiet", "--detach", base)
        git(self.root, "merge", "--quiet", "--no-ff", "-m", "temporary merge", name)

    def test_a_later_pull_request_resumes_from_a_kept_checkpoint(self):
        directory = self.checkpoints()
        self.edit("docs/core.md", f"- {PUSH_RULE}\n", "")
        self.migrate()
        for name in ("one", "two"):
            self.write(f"{name}.txt", f"{name}\n")
            self.commit(f"docs: {name}")
        base, said = self.head(), []
        with mock.patch.object(ledger.ReplayCache, "KEPT_STEP", 2):
            self.check_out_pull_request_merge(base, "first")
            ledger.coverage(self.root, False, cache=True, log=said.append)
            self.check_out_pull_request_merge(base, "second")
            report = ledger.coverage(self.root, False, cache=True, log=said.append)
        self.assertEqual(self.check(migration=False), report)
        self.assertTrue(report["errors"])
        self.assertEqual(["replaying 6 of 6", "replaying 4 of 6"], [line.split(" commits")[0] for line in said])
        self.assertEqual(5, len(list(directory.glob("*.json.gz"))))

    def test_kept_checkpoints_are_the_last_multiples_of_the_step(self):
        cache = ledger.ReplayCache(ledger.Git(self.root), BASELINE, self.baseline_commit)
        for total, expected in ((0, set()), (199, set()), (200, {200}), (5642, {4800, 5000, 5200, 5400, 5600})):
            with self.subTest(total=total):
                self.assertEqual(expected, cache.kept(total))

    def test_a_restored_replay_keeps_its_shorter_checkpoints_in_use(self):
        directory = self.checkpoints()
        for step in range(3):
            self.write(f"{step}.txt", "text\n")
            self.commit(f"docs: step {step}")
        with mock.patch.object(ledger.ReplayCache, "KEPT_STEP", 1):
            ledger.coverage(self.root, False, cache=True)
            for path in directory.glob("*.json.gz"):
                os.utime(path, (1, 1))
            ledger.coverage(self.root, False, cache=True)
        times = [path.stat().st_mtime for path in directory.glob("*.json.gz")]
        self.assertEqual(3, len(times))
        self.assertGreater(min(times), 1)

    def test_later_replays_do_not_push_out_a_kept_checkpoint(self):
        directory = self.checkpoints()
        with mock.patch.multiple(ledger.ReplayCache, KEEP=3, KEPT=1, KEPT_STEP=4):
            for step in range(7):
                self.write(f"{step}.txt", "text\n")
                self.commit(f"docs: step {step}")
                if step >= 3:
                    ledger.coverage(self.root, False, cache=True)
        repository = ledger.Git(self.root)
        self.addCleanup(repository.close)
        commits, _ = ledger.history(repository, self.baseline_commit)
        names = ledger.ReplayCache(repository, BASELINE, self.baseline_commit).names([commit["sha"] for commit in commits])
        saved = {path.name.partition(".")[0] for path in directory.glob("*.json.gz")}
        self.assertEqual([4, 6, 7], [count for count, name in enumerate(names) if name in saved])

    def test_a_replay_with_caches_of_one_entry_reports_what_a_full_replay_reports(self):
        self.rewrite_push_rule_on_both_sides()
        git(self.root, "merge", "--quiet", "--no-ff", "-s", "ours", "-m", "merge side", "side")
        self.edit("docs/mutation.md", "- Record", "- Name every changed file.\n- Record")
        self.commit("docs: name changed files")
        cold = self.check(migration=False)
        with mock.patch.object(ledger.Ledger, "MODELS", 1), mock.patch.object(ledger.Ledger, "UNITS", 1):
            with mock.patch.object(ledger.Git, "TREES", 1), mock.patch.object(ledger.Git, "LISTINGS", 1):
                self.assertEqual(cold, self.check(migration=False))


class RecentTests(unittest.TestCase):
    def test_a_full_cache_drops_its_least_recently_used_entry(self):
        cache = ledger.Recent(2)
        cache["a"], cache["b"] = 1, 2
        self.assertEqual(1, cache["a"])
        cache["c"] = 3
        self.assertEqual(["a", "c"], list(cache))


if __name__ == "__main__":
    unittest.main()
