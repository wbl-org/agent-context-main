#!/usr/bin/env python3
"""Aggregate development run records into a delivery scorecard by skill, repository and release.

Reads every `logs/Development/**/runs/*.json` record and groups the runs by
owner skill (`responsible_skill` of `project_development_state.py`: the leading
skill name of `workflow`), target repository (its current
name when it moved), and Agent
Context release (`sourceSnapshot.releaseTag`, else the newest tag of the Agent
Context checkout created at or before the run's `completedAt`). Each group
reports:

- `runs`, `deliveries` (repository-complete runs with at least one commit),
  `partialRuns` and `partialShare` (runs whose projected status is `partial`),
  `blockedRuns`;
- over the runs that carry a `metrics` block (`dev_run.py metrics`):
  `withMetrics`, and per delivery among them `humanMessagesPerDelivery`,
  `reviewCyclesPerDelivery`, `defectsAfterReviewPerDelivery`,
  `tokensPerDelivery`, plus `gateRefusals`, `interrupts`, `recoveries`, and
  `medianMinutesFirstCommitToPush`. A per-delivery value is null when those
  runs hold no delivery. `measuredFromTranscripts` counts the runs among them
  measured on read (below). `defectsAfterReview` counts the skill invocations
  of the run's subagents as well as of its session (`run_metrics` of
  `claude_transcripts.py`); `recoveries` is no longer measured and sums what
  older records hold. The latest metrics correction of a run
  (`<target>/metrics/<run-id>/<stamp>.json`, written by `dev_run.py metrics
  --correction`) replaces its record's `metrics` block.

`--measure-transcripts` measures, on read only, each run without a `metrics`
block whose `session.id` names a local Claude Code transcript under
`--projects-root` (default `~/.claude/projects`), from its `startedAt` to its
`completedAt`. A desktop id `local_<uuid>` resolves to its transcript through
the `cliSessionId` of `local_<uuid>.json` under `--desktop-sessions-root`
(repeatable; default the `claude-code-sessions` folders of
`%LOCALAPPDATA%/Claude-Data`). A run whose session does not resolve stays
unmeasured. The run records are never changed.

`--compare <run-id>` adds a `comparison`: that run's own measures, and two
baselines summarized like a group, made of the runs completed before it
started: one of its repository, one of its owner skill. The baselines come from
the runs read, so they follow the `--since`/`--until` window: a run completed
before `--since` is in no baseline, and the compared run itself must fall
inside the window. When two records share
the compared run ID, the first one read is compared.

The tree is read under `--logs-root`, else `AGENT_CONTEXT_LOGS`: a synchronized
evidence snapshot root or a clone of the evidence repository; without either, a
configured evidence store synchronizes `logs/Development` afresh (read-only).
The JSON output also includes componentBaseline: owner-skill, runtime-profile and
release cohorts with observed-run denominators and null for unavailable counters.
The output holds counts and run identities only. The script writes nothing.

Usage:
  python scripts/delivery_scorecard.py [--logs-root <root>] [--since YYYY-MM-DD] [--until YYYY-MM-DD]
      [--measure-transcripts [--projects-root <dir>] [--desktop-sessions-root <dir>]...] [--compare <run-id>] [--json]

Exit status: 0 on success, 2 when the development logs cannot be found or the
compared run is not among the runs read.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from math import isfinite
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parent))

from project_development_state import RUN_ID_RE, ProjectionError, repository_status, responsible_skill  # noqa: E402
from repository_identity import canonical_repository  # noqa: E402
from script_helpers import run_bounded  # noqa: E402

CHECKOUT = Path(__file__).resolve().parents[1]
DEVELOPMENT = Path("logs") / "Development"
UNKNOWN = "unknown"
DIMENSIONS = (("bySkill", "skill"), ("byRepository", "repository"), ("byRelease", "release"))
DESKTOP_PREFIX = "local_"
def runtime_profiles(root: Path) -> set[str]:
    """Read the authoritative profile registry; unavailable profiles stay unknown."""
    try:
        profiles = json.loads((root / ".agents" / "instruction-index.json").read_text(encoding="utf-8"))["runtimeProfiles"]
    except (OSError, ValueError, KeyError, TypeError):
        return set()
    return set(profiles) if isinstance(profiles, dict) else set()


# A Claude Code CLI session id: it names a transcript file, so nothing else may reach a glob.
CLI_SESSION = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def _instant(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def release_tags(repository_root: Path) -> list[tuple[datetime, str]]:
    """The Agent Context tags with their creation time, oldest first; none when Git cannot list them."""
    try:
        completed = run_bounded(
            ["git", "-C", str(repository_root), "for-each-ref", "refs/tags", "--format=%(creatordate:iso-strict)%09%(refname:short)"],
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    tags = []
    for line in completed.stdout.splitlines() if completed.returncode == 0 else []:
        stamp, _, name = line.partition("\t")
        moment = _instant(stamp)
        if moment is not None and name:
            tags.append((moment, name))
    return sorted(tags)


def release_of(record: dict, completed: datetime | None, tags: list[tuple[datetime, str]]) -> str:
    snapshot = record.get("sourceSnapshot") if isinstance(record.get("sourceSnapshot"), dict) else {}
    tag = snapshot.get("releaseTag")
    if isinstance(tag, str) and tag.strip():
        return tag
    if completed is None:
        return UNKNOWN
    earlier = [name for moment, name in tags if moment <= completed]
    return earlier[-1] if earlier else UNKNOWN


def skill_of(record: dict) -> str:
    return responsible_skill(record.get("workflow")) or UNKNOWN


def corrected_metrics(record_path: Path, run_id: str) -> dict | None:
    """The `metrics` of the latest readable correction of `run_id` (`<target>/metrics/<run-id>/<stamp>.json`), or None.

    A correction supersedes the published record's block, which stays immutable;
    the latest file name (a UTC stamp) wins, and one that is unreadable or that
    `dev_run.py publish` would refuse is skipped.
    """
    from dev_run import correction_errors

    if not RUN_ID_RE.fullmatch(run_id) or record_path.stem != run_id:
        return None
    directory = record_path.parent.parent / "metrics" / run_id
    for path in sorted(directory.glob("*.json"), reverse=True) if directory.is_dir() else []:
        try:
            correction = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if not correction_errors(correction, path):
            return correction["metrics"]
    return None


def repository_of(record: dict) -> str:
    target = record.get("target") if isinstance(record.get("target"), dict) else {}
    repository = target.get("repository")
    return canonical_repository(repository) if isinstance(repository, str) and repository.strip() else UNKNOWN


def load_runs(development: Path, since: date | None, until: date | None, tags: list[tuple[datetime, str]]) -> list[dict]:
    """One summary per readable run record completed in the window; unreadable records are skipped."""
    runs = []
    profiles = runtime_profiles(CHECKOUT)
    for path in sorted(development.glob("**/runs/*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        completed = _instant(record.get("completedAt")) or _instant(record.get("startedAt"))
        day = completed.astimezone(timezone.utc).date() if completed else None
        if (since or until) and day is None:
            continue
        if (since and day < since) or (until and day > until):
            continue
        try:
            status = repository_status(record, path)
        except ProjectionError:
            status = UNKNOWN
        commits = record.get("commitsCreated")
        session = record.get("session") if isinstance(record.get("session"), dict) else {}
        run_id = record.get("runId") if isinstance(record.get("runId"), str) and record["runId"].strip() else path.stem
        correction = corrected_metrics(path, run_id)
        metrics = correction if correction is not None else record.get("metrics") if isinstance(record.get("metrics"), dict) else None
        runs.append(
            {
                "runId": run_id,
                "startedAt": record.get("startedAt") if _instant(record.get("startedAt")) else None,
                "completedAt": record.get("completedAt") if _instant(record.get("completedAt")) else None,
                "sessionId": session.get("id") if isinstance(session.get("id"), str) else None,
                "skill": skill_of(record),
                "runtimeProfile": record.get("runtimeProfile") if isinstance(record.get("runtimeProfile"), str)
                and record["runtimeProfile"] in profiles else UNKNOWN,
                "repository": repository_of(record),
                "release": release_of(record, completed, tags),
                "status": status,
                "delivered": status == "repository-complete" and isinstance(commits, list) and bool(commits),
                "metrics": metrics,
                "metricsCorrected": correction is not None,
                "measured": False,
            }
        )
    return runs


def default_desktop_roots() -> list[Path]:
    """The `claude-code-sessions` folders of every Claude desktop profile of the current user."""
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return sorted(base.glob("Claude-Data/*/claude-code-sessions"))


def desktop_index(roots: list[Path]) -> dict[str, str]:
    """Map each desktop session id `local_<uuid>` to its CLI session id, read from `cliSessionId`."""
    index: dict[str, str] = {}
    for root in roots:
        for path in sorted(root.rglob(f"{DESKTOP_PREFIX}*.json")) if root.is_dir() else []:
            if path.stem in index:
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError):
                continue
            cli = data.get("cliSessionId") if isinstance(data, dict) else None
            if isinstance(cli, str) and CLI_SESSION.fullmatch(cli):
                index[path.stem] = cli
    return index


def resolve_session(session_id: str | None, index: dict[str, str]) -> str | None:
    """The CLI session id that names a run's transcript, or None when the link does not resolve."""
    if not session_id:
        return None
    if session_id.startswith(DESKTOP_PREFIX):
        return index.get(session_id)
    return session_id if CLI_SESSION.fullmatch(session_id) else None


