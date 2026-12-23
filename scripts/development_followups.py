#!/usr/bin/env python3
"""List the follow-ups that development runs opened, and which later run closed each.

Run records are immutable, so a follow-up lives in two records: the run that
opens it lists `{id, summary}` under `followUps`, and a later run lists
`{ref: "<opening run ID>#<id>", resolution}` under `closesFollowUps`.
`dev_run.py validate` checks both fields strictly on new records; this reader is
lenient: a record without them has no follow-ups, an unreadable record or a
malformed entry becomes a warning, and a closing ref that matches no opened
follow-up is reported as unmatched. When several runs close the same
follow-up, the earliest closes it.

Older records only carry free-text `remainingItems`. They have no identity to
close, so they are never counted as open: `--legacy` lists those of each
target's latest run when that run predates the follow-up fields.

The tree is read under `--logs-root`, else `AGENT_CONTEXT_LOGS`: a synchronized
evidence snapshot root or a clone of the evidence repository. Without either, a
configured evidence store is fetched and its run records are read from Git, with
no snapshot on disk, and an unconfigured checkout reads its own `logs/`.

To read less, `--branch <name>` or `--target <dir>` keeps one target directory,
`--grep <text>` keeps the follow-ups whose id or summary contains the text, `--brief`
prints one line per follow-up and `--count` only the summary. `--older-than <days>`
keeps the follow-ups opened at least that many days ago, the list that
docs/follow-up-triage.md triages. Filters combine; with a target, text or age filter
the counts of the summary are those of the matches. Without these options the output
is unchanged.

Usage:
  python scripts/development_followups.py [--logs-root <root>] [--repository owner/repo ...] [--status open|closed|all] [--legacy] [--json]
      [--branch <name> | --target <dir>] [--grep <text>] [--older-than <days>] [--brief | --count]

A closing entry applies to a follow-up that an earlier run opened, whatever the
target or the repository of either run, so `--repository` still reads every
record to match closes; runs are ordered by the time their run ID starts with, then
by the ID. Any other closing entry is reported as unmatched.

Exit status: 0 when the report is complete, 1 when a run record of the listed
repositories is unreadable or none is found (the report is still printed, marked
incomplete), 2 when the log root cannot be read.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from evidence_store import EvidenceError, configured_store, reader_root
from project_development_state import parse_follow_up_ref, run_id_time
from repository_identity import LOGS_ROOT_VARIABLE, canonical_repository, evidence_directory_name

CHECKOUT = Path(__file__).resolve().parents[1]
DEVELOPMENT = Path("logs") / "Development"
EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def _instant(record: dict, run_id: str) -> datetime:
    """The run's order: `completedAt`, else `startedAt`, else the run-ID timestamp, else the epoch."""
    for field in ("completedAt", "startedAt"):
        value = record.get(field)
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                continue
            if parsed.tzinfo is not None:
                return parsed
    return run_id_time(run_id) or EPOCH


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _wanted_directories(repositories: list[str]) -> set[str]:
    return {evidence_directory_name(repository).casefold() for repository in repositories}


def _is_run_record(path: str) -> bool:
    parts = PurePosixPath(path).relative_to(DEVELOPMENT.as_posix()).parts
    return len(parts) >= 3 and parts[-2] == "runs" and parts[-1].endswith(".json")


def record_source(repository_root: Path, logs_root: Path | None) -> tuple[str, Path | dict[str, bytes]]:
    """What is read, for the report, with `logs/Development` of a directory or a configured store's run records by path."""
    store = None if logs_root or os.environ.get(LOGS_ROOT_VARIABLE) else configured_store(repository_root)
    if store is None:
        root = reader_root(repository_root, logs_root).resolve()
        if not (root / DEVELOPMENT).is_dir():
            raise EvidenceError(f"development logs not found: {root / DEVELOPMENT}")
        return str(root), root / DEVELOPMENT
    scope = DEVELOPMENT.as_posix()
    files = store.read_files(scope, _is_run_record)
    return store.route(scope)["url"], {PurePosixPath(path).relative_to(scope).as_posix(): content for path, content in files.items()}


