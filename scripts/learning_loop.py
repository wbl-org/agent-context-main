#!/usr/bin/env python3
"""Close the correction-miner learning loop: pick the clusters to change, record each pushed change, measure its effect, report the week.

Works on the weekly reports of `correction_miner.py` and on one ledger of the
changes the loop pushed, both under `logs/Research/correction-miner/` of the
evidence repository. `docs/learning-loop.md` describes the loop and the
schemas of the ledger and of the weekly report.

Subcommands:

- `candidates --report R [--ledger L] [--git CHECKOUT] [--ref origin/main]`
  prints the flagged clusters of R that need a change, with their routing,
  count, delta and redacted example. A cluster is skipped when the ledger holds
  a change for it whose effect is not `worse`, or when a commit of `--ref`
  carries its `Learning-Loop-Cluster:` trailer without a ledger entry; such a
  commit is listed under `unrecorded` so that the run records it.
- `record --report R --ledger L --cluster ID --commit SHA --summary TEXT
  [--path P ...]` appends one pushed change, with the cluster's routing and
  count in R as the count before. A commit already recorded, a cluster absent
  from R, and a path that is not repository-relative are refused: a path must
  use `/` separators, start with none, hold no `..` segment, and use only
  letters, digits, spaces and `_ . - / @ + ( ) = , ~` (no `:`, `\\` or line
  break).
- `measure --report R --ledger L` measures every change dated before R: the
  cluster's count in R (0 when absent) against the count before gives
  `effective` (at most 75 %), `worse` (at least 125 % and higher), or
  `neutral`. A rerun for the same report date replaces its measurement.
- `subagent-lesson --report R [--baseline-count N | --evidence E]` compares large-file refusals
  in subagent transcripts only. Supply N only after verifying comparable
  pre/post-deployment windows and exposure (see docs/learning-loop.md).
  The scheduled run uses structured `--evidence E` instead; the same evidence
  is passed to `weekly --subagent-evidence E` for durable publication.
- `subagent-closeout --weekly-report W --receipt R [--correction-commit SHA]`
  checks the exact weekly report against a fresh evidence sync snapshot and
  returns the next action and immutable report link; it performs no mutation.
- `weekly --report R [--ledger L] --reports-dir DIR [--outcomes FILE]
  [--subagent-evidence E] --output W` writes the weekly report: headline and its trend over the
  miner reports of DIR, top clusters, the changes pushed this week, the
  measured effect of earlier ones, and the clusters left to an issue or
  skipped (`--outcomes`, a JSON list of `{id, outcome, detail}` with outcome
  `issue` or `skipped`).
- `retro [--run-record R] [--delivery-plan P] [--projects-root DIR]
  [--lessons L] [--ledger G] [--agent-context DIR] [--repository-root DIR]
  [--memory-dir DIR]` is the end-of-task retro of one delivery. From the run
  record's `metrics` block, the delivery plan and the run's own transcripts it
  lists what cost time or rework, as counts; the error and shell-guard signals
  carry their weekly cluster id. For each lesson of L (a JSON list of `{id,
  kind, summary, match}` objects, kind `workflow-rule`, `repository-fact` with
  `repository` and an optional `path`, or `personal-fact`, and an optional
  `clusterId`) it names the destination (`agent-context`, `repository-doc`,
  `memory`) and whether the `match` phrase already appears there
  (`update-existing` with file and line) or not (`add`). A lesson with a
  `clusterId` goes to `weekly-loop`: the weekly run owns its change. A repeated
  `match` is a `duplicate`. It writes nothing.

`candidates` and `weekly` read no ledger without `--ledger`, which is right
before the first change; a `--ledger` path that does not exist is an error, so
a mistyped path is never read as an empty ledger.

The ledger and weekly report copy only cluster ids, counts, commits, changed
paths, one-line summaries and the miner's redacted excerpts.

Exit status: 0 on success; 1 when `record` is refused, `--outcomes` is
invalid, or a retro lesson is invalid; 2 when a file cannot be read or is not
of the expected shape.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from script_helpers import run_bounded

TRAILER = "Learning-Loop-Cluster"
REPORTS_PATH = "logs/Research/correction-miner"
EFFECTIVE_RATIO = 0.75
WORSE_RATIO = 1.25
TOP_CLUSTERS = 10
TREND_POINTS = 26
REPORT_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")
COMMIT = re.compile(r"^[0-9a-f]{7,40}$")
# Matched whole (`fullmatch`): no leading `/`, no drive colon, backslash or line break.
RELATIVE_PATH = re.compile(r"[\w.@+()-][\w./ @+()=,~-]*")
OUTCOMES = {"issue", "skipped"}
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
# Where each kind of retro lesson lives, and how the delivery applies it at close without an unreviewed commit.
RETRO_DESTINATIONS = {"workflow-rule": "agent-context", "repository-fact": "repository-doc", "personal-fact": "memory"}
RETRO_APPLY = {
    "agent-context": "change it through agent-context-maintainer (skill-updater for a skill) under the pre-push gate, "
    "or file it through github-issue-reporter when this session cannot complete it",
    "repository-doc": "record it as a run-record followUps entry `retro-<id>` naming the doc; the next delivery on the repository applies it",
    "memory": "update the named memory file, or add one fact file and its index line",
    "weekly-loop": "nothing now: the weekly correction-miner run counts the cluster and decides its change",
}
AGENT_CONTEXT_DIRS = (".agents", "code-quality", "common-problems", "docs", "setup", "templates")
# Eval fixtures quote rules as test data, so a hit there is not where a lesson lives.
SKIPPED_DIRS = {".git", ".cache", "node_modules", ".venv", "dist", "build", "bin", "obj", "skill-evals"}
LESSON_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
# `retro-<id>` must fit the 64-character follow-up id of a run record.
LESSON_ID_LENGTH = 58
REPOSITORY_NAME = re.compile(r"[\w.-]+/[\w.-]+")
CLUSTER_ID = re.compile(r"(?:error|shell-guard|message):\S.*")
CORRECTION_CYCLES = re.compile(r"^- Correction cycles used: `(\d+)`", re.M)
SUMMARY_LENGTH = 200
MATCH_LENGTH = (8, 120)
EXISTING_HITS = 5


class LoopError(Exception):
    """A file that cannot be read or has the wrong shape (exit 2)."""


class Refused(Exception):
    """A request that the ledger or the arguments refuse (exit 1)."""


def load_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise LoopError(f"cannot read {path}: {error}") from error


def load_report(path: Path) -> dict:
    report = load_json(path)
    if not isinstance(report, dict) or not isinstance(report.get("clusters"), list):
        raise LoopError(f"{path} is not a correction miner report")
    return report


def load_ledger(path: Path | None, must_exist: bool = False) -> dict:
    """Load the ledger; `must_exist` makes a missing file an error, so a mistyped `--ledger` path is not read as an empty ledger."""
    if path is not None and must_exist and not path.exists():
        raise LoopError(f"ledger {path} does not exist")
    if path is None or not path.exists():
        return {"schemaVersion": 1, "entries": []}
    ledger = load_json(path)
    if not isinstance(ledger, dict) or not isinstance(ledger.get("entries"), list):
        raise LoopError(f"{path} is not a learning-loop ledger")
    return ledger


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def report_date(report: dict) -> str:
    """The local date the report was produced, from the end of its window."""
    until = (report.get("window") or {}).get("until")
    if not isinstance(until, str) or len(until) < 10:
        raise LoopError("the report has no window end date")
    return until[:10]


def cluster_map(report: dict) -> dict[str, dict]:
    return {item["id"]: item for item in report["clusters"] if isinstance(item, dict) and isinstance(item.get("id"), str)}


def same_commit(left: str, right: str) -> bool:
    size = min(len(left), len(right))
    return size >= 7 and left[:size] == right[:size]


def trailer_commits(checkout: Path, ref: str) -> list[tuple[str, str]]:
    """Every (commit, cluster id) pair that a `Learning-Loop-Cluster:` trailer of `ref` names."""
    command = ["git", "-C", str(checkout), "log", "--no-show-signature", f"--grep=^{TRAILER}:", f"--format=%H%x00%(trailers:key={TRAILER},valueonly)%x1e", "--end-of-options", ref]
    try:
        result = run_bounded(command)
        result.check_returncode()
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise LoopError(f"cannot read the trailers of {ref} in {checkout}: {error}") from error
    pairs = []
    for record in result.stdout.split("\x1e"):
        commit, _, values = record.strip().partition("\x00")
        for value in values.splitlines():
            if commit and value.strip():
                pairs.append((commit, value.strip()))
    return pairs


def candidates(report: dict, ledger: dict, trailers: list[tuple[str, str]]) -> dict:
    entries = ledger["entries"]
    recorded = [entry.get("commit", "") for entry in entries]
    unrecorded = [
        {"id": cluster, "commit": commit}
        for commit, cluster in trailers
        if not any(same_commit(commit, known) for known in recorded)
    ]
    picked, skipped = [], []
    items = cluster_map(report)
    for cluster_id in report.get("flagged", []):
        item = items.get(cluster_id)
        if item is None:
            continue
        held = [entry for entry in entries if entry.get("clusterId") == cluster_id and entry.get("effect") != "worse"]
        pending = [change for change in unrecorded if change["id"] == cluster_id]
        if held:
            latest = held[-1]
            skipped.append({"id": cluster_id, "reason": f"change {latest.get('commit', '')[:12]} is {latest.get('effect', 'pending')}"})
        elif pending:
            skipped.append({"id": cluster_id, "reason": f"unrecorded change {pending[0]['commit'][:12]}"})
        else:
            picked.append({key: item.get(key) for key in ("id", "routing", "count", "previous", "delta", "example")})
    return {"date": report_date(report), "candidates": picked, "skipped": skipped, "unrecorded": unrecorded}


def record(report: dict, ledger: dict, cluster_id: str, commit: str, summary: str, paths: list[str]) -> dict:
    commit = commit.strip().lower()
    if not COMMIT.match(commit):
        raise Refused(f"not a commit SHA: {commit}")
    if not summary.strip() or "\n" in summary:
        raise Refused("the summary must be one non-empty line")
    for path in paths:
        if not RELATIVE_PATH.fullmatch(path) or ".." in path.split("/"):
            raise Refused(f"not a repository-relative path: {path}")
    item = cluster_map(report).get(cluster_id)
    if item is None:
        raise Refused(f"cluster not in the report: {cluster_id}")
    if any(same_commit(commit, entry.get("commit", "")) for entry in ledger["entries"]):
        raise Refused(f"commit already recorded: {commit}")
    entry = {
        "clusterId": cluster_id,
        "routing": item.get("routing"),
        "commit": commit,
        "date": report_date(report),
        "countBefore": item.get("count"),
        "paths": sorted(set(paths)),
        "summary": summary.strip(),
        "measurements": [],
        "effect": "pending",
    }
    ledger["entries"].append(entry)
    return entry


def classify(before: int, count: int) -> str:
    if before <= 0:
        return "worse" if count > 0 else "neutral"
    if count <= before * EFFECTIVE_RATIO:
        return "effective"
    if count >= before * WORSE_RATIO and count > before:
        return "worse"
    return "neutral"


def full_week(since: object, until: object) -> bool:
    """The miner uses a fixed 7-day elapsed interval, including across DST."""
    start, end = evidence_timestamp(since), evidence_timestamp(until)
    return bool(start and end and
                datetime.fromisoformat(end) - datetime.fromisoformat(start) == timedelta(days=7))


def subagent_lesson(report: dict, baseline_count: int | None) -> dict:
    """Decide #263 only from a verified baseline and a measured subagent window."""
    entry = "large-file-printed-through-a-shell"
    split = report.get("shellGuardSubagentEntries")
    count = split.get(entry, 0) if isinstance(split, dict) else None
    if type(count) is not int or count < 0:
        count = None
    window = report.get("window")
    transcripts = report.get("subagentTranscripts")
    decision = "pending"
    if (
        isinstance(window, dict) and window.get("days") == 7
        and full_week(window.get("since"), window.get("until"))
        and type(transcripts) is int and transcripts > 0
        and type(baseline_count) is int and baseline_count > 0
        and count is not None
    ):
        decision = "effective" if classify(baseline_count, count) == "effective" else "revise"
    return {"baselineCount": baseline_count, "count": count, "subagentTranscripts": transcripts, "decision": decision}


