#!/usr/bin/env python3
"""Start, check, and resume Agent Context development runs.

Applies `docs/development-workflows.md` section 1 and
`docs/development-mutation-protocol.md` sections 3, 10, and 11:

- `new` creates the UTC run ID `YYYYMMDDTHHMMSSZ-<slug>` and selects one target
  directory: `pr-<number>` for the open pull request, else `tasks/<jira-key>`,
  else `branches/<encoded-branch>`. With `--write-plan`, it also writes the
  implementation plan from the template, and with `--write-delivery-plan` the
  `task-delivery-controller` delivery plan next to it; it never replaces an
  existing plan.
- `validate` checks new schema-3 run records strictly.
- `pending` lists the implementation plans of a target directory that no
  repository-complete run record covers, as interruption recovery requires,
  and under `closed` those that a later record closed through `closesPlans`.
- `metrics` measures a run at close from its Claude Code session transcript
  (`claude_transcripts.py`), between the record's `startedAt` and
  `completedAt`, and writes the record's `metrics` block: tokens by skill,
  human messages, interrupts, review verdicts, gate refusals, minutes from
  first commit to push, and the final report's required actions. Run it before
  `publish`; `delivery_scorecard.py` aggregates the blocks. A published record
  is immutable: `--correction "<reason>"` measures it again and writes a
  metrics correction `<target>/metrics/<run-id>/<UTC stamp>.json` beside it
  instead, which `publish` validates and publishes and the scorecard prefers.

`validate` also requires that the leading skill name of `workflow`
(`responsible_skill` of `project_development_state.py`, the rule every reader
uses) is a route owner of `.agents/routing.json` or a skill under
`.agents/skills`.

The run-ID and follow-up grammars live in `project_development_state.py`, which
must run alone on fetched development history.

Usage:
  python scripts/dev_run.py new --repository wbl-org/agent-context --branch main --slug fix-grid
  python scripts/dev_run.py new --repository owner/repo --pull-request 12 --jira-key PROJ-4 --slug follow-up --write-plan
  python scripts/dev_run.py new --repository owner/repo --jira-key PROJ-4 --slug deliver-export --write-plan --write-delivery-plan
  python scripts/dev_run.py validate logs/Development/owner__repo/pr-12/runs/<run-id>.json
  python scripts/dev_run.py pending logs/Development/owner__repo/pr-12 [--run-id <run-id>]
  python scripts/dev_run.py metrics <run record> [--session-id <id>] [--blocking <action>] [--non-blocking <action>] [--no-required-actions] [--correction <reason>]
  python scripts/dev_run.py publish <snapshot root>/logs/Development/owner__repo/pr-12/metrics/<run-id>/<stamp>.json
  python scripts/dev_run.py publish <snapshot root>/logs/Development/owner__repo/pr-12/plans/<run-id>/implementation-plan.md
  python scripts/dev_run.py publish <snapshot root>/logs/Development/owner__repo/pr-12/runs/<run-id>.json --base <commit>
  python scripts/dev_run.py publish <run record> --base <commit> --allow-unrelated --include <path>

Each command finds its Agent Context checkout from the script's own location, so
call it by its full path from any directory, without `cd`.

`publish` validates the plans and run records of one run in an evidence snapshot,
then publishes them in one commit. A file outside the snapshot's synchronized
target moves to a new snapshot of the run's target directory first. A run record
needs `--base`: it must also pass `validate_local_handoff.py` in `--repository-root`,
else in the working directory's checkout when it is a worktree of this
repository, else in this script's checkout; without `--base`, `publish` refuses
it unless `--no-handoff` states that the handoff is deliberately unchecked. A run
of another repository, such as an application, is checked in that repository's
checkout: `--target-root`, else the working directory's checkout when its
remotes include the record's target repository; `--base` is then a commit of
that checkout, and `--repository-root` stays the Agent Context checkout. The
handoff check may take `--handoff-timeout` seconds, 600 by default. Plans
and metrics corrections publish without either option. Every run record must also pass
`pipeline_gate.py`: a repository-complete record with commits carries the
evidence of the regression, review and test gates, or a waiver line. A failed
check publishes nothing.

Exit status: 0 on success, 1 when a record is invalid or the plan already
exists, 2 on invalid arguments, unreadable inputs, or a refused publication.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from branch_name import JIRA_KEY_PATTERN
from check_repository_context import origin_repository
from compact_receipt import record_errors as receipt_record_errors
from env_preflight import ACCESS_PREFIX, NEEDS as ENVIRONMENT_NEEDS
from evidence_store import EvidenceError, evidence_location
from pipeline_gate import gate_errors
from project_development_state import (
    FOLLOW_UP_ID_RE,
    LOCAL_AGENT_PROFILES,
    LOCAL_UNCOMMITTED,
    RUN_ID_RE,
    ProjectionError,
    load_runs,
    parse_follow_up_ref,
    repository_status,
    responsible_skill,
)
from repository_identity import AGENT_CONTEXT_REPOSITORY, REPOSITORY_PATTERN, evidence_directory_name, same_repository
from script_helpers import has_text as _text
from script_helpers import run_bounded

CHECKOUT = Path(__file__).resolve().parents[1]
PUBLISH_MESSAGE = "docs(logs): save execution evidence"
# A whole handoff validation runs several Git commands, each bounded by the
# generic per-command timeout, so it needs a larger bound of its own.
HANDOFF_TIMEOUT_SECONDS = 600
DEVELOPMENT_ROOT = PurePosixPath("logs/Development")
PLAN_TEMPLATE = PurePosixPath("templates/development/implementation-plan.md")
COMPACT_TEMPLATE = PurePosixPath("templates/development/compact-receipt.md")
DELIVERY_TEMPLATE = PurePosixPath("templates/development/delivery-plan.md")
INSTRUCTION_INDEX = PurePosixPath(".agents/instruction-index.json")
ROUTING = PurePosixPath(".agents/routing.json")
SKILLS = PurePosixPath(".agents/skills")
SLUG_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
PULL_REQUEST_DIRECTORY_PATTERN = re.compile(r"pr-([1-9][0-9]*)")
PLAN_PATH_PATTERN = re.compile(r"plans/([^/]+)/(?:implementation|review)-plan\.md")
CLOSED_PLAN_PATTERN = re.compile(r"plans/([^/]+)/implementation-plan\.md")
SHA_PATTERN = re.compile(r"[0-9a-f]{40}")
FINGERPRINT_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
REPOSITORY_STATUSES = ("repository-complete", "partial", "blocked", LOCAL_UNCOMMITTED)
SNAPSHOT_SHA_FIELDS = ("previousHead", "processedHead", "baseSha", "releaseSourceSha")
LIST_FIELDS = ("filesInspected", "filesModified", "commitsCreated", "validation", "remainingItems", "limitations")
PLAN_RESOLUTIONS = ("superseded", "completed", "abandoned")


class DevRunError(RuntimeError):
    pass


def new_run_id(slug: str, now: datetime | None = None) -> str:
    if not SLUG_PATTERN.fullmatch(slug):
        raise DevRunError(f"the slug must be lowercase kebab case: {slug!r}")
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    run_id = f"{moment:%Y%m%dT%H%M%SZ}-{slug}"
    if not RUN_ID_RE.fullmatch(run_id):
        raise DevRunError(f"the run ID is longer than 128 characters: {run_id}")
    return run_id


def encode_branch(name: str) -> str:
    return quote(name, safe="")


def repository_directory(repository: str) -> str:
    if not REPOSITORY_PATTERN.fullmatch(repository):
        raise DevRunError(f"the repository must be <owner>/<repository>: {repository!r}")
    return evidence_directory_name(repository)


def target_directory(
    repository: str,
    pull_request: int | None = None,
    jira_key: str | None = None,
    branch: str | None = None,
) -> PurePosixPath:
    """Select the one target directory in the section 1 precedence order."""
    base = DEVELOPMENT_ROOT / repository_directory(repository)
    if pull_request is not None:
        if pull_request < 1:
            raise DevRunError(f"the pull request number must be positive: {pull_request}")
        return base / f"pr-{pull_request}"
    if jira_key is not None:
        if not JIRA_KEY_PATTERN.fullmatch(jira_key):
            raise DevRunError(f"the Jira key is not an uppercase issue key: {jira_key!r}")
        return base / "tasks" / jira_key
    if branch:
        return base / "branches" / encode_branch(branch)
    raise DevRunError("a pull request, a Jira key, or a branch is required")


def run_paths(run_id: str, directory: PurePosixPath) -> dict[str, str]:
    return {
        "runId": run_id,
        "targetDirectory": directory.as_posix(),
        "planPath": (directory / "plans" / run_id / "implementation-plan.md").as_posix(),
        "runPath": (directory / "runs" / f"{run_id}.json").as_posix(),
    }


def render_plan(template: str, run_id: str, repository: str, created_at: str) -> str:
    """Fill the deterministic identity fields of a plan template."""
    replacements = [
        ("`<run-id>`", f"`{run_id}`"),
        ("`<owner>/<repository>`", f"`{repository}`"),
        ("`<ISO-8601 timestamp>`", f"`{created_at}`"),
    ]
    for placeholder, value in replacements:
        if template.count(placeholder) != 1:
            raise DevRunError(f"the plan template no longer holds exactly one {placeholder}")
        template = template.replace(placeholder, value)
    return template


def write_plan(root: Path, paths: dict[str, str], text: str, key: str = "planPath") -> None:
    plan = root / paths[key]
    plan.parent.mkdir(parents=True, exist_ok=True)
    try:
        with plan.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except FileExistsError as error:
        raise FileExistsError(f"the plan already exists: {paths[key]}") from error


def load_index(root: Path) -> dict[str, set[str]]:
    """The modes and runtime profiles of the instruction index, and the skills a record's `workflow` may name."""
    try:
        index = json.loads((root / INSTRUCTION_INDEX).read_text(encoding="utf-8"))
        loaded = {"modes": set(index["modes"]), "runtimeProfiles": set(index["runtimeProfiles"])}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise DevRunError(
            f"cannot read {INSTRUCTION_INDEX} under {root}: {error}; --repository-root names the Agent Context checkout"
            " (dev_run.py publish takes an application checkout as --target-root)"
        ) from error
    skills = known_skills(root)
    if skills is not None:
        loaded["skills"] = skills
    return loaded


