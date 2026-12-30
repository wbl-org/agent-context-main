#!/usr/bin/env python3
"""Report the complete Git state of one checkout as compact JSON in a single call.

The report replaces the usual sequence of ``git fetch``, ``git status``,
``git rev-parse``, and ``git log`` calls before a commit or push: branch and
HEAD, the reference the branch is compared with, ahead and behind commits,
working-tree changes by kind, and any operation in progress. When the
repository carries ``scripts/review_approval.py`` (the Agent Context pre-push
gate), each commit to push also carries its approval state; that script is
executed as the repository's own hook would execute it.

``staleRefLocks`` lists each lock file under the refs of the shared Git
directory that is older than ``STALE_LOCK_SECONDS``, with its age. Git holds
such a lock for a moment only, so an old one was left by a process that ended
early, and every fetch that updates its ref fails until it is gone. The script
never removes it. Each entry also gives the number of Git processes running on
the machine (``gitProcesses``, null when unknown), what the session does with
the lock (``action``: ``report`` or ``remove``) and the line its final report
gives (``reportLine``), as ``docs/stale-ref-locks.md`` says; ``rule`` is that
document's path, the only place a session learns the rule.

``--push-preflight`` fetches first and adds ``pushPreflight``: ``ready`` and
the ``blockers`` that would stop or spoil a push of HEAD to the comparison
reference, namely a failed fetch or no comparison reference, a branch behind
it, nothing to push, an operation in progress or conflicts, a pre-push gate
that ``core.hooksPath`` does not activate, missing approvals, the refusals the
gate's checks of the ref update would give a push of HEAD to ``--push-to``, else
to the current branch (or a new branch from a detached HEAD): an update that is
not a fast-forward of that branch's tip (``check_ref_updates``; the tip the
remote's fetch URL advertises after a successful fetch, else the remote-tracking
ref; a push URL that differs is not read, and the hook checks it at the push),
a live lease or delegated reservation of that branch that the session in
``AGENT_CONTEXT_SESSION_ID`` (with ``AGENT_CONTEXT_RUN_ID`` in a delegated run)
does not own (``check_push_leases``; ``leaseSession`` gives the session checked,
null when the variable is unset, so run the preflight with the push's session
and run) and a
refused commit message (``check_commit_messages``), the refusal the
gate's main-push checks (``main_push_checks()``: the signed-main and Linux-run
checks) would give a push of HEAD to ``main`` of ``--remote`` (``--push-to
main``, or HEAD on ``main`` without ``--push-to``), credential or
secret findings in the lines the commits to push add (``sensitiveFindings``,
from a gate that scans them), and the findings of the repository's own
``scripts/check_authoring_rules.py`` on the lines HEAD adds to its merge base
with the comparison reference (``authoringFindings``, null without that
script or without a commit to push), such as a comment or a docstring in a test file; a checker that
fails is a blocker too.

``--expected-identity <name>`` adds ``identity``: the configured ``user.name``,
the effective author and committer names from ``git var``, the number of
commits ahead of the comparison reference that were checked
(``commitsChecked``, null when no comparison reference resolves, so that
``matches`` then covers only the effective names, or when Git cannot list or
decode those commits, which ``error`` then explains and which makes ``matches``
false), and every such commit whose author or committer name differs from
``<name>`` or an official historical identity; with ``--push-preflight`` a
mismatch or an ``error`` is also a blocker.

``--github`` adds ``github``, read with the GitHub CLI from the checkout: the
pull request of the current branch (state, draft, review decision,
mergeability, whether its head is HEAD, and its checks by outcome with the
failing names; null when the branch has none), the open pull requests the
authenticated user authored in the repository, and the workflow runs of HEAD
with their conclusions. A GitHub CLI failure is reported in the JSON, not as an
error.

Exit status: 0 when the report was produced, the push is ready with
``--push-preflight``, and no identity differs with ``--expected-identity``; 1
when the push is not ready or an identity differs; 2 when the path is not a Git
checkout, Git fails, or the repository's gate cannot be loaded, fails while
reading approvals (its ``GateError`` included), or fails while scanning,
running a check of the ref update or a check of a main push with
anything but its own ``GateError``, which is
a push blocker instead; argparse exits 2 too on a ``--push-to`` that is not a
branch name, or one given without ``--push-preflight``. A failed
fetch is reported in the JSON, not as an error. A fetch never prompts for
credentials, and one still running after ``FETCH_TIMEOUT_SECONDS`` fails.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import ModuleType
from urllib.parse import urlsplit

sys.dont_write_bytecode = True

from github_api import ApiError, gh_process  # noqa: E402
from repository_identity import AGENT_CONTEXT_REPOSITORY, same_repository  # noqa: E402
from review_approval import push_github_repository  # noqa: E402
from script_helpers import NETWORK_GIT_TIMEOUT_SECONDS, is_untracked_worktree_path, run_bounded, run_git, run_network_git  # noqa: E402

HOOKS_PATH = "setup/git-hooks"
# The session the gate's lease check attributes a push to (`session_lease.PUSH_SESSION_VARIABLE`).
LEASE_SESSION_VARIABLE = "AGENT_CONTEXT_SESSION_ID"
AUTHORING_CHECKER = "check_authoring_rules.py"
FETCH_TIMEOUT_SECONDS = NETWORK_GIT_TIMEOUT_SECONDS
STALE_LOCK_SECONDS = 600
# The age from which a session removes a stale ref lock itself, when no Git process runs (docs/stale-ref-locks.md);
# None would leave every lock to the user.
LOCK_REMOVAL_MIN_AGE_SECONDS: int | None = 24 * 3600
LOCK_RULE = Path(__file__).resolve().parent.parent / "docs" / "stale-ref-locks.md"

OPERATION_MARKERS = (
    ("rebase", "rebase-merge"),
    ("rebase", "rebase-apply"),
    ("merge", "MERGE_HEAD"),
    ("cherry-pick", "CHERRY_PICK_HEAD"),
    ("revert", "REVERT_HEAD"),
    ("bisect", "BISECT_LOG"),
)


class StateError(RuntimeError):
    """Raised when the checkout cannot be inspected."""


def git(repository: Path, *arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    completed = run_git(repository, *arguments, error=StateError, check=False)
    if check and completed.returncode != 0:
        detail = completed.stderr.strip() or "no error output"
        raise StateError(f"git {' '.join(arguments)} failed with exit code {completed.returncode}: {detail}")
    return completed


def fetch_remote(repository: Path, remote: str) -> str | None:
    """Fetch ``remote`` without prompting for credentials (``run_network_git``); return why it failed, or None."""
    try:
        code, _, message = run_network_git(repository, "fetch", "--quiet", remote)
    except subprocess.TimeoutExpired:
        return f"git fetch timed out after {FETCH_TIMEOUT_SECONDS} seconds"
    return None if code == 0 else message.strip() or f"git fetch exited with {code}"


def running_git_processes() -> int | None:
    """The number of Git processes on this machine, or None when they cannot be listed.

    A process's working directory cannot be read portably, so every Git process counts as one that may run in the
    repository.
    """
    command = ["tasklist", "/FO", "CSV", "/NH"] if os.name == "nt" else ["ps", "-A", "-o", "comm="]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    names = [line.split('","')[0].strip('"') if os.name == "nt" else Path(line.strip()).name for line in completed.stdout.splitlines()]
    return sum(1 for name in names if re.fullmatch(r"git(?:-[\w.-]+)?(?:\.exe)?", name, re.I))


def lock_action(age_seconds: float, git_processes: int | None) -> str:
    """``remove`` when the rule of ``docs/stale-ref-locks.md`` lets the session remove the lock, else ``report``."""
    return "report" if kept_reason(age_seconds, git_processes) else "remove"


def kept_reason(age_seconds: float, git_processes: int | None) -> str | None:
    """Why the rule of ``docs/stale-ref-locks.md`` keeps the session from removing the lock, or None when it may."""
    if LOCK_REMOVAL_MIN_AGE_SECONDS is None:
        return "the rule leaves every removal to the user"
    if age_seconds < LOCK_REMOVAL_MIN_AGE_SECONDS:
        return f"younger than {readable_age(LOCK_REMOVAL_MIN_AGE_SECONDS)}"
    if git_processes is None:
        return "the running Git processes could not be listed"
    if git_processes:
        return f"{git_processes} Git process(es) running"
    return None


def readable_age(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 120:
        return f"{minutes} minutes"
    return f"{minutes // 60} hours" if minutes < 48 * 60 else f"{minutes // (24 * 60)} days"


def stale_ref_locks(repository: Path) -> list[dict[str, object]]:
    """List the lock files under the refs, and of ``packed-refs``, that are older than ``STALE_LOCK_SECONDS``.

    Each entry says what the session does with it (``action``) and the line its final report gives (``reportLine``).
    """
    common = repository / git(repository, "rev-parse", "--git-common-dir").stdout.strip()
    candidates = [common / "packed-refs.lock"]
    for directory, _, names in os.walk(common / "refs"):
        candidates.extend(Path(directory, name) for name in names if name.endswith(".lock"))
    locks = []
    processes: int | None = None
    for path in candidates:
        try:
            age = time.time() - path.stat().st_mtime
        except OSError:
            continue
        if age < STALE_LOCK_SECONDS:
            continue
        if not locks:
            processes = running_git_processes()
        kept, action = kept_reason(age, processes), lock_action(age, processes)
        where = f"{path}, {readable_age(age)} old"
        if LOCK_REMOVAL_MIN_AGE_SECONDS is None:
            line = f"Stale ref lock {where}, left in place: the user decides whether to remove it"
        else:
            limit = readable_age(LOCK_REMOVAL_MIN_AGE_SECONDS)
            line = (f"Stale ref lock {where}, left in place ({kept}): the user removes it, or a later session does "
                    f"once it is {limit} old with no Git process running" if kept
                    else f"Removed the stale ref lock {where}: older than {limit}, no Git process ran")
        locks.append({"path": str(path), "ageMinutes": int(age // 60), "gitProcesses": processes, "action": action,
                      "reportLine": line, "rule": str(LOCK_RULE)})
    return locks


def parse_status(output: str) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Split ``git status --porcelain=v2 --branch -z`` into branch headers and changes.

    A path appears under ``staged`` and ``unstaged`` when both the index and the
    working tree differ from HEAD.
    """
    headers: dict[str, str] = {}
    changes: dict[str, list[str]] = {"staged": [], "unstaged": [], "untracked": [], "conflicted": []}
    entries = output.split("\0")
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if not entry:
            continue
        if entry.startswith("# "):
            key, _, value = entry[2:].partition(" ")
            headers[key] = value
        elif entry.startswith("? "):
            changes["untracked"].append(entry[2:])
        elif entry.startswith("u "):
            changes["conflicted"].append(entry.split(" ", 10)[10])
        elif entry.startswith(("1 ", "2 ")):
            renamed = entry.startswith("2 ")
            fields = entry.split(" ", 9 if renamed else 8)
            path = fields[-1]
            if renamed:
                # A rename or copy entry is followed by its original path.
                index += 1
            staged, unstaged = fields[1][0], fields[1][1]
            if staged != ".":
                changes["staged"].append(path)
            if unstaged != ".":
                changes["unstaged"].append(path)
    return headers, changes