def _record_files(source: Path | dict[str, bytes]) -> Iterator[tuple[PurePosixPath, Callable[[], bytes]]]:
    """Each run record's path under `logs/Development` with the call that reads it."""
    if isinstance(source, dict):
        for path, content in sorted(source.items()):
            yield PurePosixPath(path), lambda content=content: content
        return
    for path in sorted(source.glob("*/**/runs/*.json")):
        yield PurePosixPath(path.relative_to(source).as_posix()), path.read_bytes


def load_records(source: Path | dict[str, bytes], repositories: list[str]) -> tuple[list[dict], list[str]]:
    """Every readable run record of `source` (`logs/Development`, or its records by path), oldest first, with its target.

    Each record says whether it belongs to `repositories` (`selected`; every record without them). The records of
    other repositories are read too, since their runs may close a listed follow-up; only the selected ones warn.
    """
    wanted = _wanted_directories(repositories)
    records, warnings = [], []
    for relative, read in _record_files(source):
        selected = not wanted or relative.parts[0].casefold() in wanted
        try:
            record = json.loads(read().decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            if selected:
                warnings.append(f"{relative.as_posix()}: unreadable record: {error}")
            continue
        if not isinstance(record, dict):
            if selected:
                warnings.append(f"{relative.as_posix()}: the record is not a JSON object")
            continue
        run_id = record.get("runId") if isinstance(record.get("runId"), str) else relative.stem
        records.append(
            {
                "runId": run_id,
                "repository": canonical_repository(relative.parts[0].replace("__", "/", 1)),
                "target": "/".join(relative.parts[:-2]),
                "path": relative.as_posix(),
                "at": _instant(record, run_id),
                "record": record,
                "selected": selected,
            }
        )
    records.sort(key=lambda item: (item["at"], item["runId"]))
    return records, warnings


def _entries(item: dict, field: str, warnings: list[str]) -> list[dict]:
    value = item["record"].get(field)
    if value is None:
        return []
    if not isinstance(value, list):
        warnings.append(f"{item['path']}: {field} is not a list")
        return []
    entries = []
    for position, entry in enumerate(value):
        if isinstance(entry, dict):
            entries.append(entry)
        else:
            warnings.append(f"{item['path']}: {field}[{position}] is not an object")
    return entries


def collect(source: Path | dict[str, bytes], repositories: list[str] | None = None) -> dict:
    """Build the follow-up report of the run records of `repositories` in `source` (see `load_records`).

    A run of any repository can close a listed follow-up, so closes are matched over every record.
    """
    every, warnings = load_records(source, repositories or [])
    unreadable = len(warnings)
    records = [item for item in every if item["selected"]]
    order = sorted(every, key=lambda item: (run_id_time(item["runId"]) or EPOCH, item["runId"]))
    position = {item["runId"]: index for index, item in enumerate(order)}
    follow_ups: dict[str, dict] = {}
    for item in every:
        notes = warnings if item["selected"] else []
        for entry in _entries(item, "followUps", notes):
            identifier, summary = _text(entry.get("id")), _text(entry.get("summary"))
            if identifier is None:
                notes.append(f"{item['path']}: a follow-up has no id")
                continue
            ref = f"{item['runId']}#{identifier}"
            if ref in follow_ups and (follow_ups[ref]["selected"] or not item["selected"]):
                notes.append(f"{item['path']}: follow-up {ref} is opened twice; the first is kept")
                continue
            follow_ups[ref] = {
                "ref": ref,
                "id": identifier,
                "summary": summary or "",
                "status": "open",
                "repository": item["repository"],
                "target": item["target"],
                "openedBy": item["runId"],
                "openedAt": item["at"].isoformat() if item["at"] != EPOCH else None,
                "closedBy": None,
                "closedAt": None,
                "resolution": None,
                "selected": item["selected"],
            }
    unmatched = []
    for item in order:
        notes = warnings if item["selected"] else []
        for entry in _entries(item, "closesFollowUps", notes):
            ref = _text(entry.get("ref"))
            if parse_follow_up_ref(ref) is None:
                notes.append(f"{item['path']}: a closing entry has no valid ref")
                continue
            follow_up = follow_ups.get(ref)
            if follow_up is None or position[follow_up["openedBy"]] >= position[item["runId"]]:
                if item["selected"]:
                    unmatched.append({"ref": ref, "closedBy": item["runId"], "target": item["target"]})
            elif follow_up["status"] == "open":
                follow_up.update(
                    status="closed",
                    closedBy=item["runId"],
                    closedAt=item["at"].isoformat() if item["at"] != EPOCH else None,
                    resolution=_text(entry.get("resolution")),
                )
    latest: dict[str, dict] = {}
    for item in records:
        latest[item["target"]] = item
    legacy = []
    for target, item in sorted(latest.items()):
        record = item["record"]
        remaining = record.get("remainingItems")
        items = [text for text in map(_text, remaining) if text] if isinstance(remaining, list) else []
        if "followUps" not in record and items:
            legacy.append({"target": target, "runId": item["runId"], "items": items})
    listed = [{key: value for key, value in entry.items() if key != "selected"} for entry in follow_ups.values() if entry["selected"]]
    return {
        "summary": {
            "records": len(records),
            "open": sum(1 for entry in listed if entry["status"] == "open"),
            "closed": sum(1 for entry in listed if entry["status"] == "closed"),
            "unmatchedCloses": len(unmatched),
            "legacyRemainingItems": sum(len(entry["items"]) for entry in legacy),
            "warnings": len(warnings),
            "unreadable": unreadable,
            "complete": unreadable == 0 and bool(records),
        },
        "followUps": listed,
        "unmatchedCloses": unmatched,
        "legacy": legacy,
        "warnings": warnings,
    }


def select(report: dict, status: str, include_legacy: bool) -> dict:
    """Keep the follow-ups of `status` (`all` keeps both) and drop legacy items unless asked."""
    kept = [entry for entry in report["followUps"] if status == "all" or entry["status"] == status]
    return {**report, "followUps": kept, "legacy": report["legacy"] if include_legacy else []}


def _in_target(target: str, wanted: str) -> bool:
    """Whether `target` (`<repository directory>/<target directory>`) is `wanted`, written with or without the repository directory."""
    wanted = wanted.strip().strip("/\\").replace("\\", "/").casefold()
    directory = target.split("/", 1)[1] if "/" in target else target
    return wanted in (target.casefold(), directory.casefold())


def narrow(report: dict, target: str | None, text: str | None) -> dict:
    """Keep what belongs to `target` and mentions `text` (case-insensitive, on id and summary); recount the matches.

    Without either filter the report is returned as is. Unmatched closes and legacy items
    follow the same filters: the text is matched against their ref or items.
    """
    if target is None and text is None:
        return report
    needle = text.casefold() if text is not None else None

    def wanted(entry_target: str, *haystack: str) -> bool:
        if target is not None and not _in_target(entry_target, target):
            return False
        return needle is None or any(needle in part.casefold() for part in haystack)

    follow_ups = [entry for entry in report["followUps"] if wanted(entry["target"], entry["id"], entry["summary"])]
    unmatched = [entry for entry in report["unmatchedCloses"] if wanted(entry["target"], entry["ref"])]
    legacy = []
    for entry in report["legacy"]:
        items = [item for item in entry["items"] if needle is None or needle in item.casefold()]
        if items and (target is None or _in_target(entry["target"], target)):
            legacy.append({**entry, "items": items})
    summary = {
        **report["summary"],
        "open": sum(1 for entry in follow_ups if entry["status"] == "open"),
        "closed": sum(1 for entry in follow_ups if entry["status"] == "closed"),
        "unmatchedCloses": len(unmatched),
        "legacyRemainingItems": sum(len(entry["items"]) for entry in legacy),
    }
    return {**report, "summary": summary, "followUps": follow_ups, "unmatchedCloses": unmatched, "legacy": legacy}


def older_than(report: dict, days: int | None, now: datetime | None = None) -> dict:
    """Keep the follow-ups opened at least `days` days before `now`; recount them.

    A follow-up without an opening time is kept, since its age is unknown. Unmatched
    closes and legacy items have no opening time of their own and are dropped.
    """
    if days is None:
        return report
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    follow_ups = [entry for entry in report["followUps"] if entry["openedAt"] is None or datetime.fromisoformat(entry["openedAt"]) <= cutoff]
    summary = {
        **report["summary"],
        "open": sum(1 for entry in follow_ups if entry["status"] == "open"),
        "closed": sum(1 for entry in follow_ups if entry["status"] == "closed"),
        "unmatchedCloses": 0,
        "legacyRemainingItems": 0,
    }
    return {**report, "summary": summary, "followUps": follow_ups, "unmatchedCloses": [], "legacy": []}


def render_summary(summary: dict) -> str:
    text = (
        f"Follow-ups: {summary['open']} open, {summary['closed']} closed, {summary['unmatchedCloses']} unmatched closes "
        f"({summary['records']} run records, {summary['legacyRemainingItems']} legacy remaining items, {summary['warnings']} warnings)"
    )
    if not summary["complete"]:
        text += f" INCOMPLETE: {summary['unreadable']} unreadable records" if summary["unreadable"] else " INCOMPLETE: no run record found"
    return text


def render_text(report: dict, brief: bool = False) -> str:
    lines = [render_summary(report["summary"])]
    for entry in report["followUps"]:
        lines.append(f"- [{entry['status']}] {entry['ref']}: {entry['summary']}")
        if brief:
            if entry["status"] == "closed":
                lines[-1] += f" (closed by {entry['closedBy']})"
            continue
        lines.append(f"  {entry['target']}, opened by {entry['openedBy']}")
        if entry["status"] == "closed":
            lines.append(f"  closed by {entry['closedBy']}: {entry['resolution'] or ''}".rstrip())
    for entry in report["unmatchedCloses"]:
        lines.append(f"- [unmatched] {entry['ref']} closed by {entry['closedBy']} ({entry['target']})")
    for entry in report["legacy"]:
        lines.append(f"- [legacy] {entry['target']} ({entry['runId']}):")
        lines.extend(f"  - {item}" for item in entry["items"])
    lines.extend(f"! {warning}" for warning in report["warnings"])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository-root", type=Path, default=CHECKOUT, help="Agent Context checkout")
    parser.add_argument("--logs-root", type=Path, help="Directory holding logs/Development (default: $AGENT_CONTEXT_LOGS, else the evidence store)")
    parser.add_argument("--repository", action="append", default=[], help="Only this owner/repository (repeatable)")
    parser.add_argument("--status", choices=("open", "closed", "all"), default="open")
    parser.add_argument("--legacy", action="store_true", help="List the free-text remainingItems of each target's latest older run")
    parser.add_argument("--json", action="store_true", help="Print JSON instead of text")
    parser.add_argument("--target", help="Only this target directory, e.g. branches/main, pr-12 or tasks/PROJ-4 (with or without the repository directory)")
    parser.add_argument("--branch", help="Only the target directory of this branch (the name is URL-encoded as in the directory)")
    parser.add_argument("--grep", metavar="TEXT", help="Only follow-ups whose id or summary contains TEXT (case-insensitive)")
    parser.add_argument("--brief", action="store_true", help="One line per follow-up: no target line; JSON entries keep ref, status and summary")
    parser.add_argument("--count", action="store_true", help="Print only the summary (the counts of the matches when a filter is given)")
    parser.add_argument("--older-than", type=int, metavar="DAYS", help="Only follow-ups opened at least DAYS days ago, for triage (docs/follow-up-triage.md)")
    args = parser.parse_args(argv)
    if args.target is not None and args.branch is not None:
        parser.error("--target and --branch are mutually exclusive")
    if args.older_than is not None and args.older_than < 0:
        parser.error("--older-than takes a number of days, 0 or more")
    for option in ("target", "branch", "grep"):
        value = getattr(args, option)
        if value is not None and not value.strip():
            parser.error(f"--{option} needs a non-empty value: an empty filter would match every follow-up")
    target = f"branches/{quote(args.branch, safe='')}" if args.branch is not None else args.target
    try:
        logs_root, source = record_source(args.repository_root, args.logs_root)
        report = select(older_than(narrow(collect(source, args.repository), target, args.grep), args.older_than), args.status, args.legacy)
    except (EvidenceError, OSError, ValueError) as error:
        print(json.dumps({"status": "blocked", "error": str(error)}), file=sys.stderr)
        return 2
    if args.count:
        print(json.dumps({"logsRoot": logs_root, "summary": report["summary"]}, indent=2) if args.json else render_summary(report["summary"]))
        return 0 if report["summary"]["complete"] else 1
    if args.brief:
        report = {**report, "followUps": [{key: entry[key] for key in ("ref", "status", "summary")} for entry in report["followUps"]]} if args.json else report
    print(json.dumps({"logsRoot": logs_root, **report}, indent=2) if args.json else render_text(report, args.brief))
    return 0 if report["summary"]["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