def known_skills(root: Path) -> set[str] | None:
    """The route owners and per-skill efforts of `.agents/routing.json`, and every skill directory under `.agents/skills`.

    None when the checkout has no routing registry, such as a minimal test root: `workflow` is then not checked.
    """
    if not (root / ROUTING).is_file():
        return None
    try:
        routing = json.loads((root / ROUTING).read_text(encoding="utf-8"))
        skills = {route["ownerSkill"] for route in routing["routes"] if isinstance(route.get("ownerSkill"), str)}
        skills.update(routing.get("skillEfforts") or {})
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise DevRunError(f"cannot read {ROUTING} under {root}: {error}") from error
    skills.update(path.parent.name for path in (root / SKILLS).rglob("SKILL.md"))
    return skills


def _instant(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _target_errors(target: object, directory: Path) -> list[str]:
    if not isinstance(target, dict):
        return ["target must be an object"]
    repository = target.get("repository")
    if not isinstance(repository, str) or not REPOSITORY_PATTERN.fullmatch(repository):
        return ["target.repository must be <owner>/<repository>"]
    name, parent = directory.name, directory.parent
    pull_request = PULL_REQUEST_DIRECTORY_PATTERN.fullmatch(name)
    # The parent decides first: a branch or task may itself be named `pr-<number>`.
    if parent.name == "tasks":
        owner_directory, expected = parent.parent.name, ("jiraKey", name)
    elif parent.name == "branches":
        owner_directory, expected = parent.parent.name, None
    elif pull_request:
        owner_directory, expected = parent.name, ("pullRequest", int(pull_request.group(1)))
    else:
        return ["the record is not under pr-<number>, tasks/<jira-key>, or branches/<encoded-branch>"]
    errors = []
    if owner_directory != evidence_directory_name(repository):
        errors.append(f"target.repository {repository} does not match the directory {owner_directory}")
    if expected is not None:
        if target.get(expected[0]) != expected[1]:
            errors.append(f"target.{expected[0]} must be {expected[1]!r} in {name}")
        return errors
    branches = [target.get(field) for field in ("branch", "headBranch")]
    if name not in {encode_branch(branch) for branch in branches if isinstance(branch, str)}:
        errors.append(f"target.branch does not encode to the directory {name}")
    return errors


def _snapshot_errors(snapshot: object) -> list[str]:
    if not isinstance(snapshot, dict):
        return ["sourceSnapshot must be an object"]
    errors = []
    fingerprint = snapshot.get("instructionFingerprint")
    if not isinstance(fingerprint, str) or not FINGERPRINT_PATTERN.fullmatch(fingerprint):
        errors.append("sourceSnapshot.instructionFingerprint must be sha256:<64 hex digits>")
    for field in SNAPSHOT_SHA_FIELDS:
        value = snapshot.get(field)
        if value is not None and not (isinstance(value, str) and SHA_PATTERN.fullmatch(value)):
            errors.append(f"sourceSnapshot.{field} must be null or a full commit SHA")
    return errors


def _session_errors(session: object) -> list[str]:
    """The optional client session that ran the run: null, or `client` and `id`."""
    if session is None:
        return []
    if not isinstance(session, dict):
        return ["session must be null or an object with client and id"]
    errors = []
    client = session.get("client")
    if not isinstance(client, str) or not client.strip():
        errors.append("session.client must be a non-empty string")
    identifier = session.get("id")
    if not isinstance(identifier, str) or not SESSION_ID_PATTERN.fullmatch(identifier):
        errors.append("session.id must be a session identifier")
    return errors


def follow_up_errors(record: dict) -> list[str]:
    """Strict checks of the optional follow-up fields.

    `followUps` lists the follow-ups a run opens, each `{id, summary}` with an id
    unique in the run. Records are immutable, so a later run closes one through
    `closesFollowUps`, each `{ref: "<opening run ID>#<id>", resolution}`; a run
    never closes its own follow-up. `development_followups.py` reads both.
    """
    errors = []
    opened = record.get("followUps")
    if opened is not None:
        if not isinstance(opened, list):
            errors.append("followUps must be a list")
        else:
            seen: set[str] = set()
            for position, entry in enumerate(opened):
                identifier = entry.get("id") if isinstance(entry, dict) else None
                if not isinstance(identifier, str) or len(identifier) > 64 or not FOLLOW_UP_ID_RE.fullmatch(identifier):
                    errors.append(f"followUps[{position}].id must be a lowercase kebab-case slug of at most 64 characters")
                elif identifier in seen:
                    errors.append(f"followUps[{position}].id {identifier} is not unique")
                else:
                    seen.add(identifier)
                if not isinstance(entry, dict) or not _text(entry.get("summary")):
                    errors.append(f"followUps[{position}].summary must be a non-empty string")
    closed = record.get("closesFollowUps")
    if closed is not None:
        if not isinstance(closed, list):
            errors.append("closesFollowUps must be a list")
        else:
            for position, entry in enumerate(closed):
                parsed = parse_follow_up_ref(entry.get("ref") if isinstance(entry, dict) else None)
                if parsed is None:
                    errors.append(f"closesFollowUps[{position}].ref must be <run-id>#<follow-up id>")
                elif parsed[0] == record.get("runId"):
                    errors.append(f"closesFollowUps[{position}].ref cannot close a follow-up of the same run")
                if not isinstance(entry, dict) or not _text(entry.get("resolution")):
                    errors.append(f"closesFollowUps[{position}].resolution must be a non-empty string")
    return errors


BLOCKED_NEED_RESOLUTIONS = ("repaired", "waited", "unresolved")


def blocked_need_errors(blocked: object) -> list[str]:
    """Strict checks of the optional `blockedNeeds` field.

    It copies the `blockedNeeds` of `env_preflight.py` reports: each need blocked at
    its first check as `{need, detail, resolution}`, with a need the preflight knows
    and a resolution among `repaired`, `waited` and `unresolved`.
    """
    if blocked is None:
        return []
    if not isinstance(blocked, list):
        return ["blockedNeeds must be a list"]
    errors = []
    for position, entry in enumerate(blocked):
        field = f"blockedNeeds[{position}]"
        if not isinstance(entry, dict):
            errors.append(f"{field} must be an object")
            continue
        need = entry.get("need")
        access = isinstance(need, str) and need.startswith(ACCESS_PREFIX) and need.removeprefix(ACCESS_PREFIX).strip()
        if need not in ENVIRONMENT_NEEDS and not access:
            errors.append(f"{field}.need must be one of {', '.join(ENVIRONMENT_NEEDS)} or {ACCESS_PREFIX}<id>")
        if not _text(entry.get("detail")):
            errors.append(f"{field}.detail must be a non-empty string")
        if entry.get("resolution") not in BLOCKED_NEED_RESOLUTIONS:
            errors.append(f"{field}.resolution must be one of {', '.join(BLOCKED_NEED_RESOLUTIONS)}")
    return errors


def _own_plans(record: dict) -> set[str]:
    """The plans a record covers: its run's plan and the plan its `planPath` names."""
    plans = {f"plans/{record.get('runId')}/implementation-plan.md"}
    if isinstance(record.get("planPath"), str):
        plans.add(record["planPath"])
    return plans


def plan_closure_errors(record: dict, path: Path) -> list[str]:
    """Strict checks of the optional `closesPlans` field.

    A published plan is immutable, so a later run closes a plan that no
    repository-complete record will cover through `closesPlans`, each
    `{planPath, resolution, supersededBy, reason}` with a resolution of
    `PLAN_RESOLUTIONS`. `superseded` names the run that replaced the plan, this
    one or another record of the target; the other resolutions take no
    `supersededBy`. A run never closes its own plan. `pending` reads the field.
    """
    closures = record.get("closesPlans")
    if closures is None:
        return []
    if not isinstance(closures, list):
        return ["closesPlans must be a list"]
    errors = []
    run_id = record.get("runId")
    own = _own_plans(record)
    in_runs = path.parent.name == "runs"
    seen: set[str] = set()
    for position, entry in enumerate(closures):
        field = f"closesPlans[{position}]"
        if not isinstance(entry, dict):
            errors.append(f"{field} must be an object")
            continue
        plan = entry.get("planPath")
        match = CLOSED_PLAN_PATTERN.fullmatch(plan) if isinstance(plan, str) else None
        if match is None or not RUN_ID_RE.fullmatch(match.group(1)):
            errors.append(f"{field}.planPath must be plans/<run-id>/implementation-plan.md")
        elif plan in own:
            errors.append(f"{field}.planPath cannot close this run's own plan")
        elif plan in seen:
            errors.append(f"{field}.planPath {plan} is listed twice")
        elif in_runs and not (path.parent.parent / plan).is_file():
            errors.append(f"{field}.planPath does not exist: {plan}")
        if isinstance(plan, str):
            seen.add(plan)
        resolution, superseded_by = entry.get("resolution"), entry.get("supersededBy")
        if resolution not in PLAN_RESOLUTIONS:
            errors.append(f"{field}.resolution must be one of {', '.join(PLAN_RESOLUTIONS)}")
        elif resolution != "superseded":
            if superseded_by is not None:
                errors.append(f"{field}.supersededBy is only allowed with the resolution superseded")
        elif not isinstance(superseded_by, str) or not RUN_ID_RE.fullmatch(superseded_by):
            errors.append(f"{field}.supersededBy must be the run ID that replaced the plan")
        elif match is not None and superseded_by == match.group(1):
            errors.append(f"{field}.supersededBy cannot be the closed plan's own run")
        elif superseded_by != run_id and in_runs and not (path.parent / f"{superseded_by}.json").is_file():
            errors.append(f"{field}.supersededBy names no run record of this target: {superseded_by}")
        if not _text(entry.get("reason")):
            errors.append(f"{field}.reason must be a non-empty string")
    return errors


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def metrics_errors(metrics: object) -> list[str]:
    """Strict checks of the optional `metrics` block that `metrics` writes at close.

    It holds counts, plus the final report's action lines: `source` (where they come from), `tokens` (`total`,
    `weighted`, `bySkill`), `humanMessages`, `interrupts`, `reviews` (`verdicts`,
    `revise`), `gateRefusals`, `minutesFirstCommitToPush` (null without a push
    after a commit), `requiredActions` (`blocking` and `nonBlocking` lines), and the
    optional `minutesToPlan`, `minutesLastPushToClose` and `defectsAfterReview`,
    absent from older records, and `recoveries`, which only older records hold.
    """
    if metrics is None:
        return []
    if not isinstance(metrics, dict):
        return ["metrics must be null or an object"]
    errors = []
    source = metrics.get("source")
    if not isinstance(source, dict) or not _text(source.get("kind")):
        errors.append("metrics.source.kind must be a non-empty string")
    tokens = metrics.get("tokens")
    if not isinstance(tokens, dict) or not all(_count(tokens.get(field)) for field in ("total", "weighted")):
        errors.append("metrics.tokens must hold non-negative integers total and weighted")
    elif not isinstance(tokens.get("bySkill"), dict) or not all(
        _text(name) and _count(value) for name, value in tokens["bySkill"].items()
    ):
        errors.append("metrics.tokens.bySkill must map skill names to non-negative integers")
    for field in ("humanMessages", "interrupts", "gateRefusals"):
        if not _count(metrics.get(field)):
            errors.append(f"metrics.{field} must be a non-negative integer")
    for field in ("recoveries", "defectsAfterReview"):
        if field in metrics and not _count(metrics[field]):
            errors.append(f"metrics.{field} must be a non-negative integer when present")
    reviews = metrics.get("reviews")
    if not isinstance(reviews, dict) or not all(_count(reviews.get(field)) for field in ("verdicts", "revise")):
        errors.append("metrics.reviews must hold non-negative integers verdicts and revise")
    elif reviews["revise"] > reviews["verdicts"]:
        errors.append("metrics.reviews.revise cannot exceed metrics.reviews.verdicts")
    for field in ("minutesFirstCommitToPush", "minutesToPlan", "minutesLastPushToClose"):
        minutes = metrics.get(field)
        if minutes is not None and (isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes < 0):
            errors.append(f"metrics.{field} must be null or a non-negative number")
    actions = metrics.get("requiredActions")
    if not isinstance(actions, dict) or not all(
        isinstance(actions.get(field), list) and all(_text(line) for line in actions[field]) for field in ("blocking", "nonBlocking")
    ):
        errors.append("metrics.requiredActions must hold blocking and nonBlocking lists of non-empty strings")
    return errors


def check_required_actions(blocking: list[str], non_blocking: list[str]) -> None:
    """Refuse an action line made only of digits: the flags take the action text, never a count."""
    for line in [*blocking, *non_blocking]:
        if line.strip().isdigit():
            raise DevRunError(f"a required action cannot be only digits: {line!r}")


def fill_metrics(path: Path, session_id: str, projects_root: Path, blocking: list[str], non_blocking: list[str]) -> dict:
    """Measure a run from its session transcript and write the `metrics` block into its record.

    The window is the record's `startedAt` to `completedAt`; the record is rewritten only
    when the session has a transcript and the block is valid.
    """
    from claude_transcripts import run_metrics

    check_required_actions(blocking, non_blocking)
    if not SESSION_ID_PATTERN.fullmatch(session_id):
        raise DevRunError(f"invalid session id {session_id!r}")
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise DevRunError(f"{path} is not a run record")
    started, completed = _instant(record.get("startedAt")), _instant(record.get("completedAt"))
    if started is None or completed is None or completed < started:
        raise DevRunError("the record needs startedAt and completedAt, completedAt not before startedAt")
    metrics = run_metrics(projects_root, session_id, started, completed)
    if metrics is None:
        raise DevRunError(f"no transcript of session {session_id} under {projects_root}")
    metrics["requiredActions"] = {"blocking": blocking, "nonBlocking": non_blocking}
    errors = metrics_errors(metrics)
    if errors:
        raise DevRunError("; ".join(errors))
    record["metrics"] = metrics
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return metrics


def correction_path(record_path: Path, run_id: str, corrected_at: datetime) -> Path:
    """Where a metrics correction of `run_id` goes: `<target>/metrics/<run-id>/<UTC stamp>.json`."""
    return record_path.parent.parent / "metrics" / run_id / f"{corrected_at.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}.json"


def correct_metrics(
    path: Path, session_id: str, projects_root: Path, blocking: list[str], non_blocking: list[str], reason: str,
    now: datetime | None = None, no_required_actions: bool = False,
) -> tuple[dict, Path]:
    """Measure a published run again and write a metrics correction beside its target, leaving the record unchanged.

    A run record is immutable once published, so a corrected `metrics` block goes to its own new file that
    `delivery_scorecard.py` prefers over the record's block, the latest correction first. Without new
    required actions, the record's own are kept, unless `no_required_actions` states empty lists. The file
    is never replaced.
    """
    from claude_transcripts import run_metrics

    check_required_actions(blocking, non_blocking)
    if not _text(reason):
        raise DevRunError("a metrics correction needs a non-empty --reason")
    if not SESSION_ID_PATTERN.fullmatch(session_id):
        raise DevRunError(f"invalid session id {session_id!r}")
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict) or not isinstance(record.get("runId"), str) or path.stem != record["runId"]:
        raise DevRunError(f"{path} is not a run record named after its runId")
    started, completed = _instant(record.get("startedAt")), _instant(record.get("completedAt"))
    if started is None or completed is None or completed < started:
        raise DevRunError("the record needs startedAt and completedAt, completedAt not before startedAt")
    metrics = run_metrics(projects_root, session_id, started, completed)
    if metrics is None:
        raise DevRunError(f"no transcript of session {session_id} under {projects_root}")
    previous = record.get("metrics") if isinstance(record.get("metrics"), dict) else {}
    kept = previous.get("requiredActions") if not blocking and not non_blocking and not no_required_actions else None
    metrics["requiredActions"] = kept if isinstance(kept, dict) else {"blocking": blocking, "nonBlocking": non_blocking}
    moment = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    correction = {
        "schemaVersion": 1,
        "runId": record["runId"],
        "correctedAt": moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "reason": reason.strip(),
        "metrics": metrics,
    }
    target = correction_path(path, record["runId"], moment)
    errors = correction_errors(correction, target)
    if errors:
        raise DevRunError("; ".join(errors))
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(correction, indent=2, ensure_ascii=False) + "\n")
    except FileExistsError as error:
        raise DevRunError(f"a correction of this second already exists: {target.name}; retry in a second") from error
    return correction, target


