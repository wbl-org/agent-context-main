#!/usr/bin/env python3
"""Keep the facts of a Claude session through a compaction.

A compaction replaces the conversation with a model-written summary, which drops exact values:
the branch and worktree, the pull request, each step of the plan, the tests that fail and why, the
files not yet committed, the background tasks still running and what the user decided in their own
words. This script saves those facts just before the compaction and gives them back right after it.

- `save` is the managed `PreCompact` hook. It reads the session transcript and Git, and writes a
  brief to `~/.agents/compaction-briefs/<session id>.md`. It prints nothing.
- `restore` is run by the managed `SessionStart` hook, whose input names the source `compact`. It
  prints one JSON object whose `additionalContext` is the saved brief with the instruction to
  re-check Git and redo the step in progress, or nothing for any other source or without a brief.
  The JSON is ASCII, so a Windows console encoding never mangles an accented quote.

When a governed Agent Context run changed files without a stage 8 handoff since, the brief also names
its plan, or its absence, and the missing handoff, as the Stop hook (`finisher_check.py`) reads them.
A checkout without that script, such as the public projection, leaves this section out.

The facts come from the transcript and Git, never from a model, and each section is left out when
empty. Both commands exit 0 whatever happens, so a compaction is never blocked.

Usage:
  python scripts/compaction_brief.py save [--agents-path <folder>] < <PreCompact hook input JSON>
  python scripts/compaction_brief.py restore [--agents-path <folder>] < <SessionStart hook input JSON>
  python scripts/compaction_brief.py build --transcript <file.jsonl> [--cwd <folder>]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

BRIEFS_FOLDER = "compaction-briefs"
KEEP_DAYS = 14
MAX_BRIEF_CHARS = 9000
MAX_CONTEXT_CHARS = 12000
GIT_TIMEOUT_SECONDS = 10
HUMAN_MESSAGES = 5
HUMAN_CHARS = 300
FAILING_COMMANDS = 8
FAILING_LINES = 4
STATUS_LINES = 30
BACKGROUND_TASKS = 10

PR_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")
# A shell command started in the background, or moved there after its foreground timeout or by the user.
# The notice can follow the partial output of a command that ran first, so it starts a line.
BACKGROUND_ID = re.compile(
    r"^Command (?:running in background with ID:\s*|did not complete within its \S+ timeout and was moved to the background \(ID:\s*"
    r"|was moved to the background \(ID:\s*|was manually backgrounded by user with ID:\s*)([\w-]+)", re.M,
)
SHELL_TOOLS = {"Bash", "PowerShell"}
NOTIFICATION = re.compile(
    r"<task-id>([\w-]+)</task-id>.*?<status>(completed|failed|killed|stopped|cancell?ed|timed_out)</status>", re.DOTALL,
)
TEST_COMMAND = re.compile(r"\b(pytest|unittest|bun test|npm (?:run )?test|vitest|jest|plugin test|run_checks|tsc)\b")
FAILURE_LINE = re.compile(r"^\s*(?:(?:FAILED|FAIL|ERROR)[: ]|\(fail\) )")
REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)
NOISE = re.compile(r"^\s*<(?:task-notification|local-command|command-name|command-message|system-reminder)")
STATUS_MARK = {"completed": "x", "in_progress": ">"}


def events(transcript: Path) -> Iterator[dict[str, Any]]:
    """The JSON lines of a transcript that belong to the main conversation, in order; unreadable lines are skipped."""
    with transcript.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and not event.get("isSidechain"):
                yield event


def blocks(event: dict[str, Any]) -> list[dict[str, Any]]:
    """The content of an event as a list of blocks; a plain string becomes one text block."""
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def result_text(block: dict[str, Any]) -> str:
    content = block.get("content")
    if isinstance(content, list):
        return "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return content if isinstance(content, str) else ""


def human_text(event: dict[str, Any]) -> str:
    """What the person typed in a user event: no tool result, reminder, notification or compaction summary."""
    if event.get("type") != "user" or event.get("isMeta") or event.get("isCompactSummary"):
        return ""
    parts = []
    for block in blocks(event):
        if block.get("type") != "text":
            return ""
        text = str(block.get("text", ""))
        args = COMMAND_ARGS.search(text)
        if args:
            text = args.group(1)
        elif NOISE.match(text):
            continue
        text = REMINDER.sub("", text).strip()
        if text:
            parts.append(text)
    return "\n".join(parts)


def one_line(text: str, limit: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def collect(transcript: Path) -> dict[str, Any]:
    """The transcript's facts: the last plan, the failing test commands, the background tasks left, the pull request and the user's words."""
    plan: list[dict[str, Any]] = []
    commands: dict[str, tuple[str, bool]] = {}
    failing: dict[str, list[str]] = {}
    background: dict[str, str] = {}
    ended: set[str] = set()
    humans: list[str] = []
    pull_request = ""
    cwd = ""
    for event in events(transcript):
        cwd = str(event.get("cwd") or cwd)
        attached = event.get("attachment")
        # A notification delivered mid-turn arrives as a queued attachment; a queued prompt can only quote one.
        if isinstance(attached, dict) and attached.get("type") == "queued_command" \
                and attached.get("commandMode") == "task-notification":
            ended.update(task for task, _status in NOTIFICATION.findall(str(attached.get("prompt", ""))))
        said = human_text(event)
        if said:
            humans.append(said)
        for block in blocks(event):
            kind = block.get("type")
            text = result_text(block) if kind == "tool_result" else str(block.get("text", "")) if kind == "text" else ""
            if kind == "tool_use":
                arguments = block.get("input") if isinstance(block.get("input"), dict) else {}
                if block.get("name") == "TodoWrite" and isinstance(arguments.get("todos"), list):
                    plan = [todo for todo in arguments["todos"] if isinstance(todo, dict)]
                if block.get("name") in SHELL_TOOLS:
                    commands[str(block.get("id"))] = str(arguments.get("command", ""))
                continue
            found = PR_URL.findall(text)
            pull_request = found[-1] if found else pull_request
            for task, _status in NOTIFICATION.findall(text):
                ended.add(task)
            if kind != "tool_result":
                continue
            command = commands.get(str(block.get("tool_use_id")), "")
            structured = event.get("toolUseResult")
            task = structured.get("backgroundTaskId") if isinstance(structured, dict) else None
            started = BACKGROUND_ID.search(text)
            task = task if isinstance(task, str) and task else started.group(1) if started else ""
            if command and task:
                background[task] = command
            if command and TEST_COMMAND.search(command):
                lines = [line.strip() for line in text.splitlines() if FAILURE_LINE.match(line)]
                key = one_line(command, 120)
                failing.pop(key, None)
                if lines:
                    failing[key] = lines[:FAILING_LINES]
                elif block.get("is_error"):
                    tail = [line.strip() for line in text.splitlines() if line.strip()]
                    failing[key] = [f"exited with an error: {tail[-1]}" if tail else "exited with an error"]
    running = {task: command for task, command in background.items() if task not in ended}
    return {"plan": plan, "failing": failing, "background": running, "humans": humans[-HUMAN_MESSAGES:], "pull_request": pull_request, "cwd": cwd}


def git(cwd: str, *arguments: str) -> str:
    """Output of one Git command in a folder, or an empty string when Git or the folder is missing or too slow."""
    try:
        done = subprocess.run(
            ["git", "-C", cwd, *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_SECONDS,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def run_state(transcript: Path) -> list[str]:
    """What the governed run in progress still lacks (`finisher_check.run_state`); empty on any failure."""
    try:
        scripts = str(Path(__file__).resolve().parent)
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import finisher_check

        return finisher_check.run_state(finisher_check.read_transcript(str(transcript)))
    except Exception:  # noqa: BLE001 - the brief is still worth giving without this section
        return []


def render(facts: dict[str, Any], session: str, transcript: Path, trigger: str, cwd: str) -> str:
    """The brief as Markdown, cut to MAX_BRIEF_CHARS."""
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    lines = [
        f"# Compaction brief (saved {stamp} before a {trigger or 'unknown'} compaction)",
        f"Session {session or '?'} | transcript {transcript} | folder {cwd or '?'}",
    ]
    branch = git(cwd, "branch", "--show-current") if cwd else ""
    if cwd and git(cwd, "rev-parse", "--is-inside-work-tree") == "true":
        top = git(cwd, "rev-parse", "--show-toplevel")
        linked = git(cwd, "rev-parse", "--git-dir") != git(cwd, "rev-parse", "--git-common-dir")
        lines.append(f"Branch {branch or '(detached)'} | HEAD {git(cwd, 'log', '--no-show-signature', '-1', '--format=%h %s')} | worktree {top} ({'linked worktree' if linked else 'main checkout'})")
    if facts["pull_request"]:
        lines.append(f"Pull request last mentioned: {facts['pull_request']}")
    if facts.get("run"):
        lines += ["", "## Agent Context run: files changed, not closed yet"]
        lines += [f"- {line}" for line in facts["run"]]
    if facts["plan"]:
        lines += ["", "## Plan (last TodoWrite)"]
        lines += [f"- [{STATUS_MARK.get(str(todo.get('status')), ' ')}] {one_line(str(todo.get('content', '')), 160)}" for todo in facts["plan"]]
    if facts["failing"]:
        lines += ["", "## Tests and checks whose last run failed"]
        for command, details in list(facts["failing"].items())[-FAILING_COMMANDS:]:
            lines.append(f"- `{command}`")
            lines += [f"  {one_line(detail, 200)}" for detail in details]
    status = git(cwd, "status", "--short").splitlines() if cwd else []
    if status:
        lines += ["", "## Uncommitted files"] + status[:STATUS_LINES]
        if len(status) > STATUS_LINES:
            lines.append(f"...and {len(status) - STATUS_LINES} more (git status --short)")
    if facts["background"]:
        lines += ["", "## Background tasks started and not seen ending"]
        lines += [f"- {task}: {one_line(command, 120)}" for task, command in list(facts["background"].items())[-BACKGROUND_TASKS:]]
    if facts["humans"]:
        lines += ["", "## The user's last messages, in their own words (newest last)"]
        lines += [f'- "{one_line(text, HUMAN_CHARS)}"' for text in facts["humans"]]
    brief = "\n".join(lines)
    return brief if len(brief) <= MAX_BRIEF_CHARS else brief[:MAX_BRIEF_CHARS] + "\n…(cut)"


def build(transcript: Path, cwd: str = "", session: str = "", trigger: str = "") -> str:
    facts = collect(transcript)
    facts["run"] = run_state(transcript)
    return render(facts, session, transcript, trigger, cwd or facts["cwd"])


def brief_path(agents: Path, session: str) -> Path | None:
    name = re.sub(r"[^\w-]", "", session)
    return agents / BRIEFS_FOLDER / f"{name}.md" if name else None


def prune(folder: Path) -> None:
    """Delete the briefs older than KEEP_DAYS; a brief that cannot be deleted stays."""
    limit = time.time() - KEEP_DAYS * 86400
    for old in folder.glob("*.md"):
        try:
            if old.stat().st_mtime < limit:
                old.unlink()
        except OSError:
            continue


def save(hook_input: dict[str, Any], agents: Path) -> Path | None:
    """Write the brief of a PreCompact hook input; None when the input names no readable transcript.

    The brief of an earlier compaction is deleted first, so a save that fails or is killed leaves none
    rather than an old one that the next restore would give as the latest. The brief is saved before the run
    state is read, so a slow read that the hook's time limit ends loses only that section.
    """
    target = brief_path(agents, str(hook_input.get("session_id") or ""))
    if target is None:
        return None
    target.unlink(missing_ok=True)
    transcript = Path(str(hook_input.get("transcript_path") or ""))
    if not transcript.is_file():
        return None
    session, trigger = str(hook_input.get("session_id") or ""), str(hook_input.get("trigger") or "")
    facts = collect(transcript)
    cwd = str(hook_input.get("cwd") or "") or facts["cwd"]
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")

    def write() -> None:
        temporary.write_text(render(facts, session, transcript, trigger, cwd) + "\n", encoding="utf-8")
        os.replace(temporary, target)

    write()
    facts["run"] = run_state(transcript)
    if facts["run"]:
        write()
    prune(target.parent)
    return target


def restore_context(hook_input: dict[str, Any], agents: Path) -> str | None:
    """The context to add after a compaction, or None for another source or when no brief was saved."""
    if hook_input.get("source") != "compact":
        return None
    target = brief_path(agents, str(hook_input.get("session_id") or ""))
    if target is None or not target.is_file():
        return None
    brief = target.read_text(encoding="utf-8", errors="replace").strip()
    if len(brief) > MAX_CONTEXT_CHARS:
        brief = f"{brief[:MAX_CONTEXT_CHARS]}\n…(cut; full file: {target})"
    return (
        "A compaction just happened. Before anything else, re-check git status and any lease or lock you hold, and redo the step "
        "that was in progress instead of trusting the summary; take shas, counts and results from files and logs, never from the "
        "summary. Say in one line that a compaction happened and where you resume.\n\n"
        "Brief of this session saved from its transcript just before the compaction (facts, not a summary; trust it over the "
        f"summary where they differ):\n\n{brief}"
    )


def default_agents() -> Path:
    return Path.home() / ".agents"


def read_input() -> dict[str, Any]:
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    text = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")
    parsed = json.loads(text) if text.strip() else {}
    return parsed if isinstance(parsed, dict) else {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("save", "restore"):
        commands.add_parser(name).add_argument("--agents-path", type=Path, default=None)
    show = commands.add_parser("build")
    show.add_argument("--transcript", required=True, type=Path)
    show.add_argument("--cwd", default="")
    arguments = parser.parse_args(argv)
    if arguments.command == "build":
        sys.stdout.buffer.write((build(arguments.transcript, arguments.cwd) + "\n").encode("utf-8"))
        return 0
    try:
        hook_input = read_input()
        agents = arguments.agents_path or default_agents()
        if arguments.command == "save":
            save(hook_input, agents)
        else:
            context = restore_context(hook_input, agents)
            if context:
                sys.stdout.write(json.dumps({"additionalContext": context}))
    except Exception:  # noqa: BLE001 - a hook never fails the session, and a compaction is never blocked
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
