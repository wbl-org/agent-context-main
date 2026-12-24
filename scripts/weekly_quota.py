#!/usr/bin/env python3
"""Record and read the used share of the Claude weekly quota on this machine.

Claude Code passes `rate_limits.seven_day.used_percentage` (0 to 100) only on
the standard input of a status line command
(https://code.claude.com/docs/en/statusline), so no other local source holds
it. `record` is such a command, used only when the user opts in: it reads the
status line input, writes the percentage and the UTC time it was seen, nothing
else, to `weekly-quota.json` in the machine state directory of
`machine_lock.py`, and prints nothing. With `--pass-through` it first copies
the input unchanged to its output instead, so the status line command the user
already had runs after it in a pipe, in Claude Code's own shell, and shows and
exits as before. An input without the value (no subscription, before the first
API response, after the window reset), malformed input or a failed write
records nothing. A lower value does not replace a recent higher one: within a
weekly window use only rises, so a lower value comes from a session that has
not refreshed its limits yet, or from a reset, which the higher value then
overstates until no session has recorded it for MAX_AGE. The check is not locked, so two
sessions recording at the same instant can leave the lower value until the
next refresh. `recordedAt` is when the session last wrote its transcript
(`transcript_path` of the input), which follows each API response that brings
the value, or the time the recorder ran when that file cannot be read. That
time is a proxy: an idle session re-rendering its status line does not re-date
its old value unless something else wrote the transcript since (session
metadata can), and a session whose transcript is idle for over MAX_AGE, such as
one only waiting on background subagents, records nothing. An equal value seen
no later than the stored one does not replace it, so an idle session
re-rendering the same value never makes the record look older; a higher value
seen earlier still replaces a newer lower one.

The delivery session slot count reads the value through `read_recent` when
neither its `--weekly-used` nor `AGENT_CONTEXT_WEEKLY_USED` gives one; a missing,
malformed, future-dated or stale (older than MAX_AGE) value stays unknown.

It is off by default, and stays off: on 2026-12-23 the user decided not to
enable it (#625), and no setup script does. Before enabling it later, check
that the client in use runs a status line (see below). With no status
line configured, set the `statusLine` object of `~/.claude/settings.json` to
`{"type": "command", "command": "<command>"}`; with one, change only its
`command` and keep its other keys (`padding`, `refreshInterval` and so on).
Escape each double quote of the command as `\\"` in the JSON, with the
checkout path quoted and written with forward slashes (`python3` outside
Windows):
  python "C:/path/to/agent-context/scripts/weekly_quota.py" record
or, to keep the existing status line command, put the recorder in front of it
in a pipe, wrapping a compound Bash command in `{ ...; }`:
  python "C:/path/to/agent-context/scripts/weekly_quota.py" record --pass-through | <existing command>
Claude Code runs status line commands through Git Bash on Windows when it is
installed, else through PowerShell, and through a shell elsewhere. Use the
pipe form under PowerShell only with an existing command that reads its
standard input and only in PowerShell 7.4 or later: PowerShell takes no
`{ ...; }` block, and earlier versions, Windows PowerShell 5.1 included,
re-encode text piped between native commands (a byte-order mark, non-ASCII
characters, line ends), so the next command does not get the input
unchanged. A value
is recorded only by sessions that run a status line. Claude Code 2.1.355 ran
none with `stream-json` input and output, as T3 Code starts it, with or without
`--print` (tested 2026-12-23, while a hook of the same settings file ran); the
desktop app was not tested. Without a terminal session, `slots`
keeps reporting that nothing was recorded: pass `--weekly-used` or set
`AGENT_CONTEXT_WEEKLY_USED`.

Usage:
  python scripts/weekly_quota.py record [--pass-through] [--state-root DIR]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import machine_lock  # noqa: E402
from script_helpers import write_json  # noqa: E402

QUOTA_FILE = "weekly-quota.json"
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# A running Claude session refreshes its status line on every assistant message, so a session asking
# for slots normally sees a value minutes old; an older one may predate a weekly reset.
MAX_AGE = dt.timedelta(minutes=60)
CLOCK_SKEW = dt.timedelta(minutes=5)


def quota_path(root: Path | None = None) -> Path:
    """The recorded value's file under the machine state directory, or under `root` when given."""
    return (root or machine_lock.state_root()) / QUOTA_FILE