def correction_errors(correction: object, path: Path) -> list[str]:
    """Strict checks of a metrics correction stored at `<target>/metrics/<run-id>/<stamp>.json`."""
    if not isinstance(correction, dict):
        return ["the metrics correction is not a JSON object"]
    errors = []
    if correction.get("schemaVersion") != 1:
        errors.append("schemaVersion must be 1")
    run_id = correction.get("runId")
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        errors.append("runId does not match the run-ID grammar")
    elif path.parent.name != run_id or path.parent.parent.name != "metrics":
        errors.append(f"the correction must sit in metrics/{run_id}/")
    elif not (path.parent.parent.parent / "runs" / f"{run_id}.json").is_file():
        errors.append(f"the corrected run record does not exist: runs/{run_id}.json")
    corrected = _instant(correction.get("correctedAt"))
    if corrected is None:
        errors.append("correctedAt must be an ISO-8601 time with a timezone")
    elif path.stem != f"{corrected.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}":
        errors.append("the file name must be the UTC stamp of correctedAt, YYYYMMDDTHHMMSSZ.json")
    if not _text(correction.get("reason")):
        errors.append("reason must be a non-empty string")
    if correction.get("metrics") is None:
        errors.append("metrics must be an object")
    else:
        errors.extend(metrics_errors(correction.get("metrics")))
    return errors


