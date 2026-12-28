#!/usr/bin/env python3
"""Read local Claude Code transcripts: the reader that the correction and run metrics share.

Claude Code writes one JSONL transcript per session under `~/.claude/projects/<project>/`,
named by the session ID (the `CLAUDE_CODE_SESSION_ID` of that session), with the
transcripts of its subagents under `<project>/<session-id>/subagents/`.

`correction_miner.py` counts what the
user had to repeat and the recurring tool errors, and `run_metrics` measures one
development run for the `metrics` block of its run record (`dev_run.py metrics`). Both
read events, typed prompts, skill invocations, tool errors and token usage here,
so that they count the same things the same way.

`run_metrics` keeps counts only, never message or tool-output text.
"""

from __future__ import annotations

import json
import re
import shlex
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Iterator

TOKEN_FIELDS = {
    "input": "input_tokens",
    "output": "output_tokens",
    "cacheWrite": "cache_creation_input_tokens",
    "cacheRead": "cache_read_input_tokens",
}
SYNTHETIC_MODEL = "<synthetic>"
# An estimate of relative cost, close to list prices with a one-hour cache: not billing.
TOKEN_WEIGHTS = {"input": 1, "output": 5, "cacheWrite": 2, "cacheRead": 0.1}
SKILL_PREFIX = "agent-context:"
NO_SKILL = "(no skill)"