def percentage(value: object) -> float | None:
    """`value` as a percentage from 0 to 100, or None for anything else (booleans, NaN, huge integers and text included)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
        return None
    return float(value)


def extract(payload: object) -> float | None:
    """The weekly used percentage of a status line input, or None when Claude Code sent none."""
    limits = payload.get("rate_limits") if isinstance(payload, dict) else None
    window = limits.get("seven_day") if isinstance(limits, dict) else None
    return percentage(window.get("used_percentage")) if isinstance(window, dict) else None


def seen_at(payload: object, now: dt.datetime) -> dt.datetime:
    """When the session last wrote its transcript (`transcript_path`), else `now`; never later than `now`."""
    path = payload.get("transcript_path") if isinstance(payload, dict) else None
    if not isinstance(path, str) or not path:
        return now
    try:
        written = dt.datetime.fromtimestamp(os.stat(path).st_mtime, dt.timezone.utc)
    except (OSError, ValueError, OverflowError):
        return now
    return min(now, written)


def record(payload: object, root: Path | None = None, now: dt.datetime | None = None) -> bool:
    """Save the payload's weekly percentage and when it was seen; False when it has none, is already
    stale, is below a recent value or equal to it and seen no later, or the write fails."""
    used = extract(payload)
    if used is None:
        return False
    moment = now or dt.datetime.now(dt.timezone.utc)
    seen = seen_at(payload, moment)
    if moment - seen > MAX_AGE:
        return False
    recent, recent_at, _ = read_recent(root, moment)
    stamp = seen.strftime(TIME_FORMAT)
    if recent is not None and (used < recent or (used == recent and stamp <= recent_at)):
        return False
    try:
        write_json(quota_path(root), {"usedPercentage": used, "recordedAt": stamp})
    except OSError:
        return False
    return True


def read_recent(
    root: Path | None = None, now: dt.datetime | None = None, max_age: dt.timedelta = MAX_AGE
) -> tuple[float | None, str | None, str | None]:
    """(percentage, recordedAt, None) for a recent recorded value, else (None, None, why it is unknown)."""
    path = quota_path(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, None, "nothing recorded"
    except (OSError, ValueError, RecursionError):
        return None, None, f"recorded value unreadable in {path}"
    used = percentage(data.get("usedPercentage")) if isinstance(data, dict) else None
    recorded_at = data.get("recordedAt") if isinstance(data, dict) else None
    try:
        moment = dt.datetime.strptime(recorded_at, TIME_FORMAT).replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        moment = None
    if used is None or moment is None:
        return None, None, f"recorded value malformed in {path}"
    current = now or dt.datetime.now(dt.timezone.utc)
    if moment - current > CLOCK_SKEW:
        return None, None, f"recorded value dated in the future ({recorded_at})"
    if current - moment > max_age:
        return None, None, f"recorded value stale ({recorded_at}, over {int(max_age.total_seconds() // 60)} minutes old)"
    return used, recorded_at, None


def pass_through(data: bytes) -> None:
    """Copy the status line input to stdout for the existing status line command that reads it next."""
    try:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    except OSError:
        # The next command stopped reading (a broken pipe): its status line does not need the rest, and
        # pointing stdout at the null device keeps Python's exit-time flush from failing again.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.close(devnull)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    recorder = commands.add_parser("record", help="Status line command: record the weekly percentage from stdin")
    recorder.add_argument("--pass-through", action="store_true",
                          help="Copy the input to stdout first, for an existing status line command piped after this one")
    recorder.add_argument("--state-root", type=Path, help="Machine state directory (default: machine_lock.state_root())")
    arguments = parser.parse_args(argv)
    data = sys.stdin.buffer.read()
    if arguments.pass_through:
        pass_through(data)
    try:
        payload = json.loads(data)
    except (ValueError, RecursionError):
        payload = None
    record(payload, arguments.state_root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