def _commit_sha(entry: object) -> object:
    return entry.get("sha") if isinstance(entry, dict) else entry


def record_errors(record: object, path: Path, index: dict[str, set[str]]) -> list[str]:
    """Strict schema-3 checks for a new run record stored at `path`."""
    if not isinstance(record, dict):
        return ["the record is not a JSON object"]
    errors = []
    if record.get("schemaVersion") != 3:
        errors.append("schemaVersion must be 3")
    run_id = record.get("runId")
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        errors.append("runId does not match the run-ID grammar")
    elif path.stem != run_id:
        errors.append(f"the file name must be {run_id}.json")
    started, completed = _instant(record.get("startedAt")), _instant(record.get("completedAt"))
    if started is None:
        errors.append("startedAt must be an ISO-8601 time with a timezone")
    if completed is None:
        errors.append("completedAt must be an ISO-8601 time with a timezone")
    if started and completed and completed < started:
        errors.append("completedAt is before startedAt")
    for field in ("workflow", "result"):
        if not isinstance(record.get(field), str) or not record[field].strip():
            errors.append(f"{field} must be a non-empty string")
    skill = responsible_skill(record.get("workflow"))
    if isinstance(record.get("workflow"), str) and record["workflow"].strip() and "skills" in index and skill not in index["skills"]:
        errors.append(f"workflow must start with a route owner or skill of .agents/routing.json or .agents/skills, not {skill!r}")
    for field, allowed in (("mode", index["modes"]), ("runtimeProfile", index["runtimeProfiles"])):
        if record.get(field) not in allowed:
            errors.append(f"{field} must be one of {', '.join(sorted(allowed))}")
    status = record.get("repositoryStatus")
    if status not in REPOSITORY_STATUSES:
        errors.append(f"repositoryStatus must be one of {', '.join(REPOSITORY_STATUSES)}")
    elif status == LOCAL_UNCOMMITTED and record.get("runtimeProfile") not in LOCAL_AGENT_PROFILES:
        errors.append("repositoryStatus local-uncommitted requires a local-agent runtime profile")
    in_runs = path.parent.name == "runs"
    if not in_runs:
        errors.append("the record must sit in a runs directory")
    plan = record.get("planPath")
    # A read-only analysis that changed nothing has no plan to name.
    planless = ("planPath" in record and plan is None and record.get("mode") == "read-only"
                and record.get("filesModified") == [] and record.get("commitsCreated") == [])
    match = PLAN_PATH_PATTERN.fullmatch(plan) if isinstance(plan, str) else None
    if not planless and (match is None or not RUN_ID_RE.fullmatch(match.group(1))):
        errors.append("planPath must be plans/<run-id>/implementation-plan.md or review-plan.md")
    elif not planless and in_runs and not (path.parent.parent / plan).is_file():
        errors.append(f"planPath does not exist: {plan}")
    if in_runs:
        errors.extend(_target_errors(record.get("target"), path.parent.parent))
    errors.extend(_snapshot_errors(record.get("sourceSnapshot")))
    errors.extend(_session_errors(record.get("session")))
    for field in LIST_FIELDS:
        if not isinstance(record.get(field), list):
            errors.append(f"{field} must be a list")
    commits = record.get("commitsCreated")
    if isinstance(commits, list) and not all(
        isinstance(_commit_sha(entry), str) and SHA_PATTERN.fullmatch(_commit_sha(entry)) for entry in commits
    ):
        errors.append("commitsCreated entries must be full commit SHAs or objects with a full sha")
    errors.extend(follow_up_errors(record))
    errors.extend(plan_closure_errors(record, path))
    errors.extend(blocked_need_errors(record.get("blockedNeeds")))
    errors.extend(metrics_errors(record.get("metrics")))
    return errors


