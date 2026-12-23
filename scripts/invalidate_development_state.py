#!/usr/bin/env python3
"""List what a resumed development run must revalidate since its last run record.

Applies the invalidation rules of `docs/development-mutation-protocol.md`
section 4. It compares the `sourceSnapshot` of the previous immutable run
record with the current identities given on the command line:

- head: `processedHead` against `--head`; with `--repository`, the relation,
  new commits, and changed paths come from local Git history;
- base: `baseSha` against `--base`; with `--repository`, whether the current
  head still contains the new base;
- jira: `jiraUpdatedAt` against `--jira-updated-at`, compared as instants;
- review: `reviewIdentity` against `--review-identity`;
- ci: `ciIdentity` against `--ci-identity`;
- documentation: `instructionFingerprint` against `--fingerprint`;
- dependency: a dependency manifest or lock file, or a runtime version file,
  among the changed paths;
- validation: the recorded validation ran on `processedHead`, so another
  current head invalidates it; `--validation-head` names the head of newer
  validation evidence, which must equal the current head.

Each category is `invalidated`, `current`, `not-applicable` (neither the record
nor the command line has an identity), or `unchecked`. An unchecked category is
not proven current: pass its identity, or revalidate it by hand. With `--plan`,
the rows of the plan's `Affected areas` table whose files the changed paths
touch are reopened; when the head changed and its changed paths are unknown,
every row is reopened, and without a head on both sides none is computed.

Usage:
  python scripts/invalidate_development_state.py --run <runs/<run-id>.json> --repository <checkout> --head origin/<branch> --plan <plans/<run-id>/implementation-plan.md>
  python scripts/invalidate_development_state.py --run <record> --head <sha> --fingerprint sha256:<hex> --ci-identity "<run> on <sha>: success"

Exit status: 0 when no category is invalidated, 1 when at least one is, 2 on
an unreadable record or plan, an invalid argument, a Git failure, or when no
category could be checked (none is `current` or `invalidated`, as with `--run`
alone); the report then says `"complete": false`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

sys.dont_write_bytecode = True

from validate_plan import CODE_PATTERN, sections, table_rows
from verify_head_freshness import FreshnessError, git_evidence, has_commit, is_ancestor, resolve_commit

SHA_PATTERN = re.compile(r"[0-9a-f]{40}")
DEPENDENCY_FILES = (
    "package.json",
    "package-lock.json",
    "npm-shrinkwrap.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "requirements*.txt",
    "constraints*.txt",
    "pyproject.toml",
    "poetry.lock",
    "uv.lock",
    "Pipfile",
    "Pipfile.lock",
    "setup.py",
    "setup.cfg",
    "go.mod",
    "go.sum",
    "Cargo.toml",
    "Cargo.lock",
    "Gemfile",
    "Gemfile.lock",
    "composer.json",
    "composer.lock",
    "*.csproj",
    "packages.config",
    "Directory.Packages.props",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "gradle.lockfile",
    ".nvmrc",
    ".node-version",
    ".python-version",
    ".tool-versions",
    "global.json",
    "runtime.txt",
)
ACTIONS = {
    "head": "Re-resolve the head without resetting local work, inspect the changed range, and reopen the entries that touch the changed paths.",
    "base": "Recompute branch currency and stop unsafe writes when required.",
    "jira": "Reread the changed requirements, comments, attachments, statuses, and acceptance criteria.",
    "review": "Collect the new comments, reviews, threads, replies, resolution state, and outdated anchors.",
    "documentation": "Reread the modified applicable instructions and invalidate the decisions derived from them.",
    "dependency": "Recalculate version-gated tests and the relevant external behavior.",
    "ci": "Discard the conclusions of superseded workflow runs, jobs, checks, and artifacts.",
    "validation": "Treat validation for another head as not current and rerun it on the current head.",
}


class InvalidationError(RuntimeError):
    """A record, plan, argument, or Git state that prevents the comparison."""


def load_snapshot(path: Path) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise InvalidationError(f"cannot read the run record {path}: {error}") from error
    snapshot = record.get("sourceSnapshot") if isinstance(record, dict) else None
    if not isinstance(snapshot, dict):
        raise InvalidationError(f"{path} has no sourceSnapshot object")
    return snapshot


def plan_rows(path: Path) -> list[list[str]]:
    """The file lists of the plan's Affected areas rows, one list per row."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise InvalidationError(f"cannot read the plan {path}: {error}") from error
    body = sections(text).get("Affected areas")
    if body is None:
        raise InvalidationError(f"{path} has no Affected areas section")
    return [paths for paths in (CODE_PATTERN.findall(row[0]) for row in table_rows(body) if row) if paths]


def commit(repository: Path | None, revision: str | None, option: str) -> str | None:
    if revision is None:
        return None
    if repository is None:
        if not SHA_PATTERN.fullmatch(revision):
            raise InvalidationError(f"{option} must be a full lowercase commit SHA without --repository")
        return revision
    try:
        return resolve_commit(repository, revision)
    except FreshnessError as error:
        raise InvalidationError(str(error)) from error