def evidence_timestamp(value: object) -> str | None:
    """Keep only timezone-aware ISO timestamps, never arbitrary evidence text."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.isoformat() if parsed.tzinfo is not None else None


def evidence_count(value: object) -> int | None:
    return value if type(value) is int and value > 0 else None


def subagent_evidence(report: dict, path: Path) -> dict:
    """Recompute the lesson decision from the miner report and redacted attestations."""
    raw = load_json(path)
    if not isinstance(raw, dict):
        raise LoopError("subagent evidence must be a JSON object")
    evidence = {
        key: evidence_timestamp(raw.get(key))
        for key in ("baselineSince", "baselineUntil", "sessionsRestartedBy")
    }
    evidence.update({
        key: evidence_count(raw.get(key))
        for key in ("baselineCount", "baselineSubagentTranscripts")
    })
    version = raw.get("shellGuardVersion")
    evidence["shellGuardVersion"] = (
        version if isinstance(version, str) and re.fullmatch(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}", version) else None
    )
    for key in ("baselineVerified", "exposureVerified", "lessonRetained",
                "populationComparable", "countingMethodComparable"):
        evidence[key] = raw.get(key) is True
    reasons = []
    window = report.get("window")
    since = evidence_timestamp(window.get("since")) if isinstance(window, dict) else None
    until = evidence_timestamp(window.get("until")) if isinstance(window, dict) else None
    baseline_since, baseline_until = evidence["baselineSince"], evidence["baselineUntil"]
    if not (evidence["baselineVerified"] and evidence["baselineCount"]
            and evidence["baselineSubagentTranscripts"] and baseline_since and baseline_until
            and full_week(baseline_since, baseline_until)
            and since and datetime.fromisoformat(baseline_until) <= datetime.fromisoformat(since)):
        reasons.append("baseline-unverified")
    if not (since and until and window.get("days") == 7
            and full_week(since, until)):
        reasons.append("post-window-unverified")
    version = evidence["shellGuardVersion"]
    restart = evidence["sessionsRestartedBy"]
    if not (version and tuple(map(int, version.split("."))) >= (0, 7, 0)
            and evidence["lessonRetained"] and evidence["exposureVerified"]
            and restart and since and datetime.fromisoformat(restart) <= datetime.fromisoformat(since)):
        reasons.append("deployment-exposure-unverified")
    if not evidence["populationComparable"] or not evidence["countingMethodComparable"]:
        reasons.append("comparability-unverified")
    result = subagent_lesson(report, evidence["baselineCount"] if not reasons else None)
    if result["count"] is None:
        reasons.append("subagent-split-missing")
    transcripts = evidence_count(result["subagentTranscripts"])
    if transcripts is None:
        reasons.append("subagent-transcripts-missing")
    return {
        "baselineCount": evidence["baselineCount"],
        "count": result["count"],
        "subagentTranscripts": transcripts,
        "decision": "pending" if reasons else result["decision"],
        "pendingReasons": reasons,
        "evidence": evidence,
    }


def subagent_closeout(expected_path: Path, receipt_path: Path, correction_commit: str | None = None) -> dict:
    """Gate #263 actions on the exact weekly report in a freshly synchronized snapshot.

    The caller obtains the receipt from evidence_store sync after publication,
    and supplies a correction commit only after verifying its release on main.
    This command never mutates GitHub or the guidance.
    """
    expected = load_json(expected_path)
    receipt = load_json(receipt_path)
    if not isinstance(expected, dict) or not isinstance(receipt, dict):
        raise LoopError("weekly report and evidence receipt must be JSON objects")
    date = expected.get("date")
    if not isinstance(date, str) or not REPORT_NAME.fullmatch(date + ".json"):
        raise LoopError("weekly report has no valid date")
    repository, head = receipt.get("repository"), receipt.get("head")
    root = receipt_path.resolve().parent
    if (receipt.get("schemaVersion") != 1 or receipt.get("target") != REPORTS_PATH
            or repository != "wbl-org/agent-context-logs" or receipt.get("branch") != "main"
            or receipt.get("root") != str(root) or "published" in receipt
            or not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head)):
        raise LoopError("a fresh correction-miner evidence sync receipt is required")
    path = f"{REPORTS_PATH}/weekly/{date}.json"
    published = root / path
    if not published.is_file() or load_json(published) != expected:
        return {"status": "awaiting-publication"}
    lesson = expected.get("subagentLesson")
    if not isinstance(lesson, dict) or lesson.get("decision") not in ("effective", "revise") or lesson.get("pendingReasons") != []:
        return {"status": "pending"}
    evidence, window = lesson.get("evidence"), expected.get("window")
    if (not isinstance(evidence, dict) or not isinstance(window, dict) or window.get("days") != 7
            or not full_week(evidence.get("baselineSince"), evidence.get("baselineUntil"))
            or not full_week(window.get("since"), window.get("until"))):
        return {"status": "pending"}
    result = {"status": "ready-to-close", "decision": lesson["decision"],
              "reportUrl": f"https://github.com/{repository}/blob/{head}/{path}"}
    if lesson["decision"] == "revise":
        if correction_commit is None:
            result["status"] = "action-required"
        elif not re.fullmatch(r"[0-9a-f]{40}", correction_commit):
            raise Refused("a verified full correction commit SHA is required")
        else:
            result["correctionUrl"] = f"https://github.com/wbl-org/agent-context/commit/{correction_commit}"
    return result


def measure(report: dict, ledger: dict) -> list[dict]:
    """Measure each change dated before the report; return the entries measured."""
    date = report_date(report)
    counts = {key: item.get("count", 0) for key, item in cluster_map(report).items()}
    measured = []
    for entry in ledger["entries"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("date"), str) or entry["date"] >= date:
            continue
        before = entry.get("countBefore") or 0
        count = counts.get(entry.get("clusterId"), 0)
        point = {"date": date, "count": count, "delta": count - before, "effect": classify(before, count)}
        history = [old for old in entry.get("measurements", []) if old.get("date") != date]
        entry["measurements"] = sorted([*history, point], key=lambda old: old["date"])
        entry["effect"] = entry["measurements"][-1]["effect"]
        measured.append(entry)
    return measured


def trend(reports_dir: Path, date: str) -> list[dict]:
    points = []
    for path in sorted(reports_dir.glob("*.json")):
        if not REPORT_NAME.match(path.name) or path.stem > date:
            continue
        report = load_json(path)
        if not isinstance(report, dict):
            continue
        points.append({
            "date": path.stem,
            "humanMessages": report.get("humanMessages"),
            "pullRequestsCreated": report.get("pullRequestsCreated"),
            "humanMessagesPerPullRequest": report.get("humanMessagesPerPullRequest"),
        })
    return points[-TREND_POINTS:]


def load_outcomes(path: Path | None) -> list[dict]:
    if path is None:
        return []
    outcomes = load_json(path)
    if not isinstance(outcomes, list):
        raise Refused("--outcomes must be a JSON list")
    for item in outcomes:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or item.get("outcome") not in OUTCOMES:
            raise Refused(f"invalid outcome: {item!r}")
    return [{"id": item["id"], "outcome": item["outcome"], "detail": str(item.get("detail", ""))[:200]} for item in outcomes]


def weekly(report: dict, ledger: dict, reports_dir: Path, outcomes: list[dict], report_path: str,
           lesson: dict | None = None) -> dict:
    date = report_date(report)
    clusters = sorted(cluster_map(report).values(), key=lambda item: (-item.get("count", 0), item["id"]))
    entries = [entry for entry in ledger["entries"] if isinstance(entry, dict)]
    summary = {name: 0 for name in ("effective", "neutral", "worse", "pending")}
    for entry in entries:
        summary[entry.get("effect") if entry.get("effect") in summary else "pending"] += 1
    effects = []
    for entry in entries:
        if entry.get("date", "") >= date:
            continue
        latest = (entry.get("measurements") or [{}])[-1]
        effects.append({
            "clusterId": entry.get("clusterId"),
            "routing": entry.get("routing"),
            "commit": entry.get("commit"),
            "date": entry.get("date"),
            "countBefore": entry.get("countBefore"),
            "count": latest.get("count"),
            "delta": latest.get("delta"),
            "effect": entry.get("effect", "pending"),
            "weeksMeasured": len(entry.get("measurements") or []),
        })
    return {
        "schemaVersion": 1,
        "date": date,
        "minerReport": report_path,
        "window": report.get("window"),
        "headline": {
            "humanMessages": report.get("humanMessages"),
            "pullRequestsCreated": report.get("pullRequestsCreated"),
            "humanMessagesPerPullRequest": report.get("humanMessagesPerPullRequest"),
            "headlineDelta": report.get("headlineDelta"),
        },
        "headlineTrend": trend(reports_dir, date),
        "flaggedCount": len(report.get("flagged", [])),
        "topClusters": [
            {key: item.get(key) for key in ("id", "routing", "count", "previous", "delta", "flag")}
            for item in clusters[:TOP_CLUSTERS]
        ],
        "pushed": [
            {key: entry.get(key) for key in ("clusterId", "routing", "commit", "countBefore", "paths", "summary")}
            for entry in entries
            if entry.get("date") == date
        ],
        "effects": effects,
        "effectSummary": summary,
        "outcomes": outcomes,
        **({"subagentLesson": lesson} if lesson is not None else {}),
    }


def metric_signals(metrics: dict) -> list[dict]:
    """What a run's `metrics` block says cost rework or time; the first human message is the request, not a cost."""
    reviews = metrics.get("reviews") if isinstance(metrics.get("reviews"), dict) else {}
    humans = metrics.get("humanMessages")
    counted = (
        ("review revisions", reviews.get("revise"), "rework"),
        ("defects after review", metrics.get("defectsAfterReview"), "rework"),
        ("gate refusals", metrics.get("gateRefusals"), "time"),
        ("interrupts", metrics.get("interrupts"), "time"),
        ("follow-up human messages", humans - 1 if isinstance(humans, int) else None, "time"),
    )
    return [{"id": name, "count": count, "cost": cost} for name, count, cost in counted if isinstance(count, int) and count > 0]


