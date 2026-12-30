#!/usr/bin/env python3
"""Record independent review approvals and enforce them before pushes.

A push is allowed only when every commit it would add to the remote either
changes nothing outside ``logs/**`` or is approved. Records live in the clone's
Git common directory (``agent-context-approvals/<sha>.json``), are never
versioned, and are written only from a reviewer verdict whose first line is
``VERDICT: APPROVE``. ``approve --range BASE..HEAD`` records one verdict for
every commit of a reviewed range that needs a review.

Each reviewer approval also writes content keys (``agent-context-approvals/keys/``): the
pair of trees the change goes from and to, and the stable verbatim patch-id of
that change; a range approval adds the keys of the whole range. A commit with
no record of its own is approved when one of its keys points at a valid
approval (kind ``content-reuse``), so an amend, rebase or squash that leaves
the reviewed change unchanged needs no new review. The verbatim patch-id keeps
whitespace and three lines of context, so any edit of the change or next to it
needs a review. Range keys are written only when the range's base is an
ancestor of its head: from a base the head forked from, ``base..head`` also
undoes the base's later work, which no reviewed commit touched, and a range key
from such a base written earlier is ignored (``range_key_valid``). A merge also
writes a key over the trees of its merge bases, of every parent and its own
(``merge_key``); a merge that writes anything itself is reused only by that key, since its first-parent
change does not show what it drops from another parent.

The changed paths set a review tier (``review_tier``): ``none`` for
``logs/**`` only; ``light`` when every path is documentation, a presentation,
an image or a generated index, which a checklist review or a cheaper model may
approve (``approve --review light``); ``full`` for anything else, such as
scripts, hooks, setup, workflows, routing and permission files. A light
approval never covers a full-tier commit; a record without a ``review`` field
counts as full. A merge is judged by its first-parent diff, except that a
merge which drops another parent's change outside ``logs/**`` (``merge_drops``:
a path it writes itself or that Git's automatic merge leaves in conflict, as
``git merge -s ours`` or a conflict resolved with ``--ours`` does, that its
first-parent diff does not list; a merge with such a path also drops what the
second parent changed since the merge base and the merge left out) or that Git
cannot remerge needs the full review. The gate prints each commit's tier and how it was approved, and a
refusal names the exact review that is missing and what the commit would take
away from the remote (``losses``). The brief lists the paths a merge may drop,
the other paths it resolves itself, and what each other commit takes away.
Those loss lines are information for the reviewer: they never change a tier.

The pre-push entry point also refuses non-fast-forward or unverifiable branch
updates and replacements of existing non-branch refs. Ref deletions are not
replacements and add no commits to review; native and server-side restrictions
still apply. The gate also checks live branch lease ownership for GitHub pushes
and the trusted SSH signature of changed Agent Context main heads (including
refusing deletion of such a head), and, for a main update that adds code, a
passing Linux ``test-agent-context.yml`` run (``check_main_linux_tests``).
Before the main-only checks and review evaluation, a push to Agent Context is refused when a commit it
adds fails the ``commit-messages`` check of ``run_checks.py``
(``check_commit_messages``).
The repository checks, the skill-sync lock, and the sensitive-content scan run
in GitHub Actions (``check-agent-context.yml``)
on every push to main and pull request. ``sensitive_findings`` serves the push
preflight of ``git_state.py`` and ``brief``.

``brief`` fills ``templates/development/independent-review-brief.md`` for the
commits of a range that need a review. It first checks the instruction bundle
the reviewer will read: the fingerprint its header states, that it holds every
resolved file, each section's SHA-256 and size, and the fingerprint recomputed
from its sections. The brief names the bundle files whose checkout copy
differs, separating those the range changes from those that changed since the
bundle was written. A range in another repository than the Agent Context
checkout that holds this script changes no bundle file: the bundle, and the
``--plan`` path, are then checked against that Agent Context checkout. A plan
of the evidence repository is resolved under ``--logs-root``, else
``AGENT_CONTEXT_LOGS``: a synchronized evidence snapshot root or a clone of
that repository; the brief then names its absolute path. The author pre-review
gate makes the author's validation mandatory: ``--validation-file`` names a
file that holds the check results, or ``--no-validation`` gives the reason
none ran. For a range of Agent Context, the brief also scans the lines each
commit of the range adds, as the push preflight does, and refuses with the
commit, path, line, and rule of each match, so a flagged value is replaced
before any review rather than after its approval.

A merge that only brings a session's approved change up to date with the
remote needs no new review when it is provably trivial (``trivial_merge``):
its first parent is approved or needs no approval, its second parent is
already on the remote, the two have one merge base, ``git merge-tree`` merges
them without conflict into exactly the merge's tree, and the stable patch-id
of the first parent's change from the merge base equals that of the merge's
change from the second parent. The patch-id covers diff context, so an edit
next to the session's own lines also needs a review. The gate then records an
approval of kind ``trivial-merge`` with that evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import stat
import string
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True

APPROVAL_DIRECTORY = "agent-context-approvals"
VERDICT_LINE = "VERDICT: APPROVE"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
SCANNER = "scan_sensitive_content.py"
MAX_SENSITIVE_SHOWN = 20
# A copy of `repository_identity.LOGS_ROOT_VARIABLE`: `git_state.py` loads this gate by path from another
# checkout, where a plain import could find an older module. `test_script_helpers.py` keeps them equal.
LOGS_ROOT_VARIABLE = "AGENT_CONTEXT_LOGS"
TRIVIAL_MERGE = "trivial-merge"
CONTENT_REUSE = "content-reuse"
KEYS_DIRECTORY = "keys"
REPLACE_ATTEMPTS = 5
REVIEW_NONE, REVIEW_LIGHT, REVIEW_FULL = "none", "light", "full"
# Light review is an allowlist: documentation, presentations, images and generated
# indexes. Every other path, and any of these under an enforcement surface, naming
# permissions or the push rule, or granting standing rights (runtime profiles that
# authorize merges or pushes, repository contexts, scheduled tasks), needs the full review.
LIGHT_REVIEW_SUFFIXES = (".md", ".pptx", ".svg", ".png")
LIGHT_REVIEW_PATHS = frozenset({"common-problems/README.md", "code-quality/README.md"})
FULL_REVIEW_PREFIXES = ("scripts/", "setup/", ".github/", "claude-mods/", ".agents/scheduled-tasks/", ".agents/repository/", "docs/runtime-profiles/")
FULL_REVIEW_PATHS = frozenset(
    {
        "docs/permission-profiles.md",
        "docs/permission-enforcement.md",
        "docs/runtime-profiles.md",
        "docs/claude-local-session-budget-examples.md",
        "docs/development-workflows.md",
        "docs/development-mutation-protocol.md",
        "docs/mutation-lifecycle.md",
        "docs/mutation-finalization.md",
        "docs/route-rules.md",
        "docs/workspace-consumption-contract.md",
        "docs/source-priority.md",
        "docs/delegation-context.md",
        "docs/test-planning-gate.md",
        "docs/implementation-testing-gate.md",
        "docs/evidence-store.md",
        "docs/repository-reference.md",
        "docs/repository-projections.md",
        "docs/agent-context-maintenance.md",
        "docs/test-authoring.md",
        "code-quality/authoring-rules.md",
        "code-quality/frontend-authoring-rules.md",
        "templates/development/implementation-plan.md",
        "templates/development/compact-receipt.md",
        "README.md",
        "docs/review-workflows.md",
        "docs/author-pre-review-gate.md",
        "templates/development/independent-review-brief.md",
    }
)
# What a light review checks; `brief` puts it first in the context of a light range.
LIGHT_REVIEW_CHECKLIST = (
    "Light review (every commit is documentation, a presentation, an image or a generated index). Check that:",
    "- every changed path is really one of those, with no executable or configuration content;",
    "- nothing contradicts or weakens a governing rule, above all a review, permission or push rule;",
    "- every referenced link, path, script and command exists and is named exactly;",
    "- no secret, personal data or company-internal content is added.",
)
AGENT_CONTEXT_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = AGENT_CONTEXT_ROOT / "templates" / "development" / "independent-review-brief.md"
BUNDLE_FINGERPRINT = re.compile(r"^- Fingerprint: `(sha256:[0-9a-f]{64})`$", re.MULTILINE)
BUNDLE_COUNT = re.compile(r"^- Files in this bundle: (\d+) of (\d+) resolved$", re.MULTILINE)
BUNDLE_SECTION = re.compile(rb"\n===== BEGIN FILE (.+?) sha256=([0-9a-f]{16}) bytes=(\d+) =====\n")
GITHUB_REMOTE = re.compile(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$")
# The patch files of a saved brief: parts a Read call takes whole, and a bound on what one brief writes.
PATCH_PART_BYTES = 60_000
PATCH_PART_LINES = 1_500
PATCH_TOTAL_BYTES = 16 * 1024 * 1024
PATCH_LONG_LINE = 2_000
# Porcelain `git diff` and `git show` follow the user's Git settings and working directory: `diff.relative` from a
# subdirectory and `diff.ignoreSubmodules` drop paths, `diff.orderFile` reorders them (and fails on a missing file),
# `diff.renameLimit` decides which renames are found, and `diff.algorithm` changes line counts. An empty
# `core.attributesFile`, the default `core.bigFileThreshold` and `diff.default.binary=auto` (the driver of a path
# without a `diff` attribute) keep the user's own attributes file, threshold or default driver from marking text files
# binary or binary files text; the repository's attributes (`.gitattributes`, `.git/info/attributes`) and the diff
# drivers they name, with the user's settings of those drivers, apply as in every Git command of that checkout.
# `git()` passes these settings and options to every `diff`, `show` and `diff-tree`, except the settings for
# `--remerge-diff`, which merges again as `merge-tree` does. Patch commands run without `GIT_DIFF_OPTS`, which would
# override their context width.
# The merges of `git merge-tree` and `git show --remerge-diff` follow the user's merge settings: `merge.renameLimit`
# (which falls back to `diff.renameLimit`; `-l` reaches only the diff) leaves renames unfound, `merge.directoryRenames`
# moves or keeps files that Git's default leaves in conflict, `merge.renormalize` hides line-ending conflicts, and a
# `merge` attribute in the user's own attributes file, or `merge.default` for a path without one, picks a merge driver
# (`union`, `ours`, a configured one) that resolves conflicts, so each can turn a conflicting merge clean or a clean one
# into a conflict. `git()` pins Git's defaults (`merge.renames`, which Git 2.45's merge ignores, for any Git that reads
# it), a reserved `merge.default` name that no driver uses (an empty one would pick a `[merge ""]` driver) and an empty `core.attributesFile` on every `merge-tree`, `diff`, `show` and
# `diff-tree`. The system attributes file is not pinned (Git for Windows sets only `diff` attributes there), and
# `ort` merges with its own diff algorithm whatever `diff.algorithm` says. The repository's attributes still apply:
# a merge driver they name keeps the user's settings of that driver (this repository's attributes name none).
# A patch file also pins every other diff and log setting that changes its bytes to Git's defaults, among them the
# default driver's hunk-header rule (Git's built-in one, as a pattern), and widens `--stat` so that no path name is cut.
DIFF_CONFIG = ("-c", "core.attributesFile=", "-c", "core.bigFileThreshold=512m", "-c", "diff.default.binary=auto")
MERGE_CONFIG = (
    "-c", "merge.renames=true", "-c", "merge.renameLimit=7000", "-c", "merge.directoryRenames=conflict",
    "-c", "merge.renormalize=false", "-c", "merge.default=agent-context-builtin-text", "-c", "core.attributesFile=",
)
PATH_LIST_OPTIONS = ("--no-relative", "--ignore-submodules=none", "-O/dev/null", "-l1000", "--diff-algorithm=myers")
PATCH_CONFIG = (
    *DIFF_CONFIG, "-c", "diff.suppressBlankEmpty=false", "-c", "core.abbrev=auto", "-c", "core.quotePath=true",
    "-c", "diff.default.xfuncname=^[A-Za-z_$].*$",
)
PATCH_OPTIONS = (
    "--no-color", "--no-ext-diff", "--no-textconv", "--find-renames", *PATH_LIST_OPTIONS, "--submodule=short",
    "--src-prefix=a/", "--dst-prefix=b/", "--unified=3", "--inter-hunk-context=0",
    "--indent-heuristic", "--stat-width=1000", "--stat-name-width=1000", "--stat-graph-width=40",
)
# `git show` only: decoration, the root commit's diff, the date format, the abbreviated commit header, the
# message encoding and the identities otherwise follow `log.*`, `i18n.logOutputEncoding` and `mailmap.*`; the
# patch file shows the identities the commit records.
PATCH_SHOW_OPTIONS = (
    "--no-show-signature", "--no-decorate", "--root", "--date=default", "--no-abbrev-commit", "--encoding=UTF-8",
    "--no-use-mailmap",
)
PATCH_MARKERS = ((b"diff --git ", b"diff --cc ", b"diff --combined "), (b"@@",))
# `git show --cc` writes a bare `Binary files differ` line for a binary file of a merge.
BINARY_PATCH_LINE = re.compile(rb"^Binary files (?:.* )?differ\r?\n?$")
GENERATED_PATCH = re.compile(r"(?:\d{2,}-[0-9a-f]{12}(?:-merge)?|whole-change)(?:\.part-\d{2,}-of-\d{2,})?\.patch")
# The Linux test workflow and the code it tests; its `run-name` gives a dispatched run this title.
LINUX_TESTS_REPOSITORY = "wbl-org/agent-context"
LINUX_TESTS_WORKFLOW = "test-agent-context.yml"
LINUX_TESTED_SUFFIXES = (".py", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".sh")
LINUX_TESTED_PATHS = frozenset({"requirements-dev.txt", "requirements.txt", "package.json", "package-lock.json"})
LINUX_TESTED_PREFIXES = ("setup/git-hooks/",)
DISPATCH_TITLE = re.compile(r"Test Agent Context, base (none|[0-9a-f]{40}|[0-9a-f]{64})")


class GateError(RuntimeError):
    """Raised when an approval cannot be recorded or verified."""


def _load_sibling(filename: str, module_name: str):
    """Load a script that sits next to this gate.

    ``git_state.py`` loads this gate by file path from the checkout it inspects,
    so a plain import could pick up another checkout's copy.
    """
    path = Path(__file__).resolve().with_name(filename)
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PATH_RULES = _load_sibling("classify_changed_paths.py", "review_gate_path_rules")
COMMAND_HELPERS = _load_sibling("script_helpers.py", "review_gate_command_helpers")


# The Git answers kept while one command runs (`kept_answers`), None outside it.
_ANSWERS: dict[tuple, subprocess.CompletedProcess] | None = None
OBJECT_OPERAND = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})(?:\^\{(?:commit|tree)\})?")
PARENTS_QUERY = ("rev-list", "--parents", "-n", "1")


@contextmanager
def kept_answers(answers: dict | None = None):
    """Ask Git once for each answer that cannot change (``_fixed_answer``) while the body runs.

    `answers` lets a caller share them between several bodies, as ``git_state.py`` does for its whole run; its
    keys hold the working directory and the ``GIT_*`` variables. Without it, a nested call keeps the outer ones.
    """
    global _ANSWERS
    previous = _ANSWERS
    if answers is not None:
        _ANSWERS = answers
    elif previous is None:
        _ANSWERS = {}
    try:
        yield
    finally:
        _ANSWERS = previous


def _fixed_answer(arguments: tuple[str, ...]) -> bool:
    """Whether a successful `git <arguments>` always gives the same answer in one repository.

    An object ID names its content, so the parents, tree, diff and merge of full IDs never change; neither does
    the common Git directory. Anything else (a ref, an abbreviated ID, a path, the index, the working tree) can.
    Git attributes also shape a diff or a merge; the gate never edits them, and a run reads them once per answer.
    """
    if arguments == ("rev-parse", "--git-common-dir"):
        return True
    if arguments[:4] == PARENTS_QUERY:
        operands = arguments[4:]
    elif arguments[:1] in (("rev-parse",), ("diff",), ("show",), ("merge-base",), ("merge-tree",)):
        operands = tuple(argument for argument in arguments[1:] if not argument.startswith("-") or argument == "--")
        if arguments[0] == "diff" and len(operands) != 2:
            return False  # `git diff <commit>` reads the working tree.
    else:
        return False
    return bool(operands) and all(OBJECT_OPERAND.fullmatch(operand) for operand in operands)


def git(*arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    if _ANSWERS is None or not _fixed_answer(arguments):
        return _run_git(*arguments, check=check)
    variables = tuple(sorted(item for item in os.environ.items() if item[0].upper().startswith("GIT_")))
    key = (os.getcwd(), variables, arguments)
    completed = _ANSWERS.get(key)
    if completed is None or (check and completed.returncode):
        completed = _run_git(*arguments, check=check)
        # `merge-tree` exits 1 for a merge with conflicts, an answer like the others; any other failure is asked again.
        if completed.returncode == 0 or (arguments[0] == "merge-tree" and completed.returncode == 1 and completed.stdout):
            _ANSWERS[key] = completed
    return completed


def _run_git(*arguments: str, check: bool) -> subprocess.CompletedProcess:
    """Run Git on the objects a push sends: `git push` never applies `refs/replace`, so neither does any read."""
    if arguments[:1] == ("merge-tree",):
        arguments = (*MERGE_CONFIG, *arguments)
    elif arguments[:1] in (("diff",), ("show",), ("diff-tree",)):
        # --remerge-diff merges again, with the settings that `merge-tree` reads.
        config = () if "--remerge-diff" in arguments else DIFF_CONFIG
        arguments = (*config, *MERGE_CONFIG, arguments[0], *PATH_LIST_OPTIONS, *arguments[1:])
    return COMMAND_HELPERS.run_git(None, "--no-replace-objects", *arguments, error=GateError, check=check)


def approvals_root() -> Path:
    common = git("rev-parse", "--git-common-dir").stdout.strip()
    return Path(common).resolve() / APPROVAL_DIRECTORY


def resolve_commit(revision: str) -> str:
    # A SHA read from CRLF text keeps its carriage return; no revision holds surrounding whitespace.
    revision = revision.strip()
    completed = git("rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}", check=False)
    sha = completed.stdout.strip()
    if completed.returncode != 0 or not sha:
        raise GateError(f"Unknown commit: {revision}")
    return sha


def _is_zero(sha: str) -> bool:
    return set(sha) <= {"0"}


def _nul_paths(output: str) -> list[str]:
    return [path for path in output.split("\0") if path]


def changed_paths(commit: str) -> list[str]:
    """Paths of `commit`'s first-parent diff (a root commit: every path); `commit_tier` adds what a merge drops.

    Listed with ``-z`` so a non-ASCII path is returned verbatim, never quoted.
    """
    parents = git("rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]
    if parents:
        output = git("diff", "-z", "--name-only", "--no-renames", parents[0], commit).stdout
    else:
        output = git("diff-tree", "-z", "--no-commit-id", "--name-only", "-r", "--root", commit).stdout
    return _nul_paths(output)


def left_out(parents: list[str], paths: list[str]) -> list[str]:
    """The paths a two-parent merge leaves as its first parent has them although the second parent changed them.

    Read from the merge base, so a change Git would move elsewhere (a file added to a folder the first
    parent renamed) is still named where the second parent made it. Without a merge base, every path
    the parents differ on counts.
    """
    first, other = parents
    differing = set(_nul_paths(git("diff", "-z", "--name-only", "--no-renames", first, other).stdout))
    bases = git("merge-base", "--all", first, other, check=False).stdout.split()
    changed: set[str] = set()
    for base in bases:
        changed.update(_nul_paths(git("diff", "-z", "--name-only", "--no-renames", base, other).stdout))
    return sorted((differing & changed if bases else differing) - set(paths))


def merge_drops(commit: str, parents: list[str], paths: list[str]) -> list[str] | None:
    """The paths a merge drops another parent's change from, None when Git cannot remerge it.

    A path the merge writes itself (``merge_written_paths``) or that Git's
    automatic merge leaves in conflict (``merge_conflicts``), but that its
    first-parent diff (`paths`) does not list, keeps the first parent's version
    although the other side changed it, as ``git merge -s ours`` or a conflict
    resolved with ``--ours`` does: the other side's change is lost. A rename
    conflict can list a name that lost nothing, which costs a review rather than
    risks a silent loss: Git may put a lost file under a name no parent has. An octopus
    merge, or a Git without ``--remerge-diff`` and ``merge-tree --write-tree``,
    cannot be remerged. A merge with such a path also lists, first, each path needing review
    that ``left_out`` finds.
    """
    written = merge_written_paths(commit) if len(parents) == 2 else None
    conflicts = merge_conflicts(commit, parents) if written is not None else None
    if conflicts is None:
        return None
    listed = set(paths)
    dropped = [path for path in dict.fromkeys([*written, *conflicts]) if path not in listed]
    if dropped:
        # First, so a capped list of loss lines names them before the logs.
        missing = [path for path in left_out(parents, paths) if path not in dropped and PATH_RULES.requires_review(path)]
        dropped = missing + dropped
    return dropped


def requires_approval(commit: str) -> bool:
    return commit_tier(commit) != REVIEW_NONE


def light_review_path(path: str) -> bool:
    """Whether a change to `path` alone may be approved by a light (checklist) review."""
    if path.startswith(FULL_REVIEW_PREFIXES) or path in FULL_REVIEW_PATHS:
        return False
    # Markdown in the instruction tree can grant rights, including skill references.
    if path.startswith(".agents/") and path.lower().endswith(".md"):
        return False
    return path in LIGHT_REVIEW_PATHS or path.lower().endswith(LIGHT_REVIEW_SUFFIXES)


def review_tier(paths: list[str]) -> str:
    """`none` when no path needs a review, `light` when every reviewed path allows a light one, else `full`."""
    reviewed = [path for path in paths if PATH_RULES.requires_review(path)]
    if not reviewed:
        return REVIEW_NONE
    return REVIEW_LIGHT if all(light_review_path(path) for path in reviewed) else REVIEW_FULL


def commit_tier(commit: str) -> str:
    """The review tier of `commit`'s first-parent diff; a merge also counts the paths it drops from another parent.

    Dropping reviewed work from another parent, and a merge Git cannot remerge,
    need the full review even for documentation, so the reviewer sees the loss.
    """
    paths = changed_paths(commit)
    parents = commit_parents(commit)
    tier = review_tier(paths)
    if len(parents) < 2 or tier == REVIEW_FULL:
        return tier
    dropped = merge_drops(commit, parents, paths)
    if dropped is None or any(PATH_RULES.requires_review(path) for path in dropped):
        return REVIEW_FULL
    return tier


def covers(approval: dict[str, object], tier: str) -> bool:
    """Whether `approval` is enough for a commit of review tier `tier`; a record without `review` is full."""
    return tier != REVIEW_FULL or approval.get("review", REVIEW_FULL) == REVIEW_FULL


def load_approval(sha: str) -> dict[str, object] | None:
    path = approvals_root() / f"{sha}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("commit") != sha or data.get("verdict") != "APPROVE":
        return None
    return data


def read_verdict(verdict_file: Path) -> str:
    text = verdict_file.read_text(encoding="utf-8-sig")
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if first_line != VERDICT_LINE:
        raise GateError(f"The verdict must start with '{VERDICT_LINE}'; found {first_line[:80]!r}.")
    return text


def light_refusal(commits: list[str]) -> GateError:
    named = ", ".join(commit[:12] for commit in commits)
    return GateError(
        f"A light review cannot approve {named}: it changes a path that needs the full review "
        "(scripts, hooks, setup, workflows, routing, permissions or other non-documentation files), "
        "or it is a merge that drops another parent's change or that Git cannot remerge. "
        "Have the full review done and record it without --review light."
    )


def approve(revision: str, verdict_file: Path, reviewer: str, review: str = REVIEW_FULL) -> dict[str, object]:
    sha = resolve_commit(revision)
    if review == REVIEW_LIGHT and commit_tier(sha) == REVIEW_FULL:
        raise light_refusal([sha])
    text = read_verdict(verdict_file)
    record = reviewer_record(sha, text, reviewer, review)
    record_approval(record)
    return record


def approve_range(
    revision_range: str, verdict_file: Path, reviewer: str, review: str = REVIEW_FULL,
    brief_sha256: str | None = None, brief_file: Path | None = None,
) -> list[dict[str, object]]:
    """Record one verdict for every commit of `revision_range` (BASE..HEAD) that needs a review."""
    if brief_sha256 is not None and brief_file is None:
        raise GateError("--brief-sha256 requires --brief-file when recording an approval.")
    if brief_file is not None and brief_sha256 is None:
        raise GateError("--brief-file requires --brief-sha256, which `brief --output` prints as briefSha256.")
    base, head = split_range(revision_range)
    commits, filtered = approval_selection(base, head, brief_file, brief_sha256)
    tiers = {commit: commit_tier(commit) for commit in commits}
    reviewed = [commit for commit in commits if tiers[commit] != REVIEW_NONE]
    if not reviewed:
        raise GateError(f"No commit of {base[:12]}..{head[:12]} changes a path outside logs/**, so none needs a review.")
    if review == REVIEW_LIGHT:
        full = [commit for commit in reviewed if tiers[commit] == REVIEW_FULL]
        if full:
            raise light_refusal(full)
    text = read_verdict(verdict_file)
    label = f"{base}..{head}"
    # Everything is computed before the first write, and a failed record write puts back the records this
    # call replaced and removes those it created, so the range is recorded whole or not at all. Keys only
    # spare later reviews.
    records = [{**reviewer_record(commit, text, reviewer, review), "range": label} for commit in reviewed]
    if brief_sha256 is not None:
        validate_digest(brief_sha256)
        for record in records:
            record["briefSha256"] = brief_sha256
    keys_of_commits = [commit_keys(commit) for commit in reviewed]
    # The whole range's change is what the reviewer saw only when the range starts at its base: from a base the
    # head forked from, the diff base..head also undoes the base's later work, which no reviewed commit touched.
    whole = not filtered and git("merge-base", "--is-ancestor", base, head, check=False).returncode == 0
    range_keys = content_keys(base, head) if whole else []
    root = approvals_root()
    previous: list[tuple[Path, bytes | None]] = []
    try:
        for record in records:
            path = root / f"{record['commit']}.json"
            previous.append((path, path.read_bytes() if path.is_file() else None))
            write_record(record)
    except OSError:
        for path, content in previous:
            try:
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(content)
            except OSError:
                pass
        raise
    for record, keys in zip(records, keys_of_commits):
        write_keys(keys, str(record["commit"]), {})
    # A squash or rebase of the whole range carries the range's change: key it to the last approved commit.
    write_keys(range_keys, str(records[-1]["commit"]), {"range": label})
    return records


def split_range(revision_range: str) -> tuple[str, str]:
    base, separator, head = revision_range.partition("..")
    if not separator or not base or not head or head.startswith("."):
        raise GateError(f"--range needs BASE..HEAD, not {revision_range!r}.")
    return resolve_commit(base), resolve_commit(head)


DEFAULT_BRANCH_REMOTES = ("--remotes=*/HEAD", "--remotes=*/main", "--remotes=*/master")


def range_commits(base: str, head: str, *, exclude_remote_defaults: bool = False) -> list[str]:
    """Enumerate the requested immutable range, optionally filtering it when creating a brief."""
    exclusions = DEFAULT_BRANCH_REMOTES if exclude_remote_defaults else ()
    commits = git("rev-list", "--reverse", head, "--not", base, *exclusions).stdout.split()
    return commits or git("rev-list", "--reverse", f"{base}..{head}").stdout.split()


SELECTION_PREFIX = "<!-- agent-context-review-selection: "


def approval_selection(
    base: str, head: str, brief_file: Path | None, brief_sha256: str | None,
) -> tuple[list[str], bool]:
    """Read a filtered selection from the exact saved brief, independent of current remote refs."""
    all_commits = range_commits(base, head)
    if brief_file is None:
        return all_commits, False
    raw = brief_file.read_bytes()
    if brief_sha256 is None or hashlib.sha256(raw).hexdigest() != brief_sha256:
        raise GateError("The saved review brief does not match --brief-sha256.")
    try:
        text = raw.decode("utf-8")
        lines = text.strip("\n").splitlines()
        boundary_lines = lines[:1] + lines[-1:]
        marker = next((line for line in boundary_lines if line.startswith(SELECTION_PREFIX)), None)
        if marker is None:
            if any(line.startswith(f"- Range: `{base}..{head}`.") for line in text.splitlines()):
                return all_commits, False
            raise GateError("The saved brief has no pinned review selection.")
        if not marker.endswith(" -->"):
            raise GateError("The saved review selection is invalid.")
        selection = json.loads(marker[len(SELECTION_PREFIX):-4])
    except ValueError:
        raise GateError("The saved review selection is invalid.") from None
    if not isinstance(selection, dict) or selection.get("range") != f"{base}..{head}":
        raise GateError("The saved review selection names a different range.")
    commits = selection.get("commits")
    if not isinstance(commits, list) or not commits or not all(isinstance(commit, str) for commit in commits):
        raise GateError("The saved review selection is invalid.")
    selected = set(commits)
    if [commit for commit in all_commits if commit in selected] != commits:
        raise GateError("The saved review selection does not match the requested range.")
    return commits, commits != all_commits


def reviewer_record(sha: str, text: str, reviewer: str, review: str) -> dict[str, object]:
    return {
        "schemaVersion": 1,
        "commit": sha,
        "tree": git("rev-parse", f"{sha}^{{tree}}").stdout.strip(),
        "verdict": "APPROVE",
        "reviewer": reviewer,
        "review": review,
        "approvedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "verdictSha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }


def validate_digest(digest: str) -> None:
    if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise GateError("Expected a lowercase SHA-256 hex digest.")


def reconcile_range(
    revision_range: str, verdict_sha256: str, reviewer: str, review: str, brief_sha256: str,
    brief_file: Path | None = None,
) -> dict[str, object]:
    """Read only direct records for the exact independent range approval, never derived eligibility."""
    validate_digest(verdict_sha256)
    validate_digest(brief_sha256)
    base, head = split_range(revision_range)
    label = f"{base}..{head}"
    commits, _ = approval_selection(base, head, brief_file, brief_sha256)
    tiers = {commit: commit_tier(commit) for commit in commits}
    reviewed = [commit for commit in commits if tiers[commit] != REVIEW_NONE]
    if not reviewed:
        raise GateError("No commits in the range require approval.")
    if review == REVIEW_LIGHT and any(tiers[commit] == REVIEW_FULL for commit in reviewed):
        raise light_refusal([commit for commit in reviewed if tiers[commit] == REVIEW_FULL])
    root = approvals_root()
    states: dict[str, str] = {}
    for commit in reviewed:
        path = root / f"{commit}.json"
        try:
            initial = path.lstat()
        except FileNotFoundError:
            states[commit] = "absent"
            continue
        except OSError:
            states[commit] = "uncertain"
            continue
        if not stat.S_ISREG(initial.st_mode):
            states[commit] = "uncertain"
            continue
        try:
            # Nonblocking and no-follow flags protect the open if the entry changes after lstat.
            # Verify the opened file and its path as well, including platforms without O_NOFOLLOW.
            flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
            flags |= getattr(os, "O_BINARY", 0)
            descriptor = os.open(path, flags)
            try:
                opened = os.fstat(descriptor)
                if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(initial, opened):
                    states[commit] = "uncertain"
                    continue
                with os.fdopen(descriptor, "r", encoding="utf-8", closefd=False) as stream:
                    record = json.load(stream)
                current = path.lstat()
                if not stat.S_ISREG(current.st_mode) or not os.path.samestat(opened, current):
                    states[commit] = "uncertain"
                    continue
            finally:
                os.close(descriptor)
        except (OSError, ValueError):
            states[commit] = "uncertain"
            continue
        expected = {
            "schemaVersion": 1, "commit": commit,
            "tree": git("rev-parse", f"{commit}^{{tree}}").stdout.strip(),
            "verdict": "APPROVE", "reviewer": reviewer, "review": review,
            "range": label, "verdictSha256": verdict_sha256, "briefSha256": brief_sha256,
        }
        states[commit] = (
            "matched" if isinstance(record, dict) and "kind" not in record
            and all(record.get(key) == value for key, value in expected.items())
            else "uncertain"
        )
    distinct = set(states.values())
    decision = distinct.pop() if len(distinct) == 1 else "uncertain"
    return {"range": label, "review": review, "decision": decision, "records": states}


def write_json(directory: Path, name: str, data: dict[str, object]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=directory)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(data, indent=2) + "\n")
        for attempt in range(REPLACE_ATTEMPTS):
            try:
                os.replace(temporary, directory / f"{name}.json")
                break
            except PermissionError:
                # Windows refuses to replace a file another session is reading at that moment.
                if attempt == REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_record(record: dict[str, object]) -> None:
    write_json(approvals_root(), str(record["commit"]), record)


def record_approval(record: dict[str, object]) -> None:
    """Write `record` and the content keys of its commit's change."""
    write_record(record)
    commit = str(record["commit"])
    write_keys(commit_keys(commit), commit, {})