# Tool-error classes, first match wins. A shell-guard refusal names its common-problems entry.
ERROR_CLASSES = (
    ("shell-guard refusal", r"shell-guard refused|Agent Context common-problems/"),
    ("file too large to read", r"exceeds maximum allowed tokens|File content .* exceeds"),
    ("edit before read", r"has not been read yet|must Read|modified since (?:it was )?read"),
    ("edit anchor not found or not unique", r"String to replace not found|not unique|Found \d+ matches"),
    # A test run's own failure report: an expected outcome of development, not a preventable mistake.
    ("test failure", r"\bRan \d+ tests? in\b[\s\S]*\b(?-i:FAILED)\b|^=+ .*\b\d+ failed\b|^(?-i:FAILED) \S+::"),
    ("command usage error", r"^usage: \S+|\berror: (?:the following arguments are required|unrecognized arguments|argument \S+: )"),
    ("worktree isolation refusal", r"running in an isolated git worktree|is in the base repo checkout"),
    # The user declining a tool call in a permission prompt, which no hook or check can prevent.
    ("user declined tool use", r"doesn't want to (?:proceed|take this action)|tool use was rejected"),
    # Match refusal diagnostics, not arbitrary permission-related words in command output.
    (
        "permission or hook refusal",
        r"^permission to use [^\r\n]+? (?:(?:has been |was |is )?(?:denied|rejected)|requires approval)\b"
        r"|^tool use (?:has been |was |is )?denied by (?:a |the )?(?:permission (?:rule|policy)|(?:PreToolUse |PostToolUse )?hook)\b"
        r"|^(?:(?:PermissionError|OSError):[ \t]*)?(?:\[Errno 13\][ \t]+permission denied|\[Errno 1\][ \t]+operation not permitted)(?=[ \t]*(?:\r?$|[.:(]))"
        # Recognize native command prefixes, not arbitrary colon-delimited metadata.
        r"|^(?:(?:(?:[^\s:]*/)?(?:(?:ba|da|z|k)?sh|ash|fish|cat|ls|cd|cp|mv|rm|mkdir|rmdir|touch|"
        r"chmod|chown|chgrp|find|grep|sed|rg|awk|head|tail|tee|ln|stat|readlink|install|tar|rsync|scp|ssh|git|"
        r"python(?:[0-9.]+)?|node):[ \t]+[^\r\n]+:|(?:ba|da|z|k)?sh:|PermissionError:|[^\s:@]+@[^\s:]+:"
        r"|(?:fatal|error):(?:[ \t]+(?:cannot|could not|unable to) [^\r\n]+:)?)[ \t]*)?permission denied(?=[ \t]*(?:\r?$|[.:(]))"
        r"|^(?:npm (?:ERR!|error)[ \t]+)?(?:Error:[ \t]*)?(?:EACCES:[ \t]*permission denied|EPERM:[ \t]*operation not permitted)(?=[ \t]*(?:\r?$|[.,:(]))"
        r"|^error:[ \t]+open\(\"[^\r\n]+?\"\):[ \t]+permission denied(?=[ \t]*(?:\r?$|[.:(]))"
        r"|^error:[ \t]+insufficient permission for adding an object to repository database[ \t]+\S[^\r\n]*"
        r"|^(?:(?:[A-Za-z]:)?[^:\r\n]*[/\\])?python(?:[0-9.]+)?(?:\.exe)?:[ \t]+can't open file [^\r\n]+?:[ \t]+\[Errno 13\][ \t]+permission denied(?=[ \t]*(?:\r?$|[.:(]))"
        r"|^access is denied\.?[ \t]*\r?$"
        r"|^(?:(?:PermissionError|OSError):[ \t]*)?\[WinError 5\][ \t]+access is denied(?=[ \t]*(?:\r?$|[.:]))"
        r"|^(?:[A-Za-z]+-[\w-]+[ \t]*:[ \t]*)?access to the path (?:'[^\r\n]+?'|\"[^\r\n]+?\") is denied\.?[ \t]*\r?$"
        r"|^(?:PreToolUse|PostToolUse)(?::[^\s:]+)? hook (?:blocked|denied|rejected)\b",
    ),
    ("blocked sleep or poll", r"\bsleep\b"),
    ("review or push gate refusal", r"pre-push|review_approval|approval"),
    ("environment unavailable", r"docker|SQL Server|ENOSPC|no space left|out of memory"),
    ("command failed", r"Exit code|exit status"),
)
# A run of Yeet's launcher, which runs the `git push` itself; its options may start on a continued line.
GUARDED_PUSH = r"\bguarded_push\.py[\"']?(?:\s|[\\`]\r?\n)+--"
# A failed command that the pre-push gate, the review approval or the repository checks refused.
GATE_COMMAND = re.compile(GUARDED_PUSH + r"|\bgit\s+push\b|review_approval\.py|run_checks\.py")
GATE_TEXT = re.compile(r"pre-push|review_approval|run_checks", re.I)
# `git [-C <path>] [-c <name>=<value>]... commit|push`, a quoted path included; not `commit-tree`.
GIT_OPTIONS = r"\bgit\b(?:\s+(?:-C\s+(?:\"[^\"]*\"|'[^']*'|\S+)|-c\s+\S+))*\s+"
COMMIT_COMMAND = re.compile(GIT_OPTIONS + r"commit(?![-\w])")
PUSH_COMMAND = re.compile(GIT_OPTIONS + r"push(?![-\w])|" + GUARDED_PUSH)
EVIDENCE_PUBLICATION = re.compile(r"\b(?:dev_run|evidence_store)\.py[\"']?\s+publish\b")
PLAN_NAME = "implementation-plan.md"
VERDICT = re.compile(r"^\s*VERDICT:\s*([A-Z][A-Z_]*)", re.M)
SUBAGENT_TOOLS = {"Agent", "Task"}
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
TASK_NOTIFICATION = re.compile(r"<task-notification>(.*?)</task-notification>", re.S)
TASK_ID = re.compile(r"<task-id>([^<]*)</task-id>")
TASK_RESULT = re.compile(r"<result>(.*?)</result>", re.S)
INTERRUPT = "Request interrupted"
# The owners that apply a correction: one invocation after a review verdict is one defect batch found after review or in QA.
CORRECTION_SKILLS = {"review-follow-up", "bug-fixer", "task-resolver"}


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()


def weighted(tokens: Counter) -> int:
    return round(sum(tokens[name] * weight for name, weight in TOKEN_WEIGHTS.items()))


def events(path: Path) -> Iterator[dict]:
    """The JSON object events of a transcript, skipping lines that are not one."""
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                yield event


def event_time(event: dict) -> datetime | None:
    stamp = event.get("timestamp")
    try:
        return parse_time(stamp) if isinstance(stamp, str) else None
    except ValueError:
        return None


def message_of(event: dict) -> dict:
    message = event.get("message")
    return message if isinstance(message, dict) else {}


def blocks_of(event: dict, kind: str) -> list[dict]:
    """The content blocks of `kind` (`tool_use`, `tool_result`, `text`) of an event's message."""
    content = message_of(event).get("content")
    return [block for block in content if isinstance(block, dict) and block.get("type") == kind] if isinstance(content, list) else []


