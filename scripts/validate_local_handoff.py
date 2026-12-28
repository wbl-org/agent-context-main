#!/usr/bin/env python3
"""Validate a local-agent handoff candidate before delegated persistence.

Applies the `### Local-agent uncommitted handoff` section of the maintainer
guide to one run record. The record lives in a synchronized evidence snapshot
when `.agents/evidence-store.json` is configured (a directory holding the
`receipt.json` of `evidence_store.py sync`), else in the local Agent Context
checkout:

- checkout: the repository root, or `--target-root` for a run of another
  repository such as an application, is the Git top level, and `--base` is an
  ancestor of its HEAD. A target root must hold the run's target repository
  (one of its remotes names it), and the run record must be in an evidence snapshot.
  With `--target-without-remote`, for a local-only repository, the target root
  must have no remote at all, and the output's `limitations` says that nothing
  proves which repository it is;
  `--repository-root` stays the Agent Context checkout that the governance
  files come from;
- run record: the strict schema-3 checks of `dev_run.py validate`;
- lifecycle: `.agents/lifecycle.json` maps the record's runtime profile to
  `local-agent-handoff`, and a `lifecycle.maintainerMode` label is exactly
  that canonical mode, with no description appended;
- plan: the record's plan passes `validate_plan.py`;
- state projection: no `state.json` under
  `logs/Development/` is tracked, and the target's projection renders twice
  identically from its immutable runs. `--projection-dir` writes it to
  `<dir>/<logs-relative target>/state.json`, outside the checkout and snapshot;
- inventory: the paths changed from `--base` (committed, staged, unstaged,
  and untracked; a path that only a merge of another branch, such as the
  base branch, brought in is not a change of the run), plus, for a snapshot, its files that are new or differ from
  its receipt head, must include the run record, the run's own plan, every
  `filesModified` path when the checkout holds the target (Agent Context itself,
  or the target root), and every
  `--include` path. A `filesModified` path also counts when the merge of the
  record's `target.pullRequest` on a main branch (`<remote>/main`, or the branch
  `<remote>/HEAD` names, of a remote whose fetch URL names the run's target repository, else
  of `origin`) changed it, or when a commit of that pull request changed
  it and one of those branches contains the recorded
  `sourceSnapshot.processedHead`, as after an integration batch. A
  snapshot file already published unchanged at the receipt head, such as the
  plan, is persisted and not required. Any other changed path is unrelated
  work and fails unless `--allow-unrelated` is given; it is listed either way,
  so the handoff names exact candidate paths and leaves the rest untouched.

The handoff never persists anything: the output always reports
`remotePersistence: pending/delegated`. A publisher acting afterwards must
revalidate the live remote head itself (`verify_head_freshness.py`).

Usage:
  python scripts/validate_local_handoff.py logs/Development/<owner>__<repository>/<target>/runs/<run-id>.json
  python scripts/validate_local_handoff.py <snapshot root>/logs/Development/<owner>__<repository>/<target>/runs/<run-id>.json
  python scripts/validate_local_handoff.py <run> --base <commit before the run's commits> --allow-unrelated --projection-dir <dir>

Exit status: 0 when the candidate is valid, 1 when it is not, 2 on invalid
arguments or when Git or a required file cannot be read.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from classify_changed_paths import is_forbidden_tracked
from compact_receipt import change_errors
from dev_run import SHA_PATTERN, DevRunError, checkout_repositories, load_index, record_errors, remote_repositories
from evidence_store import EvidenceError, blob_id, configured_store, logical_path, safe_file, snapshot_store_root
from project_development_state import ProjectionError, render_target
from repository_identity import AGENT_CONTEXT_REPOSITORY, same_repository
from resolve_lifecycle_mode import LOCAL_HANDOFF_MODE, LifecycleError, load_lifecycle, normalize_label
from validate_plan import PlanError, validate as validate_plan
from script_helpers import is_untracked_worktree_path, run_git

CHECKOUT = Path(__file__).resolve().parents[1]
REMOTE_PERSISTENCE = "pending/delegated"


class HandoffError(RuntimeError):
    pass


def git(root: Path, *arguments: str, allowed: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess[str]:
    return run_git(root, *arguments, error=HandoffError, allowed=allowed)


def _paths(output: str) -> set[str]:
    return {path for path in output.split("\0") if path}


def checkout_identity(root: Path, base: str) -> dict[str, object]:
    top = git(root, "rev-parse", "--show-toplevel").stdout.strip()
    if not os.path.samefile(top, root):
        raise HandoffError(f"{root} is not the top level of its Git checkout ({top})")
    head = git(root, "rev-parse", "--verify", "HEAD^{commit}").stdout.strip()
    base_sha = git(root, "rev-parse", "--verify", f"{base}^{{commit}}").stdout.strip()
    branch = git(root, "symbolic-ref", "--quiet", "--short", "HEAD", allowed=(0, 1)).stdout.strip() or None
    ancestor = git(root, "merge-base", "--is-ancestor", base_sha, head, allowed=(0, 1)).returncode == 0
    return {"head": head, "branch": branch, "base": base_sha, "baseIsAncestor": ancestor}


def _committed_paths(root: Path, *revisions: str) -> set[str]:
    """Paths that the first-parent commits of `revisions` changed; a merge counts only where it differs from every parent."""
    output = git(
        root, "log", "--no-show-signature", "--first-parent", "-c", "--name-only", "--no-renames", "-z", "--format=", *revisions, "--",
    ).stdout
    return {path.lstrip("\n") for path in _paths(output)}


def changed_paths(root: Path, base_sha: str) -> set[str]:
    """Paths the run changed from `base_sha`, plus untracked paths eligible for Git.

    A path counts when it differs from `base_sha` and the run touched it: a
    commit on HEAD's first-parent chain since `base_sha` changed it (a merge
    commit only where its result differs from every parent, such as a resolved
    conflict), or it differs from HEAD in the working tree. A path that only a
    merge of another branch, such as the base branch, brought in is not the
    run's change.
    """
    tracked = _paths(git(root, "diff", "--name-only", "--no-renames", "-z", base_sha, "--").stdout)
    uncommitted = git(root, "diff", "--name-only", "--no-renames", "-z", "HEAD", "--").stdout
    touched = _committed_paths(root, f"{base_sha}..HEAD") | _paths(uncommitted)
    untracked = git(root, "ls-files", "--others", "--exclude-standard", "-z").stdout
    return (tracked & touched) | {path for path in _paths(untracked) if is_untracked_worktree_path(root / path)}


def _branch_paths(root: Path, base_sha: str, head: object, refs: list[str]) -> set[str]:
    """Paths that the branch ending at `head` changed since `base_sha`, once HEAD and one of `refs` contain `head`.

    The branch is the first-parent chain of `head`, down to where it meets the
    first-parent chain of any of `refs`.
    """
    if not (isinstance(head, str) and SHA_PATTERN.fullmatch(head)):
        return set()

    def contains(ref: str) -> bool:
        return not git(root, "merge-base", "--is-ancestor", head, ref, allowed=(0, 1, 128)).returncode

    if not contains("HEAD") or not any(contains(ref) for ref in refs):
        return set()

    def chain(ref: str) -> list[str]:
        return git(root, "rev-list", "--first-parent", f"{base_sha}..{ref}").stdout.split()

    on_main = {commit for ref in refs for commit in chain(ref)}
    own = [commit for commit in chain(head) if commit not in on_main]
    return _committed_paths(root, head, f"^{base_sha}", f"^{own[-1]}^@") if own else set()


def merged_paths(root: Path, base_sha: str, pull_request: object, head: object = None, repository: object = None) -> set[str]:
    """Paths that `pull_request` landed on a main branch and that still differ from `base_sha`.

    Its merge commit names the pull request in its subject, and since `base_sha`
    it is in HEAD and on the first-parent chain of a main branch of a remote
    whose fetch URL names `repository`, else of `origin` (`main_refs`): a merge inside
    the pull request branch is not on it. A pull request that landed through an
    integration batch has no such merge, so the commits of its branch up to
    `head` count too. Without those refs nothing counts.
    """
    refs = main_refs(root, repository) if type(pull_request) is int else []
    if not refs:
        return set()
    subject = re.compile(rf"Merge pull request #{pull_request} from .*|.*\(#{pull_request}\)")

    def merges(ref: str, *options: str) -> dict[str, str]:
        log = git(root, "log", "--no-show-signature", "--merges", *options, "--format=%H %s", f"{base_sha}..{ref}").stdout
        return dict(line.split(" ", 1) for line in log.split("\n") if line)

    merged = merges("HEAD")
    main: dict[str, str] = {}
    for ref in refs:
        main |= merges(ref, "--first-parent")
    landed = _branch_paths(root, base_sha, head, refs)
    for merge in merged.keys() & main.keys():
        if subject.fullmatch(merged[merge]):
            landed |= _paths(git(root, "diff", "--name-only", "--no-renames", "-z", f"{merge}^1", merge, "--").stdout)
    return landed & _paths(git(root, "diff", "--name-only", "--no-renames", "-z", base_sha, "--").stdout)


def snapshot_root(run_path: Path) -> Path | None:
    """The synchronized evidence snapshot holding `run_path`: the parent with a `receipt.json` and a `logs/` above it."""
    resolved = run_path.resolve()
    for parent in resolved.parents:
        if (parent / "receipt.json").is_file() and resolved.is_relative_to(parent / "logs"):
            return parent
    return None


def _in_scope(path: str, scope: str | None) -> bool:
    """Whether `path` is the evidence `scope` or inside it."""
    return scope is not None and (path == scope or path.startswith(scope + "/"))


def main_refs(root: Path, repository: object = None) -> list[str]:
    """The fetched remote branches a pull request merges into, when they exist.

    They are the branch `<remote>/HEAD` names and `<remote>/main` of each remote
    whose fetch URL names `repository`, the run's target, so a fork checkout reads the
    upstream's when that is the target. Without such a remote, those of `origin`.
    """
    remotes = [
        remote
        for remote, named in remote_repositories(root, fetch_only=True)
        if isinstance(repository, str) and same_repository(named, repository)
    ]
    candidates: list[str] = []
    for remote in dict.fromkeys(remotes or ["origin"]):
        prefix = f"refs/remotes/{remote}/"
        default = git(root, "symbolic-ref", "--quiet", f"{prefix}HEAD", allowed=(0, 1, 128)).stdout.strip()
        candidates += [default] if default.startswith(prefix) else []
        candidates.append(f"{prefix}main")
    return [ref for ref in dict.fromkeys(candidates) if not git(root, "rev-parse", "--verify", "--quiet", ref, allowed=(0, 1)).returncode]


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError as error:
        raise HandoffError(f"{path} is not inside the checkout {root}") from error


def _verify_target_root(target_root: Path, run_path: Path, without_remote: bool = False) -> None:
    """Stop unless a remote of `target_root` names the target repository of the run record at `run_path`, or `without_remote` and it has none."""
    try:
        target = json.loads(run_path.read_text(encoding="utf-8")).get("target")
    except (OSError, UnicodeDecodeError, ValueError, AttributeError):
        return
    repository = target.get("repository") if isinstance(target, dict) else None
    if isinstance(repository, str) and same_repository(repository, AGENT_CONTEXT_REPOSITORY):
        raise HandoffError("--target-root is for a run of another repository; an Agent Context run is checked in --repository-root")
    if without_remote:
        remotes = git(target_root, "remote").stdout.split()
        if remotes:
            raise HandoffError(f"--target-without-remote is for a checkout without a remote; {target_root} has {', '.join(remotes)}")
        return
    named = checkout_repositories(target_root)
    if not isinstance(repository, str) or not any(same_repository(name, repository) for name in named):
        raise HandoffError(f"--target-root {target_root} is a checkout of {', '.join(named) or 'no GitHub remote'}, not of the run's target {repository}")


def _lifecycle_errors(record: dict, config: dict) -> tuple[object, list[str]]:
    """Return the lifecycle mode of the record's profile and the errors of that mode and its `maintainerMode` label."""
    profile = record.get("runtimeProfile")
    mode = config["runtimeProfiles"].get(profile) if isinstance(profile, str) else None
    errors = []
    if mode != LOCAL_HANDOFF_MODE:
        errors.append(f"runtime profile {profile!r} uses {mode or 'no lifecycle mode'}, not {LOCAL_HANDOFF_MODE}")
    lifecycle = record.get("lifecycle")
    label = lifecycle.get("maintainerMode") if isinstance(lifecycle, dict) else None
    if label is not None:
        try:
            normalized = normalize_label(config, label) if isinstance(label, str) else None
        except LifecycleError:
            normalized = None
        if normalized is None or normalized["lifecycleMode"] != LOCAL_HANDOFF_MODE:
            errors.append(f"lifecycle.maintainerMode {label!r} is not {LOCAL_HANDOFF_MODE}")
    return mode, errors