def resolve_base(repository: Path, explicit: str | None, upstream: str | None, remote: str) -> str | None:
    """Pick the comparison reference: explicit, then upstream, then ``<remote>/HEAD``."""
    if explicit:
        return explicit
    if upstream:
        return upstream
    default = git(repository, "symbolic-ref", "--quiet", "--short", f"refs/remotes/{remote}/HEAD", check=False)
    if default.returncode == 0 and default.stdout.strip():
        return default.stdout.strip()
    return None


def list_commits(repository: Path, revision_range: str, limit: int) -> list[dict[str, str]]:
    output = git(repository, "log", "--no-show-signature", f"--max-count={limit}", "--format=%H%x1f%s", revision_range).stdout
    commits = []
    for line in output.splitlines():
        sha, _, subject = line.partition("\x1f")
        commits.append({"sha": sha, "subject": subject})
    return commits


def operation_in_progress(repository: Path) -> str | None:
    for name, marker in OPERATION_MARKERS:
        path = git(repository, "rev-parse", "--git-path", marker).stdout.strip()
        candidate = Path(path) if os.path.isabs(path) else repository / path
        if candidate.exists():
            return name
    return None


class GateFailure(StateError):
    """Raised when the repository's gate cannot be loaded or fails with anything but its own ``GateError``."""