def plan_signals(text: str) -> list[dict]:
    """Correction cycles, regression passes that found a regression, and recoveries, from a delivery plan."""
    cycles = CORRECTION_CYCLES.search(text)
    stages = []
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) >= 7 and cells[0].isdigit():
            stages.append((cells[1].strip("`"), cells[4]))
    counted = (
        ("correction cycles", int(cycles.group(1)) if cycles else 0, "rework"),
        ("regression passes that found a regression", sum(1 for stage, outcome in stages if stage == "regression" and "FOUND" in outcome), "rework"),
        ("recoveries", sum(1 for stage, _ in stages if stage == "recover"), "time"),
    )
    return [{"id": name, "count": count, "cost": cost} for name, count, cost in counted if count > 0]


def session_signals(metrics: dict, projects_root: Path) -> list[dict]:
    """The tool errors and shell-guard refusals of the run's own transcripts, as weekly-loop cluster ids."""
    from claude_transcripts import parse_time, session_transcripts
    from correction_miner import mine

    source = metrics.get("source") if isinstance(metrics.get("source"), dict) else {}
    session, since, until = source.get("transcriptSession"), source.get("since"), source.get("until")
    if not all(isinstance(value, str) for value in (session, since, until)):
        return []
    own, subagents = session_transcripts(projects_root, session)
    if own is None:
        return []
    try:
        report = mine(projects_root, parse_time(since), paths=[own, *subagents], until=parse_time(until))
    except ValueError as error:
        raise LoopError(f"the run record's metrics window is not readable: {error}") from error
    signals = [
        {"id": entry["name"], "count": entry["count"], "cost": "time", "clusterId": f"error:{entry['name']}"}
        for entry in report["errorClasses"]
        if entry["name"] != "shell-guard refusal"
    ]
    signals += [
        {"id": f"shell-guard {name}", "count": count, "cost": "time", "clusterId": f"shell-guard:{name}"}
        for name, count in report["shellGuardEntries"].items()
    ]
    return signals