def _projection(root: Path, target: Path, run_id: object, config: dict, output: Path | None, tracking: bool = True) -> tuple[dict, list[str]]:
    """Return the state-projection report of `target` and its errors; write the projection under `output` when given.

    A snapshot (`tracking` false) tracks nothing, and publication refuses `state.json`.
    """
    tracked = sorted(path for path in _paths(git(root, "ls-files", "-z").stdout) if is_forbidden_tracked(path)) if tracking else []
    result: dict[str, object] = {
        "mode": config["stateProjection"]["mode"],
        "trackedStateFiles": tracked,
        "deterministic": None,
        "latestRunId": None,
        "coversRun": None,
        "outputPath": None,
    }
    errors = [f"tracked state.json; the projection is derived: {path}" for path in tracked]
    try:
        first, second = render_target(target), render_target(target)
    except (ProjectionError, OSError, UnicodeDecodeError) as error:
        return result, errors + [f"the target projection does not render: {error}"]
    latest = json.loads(first)["generatedFromRunId"]
    result.update(deterministic=first == second, latestRunId=latest, coversRun=latest == run_id)
    if first != second:
        errors.append("the target projection is not deterministic")
    elif output is not None:
        path = output / _relative(target, root) / "state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(first, encoding="utf-8", newline="\n")
        result["outputPath"] = str(path)
    return result, errors


