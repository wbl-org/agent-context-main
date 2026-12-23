#!/usr/bin/env python3
"""Count what the user had to say again and which tool errors recur, from local Claude transcripts.

Reads the JSONL transcripts under `~/.claude/projects` (subagent transcripts
included) for the last `--days` days and reports:

- sessions, human messages typed by the user, interrupts, pull requests created
  (distinct pull request URLs returned by `gh pr create`), and the headline
  number, human messages per pull request created;
- tool errors by class, the shell-guard refusals by `common-problems/` entry
  (with separate subagent counts), and skill invocations;
- short messages the user typed at least twice, redacted.

Each error class, shell-guard entry and repeated message is a cluster with a
routing: `hook-or-check` for a mechanical tool error, `eval-case` for a
repeated correction, `allow-list-review` for the user declining a tool call in
a permission prompt, `expected-outcome` for a test run's own failure report,
`rule-line` for the rest. With `--previous`, each cluster gets its earlier
count and delta, and a cluster whose count reaches `--threshold` while new or
growing is flagged for an issue, except an `allow-list-review` cluster, which
no change of the loop can prevent, and an `expected-outcome` one, which names no
mistake.

Only counts and redacted excerpts of at most 110 characters are written: paths,
URLs, e-mail addresses, commit SHAs and numbers are replaced, and no full
message or tool output is kept. The script writes nothing but `--output`.

Usage:
  python scripts/correction_miner.py --days 7 --output report.json
  python scripts/correction_miner.py --days 7 --previous last.json --threshold 10

Exit status: 0 on success, 2 when the transcript root or `--previous` cannot be read.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import scan_sensitive_content  # noqa: E402
from claude_transcripts import (  # noqa: E402
    ERROR_CLASSES,
    command_of,
    error_class,
    error_text,
    human_input,
    parse_time,
    skill_name,
)

MECHANICAL = {name for name, _ in ERROR_CLASSES}
# Error classes that a hook or check cannot change, with the routing that names who can.
ROUTING_BY_CLASS = {"user declined tool use": "allow-list-review", "test failure": "expected-outcome"}
# Routings the loop never flags: the change they ask for is the user's, not the loop's, or there is no mistake to prevent.
UNFLAGGED = {"allow-list-review", "expected-outcome"}
SHELL_GUARD_ENTRY = re.compile(r"common-problems/([\w.-]+?)(?:\.md)?\)")
PULL_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")
SHORT_MESSAGE = 40
EXCERPT = 110
SECRET_ASSIGNMENT = re.compile(
    r"(?i)(\b[\w.-]*(?:password|passwd|secret|token|api[_-]?key|key|auth(?:orization)?)[\w.-]*)(\s*[=:]\s*)"
    r"(?:(?:bearer|basic)\s+)?(?:\"[^\"]*\"|'[^']*'|[^\s\"']+)"
)
SCANNER_MARK = re.compile(r"\S*\[REDACTED:[\w-]+\]\S*")
REDACTIONS = (
    (re.compile(r"https?://\S+"), "<url>"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<email>"),
    (re.compile(r"(?:[A-Za-z]:)?[\\/][^\s\"'`]+|~[\\/][^\s\"'`]+"), "<path>"),
    (re.compile(r"\b[0-9a-f]{7,40}\b"), "<sha>"),
    (re.compile(r"\b[A-Za-z0-9_-]{24,}\b"), "<token>"),
    (re.compile(r"\d+"), "N"),
)


def redact(text: str) -> str:
    """Mask secrets, URLs, e-mail addresses, paths, SHAs and numbers, collapse spaces, and cut to the excerpt size.

    The sensitive-content scanner masks the credential shapes it detects, and
    `SECRET_ASSIGNMENT` masks the value of any `name=value` or `name: value`
    whose name looks like a secret, so a short key identifier survives neither.
    """
    text, _ = scan_sensitive_content.redact(text)
    text = SCANNER_MARK.sub("<token>", text)
    text = SECRET_ASSIGNMENT.sub(r"\1\2<secret>", text)
    for pattern, replacement in REDACTIONS:
        text = pattern.sub(replacement, text)
    return " ".join(text.split())[:EXCERPT]


def transcripts(root: Path, since: datetime) -> list[Path]:
    """Every transcript modified since `since`, subagent transcripts included."""
    cutoff = since.timestamp()
    return sorted(path for path in root.rglob("*.jsonl") if path.stat().st_mtime >= cutoff)


def in_window(event: dict, since: datetime, until: datetime | None = None) -> bool:
    """Whether the event happened since `since` (and by `until` when given); an event without a readable timestamp is left out."""
    stamp = event.get("timestamp")
    if not isinstance(stamp, str):
        return False
    try:
        moment = parse_time(stamp)
    except ValueError:
        return False
    return moment >= since and (until is None or moment <= until)


def mine(root: Path, since: datetime, paths: list[Path] | None = None, until: datetime | None = None) -> dict:
    """Count sessions, human messages, interrupts, pull requests, tool errors, refusals and skills since `since`.

    `paths` restricts the count to those transcripts, such as one session's (the end-of-task retro), and `until` ends the window.
    """
    counts = Counter()
    errors: Counter = Counter()
    examples: dict[str, str] = {}
    refusals: Counter = Counter()
    subagent_refusals: Counter = Counter()
    skills: Counter = Counter()
    short: Counter = Counter()
    pulls: set[str] = set()
    for path in transcripts(root, since) if paths is None else paths:
        subagent = "subagents" in path.parts
        counts["subagentTranscripts" if subagent else "sessions"] += 1
        creates: set[str] = set()
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict) or not in_window(event, since, until):
                    continue
                message = event.get("message") if isinstance(event.get("message"), dict) else {}
                content = message.get("content")
                blocks = content if isinstance(content, list) else []
                if event.get("type") == "assistant":
                    for block in blocks:
                        if not isinstance(block, dict) or block.get("type") != "tool_use":
                            continue
                        name = skill_name(block)
                        if name:
                            skills[name] += 1
                        command = command_of(block)
                        # A call without an id would match every result without one.
                        if command is not None and "gh pr create" in command and isinstance(block.get("id"), str):
                            creates.add(block["id"])
                    continue
                if event.get("type") != "user":
                    continue
                for block in blocks:
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        continue
                    text = error_text(block)
                    if block.get("tool_use_id") in creates and not block.get("is_error"):
                        pulls.update(PULL_URL.findall(text))
                    if block.get("is_error"):
                        # Keep diagnostic line starts; only non-permission patterns may also span blocks (Exit + code 1).
                        kind = error_class(text, joined_text=error_text(block, separator=" "))
                        errors[kind] += 1
                        if kind not in examples:
                            examples[kind] = redact(text)
                        if kind == "shell-guard refusal":
                            for entry in SHELL_GUARD_ENTRY.findall(text) or ["unnamed"]:
                                refusals[entry] += 1
                                if subagent:
                                    subagent_refusals[entry] += 1
                typed = None if subagent else human_input(event)
                if typed is None:
                    continue
                kind, text = typed
                if kind == "interrupt":
                    counts["interrupts"] += 1
                    continue
                counts["humanMessages"] += 1
                normalized = text.strip().lower()
                if len(normalized) <= SHORT_MESSAGE:
                    short[redact(normalized)] += 1
    return {
        "sessions": counts["sessions"],
        "subagentTranscripts": counts["subagentTranscripts"],
        "humanMessages": counts["humanMessages"],
        "interrupts": counts["interrupts"],
        "pullRequestsCreated": len(pulls),
        "humanMessagesPerPullRequest": round(counts["humanMessages"] / len(pulls), 1) if pulls else None,
        "errorClasses": [{"name": name, "count": count, "example": examples[name]} for name, count in errors.most_common()],
        "shellGuardEntries": dict(refusals.most_common()),
        "shellGuardSubagentEntries": dict(subagent_refusals.most_common()),
        "skills": dict(skills.most_common()),
        "repeatedShortMessages": {text: count for text, count in short.most_common() if count >= 2},
    }


def clusters(report: dict) -> list[dict]:
    items = []
    for entry in report["errorClasses"]:
        if entry["name"] == "shell-guard refusal":
            continue
        routing = ROUTING_BY_CLASS.get(entry["name"], "hook-or-check" if entry["name"] in MECHANICAL else "rule-line")
        items.append({"id": f"error:{entry['name']}", "count": entry["count"], "routing": routing, "example": entry["example"]})
    for name, count in report["shellGuardEntries"].items():
        items.append({"id": f"shell-guard:{name}", "count": count, "routing": "hook-or-check"})
    for text, count in report["repeatedShortMessages"].items():
        items.append({"id": f"message:{text}", "count": count, "routing": "eval-case"})
    return items


def compare(items: list[dict], previous: dict | None, threshold: int) -> list[dict]:
    """Add each cluster's previous count and delta, and flag the new or growing ones that reach `threshold`."""
    before = {
        item["id"]: item["count"]
        for item in (previous or {}).get("clusters", [])
        if isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("count"), int)
    }
    for item in items:
        earlier = before.get(item["id"])
        item["previous"] = earlier
        item["delta"] = None if earlier is None else item["count"] - earlier
        growing = earlier is None or item["count"] > earlier
        item["flag"] = item.get("routing") not in UNFLAGGED and item["count"] >= threshold and growing
    return sorted(items, key=lambda item: (-item["flag"], -item["count"], item["id"]))