def normalized(text: str) -> str:
    return " ".join(text.lower().split())


def lesson_text(lesson: dict, field: str, limits: tuple[int, int]) -> str:
    value = lesson.get(field)
    if not isinstance(value, str) or "\n" in value or not limits[0] <= len(value.strip()) <= limits[1]:
        raise Refused(f"lesson {lesson.get('id')!r}: `{field}` must be one line of {limits[0]} to {limits[1]} characters")
    return value.strip()


def check_lesson(lesson: object) -> dict:
    """A validated lesson, or Refused naming the first invalid field."""
    if not isinstance(lesson, dict):
        raise Refused("every lesson must be an object")
    if not isinstance(lesson.get("id"), str) or not LESSON_ID.fullmatch(lesson["id"]) or len(lesson["id"]) > LESSON_ID_LENGTH:
        raise Refused(f"lesson id {lesson.get('id')!r} must be lowercase kebab-case of at most {LESSON_ID_LENGTH} characters")
    if lesson.get("kind") not in RETRO_DESTINATIONS:
        raise Refused(f"lesson {lesson['id']!r}: kind must be one of {', '.join(sorted(RETRO_DESTINATIONS))}")
    checked = {
        "id": lesson["id"],
        "kind": lesson["kind"],
        "summary": lesson_text(lesson, "summary", (1, SUMMARY_LENGTH)),
        "match": lesson_text(lesson, "match", MATCH_LENGTH),
    }
    cluster = lesson.get("clusterId")
    if cluster is not None:
        if not isinstance(cluster, str) or not CLUSTER_ID.fullmatch(cluster):
            raise Refused(f"lesson {lesson['id']!r}: clusterId must be a miner cluster id such as error:<class> or shell-guard:<entry>")
        checked["clusterId"] = cluster
    if lesson["kind"] == "repository-fact":
        if not isinstance(lesson.get("repository"), str) or not REPOSITORY_NAME.fullmatch(lesson["repository"]):
            raise Refused(f"lesson {lesson['id']!r}: a repository fact needs `repository` as <owner>/<name>")
        checked["repository"] = lesson["repository"]
        path = lesson.get("path")
        if path is not None:
            if not isinstance(path, str) or not RELATIVE_PATH.fullmatch(path) or ".." in path.split("/"):
                raise Refused(f"lesson {lesson['id']!r}: `path` must be repository-relative")
            checked["path"] = path
    return checked