def measure_missing(runs: list[dict], projects_root: Path, desktop_roots: list[Path]) -> None:
    """Measure, in memory, the runs without metrics whose session resolves to a local transcript."""
    from claude_transcripts import run_metrics

    index = desktop_index(desktop_roots)
    for run in runs:
        if run["metrics"] is not None:
            continue
        cli = resolve_session(run["sessionId"], index)
        started, completed = _instant(run["startedAt"]), _instant(run["completedAt"])
        if cli is None or started is None or completed is None or completed < started:
            continue
        metrics = run_metrics(projects_root, cli, started, completed)
        if metrics is not None:
            run["metrics"], run["measured"] = metrics, True


def _number(value: object) -> float:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _mapping(value: object) -> dict:
    """A metrics sub-block, or an empty one when a record holds another shape."""
    return value if isinstance(value, dict) else {}


def _per(total: float, count: int) -> float | None:
    return round(total / count, 1) if count else None


def summarize(runs: list[dict]) -> dict:
    """The indicators of one group of runs."""
    measured = [run for run in runs if run["metrics"] is not None]
    measured_deliveries = sum(run["delivered"] for run in measured)

    def total(read) -> float:
        return sum(_number(read(run["metrics"])) for run in measured)

    minutes = [
        run["metrics"]["minutesFirstCommitToPush"]
        for run in measured
        if isinstance(run["metrics"].get("minutesFirstCommitToPush"), (int, float))
        and not isinstance(run["metrics"]["minutesFirstCommitToPush"], bool)
    ]
    partial = sum(run["status"] == "partial" for run in runs)
    return {
        "runs": len(runs),
        "deliveries": sum(run["delivered"] for run in runs),
        "partialRuns": partial,
        "partialShare": round(partial / len(runs), 3) if runs else None,
        "blockedRuns": sum(run["status"] == "blocked" for run in runs),
        "withMetrics": len(measured),
        "measuredFromTranscripts": sum(run.get("measured", False) for run in measured),
        "humanMessagesPerDelivery": _per(total(lambda metrics: metrics.get("humanMessages")), measured_deliveries),
        "reviewCyclesPerDelivery": _per(total(lambda metrics: _mapping(metrics.get("reviews")).get("verdicts")), measured_deliveries),
        "defectsAfterReviewPerDelivery": _per(total(lambda metrics: metrics.get("defectsAfterReview")), measured_deliveries),
        "tokensPerDelivery": _per(total(lambda metrics: _mapping(metrics.get("tokens")).get("total")), measured_deliveries),
        "gateRefusals": int(total(lambda metrics: metrics.get("gateRefusals"))),
        "interrupts": int(total(lambda metrics: metrics.get("interrupts"))),
        "recoveries": int(total(lambda metrics: metrics.get("recoveries"))),
        "medianMinutesFirstCommitToPush": round(median(minutes), 1) if minutes else None,
    }


