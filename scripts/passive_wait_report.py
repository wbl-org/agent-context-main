#!/usr/bin/env python3
"""Count the passive-wait turns of local Claude Code transcripts, the measure of issue 282.

A *turn* runs from a prompt the user typed to the last event of that session before the
next typed prompt (or the session's last event). A turn is *passive wait* when it lasts
longer than `--threshold-minutes` (10 by default) and no other session wrote any event
during it: the user had nothing else to watch or drive. Subagent transcripts count as
activity of their own session. Only counts, durations and session ids are printed, never
message text.

This is a documented reimplementation: the script of the original analysis (148 such turns,
about 72 hours, 5 October to 2 December 2026) is not in this repository, so the figures of
the issue are not reproducible with it. Compare like with like: run this tool on the 30 days
before the delegation domain was enabled, then on the 30 days after, with the same threshold.
`--target-max` (75 turns per 30 days) gives a verdict only for a window of at least 30 days that
starts at or after `--enabled-at`; otherwise the verdict is `not-measurable`, never a pass.

Usage:
  python scripts/passive_wait_report.py [--projects-root DIR] [--since YYYY-MM-DD] [--until YYYY-MM-DD]
      [--threshold-minutes 10] [--enabled-at YYYY-MM-DD] [--target-max 75]
"""

from __future__ import annotations

import argparse
import bisect
import json
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import claude_transcripts as transcripts  # noqa: E402

WINDOW_DAYS = 30


@dataclass
class Session:
    sid: str
    prompts: list[datetime]
    times: list[datetime]


def _session_id(root: Path, path: Path) -> str:
    relative = path.relative_to(root).parts
    # <project>/<session>.jsonl or <project>/<session>/subagents/<agent>.jsonl
    return Path(relative[1]).stem if len(relative) >= 2 else path.stem


def load_sessions(root: Path) -> dict[str, Session]:
    sessions: dict[str, Session] = {}
    for path in sorted(root.glob("*/*.jsonl")) + sorted(root.glob("*/*/subagents/*.jsonl")):
        sid = _session_id(root, path)
        session = sessions.setdefault(sid, Session(sid, [], []))
        main = len(path.relative_to(root).parts) == 2
        for event in transcripts.events(path):
            moment = transcripts.event_time(event)
            if moment is None:
                continue
            session.times.append(moment)
            if main and event.get("type") == "user" and transcripts.typed_by_user(event):
                kind = transcripts.human_input(event)
                if kind is not None and kind[0] == "message":
                    session.prompts.append(moment)
    for session in sessions.values():
        session.times.sort()
        session.prompts.sort()
    return sessions


def turns_of(session: Session) -> list[tuple[datetime, datetime]]:
    result = []
    for index, start in enumerate(session.prompts):
        following = session.prompts[index + 1] if index + 1 < len(session.prompts) else None
        stop = bisect.bisect_left(session.times, following) if following else len(session.times)
        begin = bisect.bisect_left(session.times, start)
        if stop > begin:
            result.append((start, session.times[stop - 1]))
    return result


def measure(sessions: dict[str, Session], *, threshold: timedelta, since: datetime | None, until: datetime | None) -> dict:
    timeline = sorted((moment, sid) for sid, session in sessions.items() for moment in session.times)
    stamps = [item[0] for item in timeline]
    total = long_turns = passive = 0
    passive_seconds = 0.0
    by_day: dict[str, int] = {}
    for sid, session in sessions.items():
        for start, end in turns_of(session):
            if (since and start < since) or (until and start >= until):
                continue
            total += 1
            if end - start <= threshold:
                continue
            long_turns += 1
            low, high = bisect.bisect_right(stamps, start), bisect.bisect_left(stamps, end)
            if any(timeline[index][1] != sid for index in range(low, high)):
                continue
            passive += 1
            passive_seconds += (end - start).total_seconds()
            by_day[start.date().isoformat()] = by_day.get(start.date().isoformat(), 0) + 1
    return {"turns": total, "longTurns": long_turns, "passiveTurns": passive,
            "passiveHours": round(passive_seconds / 3600, 2), "passiveByDay": dict(sorted(by_day.items()))}


def verdict(report: dict, *, enabled_at: date | None, target_max: int, since: date | None, until: date | None) -> dict:
    """`not-measurable` unless a window of at least 30 days starts at or after the enablement date."""
    if enabled_at is None:
        return {"status": "not-measurable", "reason": "no --enabled-at: the delegation domain is not recorded as enabled"}
    if since is None or until is None or since < enabled_at:
        return {"status": "not-measurable", "reason": "the window must start at or after --enabled-at and have both bounds"}
    if (until - since).days < WINDOW_DAYS:
        return {"status": "not-measurable", "reason": f"the window is shorter than {WINDOW_DAYS} days"}
    scaled = report["passiveTurns"] * WINDOW_DAYS / max((until - since).days, 1)
    return {"status": "met" if scaled < target_max else "not-met", "passiveTurnsPer30Days": round(scaled, 1), "targetMax": target_max}


def _day(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.combine(date.fromisoformat(value), datetime.min.time(), tzinfo=timezone.utc).astimezone()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--projects-root", type=Path, default=Path.home() / ".claude" / "projects")
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--threshold-minutes", type=float, default=10)
    parser.add_argument("--enabled-at")
    parser.add_argument("--target-max", type=int, default=75)
    arguments = parser.parse_args(argv)
    try:
        since, until = _day(arguments.since), _day(arguments.until)
        sessions = load_sessions(arguments.projects_root)
    except (OSError, ValueError) as error:
        print(json.dumps({"status": "error", "error": str(error)}))
        return 2
    report = measure(sessions, threshold=timedelta(minutes=arguments.threshold_minutes), since=since, until=until)
    report.update(
        status="measured", sessions=len(sessions), thresholdMinutes=arguments.threshold_minutes, since=arguments.since, until=arguments.until,
        verdict=verdict(report, enabled_at=date.fromisoformat(arguments.enabled_at) if arguments.enabled_at else None,
                        target_max=arguments.target_max, since=date.fromisoformat(arguments.since) if arguments.since else None,
                        until=date.fromisoformat(arguments.until) if arguments.until else None),
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