def markdown_files(root: Path, subdirectories: tuple[str, ...] | None) -> list[Path]:
    """The Markdown files under `root` (or only its `subdirectories`), skipping caches, dependencies and Git data."""
    starts = [root / name for name in subdirectories] if subdirectories else [root]
    found = []
    for start in starts:
        for directory, names, files in os.walk(start):
            names[:] = sorted(name for name in names if name not in SKIPPED_DIRS)
            found += [Path(directory) / name for name in sorted(files) if name.endswith(".md")]
    return found


def existing_lines(root: Path, phrase: str, subdirectories: tuple[str, ...] | None) -> list[dict]:
    """Where the phrase already appears, case and spacing ignored, as repository-relative file and line."""
    wanted = normalized(phrase)
    hits = []
    for path in markdown_files(root, subdirectories):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for number, line in enumerate(lines, 1):
            if wanted in normalized(line):
                hits.append({"path": path.relative_to(root).as_posix(), "line": number})
                if len(hits) == EXISTING_HITS:
                    return hits
    return hits


def place(lesson: dict, roots: dict[str, Path | None], ledger: dict, seen: dict[str, str]) -> dict:
    """The destination and action of one lesson: duplicate, deferred to the weekly loop, update of an existing line, or addition."""
    placed = {key: lesson[key] for key in ("id", "kind", "summary") if key in lesson}
    placed.update({key: lesson[key] for key in ("repository", "path", "clusterId") if key in lesson})
    key = normalized(lesson["match"])
    if key in seen:
        return {**placed, "destination": None, "action": "duplicate", "duplicateOf": seen[key]}
    seen[key] = lesson["id"]
    if "clusterId" in lesson:
        changes = [entry for entry in ledger["entries"] if entry.get("clusterId") == lesson["clusterId"]]
        detail = (
            f"change {changes[-1].get('commit', '')[:12]} is {changes[-1].get('effect', 'pending')}"
            if changes
            else "no change recorded yet"
        )
        return {**placed, "destination": "weekly-loop", "action": "defer", "detail": detail, "apply": RETRO_APPLY["weekly-loop"]}
    destination = RETRO_DESTINATIONS[lesson["kind"]]
    root = roots.get(destination)
    hits = existing_lines(root, lesson["match"], AGENT_CONTEXT_DIRS if destination == "agent-context" else None) if root else []
    return {
        **placed,
        "destination": destination,
        "action": "update-existing" if hits else "add",
        "searched": root is not None,
        "existing": hits,
        "apply": RETRO_APPLY[destination],
    }