def component_baseline(runs: list[dict]) -> list[dict]:
    """Owner-skill/runtime-profile/release cohorts, not matched client or task-type cohorts.

    Runtime profile is a client proxy; coverage counts readable runs rather than all
    eligible requests. Do not infer task-type or client comparability from this grouping.
    """
    groups: dict[tuple[str, str, str], list[dict]] = {}
    for run in runs:
        key = (run["skill"], run.get("runtimeProfile", UNKNOWN), run["release"])
        groups.setdefault(key, []).append(run)

    counters = {
        "humanMessages": ("humanMessages",),
        "reviewVerdicts": ("reviews", "verdicts"),
        "defectsAfterReview": ("defectsAfterReview",),
        "tokens": ("tokens", "total"),
        "gateRefusals": ("gateRefusals",),
        "interrupts": ("interrupts",),
        "recoveries": ("recoveries",),
        "minutesFirstCommitToPush": ("minutesFirstCommitToPush",),
    }
    result = []
    for (skill, profile, release), cohort in sorted(groups.items()):
        coverage = {}
        for name, keys in counters.items():
            by_source: dict[str, list[float]] = {}
            for run in cohort:
                metrics = _mapping(run["metrics"])
                source = _mapping(metrics.get("source"))
                kind = source.get("kind")
                if not isinstance(kind, str) or not kind.strip() or kind == UNKNOWN:
                    continue
                if _mapping(source.get("counterCoverage")).get(name) is not True:
                    continue
                value = metrics
                for key in keys:
                    value = _mapping(value).get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 and isfinite(value):
                    by_source.setdefault(kind, []).append(value)
            observed = sum(len(values) for values in by_source.values())
            comparable = next(iter(by_source.values())) if len(by_source) == 1 else []
            coverage[name] = {
                "observedRuns": observed,
                "unknownRuns": len(cohort) - observed,
                "total": sum(comparable) if comparable else None,
                "perObservedRun": round(sum(comparable) / len(comparable), 3) if comparable else None,
                "bySource": {
                    kind: {"observedRuns": len(values), "total": sum(values),
                           "perObservedRun": round(sum(values) / len(values), 3)}
                    for kind, values in sorted(by_source.items())
                },
            }
        result.append({
            "skill": skill,
            "runtimeProfile": profile,
            "release": release,
            "runs": len(cohort),
            "deliveries": sum(run["delivered"] for run in cohort),
            "repositoryCompleteRuns": sum(run["status"] == "repository-complete" for run in cohort),
            "unknownStatusRuns": sum(run["status"] == UNKNOWN for run in cohort),
            "counters": coverage,
        })
    return result