def skill_name(block: dict) -> str | None:
    """The skill a tool-use block invokes, without the plugin prefix, or None for another tool."""
    arguments = block.get("input")
    name = arguments.get("skill") if block.get("name") == "Skill" and isinstance(arguments, dict) else None
    return name.removeprefix(SKILL_PREFIX) if isinstance(name, str) and name else None


def command_of(block: dict) -> str | None:
    """The shell command a tool-use block runs, or None."""
    arguments = block.get("input")
    command = arguments.get("command") if isinstance(arguments, dict) else None
    return command if isinstance(command, str) else None


def typed_by_user(event: dict) -> bool:
    """Tell whether a user event is a prompt the user typed.

    Claude Code also writes user events for text it injects: meta events, compaction
    summaries, and events whose `origin.kind` is not `human`, such as background-task
    notifications. Older transcripts carry no `origin`, so its absence still counts as typed.
    """
    if event.get("isMeta") or event.get("isCompactSummary"):
        return False
    origin = event.get("origin")
    return not isinstance(origin, dict) or origin.get("kind") == "human"


def first_text(content: object) -> str | None:
    """Return the text a user typed, or None for tool results and other non-prompt content."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                return block.get("text", "")
    return None


def human_input(event: dict) -> tuple[str, str] | None:
    """`("message", text)` for a message the user typed, `("interrupt", text)` for an interrupt, else None.

    Injected text starting with `<`, such as command or system tags, is not a message.
    """
    if event.get("type") != "user" or not typed_by_user(event):
        return None
    text = first_text(message_of(event).get("content"))
    if not text or text.startswith("<"):
        return None
    return ("interrupt" if INTERRUPT in text else "message"), text


def notified_verdicts(event: dict, seen: set[tuple[str, str]]) -> list[str]:
    """The review verdicts that background subagents returned through a task notification in this event.

    A subagent launched in the background answers its tool call at once and delivers its
    result later as an injected `<task-notification>` user event; a completed one whose
    `<result>` has a line starting `VERDICT:` is one verdict. The same notification can be
    written again, so each (task id, result) pair counts once through `seen`.
    """
    if event.get("type") != "user":
        return []
    content = message_of(event).get("content")
    if isinstance(content, str):
        texts = [content]
    elif isinstance(content, list):
        texts = [block.get("text", "") for block in content if isinstance(block, dict) and block.get("type") == "text"]
    else:
        texts = []
    found = []
    for text in texts:
        for notification in TASK_NOTIFICATION.finditer(text or ""):
            body = notification.group(1)
            if "<status>completed</status>" not in body:
                continue
            task, result = TASK_ID.search(body), TASK_RESULT.search(body)
            verdict = VERDICT.search(result.group(1)) if result else None
            key = (task.group(1) if task else "", result.group(1) if result else "")
            if verdict and key not in seen:
                seen.add(key)
                found.append(verdict.group(1))
    return found


def error_text(block: dict, *, separator: str = "\n") -> str:
    """Join tool-result text parts; separate diagnostic blocks keep their own line starts by default."""
    content = block.get("content")
    if isinstance(content, list):
        return separator.join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content or "")


def error_class(text: str, *, joined_text: str | None = None) -> str:
    """Preserve diagnostic lines and allow cross-block phrases for non-permission classes."""
    for name, pattern in ERROR_CLASSES:
        if re.search(pattern, text, re.I | re.M) or (
            name != "permission or hook refusal"
            and joined_text is not None
            and re.search(pattern, joined_text, re.I | re.M)
        ):
            return name
    return "other"


@dataclass
class Usage:
    """One usage event: its own counts, what it adds to the totals, and its response's model and day."""

    counts: Counter
    added: Counter
    model: str
    day: date
    new: bool


def usage_increase(event: dict, moment: datetime, seen: dict) -> Usage | None:
    """What an assistant event's usage adds, or None without real usage.

    A response can be written as several events that share `message.id` and `requestId`.
    They repeat the input and cache usage while `output_tokens` grows, so a response counts
    the per-field maximum over its events: `seen` spans every transcript read and keeps what
    each response already added, and a later event adds only the increase.
    """
    message = message_of(event)
    usage = message.get("usage")
    model = message.get("model", "?")
    if not isinstance(usage, dict) or model == SYNTHETIC_MODEL:
        return None
    counts = Counter({name: usage.get(field) or 0 for name, field in TOKEN_FIELDS.items()})
    key = (message["id"], event.get("requestId")) if message.get("id") is not None else None
    previous = seen.get(key) if key is not None else None
    if previous is None:
        if key is not None:
            seen[key] = {"counts": counts, "model": model, "day": moment.date()}
        return Usage(counts, counts, model, moment.date(), True)
    added = Counter({name: max(0, counts[name] - previous["counts"][name]) for name in TOKEN_FIELDS})
    previous["counts"] = previous["counts"] | counts
    return Usage(counts, added, previous["model"], previous["day"], False)


