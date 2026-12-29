#!/usr/bin/env python3
"""Run the Agent Context repository checks and report them as JSON.

One command serves local verification, the full runs of `local_checks.py`
started by hand, the `check-agent-context.yml` workflow, which runs every
check but the tests on every push to `main` and on a pull request when it
opens, reopens, leaves draft or gets the `run-ci` label, the `test-agent-context.yml`
workflow, which runs the unit, mod, and JavaScript tests that cover them, and
the `check-setup-platforms.yml` workflow, which stays disabled to spare the
Actions quota (its PowerShell tests run locally on Windows instead):

- `unit-tests`: `scripts/tests`, every skill `scripts/` directory that holds
  `test_*.py`, and every `.agents/repository/**` directory that holds the
  repository policy tests, each through `python -m unittest discover`, without
  bytecode.
  `--jobs auto`, the default, runs as many discover subprocesses at once as
  the processor count, up to 8, or the given number: one per
  `scripts/tests/test_*.py` module, the known slow ones first, one per module
  of a known slow skill directory, and one per other directory. `--jobs 1`
  runs one discover per directory in turn. Either way the suites are
  reported per directory in the same order, each with the summed duration of
  its subprocesses, and the check records its wall-clock duration. A discover
  subprocess still running after 800 seconds per test module it finds is killed
  with every process it started, and its unit fails as timed out.
  From the command line, three machine-wide aids of
  `machine_lock.py` and `check_cache.py` apply: every discover subprocess
  of every running `run_checks.py` first takes one of the CPU slots (the
  processor count up to 8, or `AGENT_CONTEXT_CPU_SLOTS`; 0 disables them);
  in a clean checkout, a unit that already passed on the same Git tree with
  the same Python and installed distributions is reused instead of run again,
  and a pass is stored only when the checkout still holds that tree once the
  units ran (`--no-cache` disables it); and each unit that ran records its
  duration, never failing the check when it cannot, so the check warns about a
  unit whose latest or slowest of its last five runs exceeds 60% of its
  timeout, to split by test class before it times out. Each discover
  subprocess gets its own temporary machine-state directory, so a gate or
  check that a test starts shares none of them;
- the native tests, only with `--native-tests` or `--check`, as
  `test-agent-context.yml` and the full runs of `local_checks.py` pass it. With a `--base` that
  resolves, each runs only for the paths the range changes that it covers,
  and is skipped otherwise; a missing tool is an error:
  - `powershell-tests`, also with `--powershell`: each `scripts/tests/*.ps1`,
    which exercise the Windows local-agent setup; all of them for a
    setup-platform input of `classify_changed_paths.py`, otherwise the
    scripts that name a changed path;
  - `mod-tests`: `claude_mods.py check` of the mod-publisher skill, which runs
    `claude plugin validate` and `claude plugin test`, on each changed mod of
    `claude-mods/`, or on every mod for a change under `.claude-plugin/` or
    to `claude_mods.py` itself;
  - `node-tests`: `node --test` on the `scripts/*.test.mjs` suites of each
    changed skill;
- `ruff`: `ruff check` with `ruff.toml`, which selects syntax errors,
  undefined names, and unused imports and variables, when a `--base` range
  changes a Python file or `ruff.toml`, or always without one; a missing ruff
  is an error;
- `skills`: the skill-builder `quick_validate.py` on every manifest-declared
  skill;
- `skill-sync-lock`: `verify_skill_sync.py` against `.agents/skill-sync-lock.json`;
- `skill-catalog`: the UTF-8 bytes of every manifest skill's name and
  description, extensions included, which every agent loads. An optional
  `skillCatalog` section of `.agents/instruction-budget.json`,
  `{"maxBytes": <bytes>, "enforcement": "warn" | "enforce"}`, sets its
  ceiling; without one, a catalog that grows from the `--base` is a warning;
- `governance`: `check_governance_registry.py`, which checks that the skill
  manifests, the routing registry, the instruction index, and the lifecycle
  flags agree;
- `permissions`: `permission_profiles.py check`, which validates
  `.agents/permissions.json` and builds every profile's native overlays;
- `development-records`: `validate_development_records.py` on `logs/Development`,
  whose legacy-shape warnings are only counted. With a configured evidence
  store it checks the snapshot root or clone named by `AGENT_CONTEXT_LOGS`,
  and is skipped without it: checks never synchronize a snapshot;
- `knowledge-base`: `lint_knowledge_base.py`, which checks the format of the
  `common-problems` and `code-quality` entries, that they hold no identifier
  of tracked work, and that each README index is current;
- `script-references`: `check_script_references.py`, which checks that every
  backticked `scripts/` Python path names a tracked file, that every
  `scripts/*.py` is referenced outside itself and its tests, that
  `docs/scripts-and-workflows.md` has exactly one row per tracked
  `scripts/*.py` and `.github/workflows/*.yml`, and that the copied skill
  scripts still match their source;
- `instruction-budget`: `measure_instruction_budget.py`, which sizes the
  instruction bundle of every resolution combination against
  `.agents/instruction-budget.json`; a combination above the ceiling is a
  warning while `enforcement` is `warn` and an error once it is `enforce`;
- `instruction-coverage`: `instruction_rule_ledger.py check` and `links`, which
  prove that every instruction unit of the frozen baseline is still reachable
  in each resolution combination that reached it, or has a valid recorded
  disposition, and that the governed Markdown files have no broken relative
  link or heading anchor.

With `--base`, the commits of `<base>..HEAD` are checked too:

- `forbidden-paths`: no added or modified path must never be tracked; with a
  configured evidence store, that includes every `logs/**` path, which belongs
  in the evidence repository;
- `sensitive-content`: no line that a commit adds to its parent, or a merge to
  every parent, matches a rule of `scan_sensitive_content.py`, so a value that a
  later commit of the range removes is still found and a merge of `main` does
  not report the lines it takes from `main`; an error names the commit, path,
  line, and rule, never the value;
- `authoring-rules`: no line the commits add breaks a rule of
  `check_authoring_rules.py`, such as a comment in a test file;
- `commit-messages`: every commit that changes a path outside `logs/**` follows
  the commit convention; a logs-only commit that does not is a warning.

On the command line, checks run in isolated, bounded worker processes. Start
and completion messages go to stderr immediately, the latter with the duration
of the check, after a line that names the runner, its CPUs and its memory; the
JSON report on stdout keeps selection order. With more than one job, non-unit
checks run concurrently with the unit tests. The default per-check limit is 900 seconds. Unit checks
get at least 1500 seconds for a partial selection or 5400 for a full selection,
increased for the selected modules and effective worker count. Native checks
get 3600 seconds per selected PowerShell script, or 800 per mod or JavaScript
suite, plus 100 seconds of overhead (at least 900 seconds). Workload discovery
has a separate bounded 900-second preparation phase with its own progress
message. The execution worker repeats discovery, so its computed workload
budget includes an additional 900 seconds for that work. --check-timeout
bypasses deadline discovery and overrides the per-check limit without that
allowance, not the total run duration nor the 3600 seconds after which each
PowerShell script is stopped. A timeout is an error, not a skipped check.

A `--base` that is empty or all zeros (a new branch) skips the range checks with
a warning; a `--base` that is not a known commit (a rewritten branch or a shallow
clone) fails them, so a caller resolves such a base, for instance to the merge base
with `origin/main`, before the call. With `--tests scoped`, the
`unit-tests` run only the units that cover the paths the range changes, one
per module of `scripts/tests` or of a known slow skill directory;
`scoped_test_units` says which, and a change to a shared test helper or to one
of `FULL_TEST_INPUTS`, such as the test dependencies, runs them all.
Without a `--base` that resolves,
every unit runs. The skills and lock checks need PyYAML, which
`requirements-dev.txt` lists, for Python 3.11 or later. Under GitHub
Actions, the JSON report is followed by an error annotation for each failed
check and a warning annotation for each check with warnings, so a passing
job still shows them.

Usage:
  python scripts/run_checks.py
  python scripts/run_checks.py --base origin/main
  python scripts/run_checks.py --check unit-tests --jobs auto
  python scripts/run_checks.py --base origin/main --tests scoped
  python scripts/run_checks.py --base origin/main --tests scoped --native-tests
  python scripts/run_checks.py --check commit-messages --check sensitive-content --base origin/main

Exit status: 0 when no check fails, 1 when one fails, 2 when a check cannot
run or raises an unexpected exception, even if another one fails.
"""

from __future__ import annotations

import argparse
import ast
import collections
import contextlib
import importlib.util
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import Iterable, Iterator

sys.dont_write_bytecode = True

import check_cache
import machine_lock
from check_authoring_rules import AuthoringError
from check_authoring_rules import check as check_authoring
from check_script_references import catalogue as script_catalogue
from check_script_references import copies as script_copies
from check_script_references import references as script_references
from check_governance_registry import RegistryError
from check_governance_registry import check as check_registries
from classify_changed_paths import (
    LOGS_PREFIX,
    ClassificationError,
    affects_setup_platforms,
    classify,
    commit_paths,
    is_release_relevant,
    requires_review,
)
from dev_run import DevRunError, load_index
from evidence_store import LOGS_ROOT_VARIABLE, configured_store
from instruction_rule_ledger import LedgerError
from instruction_rule_ledger import coverage as check_coverage
from instruction_rule_ledger import link_findings
from lint_knowledge_base import KnowledgeBaseError, lint
from local_checks import child_environment
from measure_instruction_budget import BudgetError, budget_findings
from measure_instruction_budget import label as combination_label
from measure_instruction_budget import measure as measure_budget
from permission_profiles import PermissionRegistryError, check_registry, registry_path
from scan_sensitive_content import ScanError, commit_added_lines, scan_lines
from validate_commit_message import CommitMessageError, message_findings, read_commits
from validate_development_records import RecordsError, TreeCheck
from script_helpers import git_output, run_bounded

