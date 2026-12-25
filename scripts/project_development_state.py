#!/usr/bin/env python3
"""Generate deterministic state.json projections from immutable development run records."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path


class ProjectionError(RuntimeError):
    pass


_PATTERNS = (
    (re.compile(r"^(\d{8}T\d{6}Z)(?:-|$)"), "%Y%m%dT%H%M%SZ"),
    (re.compile(r"^(\d{8}T\d{6}-\d{4})(?:-|$)"), "%Y%m%dT%H%M%S%z"),
    (re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{6}Z)(?:-|$)"), "%Y-%m-%dT%H%M%SZ"),
    (re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-\d{4})(?:-|$)"), "%Y-%m-%dT%H-%M-%S%z"),
)
# The single run-ID grammar: this script must run alone on fetched development history,
# so the other development scripts import it from here. A run ID can also name a
# Git branch, so the forms Git refuses (`..`, a trailing `.` or `.lock`) are
# excluded.
RUN_ID_RE = re.compile(r"^(?!.*\.\.)(?!.*\.lock$)(?!.*\.$)[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
# The follow-up grammar, shared the same way: a run opens `{id, summary}` under
# `followUps`, and a later run closes it with the ref `<run-id>#<id>`.
FOLLOW_UP_ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
FOLLOW_UP_REF_RE = re.compile(r"(?P<run>[^#\s]+)#(?P<id>[^#\s]+)")
# The one responsible-skill rule of a record's `workflow`: its leading skill name,
# so `a -> b`, `a→b`, `a, b`, `a + b` and `a/b` all name `a`. Every reader shares it.
SKILL_NAME_RE = re.compile(r"[A-Za-z0-9]+(?:[-_:][A-Za-z0-9]+)*")
# `local-uncommitted` is valid only for a local-agent profile, whose evidence publication is still pending;
# the projection reads it as `partial`.
LOCAL_UNCOMMITTED = "local-uncommitted"


def responsible_skill(workflow: object) -> str | None:
    """The skill a run record's `workflow` names as responsible: its leading skill name, or None without one."""
    match = SKILL_NAME_RE.match(workflow.strip()) if isinstance(workflow, str) else None
    return match.group(0) if match else None


def validate_run_id(run_id: object, path: Path) -> str:
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise ProjectionError(f"invalid runId: {path}")
    return run_id


def parse_follow_up_ref(ref: object) -> tuple[str, str] | None:
    """The `(run ID, follow-up id)` of a `<run-id>#<id>` ref, or None when the ref breaks the grammar."""
    match = FOLLOW_UP_REF_RE.fullmatch(ref) if isinstance(ref, str) else None
    if match is None or not RUN_ID_RE.fullmatch(match["run"]) or not FOLLOW_UP_ID_RE.fullmatch(match["id"]):
        return None
    return match["run"], match["id"]