def run_measures(run: dict) -> dict:
    """One run's identity and its own measures, null when it carries no metrics."""
    metrics = run["metrics"] or {}
    reviews = metrics.get("reviews") if isinstance(metrics.get("reviews"), dict) else {}
    tokens = metrics.get("tokens") if isinstance(metrics.get("tokens"), dict) else {}
    return {
        "runId": run["runId"],
        "skill": run["skill"],
        "repository": run["repository"],
        "status": run["status"],
        "delivered": run["delivered"],
        "startedAt": run["startedAt"],
        "completedAt": run["completedAt"],
        "measuredFromTranscript": run.get("measured", False),
        "hasMetrics": run["metrics"] is not None,
        "humanMessages": metrics.get("humanMessages"),
        "reviewCycles": reviews.get("verdicts"),
        "reviseVerdicts": reviews.get("revise"),
        "defectsAfterReview": metrics.get("defectsAfterReview"),
        "tokens": tokens.get("total"),
        "gateRefusals": metrics.get("gateRefusals"),
        "interrupts": metrics.get("interrupts"),
        "recoveries": metrics.get("recoveries"),
        "minutesFirstCommitToPush": metrics.get("minutesFirstCommitToPush"),
    }


def compare(runs: list[dict], run_id: str) -> dict | None:
    """The run's measures beside two baselines of earlier runs: same repository, same owner skill."""
    run = next((candidate for candidate in runs if candidate["runId"] == run_id), None)
    if run is None:
        return None
    start = _instant(run["startedAt"]) or _instant(run["completedAt"])
    earlier = [
        candidate
        for candidate in runs
        if candidate is not run
        and start is not None
        and (_instant(candidate["completedAt"]) or _instant(candidate["startedAt"])) is not None
        and (_instant(candidate["completedAt"]) or _instant(candidate["startedAt"])) < start
    ]
    return {
        "run": run_measures(run),
        "repositoryBaseline": {"key": run["repository"], **summarize([item for item in earlier if item["repository"] == run["repository"]])},
        "skillBaseline": {"key": run["skill"], **summarize([item for item in earlier if item["skill"] == run["skill"]])},
    }