SCRIPTS = Path(__file__).resolve().parent
ROOT_MANIFEST = Path(".agents/manifest.yaml")
VALIDATOR = Path(".agents/skills/skill-builder/scripts/quick_validate.py")
INSTRUCTION_BUDGET = Path(".agents/instruction-budget.json")
FRONTMATTER = re.compile(r"^---\r?\n(.*?)\r?\n---", re.S)
SKILL_TEST_GLOB = ".agents/skills/*/scripts/test_*.py"
SKILL_PREFIX = ".agents/skills/"
# Repository policy tests check a repository scope's instructions; each
# directory that holds them is one discover unit, after the skill directories.
REPOSITORY_TEST_GLOB = ".agents/repository/**/test_*.py"
REPOSITORY_PREFIX = ".agents/repository/"
MODS_ROOT = "claude-mods"
# A change under it, the marketplace or the skills plugin manifest, checks every mod.
MARKETPLACE_PREFIX = ".claude-plugin/"
MOD_CHECKER = Path(".agents/skills/mod-publisher/scripts/claude_mods.py")
NODE_TEST_GLOB = ".agents/skills/*/scripts/*.test.mjs"
# With --tests scoped, a change to a Python file of TEST_HELPER_PREFIX that is
# not a test module runs every unit. The modules of REPOSITORY_SWEEPING_TESTS
# read every tracked Markdown or evaluation file, or every registry, without
# naming it, so any changed file other than Python selects them; those of
# PYTHON_SWEEPING_TESTS read every script, so any changed Python file does;
# those of SKILL_SWEEPING_TESTS read every skill's files, so any changed path
# under SKILL_PREFIX does; those of JOB_LIMIT_TESTS depend on the number of mods
# and of node suites, so any changed path under MODS_ROOT or that matches
# NODE_TEST_GLOB does.
TEST_HELPER_PREFIX = "scripts/tests/"
# Inputs every test depends on without naming them, so a change to one runs every unit.
FULL_TEST_INPUTS = frozenset(
    {"requirements-dev.txt", ".github/workflows/test-agent-context.yml"}
)
REPOSITORY_SWEEPING_TESTS = ("test_instruction_scope.py", "test_test_specialty_architecture.py", "test_check_governance_registry.py")
PYTHON_SWEEPING_TESTS = ("test_git_log_signature.py",)
SKILL_SWEEPING_TESTS = ("test_skill_code_execution_guard.py",)
JOB_LIMIT_TESTS = ("test_check_agent_context_workflow.py",)
PYTHON_FILE_MENTION = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*\.py\b")
# Calls whose string arguments name path segments, as `Path("docs")` or `root.glob("docs/*.md")`.
PATH_CALLS = frozenset({
    "Path", "PurePath", "PurePosixPath", "PureWindowsPath", "joinpath", "join", "glob", "rglob", "iglob", "walk", "listdir", "scandir",
})
MAX_AUTO_JOBS = 8
# Started first in parallel mode, slowest first, so expensive modules do not
# begin last and run alone.
# An outdated list only lengthens the run, never changes which tests run.
SLOW_TEST_MODULES = (
    "test_git_state.py",
    "test_git_state_push_gates.py",
    "test_git_state_push_destination.py",
    "test_review_approval_main_reverts.py",
    "test_review_approval_main_losses.py",
    "test_validate_local_handoff.py",
    "test_validate_local_handoff_targets.py",
    "test_instruction_rule_ledger.py",
    "test_instruction_rule_ledger_replays.py",
    "test_repository_projection_publication.py",
    "test_repository_projection_replay.py",
    "test_evidence_store.py",
    "test_evidence_store_readers.py",
    "test_evidence_store_publication.py",
    "test_setup_repository.py",
    "test_setup_repository_signatures.py",
    "test_setup_repository_skills.py",
    "test_setup_repository_skills_collisions.py",
    "test_setup_session_sync.py",
    "test_setup_session_sync_outcomes.py",
    "test_setup_session_sync_reports.py",
    "test_setup_session_sync_command_line.py",
    "test_setup_core.py",
    "test_setup_core_install.py",
    "test_setup_core_user_content.py",
    "test_setup_clients.py",
    "test_setup_adapters.py",
    "test_setup_adapters_hooks.py",
    "test_setup_adapters_native.py",
    "test_upstream_projection_contribution.py",
    "test_upstream_projection_contribution_merges.py",
    "test_upstream_projection_contribution_rescues.py",
    "test_review_approval.py",
    "test_review_approval_brief.py",
    "test_review_approval_brief_patches.py",
    "test_upstream_projection_contribution_refusals.py",
    "test_local_checks.py",
    "test_agent_context_release.py",
    "test_docker_workspace_select.py",
    "test_docker_workspace_select_stacks.py",
)
# Expensive skill suites must not wait until every scripts/tests module has
# started: that leaves a long final directory running alone. Each of their
# modules is a unit with its own timeout.
SLOW_TEST_DIRECTORIES = (".agents/skills/cleanup/scripts",)
SLOWEST_UNITS_REPORTED = 10
# A discover subprocess is killed, with every process it started, after this
# long for each test module it finds; the slowest module takes a few minutes.
UNIT_TIMEOUT_SECONDS = 800
# One PowerShell script holds a whole setup suite: test_local_agent_setup.ps1
# has passed in 1787 s on a loaded machine.
POWERSHELL_TIMEOUT_SECONDS = 3600
CHECK_TIMEOUT_SECONDS = 900
SCOPED_UNIT_CHECK_TIMEOUT_SECONDS = 1500
FULL_UNIT_CHECK_TIMEOUT_SECONDS = 5400
CHECK_OVERHEAD_SECONDS = CHECK_TIMEOUT_SECONDS - UNIT_TIMEOUT_SECONDS
# Submitted first when the checks other than the unit tests run in parallel.
SLOW_CHECKS = ("instruction-coverage", "development-records", "instruction-budget")
ZERO_SHA = re.compile(r"0+")
RAN_PATTERN = re.compile(r"^Ran (\d+) tests? in", re.M)
OUTCOME_PATTERN = re.compile(r"^(?:OK|FAILED)(?: \((.*)\))?[ \t]*$", re.M)
CHECKS = (
    "unit-tests",
    "powershell-tests",
    "mod-tests",
    "node-tests",
    "ruff",
    "skills",
    "skill-sync-lock",
    "skill-catalog",
    "governance",
    "permissions",
    "development-records",
    "knowledge-base",
    "script-references",
    "instruction-budget",
    "instruction-coverage",
    "forbidden-paths",
    "sensitive-content",
    "authoring-rules",
    "commit-messages",
)
# The checks of the tests that need another tool than Python, which `--native-tests` adds.
NATIVE_CHECKS = ("powershell-tests", "mod-tests", "node-tests")
DEFAULT_CHECKS = tuple(name for name in CHECKS if name not in NATIVE_CHECKS)
RANGE_CHECKS = ("forbidden-paths", "sensitive-content", "authoring-rules", "commit-messages")


class CheckError(RuntimeError):
    """A check that cannot run."""


EXPECTED_ERRORS = (
    AuthoringError,
    CheckError,
    ClassificationError,
    CommitMessageError,
    DevRunError,
    ScanError,
    OSError,
    UnicodeDecodeError,
)