def validate_file(path: Path, index: dict[str, set[str]]) -> dict[str, object]:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        errors = [f"cannot read the record: {error}"]
    else:
        errors = record_errors(record, path.resolve(), index)
    return {"path": path.as_posix(), "valid": not errors, "errors": errors}


def _closures(runs: list[tuple[datetime, Path, dict]]) -> dict[str, dict[str, object]]:
    """The earliest closure of each plan under `closesPlans`, read leniently."""
    closures: dict[str, dict[str, object]] = {}
    for _, _, record in sorted(runs, key=lambda item: (item[0], item[2]["runId"])):
        entries = record.get("closesPlans")
        own = _own_plans(record)
        for entry in entries if isinstance(entries, list) else []:
            plan = entry.get("planPath") if isinstance(entry, dict) else None
            if not isinstance(plan, str) or not CLOSED_PLAN_PATTERN.fullmatch(plan) or plan in own:
                continue
            if entry.get("resolution") not in PLAN_RESOLUTIONS:
                continue
            superseded_by, reason = entry.get("supersededBy"), entry.get("reason")
            closures.setdefault(
                plan,
                {
                    "resolution": entry["resolution"],
                    "supersededBy": superseded_by if isinstance(superseded_by, str) else None,
                    "reason": reason.strip() if _text(reason) else None,
                    "closedBy": record["runId"],
                },
            )
    return closures


def plan_states(directory: Path, run_id: str | None = None) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """The pending and the closed plans of `directory`.

    A run record covers its own plan and the plan its `planPath` names, since a
    follow-up run may continue an earlier run's plan. A plan that no
    repository-complete record covers is pending, unless a record closed it
    under `closesPlans`: it is then closed, by its earliest closer.
    """
    runs_directory = directory / "runs"
    runs = load_runs(runs_directory) if any(runs_directory.glob("*.json")) else []
    covering: dict[str, list[tuple[datetime, str, str]]] = {}
    for timestamp, path, record in runs:
        status = repository_status(record, path)
        for plan in _own_plans(record):
            covering.setdefault(plan, []).append((timestamp, f"runs/{path.name}", status))
    closures = _closures(runs)
    pending, closed = [], []
    for plan in sorted((directory / "plans").glob("*/implementation-plan.md")):
        if run_id is not None and plan.parent.name != run_id:
            continue
        relative = f"plans/{plan.parent.name}/implementation-plan.md"
        records = sorted(covering.get(relative, []))
        if any(status == "repository-complete" for _, _, status in records):
            continue
        if relative in closures:
            closed.append({"runId": plan.parent.name, "planPath": relative, **closures[relative]})
            continue
        latest = records[-1] if records else None
        pending.append(
            {
                "runId": plan.parent.name,
                "planPath": relative,
                "latestRunPath": latest[1] if latest else None,
                "status": latest[2] if latest else "no-run-record",
            }
        )
    return pending, closed


def pending_plans(directory: Path, run_id: str | None = None) -> list[dict[str, object]]:
    """Plans of `directory` that no repository-complete run record covers and no record closed."""
    return plan_states(directory, run_id)[0]


def snapshot_of(path: Path) -> Path:
    """The evidence snapshot that holds `path`: its nearest parent with a receipt."""
    for parent in path.parents:
        if (parent / "receipt.json").is_file():
            return parent
    raise ValueError(f"not inside an evidence snapshot: {path}")


def run_id_of(logical: PurePosixPath) -> str:
    """The run that owns a plan, run record, or metrics correction, from its logical path."""
    if logical.parent.name == "runs" and logical.suffix == ".json":
        return logical.stem
    if is_correction(logical):
        return logical.parent.name
    return plan_position(logical)[1]


def plan_position(logical: PurePosixPath) -> tuple[int, str]:
    """The index of a plan's `plans` directory in its parts and the run that owns it, read from its position in the
    target (`evidence_location`), so a branch or task named `plans` is not the plans directory."""
    location = evidence_location(logical)
    if location is None or location[1] != "plans":
        raise ValueError(f"not a plan, run record, or metrics correction: {logical}")
    return location[0], location[2]


def is_correction(path: PurePosixPath | Path) -> bool:
    """Whether `path` is a metrics correction `metrics/<run-id>/<stamp>.json`.

    A run record `runs/<run-id>.json` is never one, even when its target is a branch named `metrics`.
    """
    run_id = path.parent.name
    return (
        path.suffix == ".json"
        and path.parent.parent.name == "metrics"
        and run_id != "runs"
        and RUN_ID_RE.fullmatch(run_id) is not None
    )


def target_of(logical: PurePosixPath) -> PurePosixPath:
    """The target directory that holds the `plans`, `runs`, or `metrics` directory of a logical path."""
    parts = logical.parts
    if logical.parent.name == "runs":
        return PurePosixPath(*parts[:-2])
    if is_correction(logical):
        return PurePosixPath(*parts[:-3])
    return PurePosixPath(*parts[: plan_position(logical)[0]])