def directory(value: str | None) -> Path | None:
    """A given root as an existing directory, `~` expanded: a mistyped root must not read as "nothing found"."""
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_dir():
        raise LoopError(f"{value} is not a directory")
    return path


def retro(options: argparse.Namespace) -> dict:
    if not (options.run_record or options.delivery_plan or options.lessons):
        raise Refused("retro needs --run-record, --delivery-plan or --lessons")
    signals: list[dict] = []
    if options.run_record:
        run_record = load_json(Path(options.run_record))
        if not isinstance(run_record, dict):
            raise LoopError(f"{options.run_record} is not a run record")
        metrics = run_record.get("metrics") if isinstance(run_record.get("metrics"), dict) else {}
        signals += metric_signals(metrics)
        if options.projects_root:
            signals += session_signals(metrics, directory(options.projects_root))
    if options.delivery_plan:
        try:
            signals += plan_signals(Path(options.delivery_plan).read_text(encoding="utf-8"))
        except OSError as error:
            raise LoopError(f"cannot read {options.delivery_plan}: {error}") from error
    signals.sort(key=lambda signal: (signal["cost"] != "rework", -signal["count"], signal["id"]))
    placements: list[dict] = []
    if options.lessons:
        lessons = load_json(Path(options.lessons))
        if not isinstance(lessons, list):
            raise LoopError(f"{options.lessons} is not a JSON list of lessons")
        roots = {
            "agent-context": directory(options.agent_context),
            "repository-doc": directory(options.repository_root),
            "memory": directory(options.memory_dir),
        }
        ledger = load_ledger(Path(options.ledger) if options.ledger else None, must_exist=bool(options.ledger))
        seen: dict[str, str] = {}
        placements = [place(check_lesson(lesson), roots, ledger, seen) for lesson in lessons]
    summary: dict[str, int] = {}
    for placement in placements:
        summary[placement["destination"] or "duplicate"] = summary.get(placement["destination"] or "duplicate", 0) + 1
    return {"signals": signals, "lessons": placements, "summary": summary}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    pick = commands.add_parser("candidates", help="List the flagged clusters that need a change")
    pick.add_argument("--report", required=True)
    pick.add_argument("--ledger")
    pick.add_argument("--git", help="checkout whose history is searched for loop trailers")
    pick.add_argument("--ref", default="origin/main")
    add = commands.add_parser("record", help="Record one pushed change")
    add.add_argument("--report", required=True)
    add.add_argument("--ledger", required=True)
    add.add_argument("--cluster", required=True)
    add.add_argument("--commit", required=True)
    add.add_argument("--summary", required=True)
    add.add_argument("--path", dest="paths", action="append", default=[])
    check = commands.add_parser("measure", help="Measure the earlier changes against this report")
    check.add_argument("--report", required=True)
    check.add_argument("--ledger", required=True)
    lesson = commands.add_parser("subagent-lesson", help="Measure #263 with a verified comparable baseline")
    lesson.add_argument("--report", required=True)
    lesson_input = lesson.add_mutually_exclusive_group()
    lesson_input.add_argument("--baseline-count", type=int, help="verified comparable pre-deployment refusal count")
    lesson_input.add_argument("--evidence", help="structured redacted comparability evidence JSON")
    closeout = commands.add_parser("subagent-closeout", help="Gate #263 closeout on verified publication")
    closeout.add_argument("--weekly-report", required=True)
    closeout.add_argument("--receipt", required=True, help="fresh evidence_store sync receipt")
    closeout.add_argument("--correction-commit", help="verified full SHA of the released guidance correction")
    week = commands.add_parser("weekly", help="Write the weekly learning-loop report")
    week.add_argument("--report", required=True)
    week.add_argument("--ledger", help="omit before the first change, when no ledger exists yet")
    week.add_argument("--reports-dir", required=True)
    week.add_argument("--outcomes")
    week.add_argument("--subagent-evidence", help="same structured evidence JSON used for subagent-lesson")
    week.add_argument("--output", required=True)
    retrospective = commands.add_parser("retro", help="List what cost time or rework in one delivery and place its lessons")
    retrospective.add_argument("--run-record", help="the delivery's run record, with its metrics block")
    retrospective.add_argument("--delivery-plan", help="the delivery plan, for correction cycles, regressions and recoveries")
    retrospective.add_argument("--projects-root", help="Claude transcript root, to count the run's own tool errors")
    retrospective.add_argument("--lessons", help="JSON list of lessons to place")
    retrospective.add_argument("--ledger", help="learning-loop ledger, to name the change of a lesson's cluster")
    retrospective.add_argument("--agent-context", default=str(REPOSITORY_ROOT), help="Agent Context checkout searched for workflow rules")
    retrospective.add_argument("--repository-root", help="checkout of the repository that repository facts concern")
    retrospective.add_argument("--memory-dir", help="client memory directory searched for personal facts")
    return parser