def session_transcripts(root: Path, session_id: str) -> tuple[Path | None, list[Path]]:
    """A session's own transcript under `root`, whatever its project, and its subagents' transcripts.

    A session ID that is not one plain file-name segment, such as one holding `*` or `..`, finds nothing.
    """
    if not SESSION_ID.fullmatch(session_id) or ".." in session_id:
        return None, []
    own = next((path for path in sorted(root.glob(f"*/{session_id}.jsonl")) if path.is_file()), None)
    if own is None:
        return None, []
    return own, sorted((own.parent / session_id / "subagents").glob("*.jsonl"))


def _minutes(earlier: datetime, later: datetime) -> float:
    return round((later - earlier).total_seconds() / 60, 1)


def compound_gate_command(command: str) -> bool:
    """Recognize potentially compound shell syntax without attempting to parse shell quoting."""
    return bool(re.search(r"[;&|\r\n`()<>]", command))


def gate_invocation(command: str) -> tuple[str, list[str]] | None:
    """Parse only simple direct Git/Python invocations for coverage, not legacy counts.

    Consume known Git global option operands before identifying the subcommand.
    Unknown options, shell wrappers, compound syntax and malformed quoting are
    deliberately not interpreted as definite invocations.
    """
    if compound_gate_command(command):
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if not words:
        return None
    executable = words[0].rsplit("/", 1)[-1]
    if executable in ("git", "git.exe"):
        valued = {"-C", "-c", "--git-dir", "--work-tree", "--namespace",
                  "--config-env", "--super-prefix", "--attr-source"}
        flags = {"--no-pager", "-P", "--paginate", "-p", "--bare",
                 "--literal-pathspecs", "--glob-pathspecs", "--noglob-pathspecs",
                 "--icase-pathspecs", "--no-optional-locks", "--no-replace-objects"}
        index = 1
        while index < len(words):
            word = words[index]
            if word in valued:
                index += 2
            elif word in flags or ("=" in word and word.split("=", 1)[0] in valued):
                index += 1
            elif word == "push":
                return "push", words[index + 1:]
            else:
                return None
        return None
    if re.fullmatch(r"python(?:[0-9.]+)?(?:\.exe)?", executable):
        words = words[1:]
    if not words:
        return None
    script = words[0].rsplit("/", 1)[-1]
    if script == "guarded_push.py":
        return "push", words[1:]
    if script == "review_approval.py" and words[1:2] == ["check-push"]:
        return "review", words[2:]
    if script == "run_checks.py":
        return "checks", words[1:]
    return None


def may_execute_gate(command: str) -> bool:
    """Keep ambiguous potential attempts unknown; exclude only proven standalone options."""
    invocation = gate_invocation(command)
    if invocation is None:
        return bool(re.search(
            r"\bgit(?:\.exe)?\b[\s\S]*?\bpush(?![-\w])"
            r"|review_approval\.py\s+check-push\b|\brun_checks\.py\b|" + GUARDED_PUSH, command
        ))
    kind, args = invocation
    # shlex does not expand shell arguments. Only literal command text can prove
    # a non-executing option; expansion or other ambiguous syntax may change it.
    if not re.fullmatch(r"[A-Za-z0-9_./:=+ \t'\"-]+", command):
        return True
    # Only an initial option is unambiguously not an operand of a preceding option.
    if args and args[0] in ("--help", "-h"):
        return False
    # Prove only the simple push grammar: one non-executing flag and operands.
    # Git accepts abbreviated options; any additional option may change the
    # effective flags. Keep these attempts unknown rather than guessing.
    if kind == "push" and args and args[0] in ("--dry-run", "--no-verify"):
        return any(arg.startswith("-") for arg in args[1:])
    return True