def check_fields(files: list[Path], root: Path) -> list[dict[str, object]]:
    """Check the fields of the run records among `files`, then of the metrics corrections."""
    records = [path for path in files if path.parent.name == "runs"]
    results = [validate_file(path, load_index(root)) for path in records] if records else []
    for path in files:
        if is_correction(path):
            try:
                errors = correction_errors(json.loads(path.read_text(encoding="utf-8")), path.resolve())
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
                errors = [f"cannot read the metrics correction: {error}"]
            results.append({"path": path.as_posix(), "valid": not errors, "errors": errors})
    return results


def run_gate_errors(record: dict, path: Path, root: Path = CHECKOUT) -> list[str]:
    """The finalization gates of the valid run record at `path`, which `publish` and `delivery_plan.py close` share: its
    missing pipeline gates, and what its listed files and its commits in `root` change beyond its compact receipt."""
    plan = record["planPath"]
    receipt = [] if plan is None else receipt_record_errors(record, path.parent.parent / plan, root)
    return [*gate_errors(record), *receipt]


def check_gates(files: list[Path], results: list[dict[str, object]]) -> None:
    """Add the finalization gate errors of each valid run record among `files`."""
    records = [path for path in files if path.parent.name == "runs"]
    for path, result in zip(records, results):
        if not result["valid"]:
            continue
        errors = run_gate_errors(json.loads(path.read_text(encoding="utf-8")), path)
        if errors:
            result.update(valid=False, errors=errors)


def _git_output(directory: Path, *arguments: str) -> str | None:
    try:
        completed = run_bounded(["git", "-C", str(directory), *arguments])
    except (OSError, subprocess.TimeoutExpired) as error:
        raise DevRunError(f"cannot determine checkout: {error}") from error
    return completed.stdout.strip() if completed.returncode == 0 else None


def handoff_checkout(repository_root: str | None) -> Path:
    """The checkout whose changes the handoff check inspects.

    An explicit `--repository-root` wins. Otherwise the working directory's Git
    top level when it shares this checkout's Git common directory, such as a task
    worktree, since scripts run by full path from the main checkout; else this
    script's checkout.
    """
    if repository_root:
        return Path(repository_root)
    common = _git_output(CHECKOUT, "rev-parse", "--path-format=absolute", "--git-common-dir")
    lines = (_git_output(Path.cwd(), "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir") or "").splitlines()
    if common and len(lines) == 2 and Path(lines[1]).resolve() == Path(common).resolve():
        return Path(lines[0])
    return CHECKOUT


def remote_repositories(directory: Path, fetch_only: bool = False) -> list[tuple[str, str]]:
    """Each remote of the checkout at `directory` with the `owner/name` a fetch or push URL of it names, `origin` first.

    `fetch_only` reads the fetch URLs alone, which the remote-tracking branches follow.
    """
    lines = (_git_output(directory, "remote", "--verbose") or "").splitlines()
    remotes = sorted((line.split() for line in lines), key=lambda remote: remote[0] != "origin")
    named = ((remote[0], origin_repository(remote[1])) for remote in remotes
             if len(remote) > 1 and not (fetch_only and remote[-1] == "(push)"))
    return list(dict.fromkeys((remote, repository) for remote, repository in named if repository))


def checkout_repositories(directory: Path) -> list[str]:
    """Each `owner/name` that a remote of the checkout at `directory` names, `origin`'s first."""
    return list(dict.fromkeys(repository for _, repository in remote_repositories(directory)))


def target_checkout(files: list[Path], target_root: str | None, command: str = "publish") -> Path | None:
    """The checkout of the run's target repository for the handoff check, or None when it is Agent Context.

    An explicit `--target-root` wins. Otherwise, for a run of another
    repository, the working directory's Git top level when one of its remotes,
    such as the `fork` it pushes to, names that repository;
    `validate_local_handoff.py` verifies the target root again.
    """
    if target_root:
        return Path(target_root)
    repository = None
    for path in files:
        if path.parent.name == "runs":
            try:
                target = json.loads(path.read_text(encoding="utf-8")).get("target")
            except (OSError, ValueError, AttributeError):
                return None
            repository = target.get("repository") if isinstance(target, dict) else None
            break
    if not isinstance(repository, str) or same_repository(repository, AGENT_CONTEXT_REPOSITORY):
        return None
    top = _git_output(Path.cwd(), "rev-parse", "--path-format=absolute", "--show-toplevel")
    named = checkout_repositories(Path(top)) if top else []
    if not any(same_repository(name, repository) for name in named):
        raise ValueError(
            f"the run targets {repository}, and its handoff check inspects a checkout of that repository: run {command} from"
            " that checkout or pass --target-root <checkout>, with --base a commit of it"
            + ("; --no-handoff publishes the record unchecked" if command == "publish" else "")
        )
    return Path(top)