def load_gate(repository: Path) -> ModuleType | None:
    """Load the repository's own pre-push gate module when it has one.

    This executes that repository's ``scripts/review_approval.py``, as its
    pre-push hook would, so inspect only checkouts whose scripts you trust.
    """
    path = repository / "scripts" / "review_approval.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("repository_review_approval", path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise GateFailure(f"{path} cannot be loaded: {type(exc).__name__}: {exc}") from None
    return module


# The answers the gate keeps for one run of this script (its ``kept_answers``), shared by each load of the gate.
_GATE_ANSWERS: dict | None = None


@contextmanager
def inside(repository: Path, gate: ModuleType):
    """Run the gate in `repository`, which it expects as the current directory.

    Its ``GateError`` becomes a ``StateError``; any other failure becomes a
    ``GateFailure``, which no caller turns into a push blocker.
    """
    previous = os.getcwd()
    os.chdir(repository)
    keep = getattr(gate, "kept_answers", None)
    try:
        with nullcontext() if keep is None else keep(_GATE_ANSWERS):
            yield
    except getattr(gate, "GateError", ()) as exc:
        raise StateError(str(exc)) from None
    except Exception as exc:
        raise GateFailure(f"the repository's gate failed: {type(exc).__name__}: {exc}") from None
    finally:
        os.chdir(previous)


def approval_states(repository: Path, shas: list[str], remote: str) -> dict[str, str] | None:
    """Classify each commit as ``approved``, ``missing``, or ``not-required`` using the gate, for a push to ``remote``.

    Returns ``None`` when the repository has no pre-push gate.
    """
    gate = load_gate(repository)
    if gate is None:
        return None
    with inside(repository, gate):
        states = {}
        # A gate that accepts trivial merges reports them as approved, as its push check will: only with their
        # second parent on the pushed remote, whatever another remote holds.
        approval = (lambda sha: gate.approval_of(sha, remote)) if hasattr(gate, "approval_of") else gate.load_approval
        for sha in shas:
            if not gate.requires_approval(sha):
                states[sha] = "not-required"
            elif approval(sha) is None:
                states[sha] = "missing"
            else:
                states[sha] = "approved"
        return states


def sensitive_findings(repository: Path, shas: list[str]) -> list[dict[str, object]] | None:
    """Scan the commits with the repository's gate; ``None`` when its gate does not scan."""
    gate = load_gate(repository)
    if gate is None or not hasattr(gate, "sensitive_findings"):
        return None
    with inside(repository, gate):
        return gate.sensitive_findings(shas)