def run(options: argparse.Namespace) -> dict:
    if options.command == "retro":
        return retro(options)
    if options.command == "subagent-closeout":
        return subagent_closeout(Path(options.weekly_report), Path(options.receipt), options.correction_commit)
    report = load_report(Path(options.report))
    if options.command == "subagent-lesson":
        if options.evidence:
            return subagent_evidence(report, Path(options.evidence))
        return subagent_lesson(report, options.baseline_count)
    ledger_path = Path(options.ledger) if options.ledger else None
    ledger = load_ledger(ledger_path, must_exist=options.command in {"candidates", "weekly"})
    if options.command == "candidates":
        pairs = trailer_commits(Path(options.git), options.ref) if options.git else []
        return candidates(report, ledger, pairs)
    if options.command == "record":
        entry = record(report, ledger, options.cluster, options.commit, options.summary, options.paths)
        write_json(ledger_path, ledger)
        return entry
    if options.command == "measure":
        measured = measure(report, ledger)
        write_json(ledger_path, ledger)
        return {"date": report_date(report), "measured": [{"clusterId": e["clusterId"], "effect": e["effect"]} for e in measured]}
    outcomes = load_outcomes(Path(options.outcomes) if options.outcomes else None)
    lesson = subagent_evidence(report, Path(options.subagent_evidence)) if options.subagent_evidence else None
    result = weekly(report, ledger, Path(options.reports_dir), outcomes, f"{REPORTS_PATH}/{Path(options.report).name}", lesson)
    write_json(Path(options.output), result)
    return {"output": options.output, "pushed": len(result["pushed"]), "effectSummary": result["effectSummary"]}


def main(argv: list[str] | None = None) -> int:
    try:
        options = build_parser().parse_args(argv)
    except SystemExit as error:
        return 2 if error.code else 0
    try:
        result = run(options)
    except LoopError as error:
        print(f"learning_loop: {error}", file=sys.stderr)
        return 2
    except Refused as error:
        print(f"learning_loop: {error}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