def build(root: Path, days: int, previous: dict | None, threshold: int, now: datetime) -> dict:
    since = now - timedelta(days=days)
    report = mine(root, since)
    items = compare(clusters(report), previous, threshold)
    headline = report["humanMessagesPerPullRequest"]
    earlier = (previous or {}).get("humanMessagesPerPullRequest")
    return {
        "schemaVersion": 1,
        "window": {"since": since.isoformat(timespec="seconds"), "until": now.isoformat(timespec="seconds"), "days": days},
        "threshold": threshold,
        **report,
        "headlineDelta": None if headline is None or earlier is None else round(headline - earlier, 1),
        "clusters": items,
        "flagged": [item["id"] for item in items if item["flag"]],
    }


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--projects-root", default=str(Path.home() / ".claude" / "projects"))
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--previous", help="an earlier report to compare with")
    parser.add_argument("--threshold", type=int, default=10)
    parser.add_argument("--output", help="write the report there instead of standard output")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, now: datetime | None = None) -> int:
    try:
        options = parse_args(argv)
    except SystemExit as error:
        return 2 if error.code else 0
    root = Path(options.projects_root)
    if not root.is_dir() or options.days < 1:
        print(f"correction_miner: no transcript root at {root} or a window under one day", file=sys.stderr)
        return 2
    previous = None
    if options.previous:
        try:
            previous = json.loads(Path(options.previous).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            print(f"correction_miner: cannot read --previous: {error}", file=sys.stderr)
            return 2
        if not isinstance(previous, dict) or not isinstance(previous.get("clusters", []), list):
            print("correction_miner: --previous is not a correction miner report", file=sys.stderr)
            return 2
    report = build(root, options.days, previous, options.threshold, now or datetime.now(timezone.utc).astimezone())
    text = json.dumps(report, indent=2, ensure_ascii=not options.output) + "\n"
    if options.output:
        Path(options.output).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
