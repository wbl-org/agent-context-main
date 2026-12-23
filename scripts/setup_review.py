#!/usr/bin/env python3
"""Review the local Claude Code setup from its transcripts and rank the switches worth making, changing nothing.

Reads the JSONL transcripts under `~/.claude/projects` (subagent transcripts
included) for the last `--days` days (14 by default) and measures:

- the start-up cost: the input, cache-write and cache-read tokens of the first
  response of each session started in the window, and the bytes of the
  instruction files and initial skill listing loaded before that response;
- the skills and MCP servers offered to sessions but never invoked or called;
- refusals by rule: shell-guard entries, the refusal classes of
  `claude_transcripts.ERROR_CLASSES` and hook blocks, with the refusals that
  the same transcript met again;
- hook time: the duration of each hook run by event and script, and hook errors.

It then ranks proposals, most useful first. Each is a switch for the user to
decide, such as a `skillOverrides` entry, an MCP server toggle, or a rule or
hook to report: the script changes no setting and writes nothing but
`--output`. `--instruction-budget` adds the findings of
`measure_instruction_budget.py` for this checkout.

Only counts, durations, byte sizes and the names of skills, MCP servers, hook
scripts, instruction files and rules are reported: never message text, tool
input or output, or a path. `docs/setup-review.md` says how to read and act on
the review.

Usage:
  python scripts/setup_review.py [--days 14] [--json] [--output review.json]

Exit status: 0 on success, 2 when the transcript root or a settings file cannot be read.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from claude_transcripts import (  # noqa: E402
    SKILL_PREFIX,
    SYNTHETIC_MODEL,
    TOKEN_FIELDS,
    blocks_of,
    error_class,
    error_text,
    first_text,
    message_of,
    skill_name,
)
from correction_miner import SHELL_GUARD_ENTRY, in_window, transcripts  # noqa: E402

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DAYS = 14
# Proposal thresholds. A tool-call hook runs on every tool call, so its budget is far below a session or stop hook's.
STARTUP_TOKEN_BUDGET = 60_000
MIN_SESSIONS = 3
TOOL_HOOK_EVENTS = {"PreToolUse", "PostToolUse", "PermissionRequest"}
TOOL_HOOK_P95_MS = 200
OTHER_HOOK_P95_MS = 2_000
REFUSAL_MIN = 5
REPEAT_MIN = 3
TOP_COMPONENTS = 10
LISTED_NAMES = 12
STARTUP_INPUT_FIELDS = [field for name, field in TOKEN_FIELDS.items() if name != "output"]
REFUSAL_CLASSES = {
    "shell-guard refusal",
    "permission or hook refusal",
    "review or push gate refusal",
    "worktree isolation refusal",
    "blocked sleep or poll",
    "user declined tool use",
}
HOOK_RUNS = {"hook_success", "hook_non_blocking_error", "hook_blocking_error", "hook_cancelled"}
HOOK_SCRIPT = re.compile(r"([\w.-]+\.(?:py|js|mjs|cjs|ts|ps1|sh|cmd|bat|exe))\b", re.I)
MCP_TOOL = re.compile(r"^mcp__(.+?)__")
# Servers the client itself provides (desktop-app panes, generated ids): reported, never proposed for a switch.
CLIENT_SERVER = re.compile(r"^(?:ccd_|Claude_|(?:claude-code-remote|mcp-registry|visualize|terminal)$|[0-9a-f]{8}-[0-9a-f]{4}-)")
CLAUDE_AI_SKILL_PREFIX = "anthropic-skills:"
CONNECTOR_PREFIX = "claude_ai_"
# Only lines holding one of these are parsed: the rest of a transcript cannot change a measure.
MARKERS = ('"usage"', '"tool_use"', '"is_error":true', '"is_error": true', '"attachment"', '"api-request-shape"', "<command-name>")
# A skill the user starts as a slash command is recorded only as this tag in their message.
SLASH_COMMAND = re.compile(r"<command-name>/?([\w:.-]+)</command-name>")


class SettingsError(Exception):
    """A settings file that exists but cannot be read as JSON (exit 2)."""


def plain_skill(name: object) -> str | None:
    return name.removeprefix(SKILL_PREFIX) if isinstance(name, str) and name else None


def file_label(entry: dict) -> str:
    """`<instruction type> <file name>`: the file name only, so no workstation path is reported."""
    name = re.split(r"[\\/]", str(entry.get("path") or "?"))[-1]
    return f"{entry.get('type') or 'file'} {name}"


def hook_label(attachment: dict) -> str:
    """`<event>:<script file name>` of a hook run, or its hook name when its command names no script."""
    found = HOOK_SCRIPT.findall(str(attachment.get("command") or ""))
    # `node.exe hook.js`: the interpreter is not the hook.
    scripts = [name for name in found if not name.lower().endswith(".exe")] or found
    event = attachment.get("hookEvent") or str(attachment.get("hookName") or "?").split(":")[0]
    return f"{event}:{scripts[-1]}" if scripts else str(attachment.get("hookName") or event)


def size(text: object) -> int:
    return len(str(text or "").encode("utf-8"))


def percentile(values: list[int], share: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


class Scan:
    """Every count of the review, accumulated over transcripts read one at a time."""

    def __init__(self, since: datetime, until: datetime) -> None:
        self.since, self.until = since, until
        self.sessions = 0
        self.subagent_transcripts = 0
        self.startup: list[int] = []
        self.components: dict[str, list[int]] = defaultdict(list)
        self.skills_offered: Counter = Counter()
        self.skills_used: Counter = Counter()
        self.slash_used: Counter = Counter()
        self.servers_offered: Counter = Counter()
        self.server_tools: dict[str, set[str]] = defaultdict(set)
        self.servers_used: Counter = Counter()
        self.refusals: Counter = Counter()
        self.repeats: Counter = Counter()
        self.hook_ms: dict[str, list[int]] = defaultdict(list)
        self.hook_errors: Counter = Counter()

    def read(self, path: Path) -> None:
        subagent = "subagents" in path.parts
        if subagent:
            self.subagent_transcripts += 1
        else:
            self.sessions += 1
        # A session's start-up is its first response; a subagent's start is its brief, not the setup.
        before_first = not subagent
        parts: dict[str, int] = {}
        skills: set[str] = set()
        servers: set[str] = set()
        rules: Counter = Counter()
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not any(marker in line for marker in MARKERS):
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                usage = message_of(event).get("usage") if event.get("type") == "assistant" else None
                if not in_window(event, self.since, self.until):
                    # A session whose first response predates the window has no start-up in it.
                    if isinstance(usage, dict):
                        before_first = False
                    continue
                if isinstance(usage, dict) and before_first and message_of(event).get("model") != SYNTHETIC_MODEL:
                    self.startup.append(sum(usage.get(field) or 0 for field in STARTUP_INPUT_FIELDS))
                    for label, count in parts.items():
                        self.components[label].append(count)
                    before_first = False
                self.event(event, before_first, parts, skills, servers, rules)
        self.skills_offered.update(skills)
        self.servers_offered.update(servers)
        for rule, count in rules.items():
            self.refusals[rule] += count
            self.repeats[rule] += count - 1

    def event(self, event: dict, before_first: bool, parts: dict, skills: set, servers: set, rules: Counter) -> None:
        kind = event.get("type")
        if kind == "assistant":
            for block in blocks_of(event, "tool_use"):
                used = skill_name(block)
                if used:
                    self.skills_used[used] += 1
                server = MCP_TOOL.match(str(block.get("name") or ""))
                if server:
                    self.servers_used[server.group(1)] += 1
        elif kind == "user":
            command = SLASH_COMMAND.search(first_text(message_of(event).get("content")) or "")
            if command:
                self.slash_used[plain_skill(command.group(1))] += 1
            for block in blocks_of(event, "tool_result"):
                if block.get("is_error"):
                    for rule in self.refused(block):
                        rules[rule] += 1
        elif kind == "api-request-shape":
            tools = (event.get("shape") or {}).get("tools")
            names = [tool.get("name") for tool in tools if isinstance(tool, dict)] if isinstance(tools, list) else []
            self.offer(names, servers)
        elif kind == "attachment" and isinstance(event.get("attachment"), dict):
            self.attachment(event["attachment"], before_first, parts, skills, servers, rules)

    def attachment(self, attachment: dict, before_first: bool, parts: dict, skills: set, servers: set, rules: Counter) -> None:
        kind = attachment.get("type")
        if kind == "skill_listing":
            skills.update(name for name in map(plain_skill, attachment.get("names") or []) if name)
            if before_first and attachment.get("isInitial"):
                parts["skill listing"] = size(attachment.get("content"))
        elif kind == "invoked_skills":
            for skill in attachment.get("skills") or []:
                name = plain_skill(skill.get("name")) if isinstance(skill, dict) else None
                if name:
                    self.skills_used[name] += 1
        elif kind == "deferred_tools_delta":
            self.offer(attachment.get("addedNames") or [], servers)
        elif kind == "instructions" and before_first:
            for entry in attachment.get("files") or []:
                if isinstance(entry, dict):
                    label = file_label(entry)
                    parts[label] = parts.get(label, 0) + size(entry.get("content"))
        elif kind in HOOK_RUNS and isinstance(attachment.get("durationMs"), int):
            label = hook_label(attachment)
            self.hook_ms[label].append(attachment["durationMs"])
            if kind == "hook_non_blocking_error":
                self.hook_errors[label] += 1
            if kind == "hook_blocking_error":
                rules[f"hook-block:{label}"] += 1
        elif kind == "hook_blocking_error":
            rules[f"hook-block:{hook_label(attachment)}"] += 1

    def offer(self, names: list, servers: set) -> None:
        for name in names:
            server = MCP_TOOL.match(name) if isinstance(name, str) else None
            if server:
                servers.add(server.group(1))
                self.server_tools[server.group(1)].add(name)

    @staticmethod
    def refused(block: dict) -> list[str]:
        """The rule ids of a refused tool call: its shell-guard entries or its refusal class; none for another error."""
        text = error_text(block)
        kind = error_class(text, joined_text=error_text(block, separator=" "))
        if kind == "shell-guard refusal":
            return [f"shell-guard:{entry}" for entry in SHELL_GUARD_ENTRY.findall(text) or ["unnamed"]]
        return [f"error:{kind}"] if kind in REFUSAL_CLASSES else []


def switched_off(paths: list[Path]) -> set[str]:
    """Skills a settings file already restricts with `skillOverrides` (any value but "on"), so they are not proposed again."""
    names: set[str] = set()
    for path in paths:
        if not path.exists():
            continue
        try:
            settings = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise SettingsError(f"cannot read {path}: {error}") from error
        overrides = settings.get("skillOverrides") if isinstance(settings, dict) else None
        if isinstance(overrides, dict):
            names.update(plain_skill(name) or "" for name, value in overrides.items() if value != "on")
    return names - {""}


def measures(scan: Scan, off: set[str]) -> dict:
    components = sorted(
        ({"name": label, "medianBytes": percentile(values, 0.5), "sessions": len(values)} for label, values in scan.components.items()),
        key=lambda item: (-item["medianBytes"], item["name"]),
    )[:TOP_COMPONENTS]
    servers = {
        server: {"tools": len(scan.server_tools[server]), "calls": scan.servers_used[server], "sessions": count}
        for server, count in sorted(scan.servers_offered.items())
    }
    never_called = [server for server, data in servers.items() if not data["calls"]]
    # A slash command counts for a skill only when it was offered: built-in commands such as /compact are not skills.
    used = Counter(scan.skills_used)
    used.update({name: count for name, count in scan.slash_used.items() if name in scan.skills_offered})
    hooks = sorted(
        (
            {
                "hook": label,
                "runs": len(values),
                "p50Ms": percentile(values, 0.5),
                "p95Ms": percentile(values, 0.95),
                "maxMs": max(values),
                "totalSeconds": round(sum(values) / 1000, 1),
                "errors": scan.hook_errors[label],
            }
            for label, values in scan.hook_ms.items()
        ),
        key=lambda item: (-item["totalSeconds"], item["hook"]),
    )
    return {
        "transcripts": {"sessions": scan.sessions, "subagentTranscripts": scan.subagent_transcripts},
        "startup": {
            "sessions": len(scan.startup),
            "medianTokens": percentile(scan.startup, 0.5),
            "p90Tokens": percentile(scan.startup, 0.9),
            "components": components,
        },
        "skills": {
            "offered": len(scan.skills_offered),
            "used": dict(used.most_common()),
            "neverUsed": sorted(name for name in scan.skills_offered if not used[name] and name not in off),
            "switchedOff": sorted(off),
        },
        "mcpServers": {
            "offered": servers,
            "neverCalled": [server for server in never_called if not CLIENT_SERVER.match(server)],
            "clientProvided": [server for server in never_called if CLIENT_SERVER.match(server)],
        },
        "refusals": [
            {"rule": rule, "count": count, "repeatsInTranscript": scan.repeats[rule]}
            for rule, count in sorted(scan.refusals.items(), key=lambda item: (-item[1], item[0]))
        ],
        "hooks": hooks,
    }


def listing(names: list[str]) -> str:
    """The first names of a long list, the rest counted: the JSON report keeps them all."""
    shown = ", ".join(names[:LISTED_NAMES])
    return shown + (f" and {len(names) - LISTED_NAMES} more (see --json)" if len(names) > LISTED_NAMES else "")


def refusal_proposal(rule: str) -> str:
    if rule == "error:user declined tool use":
        return "Review the permission allow-list for the calls you keep declining (the `fewer-permission-prompts` skill lists candidates)."
    if rule.startswith("hook-block:"):
        return "Check that the hook's block message says what to do, and report a needless block through `github-issue-reporter`."
    return "A weekly learning-loop cluster (docs/learning-loop.md): no local workaround; check its ledger effect, and report it through `github-issue-reporter` if no change covers it."


def proposals(report: dict) -> list[dict]:
    """Rank the switches worth making; the weight orders them and means nothing else."""
    found: list[dict] = []

    def add(weight: float, kind: str, subject: str, evidence: str, proposal: str) -> None:
        found.append({"weight": round(weight, 1), "kind": kind, "subject": subject, "evidence": evidence, "proposal": proposal})

    startup = report["startup"]
    if startup["sessions"] >= MIN_SESSIONS and startup["medianTokens"] > STARTUP_TOKEN_BUDGET:
        largest = ", ".join(f"{item['name']} ({item['medianBytes'] // 1024} KB)" for item in startup["components"][:3])
        add(
            startup["medianTokens"] / 1000,
            "startup",
            "session start-up",
            f"median first-response context {startup['medianTokens']} tokens over {startup['sessions']} sessions (p90 {startup['p90Tokens']}); largest start-up parts: {largest or 'not recorded'}",
            "Trim the largest start-up parts: skills and MCP servers never used (below), large instruction files and the memory index.",
        )
    never = report["skills"]["neverUsed"]
    if never:
        claude_ai = [name for name in never if name.startswith(CLAUDE_AI_SKILL_PREFIX)]
        plugin = [name for name in never if ":" in name and name not in claude_ai]
        local = [name for name in never if ":" not in name]
        add(
            20 + len(never),
            "skills",
            f"{len(never)} skills never used",
            f"offered in the window, never invoked: {listing(never)}",
            (f"For this workstation, set `skillOverrides` to \"off\" or \"name-only\" in ~/.claude/settings.json for: {listing(local)}. " if local else "")
            + (f"Manage plugin skills through /plugin: {listing(plugin)}. " if plugin else "")
            + (f"Manage claude.ai skills in the claude.ai capabilities settings, not /plugin: {listing(claude_ai)}. " if claude_ai else "")
            + "A managed Agent Context skill can be rare yet required: check its route in .agents/routing.json first.",
        )
    for server in report["mcpServers"]["neverCalled"]:
        data = report["mcpServers"]["offered"][server]
        how = (
            "Turn the connector off for this project with /mcp, or in the claude.ai connector settings; `disableClaudeAiConnectors` turns every claude.ai connector off."
            if server.startswith(CONNECTOR_PREFIX)
            else "Turn it off for this project with /mcp (written to `disabledMcpServers` in ~/.claude.json), or remove it from its configuration."
        )
        add(25 + data["tools"] / 10, "mcp", f"MCP server {server}", f"{data['tools']} tools offered in {data['sessions']} transcripts, 0 calls", how)
    for item in report["refusals"]:
        if item["count"] >= REFUSAL_MIN:
            add(10 + min(item["count"], 100) / 5, "refusal", item["rule"], f"{item['count']} refusals", refusal_proposal(item["rule"]))
        if item["repeatsInTranscript"] >= REPEAT_MIN:
            add(
                15,
                "refusal-repeat",
                item["rule"],
                f"refused again in the same transcript {item['repeatsInTranscript']} times",
                "Its message may not say clearly what to do instead: report it through `github-issue-reporter`.",
            )
    for item in report["hooks"]:
        if item["errors"]:
            add(30, "hook-error", item["hook"], f"{item['errors']} failed runs of {item['runs']} (the call went through)", "Report the failing hook through `github-issue-reporter`.")
        event = item["hook"].split(":")[0]
        budget = TOOL_HOOK_P95_MS if event in TOOL_HOOK_EVENTS else OTHER_HOOK_P95_MS
        if item["p95Ms"] > budget:
            add(
                (30 if event in TOOL_HOOK_EVENTS else 20) + min(item["totalSeconds"], 600) / 20,
                "hook-time",
                item["hook"],
                f"p95 {item['p95Ms']} ms over the {budget} ms budget ({item['runs']} runs, {item['totalSeconds']} s in all)",
                "Make the hook faster or narrow its matcher; report it through `github-issue-reporter` when it is managed by Agent Context.",
            )
    for finding in (report.get("instructionBudget") or {}).get("findings", []):
        add(15, "instruction-budget", "instruction bundle", finding, "Reduce the bundle through `agent-context-maintainer` (docs/instruction-context-budget.md).")
    return sorted(found, key=lambda item: (-item["weight"], item["kind"], item["subject"]))


def instruction_budget() -> dict:
    from measure_instruction_budget import budget_findings, measure

    report = measure(REPOSITORY_ROOT)
    return {"fitsBudget": report["fitsBudget"], "largest": report["largest"], "findings": budget_findings(report)}


def review(root: Path, days: int, now: datetime, settings: list[Path], with_budget: bool = False) -> dict:
    since = now - timedelta(days=days)
    scan = Scan(since, now)
    for path in transcripts(root, since):
        scan.read(path)
    report = {
        "schemaVersion": 1,
        "window": {"since": since.isoformat(timespec="seconds"), "until": now.isoformat(timespec="seconds"), "days": days},
        **measures(scan, switched_off(settings)),
    }
    if with_budget:
        report["instructionBudget"] = instruction_budget()
    report["proposals"] = proposals(report)
    return report


def render(report: dict) -> str:
    startup = report["startup"]
    skills = report["skills"]
    servers = report["mcpServers"]
    lines = [
        f"Setup review, last {report['window']['days']} days: {report['transcripts']['sessions']} sessions, "
        f"{report['transcripts']['subagentTranscripts']} subagent transcripts.",
        (
            f"Start-up: median {startup['medianTokens']} tokens, p90 {startup['p90Tokens']} ({startup['sessions']} sessions started in the window)."
            if startup["sessions"]
            else "Start-up: no session started in the window."
        ),
        f"Skills: {skills['offered']} offered, {len(skills['used'])} used, {len(skills['neverUsed'])} never used.",
        f"MCP servers: {len(servers['offered'])} offered, {len(servers['neverCalled'])} never called"
        f" (+{len(servers['clientProvided'])} provided by the client).",
        f"Refusals: {sum(item['count'] for item in report['refusals'])} across {len(report['refusals'])} rules; "
        f"hooks: {sum(item['runs'] for item in report['hooks'])} runs, {sum(item['errors'] for item in report['hooks'])} errors.",
        "",
        "Proposed switches, most useful first (none is applied; each needs your decision):" if report["proposals"] else "No switch worth proposing.",
    ]
    for number, item in enumerate(report["proposals"], 1):
        lines.append(f"{number}. [{item['kind']}] {item['subject']}: {item['evidence']}. {item['proposal']}")
    return "\n".join(lines) + "\n"


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--projects-root", default=str(Path.home() / ".claude" / "projects"))
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS)
    parser.add_argument(
        "--settings", action="append", help="settings file whose skillOverrides are honored; repeatable (default ~/.claude/settings.json)"
    )
    parser.add_argument("--instruction-budget", action="store_true", help="add the instruction-bundle budget findings of this checkout")
    parser.add_argument("--json", action="store_true", help="print the full JSON report instead of the ranked list")
    parser.add_argument("--output", help="also write the JSON report to this file")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, now: datetime | None = None) -> int:
    try:
        options = parse_args(argv)
    except SystemExit as error:
        return 2 if error.code else 0
    root = Path(options.projects_root)
    if options.days < 1 or not root.is_dir():
        print(f"setup_review: no transcript root {root}" if options.days >= 1 else "setup_review: --days must be at least 1", file=sys.stderr)
        return 2
    settings = [Path(path) for path in options.settings] if options.settings else [Path.home() / ".claude" / "settings.json"]
    try:
        report = review(root, options.days, now or datetime.now(timezone.utc).astimezone(), settings, options.instruction_budget)
    except SettingsError as error:
        print(f"setup_review: {error}", file=sys.stderr)
        return 2
    if options.output:
        Path(options.output).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    sys.stdout.write(json.dumps(report, indent=2, ensure_ascii=True) + "\n" if options.json else render(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