def commit_change(commit: str) -> tuple[str, str]:
    """The two revisions a commit's change goes between: its first parent, or the empty tree, and itself."""
    parents = git("rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]
    return (parents[0] if parents else EMPTY_TREE), commit


def merge_key(commit: str, parents: list[str]) -> tuple[str, str]:
    """The content key of a merge: the trees of its merge bases, of every parent and its own.

    The bases say which side changed what, so two merges of equal trees over different histories differ.
    """
    bases = git("merge-base", "--all", "--octopus", *parents, check=False).stdout.split()
    trees = " ".join([*sorted(map(tree_of, bases)), "/", *(tree_of(revision) for revision in (*parents, commit))])
    return ("merge", f"merge-{hashlib.sha256(trees.encode('ascii')).hexdigest()}")


def commit_keys(commit: str) -> list[tuple[str, str]]:
    """The content keys an approval of `commit` writes: those of its first-parent change, and a merge's own key."""
    parents = commit_parents(commit)
    keys = content_keys(*commit_change(commit))
    return [*keys, merge_key(commit, parents)] if len(parents) > 1 else keys


def reuse_keys(commit: str) -> list[tuple[str, str]]:
    """The content keys that may approve `commit`.

    A merge that writes anything itself is matched only by its merge key: its
    first-parent change does not show what it drops from another parent. A
    conflict-free merge drops nothing, so its first-parent change also counts.
    """
    parents = commit_parents(commit)
    if len(parents) < 2:
        return content_keys(*commit_change(commit))
    clean = len(parents) == 2 and merge_written_paths(commit) == [] and merge_conflicts(commit, parents) == []
    first_parent = content_keys(*commit_change(commit)) if clean else []
    return [merge_key(commit, parents), *first_parent]


def tree_of(revision: str) -> str:
    return EMPTY_TREE if revision == EMPTY_TREE else git("rev-parse", f"{revision}^{{tree}}").stdout.strip()


def content_keys(old: str, new: str) -> list[tuple[str, str]]:
    """`(kind, key)` pairs naming the change from `old` to `new` independently of commit SHAs.

    The tree pair survives an amend of the message or author; the verbatim
    patch-id also survives a rebase. A Git without `patch-id --verbatim` gives
    no patch-id key, so the commit falls back to a review.
    """
    old_tree, new_tree = tree_of(old), tree_of(new)
    keys = [("tree", f"tree-{old_tree}-{new_tree}")]
    try:
        change = patch_id(old_tree, new_tree, verbatim=True)
    except GateError:
        change = ""
    if change:
        keys.append(("patch-id", f"patch-{change}"))
    return keys


def write_keys(keys: list[tuple[str, str]], commit: str, extra: dict[str, object]) -> None:
    """Write the content keys of an approval; a key that cannot be written only costs a later review."""
    directory = approvals_root() / KEYS_DIRECTORY
    for _, key in keys:
        try:
            write_json(directory, key, {"schemaVersion": 1, "key": key, "commit": commit, **extra})
        except OSError:
            continue


def range_key_valid(label: object) -> bool:
    """Whether a key written for a range, if it is one, comes from a range whose base its head descends from.

    Keys written before ``approve_range`` checked this can still name a range
    from a diverged base, whose change undoes the base's later work.
    """
    if not label:
        return True
    base, separator, head = str(label).partition("..")
    return bool(separator) and git("merge-base", "--is-ancestor", base, head, check=False).returncode == 0


def approval_by_content(commit: str) -> dict[str, object] | None:
    """A `content-reuse` approval of `commit` from a valid approval whose change has one of its content keys."""
    tier = commit_tier(commit)
    directory = approvals_root() / KEYS_DIRECTORY
    for kind, key in reuse_keys(commit):
        try:
            alias = json.loads((directory / f"{key}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        source = alias.get("commit") if isinstance(alias, dict) and alias.get("key") == key else None
        if not isinstance(source, str) or source == commit or not range_key_valid(alias.get("range")):
            continue
        approval = load_approval(source)
        if approval is None or not covers(approval, tier):
            continue
        evidence = {"matchedBy": kind, "key": key, "sourceCommit": source}
        if alias.get("range"):
            evidence["range"] = alias["range"]
        return {
            "schemaVersion": 1,
            "commit": commit,
            "tree": tree_of(commit),
            "verdict": "APPROVE",
            "reviewer": approval.get("reviewer", ""),
            "review": approval.get("review", REVIEW_FULL),
            "kind": CONTENT_REUSE,
            "approvedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "evidence": evidence,
        }
    return None


def patch_id(old: str, new: str, verbatim: bool = False) -> str:
    """The stable patch-id of the change from `old` to `new`, empty when they do not differ.

    Renames, external diff drivers and text conversion stay off, and the context,
    diff algorithm, heuristics, prefixes, path quoting, gitlink lines, the order file, the user's
    attributes file and the binary threshold are pinned, so the id depends only on the two trees, not on
    the clone's configuration. `verbatim`
    keeps whitespace in the id (Git 2.39+).
    """
    diff = _binary_git(
        [
            "git", *DIFF_CONFIG, "-c", "core.quotePath=true", "-c", "diff.suppressBlankEmpty=false",
            "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-relative", "--ignore-submodules=none", "--submodule=short",
            "-O/dev/null",
            "--diff-algorithm=myers", "--indent-heuristic", "--src-prefix=a/", "--dst-prefix=b/",
            "--full-index", "--binary", "--unified=3", "--inter-hunk-context=0", old, new,
        ],
    )
    if diff.returncode != 0:
        raise GateError(f"git diff {old[:12]} {new[:12]} failed: {diff.stderr.decode('utf-8', 'replace').strip()}")
    if not diff.stdout:
        return ""
    # `--verbatim` implies the stable id and Git refuses it together with `--stable`.
    command = ["git", "patch-id", "--verbatim" if verbatim else "--stable"]
    completed = _binary_git(command, input_data=diff.stdout)
    if completed.returncode != 0:
        raise GateError(f"git patch-id failed: {completed.stderr.decode('utf-8', 'replace').strip()}")
    return completed.stdout.decode("ascii", "replace").split(" ", 1)[0].strip()


def patch_environment() -> dict[str, str]:
    """The environment of a Git command that reads a pushed patch or blob: no extra diff option, no replaced object."""
    return {**{name: value for name, value in os.environ.items() if name != "GIT_DIFF_OPTS"}, "GIT_NO_REPLACE_OBJECTS": "1"}


def _binary_git(command: list[str], *, input_data: bytes | None = None) -> subprocess.CompletedProcess:
    try:
        return COMMAND_HELPERS.run_bounded(command, binary=True, input_data=input_data, env=patch_environment())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GateError(f"Git command failed: {exc}") from exc


def on_remote(commit: str, remote: str) -> bool:
    """Whether a remote-tracking ref of `remote` (of any remote when empty) already contains `commit`."""
    scope = f"--remotes={remote}" if remote else "--remotes"
    return git("rev-list", "-n", "1", commit, "--not", scope).stdout.strip() == ""


def trivial_merge(commit: str, remote: str, seen: frozenset[str] = frozenset()) -> dict[str, object] | None:
    """The evidence that `commit` is a trivial merge of an approved change with the remote, or None.

    Every condition of the module documentation must hold; anything that cannot
    be proven, such as an old Git without `merge-tree --write-tree`, means None.
    """
    parents = git("rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]
    if len(parents) != 2 or commit in seen:
        return None
    first, second = parents
    if requires_approval(first) and approval_of(first, remote, seen | {commit}) is None:
        return None
    if not on_remote(second, remote):
        return None
    bases = git("merge-base", "--all", first, second, check=False).stdout.split()
    if len(bases) != 1:
        return None
    merged = git("merge-tree", "--write-tree", "--no-messages", first, second, check=False)
    tree = git("rev-parse", f"{commit}^{{tree}}").stdout.strip()
    if merged.returncode != 0 or merged.stdout.split()[:1] != [tree]:
        return None
    change = patch_id(bases[0], first)
    if change != patch_id(second, commit):
        return None
    return {"firstParent": first, "secondParent": second, "mergeBase": bases[0], "tree": tree, "patchId": change}


def approval_of(commit: str, remote: str = "", seen: frozenset[str] = frozenset(), record: bool = False) -> dict[str, object] | None:
    """The approval of `commit`: its record, else a `content-reuse` approval of the same change, else, for a
    trivial merge, a `trivial-merge` approval.

    A light record of a commit that needs the full review does not count. With
    `record`, as in the gate, a derived approval is written like a reviewer's, so
    later checks and a merge of this merge find it directly.
    """
    approval = load_approval(commit)
    stale = approval is not None and approval.get("kind") == CONTENT_REUSE and not range_key_valid((approval.get("evidence") or {}).get("range"))
    if approval is not None and not stale and (approval.get("review", REVIEW_FULL) == REVIEW_FULL or covers(approval, commit_tier(commit))):
        return approval
    reused = approval_by_content(commit)
    if reused is not None:
        if record:
            write_record(reused)
        return reused
    evidence = trivial_merge(commit, remote, seen)
    if evidence is None:
        return None
    approval = {
        "schemaVersion": 1,
        "commit": commit,
        "tree": evidence["tree"],
        "verdict": "APPROVE",
        "reviewer": TRIVIAL_MERGE,
        "kind": TRIVIAL_MERGE,
        "approvedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "evidence": evidence,
    }
    if record:
        # No content keys: a key may only point at a change a reviewer saw.
        write_record(approval)
    return approval


def decision_text(approval: dict[str, object] | None) -> str:
    """How an approval was obtained, in the words the gate prints."""
    if approval is None:
        return "missing"
    evidence = approval.get("evidence") if isinstance(approval.get("evidence"), dict) else {}
    if approval.get("kind") == TRIVIAL_MERGE:
        return f"trivial merge of approved {str(evidence.get('firstParent', ''))[:12]}"
    if approval.get("kind") == CONTENT_REUSE:
        scope = f" (range {short_range(str(evidence['range']))})" if evidence.get("range") else ""
        return (
            f"reused {approval.get('review', REVIEW_FULL)} approval of {str(evidence.get('sourceCommit', ''))[:12]}"
            f"{scope}: same {evidence.get('matchedBy')}"
        )
    scope = f" of range {short_range(str(approval['range']))}" if approval.get("range") else ""
    return f"{approval.get('review', REVIEW_FULL)} review{scope} by SHA"


def short_range(label: str) -> str:
    base, _, head = label.partition("..")
    return f"{base[:12]}..{head[:12]}"


def check_ref_updates(lines: list[str]) -> None:
    """Reject ref replacement effects even when command-line rules miss their spelling."""
    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            raise GateError("Malformed pre-push ref update.")
        _, local_sha, remote_ref, remote_sha = parts
        if (
            len(local_sha) not in (40, 64)
            or len(remote_sha) != len(local_sha)
            or any(character not in string.hexdigits for sha in (local_sha, remote_sha) for character in sha)
            or not remote_ref.startswith("refs/")
        ):
            raise GateError("Malformed pre-push ref update.")
        # Creation, deletion and no-op updates are not replacements.
        if _is_zero(local_sha) or _is_zero(remote_sha) or local_sha == remote_sha:
            continue
        if not remote_ref.startswith("refs/heads/"):
            raise GateError(f"Replacing existing non-branch ref {remote_ref} is never authorized.")
        if git("merge-base", "--is-ancestor", remote_sha, local_sha, check=False).returncode != 0:
            raise GateError(f"Non-fast-forward or unverifiable update of {remote_ref} is never authorized; fetch the remote and retry a normal push.")


def push_github_repository(url: str) -> str | None:
    """Resolve the GitHub destination from the hook's push URL, not a remote name.

    SSH URLs may omit the user when SSH configuration supplies it. Matching is
    ASCII-only: Unicode case folding would accept lookalike hosts such as
    `gıthub.com` or `httpſ://`, and GitHub repository names are ASCII.
    """
    match = re.fullmatch(
        r"(?:https?://(?:[^/@\s]+@)?github\.com(?::443)?/"
        r"|ssh://(?:git@)?(?:github\.com(?::22)?|ssh\.github\.com:443)/"
        r"|(?:git@)?github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?/?",
        url, re.IGNORECASE | re.ASCII,
    )
    return match.group(1).casefold() if match else None


def signature_trust_roots() -> set[Path]:
    """Identify every checkout and shared Git directory before trusting a path."""
    def absolute_root(value: str) -> Path:
        path = Path(value)
        if not path.is_absolute() or any(char in value for char in ("\n", "\r", "\ufffd")):
            raise GateError("Cannot establish absolute Git worktree or metadata paths; push refused.")
        try:
            root = path.resolve(strict=True)
        except (OSError, RuntimeError, ValueError) as exc:
            raise GateError("Cannot resolve Git worktree or metadata paths; push refused.") from exc
        if not root.is_dir():
            raise GateError("Cannot establish Git worktree or metadata directory; push refused.")
        return root

    checkout = absolute_root(git("rev-parse", "--path-format=absolute", "--show-toplevel").stdout.rstrip("\n"))
    common = absolute_root(git("rev-parse", "--path-format=absolute", "--git-common-dir").stdout.rstrip("\n"))
    output = git("worktree", "list", "--porcelain", "-z").stdout
    if not output.endswith("\0\0"):
        raise GateError("Cannot establish Git worktree inventory; push refused.")
    roots = set()
    for record in output[:-2].split("\0\0"):
        fields = record.split("\0")
        if not fields[0].startswith("worktree ") or any(field.startswith("worktree ") for field in fields[1:]):
            raise GateError("Malformed Git worktree inventory; push refused.")
        try:
            root = absolute_root(fields[0].removeprefix("worktree "))
        except GateError as exc:
            # A prunable record can still have a directory (e.g. its .git file
            # is missing). Only ignore a confirmed missing path.
            prunable = any(field == "prunable" or field.startswith("prunable ") for field in fields[1:])
            if prunable and isinstance(exc.__cause__, FileNotFoundError):
                continue
            raise
        roots.add(root)
    if checkout not in roots:
        raise GateError("Current checkout missing from Git worktree inventory; push refused.")
    return roots | {common}


def check_main_head_signature(url: str, lines: list[str]) -> None:
    """Require the actual new Agent Context main head to have a trusted SSH signature."""
    repository = push_github_repository(url)
    if repository is None:
        return
    updates = [line.split() for line in lines]
    if all(len(parts) == 4 and (parts[2] != "refs/heads/main" or parts[1] == parts[3]) for parts in updates):
        return
    identity = _load_sibling("repository_identity.py", "review_gate_repository_identity")
    if not identity.same_repository(repository, identity.AGENT_CONTEXT_REPOSITORY):
        return
    heads = set()
    for parts in updates:
        if len(parts) != 4:
            raise GateError("Malformed pre-push ref update.")
        _, local_sha, remote_ref, remote_sha = parts
        if remote_ref == "refs/heads/main" and local_sha != remote_sha:
            if _is_zero(local_sha) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", local_sha):
                raise GateError("Invalid new main head; push refused.")
            heads.add(local_sha)
    if not heads:
        return
    configured = git("config", "--local", "--get-all", "agentcontext.allowedSignersFile", check=False)
    values = configured.stdout.splitlines()
    if configured.returncode != 0 or len(values) != 1 or not values[0].strip():
        raise GateError("Main pushes require one local agentcontext.allowedSignersFile setting.")
    signers = Path(values[0]).expanduser()
    if not signers.is_absolute() or not signers.is_file():
        raise GateError("Main pushes require an existing absolute allowed-signers file.")
    signers = signers.resolve()
    trust_roots = signature_trust_roots()
    if any(signers.is_relative_to(root) for root in trust_roots):
        raise GateError("Keep the allowed-signers file outside all repository worktrees and the Git directory.")
    # Ignore repository-configured verification programs. Resolve the executable
    # from absolute PATH entries and pin its resolved path for Git.
    search_path = os.pathsep.join(
        entry for entry in os.environ.get("PATH", os.defpath).split(os.pathsep)
        if Path(entry).is_absolute()
    )
    verifier = shutil.which("ssh-keygen", path=search_path) if search_path else None
    if verifier is None or not Path(verifier).is_absolute():
        raise GateError("Main pushes require an external ssh-keygen executable on PATH.")
    verifier_path = Path(verifier).resolve()
    if any(verifier_path.is_relative_to(root) for root in trust_roots):
        raise GateError("Keep the SSH verification executable outside all repository worktrees and the Git directory.")
    for head in sorted(heads):
        # The SSH trust file does not constrain OpenPGP or X.509 verification.
        commit = git("--no-replace-objects", "cat-file", "commit", head, check=False)
        headers = commit.stdout.partition("\n\n")[0].splitlines()
        if commit.returncode != 0 or "gpgsig -----BEGIN SSH SIGNATURE-----" not in headers:
            raise GateError(f"Main head {head[:12]} has no verifiable SSH signature.")
        verified = git(
            "--no-replace-objects", "-c", "gpg.format=ssh", "-c", "gpg.minTrustLevel=fully",
            "-c", f"gpg.ssh.program={verifier_path}",
            "-c", f"gpg.ssh.allowedSignersFile={signers}", "verify-commit", head, check=False,
        )
        if verified.returncode != 0:
            raise GateError(f"Main head {head[:12]} is not signed by an allowed SSH signer.")


def linux_test_runs(commit: str) -> list[dict[str, object]]:
    """The successful `Test Agent Context` runs whose head is `commit`, read through the GitHub CLI."""
    command = [
        "gh", "api", "--method", "GET", f"repos/{LINUX_TESTS_REPOSITORY}/actions/workflows/{LINUX_TESTS_WORKFLOW}/runs",
        "-f", f"head_sha={commit}", "-f", "status=success", "-f", "per_page=50",
    ]
    try:
        completed = COMMAND_HELPERS.run_bounded(command, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GateError(f"Cannot read the Linux test runs of {commit[:12]} through the GitHub CLI: {exc}") from exc
    if completed.returncode != 0:
        raise GateError(f"Cannot read the Linux test runs of {commit[:12]}: {completed.stderr.strip()[:300]}")
    try:
        runs = json.loads(completed.stdout).get("workflow_runs", [])
    except (ValueError, AttributeError) as exc:
        raise GateError(f"Unreadable Linux test runs of {commit[:12]}.") from exc
    return [run for run in runs if isinstance(run, dict)]


def tested_base(run: dict[str, object]) -> str | None:
    """The commit a successful dispatched run tested from: `""` for a run of every test, None when not usable.

    Only dispatched runs count: a pull request's base is read when the API is
    asked, not when the run started, so it can name a later or another branch.
    """
    if run.get("conclusion") != "success" or run.get("event") != "workflow_dispatch":
        return None
    match = DISPATCH_TITLE.fullmatch(str(run.get("display_title", "")))
    return None if match is None else ("" if match.group(1) == "none" else match.group(1))


def clean_merge(commit: str, parents: list[str]) -> bool:
    """Whether a two-parent merge is exactly Git's conflict-free merge of its parents, so it writes nothing itself."""
    if len(parents) != 2:
        return False
    merged = git("merge-tree", "--write-tree", "--no-messages", *parents, check=False)
    tree = git("rev-parse", f"{commit}^{{tree}}").stdout.strip()
    return merged.returncode == 0 and merged.stdout.split()[:1] == [tree]


def commit_parents(commit: str) -> list[str]:
    return git("rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]


def linux_tested_path(path: str) -> bool:
    lowered = path.lower()
    return lowered.endswith(LINUX_TESTED_SUFFIXES) or lowered in LINUX_TESTED_PATHS or lowered.startswith(LINUX_TESTED_PREFIXES)


def merge_written_paths(commit: str) -> list[str] | None:
    """Paths a two-parent merge itself writes (conflict resolutions and other changes), None when Git cannot tell.

    `--remerge-diff` compares the merge with a fresh automatic merge of its
    parents, so what a parent already holds is not listed.
    """
    shown = git("show", "--no-show-signature", "-z", "--format=", "--name-only", "--no-renames", "--remerge-diff", commit, check=False)
    return _nul_paths(shown.stdout) if shown.returncode == 0 else None


def merge_conflicts(commit: str, parents: list[str]) -> list[str] | None:
    """The paths Git's automatic merge of a two-parent merge's parents leaves in conflict, None when Git cannot tell.

    ``--remerge-diff`` lists no path whose conflicted remerge already holds the
    first parent's version, such as a binary conflict or a modify/delete
    conflict, so a merge that keeps that version shows only here.
    """
    merged = git("merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", *parents, check=False)
    return _nul_paths(merged.stdout)[1:] if merged.returncode in (0, 1) and merged.stdout else None


def adds_code(commit: str) -> bool:
    """Whether `commit` writes Linux-tested code.

    A conflict-free merge writes none of its own, and any other two-parent
    merge is judged by what it writes itself; a merge Git cannot remerge, an
    octopus merge included, and any other commit by its first-parent diff.
    """
    parents = commit_parents(commit)
    if clean_merge(commit, parents):
        return False
    written = merge_written_paths(commit) if len(parents) == 2 else None
    return any(linux_tested_path(path) for path in (changed_paths(commit) if written is None else written))


def check_main_linux_tests(url: str, lines: list[str]) -> None:
    """Require a passing Linux `Test Agent Context` run for the code a main push adds.

    Local sessions do not run the unit tests (local-agent-baseline.md), and a
    test can fail on the Linux runner only. A main update that adds a commit
    changing code (`linux_tested_path`; a conflict-free merge adds nothing of
    its own, any other two-parent merge is judged by what `--remerge-diff`
    shows it writing) needs a
    successful dispatched run of `test-agent-context.yml` on the pushed head,
    or, when that head is a conflict-free merge of a commit with one already on
    main, on its first parent. The run tests every test (no `base`) or starts
    at a base that is an ancestor of the commit where the tested head leaves
    the remote main.
    """
    repository = push_github_repository(url)
    if repository is None:
        return
    updates = []
    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            raise GateError("Malformed pre-push ref update.")
        if parts[2] == "refs/heads/main" and not _is_zero(parts[1]) and parts[1] != parts[3]:
            updates.append((parts[1], parts[3]))
    if not updates:
        return
    identity = _load_sibling("repository_identity.py", "review_gate_repository_identity")
    if not identity.same_repository(repository, identity.AGENT_CONTEXT_REPOSITORY):
        return
    for local_sha, remote_sha in updates:
        excluded = [] if _is_zero(remote_sha) else [remote_sha]
        if not any(adds_code(commit) for commit in git("rev-list", local_sha, "--not", *excluded).stdout.split()):
            continue
        candidates = [local_sha]
        parents = commit_parents(local_sha)
        if excluded and clean_merge(local_sha, parents) and (
            git("merge-base", "--is-ancestor", parents[1], remote_sha, check=False).returncode == 0
        ):
            candidates.append(parents[0])
        if not any(linux_tests_cover(candidate, remote_sha) for candidate in candidates):
            raise GateError(
                f"Main head {local_sha[:12]} adds code that no passing Linux test run covers. Push the work branch, run "
                f"`gh workflow run {LINUX_TESTS_WORKFLOW} --ref <branch> -f base=$(git merge-base origin/main <branch>)`, "
                "wait for it in the background (`gh run watch <run id> --exit-status`), fix any failure in a new commit, "
                "then push the tested head, or a conflict-free merge of it with the remote main."
            )


def linux_tests_cover(candidate: str, remote_sha: str) -> bool:
    """Whether a successful Linux test run of `candidate` covers every commit it adds to `remote_sha`."""
    if _is_zero(remote_sha):
        fork = None
    else:
        completed = git("merge-base", candidate, remote_sha, check=False)
        fork = completed.stdout.strip() if completed.returncode == 0 else None
    for run in linux_test_runs(candidate):
        if run.get("head_sha") != candidate:
            continue
        base = tested_base(run)
        if base == "":
            return True
        if base and fork and git("merge-base", "--is-ancestor", base, fork, check=False).returncode == 0:
            return True
    return False


MAIN_PUSH_CHECKS = (
    ("signed-main check", "check_main_head_signature"),
    ("Linux-run check", "check_main_linux_tests"),
)


def main_push_checks() -> list[tuple[str, Callable[[str, list[str]], None]]]:
    """Every check the pre-push hook runs only on an update of Agent Context ``main``, in order, with its report name.

    The hook and ``git_state.py --push-preflight`` both run exactly these, so a check added to ``MAIN_PUSH_CHECKS``
    is replayed by the preflight without another edit. Functions are resolved when called, as the hook always did.
    """
    return [(name, globals()[function]) for name, function in MAIN_PUSH_CHECKS]


def check_push_leases(url: str, lines: list[str]) -> None:
    """Check leases for actual GitHub destination branches at either push-gate boundary."""
    repository = push_github_repository(url)
    if repository is None:
        return
    branches = set()
    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            raise GateError("Malformed pre-push ref update.")
        _, local_sha, remote_ref, remote_sha = parts
        if remote_ref.startswith("refs/heads/") and local_sha != remote_sha:
            branches.add(remote_ref.removeprefix("refs/heads/"))
    if not branches:
        return
    leases = _load_sibling("session_lease.py", "review_gate_session_lease")
    try:
        for branch in sorted(branches):
            leases.verify_push_owner(f"{repository}:{branch}")
    except leases.LeaseError as exc:
        raise GateError(str(exc)) from exc


def evaluate_push(remote: str, lines: list[str]) -> list[dict[str, object]]:
    """One decision per commit the push would add: its tier, its approval (None when missing), and the ref update."""
    decisions: list[dict[str, object]] = []
    seen: set[str] = set()
    for line in lines:
        parts = line.split()
        if len(parts) != 4 or _is_zero(parts[1]):
            continue
        for commit in commits_to_push(parts[1], parts[3], remote):
            if commit in seen:
                continue
            seen.add(commit)
            tier = commit_tier(commit)
            approval = None if tier == REVIEW_NONE else approval_of(commit, remote, record=True)
            decision = {"commit": commit, "tier": tier, "approval": approval, "localSha": parts[1], "remoteSha": parts[3]}
            if tier != REVIEW_NONE and approval is None:
                decision["losses"] = losses(commit, remote)
            decisions.append(decision)
    return decisions


LOSS_PATH_LIMIT = 50
LOSS_HISTORY_LIMIT = 20
# The loss lines are information, so one run spends at most this long on them: a batch of many commits would otherwise
# hold the brief or the refusal for minutes. The paths left out are counted in a line of their own.
LOSS_SECONDS = 20.0
_LOSS_SECONDS_SPENT = 0.0


def object_ids(specs: list[str]) -> list[str | None]:
    """The object each ``<revision>:<path>`` names: a blob's ID, ``<type>:<ID>`` for another object, None when absent."""
    if not specs:
        return []
    completed = _binary_git(
        ["git", "cat-file", "--batch-check=%(objectname) %(objecttype)"],
        input_data="".join(f"{spec}\n" for spec in specs).encode("utf-8"),
    )
    if completed.returncode != 0:
        raise GateError("git cat-file --batch-check failed.")
    found: list[str | None] = []
    for line in completed.stdout.decode("utf-8", "replace").splitlines():
        name, _, kind = line.rpartition(" ")
        found.append(None if kind in ("missing", "ambiguous") else name if kind == "blob" else f"{kind}:{name}")
    if len(found) != len(specs):
        raise GateError("git cat-file --batch-check answered an unexpected number of lines.")
    return found


def blob_bytes(blob: str) -> bytes:
    completed = _binary_git(["git", "cat-file", "blob", blob])
    if completed.returncode != 0:
        raise GateError(f"git cat-file blob {blob[:12]} failed.")
    return completed.stdout


def blob_id(content: bytes, like: str) -> str:
    """The object ID Git gives `content`, in the hash of the object ID `like`."""
    digest = hashlib.sha256 if len(like) == 64 else hashlib.sha1
    return digest(b"blob %d\0" % len(content) + content).hexdigest()


def merged_file(current: str, before: str, after: str) -> bytes | None:
    """What a clean ``git merge-file`` of the change `before` -> `after` into `current` gives, None on a conflict."""
    merged = _binary_git(["git", "merge-file", "--object-id", "-p", "-q", current, before, after])
    if 0 <= merged.returncode < 128:
        return merged.stdout if merged.returncode == 0 else None
    # A Git older than 2.43 has no --object-id; a binary file fails both ways.
    with tempfile.TemporaryDirectory() as directory:
        names = []
        for name, blob in (("current", current), ("before", before), ("after", after)):
            target = Path(directory) / name
            target.write_bytes(blob_bytes(blob))
            names.append(str(target))
        merged = _binary_git(["git", "merge-file", "-p", "-q", *names])
    return merged.stdout if merged.returncode == 0 else None


def change_kept(current: str | None, before: str | None, after: str | None) -> bool | None:
    """Whether a file whose object is `current` (None: absent) still holds the change from `before` to `after`.

    The file holds it when it is the version the change left, and lost it when
    it is the version from before. Otherwise Git merges the change into the
    file, as a cherry-pick of it would: when the merge is clean and leaves the
    file as it is, the change is there; when it alters the file, the change is
    missing. A conflict, a binary file, an absent side or an object that is not
    a file (a submodule, a directory) gives None.
    """
    if current == after:
        return True
    if current == before:
        return False
    sides = (current, before, after)
    if any(side is None or ":" in side for side in sides):
        return None
    merged = merged_file(current, before, after)
    return None if merged is None else blob_id(merged, current) == current


def unchecked(count: int) -> list[str]:
    return [f"{count} more path(s) were not checked"] if count > 0 else []


def default_branch_tips(remote: str) -> list[str]:
    """The commits of `remote`'s default-branch remote-tracking refs (of every remote when empty)."""
    patterns = [f"refs/remotes/{remote or '*'}/{name}" for name in ("HEAD", "main", "master")]
    return sorted(set(git("for-each-ref", "--format=%(objectname)", *patterns).stdout.split()))


def losses(commit: str, remote: str) -> list[str]:
    """What a commit would take away from a remote (of any remote when `remote` is empty), in the gate's words.

    Information only: what cannot be read is said, and never fails the brief or
    hides the refusal.
    """
    global _LOSS_SECONDS_SPENT
    started = time.monotonic()
    try:
        return _losses(commit, remote, started + LOSS_SECONDS - _LOSS_SECONDS_SPENT)
    except (GateError, OSError) as exc:
        return [f"what it takes away from the remote could not be read ({exc})"]
    finally:
        _LOSS_SECONDS_SPENT += time.monotonic() - started


def _losses(commit: str, remote: str, deadline: float) -> list[str]:
    """See ``losses``; no path is read once ``time.monotonic()`` passes `deadline`.

    A merge names each path it may drop another parent's change from and the
    newest commit of that side that changed it. Any other commit is compared
    with the changes that the remote's default branch (``default_branch_tips``)
    already holds among the last ``LOSS_HISTORY_LIMIT`` changes of each path in
    its history, a merge counting when it wrote the path itself: it names each
    path it deletes and the newest such change to it, and, for each path it
    keeps, every such change that its parent holds and it no longer does
    (``change_kept``), from the newest down to the first one it keeps: a revert,
    or a squash made by a soft reset onto a newer remote. Work only on another
    branch, or that the parent already lost, is not counted, and a commit the
    default branch already holds takes nothing away. Only the first
    ``LOSS_PATH_LIMIT`` paths are read, and none past the time a run spends on
    these lines (``LOSS_SECONDS``); a line says how many more there are.
    """
    parents = commit_parents(commit)
    paths = changed_paths(commit)
    if len(parents) > 1:
        dropped = merge_drops(commit, parents, paths)
        if dropped is None:
            return ["Git cannot remerge this merge, so what it drops from its other parents is unknown"]
        found = []
        for index, path in enumerate(dropped):
            if index == LOSS_PATH_LIMIT or time.monotonic() > deadline:
                return found + unchecked(len(dropped) - index)
            source = git("--literal-pathspecs", "rev-list", "-n", "1", *parents[1:], "--not", parents[0], "--", path).stdout.strip()
            found.append(f"may drop {path}, changed by {(source or parents[1])[:12]}")
        return found
    tips = default_branch_tips(remote)
    # A commit the default branch already holds takes nothing more away from it: its own branch's work is there too.
    if not parents or not tips or not git("rev-list", "-n", "1", commit, "--not", *tips).stdout.strip():
        return []
    found = []
    limit = str(LOSS_HISTORY_LIMIT)
    elsewhere = set(git("rev-list", parents[0], "--not", *tips).stdout.split())
    for position, path in enumerate(paths):
        if position == LOSS_PATH_LIMIT or time.monotonic() > deadline:
            return found + unchecked(len(paths) - position)
        # Default history simplification lists a merge only when it differs from every parent: when it wrote the path.
        history = git("--literal-pathspecs", "rev-list", "-n", limit, parents[0], "--", path).stdout.split()
        changes = [change for change in history if change not in elsewhere]
        if not changes:
            continue
        ids = object_ids([f"{commit}:{path}", f"{parents[0]}:{path}", *(f"{change}{suffix}:{path}" for change in changes for suffix in ("^", ""))])
        current, previous = ids[0], ids[1]
        if current is None or current.startswith("tree:"):
            # A deletion, or a file turned into a folder, shows whole in the commit's own diff; the line names what it takes.
            if previous is not None:
                found.append(f"deletes {path}, last changed on the remote by {changes[0][:12]}")
            continue
        for index, change in enumerate(changes):
            if time.monotonic() > deadline:
                return found + unchecked(len(paths) - position)
            before, after = ids[2 + 2 * index], ids[3 + 2 * index]
            kept = change_kept(current, before, after)
            if kept:
                break
            if kept is False and change_kept(previous, before, after):
                found.append(f"undoes {path} of {change[:12]}")
    return found


def missing_of(decisions: list[dict[str, object]]) -> list[dict[str, object]]:
    return [decision for decision in decisions if decision["tier"] != REVIEW_NONE and decision["approval"] is None]


def commits_to_push(local_sha: str, remote_sha: str, remote: str) -> list[str]:
    """Commits this ref update would add: exclude everything the remote already has."""
    arguments = ["rev-list", "--topo-order", "--reverse", local_sha, "--not"]
    if remote:
        arguments.append(f"--remotes={remote}")
    if not _is_zero(remote_sha) and git("cat-file", "-e", f"{remote_sha}^{{commit}}", check=False).returncode == 0:
        arguments.append(remote_sha)
    return git(*arguments).stdout.split()


def check_commit_messages(url: str, lines: list[str]) -> None:
    """Refuse a push to Agent Context that adds a commit whose message the ``commit-messages`` check of ``run_checks.py`` refuses.

    Both use ``validate_commit_message.message_findings``. Only commits that no remote-tracking ref and no old remote
    head already hold are judged, so history already on ``main`` is not; other destinations keep their checks, and a
    push that adds no such commit loads nothing.
    """
    repository = push_github_repository(url)
    if repository is None:
        return
    shas: list[str] = []
    for parts in (line.split() for line in lines):
        if len(parts) != 4 or _is_zero(parts[1]) or parts[1] == parts[3]:
            continue
        known = [] if _is_zero(parts[3]) or git("cat-file", "-e", f"{parts[3]}^{{commit}}", check=False).returncode else [parts[3]]
        for commit in git("rev-list", "--topo-order", "--reverse", parts[1], "--not", "--remotes", *known).stdout.split():
            if commit not in shas:
                shas.append(commit)
    if not shas:
        return
    identity = _load_sibling("repository_identity.py", "review_gate_repository_identity")
    if not identity.same_repository(repository, identity.AGENT_CONTEXT_REPOSITORY):
        return
    messages = _load_sibling("validate_commit_message.py", "review_gate_commit_messages")
    root = Path.cwd()
    try:
        # Batches keep each `git log` command line under the Windows length limit.
        commits = [commit for start in range(0, len(shas), 200) for commit in messages.read_commits(root, shas[start:start + 200], None)]
        for commit in commits:
            commit["paths"] = [] if len(commit["parents"]) > 1 else PATH_RULES.commit_paths(root, str(commit["sha"]))
    except (messages.CommitMessageError, PATH_RULES.ClassificationError) as exc:
        raise GateError(f"Cannot read the pushed commit messages: {exc}") from None
    errors, _ = messages.message_findings(commits, PATH_RULES.requires_review)
    if errors:
        details = "".join(
            f"\n  {str(entry['commit'])[:12]} {entry['subject']}" + "".join(f"\n    {error}" for error in entry["errors"])
            for entry in errors
        )
        raise GateError(
            f"{len(errors)} commit(s) fail the commit-messages check of run_checks.py, which Check Agent Context "
            f"runs; reword them before pushing:{details}"
        )


def sensitive_findings(commits: list[str]) -> list[dict[str, object]]:
    """Scan the lines each commit adds to its parent, or a merge to every parent; each finding names the commit, path, line, and rule."""
    if not commits:
        return []
    if not Path(__file__).resolve().with_name(SCANNER).is_file():
        raise GateError(f"{SCANNER} is missing next to the gate, so the pushed lines cannot be scanned.")
    scanner = _load_sibling(SCANNER, "review_gate_scanner")
    findings: list[dict[str, object]] = []
    for commit in commits:
        parents = git("rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]
        try:
            added = scanner.commit_added_lines(Path.cwd(), parents, commit)
        except scanner.ScanError as exc:
            raise GateError(str(exc)) from None
        findings.extend(
            {"commit": commit, **finding} for path, lines in sorted(added.items()) for finding in scanner.scan_lines(path, lines)
        )
    return findings


def sensitive_refusal(findings: list[dict[str, object]]) -> str:
    """Name the commit, path, line and rule of each finding, never the value."""
    shown = "; ".join(
        f"{str(finding['commit'])[:12]} {finding['path']}:{finding['line']} {finding['rule']}" for finding in findings[:MAX_SENSITIVE_SHOWN]
    )
    more = f" and {len(findings) - MAX_SENSITIVE_SHOWN} more" if len(findings) > MAX_SENSITIVE_SHOWN else ""
    return (
        f"{len(findings)} line(s) that the range adds match a credential or secret rule: {shown}{more}. "
        "The push preflight refuses to push such a commit, and a later commit that only removes a value does not clear it. "
        "Replace the value in the commit that adds it, with a placeholder such as `%PASSWORD%`, before any review."
    )


def read_bundle(path: Path, expected: str) -> list[tuple[str, bytes]]:
    """Return the files of the complete instruction bundle at `path` once it proves to have fingerprint `expected`."""
    data = path.read_bytes()
    first = data.find(b"\n===== BEGIN FILE ")
    header = data[: first if first >= 0 else len(data)].decode("utf-8", "replace")
    stated, count = BUNDLE_FINGERPRINT.search(header), BUNDLE_COUNT.search(header)
    if stated is None or count is None:
        raise GateError(f"{path} is not an instruction bundle: its header states no fingerprint or file count.")
    if stated.group(1) != expected:
        raise GateError(f"The bundle states fingerprint {stated.group(1)}, not {expected}.")
    if "- Delta since " in header or count.group(1) != count.group(2):
        raise GateError("The bundle holds only part of the resolved files; write a complete one without --known.")
    files: list[tuple[str, bytes]] = []
    offset = first
    while 0 <= offset < len(data):
        section = BUNDLE_SECTION.match(data, offset)
        if section is None:
            raise GateError(f"The bundle has an unreadable section at byte {offset}.")
        relative, size = section.group(1).decode("utf-8", "replace"), int(section.group(3))
        body = data[section.end() : section.end() + size]
        if len(body) != size or not hashlib.sha256(body).hexdigest().startswith(section.group(2).decode("ascii")):
            raise GateError(f"The bundle section of {relative} does not match its SHA-256 and size.")
        closing = b"" if body.endswith(b"\n") else b"\n"
        offset = section.end() + size
        if data[offset : offset + len(closing)] != closing:
            raise GateError(f"The bundle section of {relative} does not end where its size says.")
        files.append((relative, body))
        offset += len(closing)
    if len(files) != int(count.group(1)):
        raise GateError(f"The bundle holds {len(files)} sections, but its header announces {count.group(1)}.")
    resolver = _load_sibling("resolve_instruction_scope.py", "review_gate_resolver")
    pointers = resolver.parse_pointer_table(header)
    recomputed = "sha256:" + resolver.fingerprint_contents(files, pointers)[0]
    if recomputed != expected:
        raise GateError(f"The bundle sections fingerprint as {recomputed}, not {expected}.")
    if resolver.render_bundle(expected, files, len(files), None, pointers) != data:
        raise GateError("The bundle differs from the one the resolver writes for these files; write it again with the resolver.")
    return files


def repository_name(explicit: str | None) -> str:
    if explicit:
        return explicit
    match = GITHUB_REMOTE.search(git("remote", "get-url", "origin", check=False).stdout.strip())
    if match is None:
        raise GateError("The origin URL names no GitHub repository; pass --repository-name OWNER/REPOSITORY.")
    return match.group(1)


def optional_text(path: Path | None, default: str) -> str:
    text = path.read_text(encoding="utf-8-sig").strip() if path is not None else ""
    return text or default


def validation_text(path: Path | None, reason: str | None) -> str:
    """Return the author-reported validation, which the author pre-review gate makes mandatory.

    A file must exist and hold text; without one, a non-blank reason says why no check ran.
    """
    if path is None:
        reason = " ".join((reason or "").split())
        if not reason:
            raise GateError("--no-validation needs a reason that says why no check ran.")
        return f"- None run: {reason}"
    if not path.is_file():
        raise GateError(f"The validation file {path} does not exist.")
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        raise GateError(f"The validation file {path} is empty; give the check results or pass --no-validation <reason>.")
    return text


def same_repository(first: Path, second: Path) -> bool:
    """Whether two checkouts or worktrees share one Git common directory; a directory outside Git shares none."""
    directories = []
    for checkout in (first, second):
        completed = git("-C", str(checkout), "rev-parse", "--git-common-dir", check=False)
        common = completed.stdout.strip()
        if completed.returncode != 0 or not common:
            return False
        directories.append(os.path.normcase(str((checkout / common).resolve())))
    return directories[0] == directories[1]


def review_scope(commits: list[str], bundle: Path, context_supplied: bool) -> str:
    """Describe every reviewed first-parent diff, including paths absent at the range head."""
    paths: set[str] = set()
    added = deleted = 0
    binary = False
    inventory = []
    for commit in commits:
        parents = git("rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]
        base = parents[0] if parents else EMPTY_TREE
        fields = iter(_nul_paths(git("diff", "--no-ext-diff", "--name-status", "-z", "--find-renames", base, commit).stdout))
        inventory.append(f"- {commit}:")
        for status in fields:
            names = [next(fields)]
            if status.startswith(("R", "C")):
                names.append(next(fields))
            paths.update(names)
            inventory.append(f"  - {status}: " + " -> ".join(json.dumps(name, ensure_ascii=False) for name in names))
        if len(parents) > 1:
            dropped = merge_drops(commit, parents, changed_paths(commit))
            if dropped is None:
                inventory.append("  - Git cannot remerge this merge: compare it with every parent for dropped work.")
            for path in dropped or []:
                paths.add(path)
                inventory.append(
                    f"  - may drop {json.dumps(path, ensure_ascii=False)}: keeps the first parent's version, which may discard "
                    f"the change of {parents[1][:12]} (`git show --remerge-diff {commit[:12]}`, and its change since the merge base)"
                )
            if dropped is not None:
                # Its first-parent diff hides which side's lines a resolution kept: a hunk kept from one side only
                # shows there as the other side's change, or not at all.
                resolved = dict.fromkeys([*(merge_written_paths(commit) or []), *(merge_conflicts(commit, parents) or [])])
                for path in (path for path in resolved if path not in dropped):
                    inventory.append(
                        f"  - resolves {json.dumps(path, ensure_ascii=False)} itself: check with "
                        f"`git show --remerge-diff {commit[:12]}` that no side's lines are lost"
                    )
        elif parents:
            for loss in losses(commit, ""):
                inventory.append(f"  - {loss}: check that taking away work already on a remote is intended")
        for record in _nul_paths(git("diff", "--no-ext-diff", "--no-textconv", "--numstat", "-z", "--no-renames", base, commit).stdout):
            a, d, _ = record.split("\t", 2)
            if a == "-" or d == "-":
                binary = True
            else:
                added += int(a)
                deleted += int(d)
    size = f"{len(paths)} distinct paths; {added} added + {deleted} deleted lines"
    if binary:
        size += " (text only; total unknown because binary changes are present)"
    # The bundle has already been verified by read_bundle. Its header contains
    # the resolver's canonical section line table, not an author-written list.
    header = bundle.read_bytes().split(b"\n===== BEGIN FILE ", 1)[0].decode("utf-8")
    initial_paths = paths | {
        "docs/review-workflows.md",
        "docs/author-pre-review-gate.md",
        "docs/delegation-context.md",
    }
    references = [
        f"- {path}: bundle lines {first}-{last}"
        for first, last, path in re.findall(r"^\| (\d+)-(\d+) \| \x60(.+?)\x60 \|$", header, re.MULTILINE)
        if path in initial_paths
    ]
    return "\n".join([
        f"First-parent diff inventory ({size}; line totals count renames as deletion/addition conservatively):",
        *inventory,
        "",
        "Initial verified bundle section references (not exhaustive):",
        *(references or ["- No matching initial sections; use the bundle section table."]),
        "",
        "Use the applicable section references in Additional context and widen for missing rules or evidence."
        if context_supplied else
        "No scoped context supplied; establish full applicable coverage from the verified bundle and its on-demand rules.",
    ])


def build_brief(args: argparse.Namespace) -> tuple[str, dict[str, object]]:
    """Return the filled review brief for the range and a summary of what it covers."""
    root = Path(git("rev-parse", "--show-toplevel").stdout.strip())
    if args.range and (args.base or args.head):
        raise GateError("Give either --range or --base [--head], not both.")
    if args.range:
        base, head = split_range(args.range)
    elif args.base:
        base, head = resolve_commit(args.base), resolve_commit(args.head or "HEAD")
    else:
        raise GateError("Name the commits to review with --range BASE..HEAD or --base BASE [--head HEAD].")
    if args.exclude_remote_defaults and args.output is None:
        raise GateError("--exclude-remote-defaults requires a saved brief via --output.")
    commits = range_commits(base, head, exclude_remote_defaults=args.exclude_remote_defaults)
    tiers = {commit: commit_tier(commit) for commit in commits}
    reviewed = [commit for commit in commits if tiers[commit] != REVIEW_NONE]
    if not reviewed:
        raise GateError(f"No commit of {base[:12]}..{head[:12]} changes a path outside logs/**, so none needs a review.")
    # The bundle files and the run-scoped plan belong to Agent Context. A range in
    # Agent Context, even in another worktree, holds their newest copies; a range in
    # another repository holds none of them, so they are read from this script's checkout.
    in_agent_context = same_repository(root, AGENT_CONTEXT_ROOT)
    if in_agent_context:
        flagged = sensitive_findings(range_commits(base, head, exclude_remote_defaults=True))
        if flagged:
            raise GateError(sensitive_refusal(flagged))
    files_root = root if in_agent_context else AGENT_CONTEXT_ROOT
    plan = args.plan
    if plan is not None:
        # A plan of the evidence repository is read in a synchronized snapshot or a clone of it.
        logs_root = args.logs_root or os.environ.get(LOGS_ROOT_VARIABLE)
        plan_root = Path(logs_root) if logs_root else files_root
        if not (plan_root / plan).is_file():
            raise GateError(f"The plan {plan} is not a file of {plan_root}.")
        if logs_root or not in_agent_context:
            plan = str((plan_root / plan).resolve())
    files = read_bundle(args.bundle, args.fingerprint)
    canonical_bytes = _load_sibling("resolve_instruction_scope.py", "review_gate_resolver").canonical_bytes
    changed = [
        relative
        for relative, body in files
        if not (files_root / relative).is_file() or canonical_bytes((files_root / relative).read_bytes()) != body
    ]
    range_paths = set(_nul_paths(git("diff", "-z", "--name-only", "--no-renames", base, head).stdout)) if in_agent_context else set()
    in_range = [relative for relative in changed if relative in range_paths]
    outside = [relative for relative in changed if relative not in range_paths]
    comparison = "the checkout" if in_agent_context else "that Agent Context checkout"
    sentences = [] if in_agent_context else [
        "The range is in another repository, so it changes no bundle file. "
        f"The bundle was compared with the Agent Context checkout `{AGENT_CONTEXT_ROOT}`."
    ]
    if in_range:
        sentences.append(
            f"The range changes these bundle files: {', '.join(f'`{path}`' for path in in_range)}. "
            "Apply the bundle copies as governance and review the new copies as part of the change."
        )
    if outside:
        sentences.append(
            f"These bundle files differ in {comparison} although the range does not change them, so the bundle predates them: "
            f"{', '.join(f'`{path}`' for path in outside)}. Apply the bundle copies and name any finding that the newer copies would change."
        )
    if not changed:
        sentences.append(f"Every bundle file matches {comparison}.")
    status = " ".join(sentences)
    review_tier = REVIEW_FULL if REVIEW_FULL in (tiers[commit] for commit in reviewed) else REVIEW_LIGHT
    supplied_context = optional_text(args.context_file, "None.")
    context = supplied_context
    if review_tier == REVIEW_LIGHT:
        checklist = "\n".join(LIGHT_REVIEW_CHECKLIST)
        context = checklist if context == "None." else f"{checklist}\n\n{context}"
    values = {
        "repository": repository_name(args.repository_name),
        "checkout": str(root),
        "range": f"{base}..{head}",
        "commits": "\n".join(f"  - `{commit}` {git('log', '--no-show-signature', '--encoding=UTF-8', '-1', '--format=%s', commit).stdout.strip()}" for commit in reviewed),
        "plan": plan or "none",
        "objective": args.objective,
        "bundle": str(args.bundle.resolve()),
        "fingerprint": args.fingerprint,
        "bundle_status": status,
        "scope": review_scope(reviewed, args.bundle, supplied_context != "None."),
        "context": context,
        "validation": validation_text(args.validation_file, args.no_validation),
    }
    values["patches"], patch_dir, patch_paths, patches_left_out = write_patches(args.output, root, base, head, reviewed)
    _, separator, body = TEMPLATE.read_text(encoding="utf-8").partition("\n---\n")
    if not separator:
        raise GateError(f"{TEMPLATE.name} has no '---' line before the brief.")
    try:
        text = string.Template(body.lstrip("\n")).substitute(values)
    except (KeyError, ValueError) as exc:
        raise GateError(f"{TEMPLATE.name} holds an unknown or malformed value: {exc}") from None
    summary = {
        "commits": reviewed,
        "range": f"{base}..{head}",
        # The review the range needs: `light` allows a checklist review or a cheaper model.
        "reviewTier": review_tier,
        "commitTiers": {commit: tiers[commit] for commit in reviewed},
        "skippedLogOnly": len(commits) - len(reviewed),
        "bundleFiles": len(files),
        "bundleCheckout": str(files_root),
        "changedInRange": in_range,
        "changedOutsideRange": outside,
        # Only the folder and a count: the brief lists every file, and a long summary may be cut where it is shown.
        "patchFolder": patch_dir,
        "patchFiles": len(patch_paths),
        "patchesLeftOut": patches_left_out,
    }
    selection = json.dumps({"range": summary["range"], "commits": commits}, separators=(",", ":"))
    text = f"{text.rstrip()}\n\n{SELECTION_PREFIX}{selection} -->\n"
    return text, summary


def patch_folder(output: Path, checkout: Path) -> Path:
    """Return the folder that holds the patch files of a brief saved at `output`.

    A folder inside the range's checkout or this script's Agent Context checkout is refused unless Git ignores it,
    so no patch file can be committed.
    """
    folder = (output.parent / f"{output.stem}.patches").resolve()
    for root in dict.fromkeys((checkout.resolve(), AGENT_CONTEXT_ROOT)):
        try:
            inside = os.path.normcase(os.path.commonpath([str(folder), str(root)])) == os.path.normcase(str(root))
        except ValueError:
            inside = False
        if not inside:
            continue
        probe = Path(os.path.relpath(folder, root), "probe.patch").as_posix()
        if git("-C", str(root), "check-ignore", "-q", probe, check=False).returncode != 0:
            raise GateError(
                f"The patch files of the brief would go to {folder}, inside the checkout {root} where Git does not "
                "ignore them; save the brief with --output outside the checkout or in an ignored folder."
            )
    return folder


def _patch_lines(content: bytes) -> list[bytes]:
    lines = content.split(b"\n")
    tail = lines.pop()
    return [line + b"\n" for line in lines] + ([tail] if tail else [])


def _fits(lines: list[bytes]) -> bool:
    return len(lines) <= PATCH_PART_LINES and sum(map(len, lines)) <= PATCH_PART_BYTES


def _patch_blocks(lines: list[bytes], markers: tuple[tuple[bytes, ...], ...]) -> list[list[bytes]]:
    """Cut lines into blocks that fit one part: at the first marker's lines, then the next, then line by line."""
    if _fits(lines):
        return [lines]
    if markers:
        groups: list[list[bytes]] = [[]]
        for line in lines:
            if line.startswith(markers[0]) and groups[-1]:
                groups.append([])
            groups[-1].append(line)
        if len(groups) > 1:
            return [block for group in groups for block in _patch_blocks(group, markers[1:])]
        return _patch_blocks(lines, markers[1:])
    return [[line] for line in lines]


def split_patch(content: bytes) -> list[bytes]:
    """Split a patch into parts of at most PATCH_PART_LINES lines and PATCH_PART_BYTES bytes.

    Cuts fall between files, then between hunks, then between lines; the parts joined give the patch back.
    Only a single line longer than the byte limit makes a part larger.
    """
    parts: list[list[bytes]] = []
    for block in _patch_blocks(_patch_lines(content), PATCH_MARKERS):
        if parts and _fits(parts[-1] + block):
            parts[-1].extend(block)
        else:
            parts.append(list(block))
    return [b"".join(part) for part in parts] or [b""]


def write_patches(output: Path | None, checkout: Path, base: str, head: str, commits: list[str]) -> tuple[str, str | None, list[str], list[str]]:
    """Write the patch files of a saved brief; return the brief's Patches text, the folder, the paths and what is left out.

    Each reviewed commit gets what `git show` prints for it (the combined diff of a merge), and the range gets
    `git diff <base> <head>`. Every patch is generated before any file changes; a rewrite then removes the folder's
    earlier files of these generated names, no other file, so a failed Git command leaves the earlier files whole.
    """
    if output is None:
        return (
            "None written: the brief was printed, not saved with `--output`. "
            "A reviewer without a shell asks the parent for the diff of each listed commit.",
            None, [], [],
        )
    folder = patch_folder(output, checkout)
    width = max(2, len(str(len(commits))))
    sources = []
    merges = False
    for index, commit in enumerate(commits, 1):
        merge = len(commit_parents(commit)) > 1
        merges = merges or merge
        command = [*PATCH_CONFIG, "show", *PATCH_SHOW_OPTIONS, *PATCH_OPTIONS, "--format=fuller", "--stat", "--patch", *(["--cc"] if merge else []), commit]
        label = f"`{commit[:12]}`" + (" merge, combined diff" if merge else "")
        sources.append((f"{index:0{width}d}-{commit[:12]}{'-merge' if merge else ''}", label, command))
    whole = f"whole change `{base[:12]}..{head[:12]}`, the net diff, which also holds any commit of the range not listed above"
    sources.append(("whole-change", whole, [*PATCH_CONFIG, "diff", *PATCH_OPTIONS, "--stat", "--patch", base, head]))
    lines = [
        f"Read these files of `{folder}` instead of running Git: each holds exactly what the command named after it prints, "
        f"split into parts of at most {PATCH_PART_LINES} lines and {PATCH_PART_BYTES} bytes, cut between files, hunks or lines. "
        "The commands are quoted for a POSIX shell, which Git Bash, zsh and PowerShell read and cmd.exe does not."
        + (
            " A merge's combined diff leaves out what the merge took whole from one parent and is empty for a clean merge: "
            "check its paths in Review scope against the whole change."
            if merges else ""
        ),
    ]
    paths: list[str] = []
    pending: list[tuple[Path, bytes]] = []
    left_out: list[str] = []
    notes: list[str] = []
    total = 0
    for stem, label, command in sources:
        shown = shlex.join(["git", *command])
        try:
            completed = COMMAND_HELPERS.run_bounded(["git", *command], binary=True, env=patch_environment())
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GateError(f"{shown} failed: {exc}") from exc
        if completed.returncode != 0:
            raise GateError(f"{shown} failed: {completed.stderr.decode('utf-8', 'replace').strip()}")
        content = completed.stdout
        if total + len(content) > PATCH_TOTAL_BYTES:
            left_out.append(shown)
            notes.append(f"- Left out: {label} (`{shown}`, {len(content)} bytes), past the {PATCH_TOTAL_BYTES}-byte total of patch files.")
            continue
        total += len(content)
        parts = split_patch(content)
        names = [f"{stem}.patch"] if len(parts) == 1 else [f"{stem}.part-{number:02d}-of-{len(parts):02d}.patch" for number in range(1, len(parts) + 1)]
        entries = []
        for name, part in zip(names, parts):
            path = folder / name
            pending.append((path, part))
            paths.append(str(path))
            entries.append(f"`{path}` ({len(_patch_lines(part))} lines)")
        if len(entries) == 1:
            lines.append(f"- {label} (`{shown}`): {entries[0]}")
        else:
            lines.append(f"- {label} (`{shown}`), {len(entries)} parts:")
            lines.extend(f"  - {entry}" for entry in entries)
        patch_lines = _patch_lines(content)
        if any(BINARY_PATCH_LINE.match(line) for line in patch_lines):
            notes.append(f"- Left out: the binary changes of {label}, which Git shows only as a `Binary files … differ` line.")
        if any(len(line) > PATCH_LONG_LINE for line in patch_lines):
            notes.append(
                f"- {label} holds lines longer than {PATCH_LONG_LINE} characters, which a reader may cut: "
                "read those files at the reviewed commit."
            )
    folder.mkdir(parents=True, exist_ok=True)
    for stale in folder.glob("*.patch"):
        if stale.is_file() and GENERATED_PATCH.fullmatch(stale.name):
            stale.unlink()
    for path, part in pending:
        path.write_bytes(part)
    lines.extend(notes or ["- Nothing is left out."])
    return "\n".join(lines), str(folder), paths, left_out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    approve_parser = commands.add_parser("approve", help="Record an APPROVE verdict for one commit or a reviewed range.")
    approve_parser.add_argument("commit", nargs="?", help="The one approved commit (or use --range)")
    approve_parser.add_argument("--range", help="BASE..HEAD: record the verdict for every commit of the range that needs a review")
    approve_parser.add_argument("--verdict-file", type=Path, required=True)
    approve_parser.add_argument("--reviewer", required=True)
    approve_parser.add_argument(
        "--review", choices=(REVIEW_FULL, REVIEW_LIGHT), default=REVIEW_FULL,
        help="The review done: full (default), or light (checklist or cheaper model), refused for a commit that needs the full review",
    )

    approve_parser.add_argument("--brief-sha256", help="Exact generated brief SHA-256, for recoverable range approvals")
    approve_parser.add_argument("--brief-file", type=Path, help="Exact saved brief for a filtered range approval")

    reconcile_parser = commands.add_parser("reconcile", help="Read back an exact direct range approval without deriving or writing records.")
    reconcile_parser.add_argument("--range", required=True)
    reconcile_parser.add_argument("--verdict-sha256", required=True)
    reconcile_parser.add_argument("--brief-sha256", required=True)
    reconcile_parser.add_argument("--brief-file", type=Path, help="Exact saved brief used to approve a filtered range")
    reconcile_parser.add_argument("--reviewer", required=True)
    reconcile_parser.add_argument("--review", choices=(REVIEW_FULL, REVIEW_LIGHT), required=True)

    status_parser = commands.add_parser("status", help="Show whether a commit needs and has an approval.")
    status_parser.add_argument("commit")

    push_parser = commands.add_parser("check-push", help="pre-push hook entry point (reads refs on stdin).")
    push_parser.add_argument("remote", nargs="?", default="")
    push_parser.add_argument("url", nargs="?", default="")

    brief_parser = commands.add_parser("brief", help="Fill the independent review brief for a range after checking the bundle.")
    brief_parser.add_argument("--range", help="BASE..HEAD, the commits to review (instead of --base and --head)")
    brief_parser.add_argument("--base", help="Commit before the commits to review")
    brief_parser.add_argument("--head", help="Last commit to review with --base (default: HEAD)")
    brief_parser.add_argument("--objective", required=True, help="What the change is meant to do, in one or two sentences")
    brief_parser.add_argument("--bundle", type=Path, required=True, help="Complete instruction bundle the reviewer reads")
    brief_parser.add_argument("--fingerprint", required=True, help="Expected fingerprint, sha256:<hex>")
    brief_parser.add_argument("--plan", help="Run-scoped plan, relative to --logs-root when given, else to the checkout of the range, or to this script's Agent Context checkout for another repository")
    brief_parser.add_argument("--logs-root", help=f"Directory holding the plan of the evidence repository (default: ${LOGS_ROOT_VARIABLE})")
    brief_parser.add_argument("--context-file", type=Path, help="Applicable bundle section paths and line ranges, affected contracts, and other scoped review context")
    validation = brief_parser.add_mutually_exclusive_group(required=True)
    validation.add_argument("--validation-file", type=Path, help="Author-reported validation, one '- command: result' line each")
    validation.add_argument("--no-validation", metavar="REASON", help="Why no check ran, when no validation file exists")
    brief_parser.add_argument("--repository-name", help="OWNER/REPOSITORY (default: read from the origin URL)")
    brief_parser.add_argument("--output", type=Path, help="Write the brief here, its patch files into <name>.patches next to it (outside the checkout), and print a JSON summary instead")
    brief_parser.add_argument(
        "--exclude-remote-defaults", action="store_true",
        help="Exclude current remote default-branch history; pass the saved brief to approve and reconcile",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    global _LOSS_SECONDS_SPENT
    _LOSS_SECONDS_SPENT = 0.0
    # A push sends the original objects: no Git command of this process or its sibling modules applies `refs/replace`.
    os.environ["GIT_NO_REPLACE_OBJECTS"] = "1"
    with kept_answers():
        return run_command(argv)


def run_command(argv: list[str] | None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "approve":
            if (args.commit is None) == (args.range is None):
                raise GateError("Name exactly one commit or one --range BASE..HEAD to approve.")
            if (args.brief_sha256 is not None or args.brief_file is not None) and not args.range:
                raise GateError("--brief-sha256 and --brief-file require --range.")
            if args.range:
                records = approve_range(args.range, args.verdict_file, args.reviewer, args.review, args.brief_sha256, args.brief_file)
                print(json.dumps({"range": args.range, "review": args.review, "records": records}, indent=2))
            else:
                print(json.dumps(approve(args.commit, args.verdict_file, args.reviewer, args.review), indent=2))
            return 0
        if args.command == "reconcile":
            result = reconcile_range(args.range, args.verdict_sha256, args.reviewer, args.review, args.brief_sha256, args.brief_file)
            print(json.dumps(result, indent=2))
            return {"matched": 0, "absent": 3, "uncertain": 1}[str(result["decision"])]
        if args.command == "status":
            sha = resolve_commit(args.commit)
            tier = commit_tier(sha)
            approval = None if tier == REVIEW_NONE else approval_of(sha)
            print(json.dumps({
                "commit": sha,
                "requiresApproval": tier != REVIEW_NONE,
                "tier": tier,
                "decision": "not-required" if tier == REVIEW_NONE else decision_text(approval),
                "approval": approval,
            }, indent=2))
            return 0 if approval is not None or tier == REVIEW_NONE else 3
        if args.command == "brief":
            text, summary = build_brief(args)
            if args.output is None:
                sys.stdout.buffer.write(text.encode("utf-8"))
                return 0
            content = text.encode("utf-8")
            args.output.write_bytes(content)
            digest = hashlib.sha256(content).hexdigest()
            print(json.dumps({"output": str(args.output), "briefSha256": digest, **summary}, indent=2))
            return 0
        updates = sys.stdin.read().splitlines()
        check_ref_updates(updates)
        check_push_leases(args.url, updates)
        check_commit_messages(args.url, updates)
        for _name, check in main_push_checks():
            check(args.url, updates)
        decisions = evaluate_push(args.remote, updates)
        result = report_push(decisions)
        if result == 0:
            check_push_leases(args.url, updates)
        return result
    except (GateError, OSError) as exc:
        print(f"Agent Context {'review brief' if args.command == 'brief' else 'push gate'}: {exc}", file=sys.stderr)
        return 1


def report_push(decisions: list[dict[str, object]]) -> int:
    """Print each reviewed commit's tier and approval; on a refusal, the exact review each missing commit needs."""
    missing = missing_of(decisions)
    for decision in decisions:
        if decision["tier"] != REVIEW_NONE and decision["approval"] is not None:
            print(
                f"Agent Context push gate: {str(decision['commit'])[:12]} tier {decision['tier']}: "
                f"{decision_text(decision['approval'])}",
                file=sys.stderr,
            )
    if not missing:
        return 0
    print(
        f"Agent Context push gate: {len(missing)} commit(s) change files outside logs/** "
        "without a recorded independent review approval:",
        file=sys.stderr,
    )
    for decision in missing:
        commit = str(decision["commit"])
        subject = git("log", "--no-show-signature", "--encoding=UTF-8", "-1", "--format=%s", commit).stdout.strip()
        needed = "a full independent review" if decision["tier"] == REVIEW_FULL else "a light (checklist) review or a full one"
        print(
            f"  {commit[:12]} {subject}\n    tier {decision['tier']}: needs {needed}; "
            "no approval by SHA, tree or patch-id, and not a trivial merge of approved work",
            file=sys.stderr,
        )
        for loss in decision.get("losses", []):
            print(f"    {loss}", file=sys.stderr)
    light = all(decision["tier"] == REVIEW_LIGHT for decision in missing)
    review = " --review light" if light else ""
    updates = sorted({(str(decision["remoteSha"]), str(decision["localSha"])) for decision in missing})
    ranges = [f"{remote_sha[:12]}..{local_sha[:12]}" for remote_sha, local_sha in updates if not _is_zero(remote_sha)]
    if ranges and len(ranges) == len(updates):
        commands = "\n".join(
            f"  python scripts/review_approval.py approve --range {pushed} --verdict-file <verdict.txt> --reviewer <name>{review}"
            for pushed in ranges
        )
        brief = f"brief --range {ranges[0]}"
    else:
        commands = f"  python scripts/review_approval.py approve <commit> --verdict-file <verdict.txt> --reviewer <name>{review}"
        brief = "brief --base <commit before the range>"
    print(
        f"Brief one independent reviewer for the pushed range (review_approval.py {brief} ...), then record its verdict once:\n"
        f"{commands}",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