def instant(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def same(category: str, previous: object, current: str) -> bool:
    if category == "jira" and isinstance(previous, str):
        before, after = instant(previous), instant(current)
        if before is not None and after is not None and before.tzinfo is not None and after.tzinfo is not None:
            return before == after
    return previous == current


def compare(category: str, previous: object, current: str | None) -> dict[str, object]:
    entry: dict[str, object] = {"category": category, "previous": previous, "current": current}
    if previous is None and current is None:
        entry["status"] = "not-applicable"
    elif current is None:
        entry["status"] = "unchecked"
    elif previous is not None and same(category, previous, current):
        entry["status"] = "current"
    else:
        entry["status"] = "invalidated"
    return entry


def dependency_paths(paths: list[str]) -> list[str]:
    return [path for path in paths if any(fnmatch(PurePosixPath(path).name, pattern) for pattern in DEPENDENCY_FILES)]


def touches(entry: str, paths: list[str]) -> list[str]:
    entry = entry.replace("\\", "/").rstrip("/")
    return [path for path in paths if path == entry or path.startswith(entry + "/")]


def evaluate(snapshot: dict, current: dict[str, str | None], repository: Path | None, rows: list[list[str]] | None) -> dict[str, object]:
    head = commit(repository, current["head"], "--head")
    base = commit(repository, current["base"], "--base")
    previous_head = snapshot.get("processedHead")
    categories = [compare("head", previous_head, head)]
    head_status = categories[0]["status"]
    changed: list[str] | None = [] if head_status == "current" else None
    if head_status == "invalidated" and repository is not None and previous_head is not None:
        if has_commit(repository, previous_head):
            try:
                evidence = git_evidence(repository, previous_head, head)
            except FreshnessError as error:
                raise InvalidationError(str(error)) from error
            changed = evidence["changedPaths"]
            categories[0].update(relation=evidence["relation"], commits=len(evidence["commits"]), changedPaths=changed)
        else:
            categories[0]["note"] = f"the recorded head {previous_head} is not available locally; fetch it to list the changed paths"
    base_entry = compare("base", snapshot.get("baseSha"), base)
    if base is not None and head is not None and repository is not None:
        base_entry["headContainsBase"] = is_ancestor(repository, base, head)
    categories.append(base_entry)
    for category, key in (("jira", "jiraUpdatedAt"), ("review", "reviewIdentity"), ("ci", "ciIdentity"), ("documentation", "instructionFingerprint")):
        categories.append(compare(category, snapshot.get(key), current[category]))
    if head_status in ("unchecked", "not-applicable"):
        dependency = {"category": "dependency", "status": head_status}
    elif changed is None:
        dependency = {"category": "dependency", "status": "unchecked", "note": "the changed paths of the new head are unknown"}
    else:
        manifests = dependency_paths(changed)
        dependency = {"category": "dependency", "status": "invalidated" if manifests else "current", "changedFiles": manifests}
    categories.append(dependency)
    validation = {"category": "validation", "previous": previous_head, "current": head}
    validation_head = commit(repository, current["validation"], "--validation-head")
    if head is None:
        validation["status"] = head_status
    elif validation_head is not None:
        validation.update(validatedHead=validation_head, status="current" if validation_head == head else "invalidated")
    else:
        validation["status"] = "current" if previous_head == head else "invalidated"
    categories.append(validation)
    for entry in categories:
        if entry["status"] == "invalidated":
            entry["action"] = ACTIONS[entry["category"]]
    reopened = None
    if rows is not None and head_status in ("current", "invalidated"):
        reopened = []
        for paths in rows:
            touched = sorted({path for entry in paths for path in touches(entry, changed or [])})
            if changed is None or touched:
                reopened.append({"files": paths, "changedPaths": touched if changed is not None else None})
    return {
        "complete": any(entry["status"] in ("current", "invalidated") for entry in categories),
        "invalidated": [entry["category"] for entry in categories if entry["status"] == "invalidated"],
        "unchecked": [entry["category"] for entry in categories if entry["status"] == "unchecked"],
        "categories": categories,
        "changedPaths": changed,
        "reopenedPlanRows": reopened,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run", required=True, help="Previous immutable run record (runs/<run-id>.json)")
    parser.add_argument("--repository", help="Target checkout, to resolve revisions and list changed paths")
    parser.add_argument("--head", help="Current head: a revision with --repository, else a full SHA")
    parser.add_argument("--base", help="Current base: a revision with --repository, else a full SHA")
    parser.add_argument("--jira-updated-at", help="Current Jira updated time, ISO-8601")
    parser.add_argument("--review-identity", help="Current review identity, as the run record writes it")
    parser.add_argument("--ci-identity", help="Current CI identity, as the run record writes it")
    parser.add_argument("--fingerprint", help="Current scoped instruction fingerprint (sha256:<hex>)")
    parser.add_argument("--validation-head", help="Head on which newer validation evidence ran")
    parser.add_argument("--plan", help="Run-scoped implementation plan whose Affected areas rows to reopen")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    current = {
        "head": args.head,
        "base": args.base,
        "jira": args.jira_updated_at,
        "review": args.review_identity,
        "ci": args.ci_identity,
        "documentation": args.fingerprint,
        "validation": args.validation_head,
    }
    try:
        snapshot = load_snapshot(Path(args.run))
        rows = plan_rows(Path(args.plan)) if args.plan else None
        repository = Path(args.repository) if args.repository else None
        result = evaluate(snapshot, current, repository, rows)
    except (InvalidationError, FreshnessError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps({"run": Path(args.run).as_posix(), **result}, indent=2))
    if not result["complete"]:
        print("no category was checked: pass at least one current identity (--head, --base, --jira-updated-at, ...)", file=sys.stderr)
        return 2
    return 1 if result["invalidated"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