def log(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def machine_label() -> str:
    """The GitHub runner that runs the checks, else `local`, with its CPUs and, where the system reports it, its memory."""
    details = [f"{os.cpu_count() or 1} CPUs"]
    try:
        details.append(f"{os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') // 1024**2} MB of memory")
    except (AttributeError, OSError, ValueError):
        pass
    return f"{os.environ.get('RUNNER_NAME') or 'local'} ({', '.join(details)})"


def describe(error: Exception) -> str:
    """The message of an expected error; an unexpected one also has its traceback logged."""
    if isinstance(error, EXPECTED_ERRORS):
        return str(error)
    log(traceback.format_exc())
    return f"unexpected {type(error).__name__}: {error}"


def result(name: str, summary: str, errors: list | None = None, warnings: list | None = None, **extra: object) -> dict:
    errors = errors or []
    warnings = warnings or []
    status = "failed" if errors else "warning" if warnings else "passed"
    return {"name": name, "status": status, "summary": summary, "errors": errors, "warnings": warnings, **extra}


def _git(root: Path, *arguments: str) -> str:
    return git_output(root, *arguments, error=CheckError)


def resolve_base(root: Path, base: str) -> tuple[str | None, str | None]:
    """The base commit of the checked range, or None and why the range checks are skipped."""
    base = base.strip()
    if not base or ZERO_SHA.fullmatch(base):
        return None, "no base commit (a new branch or a run without a range)"
    completed = run_bounded(
        ["git", "-C", str(root), "rev-parse", "--verify", "--quiet", "--end-of-options", f"{base}^{{commit}}"],
    )
    if completed.returncode != 0:
        return None, f"the base {base!r} is not a known commit (a rewritten branch or a shallow clone)"
    return completed.stdout.strip(), None


def range_commits(root: Path, base: str) -> list[dict[str, object]]:
    """The commits of `<base>..HEAD`, oldest first, each with the paths it changes."""
    commits = read_commits(root, [], f"{base}..HEAD")
    for commit in commits:
        commit["paths"] = commit_paths(root, str(commit["sha"]))
    return commits


def changed_paths(root: Path, base: str, statuses: str, *pathspec: str) -> list[str]:
    """Paths whose net change from the merge base of `base` and HEAD matches `statuses`."""
    output = _git(root, "diff", "--name-only", "--no-renames", f"--diff-filter={statuses}", "-z", f"{base}...HEAD", "--", *pathspec)
    return sorted(filter(None, output.split("\0")))


def parse_unittest_output(output: str) -> dict[str, int]:
    """Test counts from the summary that `unittest` prints last."""
    counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    ran = RAN_PATTERN.findall(output)
    if ran:
        counts["tests"] = int(ran[-1])
    outcomes = OUTCOME_PATTERN.findall(output)
    if outcomes and outcomes[-1]:
        for part in outcomes[-1].split(", "):
            key, _, value = part.partition("=")
            if key in counts and value.isdigit():
                counts[key] = int(value)
    return counts


def test_directories(root: Path) -> list[Path]:
    skills = sorted({path.parent for path in root.glob(SKILL_TEST_GLOB)})
    repositories = sorted({path.parent for path in root.glob(REPOSITORY_TEST_GLOB)})
    return [root / "scripts" / "tests", *skills, *repositories]


def parse_jobs(value: str) -> int:
    """`auto` as the processor count capped at `MAX_AUTO_JOBS`, otherwise a positive integer."""
    if value == "auto":
        return max(1, min(MAX_AUTO_JOBS, os.cpu_count() or 1))
    if not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"expected auto or a positive integer, got {value!r}")
    return int(value)


def test_units(root: Path, jobs: int, split: bool = False) -> list[tuple[Path, str]]:
    """The (directory, pattern) discover runs in start order.

    One unit per directory when `jobs` is 1 and `split` is false, the
    long-standing behavior. Otherwise `scripts/tests`, which holds most of the
    tests, and the known expensive skill directories are split into one unit per
    module. Those directories and the slow modules start first; result
    aggregation still uses directory order.
    """
    directories = test_directories(root)
    scripts_tests, skills = directories[0], directories[1:]
    modules = sorted(path.name for path in scripts_tests.glob("test_*.py"))
    if (jobs == 1 and not split) or not modules:
        return [(directory, "test_*.py") for directory in directories]
    rank = {name: index for index, name in enumerate(SLOW_TEST_MODULES)}
    modules.sort(key=lambda name: rank.get(name, len(rank)))
    early = [directory for directory in skills if directory.relative_to(root).as_posix() in SLOW_TEST_DIRECTORIES]
    return [
        *((directory, path.name) for directory in early for path in sorted(directory.glob("test_*.py"))),
        *((scripts_tests, name) for name in modules),
        *((directory, "test_*.py") for directory in skills if directory not in early),
    ]


def range_changed_paths(root: Path, base: str) -> list[str]:
    """The paths whose content differs between `base` and HEAD, outside `logs/**`.

    Unlike `changed_paths`, this compares `base` itself, not its merge base with
    HEAD: a base that HEAD does not contain adds its own changes, which only
    selects more units.
    """
    output = _git(root, "diff", "--name-only", "--no-renames", "-z", base, "HEAD", "--")
    return sorted(path for path in output.split("\0") if path and is_release_relevant(path))