def _iso(value: object, field: str, path: Path) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ProjectionError(f"invalid {field}: {path}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ProjectionError(f"invalid {field}: {path}") from exc
    if parsed.tzinfo is None:
        raise ProjectionError(f"timezone required for {field}: {path}")
    return parsed


def run_id_time(run_id: str) -> datetime | None:
    """The time that prefixes a run ID in one of the four forms, or None, so a lenient reader can order any record."""
    for pattern, fmt in _PATTERNS:
        match = pattern.match(run_id)
        if match:
            try:
                parsed = datetime.strptime(match.group(1), fmt)
            except ValueError:
                return None
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def _run_id_time(run_id: str, path: Path) -> datetime:
    parsed = run_id_time(run_id)
    if parsed is not None:
        return parsed
    if any(pattern.match(run_id) for pattern, _ in _PATTERNS):
        raise ProjectionError(f"invalid runId timestamp: {path}")
    raise ProjectionError(f"no verified temporal identity for run: {path}")


def run_timestamp(data: dict, run_id: str, path: Path) -> datetime:
    validate_run_id(run_id, path)
    for field in ("completedAt", "createdAt", "startedAt"):
        parsed = _iso(data.get(field), field, path)
        if parsed is not None:
            return parsed
    return _run_id_time(run_id, path)


EXPLICIT_REPOSITORY_STATUSES = {"repository-complete", "partial", "blocked"}
LOCAL_AGENT_PROFILES = {"chatgpt-local", "codex-local", "claude-local", "copilot-local", "antigravity-local", "claude-app"}
LEGACY_COMPLETE_RESULTS = {"completed", "success", "passed"}
LEGACY_BLOCKED_RESULTS = {"blocked", "failed", "error"}


def _schema_version(run: dict, path: Path) -> int:
    value = run.get("schemaVersion", 1)
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ProjectionError(f"Invalid schemaVersion in {path}: {value!r}")
    return value


def repository_status(run: dict, path: Path) -> str:
    schema_version = _schema_version(run, path)
    explicit = run.get("repositoryStatus")
    if explicit is not None:
        if explicit == LOCAL_UNCOMMITTED and run.get("runtimeProfile") in LOCAL_AGENT_PROFILES:
            return "partial"
        if explicit not in EXPLICIT_REPOSITORY_STATUSES:
            raise ProjectionError(f"Invalid repositoryStatus in {path}: {explicit!r}")
        return explicit
    if schema_version >= 3:
        raise ProjectionError(f"Run schemaVersion {schema_version} requires repositoryStatus: {path}")
    result = run.get("result")
    if result in LEGACY_COMPLETE_RESULTS:
        return "repository-complete"
    if result in LEGACY_BLOCKED_RESULTS:
        return "blocked"
    return "legacy-unknown"


def load_runs(runs_dir: Path) -> list[tuple[datetime, Path, dict]]:
    if not runs_dir.is_dir():
        raise ProjectionError(f"Runs directory not found: {runs_dir}")
    runs: list[tuple[datetime, Path, dict]] = []
    for path in sorted(runs_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ProjectionError(f"Invalid run JSON {path}: {exc}") from exc
        if not isinstance(data, dict):
            raise ProjectionError(f"Run record is not a JSON object: {path}")
        run_id = validate_run_id(data.get("runId"), path)
        timestamp = run_timestamp(data, run_id, path)
        repository_status(data, path)
        runs.append((timestamp, path, data))
    if not runs:
        raise ProjectionError(f"No immutable run records found in {runs_dir}")
    return runs


def build_projection(runs: list[tuple[datetime, Path, dict]]) -> dict:
    _, path, latest = max(runs, key=lambda item: (item[0], item[2]["runId"]))
    target = latest.get("target") or {}
    snapshot = latest.get("sourceSnapshot") or latest.get("snapshot") or {}
    for name, value in (("target", target), ("sourceSnapshot", snapshot)):
        if not isinstance(value, dict):
            raise ProjectionError(f"{path}: {name} must be an object")
    processed_head = (
        latest.get("processedHead")
        or snapshot.get("finalHead")
        or snapshot.get("processedHead")
        or snapshot.get("headSha")
        or snapshot.get("validatedSubstantiveHead")
        or snapshot.get("finalRepositoryHead")
        or latest.get("validatedHead")
    )
    plan_path = latest.get("planPath")
    if not plan_path and not ("planPath" in latest and plan_path is None):
        if _schema_version(latest, path) >= 2:
            plan_path = f"plans/{latest['runId']}/implementation-plan.md"
        else:
            plan_path = "implementation-plan.md"

    aliases = target.get("aliases") or []
    return {
        "schemaVersion": 2,
        "projectionVersion": 3,
        "generatedFromRunId": latest["runId"],
        "target": {
            "repository": target.get("repository"),
            "pullRequest": target.get("pullRequest"),
            "headBranch": target.get("headBranch") or target.get("branch"),
            "baseBranch": target.get("baseBranch"),
            "jiraKey": target.get("jiraKey"),
            "aliases": aliases,
        },
        "latest": {
            "runId": latest["runId"],
            "completedAt": latest.get("completedAt"),
            "workflow": latest.get("workflow"),
            "result": latest.get("result"),
            "repositoryStatus": repository_status(latest, path),
            "processedHead": processed_head,
            "planPath": plan_path,
            "runPath": f"runs/{path.name}",
        },
    }


def encode(data: dict) -> str:
    return json.dumps(data, indent=2, sort_keys=True) + "\n"


def render_target(target_dir: Path) -> str:
    runs = load_runs(target_dir / "runs")
    return encode(build_projection(runs))


def projection_targets(root: Path) -> list[Path]:
    if not root.is_dir():
        raise ProjectionError(f"Development root not found: {root}")
    targets = sorted(
        runs_dir.parent
        for runs_dir in root.rglob("runs")
        if runs_dir.is_dir() and any(runs_dir.glob("*.json"))
    )
    if not targets:
        raise ProjectionError(f"No immutable development run directories found under {root}")
    return targets


def materialize_root(root: Path) -> int:
    targets = projection_targets(root)
    for target in targets:
        state_path = target / "state.json"
        state_path.write_text(render_target(target), encoding="utf-8")
    return len(targets)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("target_dir", nargs="?", help="Target state directory containing runs/")
    parser.add_argument("--write", action="store_true", help="Write the rendered projection")
    parser.add_argument("--check", action="store_true", help="Require the selected projection output to match")
    parser.add_argument("--output", help="Projection output path; defaults to target_dir/state.json")
    parser.add_argument(
        "--materialize-root",
        help="Materialize state.json beside every runs/ directory under this development root",
    )
    args = parser.parse_args()

    if args.materialize_root:
        if args.target_dir or args.output or args.write or args.check:
            parser.error("--materialize-root cannot be combined with target_dir, --output, --write, or --check")
        try:
            count = materialize_root(Path(args.materialize_root))
        except ProjectionError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"Materialized {count} development state projections.")
        return 0
    if args.output and not (args.write or args.check):
        parser.error("--output requires --write or --check")

    if not args.target_dir:
        parser.error("target_dir is required unless --materialize-root is used")

    target_dir = Path(args.target_dir)
    state_path = Path(args.output) if args.output else target_dir / "state.json"
    try:
        rendered = render_target(target_dir)
    except ProjectionError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.check:
        if not state_path.is_file():
            print(f"State projection not found: {state_path}", file=sys.stderr)
            return 2
        current = state_path.read_text(encoding="utf-8")
        if current != rendered:
            print(f"State projection drift: {state_path}", file=sys.stderr)
            return 2

    if args.write:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(rendered, encoding="utf-8")

    if not args.write or not args.check:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