def build(runs: list[dict], tags: list[tuple[datetime, str]], since: date | None, until: date | None) -> dict:
    release_order = {name: position for position, (_, name) in enumerate(tags)}
    report: dict = {
        "schemaVersion": 1,
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "window": {"since": since.isoformat() if since else None, "until": until.isoformat() if until else None},
        "totals": summarize(runs),
        "componentBaseline": component_baseline(runs),
    }
    for field, key in DIMENSIONS:
        groups: dict[str, list[dict]] = {}
        for run in runs:
            groups.setdefault(run[key], []).append(run)
        if key == "release":
            order = sorted(groups, key=lambda name: (name == UNKNOWN, release_order.get(name, -1), name))
        else:
            order = sorted(groups, key=lambda name: (-len(groups[name]), name))
        report[field] = [{"key": name, **summarize(groups[name])} for name in order]
    return report


def _value(value: object) -> str:
    return "-" if value is None else str(value)


def render_text(report: dict) -> str:
    columns = ("runs", "deliveries", "partialShare", "withMetrics", "humanMessagesPerDelivery", "reviewCyclesPerDelivery", "tokensPerDelivery")
    lines = ["Totals: " + ", ".join(f"{name} {_value(report['totals'][name])}" for name in columns)]
    for field, title in (("bySkill", "By skill"), ("byRepository", "By repository"), ("byRelease", "By release")):
        lines += ["", f"{title}:"]
        lines += [f"  {group['key']}: " + ", ".join(f"{name} {_value(group[name])}" for name in columns) for group in report[field]]
    comparison = report.get("comparison")
    if comparison:
        run = comparison["run"]
        measures = ("humanMessages", "reviewCycles", "defectsAfterReview", "tokens", "minutesFirstCommitToPush", "gateRefusals", "interrupts", "recoveries")
        lines += ["", f"Run {run['runId']}: " + ", ".join(f"{name} {_value(run[name])}" for name in measures)]
        baseline_columns = (*columns, "defectsAfterReviewPerDelivery", "medianMinutesFirstCommitToPush", "gateRefusals", "interrupts", "recoveries")
        for field, title in (("repositoryBaseline", "Repository baseline"), ("skillBaseline", "Skill baseline")):
            group = comparison[field]
            lines.append(f"{title} {group['key']}: " + ", ".join(f"{name} {_value(group[name])}" for name in baseline_columns))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--logs-root", type=Path, help="Directory holding logs/Development (default: $AGENT_CONTEXT_LOGS, else the evidence store)")
    parser.add_argument("--repository-root", type=Path, default=CHECKOUT, help="Agent Context checkout whose tags date the releases")
    parser.add_argument("--since", type=date.fromisoformat, metavar="YYYY-MM-DD", help="Keep runs completed from this UTC day on")
    parser.add_argument("--until", type=date.fromisoformat, metavar="YYYY-MM-DD", help="Keep runs completed up to this UTC day")
    parser.add_argument("--measure-transcripts", action="store_true", help="Measure runs without metrics from their local transcripts, on read only")
    parser.add_argument("--projects-root", type=Path, default=Path.home() / ".claude" / "projects", help="Claude Code transcripts root")
    parser.add_argument(
        "--desktop-sessions-root", type=Path, action="append", help="Claude desktop session store resolving local_ ids (repeatable)"
    )
    parser.add_argument("--compare", metavar="RUN_ID", help="Compare this run with its repository and skill baselines")
    parser.add_argument("--json", action="store_true", help="Print the scorecard as JSON")
    args = parser.parse_args(argv)
    from evidence_store import EvidenceError, reader_root

    try:
        root = reader_root(args.repository_root, args.logs_root).resolve()
    except EvidenceError as error:
        print(f"delivery_scorecard: {error}", file=sys.stderr)
        return 2
    development = root / DEVELOPMENT
    if not development.is_dir():
        print(f"delivery_scorecard: development logs not found under {root}", file=sys.stderr)
        return 2
    tags = release_tags(args.repository_root)
    runs = load_runs(development, args.since, args.until, tags)
    if args.measure_transcripts:
        measure_missing(runs, args.projects_root, args.desktop_sessions_root or default_desktop_roots())
    report = build(runs, tags, args.since, args.until)
    if args.compare:
        comparison = compare(runs, args.compare)
        if comparison is None:
            print(f"delivery_scorecard: run {args.compare} not found among the runs read", file=sys.stderr)
            return 2
        report["comparison"] = comparison
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(report, indent=2) if args.json else render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