def validate(
    root: Path,
    run_path: Path,
    base: str,
    includes: list[str],
    allow_unrelated: bool,
    projection_dir: Path | None,
    evidence_root: Path | None = None,
    target_root: Path | None = None,
    target_without_remote: bool = False,
) -> dict[str, object]:
    """Check the handoff of `run_path` in `root`; a snapshot compares with the evidence store of `evidence_root`, else the checkout whose cache holds it, else `root`.

    `target_root` is the checkout of the run's target repository when it is not
    Agent Context: its changes are the run's, and `root` only provides the
    governance files. `target_without_remote` accepts one that has no remote.
    """
    snapshot = snapshot_root(run_path)
    logs_root = snapshot or root
    work_root = target_root or root
    if projection_dir is not None and any(
        projection_dir.resolve().is_relative_to(path.resolve()) for path in {root, logs_root, work_root}
    ):
        raise HandoffError(f"--projection-dir must be outside the checkout and the snapshot: {projection_dir}")
    if target_without_remote and target_root is None:
        raise HandoffError("--target-without-remote needs --target-root")
    if target_root is not None:
        if snapshot is None:
            raise HandoffError("--target-root needs the run record in an evidence snapshot")
        _verify_target_root(target_root, run_path, target_without_remote)
    checkout = checkout_identity(work_root, base)
    run_relative = _relative(run_path, logs_root)
    try:
        record = json.loads(run_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise HandoffError(f"cannot read the run record {run_relative}: {error}") from error
    if not isinstance(record, dict):
        raise HandoffError(f"the run record {run_relative} is not a JSON object")
    target = record.get("target")
    target_repository = target.get("repository") if isinstance(target, dict) else None
    errors = [f"run record: {error}" for error in record_errors(record, run_path.resolve(), load_index(root))]
    if not checkout["baseIsAncestor"]:
        errors.append(f"--base {base} is not an ancestor of HEAD")
    config = load_lifecycle(root)
    mode, lifecycle_errors = _lifecycle_errors(record, config)
    errors.extend(lifecycle_errors)

    target_directory = run_path.resolve().parent.parent
    target_relative = _relative(target_directory, logs_root)
    run_id = record.get("runId")
    plan_path = record.get("planPath")
    plan: dict[str, object] = {"path": None, "valid": False}
    if isinstance(plan_path, str) and (target_directory / plan_path).is_file():
        plan["path"] = f"{target_relative}/{plan_path}"
        try:
            checked = validate_plan(target_directory / plan_path)
        except (PlanError, OSError, UnicodeDecodeError) as error:
            checked = {"valid": False, "errors": [str(error)]}
        plan["valid"] = checked["valid"]
        errors.extend(f"plan: {error}" for error in checked["errors"])

    projection, projection_errors = _projection(logs_root, target_directory, run_id, config, projection_dir, snapshot is None)
    errors.extend(projection_errors)

    changed = changed_paths(work_root, checkout["base"])
    evidence_head = None
    evidence_entries = {}
    evidence_scope = None
    if snapshot is not None:
        store_root = evidence_root or snapshot_store_root(snapshot) or root
        store = configured_store(store_root)
        if store is None:
            raise HandoffError(f"{snapshot} is an evidence snapshot, but {store_root} configures no evidence store")
        try:
            changed |= set(store.changed_files(snapshot / "receipt.json"))
            receipt = json.loads((snapshot / "receipt.json").read_text(encoding="utf-8"))
            evidence_head = receipt["head"]
            evidence_scope = logical_path(receipt["target"])
            evidence_entries = store.entries(evidence_head, evidence_scope)
        except (EvidenceError, KeyError, ValueError) as error:
            raise HandoffError(f"cannot compare the snapshot {snapshot} with its receipt head: {error}") from error
    included = {path.strip().replace("\\", "/").removeprefix("./") for path in includes}
    expected = {run_relative, *included}
    if isinstance(plan_path, str) and plan_path.startswith(f"plans/{run_id}/"):
        expected.add(f"{target_relative}/{plan_path}")
    application_paths: set[str] = set()
    if target_root is not None:
        application_paths = {path for path in included if not _in_scope(path, evidence_scope)}
    holds_target = target_root is not None or (
        isinstance(target_repository, str) and same_repository(target_repository, AGENT_CONTEXT_REPOSITORY)
    )
    if holds_target:
        listed = record.get("filesModified")
        if isinstance(listed, list):
            if not all(isinstance(path, str) for path in listed):
                errors.append("filesModified entries must be repository-relative paths")
            modified = {path for path in listed if isinstance(path, str)}
            if target_root is not None:
                application_paths |= {path for path in modified if not _in_scope(path, evidence_scope)}
            expected |= modified
            source = record.get("sourceSnapshot")
            head = source.get("processedHead") if isinstance(source, dict) else None
            changed |= merged_paths(work_root, checkout["base"], target.get("pullRequest"), head, target_repository) & modified
    # A local file proves persistence only when its exact bytes exist at the
    # receipt head and its path is inside the scope the publisher can accept.
    persisted = []
    if snapshot is not None:
        for path in sorted(expected - application_paths):
            if not path.startswith("logs/"):
                continue
            if path != evidence_scope and not path.startswith(evidence_scope + "/"):
                errors.append(f"evidence path is outside the synchronized target: {path}")
                continue
            try:
                local = safe_file(snapshot, path)
            except EvidenceError as error:
                errors.append(str(error))
                continue
            if path not in changed and path in evidence_entries and local.is_file() and blob_id(local.read_bytes()) == evidence_entries[path][1]:
                persisted.append(path)
    expected -= set(persisted)
    unchanged = sorted(expected - changed)
    unrelated = sorted(changed - expected)
    errors.extend(f"listed but not changed from the base: {path}" for path in unchanged)
    if not allow_unrelated:
        errors.extend(f"changed but not in the handoff: {path}" for path in unrelated)
    if plan["valid"]:
        plan_text = (target_directory / plan_path).read_text(encoding="utf-8-sig")
        errors.extend(change_errors(plan_text, expected & changed if allow_unrelated else changed))

    return {
        "repositoryRoot": str(root),
        "targetRoot": str(target_root) if target_root is not None else None,
        "checkout": {key: checkout[key] for key in ("head", "branch", "base")},
        "evidenceSnapshot": {"root": str(snapshot), "head": evidence_head} if snapshot is not None else None,
        "run": {
            "path": run_relative,
            "runId": run_id,
            "runtimeProfile": record.get("runtimeProfile"),
            "repositoryStatus": record.get("repositoryStatus"),
            "targetRepository": target_repository,
        },
        "lifecycleMode": mode,
        "plan": plan,
        "stateProjection": projection,
        "inventory": {
            "candidatePaths": sorted(expected & changed),
            "persistedPaths": persisted,
            "unchangedListedPaths": unchanged,
            "unrelatedPaths": unrelated,
        },
        "remotePersistence": REMOTE_PERSISTENCE,
        "limitations": [f"{target_root} has no remote, so nothing proves that it holds {target_repository}"] if target_without_remote else [],
        "valid": not errors,
        "errors": errors,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run", help="Run record of the handoff: [<snapshot root>/]logs/Development/.../runs/<run-id>.json")
    parser.add_argument("--repository-root", default=str(CHECKOUT), help="Local Agent Context checkout")
    parser.add_argument(
        "--evidence-root", help="Checkout whose evidence store synchronized the snapshot; defaults to the checkout whose cache holds it, else --repository-root"
    )
    parser.add_argument(
        "--target-root",
        help="Checkout of the run's target repository when it is not Agent Context, such as an application worktree; the record must be in an evidence snapshot",
    )
    parser.add_argument(
        "--target-without-remote", action="store_true", help="Accept a --target-root that has no remote, for a local-only repository; reported as a limitation"
    )
    parser.add_argument("--base", default="HEAD", help="Commit the run started from, in --target-root when given; defaults to HEAD")
    parser.add_argument(
        "--include", action="append", default=[], help="Another changed path the handoff persists, in the inspected checkout: --target-root when given (repeatable)"
    )
    parser.add_argument("--allow-unrelated", action="store_true", help="List unrelated changed paths without failing")
    parser.add_argument("--projection-dir", help="Directory outside the checkout for the derived state projection")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.repository_root)
    projection_dir = Path(args.projection_dir) if args.projection_dir else None
    evidence_root = Path(args.evidence_root) if args.evidence_root else None
    try:
        result = validate(
            root, Path(args.run), args.base, args.include, args.allow_unrelated, projection_dir, evidence_root,
            Path(args.target_root) if args.target_root else None, args.target_without_remote,
        )
    except (HandoffError, DevRunError, LifecycleError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