def authoring_findings(root: Path, compared: str) -> list[dict[str, object]] | None:
    """Check the lines HEAD adds to its merge base with `compared` against the authoring rules; ``None`` without a checker.

    The checker is the repository's own ``scripts/check_authoring_rules.py``, run as its workflow runs it.
    """
    checker = root / "scripts" / AUTHORING_CHECKER
    if not checker.is_file():
        return None
    base = git(root, "merge-base", compared, "HEAD", check=False).stdout.strip()
    if not base:
        raise StateError(f"HEAD and {compared} have no common commit")
    try:
        completed = run_bounded(
            [sys.executable, str(checker), "--repository", str(root), "--base", base, "--head", "HEAD"],
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise StateError(f"{AUTHORING_CHECKER} failed: {exc}") from exc
    try:
        if completed.returncode not in (0, 1):
            raise ValueError(completed.returncode)
        return list(json.loads(completed.stdout)["findings"])
    except (ValueError, KeyError, TypeError):
        detail = (completed.stderr.strip().splitlines() or [f"exit {completed.returncode} without a report"])[-1]
        raise StateError(f"{AUTHORING_CHECKER} failed: {detail}") from None


def hooks_path_state(root: Path) -> dict[str, object] | None:
    """Return the configured hooks path and whether it activates the versioned pre-push gate; ``None`` without one.

    The versioned hook runs the gate of the checkout it is pushed from, so a hooks directory elsewhere, such as the
    main checkout's one that session worktrees configure, is active when its ``pre-push`` is byte-identical.
    """
    versioned = root / HOOKS_PATH / "pre-push"
    if not (root / "scripts" / "review_approval.py").is_file() or not versioned.is_file():
        return None
    value = git(root, "config", "--get", "core.hooksPath", check=False).stdout.strip() or None
    hook = root / value / "pre-push" if value is not None else None
    return {"value": value, "active": hook is not None and hook.is_file() and hook.read_bytes() == versioned.read_bytes()}


def main_push_refusals(root: Path, report: dict[str, object], remote: str, push_to: str | None) -> list[str]:
    """Return what the gate's checks of a main push refuse for HEAD pushed to ``main`` of `remote`, as blockers.

    The destination is `push_to` (``--push-to``), else ``main`` only when HEAD is on ``main``: the comparison
    reference alone does not say where a task branch goes. Every check of the repository's own
    ``main_push_checks()`` runs, once per push URL of `remote` as Git runs the pre-push hook, so each selects the
    repository it protects and a check added to the gate needs no change here. A gate without that tuple still
    gives its signed-main check.
    """
    if (push_to.removeprefix("refs/heads/") if push_to is not None else report["branch"]) != "main":
        return []
    gate = load_gate(root)
    if gate is None:
        return []
    checks_of = getattr(gate, "main_push_checks", None)
    if checks_of is not None:
        with inside(root, gate):
            checks = checks_of()
    else:
        legacy = getattr(gate, "check_main_head_signature", None)
        checks = [] if legacy is None else [("signed-main check", legacy)]
    head = str(report["head"])
    current = git(root, "rev-parse", "--verify", "--quiet", f"refs/remotes/{remote}/main^{{commit}}", check=False).stdout.strip()
    update = f"HEAD {head} refs/heads/main {current or '0' * len(head)}"
    urls = git(root, "remote", "get-url", "--push", "--all", "--", remote, check=False).stdout.splitlines()
    refusals = []
    for name, check in checks:
        try:
            with inside(root, gate):
                for url in urls:
                    check(url, [update])
        except GateFailure:
            raise
        except StateError as exc:
            refusals.append(f"the push to main would be refused by the {name}: {exc}")
    return refusals


def advertised_tip(root: Path, remote: str, branch: str) -> str | None:
    """The commit `remote` advertises for `branch`, as the pre-push hook receives it; "" when it has no such branch.

    None when it cannot be read. A fetch without pruning keeps the remote-tracking ref of a branch deleted on the
    remote, so that ref alone would make a push that creates the branch again look like a non-fast-forward update.
    """
    ref = f"refs/heads/{branch}"
    try:
        code, output, _ = run_network_git(root, "ls-remote", "--heads", "--", remote, ref, capture_stdout=True)
    except subprocess.TimeoutExpired:
        return None
    if code != 0:
        return None
    return next((sha for sha, _, name in (line.partition("\t") for line in output.splitlines()) if name == ref), "")


def push_update_refusals(root: Path, report: dict[str, object], remote: str, push_to: str | None) -> list[str]:
    """Return what the gate's checks of the ref update refuse for HEAD pushed to its destination of `remote`, as blockers.

    They are the checks its pre-push hook runs on every push, in its order: ``check_ref_updates`` (an update that is
    not a fast-forward of the destination's tip: the one `remote` advertises at its fetch URL after a successful
    fetch, else its remote-tracking ref; the hook itself reads the push URL), then for each push URL of `remote`
    ``check_push_leases`` (a live lease of the destination branch that the session in ``AGENT_CONTEXT_SESSION_ID``,
    with its holder process, does not own; the blocker names the session checked) and ``check_commit_messages``. Each
    refusal is one blocker; a check the gate lacks is skipped.

    The destination is `push_to`, else the current branch. A detached HEAD without `push_to` is checked as a push to a
    new branch: the commit-message check judges the commits that no remote-tracking ref holds, whatever their
    destination.
    """
    gate = load_gate(root)
    if gate is None:
        return []
    destination = push_to.removeprefix("refs/heads/") if push_to is not None else report["branch"]
    head = str(report["head"])
    current = advertised_tip(root, remote, destination) if destination and report["fetch"]["ok"] else None
    if destination and current is None:
        current = git(root, "rev-parse", "--verify", "--quiet", f"refs/remotes/{remote}/{destination}^{{commit}}", check=False).stdout.strip()
    update = f"HEAD {head} refs/heads/{destination or 'HEAD'} {current or '0' * len(head)}"
    urls = git(root, "remote", "get-url", "--push", "--all", "--", remote, check=False).stdout.splitlines()
    session = os.environ.get(LEASE_SESSION_VARIABLE) or "unset"
    checks = (
        ("ref-update check", getattr(gate, "check_ref_updates", None), lambda check: check([update])),
        (f"push-lease check (session {session})", getattr(gate, "check_push_leases", None), lambda check: [check(url, [update]) for url in urls]),
        ("commit-messages check", getattr(gate, "check_commit_messages", None), lambda check: [check(url, [update]) for url in urls]),
    )
    refusals = []
    for name, check, run in checks:
        if check is None:
            continue
        try:
            with inside(root, gate):
                run(check)
        except GateFailure:
            raise
        except StateError as exc:
            refusals.append(f"the push would be refused by the {name}: {exc}")
    return refusals


def push_preflight(root: Path, report: dict[str, object], remote: str = "origin", push_to: str | None = None) -> dict[str, object]:
    """Return whether HEAD can be pushed to the comparison reference, with every blocker found."""
    blockers: list[str] = []
    fetch = report["fetch"]
    if fetch["ok"] is False:
        blockers.append(f"the fetch failed: {fetch['error']}")
    compared = report["comparedWith"]
    shas: list[str] = []
    authoring, authoring_error = None, None
    if report["head"] is None:
        blockers.append("no commit is checked out")
    elif compared is None or "comparedWithError" in report:
        blockers.append(report.get("comparedWithError") or "no comparison reference; pass --base")
    else:
        if report["behind"]:
            blockers.append(f"{report['behind']} commit(s) behind {compared}; integrate them first")
        if not report["ahead"]:
            blockers.append(f"nothing to push: HEAD adds no commit to {compared}")
        shas = git(root, "rev-list", "--reverse", f"{compared}..HEAD").stdout.split()
        if shas:
            try:
                authoring = authoring_findings(root, compared)
            except StateError as exc:
                authoring_error = str(exc)
    if report["operation"]:
        blockers.append(f"a {report['operation']} is in progress")
    if "conflicted" in report["changes"]:
        blockers.append(f"{report['changes']['conflicted']['count']} conflicted path(s)")
    hooks = hooks_path_state(root)
    if hooks is not None and not hooks["active"]:
        blockers.append(f"the pre-push gate is inactive: core.hooksPath is {hooks['value'] or 'unset'}, not {HOOKS_PATH}")
    missing = report.get("missingApprovals") or []
    if missing:
        blockers.append(f"{len(missing)} commit(s) lack an independent review approval: {', '.join(sha[:12] for sha in missing)}")
    if shas:
        blockers.extend(push_update_refusals(root, report, remote, push_to))
        blockers.extend(main_push_refusals(root, report, remote, push_to))
    findings = None
    try:
        findings = sensitive_findings(root, shas)
    except GateFailure:
        raise
    except StateError as exc:
        blockers.append(f"the lines to push cannot be scanned: {exc}")
    if findings:
        blockers.append(f"{len(findings)} added line(s) match a credential or secret rule")
    if authoring_error:
        blockers.append(f"the lines to push cannot be checked against the authoring rules: {authoring_error}")
    if authoring:
        blockers.append(f"{len(authoring)} added line(s) break an authoring rule")
    identity = report.get("identity")
    if identity and not identity["matches"]:
        blockers.append(f"the Git identity is not {identity['expected']}: {identity_problem(identity)}")
    return {
        "ready": not blockers,
        "blockers": blockers,
        "hooksPath": hooks,
        "leaseSession": os.environ.get(LEASE_SESSION_VARIABLE) or None,
        "sensitiveFindings": findings,
        "authoringFindings": authoring,
    }


def effective_identity_name(root: Path, variable: str) -> str | None:
    """Read the name Git would actually use, including environment overrides."""
    result = git(root, "var", variable, check=False)
    name, separator, _ = result.stdout.strip().rpartition(" <")
    return name if result.returncode == 0 and separator and name else None


# GitHub's own identities: Actions commits and the web-flow committer of GitHub-made merges.
OFFICIAL_GITHUB_NAMES = frozenset({"github-actions[bot]", "GitHub"})
# Alternate commit names of an expected identity, by that identity: a JSON object of name lists. It lives in the
# repository context, which the public projection never publishes, so a public checkout accepts no alternate name.
HISTORICAL_IDENTITIES = Path(__file__).resolve().parent.parent / ".agents" / "repository" / "agent-context" / "historical-commit-identities.json"


def historical_commit_names(expected: str) -> frozenset[str]:
    """Return the alternate commit names recorded for `expected`; none when the record is absent or malformed."""
    try:
        record = json.loads(HISTORICAL_IDENTITIES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    names = record.get(expected) if isinstance(record, dict) else None
    if not isinstance(names, list) or not names or not all(isinstance(name, str) and name.strip() for name in names):
        return frozenset()
    return frozenset(names)


SSH_PUSH_URL = re.compile(
    r"(?:ssh://(?:(?P<uri_user>git)@)?(?P<uri_host>[\w.-]+)(?::(?P<port>[0-9]+))?/"
    r"|(?:(?P<scp_user>git)@)?(?P<scp_host>[\w.-]+):)"
    r"(?P<path>[\w.-]+/[\w.-]+/?)",
    re.ASCII,
)


def historical_identity_repository(root: Path, url: str) -> str | None:
    """Resolve HTTPS URLs and standard OpenSSH destinations for the identity exception."""
    if url.lower().startswith(("http://", "https://")):
        try:
            if urlsplit(url).hostname != "github.com":
                return None
        except ValueError:
            return None
        return push_github_repository(url)
    match = SSH_PUSH_URL.fullmatch(url)
    if not match:
        return None
    if (
        any(name in os.environ for name in ("GIT_SSH_COMMAND", "GIT_SSH"))
        or os.environ.get("GIT_SSH_VARIANT", "auto") not in {"auto", "ssh"}
        or git(root, "config", "--get", "core.sshCommand", check=False).returncode != 1
        or git(root, "config", "--get", "ssh.variant", check=False).stdout.strip() not in {"", "auto", "ssh"}
    ):
        return None

    # Git for Windows can use its bundled OpenSSH instead of the executable on Python's PATH.
    command = ["git", "-c", "alias.agent-context-ssh-config=!ssh -G", "agent-context-ssh-config"]
    if match["port"]:
        command.extend(["-p", match["port"]])
    host = match["uri_host"] or match["scp_host"]
    if match["uri_user"] or match["scp_user"]:
        host = f"git@{host}"
    path = f"/{match['path']}" if match["uri_host"] else match["path"]
    command.extend(["--", host, f"git-receive-pack '{path}'"])
    try:
        result = run_bounded(command, cwd=root, timeout=5, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    options = dict(line.split(" ", 1) for line in result.stdout.splitlines() if " " in line)
    endpoint = (options.get("hostname", "").casefold(), options.get("port"))
    if options.get("user") != "git" or endpoint not in {("github.com", "22"), ("ssh.github.com", "443")}:
        return None
    return push_github_repository(f"ssh://git@{endpoint[0]}:{endpoint[1]}/{match['path']}")


def effective_push_urls(root: Path, remote: str) -> list[str]:
    # GIT_CONFIG scopes only git config. The other environment overrides can
    # also change the remote for this process without persisting to a later push.
    config_overrides = (
        "GIT_CONFIG",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG_NOSYSTEM",
    )
    if any(name in os.environ for name in config_overrides):
        return []
    for setting in ("vcs", "receivepack"):
        if git(root, "config", "--get", f"remote.{remote}.{setting}", check=False).returncode != 1:
            return []
    # Config records use NUL terminators. Reject embedded record separators before
    # interpreting the expanded URLs, which Git prints one per line.
    keys = rf"^(remote\.{re.escape(remote)}\.(url|pushurl)|url\..*\.(insteadof|pushinsteadof))$"
    configured = git(root, "config", "--null", "--get-regexp", keys, check=False)
    local = git(root, "config", "--local", "--no-includes", "--null", "--get-regexp", keys, check=False)
    if configured.returncode or local.returncode or configured.stdout != local.stdout:
        return []
    records = configured.stdout.removesuffix("\0").split("\0")
    if any(record.count("\n") != 1 for record in records):
        return []
    url_keys = {f"remote.{remote}.url", f"remote.{remote}.pushurl"}
    if not any(key in url_keys and value for key, value in (record.split("\n", 1) for record in records)):
        return []
    result = git(root, "remote", "get-url", "--push", "--all", "--", remote, check=False)
    if result.returncode:
        return []
    return result.stdout.removesuffix("\n").split("\n")


def official_commit_names(root: Path, expected: str, remote: str) -> frozenset[str]:
    """Allow the owner's alternate account only in Agent Context's history, not as the effective local identity."""
    alternates = historical_commit_names(expected)
    if alternates:
        urls = effective_push_urls(root, remote)
        if urls and all(
            (repository := historical_identity_repository(root, url))
            and same_repository(repository, AGENT_CONTEXT_REPOSITORY)
            for url in urls
        ):
            return OFFICIAL_GITHUB_NAMES | alternates
    return OFFICIAL_GITHUB_NAMES


def identity_records(output: str) -> list[tuple[str, str, str]] | None:
    """Decode `git log --format=%H%x00%an%x00%cn%x00` into (sha, author, committer); None when malformed.

    NUL framing keeps a name holding any other separator whole.
    """
    fields = output.split("\0")
    if fields.pop().strip() or len(fields) % 3:
        return None
    records = []
    for index in range(0, len(fields), 3):
        sha = fields[index].lstrip("\r\n")
        if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
            return None
        records.append((sha, fields[index + 1], fields[index + 2]))
    return records


def identity_state(root: Path, head: str | None, compared_with: str | None, expected: str, remote: str = "origin") -> dict[str, object]:
    """Compare both effective names and the commits ahead of the comparison reference with `expected`.

    GitHub service identities and the authorized Agent Context historical identity never mismatch in their scope.
    """
    configured = git(root, "config", "--get", "user.name", check=False).stdout.strip() or None
    effective_author = effective_identity_name(root, "GIT_AUTHOR_IDENT")
    effective_committer = effective_identity_name(root, "GIT_COMMITTER_IDENT")
    commits: list[dict[str, str]] = []
    checked = error = None
    if head and compared_with and git(root, "rev-parse", "--verify", "--quiet", f"{compared_with}^{{commit}}", check=False).returncode == 0:
        log = git(root, "log", "--no-show-signature", "--format=%H%x00%an%x00%cn%x00", f"{compared_with}..HEAD", check=False)
        records = identity_records(log.stdout) if log.returncode == 0 else None
        if records is None:
            # Fail closed: a range whose identities cannot be read never passes the identity gate.
            detail = log.stderr.strip().splitlines()[-1:] if log.returncode else ["malformed git log output"]
            error = f"cannot read the identities of {compared_with}..HEAD: {(detail or [f'exit {log.returncode}'])[0][:200]}"
        else:
            checked = len(records)
            official = official_commit_names(root, expected, remote)
            for sha, author, committer in records:
                if {author, committer} - {expected} - official:
                    commits.append({"sha": sha, "author": author, "committer": committer})
    state = {
        "expected": expected,
        "configured": configured,
        "effectiveAuthor": effective_author,
        "effectiveCommitter": effective_committer,
        "commitsChecked": checked,
        "mismatchedCommits": commits,
        "matches": effective_author == expected and effective_committer == expected and not commits and error is None,
    }
    if error is not None:
        state["error"] = error
    return state


def identity_problem(identity: dict[str, object]) -> str:
    problems = []
    if identity["effectiveAuthor"] != identity["expected"]:
        problems.append(f"effective author is {identity['effectiveAuthor'] or 'unavailable'}")
    if identity["effectiveCommitter"] != identity["expected"]:
        problems.append(f"effective committer is {identity['effectiveCommitter'] or 'unavailable'}")
    if identity["mismatchedCommits"]:
        problems.append(f"{len(identity['mismatchedCommits'])} commit(s) carry another author or committer")
    if identity.get("error"):
        problems.append(str(identity["error"]))
    return "; ".join(problems)


def run_gh(root: Path, *arguments: str) -> object:
    """Run the GitHub CLI in the checkout and return its JSON output."""
    try:
        completed = gh_process(list(arguments), cwd=root, text=True)
    except ApiError as exc:
        raise StateError(str(exc)) from None
    if completed.returncode != 0:
        raise StateError(completed.stderr.strip() or f"gh {' '.join(arguments[:2])} exited with {completed.returncode}")
    try:
        return json.loads(completed.stdout or "null")
    except json.JSONDecodeError as exc:
        raise StateError(f"gh {' '.join(arguments[:2])} printed no JSON: {exc}") from None


PULL_REQUEST_FIELDS = "number,url,state,isDraft,reviewDecision,mergeable,mergeStateStatus,headRefName,headRefOid,baseRefName,statusCheckRollup"


def check_outcome(check: dict) -> str:
    if check.get("__typename") == "StatusContext":
        state = str(check.get("state") or "").upper()
        return {"SUCCESS": "passed", "PENDING": "pending", "EXPECTED": "pending"}.get(state, "failed")
    if str(check.get("status") or "").upper() != "COMPLETED":
        return "pending"
    conclusion = str(check.get("conclusion") or "").upper()
    if conclusion == "SUCCESS":
        return "passed"
    if conclusion in {"SKIPPED", "NEUTRAL"}:
        return "skipped"
    return "failed"


def pull_request_summary(pull_request: dict, head: str | None) -> dict[str, object]:
    counts = {"passed": 0, "failed": 0, "pending": 0, "skipped": 0}
    failing = []
    for check in pull_request.get("statusCheckRollup") or []:
        outcome = check_outcome(check)
        counts[outcome] += 1
        if outcome == "failed":
            failing.append(check.get("name") or check.get("context") or "unnamed")
    return {
        "number": pull_request.get("number"),
        "url": pull_request.get("url"),
        "state": pull_request.get("state"),
        "isDraft": pull_request.get("isDraft"),
        "reviewDecision": pull_request.get("reviewDecision") or None,
        "mergeable": pull_request.get("mergeable"),
        "mergeStateStatus": pull_request.get("mergeStateStatus"),
        "baseRefName": pull_request.get("baseRefName"),
        "headRefOid": pull_request.get("headRefOid"),
        "headIsLocalHead": head is not None and pull_request.get("headRefOid") == head,
        "checks": counts,
        "failingChecks": sorted(failing),
    }


def github_state(root: Path, branch: str | None, head: str | None) -> dict[str, object]:
    """Read the pull request of the branch, the user's open pull requests in the repository, and the runs of HEAD with the GitHub CLI."""
    result: dict[str, object] = {"pullRequest": None, "openPullRequests": None, "runs": None, "errors": []}
    if branch is None:
        result["errors"].append("no branch is checked out, so no pull request is looked up")
    else:
        try:
            result["pullRequest"] = pull_request_summary(run_gh(root, "pr", "view", branch, "--json", PULL_REQUEST_FIELDS), head)
        except StateError as exc:
            if "no pull requests found" not in str(exc).lower():
                result["errors"].append(f"pull request: {exc}")
    try:
        result["openPullRequests"] = [
            {"number": item.get("number"), "headRefName": item.get("headRefName"), "isDraft": item.get("isDraft")}
            for item in run_gh(root, "pr", "list", "--author", "@me", "--state", "open", "--json", "number,headRefName,isDraft")
        ]
    except (StateError, TypeError, AttributeError) as exc:
        result["errors"].append(f"open pull requests: {exc}")
    if head is not None:
        try:
            result["runs"] = [
                {"name": item.get("name"), "status": item.get("status"), "conclusion": item.get("conclusion") or None, "id": item.get("databaseId")}
                for item in run_gh(root, "run", "list", "--commit", head, "--limit", "50", "--json", "name,status,conclusion,databaseId")
            ]
        except (StateError, TypeError, AttributeError) as exc:
            result["errors"].append(f"runs: {exc}")
    return result


def capped(paths: list[str], limit: int) -> dict[str, object]:
    return {"count": len(paths), "paths": paths[:limit]}


def collect(repository: Path, fetch: bool, remote: str, base: str | None, limit: int) -> dict[str, object]:
    top = git(repository, "rev-parse", "--show-toplevel", check=False)
    if top.returncode != 0:
        raise StateError(f"Not a Git checkout: {repository}")
    root = Path(top.stdout.strip())

    fetch_result: dict[str, object] = {"requested": fetch, "remote": remote if fetch else None, "ok": None, "error": None}
    if fetch:
        error = fetch_remote(root, remote)
        fetch_result.update(ok=error is None, error=error)

    headers, changes = parse_status(git(root, "status", "--porcelain=v2", "--branch", "-z").stdout)
    changes["untracked"] = [path for path in changes["untracked"] if is_untracked_worktree_path(root / path)]
    head = headers.get("branch.oid")
    head = None if head in (None, "(initial)") else head
    branch = headers.get("branch.head")
    branch = None if branch in (None, "(detached)") else branch
    compared_with = resolve_base(root, base, headers.get("branch.upstream"), remote)

    report: dict[str, object] = {
        "repository": str(root),
        "branch": branch,
        "head": head,
        "headSubject": git(root, "log", "--no-show-signature", "-1", "--format=%s").stdout.strip() if head else None,
        "upstream": headers.get("branch.upstream"),
        "comparedWith": compared_with,
        "fetch": fetch_result,
        "staleRefLocks": stale_ref_locks(root),
        "ahead": None,
        "behind": None,
        "aheadCommits": [],
        "behindCommits": [],
        "operation": operation_in_progress(root),
        # Only the kinds that have changes are listed, to keep the report short.
        "changes": {kind: capped(paths, limit) for kind, paths in changes.items() if paths},
        "clean": not any(changes.values()),
    }
    if head and compared_with:
        if git(root, "rev-parse", "--verify", "--quiet", f"{compared_with}^{{commit}}", check=False).returncode != 0:
            report["comparedWithError"] = f"Unknown reference: {compared_with}"
            return report
        counts = git(root, "rev-list", "--left-right", "--count", f"{compared_with}...HEAD").stdout.split()
        report["behind"], report["ahead"] = int(counts[0]), int(counts[1])
        report["aheadCommits"] = list_commits(root, f"{compared_with}..HEAD", limit)
        report["behindCommits"] = list_commits(root, f"HEAD..{compared_with}", limit)
        # Approvals cover every commit to push, not only the listed ones.
        ahead_shas = git(root, "rev-list", "--reverse", f"{compared_with}..HEAD").stdout.split()
        states = approval_states(root, ahead_shas, remote)
        if states is not None:
            for commit in report["aheadCommits"]:
                commit["approval"] = states[commit["sha"]]
            report["missingApprovals"] = [sha for sha in ahead_shas if states[sha] == "missing"]
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository", type=Path, default=Path.cwd(), help="Checkout or worktree to inspect (default: current directory).")
    parser.add_argument("--fetch", action="store_true", help="Fetch the remote first so ahead and behind reflect it.")
    parser.add_argument(
        "--remote",
        default="origin",
        help="Remote to fetch, use for fallback comparison, and check for historical identity exceptions (default: origin).",
    )
    parser.add_argument("--base", help="Compare with this reference instead of the upstream, for example origin/main in a detached worktree.")
    parser.add_argument("--limit", type=int, default=20, help="Maximum commits and paths listed per group (default: 20).")
    parser.add_argument("--push-preflight", action="store_true", help="Fetch, then report whether HEAD is ready to push (exit 1 when not).")
    parser.add_argument("--push-to", metavar="BRANCH", help="Branch of --remote the push updates (default: the current branch); main adds the gate's main-push checks.")
    parser.add_argument("--expected-identity", metavar="NAME", help="Require this effective Git author and committer name and matching or official historical commit identities (exit 1 when one differs).")
    parser.add_argument("--github", action="store_true", help="Add the pull request, open pull requests, and runs of HEAD read with the GitHub CLI.")
    return parser


def main(argv: list[str] | None = None) -> int:
    global _GATE_ANSWERS
    _GATE_ANSWERS = {}
    # A push sends the original objects: no Git command of this process or its sibling modules applies `refs/replace`.
    os.environ["GIT_NO_REPLACE_OBJECTS"] = "1"
    try:
        return run(argv)
    finally:
        _GATE_ANSWERS = None


def run(argv: list[str] | None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.push_to is not None:
        if not args.push_preflight:
            parser.error("--push-to needs --push-preflight")
        if not args.push_to.strip() or ":" in args.push_to or args.push_to == "HEAD" or args.push_to.startswith((f"{args.remote}/", "refs/remotes/", "heads/")):
            parser.error(f"--push-to takes the branch name on {args.remote}, such as main, not {args.push_to!r}")
    try:
        report = collect(args.repository.resolve(), args.fetch or args.push_preflight, args.remote, args.base, max(args.limit, 0))
        root = Path(report["repository"])
        if args.expected_identity:
            report["identity"] = identity_state(root, report["head"], report["comparedWith"], args.expected_identity, args.remote)
        if args.push_preflight:
            report["pushPreflight"] = push_preflight(root, report, args.remote, args.push_to)
        if args.github:
            report["github"] = github_state(root, report["branch"], report["head"])
    except (StateError, OSError) as exc:
        print(f"git_state: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    not_ready = args.push_preflight and not report["pushPreflight"]["ready"]
    mismatched = "identity" in report and not report["identity"]["matches"]
    return 1 if not_ready or mismatched else 0


if __name__ == "__main__":
    raise SystemExit(main())