def gate_result(command: str, text: str, failed: bool) -> bool | None:
    """Return a confirmed refusal (True) or pass (False), not a command-name guess."""
    # A tool result for a compound command cannot prove every potential gate outcome.
    # Prefer unknown coverage, even when a quoted shell metacharacter was harmless.
    if compound_gate_command(command):
        return None
    if failed and re.search(
        r"^Agent Context push gate: \d+ commit\(s\) change files outside logs/\*\* "
        r"|^hook pre-push refused the push\b", text, re.M | re.I
    ):
        return True
    invocation = gate_invocation(command)
    if not may_execute_gate(command):
        return None
    if not failed and invocation is not None and invocation[0] in ("push", "review"):
        if re.search(r"^Agent Context push gate: [0-9a-f]{12} tier (?:light|full): .+$", text, re.M):
            return False
    if invocation is not None and invocation[0] == "checks":
        try:
            report = json.loads(text)
        except ValueError:
            return None
        if isinstance(report, dict) and isinstance(report.get("valid"), bool):
            checks = report.get("checks")
            if isinstance(checks, list) and any(
                isinstance(check, dict) and check.get("status") in ("passed", "warning", "failed")
                for check in checks
            ) and failed == (not report["valid"]):
                return failed
    return None


def run_metrics(root: Path, session_id: str, since: datetime, until: datetime) -> dict | None:
    """Measure one run: the events of a session and its subagents from `since` to `until`.

    - `tokens`: de-duplicated total, weighted estimate, and the tokens after each skill
      invocation (`bySkill`, the run's stages) until the next one in that transcript;
      tokens before any invocation count under `(no skill)`.
    - `humanMessages`, `interrupts`: what the user typed in the session itself.
    - `reviews`: the verdicts subagents returned (a result whose line starts `VERDICT:`,
      either the subagent tool result or, for a background subagent, the result of its
      completed task notification in the session's own transcript), and the `revise` ones,
      whose verdict is not `APPROVE`.
    - `gateRefusals`: failed `git push` (Yeet's `guarded_push.py` included, here and below), `review_approval.py` or `run_checks.py` commands,
      and failed results that name the pre-push gate.
    - `minutesFirstCommitToPush`: from the first successful `git commit` to the last
      successful `git push` after it, else None.
    - `minutesToPlan`: from `since` to the first successful publication of an
      implementation plan (lifecycle stages 1 to 6), else None.
    - `minutesLastPushToClose`: from the last successful `git push` to `until`
      (finalization, stage 8), else None.
    - `defectsAfterReview`: invocations of a correction owner (`review-follow-up`,
      `bug-fixer`, `task-resolver`) in the session or its subagents after the first
      review verdict, each one batch of defects that a review or a test run found after
      the first review.

    Returns None when the session has no transcript under `root`.
    """
    own, subagents = session_transcripts(root, session_id)
    if own is None:
        return None
    seen: dict = {}
    tokens: Counter = Counter()
    by_skill: dict[str, Counter] = {}
    counts = Counter()
    verdicts: list[str] = []
    verdict_moments: list[datetime] = []
    skill_uses: list[tuple[datetime, str]] = []
    commits: list[datetime] = []
    pushes: list[datetime] = []
    plans: list[datetime] = []
    notified: set[tuple[str, str]] = set()
    observed: set[str] = set()
    token_observations = 0
    incomplete_tokens = False
    gate_observations = 0
    incomplete_gates = False
    for path in [own, *subagents]:
        current_skill = NO_SKILL
        uses: dict[str, dict] = {}
        gate_attempts: set[str] = set()
        gate_results: set[str] = set()
        for event in events(path):
            moment = event_time(event)
            if moment is None:
                continue
            inside = since <= moment <= until
            if inside and path == own and event.get("type") in {"user", "assistant"}:
                observed.update(("humanMessages", "interrupts"))
            if event.get("type") == "assistant":
                for block in blocks_of(event, "tool_use"):
                    invoked = skill_name(block)
                    current_skill = invoked or current_skill
                    if inside and invoked:
                        skill_uses.append((moment, invoked))
                    if inside:
                        tool_id = block.get("id")
                        if isinstance(tool_id, str):
                            uses[tool_id] = block
                        if may_execute_gate(command_of(block) or ""):
                            if isinstance(tool_id, str) and tool_id:
                                gate_attempts.add(tool_id)
                            else:
                                incomplete_gates = True
                if inside and message_of(event).get("model") != SYNTHETIC_MODEL:
                    raw_usage = message_of(event).get("usage")
                    if isinstance(raw_usage, dict) and all(
                        type(raw_usage.get(field)) is int and raw_usage[field] >= 0
                        for field in TOKEN_FIELDS.values()
                    ):
                        token_observations += 1
                    else:
                        incomplete_tokens = True
                usage = usage_increase(event, moment, seen) if inside else None
                if usage is not None:
                    tokens.update(usage.added)
                    by_skill.setdefault(current_skill, Counter()).update(usage.added)
                continue
            if not inside or event.get("type") != "user":
                continue
            if path == own:
                kind = human_input(event)
                if kind is not None:
                    counts["interrupts" if kind[0] == "interrupt" else "humanMessages"] += 1
                for verdict in notified_verdicts(event, notified):
                    observed.add("reviewVerdicts")
                    verdicts.append(verdict)
                    verdict_moments.append(moment)
            for block in blocks_of(event, "tool_result"):
                tool_id = block.get("tool_use_id")
                use = uses.get(tool_id, {})
                if isinstance(tool_id, str):
                    gate_results.add(tool_id)
                command = command_of(use) or ""
                text = error_text(block)
                failed = bool(block.get("is_error"))
                legacy_refusal = failed and bool(GATE_COMMAND.search(command) or GATE_TEXT.search(text))
                outcome = gate_result(command, text, failed)
                if outcome is not None and outcome == legacy_refusal:
                    gate_observations += 1
                elif legacy_refusal or outcome is not None:
                    # The historical count includes ambiguous failures. It cannot serve
                    # as a covered aggregate when a refusal is unconfirmed or omitted.
                    incomplete_gates = True
                elif may_execute_gate(command):
                    incomplete_gates = True
                if failed:
                    if legacy_refusal:
                        counts["gateRefusals"] += 1
                    continue
                if use.get("name") in SUBAGENT_TOOLS:
                    found = VERDICT.search(text)
                    if found:
                        observed.add("reviewVerdicts")
                        verdicts.append(found.group(1))
                        verdict_moments.append(moment)
                if COMMIT_COMMAND.search(command):
                    commits.append(moment)
                if PUSH_COMMAND.search(command):
                    pushes.append(moment)
                if EVIDENCE_PUBLICATION.search(command) and (PLAN_NAME in command or PLAN_NAME in text):
                    plans.append(moment)
        if gate_attempts - gate_results:
            incomplete_gates = True
    if token_observations and not incomplete_tokens:
        observed.add("tokens")
    if gate_observations and not incomplete_gates:
        observed.add("gateRefusals")
    first_commit = min(commits) if commits else None
    later_pushes = [moment for moment in pushes if first_commit is not None and moment >= first_commit]
    first_verdict = min(verdict_moments) if verdict_moments else None
    if first_verdict is not None and any(moment > first_verdict for moment, _ in skill_uses):
        observed.add("defectsAfterReview")
    if later_pushes:
        observed.add("minutesFirstCommitToPush")
    if plans:
        observed.add("minutesToPlan")
    if pushes:
        observed.add("minutesLastPushToClose")
    return {
        "source": {
            "kind": "claude-transcript",
            "counterCoverage": dict.fromkeys(sorted(observed), True),
            "transcriptSession": session_id,
            "subagentTranscripts": len(subagents),
            "since": since.isoformat(timespec="seconds"),
            "until": until.isoformat(timespec="seconds"),
        },
        "tokens": {
            "total": sum(tokens.values()),
            "weighted": weighted(tokens),
            "bySkill": {name: sum(added.values()) for name, added in sorted(by_skill.items(), key=lambda item: -sum(item[1].values()))},
        },
        "humanMessages": counts["humanMessages"],
        "interrupts": counts["interrupts"],
        "reviews": {"verdicts": len(verdicts), "revise": sum(1 for verdict in verdicts if verdict != "APPROVE")},
        "gateRefusals": counts["gateRefusals"],
        "minutesFirstCommitToPush": _minutes(first_commit, max(later_pushes)) if later_pushes else None,
        "minutesToPlan": _minutes(since, min(plans)) if plans else None,
        "minutesLastPushToClose": _minutes(max(pushes), until) if pushes else None,
        "defectsAfterReview": sum(
            1 for moment, name in skill_uses if name in CORRECTION_SKILLS and first_verdict is not None and moment > first_verdict
        ),
    }