def check_handoff(
    files: list[Path],
    root: Path,
    base: str,
    results: list[dict[str, object]],
    include: list[str] | None = None,
    allow_unrelated: bool = False,
    evidence_root: Path | None = None,
    timeout: float = HANDOFF_TIMEOUT_SECONDS,
    target_root: Path | None = None,
    target_without_remote: bool = False,
) -> None:
    """Check the local handoff of the run records among `files`, which are in their target's snapshot.

    `evidence_root` is the checkout whose evidence store synchronized that snapshot, when it is not `root`.
    `target_root` is the checkout of the run's target repository when it is not Agent Context.
    """
    script = Path(__file__).resolve().parent / "validate_local_handoff.py"
    records = [path for path in files if path.parent.name == "runs"]
    scope = [argument for path in include or [] for argument in ("--include", path)]
    if allow_unrelated:
        scope.append("--allow-unrelated")
    if evidence_root is not None:
        scope.extend(("--evidence-root", str(evidence_root)))
    if target_root is not None:
        scope.extend(("--target-root", str(target_root)))
    if target_without_remote:
        scope.append("--target-without-remote")
    for path, result in zip(records, results):
        command = [sys.executable, str(script), str(path), "--repository-root", str(root), "--base", base, *scope]
        try:
            handoff = run_bounded(command, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as error:
            result.update(valid=False, errors=[f"local handoff check unavailable: {error}"])
            continue
        if handoff.returncode != 0:
            result.update(valid=False, errors=[f"local handoff check failed: {(handoff.stdout + handoff.stderr).strip()[-2000:]}"])


def moved_file_conflicts(store, original: dict, files: list[Path], logical: list[PurePosixPath], copies: list[Path]) -> None:
    """Refuse to move a file over a newer version that another writer published after its own snapshot.

    `original` is the receipt of the snapshot that holds `files`; `copies` are their places in the fresh snapshot. A
    copy whose bytes differ both from what the original snapshot expected there (its published bytes, else its head's)
    and from the local file is a concurrent write, which the move would otherwise replace without a conflict, since the
    publication then compares the candidate with the fresh snapshot's head.
    """
    from evidence_store import EvidenceError, blob_id, logical_path

    expected = {path: blob for path, (_, blob) in store.entries(original["head"], logical_path(original["target"])).items()}
    expected.update(original.get("published", {}))
    for path, relative, copy in zip(files, logical, copies):
        if not copy.is_file():
            continue
        current = blob_id(copy.read_bytes())
        if current not in (expected.get(relative.as_posix()), blob_id(path.read_bytes())):
            raise EvidenceError(f"concurrent evidence conflict: {relative.as_posix()}; local candidate preserved")


def publish(args: argparse.Namespace) -> tuple[dict[str, object], int]:
    """Check the given run records of one run, then publish them with its plans in one commit; the store checks the plans."""
    from evidence_store import configured_store, snapshot_store_root

    files = [Path(value).resolve() for value in args.files]
    snapshot = snapshot_of(files[0])
    outside = [path for path in files if not path.is_relative_to(snapshot)]
    if outside:
        raise ValueError(
            f"files outside one evidence snapshot: {outside[0]} is not in {snapshot}, which holds {files[0]};"
            " publish the files of each snapshot separately"
        )
    given = list(files)
    logical = [PurePosixPath(path.relative_to(snapshot).as_posix()) for path in files]
    run_ids = {run_id_of(path) for path in logical}
    if len(run_ids) != 1:
        raise ValueError(f"files of more than one run: {sorted(run_ids)}")
    if args.base is not None and args.no_handoff:
        raise ValueError("--base and --no-handoff exclude each other")
    if args.target_root and args.base is None:
        raise ValueError("--target-root needs --base <commit>")
    if args.target_without_remote and not args.target_root:
        raise ValueError("--target-without-remote needs --target-root <checkout>")
    if args.base is None and not args.no_handoff and any(path.parent.name == "runs" for path in logical):
        raise ValueError("a run record needs --base <commit> for its local handoff check; pass --no-handoff to publish it unchecked")
    root = Path(args.repository_root) if args.repository_root else CHECKOUT
    report: dict[str, object] = {"runId": next(iter(run_ids)), "paths": [path.as_posix() for path in logical]}
    # The snapshot's own cache, not --repository-root's, holds its objects: a
    # task worktree's run publishes a snapshot that the main checkout synchronized.
    store_root = snapshot_store_root(snapshot) or root
    store = configured_store(store_root)
    receipt_path = snapshot / "receipt.json"
    original_receipt_path = receipt_path
    if store is not None:
        scope = PurePosixPath(json.loads(receipt_path.read_text(encoding="utf-8"))["target"])
        if not all(path.is_relative_to(scope) for path in logical):
            # Move before validating: a record names sibling plans and records of
            # its target, which the plan-only snapshot of `new` does not hold.
            targets = {target_of(path) for path in logical}
            if len(targets) != 1:
                raise ValueError(f"files of more than one target: {sorted(map(str, targets))}")
            original = json.loads(receipt_path.read_text(encoding="utf-8"))
            evidence = store.sync(next(iter(targets)).as_posix())
            receipt_path = Path(evidence["receipt"])
            copies = [receipt_path.parent.joinpath(*relative.parts) for relative in logical]
            moved_file_conflicts(store, original, files, logical, copies)
            for path, copy in zip(files, copies):
                copy.parent.mkdir(parents=True, exist_ok=True)
                copy.write_bytes(path.read_bytes())
            files = copies
    checks = check_fields(files, root)
    check_gates(files, checks)
    # A moved file is checked in the resynced snapshot; the report names the file the author gave.
    names = {path.as_posix(): source.as_posix() for path, source in zip(files, given)}
    for check in checks:
        check["path"] = names.get(check["path"], check["path"])
    report["checks"] = checks
    if not all(check["valid"] for check in checks):
        report["publication"] = {"status": "not-attempted"}
        return report, 1
    if store is None:
        raise ValueError(f"no evidence-store configuration in {store_root}; this checkout uses legacy co-located storage")
    if args.base is not None:
        checkout = handoff_checkout(args.repository_root)
        check_handoff(
            files, checkout, args.base, checks, args.include, args.allow_unrelated,
            store_root if checkout != store_root else None, timeout=args.handoff_timeout,
            target_root=target_checkout(files, args.target_root), target_without_remote=args.target_without_remote,
        )
        if not all(check["valid"] for check in checks):
            report["publication"] = {"status": "not-attempted"}
            return report, 1
    paths = [path.as_posix() for path in logical]
    report["publication"] = store.publish(receipt_path, paths, args.message, run_id=report["runId"])
    if receipt_path != original_receipt_path:
        # The original snapshot remembers what its moved files published, so that its next publication expects them.
        published = json.loads(receipt_path.read_text(encoding="utf-8")).get("published", {})
        original = json.loads(original_receipt_path.read_text(encoding="utf-8"))
        original["published"] = {**original.get("published", {}), **{path: published[path] for path in paths if path in published}}
        original_receipt_path.write_text(json.dumps(original), encoding="utf-8")
    return report, 0


def positive_seconds(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("must be a positive, finite number of seconds")
    return seconds


def reserved_target_error(repository: str, pull_request: int | None, jira_key: str | None, branch: str | None, root: Path | None = None) -> str | None:
    """The refusal text when a delegated delivery reserves the target (pull request, Jira key or branch), else None.

    A new run for a reserved target would compete with the reserving run, so intake reports that run instead; an
    unreadable reservation store refuses too, since it never proves absence (`delegation_guard.py`).
    """
    import importlib.util

    path = Path(__file__).resolve().with_name("delegation_guard.py")
    spec = importlib.util.spec_from_file_location("dev_run_delegation_guard", path)
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    aliases = guard.build_aliases(repository, pr=pull_request, branch=branch, jira=jira_key)
    verdict = guard.check_entry(aliases, root=root)
    if verdict["status"] == "free":
        return None
    if verdict["status"] == "uncertain":
        return f"the delegation reservation of this target cannot be read ({verdict.get('reason')}); no new run until it is recovered"
    held = verdict.get("reservation") or {}
    return (f"a delegated delivery reserves this target (run {held.get('runId')}, state {held.get('state')}); "
            "resume or reconcile that run instead of creating another")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("new", help="Create a run ID and its target, plan, and run paths")
    new.add_argument("--repository", required=True, help="Target repository as <owner>/<repository>")
    new.add_argument("--pull-request", type=int, help="Open pull request number for the work")
    new.add_argument("--jira-key", help="Jira issue key for the work")
    new.add_argument("--branch", help="Work branch name")
    new.add_argument("--slug", required=True, help="Lowercase kebab-case run description")
    new.add_argument("--write-plan", action="store_true", help="Write the implementation plan from the template")
    new.add_argument(
        "--compact", action="store_true",
        help="With --write-plan: write the compact receipt of a low-risk Agent Context change (compact_receipt.py)",
    )
    new.add_argument(
        "--write-delivery-plan", action="store_true", help="Write the task-delivery-controller delivery plan from its template"
    )
    new.add_argument("--repository-root", default=str(CHECKOUT), help="Agent Context checkout")
    validate = commands.add_parser("validate", help="Check new schema-3 run records")
    validate.add_argument("records", nargs="+", help="Run record files")
    validate.add_argument("--repository-root", default=str(CHECKOUT), help="Agent Context checkout")
    metrics = commands.add_parser("metrics", help="Measure a run from its session transcript and write the record's metrics block")
    metrics.add_argument("record", help="Run record file, with startedAt and completedAt set")
    metrics.add_argument(
        "--session-id",
        default=os.environ.get("CLAUDE_CODE_SESSION_ID"),
        help="Claude Code session whose transcript ran the run; defaults to CLAUDE_CODE_SESSION_ID",
    )
    metrics.add_argument("--projects-root", default=str(Path.home() / ".claude" / "projects"), help="Claude Code transcript root")
    metrics.add_argument("--blocking", action="append", default=[], help="A blocking required action of the final report (repeatable)")
    metrics.add_argument(
        "--non-blocking", action="append", default=[], help="A non-blocking required action of the final report (repeatable)"
    )
    metrics.add_argument(
        "--no-required-actions",
        action="store_true",
        help="The final report has no required action: write empty lists, also in a --correction",
    )
    metrics.add_argument(
        "--correction",
        metavar="REASON",
        help="The record is published: write a metrics correction metrics/<run-id>/<stamp>.json beside it instead, with this reason",
    )
    pending = commands.add_parser("pending", help="List plans without a repository-complete run record, and those closed instead")
    pending.add_argument("target_directory", help="Target directory holding plans/ and runs/")
    pending.add_argument("--run-id", help="Only report this run's plan")
    pending.add_argument("--repository-root", default=str(CHECKOUT), help="Agent Context governance checkout")
    release = commands.add_parser("publish", help="Check the run records of one run here, then publish them with its plans, which the evidence store checks")
    release.add_argument("files", nargs="+", help="Plan or run record files in an evidence snapshot")
    release.add_argument(
        "--base",
        help="Commit the run started from, in the checkout of the run's target repository; also checks a run record's local handoff",
    )
    release.add_argument(
        "--no-handoff", action="store_true", help="Publish a run record without the local handoff check, which needs --base"
    )
    release.add_argument(
        "--include", action="append", default=[],
        help="With --base: another changed path the handoff persists, in the checked checkout: the target root for an application run (repeatable)",
    )
    release.add_argument(
        "--allow-unrelated", action="store_true", help="With --base: list unrelated changed paths without failing"
    )
    release.add_argument(
        "--handoff-timeout",
        type=positive_seconds,
        default=HANDOFF_TIMEOUT_SECONDS,
        metavar="SECONDS",
        help=f"With --base: seconds the local handoff check may take (default {HANDOFF_TIMEOUT_SECONDS})",
    )
    release.add_argument("--message", default=PUBLISH_MESSAGE, help="Commit subject in the evidence repository")
    release.add_argument(
        "--repository-root",
        help=(
            "Agent Context checkout; defaults to this script's, and for the handoff check to the working directory's worktree."
            " The evidence cache is always the one that holds the snapshot, whatever this option names."
            " An application checkout goes to --target-root"
        ),
    )
    release.add_argument(
        "--target-root",
        help=(
            "With --base: checkout of the run's target repository when it is not Agent Context, such as an application"
            " worktree; defaults to the working directory's checkout when one of its remotes names that repository"
        ),
    )
    release.add_argument(
        "--target-without-remote",
        action="store_true",
        help="With --target-root: the run's target is a local repository without a remote, recorded as local/<folder>",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "new":
            reserved = reserved_target_error(args.repository, args.pull_request, args.jira_key, args.branch)
            if reserved:
                raise DevRunError(reserved)
            if args.compact and not (args.write_plan and same_repository(args.repository, AGENT_CONTEXT_REPOSITORY)):
                raise DevRunError(f"--compact needs --write-plan and the repository {AGENT_CONTEXT_REPOSITORY}")
            now = datetime.now(timezone.utc).replace(microsecond=0)
            run_id = new_run_id(args.slug, now)
            directory = target_directory(args.repository, args.pull_request, args.jira_key, args.branch)
            report: dict[str, object] = run_paths(run_id, directory)
            if args.write_delivery_plan:
                report["deliveryPlanPath"] = (directory / "plans" / run_id / "delivery-plan.md").as_posix()
            requested = [
                (template, key, written)
                for template, key, written, wanted in (
                    (COMPACT_TEMPLATE if args.compact else PLAN_TEMPLATE, "planPath", "planWritten", args.write_plan),
                    (DELIVERY_TEMPLATE, "deliveryPlanPath", "deliveryPlanWritten", args.write_delivery_plan),
                )
                if wanted
            ]
            root = Path(args.repository_root)
            created_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
            # Render every requested plan before writing any, so that a drifted template writes nothing.
            texts = []
            for template, key, written in requested:
                text = (root / template).read_text(encoding="utf-8")
                texts.append((key, written, render_plan(text, run_id, args.repository, created_at)))
            from evidence_store import configured_store
            store = configured_store(root)
            if store is not None:
                evidence = store.sync((directory / "plans" / run_id).as_posix())
                report["evidence"] = evidence
                root = Path(evidence["root"])
                report["absolutePlanPath"] = str(root / report["planPath"])
                report["absoluteRunPath"] = str(root / report["runPath"])
            for key, written, text in texts:
                write_plan(root, report, text, key)
                report[written] = True
            print(json.dumps(report, indent=2))
            return 0
        if args.command == "publish":
            report, status = publish(args)
            print(json.dumps(report, indent=2))
            return status
        if args.command == "validate":
            index = load_index(Path(args.repository_root))
            results = [validate_file(Path(record), index) for record in args.records]
            valid = all(result["valid"] for result in results)
            print(json.dumps({"valid": valid, "results": results}, indent=2))
            return 0 if valid else 1
        if args.command == "metrics":
            if not args.session_id:
                raise DevRunError("no --session-id and no CLAUDE_CODE_SESSION_ID: the transcript to measure is unknown")
            if args.no_required_actions and (args.blocking or args.non_blocking):
                raise DevRunError("--no-required-actions excludes --blocking and --non-blocking")
            if args.correction is not None:
                correction, written = correct_metrics(
                    Path(args.record), args.session_id, Path(args.projects_root), args.blocking, args.non_blocking, args.correction,
                    no_required_actions=args.no_required_actions,
                )
                print(json.dumps({"record": args.record, "correction": str(written), "metrics": correction["metrics"]}, indent=2))
                return 0
            measured = fill_metrics(Path(args.record), args.session_id, Path(args.projects_root), args.blocking, args.non_blocking)
            print(json.dumps({"record": args.record, "metrics": measured}, indent=2))
            return 0
        directory = Path(args.target_directory)
        root = Path(args.repository_root).resolve()
        from evidence_store import configured_store
        store = configured_store(root)
        if store is None and directory.is_absolute() and args.repository_root == str(CHECKOUT) and "logs" in directory.parts:
            # The checkout itself may sit under a folder named `logs`: cut at the last `logs/Development` pair.
            parts = directory.parts
            cuts = [index for index, part in enumerate(parts[:-1]) if part == "logs" and parts[index + 1] == "Development"]
            cut = cuts[-1] if cuts else len(parts) - 1 - parts[::-1].index("logs")
            root = Path(*parts[:cut])
            store = configured_store(root)
        evidence = None
        if store is not None:
            if directory.is_absolute():
                raise DevRunError("configured evidence requires a logical logs/... target; resynchronize snapshots before reading")
            logical = directory.as_posix()
            evidence = store.sync(logical)
            directory = Path(evidence["root"]) / logical
        if not directory.is_dir():
            raise DevRunError(f"target directory not found: {directory}")
        pending, closed = plan_states(directory, args.run_id)
        report = {"targetDirectory": directory.as_posix(), "pending": pending, "closed": closed}
        if evidence is not None:
            report["evidence"] = evidence
        print(json.dumps(report, indent=2))
        return 0
    except FileExistsError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (DevRunError, ProjectionError, EvidenceError, OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