def python_sources(root: Path) -> dict[str, str]:
    """The text of every tracked or untracked, not ignored, Python file outside `logs/**`."""
    output = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.py", ":(exclude)logs/**")
    sources = {}
    for path in sorted(set(filter(None, output.split("\0")))):
        with contextlib.suppress(OSError):
            sources[path] = (root / path).read_text(encoding="utf-8", errors="replace")
    return sources


def module_name(path: str) -> str:
    """The name that imports a Python file: its stem, or its package's name for `__init__.py`."""
    parts = path.split("/")
    stem = parts[-1][:-3]
    return parts[-2] if stem == "__init__" and len(parts) > 1 else stem


def referenced_names(text: str) -> tuple[set[str], set[str]]:
    """The module names a Python source imports, and those it names as a `<name>.py` file."""
    mentioned = {mention[:-3] for mention in PYTHON_FILE_MENTION.findall(text)}
    imported: set[str] = set()
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return imported, mentioned
    # Import statements can nest in statement containers, never in an
    # expression. Skipping expressions avoids walking large fixture literals
    # while retaining functions, handlers, match cases and future containers.
    pending = [tree]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.update(alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            imported.update((node.module or "").split("."))
            imported.update(alias.name for alias in node.names)
        else:
            pending.extend(child for child in ast.iter_child_nodes(node) if not isinstance(child, ast.expr))
    imported.discard("")
    return imported, mentioned


def string_contexts(text: str) -> tuple[str, set[str]] | None:
    """The string literals of a Python source outside docstrings, joined, and the path segments it builds.

    The segments come from the string operands of `/` and the string
    arguments of `PATH_CALLS`, split on `/`. An unparsable source gives None.
    """
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    docstrings = set()
    literals: list[str] = []
    segments: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
        operands: list[ast.expr] = []
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            literals.append(node.value)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            operands = [node.left, node.right]
        elif isinstance(node, ast.Call):
            function = node.func
            called = function.attr if isinstance(function, ast.Attribute) else getattr(function, "id", None)
            if called in PATH_CALLS:
                operands = list(node.args)
        for operand in operands:
            if isinstance(operand, ast.Constant) and isinstance(operand.value, str):
                segments.update(operand.value.split("/"))
    return "\0".join(literals), segments


def scoped_test_units(root: Path, units: list[tuple[Path, str]], paths: list[str]) -> list[tuple[Path, str]]:
    """The units of `units` that cover `paths`, the repository-relative paths a range changes.

    A unit covers a path when:

    - the Python files its tests reach include the path, or for a deleted
      path, a module of its name. A test reaches the files it imports or
      names as `<name>.py`, and what they import in turn. A test module that
      a test names, as a split test module names the base it loads, reaches
      what it names the same way. A file that another script only names, as
      a subprocess to run or a path in a list, is reached without following
      its own imports;
    - it is `test_<stem>*.py` for `scripts/<stem>.py`, a `test_setup_*.py`
      module for a path under `setup/`, the test directory of the skill
      that holds the path, or a repository policy test directory for any
      path under `.agents/repository/`, since those tests read other scopes;
    - a file it reaches quotes the name of the skill that holds the path;
    - for a Python file, it is one of `PYTHON_SWEEPING_TESTS`;
    - for any path under `.agents/skills/`, it is one of `SKILL_SWEEPING_TESTS`;
    - for any path under `claude-mods/` and any `*.test.mjs` suite of a skill,
      it is one of `JOB_LIMIT_TESTS`;
    - for any other file than Python, a string literal of a file it reaches,
      outside docstrings, names the path's file name, or the file builds a
      path with its parent directory's name as a segment, through `/` or
      one of `PATH_CALLS`, as tests that read repository files do; or it is
      one of `REPOSITORY_SWEEPING_TESTS`. A file name that several files
      outside `logs/**` share, such as `README.md` or `SKILL.md`, counts
      only as `<parent>/<name>`, since scripts name it for every such file;
      at the root it stays bare. A file that does not parse is matched on
      its whole text, its parent directory's name quoted.

    A Python file of `scripts/tests` that is not a test module selects every
    unit, since the tests share it, and so does one of `FULL_TEST_INPUTS`. A
    change to a base that does not resolve runs every unit too, in
    `run_checks`.
    """
    paths = [path for path in paths if is_release_relevant(path)]
    if any(path in FULL_TEST_INPUTS for path in paths):
        return list(units)
    if any(path.startswith(TEST_HELPER_PREFIX) and path.endswith(".py") and "/" not in path[len(TEST_HELPER_PREFIX):]
           and not path.rsplit("/", 1)[-1].startswith("test_") for path in paths):
        return list(units)
    if not paths:
        return []
    sources = python_sources(root)
    by_name: dict[str, set[str]] = {}
    for source in sources:
        by_name.setdefault(module_name(source), set()).add(source)
    names = {source: referenced_names(text) for source, text in sources.items()}
    resolve = lambda found: {target for name in found for target in by_name.get(name, ())}  # noqa: E731
    listed = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ":(exclude)logs/**")
    name_counts = collections.Counter(path.rpartition("/")[2] for path in set(filter(None, listed.split("\0"))))
    contexts: dict[str, tuple[str, set[str]] | None] = {}

    def mentions(source: str, skill: str | None, parent: str | None, file_token: str | None) -> bool:
        text = sources[source]
        if skill and (f'"{skill}"' in text or f"'{skill}'" in text):
            return True
        # A literal or segment that matches also shows in the raw text, so
        # only the files that hold one are parsed.
        if file_token is None or (file_token not in text and not (parent and parent in text)):
            return False
        if source not in contexts:
            contexts[source] = string_contexts(text)
        context = contexts[source]
        if context is None:
            return file_token in text or bool(parent and (f'"{parent}"' in text or f"'{parent}'" in text))
        literals, segments = context
        return file_token in literals or bool(parent and parent in segments)

    mentioning = {}
    for path in paths:
        skill = path[len(SKILL_PREFIX):].split("/", 1)[0] if path.startswith(SKILL_PREFIX) and "/" in path[len(SKILL_PREFIX):] else None
        parent = file_token = None
        if not path.endswith(".py"):
            directory, _, file_name = path.rpartition("/")
            parent = directory.rpartition("/")[2] or None
            file_token = f"{parent}/{file_name}" if parent and name_counts[file_name] > 1 else file_name
        if skill or file_token:
            mentioning[path] = {source for source in sources if mentions(source, skill, parent, file_token)}
    selected = []
    for directory, pattern in units:
        relative = directory.relative_to(root).as_posix()
        roots = [f"{relative}/{test.name}" for test in sorted(directory.glob(pattern))]
        tests = {source for source in roots if source in sources}
        # The tests and the files they name; a test module among the named
        # files names its own in turn, while one only imported does not.
        loading = set(tests).union(*(resolve(names[source][1]) for source in tests))
        pending = set(loading)
        followed: set[str] = set()
        named: set[str] = set()
        while pending:
            source = pending.pop()
            followed.add(source)
            pending |= resolve(names[source][0]) - followed
            if source in loading and source.rpartition("/")[2].startswith("test_"):
                loaded = resolve(names[source][1])
                pending |= loaded - loading
                loading |= loaded
            else:
                named |= resolve(names[source][1])
        reached = followed | named
        reached_names = set().union(*(names[source][0] | names[source][1] for source in followed))
        for path in paths:
            if path.endswith(".py") and (path in reached or (path not in sources and module_name(path) in reached_names)):
                break
            if path in mentioning and mentioning[path] & reached:
                break
            if relative.startswith(SKILL_PREFIX):
                if path.startswith(relative.rsplit("/", 1)[0] + "/"):
                    break
            elif pattern != "test_*.py":
                stem = path[len("scripts/"):-3] if path.startswith("scripts/") and path.endswith(".py") and path.count("/") == 1 else None
                if (stem and pattern.startswith(f"test_{stem}")) or (path.startswith("setup/") and pattern.startswith("test_setup_")):
                    break
                if pattern in (PYTHON_SWEEPING_TESTS if path.endswith(".py") else REPOSITORY_SWEEPING_TESTS):
                    break
                if path.startswith(SKILL_PREFIX) and pattern in SKILL_SWEEPING_TESTS:
                    break
                if pattern in JOB_LIMIT_TESTS and (path.startswith(f"{MODS_ROOT}/") or PurePosixPath(path).match(NODE_TEST_GLOB)):
                    break
            elif relative.startswith(REPOSITORY_PREFIX) and path.startswith(REPOSITORY_PREFIX):
                break
        else:
            continue
        selected.append((directory, pattern))
    return selected


def unit_label(root: Path, directory: Path, pattern: str) -> str:
    relative = directory.relative_to(root).as_posix()
    return relative if pattern == "test_*.py" else f"{relative}/{pattern}"


def unit_timeout(directory: Path, pattern: str) -> int:
    return UNIT_TIMEOUT_SECONDS * max(1, len(list(directory.glob(pattern))))


UNIT_GIT_CONFIG = (
    "[commit]\n\tgpgsign = false\n[tag]\n\tgpgsign = false\n\tforceSignAnnotated = false\n[push]\n\tgpgSign = false\n"
)


@contextlib.contextmanager
def unsigned_git_environment() -> Iterator[dict]:
    """Yield `child_environment()` with `UNIT_GIT_CONFIG` as the global Git configuration.

    The PowerShell, mod and Node suites run under it so that the repositories
    their tests build never sign, whatever the user's global configuration says
    (#861). The file replaces the whole global configuration; the system one
    still applies.
    """
    with tempfile.TemporaryDirectory(prefix="agent-context-test-git-", ignore_cleanup_errors=True) as folder:
        git_config = Path(folder) / "gitconfig"
        git_config.write_text(UNIT_GIT_CONFIG, encoding="utf-8")
        yield {**child_environment(), "GIT_CONFIG_GLOBAL": str(git_config)}


def run_test_unit(root: Path, directory: Path, pattern: str, slots: Path | None = None, slot_count: int = 0) -> dict:
    """Run one discover subprocess, killed after `UNIT_TIMEOUT_SECONDS` per test module it finds.

    With `slots`, it first takes one of the `slot_count` machine-wide CPU slots
    there; its duration and timeout start once it has one. The subprocess gets
    its own temporary machine-state directory, so the gates and checks that its
    tests start never wait for the slots, push queue, or cache of real runs.
    Its global Git configuration is `UNIT_GIT_CONFIG`, written there, so the
    repositories its fixtures build never sign commits, tags or pushes, whatever
    the user's own global configuration says (#861). That file replaces the whole
    global configuration: no other global setting (identity, `core.autocrlf`,
    `safe.directory`) reaches the tests; the system configuration still applies.

    Its output goes to a temporary file, not to pipes: each captured pipe takes
    a reader thread, and `Thread.start()` waits forever when the new thread dies
    before it starts, as under memory exhaustion (CPython gh-140746).
    """
    timeout = unit_timeout(directory, pattern)
    budget = machine_lock.slot(slots, slot_count) if slots is not None else contextlib.nullcontext()
    with budget, tempfile.TemporaryDirectory(prefix="agent-context-unit-state-", ignore_cleanup_errors=True) as state, tempfile.TemporaryFile() as stream:
        started = time.perf_counter()
        git_config = Path(state) / "unit-gitconfig"
        git_config.write_text(UNIT_GIT_CONFIG, encoding="utf-8")
        environment = {**child_environment(), "PYTHONDONTWRITEBYTECODE": "1", machine_lock.STATE_VARIABLE: state,
                       "GIT_CONFIG_GLOBAL": str(git_config)}
        try:
            completed = run_bounded(
                [sys.executable, "-B", "-m", "unittest", "discover", "-s", str(directory), "-p", pattern],
                cwd=root, env=environment, timeout=timeout, binary=True, merge_output=True, stdout_file=stream,
            )
            exit_code = completed.returncode
            timed_out = False
        except subprocess.TimeoutExpired:
            exit_code = 1
            timed_out = True
        duration = time.perf_counter() - started
        stream.seek(0)
        output = stream.read().decode("utf-8", "replace").replace("\r\n", "\n")
    return {
        "directory": directory.relative_to(root).as_posix(),
        "label": unit_label(root, directory, pattern),
        "exitCode": exit_code,
        "timeoutSeconds": timeout if timed_out else None,
        "limitSeconds": timeout,
        "durationSeconds": duration,
        "output": output,
        **parse_unittest_output(output),
    }


def clean_tree(root: Path) -> str | None:
    """The tree of HEAD when the checkout is clean, so that its files are exactly that tree; otherwise None."""
    try:
        if _git(root, "status", "--porcelain", "--untracked-files=normal").strip():
            return None
        return _git(root, "rev-parse", "HEAD^{tree}").strip()
    except CheckError:
        return None


def machine_options(root: Path, cache: bool) -> dict[str, object]:
    """The machine-wide aids of `check_unit_tests` for a command-line run.

    The cache needs a clean checkout: only then are the files the units read
    exactly the tree that keys it.
    """
    state = machine_lock.state_root()
    options: dict[str, object] = {
        "slots": state / "cpu-slots",
        "slot_count": machine_lock.default_slots(MAX_AUTO_JOBS),
        "durations": state / check_cache.DURATIONS_FILE,
    }
    tree = clean_tree(root) if cache else None
    if tree is not None:
        unit_cache = check_cache.UnitCache(state / check_cache.CACHE_DIRECTORY, tree)
        unit_cache.prune()
        options["cache"] = unit_cache
    return options


def check_unit_tests(
    root: Path,
    jobs: int = 1,
    changed: list[str] | None = None,
    cache: check_cache.UnitCache | None = None,
    slots: Path | None = None,
    slot_count: int = 0,
    durations: Path | None = None,
) -> dict:
    """Run the unit tests, `jobs` discover subprocesses at a time, and report them per directory.

    With `changed`, the paths a range changes, only the units that cover them
    run, one per module of `scripts/tests` or of a known slow skill directory.
    Results are read back in unit order, not completion order, so the suites,
    the logged output of each failing unit, and the errors are deterministic.
    A unit that `cache` holds a pass
    of is reported from it, with its recorded counts and no duration; each
    unit that passes is added to it, unless the checkout no longer holds
    exactly the cache's tree once the units ran. With `slots`, each subprocess
    takes a machine-wide CPU slot first; with `durations`, each unit that ran
    records its duration there, and the check warns about units near their
    timeout.
    """
    started = time.perf_counter()
    units = test_units(root, jobs, split=changed is not None)
    available = len(units)
    if changed is not None:
        units = scoped_test_units(root, units, changed)
    reused: dict[int, dict] = {}
    for index, (directory, pattern) in enumerate(units):
        label = unit_label(root, directory, pattern)
        hit = cache.get(label) if cache is not None else None
        if hit is not None:
            reused[index] = {
                "directory": directory.relative_to(root).as_posix(),
                "label": label,
                "exitCode": 0,
                "timeoutSeconds": None,
                "limitSeconds": unit_timeout(directory, pattern),
                "durationSeconds": 0.0,
                "output": "",
                "tests": hit.get("tests", 0),
                "failures": 0,
                "errors": 0,
                "skipped": hit.get("skipped", 0),
                "cached": True,
            }
    pending = [unit for index, unit in enumerate(units) if index not in reused]
    with ThreadPoolExecutor(max_workers=jobs) as executor:
        ran = iter(list(executor.map(lambda unit: run_test_unit(root, *unit, slots=slots, slot_count=slot_count), pending)))
    runs = [reused[index] if index in reused else next(ran) for index in range(len(units))]
    fresh = [run for run in runs if not run.get("cached")]
    if cache is not None and clean_tree(root) == cache.tree:
        for run in fresh:
            if run["exitCode"] == 0 and run["timeoutSeconds"] is None:
                cache.put(run["label"], run)
    suites: dict[str, dict] = {}
    errors = []
    for run in runs:
        suite = suites.setdefault(
            run["directory"],
            {"directory": run["directory"], "exitCode": 0, "tests": 0, "failures": 0, "errors": 0, "skipped": 0, "durationSeconds": 0.0},
        )
        for key in ("tests", "failures", "errors", "skipped", "durationSeconds"):
            suite[key] += run[key]
        if run["timeoutSeconds"] is not None:
            suite["exitCode"] = suite["exitCode"] or run["exitCode"] or 1
            log(run["output"])
            errors.append(f"{run['label']}: timed out after {run['timeoutSeconds']} s and was killed with its processes")
        elif run["exitCode"] != 0:
            suite["exitCode"] = suite["exitCode"] or run["exitCode"]
            log(run["output"])
            errors.append(f"{run['label']}: exit {run['exitCode']}, {run['failures']} failures, {run['errors']} errors")
    ordered = [suites[key] for key in (directory.relative_to(root).as_posix() for directory in test_directories(root)) if key in suites]
    for suite in ordered:
        suite["durationSeconds"] = round(suite["durationSeconds"], 1)
    total = sum(suite["tests"] for suite in ordered)
    skipped = sum(suite["skipped"] for suite in ordered)
    wall = round(time.perf_counter() - started, 1)
    extra: dict[str, object] = {"jobs": jobs, "wallSeconds": wall, "suites": ordered}
    if jobs > 1:
        slowest = sorted(fresh, key=lambda run: run["durationSeconds"], reverse=True)[:SLOWEST_UNITS_REPORTED]
        extra["slowestUnits"] = [{"unit": run["label"], "durationSeconds": round(run["durationSeconds"], 1)} for run in slowest]
    summary = f"{total} tests in {len(ordered)} directories, {skipped} skipped, {wall} s with {jobs} job{'s' if jobs > 1 else ''}"
    if changed is not None:
        extra["scope"] = {"changedPaths": len(changed), "units": [run["label"] for run in runs], "availableUnits": available}
        summary = f"{summary}; {len(units)} of {available} units cover the {len(changed)} changed paths"
    if cache is not None:
        extra["cachedUnits"] = [run["label"] for run in runs if run.get("cached")]
        if extra["cachedUnits"]:
            summary = f"{summary}; {len(extra['cachedUnits'])} passed before on this tree and were reused"
    warnings = []
    if durations is not None:
        history = check_cache.record_durations(durations, fresh)
        warnings = check_cache.duration_warnings(history, {run["label"]: run["limitSeconds"] for run in runs})
    return result("unit-tests", summary, errors, warnings, **extra)


def uncovered(name: str, paths: list[str]) -> dict:
    summary = f"none of the {len(paths)} changed paths is covered"
    return {"name": name, "status": "skipped", "summary": summary, "errors": [], "warnings": []}


def powershell_test_scripts(root: Path, paths: list[str] | None) -> list[Path]:
    """Select scripts covering the changed paths, or every script for setup-platform inputs."""
    scripts = sorted((root / "scripts" / "tests").glob("*.ps1"))
    if paths is not None and not any(affects_setup_platforms(path) for path in paths):
        named = {script: script.read_text(encoding="utf-8", errors="replace").replace("\\", "/") for script in scripts}
        scripts = [script for script in scripts if any(path in named[script] for path in paths)]
    return scripts


def check_powershell_tests(root: Path, paths: list[str] | None = None) -> dict:
    """Run `scripts/tests/*.ps1`, or with `paths`, only those that cover them."""
    scripts = powershell_test_scripts(root, paths)
    if paths is not None and not scripts:
        return uncovered("powershell-tests", paths)
    shell = (shutil.which("powershell") or shutil.which("pwsh")) if os.name == "nt" else shutil.which("pwsh")
    if shell is None:
        raise CheckError("the PowerShell tests need pwsh, or Windows PowerShell on Windows")
    errors = []
    for script in scripts:
        arguments = [shell, "-NoProfile", "-NonInteractive"]
        if os.name == "nt":
            arguments += ["-ExecutionPolicy", "Bypass"]
        with unsigned_git_environment() as environment:
            completed = run_bounded(
                [*arguments, "-File", str(script)],
                cwd=root, env=environment, timeout=POWERSHELL_TIMEOUT_SECONDS,
            )
        if completed.returncode != 0:
            log(completed.stdout + completed.stderr)
            errors.append(f"{script.relative_to(root).as_posix()}: exit {completed.returncode}")
    return result("powershell-tests", f"{len(scripts)} scripts with {Path(shell).name}", errors)


def mod_test_names(root: Path, paths: list[str] | None) -> list[str]:
    """Select every mod for marketplace or checker changes, otherwise the changed mods."""
    mods = sorted(path.name for path in (root / MODS_ROOT).iterdir() if path.is_dir()) if (root / MODS_ROOT).is_dir() else []
    if paths is not None and not any(path.startswith(MARKETPLACE_PREFIX) or path == MOD_CHECKER.as_posix() for path in paths):
        changed = {path.split("/")[1] for path in paths if path.startswith(f"{MODS_ROOT}/") and path.count("/") >= 2}
        mods = [mod for mod in mods if mod in changed]
    return mods


def check_mod_tests(root: Path, paths: list[str] | None = None) -> dict:
    """Run `claude_mods.py check` on every mod, or with `paths`, on the mods they change."""
    mods = mod_test_names(root, paths)
    if paths is not None and not mods:
        return uncovered("mod-tests", paths)
    with unsigned_git_environment() as environment:
        completed = run_bounded(
            [sys.executable, "-B", str(root / MOD_CHECKER), "--repository-root", str(root), "check", *(f"--mod={mod}" for mod in mods)],
            cwd=root, env=environment, timeout=UNIT_TIMEOUT_SECONDS * max(1, len(mods)),
        )
    if completed.returncode not in (0, 1):
        raise CheckError(f"{MOD_CHECKER.as_posix()} exited {completed.returncode}: {(completed.stderr or completed.stdout).strip()}")
    try:
        report = json.loads(completed.stdout)
    except ValueError as error:
        raise CheckError(f"{MOD_CHECKER.as_posix()} printed no JSON report: {completed.stderr.strip()}") from error
    errors = [str(problem) for problem in report.get("problems", [])]
    if completed.returncode == 1 and not errors:
        errors.append(completed.stderr.strip() or "claude_mods.py check failed")
    if errors:
        log(completed.stdout + completed.stderr)
    return result("mod-tests", f"{len(mods)} mods: {', '.join(mods)}", errors)


def node_test_suites(root: Path, paths: list[str] | None) -> list[Path]:
    """Select the JavaScript suites of changed skills, or every suite without a range."""
    suites = sorted(root.glob(NODE_TEST_GLOB))
    if paths is not None:
        changed = {path[len(SKILL_PREFIX):].split("/", 1)[0] for path in paths if path.startswith(SKILL_PREFIX)}
        suites = [suite for suite in suites if suite.parent.parent.name in changed]
    return suites


def check_node_tests(root: Path, paths: list[str] | None = None) -> dict:
    """Run `node --test` on every skill's `scripts/*.test.mjs`, or with `paths`, on those of the skills they change."""
    suites = node_test_suites(root, paths)
    if paths is not None and not suites:
        return uncovered("node-tests", paths)
    node = shutil.which("node")
    if node is None:
        raise CheckError("the skill JavaScript tests need Node.js on the PATH")
    with unsigned_git_environment() as environment:
        completed = run_bounded(
            [node, "--test", *(suite.relative_to(root).as_posix() for suite in suites)],
            cwd=root, env=environment, timeout=UNIT_TIMEOUT_SECONDS * max(1, len(suites)),
        )
    errors = []
    if completed.returncode != 0:
        log(completed.stdout + completed.stderr)
        errors.append(f"node --test: exit {completed.returncode}")
    return result("node-tests", f"{len(suites)} suites", errors)


def load_validator(root: Path) -> ModuleType:
    path = root / VALIDATOR
    spec = importlib.util.spec_from_file_location("quick_validate", path)
    if spec is None or spec.loader is None or not path.is_file():
        raise CheckError(f"the skill validator is missing: {VALIDATOR.as_posix()}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except ImportError as error:
        raise CheckError(f"the skill validator needs PyYAML: {error}") from error
    return module


def validator_items(message: str) -> list[str]:
    return [line[2:].strip() for line in message.splitlines() if line.startswith("- ")]


def check_skills(root: Path) -> dict:
    try:
        from verify_skill_sync import VerificationError, parse_manifest
    except ImportError as error:
        raise CheckError(f"the skill manifest reader needs PyYAML: {error}") from error
    try:
        _, entries = parse_manifest(root / ROOT_MANIFEST)
    except VerificationError as error:
        raise CheckError(str(error)) from error
    validator = load_validator(root)
    errors, warnings = [], []
    accepts_repository = "repository" in inspect.signature(validator.validate_skill).parameters
    options = {"repository": root} if accepts_repository else {}
    for entry in entries:
        valid, message = validator.validate_skill(root / entry.path, **options)
        items = validator_items(message) or [message]
        if not valid:
            errors.append({"skill": entry.name, "errors": items})
        elif "Warnings:" in message:
            warnings.append({"skill": entry.name, "warnings": items})
    return result("skills", f"{len(entries)} manifest skills", errors, warnings)


def skill_catalog(root: Path) -> dict[str, int]:
    """The UTF-8 bytes of each manifest skill's name and description, which every agent loads, extensions included."""
    try:
        import yaml
        from verify_skill_sync import VerificationError, parse_manifest
    except ImportError as error:
        raise CheckError(f"the skill catalog check needs PyYAML: {error}") from error
    try:
        _, entries = parse_manifest(root / ROOT_MANIFEST)
    except VerificationError as error:
        raise CheckError(str(error)) from error
    catalog = {}
    for entry in entries:
        try:
            content = (root / entry.path / "SKILL.md").read_text(encoding="utf-8-sig")
            frontmatter = yaml.safe_load(FRONTMATTER.match(content).group(1))
        except (OSError, UnicodeError, AttributeError, yaml.YAMLError):
            continue
        if isinstance(frontmatter, dict):
            catalog[entry.name] = sum(len(str(frontmatter.get(key) or "").encode("utf-8")) for key in ("name", "description"))
    return catalog


def base_skill_catalog(root: Path, base: str) -> dict[str, int]:
    """The skill catalog of `.agents/` at the commit `base`, from its manifests and `SKILL.md` files only."""
    listing = _git(root, "ls-tree", "-r", "-z", "--name-only", base, "--", ".agents")
    paths = [path for path in listing.split("\0") if path.endswith((".yaml", ".yml", "/SKILL.md")) and "\n" not in path]
    # The object names go through stdin, so the command line stays short however many skills there are.
    blobs = run_bounded(
        ["git", "cat-file", "--batch"], cwd=root, input_data="".join(f"{base}:{path}\n" for path in paths).encode("utf-8"), binary=True,
    )
    if blobs.returncode != 0:
        raise CheckError(f"git cat-file {base} failed: {blobs.stderr.decode('utf-8', 'replace').strip()}")
    with tempfile.TemporaryDirectory() as directory:
        offset = 0
        for path in paths:
            end = blobs.stdout.index(b"\n", offset)
            header = blobs.stdout[offset:end].split()
            if len(header) != 3:
                raise CheckError(f"git cat-file cannot read {base}:{path}")
            start = end + 1
            offset = start + int(header[2]) + 1
            target = Path(directory, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blobs.stdout[start : offset - 1])
        return skill_catalog(Path(directory))


def check_skill_catalog(root: Path, base_sha: str | None) -> dict:
    """Size the skill catalog against the optional `skillCatalog` section of `.agents/instruction-budget.json`.

    The section is `{"maxBytes": <positive integer>, "enforcement": "warn" | "enforce"}`;
    without it, a catalog that grows from `base_sha` is a warning.
    """
    try:
        section = json.loads((root / INSTRUCTION_BUDGET).read_text(encoding="utf-8")).get("skillCatalog")
    except (OSError, UnicodeError, ValueError, AttributeError) as error:
        raise CheckError(f"cannot read {INSTRUCTION_BUDGET.as_posix()}: {error}") from error
    if section is not None and not (
        isinstance(section, dict)
        and isinstance(section.get("maxBytes"), int)
        and not isinstance(section["maxBytes"], bool)
        and section["maxBytes"] > 0
        and section.get("enforcement", "warn") in ("warn", "enforce")
    ):
        raise CheckError(f"{INSTRUCTION_BUDGET.as_posix()} skillCatalog must hold a positive maxBytes and an enforcement of warn or enforce")
    catalog = skill_catalog(root)
    total = sum(catalog.values())
    summary = f"{len(catalog)} skills, {total} bytes of names and descriptions"
    errors, warnings = [], []
    if section is not None:
        summary += f" of {section['maxBytes']}; enforcement {section.get('enforcement', 'warn')}"
        if total > section["maxBytes"]:
            (errors if section.get("enforcement") == "enforce" else warnings).append(
                f"the skill catalog takes {total} bytes, above skillCatalog.maxBytes {section['maxBytes']}"
            )
    elif base_sha is not None:
        previous = base_skill_catalog(root, base_sha)
        before = sum(previous.values())
        summary += f", {total - before:+d} from the base"
        if total > before:
            grown = sorted(name for name, size in catalog.items() if size > previous.get(name, 0))
            warnings.append(f"the skill catalog grows from {before} to {total} bytes: {', '.join(grown)}")
    return result("skill-catalog", summary, errors, warnings)


def check_ruff(root: Path, paths: list[str] | None = None) -> dict:
    """Run `ruff check` with the repository's `ruff.toml` when, with `paths`, a Python file changed."""
    if paths is not None and not any(path.endswith(".py") or path == "ruff.toml" for path in paths):
        return uncovered("ruff", paths)
    if importlib.util.find_spec("ruff") is not None:
        command = [sys.executable, "-m", "ruff"]
    elif shutil.which("ruff"):
        command = [shutil.which("ruff")]
    else:
        raise CheckError("the lint check needs ruff: python -m pip install -r requirements-dev.txt")
    completed = run_bounded([*command, "check", "--no-cache", "--output-format", "json", "."], cwd=root)
    try:
        findings = json.loads(completed.stdout)
    except ValueError:
        findings = None
    if completed.returncode not in (0, 1) or not isinstance(findings, list):
        raise CheckError(f"ruff exited {completed.returncode}: {(completed.stderr or completed.stdout).strip()}")
    errors = [
        f"{Path(os.path.relpath(item['filename'], root)).as_posix()}:{item['location']['row']}: {item.get('code') or 'syntax'} {item['message']}"
        for item in findings
    ]
    return result("ruff", f"{len(errors)} findings", errors)


def check_skill_sync_lock(root: Path) -> dict:
    if importlib.util.find_spec("yaml") is None:
        raise CheckError("the skill-sync lock check needs PyYAML")
    completed = run_bounded([sys.executable, "-B", str(SCRIPTS / "verify_skill_sync.py"), "--repository-root", str(root)], cwd=root)
    if completed.returncode not in (0, 1):
        raise CheckError(f"verify_skill_sync.py exited {completed.returncode}: {completed.stderr.strip()}")
    try:
        report = json.loads(completed.stdout)
    except ValueError:
        report = {}
    if completed.returncode == 1:
        detail = completed.stderr.strip() or completed.stdout.strip()
        return result("skill-sync-lock", "the lock does not match the manifest skills", [detail])
    return result("skill-sync-lock", f"{report.get('status', 'verified')}, {report.get('skillCount', '?')} skills")


def check_governance(root: Path) -> dict:
    try:
        report = check_registries(root)
    except RegistryError as error:
        raise CheckError(str(error)) from error
    counts = report["counts"]
    summary = (
        f"{len(report['manifests'])} manifests, {counts['skills']} skills, {counts['routes']} routes, "
        f"{counts['repositoryScopes']} repository scopes"
    )
    return result("governance", summary, report["errors"])


def check_permissions(root: Path) -> dict:
    path = registry_path(root)
    try:
        registry = check_registry(path)
    except PermissionRegistryError as error:
        return result("permissions", "invalid permission registry", [str(error)])
    return result("permissions", f"{len(registry['profiles'])} profiles, {len(registry.get('assignments', []))} assignments")


def check_development_records(root: Path) -> dict:
    logs_root = os.environ.get(LOGS_ROOT_VARIABLE)
    if logs_root is None and configured_store(root) is not None:
        summary = f"the records live in the evidence repository; set {LOGS_ROOT_VARIABLE} to a synchronized snapshot root to check them"
        return {"name": "development-records", "status": "skipped", "summary": summary, "errors": [], "warnings": []}
    try:
        check = TreeCheck(Path(logs_root) if logs_root else root, load_index(root))
        check.run()
    except (RecordsError, DevRunError, ValueError) as error:
        raise CheckError(str(error)) from error
    counts = check.counts
    summary = (
        f"{counts['repositories']} repositories, {counts['targets']} targets, {counts['plans']} plans, "
        f"{counts['runs']} runs; {len(check.warnings)} legacy-shape warnings"
    )
    return result("development-records", summary, check.errors, legacyWarningCount=len(check.warnings))


def knowledge_base_item(item: dict) -> str:
    location = f"{item['path']}:{item['line']}" if "line" in item else item["path"]
    return f"{location} {item['rule']}: {item['message']}"


def check_knowledge_base(root: Path) -> dict:
    try:
        report = lint(root)
    except KnowledgeBaseError as error:
        raise CheckError(str(error)) from error
    errors = [knowledge_base_item(item) for item in report["errors"]]
    warnings = [knowledge_base_item(item) for item in report["warnings"]]
    return result("knowledge-base", f"{report['entries']} entries", errors, warnings)


def check_script_references(root: Path) -> dict:
    found, listed, copied = script_references(root), script_catalogue(root), script_copies(root)
    summary = f"{found['fileCount']} files read, {listed['rowCount']} catalogue rows, {copied['copyCount']} skill script copies"
    return result("script-references", summary, found["errors"] + listed["errors"] + copied["errors"])


def check_instruction_budget(root: Path) -> dict:
    try:
        report = measure_budget(root)
    except BudgetError as error:
        raise CheckError(str(error)) from error
    budget = report["budget"]
    summary = (
        f"{report['combinationCount']} combinations, {report['overBudgetCount']} above {budget['maxBundleBytes']} bytes, "
        f"largest {report['bundleBytes']['max']} bytes; enforcement {budget['enforcement']}"
    )
    if budget["enforcement"] == "enforce":
        over = [item for item in report["combinations"] if item["overBudget"]]
        return result("instruction-budget", summary, [f"{combination_label(item)}: {item['bundleBytes']} bytes" for item in over])
    return result("instruction-budget", summary, warnings=budget_findings(report))


def check_instruction_coverage(root: Path) -> dict:
    try:
        report = check_coverage(root, cache=True, log=lambda text: log(f"instruction-coverage: {text}"))
        links = link_findings(root)
    except LedgerError as error:
        raise CheckError(str(error)) from error
    summary = (
        f"{report['unitCount']} baseline units in {report['combinationCount']} combinations, "
        f"{report['dispositionCount']} dispositions; {links['linkCount']} relative links in {links['fileCount']} files"
    )
    return result("instruction-coverage", summary, report["errors"] + links["errors"], report["warnings"])


def check_forbidden_paths(root: Path, base: str) -> dict:
    paths = changed_paths(root, base, "ACMRT")
    classification = classify(paths)
    forbidden = classification["forbiddenTrackedPaths"]
    summary = (
        f"{classification['pathCount']} added or modified paths; review required: "
        f"{classification['requiresReview']}; release relevant: {classification['releaseRelevant']}"
    )
    errors = [f"{path} must never be tracked" for path in forbidden]
    if configured_store(root) is not None:
        relocated = sorted(path for path in set(paths) if path.startswith(LOGS_PREFIX) and path not in forbidden)
        errors += [f"{path} belongs in the evidence repository; publish it with evidence_store.py" for path in relocated]
    return result("forbidden-paths", summary, errors)


def check_sensitive_content(root: Path, commits: list[dict[str, object]]) -> dict:
    """Scan the lines each commit adds: to its parent, to the empty tree for a root commit, to every parent for a merge."""
    errors, line_count, paths = [], 0, set()
    for commit in commits:
        sha = str(commit["sha"])
        added = commit_added_lines(root, list(commit["parents"]), sha)
        line_count += sum(len(lines) for lines in added.values())
        paths.update(added)
        errors += [
            f"{sha[:12]} {finding['path']}:{finding['line']} {finding['rule']}"
            for path, lines in sorted(added.items())
            for finding in scan_lines(path, lines)
        ]
    summary = f"{line_count} added lines in {len(paths)} paths of {len(commits)} commits"
    return result("sensitive-content", summary, errors)


def check_authoring_rules(root: Path, base: str) -> dict:
    report = check_authoring(root, base, "HEAD")
    errors = [
        f"{item['path']}:{item['line']} {item['rule']}" + (f" ({item['detail']})" if item.get("detail") else "")
        for item in report["findings"]
    ]
    return result("authoring-rules", f"{report['checkedFiles']} changed source files", errors)


def check_commit_messages(commits: list[dict[str, object]]) -> dict:
    errors, warnings = message_findings(commits, requires_review)
    return result("commit-messages", f"{len(commits)} commits", errors, warnings)


def run_named_check(
    root: Path,
    name: str,
    base_sha: str | None,
    commits: list[dict[str, object]],
    jobs: int = 1,
    scoped: bool = False,
    machine: dict[str, object] | None = None,
) -> dict:
    """Run one check; an exception becomes its `error` status. A worker process runs it by name.

    `machine` holds the `machine_options` of the unit tests, None without them.
    The native tests and ruff run only for the paths the range changes once
    `base_sha` resolves, and for the whole tree without it.
    """
    changed = lambda: range_changed_paths(root, base_sha) if base_sha else None  # noqa: E731
    runners = {
        "unit-tests": lambda: check_unit_tests(
            root, jobs, range_changed_paths(root, base_sha) if scoped and base_sha else None, **(machine or {})
        ),
        "powershell-tests": lambda: check_powershell_tests(root, changed()),
        "mod-tests": lambda: check_mod_tests(root, changed()),
        "node-tests": lambda: check_node_tests(root, changed()),
        "ruff": lambda: check_ruff(root, changed()),
        "skills": lambda: check_skills(root),
        "skill-sync-lock": lambda: check_skill_sync_lock(root),
        "skill-catalog": lambda: check_skill_catalog(root, base_sha),
        "governance": lambda: check_governance(root),
        "permissions": lambda: check_permissions(root),
        "development-records": lambda: check_development_records(root),
        "knowledge-base": lambda: check_knowledge_base(root),
        "script-references": lambda: check_script_references(root),
        "instruction-budget": lambda: check_instruction_budget(root),
        "instruction-coverage": lambda: check_instruction_coverage(root),
        "forbidden-paths": lambda: check_forbidden_paths(root, base_sha),
        "sensitive-content": lambda: check_sensitive_content(root, commits),
        "authoring-rules": lambda: check_authoring_rules(root, base_sha),
        "commit-messages": lambda: check_commit_messages(commits),
    }
    try:
        return runners[name]()
    except Exception as error:
        return {"name": name, "status": "error", "summary": describe(error)}


def check_worker() -> int:
    """Execute one check from the parent's file-backed JSON request."""
    request = json.load(sys.stdin)
    root = Path(request["root"])
    name = request["name"]
    if request.get("deadline"):
        check = check_deadline(root, name, request["scoped"], request["base"], None, request["jobs"])
    else:
        machine = machine_options(root, request["cache"]) if name == "unit-tests" else None
        check = run_named_check(root, name, request["base"], request["commits"], request["jobs"], request["scoped"], machine)
    Path(request["report"]).write_text(json.dumps(check), encoding="utf-8")
    return 0


def check_deadline(
    root: Path, name: str, scoped: bool, base_sha: str | None, override: int | None, jobs: int = 1,
) -> int:
    """Compute a finite workload budget without assuming a resolved base selects fewer tests."""
    if override is not None:
        return override
    if name == "unit-tests":
        changed = range_changed_paths(root, base_sha) if scoped and base_sha else None
        available = test_units(root, jobs, split=changed is not None)
        units = scoped_test_units(root, available, changed) if changed is not None else available
        floor = FULL_UNIT_CHECK_TIMEOUT_SECONDS if len(units) == len(available) else SCOPED_UNIT_CHECK_TIMEOUT_SECONDS
        limits = [unit_timeout(directory, pattern) for directory, pattern in units]
        slots = machine_lock.default_slots(MAX_AUTO_JOBS)
        workers = min(jobs, slots) if slots else jobs
        # Upper bound for list scheduling on the available workers, including
        # the longest final unit. External slot contention can still time out.
        work = sum(limits) + (workers - 1) * max(limits, default=0)
        return max(floor, (work + workers - 1) // workers + CHECK_OVERHEAD_SECONDS)
    selectors = {
        "powershell-tests": powershell_test_scripts,
        "mod-tests": mod_test_names,
        "node-tests": node_test_suites,
    }
    if name in selectors:
        paths = range_changed_paths(root, base_sha) if base_sha else None
        count = len(selectors[name](root, paths))
        limit = POWERSHELL_TIMEOUT_SECONDS if name == "powershell-tests" else UNIT_TIMEOUT_SECONDS
        return max(CHECK_TIMEOUT_SECONDS, limit * count + CHECK_OVERHEAD_SECONDS)
    return CHECK_TIMEOUT_SECONDS


def longest_check_seconds(root: Path, names: Iterable[str]) -> int:
    """How long the longest check of `names` may run: its deadline, its preparation and its repeated selection.

    The unit tests count for the minimum deadline of a full selection. Their
    computed one adds the worst case of every module and reaches hours, too
    long for a limit that must stop a run that hangs.
    """
    deadlines = (
        FULL_UNIT_CHECK_TIMEOUT_SECONDS if name == "unit-tests" else check_deadline(root, name, False, None, None) for name in names
    )
    return max(deadlines) + 2 * CHECK_TIMEOUT_SECONDS


def run_bounded_check(
    root: Path, name: str, base_sha: str | None, commits: list[dict[str, object]], jobs: int,
    scoped: bool, cache: bool, timeout_override: int | None,
) -> dict:
    """Log at execution time, not when the report reaches this check in selection order.

    The shared runner owns the process tree, including nested bounded test
    subprocesses, so a deadline also stops their work rather than just a wait.
    """
    started = time.perf_counter()
    try:
        with tempfile.TemporaryDirectory(prefix="ac-check-") as directory, tempfile.TemporaryFile() as diagnostics:
            report = Path(directory) / "report.json"
            request = {
                "root": str(root), "name": name, "base": base_sha, "commits": commits,
                "jobs": jobs, "scoped": scoped, "cache": cache, "report": str(report),
            }
            timeout = timeout_override if timeout_override is not None else CHECK_TIMEOUT_SECONDS
            phase = "execution"
            try:
                if timeout_override is None and name in ("unit-tests", *NATIVE_CHECKS):
                    # Scope discovery can be expensive on a cold checkout. Bound
                    # it separately and reserve the same allowance for repeated
                    # selection in the execution worker.
                    phase = "deadline preparation"
                    log(f"[running] {name}: preparing deadline (timeout {timeout} s)")
                    completed = run_bounded(
                        [sys.executable, "-B", str(SCRIPTS / "run_checks.py"), "--check-worker"],
                        timeout=timeout, input_data=json.dumps({**request, "deadline": True}), cwd=root,
                        binary=True, stdout_file=diagnostics, merge_output=True,
                    )
                    if completed.returncode:
                        raise CheckError(f"deadline worker exited {completed.returncode}")
                    prepared = json.loads(report.read_text(encoding="utf-8"))
                    if type(prepared) is not int or prepared <= 0:
                        raise CheckError("invalid check deadline")
                    report.unlink()
                    timeout = prepared + CHECK_TIMEOUT_SECONDS
                    phase = "execution"
                log(f"[running] {name}: timeout {timeout} s")
                completed = run_bounded(
                    [sys.executable, "-B", str(SCRIPTS / "run_checks.py"), "--check-worker"],
                    timeout=timeout, input_data=json.dumps(request), cwd=root,
                    binary=True, stdout_file=diagnostics, merge_output=True,
                )
                if completed.returncode:
                    raise CheckError(f"worker exited {completed.returncode}")
                check = json.loads(report.read_text(encoding="utf-8"))
                if not isinstance(check, dict) or check.get("name") != name or not {"status", "summary"} <= check.keys():
                    raise CheckError("invalid check worker result")
            except subprocess.TimeoutExpired:
                prefix = "" if phase == "execution" else f"{phase} "
                check = {"name": name, "status": "error", "summary": f"{prefix}timed out after {timeout} s and was killed with its processes"}
            finally:
                size = diagnostics.seek(0, os.SEEK_END)
                limit = 64 * 1024
                diagnostics.seek(max(0, size - limit))
                if size > limit:
                    log(f"{name}: showing the last {limit} bytes of worker diagnostics")
                output = diagnostics.read().decode("utf-8", "replace").rstrip()
                if output:
                    log(output)
    except Exception as error:
        check = {"name": name, "status": "error", "summary": describe(error)}
    log(f"[{check['status']}] {name}: {check['summary']} ({time.perf_counter() - started:.1f} s)")
    return check


def run_cli_checks(
    root: Path, selected: list[str], skipped: dict[str, dict], base_sha: str | None,
    commits: list[dict[str, object]], jobs: int, scoped: bool, cache: bool, timeout_override: int | None,
) -> list[dict]:
    """Keep the unit-test concurrency budget separate and collect results in selection order."""
    pending = [name for name in selected if name not in skipped and name != "unit-tests"]
    pending.sort(key=lambda name: SLOW_CHECKS.index(name) if name in SLOW_CHECKS else len(SLOW_CHECKS))
    results = dict(skipped)
    for check in skipped.values():
        log(f"[{check['status']}] {check['name']}: {check['summary']}")
    if jobs == 1:
        for name in selected:
            if name not in results:
                results[name] = run_bounded_check(root, name, base_sha, commits, jobs, scoped, cache, timeout_override)
    else:
        with ThreadPoolExecutor(max_workers=jobs) as executor:
            futures = {
                name: executor.submit(run_bounded_check, root, name, base_sha, commits, 1, scoped, cache, timeout_override)
                for name in pending
            }
            if "unit-tests" in selected:
                results["unit-tests"] = run_bounded_check(root, "unit-tests", base_sha, commits, jobs, scoped, cache, timeout_override)
            results.update({name: future.result() for name, future in futures.items()})
    return [results[name] for name in selected]


def run_checks(
    root: Path, selected: list[str], base: str | None, tests: str, jobs: int = 1, machine_state: bool = False,
    cache: bool = True, timeout_override: int | None = None,
) -> dict:
    """Run the selected checks and report them in selection order.

    With `machine_state`, as from the command line, each check has a process
    deadline and logs progress as it runs; unit tests also use the CPU slots,
    duration history and optional cache. In-process callers retain the
    existing execution and logging order.
    """
    if machine_state:
        log(f"[running] preparing check range on {machine_label()}")
    head = _git(root, "rev-parse", "--verify", "HEAD").strip()
    base_sha, skip_reason = resolve_base(root, base) if base is not None else (None, None)
    commits = range_commits(root, base_sha) if base_sha else []
    unknown_base = bool(base and base.strip() and not ZERO_SHA.fullmatch(base.strip()))
    skipped: dict[str, dict] = {}
    for name in selected:
        if name in RANGE_CHECKS and base_sha is None:
            if skip_reason is None:
                skipped[name] = {"name": name, "status": "skipped", "summary": "no --base given"}
            elif unknown_base:
                skipped[name] = result(name, f"failed: {skip_reason}", errors=[skip_reason])
            else:
                skipped[name] = result(name, f"skipped: {skip_reason}", warnings=[skip_reason])
    if machine_state:
        checks = run_cli_checks(root, selected, skipped, base_sha, commits, jobs, tests == "scoped", cache, timeout_override)
    else:
        pooled = [name for name in selected if name not in skipped and name != "unit-tests"] if jobs > 1 else []
        if len(pooled) < 2:
            pooled = []
        pooled.sort(key=lambda name: SLOW_CHECKS.index(name) if name in SLOW_CHECKS else len(SLOW_CHECKS))
        checks = []
        with contextlib.ExitStack() as stack:
            futures = {}
            if pooled:
                executor = stack.enter_context(ProcessPoolExecutor(max_workers=min(jobs, len(pooled))))
                futures = {name: executor.submit(run_named_check, root, name, base_sha, commits) for name in pooled}
            for name in selected:
                if name in skipped:
                    check = skipped[name]
                elif name in futures:
                    try:
                        check = futures[name].result()
                    except Exception as error:
                        check = {"name": name, "status": "error", "summary": describe(error)}
                else:
                    check = run_named_check(root, name, base_sha, commits, jobs, tests == "scoped")
                log(f"[{check['status']}] {name}: {check['summary']}")
                checks.append(check)
    statuses = {check["status"] for check in checks}
    return {
        "valid": not statuses & {"failed", "error"},
        "head": head,
        "base": base_sha,
        "commitCount": len(commits),
        "failed": [check["name"] for check in checks if check["status"] in ("failed", "error")],
        "warningCount": sum(len(check.get("warnings", [])) for check in checks),
        "checks": checks,
    }


def escape_annotation(text: str, property_value: bool = False) -> str:
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return text.replace(":", "%3A").replace(",", "%2C") if property_value else text


def annotate(checks: list[dict]) -> None:
    """Print a GitHub Actions annotation for each failed check and each check with warnings."""
    for check in checks:
        annotations = []
        if check["status"] in ("failed", "error"):
            annotations.append(("error", check.get("errors", [])))
        if check.get("warnings"):
            annotations.append(("warning", check["warnings"]))
        title = escape_annotation(f"{check['name']}: {check['status']}", property_value=True)
        for level, items in annotations:
            lines = [check["summary"], *(item if isinstance(item, str) else json.dumps(item) for item in items)]
            message = escape_annotation("\n".join(lines))
            print(f"::{level} title={title}::{message}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository-root", default=".", help="Agent Context checkout")
    parser.add_argument("--base", help="Commit before the commits to check; the range is <base>..HEAD")
    parser.add_argument(
        "--tests",
        choices=("always", "scoped"),
        default="always",
        help="scoped runs only the unit tests that cover the range's changes",
    )
    parser.add_argument("--check", action="append", choices=CHECKS, help="Run only this check; repeatable")
    parser.add_argument("--powershell", action="store_true", help="Add the PowerShell tests to the default checks")
    parser.add_argument(
        "--native-tests",
        action="store_true",
        help="Add the PowerShell, mod, and skill JavaScript tests to the default checks; with --base, each runs for the paths it covers",
    )
    parser.add_argument("--skip", action="append", choices=CHECKS, default=[], help="Leave out this check; repeatable")
    parser.add_argument("--no-cache", action="store_true", help="Run every selected unit even when it passed before on the same tree")
    parser.add_argument("--check-timeout", type=int, help="Override the positive per-check timeout in seconds")
    parser.add_argument(
        "--jobs",
        type=parse_jobs,
        default="auto",
        help=(
            "unittest subprocesses run at once by unit-tests, and worker processes of the other checks: "
            f"a positive integer, or auto, the default, for the CPU count up to {MAX_AUTO_JOBS}"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.check_timeout is not None and args.check_timeout <= 0:
        parser.error("--check-timeout must be positive")
    selected = list(dict.fromkeys(args.check)) if args.check else list(DEFAULT_CHECKS)
    added = NATIVE_CHECKS if args.native_tests else ("powershell-tests",) if args.powershell else ()
    for position, name in enumerate((name for name in added if name not in selected), start=1):
        selected.insert(position, name)
    selected = [name for name in selected if name not in args.skip]
    try:
        report = run_checks(
            Path(args.repository_root).resolve(), selected, args.base, args.tests, args.jobs, machine_state=True,
            cache=not args.no_cache, timeout_override=args.check_timeout,
        )
    except Exception as error:
        log(describe(error))
        return 2
    print(json.dumps(report, indent=2))
    if os.environ.get("GITHUB_ACTIONS") == "true":
        annotate(report["checks"])
    if any(check["status"] == "error" for check in report["checks"]):
        return 2
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(check_worker() if sys.argv[1:] == ["--check-worker"] else main())
