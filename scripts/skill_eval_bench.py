#!/usr/bin/env python3
"""Run the skill evaluation bench: blind trigger evaluations and replayed tasks, scored and compared.

`run` evaluates the sets of `.agents/skill-evals/` end to end with the Claude Code CLI:

- Trigger: for each selected set, `skill_eval.prepare_trigger` writes the blind prompt from the skill's
  current `SKILL.md`, a fresh `claude -p` context with no tools answers it in an empty directory, and
  `skill_eval.score` scores the answers. `--seed` (default 0) keeps the prompt identical between runs.
- Tasks: each `.agents/skill-evals/<skill>/replay/<task-id>/task.json` is replayed in a disposable Git
  repository built from its `repo/` folder (plus its `change/` overlay, committed on `branch` when set).
  Every skill of `.agents/skills/` is copied into the repository's `.claude/skills/`, so the candidate
  version runs, and `claude -p` runs the task with `--setting-sources project` (no user `CLAUDE.md` or
  user skills) and a tool allow-list, never with permission bypass. The task's `check.py` then decides
  pass or fail from the repository and the agent's final answer.

The report (schema in `.agents/skill-evals/README.md`) holds a score per skill and, against the newest
earlier baseline report (`--previous` or the newest `*.json` of `--previous-dir`), the score delta, the
query and task IDs that regressed and those that were fixed. `--changed-from <base>` keeps the sets of
the skills changed since `<base>` plus every set whose catalog includes one, and the tasks of those
skills. `--summary` writes the Markdown table that the workflow adds to its job summary; `summary
<report>` prints it again.

The bench is advisory: a failing model call or check becomes an error entry and the command still exits
0 once the report is written. Exit 2 when an input cannot be read or the report cannot be written.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import skill_eval
from skill_eval import CannotRun
from script_helpers import run_bounded, run_captured

EVALS = Path(".agents/skill-evals")
SKILLS = Path(".agents/skills")
SCHEMA_VERSION = 1
# The only place that names the bench model: `--model`, else a non-empty SKILL_EVAL_MODEL (the
# workflow's dispatch input), else this.
DEFAULT_MODEL = "claude-sonnet-5-5"
TRIGGER_TIMEOUT = 600
TASK_TIMEOUT = 1500
CHECK_TIMEOUT = 600
# The replayed agent may read and edit its fixture and run Git and Python there; anything else is denied.
REPLAY_TOOLS = "Skill,Read,Write,Edit,Glob,Grep,TodoWrite,Bash(git:*),Bash(python:*),Bash(python3:*)"
FIXTURE_IDENTITY = ["-c", "user.name=Skill Eval", "-c", "user.email=skill-eval@example.invalid", "-c", "commit.gpgsign=false"]
REPLAY_PREAMBLE = """You are running a replayed evaluation task of the `{skill}` skill in a disposable fixture repository: the current directory. It has no remote, no Agent Context checkout, no evidence repository, no Jira and no network access, and nobody will answer questions.

Invoke the `{skill}` skill with the Skill tool first and follow it, but skip every step that needs one of those missing resources: do not resolve instruction scopes, write plans or run records, publish, push, open pull requests, post comments, or start subagents or sessions. Stay inside this directory. End with a final answer that holds the result the task asks for.

Task:

"""

# A model runner takes the prompt, the working directory and the call options, and returns either
# {"text", "costUsd", "durationMs", "turns"} or {"error", "costUsd"}.
ModelRunner = Callable[..., dict]


class ClaudeCli:
    """Answers prompts with `claude -p`, authenticated by the CLI's login or `CLAUDE_CODE_OAUTH_TOKEN`."""

    def __init__(self, executable: str, model: str):
        self.command = [shutil.which(executable) or executable]
        self.model = model

    def version(self) -> str:
        try:
            completed = run_captured([*self.command, "--version"], capture_output=True, text=True, encoding="utf-8", timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return "claude (version unknown)"
        return completed.stdout.strip() or "claude (version unknown)"

    def __call__(self, prompt: str, cwd: Path, *, tools: str | None, allowed: str | None, budget: float | None, timeout: int) -> dict:
        command = [*self.command, "-p", "--output-format", "json", "--model", self.model,
                   "--setting-sources", "project", "--no-session-persistence"]
        if tools is not None:
            command += ["--tools", tools]
        if allowed:
            command += ["--allowedTools", allowed]
        if budget:
            command += ["--max-budget-usd", str(budget)]
        # Concurrent CLI processes share the user's state file and can briefly read it half-written;
        # a call that ends without any JSON result is retried once.
        for attempt in range(2):
            try:
                completed = run_captured(command, input=prompt, capture_output=True, text=True, encoding="utf-8",
                                           errors="replace", cwd=cwd, timeout=timeout)
            except subprocess.TimeoutExpired:
                return {"error": f"the model call timed out after {timeout} s", "timedOut": True}
            except OSError as exc:
                return {"error": f"cannot start {self.command[0]}: {exc}"}
            answer = parse_cli_output(completed.returncode, completed.stdout, completed.stderr)
            if attempt or "without a JSON result" not in answer.get("error", ""):
                return answer
            time.sleep(5)
        return answer


def parse_cli_output(returncode: int, stdout: str, stderr: str) -> dict:
    """Read the single JSON result of `claude -p --output-format json`; any other output is an error."""
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        detail = (stderr or stdout).strip()[-400:]
        return {"error": f"claude exited {returncode} without a JSON result: {detail}"}
    if not isinstance(data, dict):
        return {"error": "claude returned a JSON value that is not an object"}
    cost = data.get("total_cost_usd")
    result = data.get("result")
    if data.get("is_error") or not isinstance(result, str):
        reason = data.get("subtype") or data.get("terminal_reason") or "error"
        message = f"claude ended with {reason}" + (f": {result.strip()[:300]}" if isinstance(result, str) and result.strip() else "")
        return {"error": message, "costUsd": cost, "text": result if isinstance(result, str) else ""}
    return {"text": result, "costUsd": cost, "durationMs": data.get("duration_ms"), "turns": data.get("num_turns")}


def git(cwd: Path, *args: str, strip: bool = True) -> str:
    """Git's output; `strip=False` keeps it verbatim, as NUL-separated `-z` paths need."""
    try:
        completed = run_bounded(["git", *args], cwd=cwd)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CannotRun(f"git {' '.join(args)} failed in {cwd}: {exc}") from exc
    if completed.returncode != 0:
        raise CannotRun(f"git {' '.join(args)} failed in {cwd}: {completed.stderr.strip()}")
    return completed.stdout.strip() if strip else completed.stdout


def eval_sets(root: Path) -> dict[str, Path]:
    return {path.parent.name: path for path in sorted((root / EVALS).glob("*/evals.json"))}


def replay_tasks(root: Path) -> dict[str, list[Path]]:
    tasks: dict[str, list[Path]] = {}
    for path in sorted((root / EVALS).glob("*/replay/*/task.json")):
        tasks.setdefault(path.parents[2].name, []).append(path.parent)
    return tasks


def changed_skills(root: Path, base: str, sources: dict[str, Path]) -> set[str]:
    """Skills whose source or eval set differs between the merge base of `base` and HEAD.

    A source is matched by its manifest path, so a repository-owned skill under
    `.agents/skills/repositories/<owner>__<repository>/` counts like a root one.
    """
    # -z returns each path verbatim; without it Git quotes a non-ASCII path, which then matches no prefix.
    output = git(root, "diff", "-z", "--name-only", "--end-of-options", f"{base}...HEAD", "--", SKILLS.as_posix(), EVALS.as_posix(), strip=False)
    prefixes = {path.relative_to(root).as_posix() + "/": name for name, path in sources.items()}
    changed = set()
    for line in filter(None, output.split("\0")):
        parts = Path(line).parts
        if line.startswith(EVALS.as_posix() + "/") and len(parts) > 2 and parts[2] in sources:
            changed.add(parts[2])
        changed.update(name for prefix, name in prefixes.items() if line.startswith(prefix))
    return changed


def affected_sets(root: Path, sets: dict[str, Path], changed: set[str]) -> set[str]:
    """The changed skills' sets plus every set whose trigger catalog names a changed skill."""
    routing = skill_eval.load_json(root / skill_eval.ROUTING)
    affected = set()
    for skill, path in sets.items():
        if skill in changed:
            affected.add(skill)
            continue
        try:
            owners = skill_eval.catalog_owners(skill, skill_eval.load_json(path), routing, [])
        except (CannotRun, KeyError, TypeError, AttributeError):
            continue
        if changed & set(owners):
            affected.add(skill)
    return affected


def evaluate_trigger(root: Path, skill: str, eval_path: Path, runner: ModelRunner, seed: int, evaluator: str, workdir: Path,
                     source: Path | None = None) -> dict:
    """Prepare, answer and score one blind trigger evaluation; failures become an `error` entry.

    `source` is the skill's manifest directory, which differs from `.agents/skills/<skill>` for a
    repository-owned skill.
    """
    out = workdir / "trigger" / skill
    try:
        prepared = skill_eval.prepare_trigger(eval_path, root, (source or root / SKILLS / skill) / "SKILL.md", out, seed, [])
        if prepared["status"] != "prepared":
            return {"error": "invalid eval set: " + "; ".join(prepared["errors"])}
        context = out / "context"
        context.mkdir()
        prompt = Path(prepared["prompt"]).read_text(encoding="utf-8")
        answer = runner(prompt, context, tools="", allowed=None, budget=None, timeout=TRIGGER_TIMEOUT)
        if "error" in answer:
            return {"error": answer["error"], "costUsd": answer.get("costUsd")}
        answers = out / "answers.json"
        answers.write_text(answer["text"], encoding="utf-8")
        record = skill_eval.score(Path(prepared["answerKey"]), answers, None, None, evaluator, False)
    except Exception as exc:  # noqa: BLE001 - one broken set must not stop the advisory run
        return {"error": f"{type(exc).__name__}: {exc}"}
    candidate = record["candidate"]
    passed = candidate["shouldTrigger"]["passed"] + candidate["shouldNotTrigger"]["passed"]
    total = candidate["shouldTrigger"]["total"] + candidate["shouldNotTrigger"]["total"]
    return {
        "score": round(passed / total, 4) if total else None,
        "passed": passed,
        "total": total,
        "shouldTrigger": candidate["shouldTrigger"],
        "shouldNotTrigger": candidate["shouldNotTrigger"],
        "failing": candidate["failing"],
        "invalidAnswers": candidate["invalidAnswers"],
        "unanswered": candidate["unanswered"],
        "evalSetSha256": record["evalSetSha256"],
        "descriptionSha256": candidate["descriptionSha256"],
        "costUsd": answer.get("costUsd"),
        "error": None,
    }


def load_task(task_dir: Path) -> dict:
    task = skill_eval.load_json(task_dir / "task.json")
    skill = task_dir.parents[1].name
    if not isinstance(task, dict) or task.get("id") != task_dir.name or task.get("skill") != skill:
        raise CannotRun(f"{task_dir / 'task.json'} must name id {task_dir.name!r} and skill {skill!r}")
    if not skill_eval.text(task.get("prompt")) or not (task_dir / "repo").is_dir() or not (task_dir / "check.py").is_file():
        raise CannotRun(f"{task_dir} needs a prompt in task.json, a repo/ folder and a check.py")
    return task


def build_fixture(root: Path, task_dir: Path, workspace: Path, skills: list[str] | None = None) -> str:
    """Create the task's Git repository with the candidate skills installed; return the commit the task starts from.

    Every skill is installed by default, so the replayed skill can hand work to the skills it names;
    `skills` installs only those.
    """
    task = load_task(task_dir)
    shutil.copytree(task_dir / "repo", workspace)
    git(workspace, "init", "-q", "-b", "main")
    git(workspace, "add", "-A")
    git(workspace, *FIXTURE_IDENTITY, "commit", "-q", "-m", task.get("baseMessage", "Initial fixture"))
    if (task_dir / "change").is_dir():
        if task.get("branch"):
            git(workspace, "switch", "-q", "-c", task["branch"])
        shutil.copytree(task_dir / "change", workspace, dirs_exist_ok=True)
        git(workspace, "add", "-A")
        git(workspace, *FIXTURE_IDENTITY, "commit", "-q", "-m", task.get("changeMessage", "Change under evaluation"))
    with (workspace / ".git" / "info" / "exclude").open("a", encoding="utf-8") as handle:
        handle.write("\n.claude/\n__pycache__/\n")
    for skill in skills if skills is not None else sorted(path.name for path in (root / SKILLS).iterdir() if path.is_dir()):
        shutil.copytree(root / SKILLS / skill, workspace / ".claude" / "skills" / skill, ignore=shutil.ignore_patterns("__pycache__"))
    return git(workspace, "rev-parse", "HEAD")


def run_check(task_dir: Path, workspace: Path, output: Path, base: str) -> dict:
    """Run the task's check.py and read its {"passed", "checks"} verdict."""
    command = [sys.executable, "-I", str(task_dir / "check.py"), "--workspace", str(workspace), "--output", str(output), "--base", base]
    try:
        completed = run_captured(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=CHECK_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"passed": False, "checks": [], "error": f"the check timed out after {CHECK_TIMEOUT} s"}
    try:
        verdict = json.loads(completed.stdout)
        checks = verdict["checks"]
        passed = bool(verdict["passed"]) and completed.returncode == 0
    except (json.JSONDecodeError, KeyError, TypeError):
        return {"passed": False, "checks": [], "error": f"the check exited {completed.returncode} without a verdict: {completed.stderr.strip()[-400:]}"}
    return {"passed": passed, "checks": checks, "error": None}


def run_task(root: Path, task_dir: Path, runner: ModelRunner, workdir: Path) -> dict:
    """Replay one task and check it; an agent failure is recorded but the check still decides."""
    started = time.monotonic()
    entry: dict = {"id": task_dir.name, "passed": False, "checks": [], "agentError": None, "error": None, "costUsd": None, "durationSeconds": None}
    try:
        task = load_task(task_dir)
        workspace = workdir / "tasks" / task_dir.name / "repo"
        workspace.parent.mkdir(parents=True, exist_ok=True)
        base = build_fixture(root, task_dir, workspace)
    except (CannotRun, OSError) as exc:
        entry["error"] = str(exc)
        return entry
    prompt = REPLAY_PREAMBLE.format(skill=task["skill"]) + task["prompt"].strip() + "\n"
    answer = runner(prompt, workspace, tools=None, allowed=REPLAY_TOOLS, budget=task.get("budgetUsd"),
                    timeout=int(task.get("timeoutSeconds", TASK_TIMEOUT)))
    output = workspace.parent / "agent-output.md"
    output.write_text(answer.get("text") or "", encoding="utf-8")
    entry["agentError"] = answer.get("error")
    entry["costUsd"] = answer.get("costUsd")
    if entry["agentError"] and not entry["costUsd"] and not answer.get("timedOut"):
        # A call that cost nothing never reached the model (usage limit, login, start-up error): no verdict.
        # A timeout did run, so its check still decides.
        entry["error"] = f"the agent did not run: {entry['agentError']}"
        entry["durationSeconds"] = round(time.monotonic() - started, 1)
        return entry
    entry.update(run_check(task_dir, workspace, output, base))
    entry["durationSeconds"] = round(time.monotonic() - started, 1)
    return entry


def score_of(tasks: list[dict]) -> float | None:
    """Passed tasks over the tasks that reached a verdict; a task in error has none."""
    judged = [task for task in tasks if not task.get("error")]
    return round(sum(task["passed"] for task in judged) / len(judged), 4) if judged else None


def compare(report: dict, previous: dict | None) -> None:
    """Add each skill's delta, regressions and fixes against the previous report, in place.

    A query regressed when it fails now and passed before; IDs are compared only when the eval set's
    bytes are unchanged, since an edited set may reuse an ID for another query.
    """
    earlier = {entry.get("skill"): entry for entry in (previous or {}).get("skills", []) if isinstance(entry, dict)}
    for entry in report["skills"]:
        old = earlier.get(entry["skill"]) or {}
        trigger, old_trigger = entry.get("trigger") or {}, old.get("trigger") or {}
        delta = {"triggerScore": None, "taskScore": None}
        regressions: dict[str, list[str]] = {"trigger": [], "tasks": []}
        fixed: dict[str, list[str]] = {"trigger": [], "tasks": []}
        if trigger.get("score") is not None and old_trigger.get("score") is not None:
            delta["triggerScore"] = round(trigger["score"] - old_trigger["score"], 4)
            if trigger.get("evalSetSha256") == old_trigger.get("evalSetSha256"):
                now, before = set(trigger["failing"]), set(old_trigger.get("failing", []))
                regressions["trigger"] = sorted(now - before)
                fixed["trigger"] = sorted(before - now)
        if entry.get("taskScore") is not None and old.get("taskScore") is not None:
            delta["taskScore"] = round(entry["taskScore"] - old["taskScore"], 4)
        old_tasks = {task.get("id"): task.get("passed") for task in old.get("tasks", []) if isinstance(task, dict) and not task.get("error")}
        for task in entry["tasks"]:
            if old_tasks.get(task["id"]) is True and not task["passed"] and not task.get("error"):
                regressions["tasks"].append(task["id"])
            if old_tasks.get(task["id"]) is False and task["passed"]:
                fixed["tasks"].append(task["id"])
        entry["delta"], entry["regressions"], entry["fixed"] = delta, regressions, fixed


def totals(skills: list[dict]) -> dict:
    triggers = [entry["trigger"] for entry in skills if entry.get("trigger") and entry["trigger"].get("error") is None]
    tasks = [task for entry in skills for task in entry["tasks"]]
    queries = sum(trigger["total"] for trigger in triggers)
    passed = sum(trigger["passed"] for trigger in triggers)
    costs = [item.get("costUsd") for item in [*(entry.get("trigger") or {} for entry in skills), *tasks]]
    return {
        "skills": len(skills),
        "triggerQueries": queries,
        "triggerPassed": passed,
        "triggerScore": round(passed / queries, 4) if queries else None,
        "tasks": len(tasks),
        "tasksPassed": sum(task["passed"] for task in tasks),
        "errors": sum(entry["status"] == "error" for entry in skills),
        "regressions": sum(len(entry["regressions"]["trigger"]) + len(entry["regressions"]["tasks"]) for entry in skills),
        "costUsd": round(sum(cost for cost in costs if isinstance(cost, (int, float))), 4),
    }


def latest_report(directory: Path, exclude: Path | None) -> Path | None:
    """The newest top-level report of `directory`; names are UTC timestamps, so they sort in time order."""
    if not directory.is_dir():
        return None
    candidates = [path for path in sorted(directory.glob("*.json")) if exclude is None or path.resolve() != exclude.resolve()]
    return candidates[-1] if candidates else None


def logical_name(path: Path) -> str:
    parts = path.resolve().parts
    return "/".join(parts[parts.index("logs"):]) if "logs" in parts else path.name


def run(args: argparse.Namespace, runner: ModelRunner | None = None) -> dict:
    root = args.repository_root.resolve()
    sources = skill_eval.manifest_skills(root)
    sets = eval_sets(root)
    tasks = replay_tasks(root)
    scope = "all"
    if args.skill:
        unknown = sorted(set(args.skill) - set(sets) - set(tasks))
        if unknown:
            raise CannotRun("no eval set or replay task for: " + ", ".join(unknown))
        selected_sets, selected_tasks, scope = set(args.skill) & set(sets), set(args.skill) & set(tasks), "selected"
    elif args.changed_from:
        changed = changed_skills(root, args.changed_from, sources)
        selected_sets, selected_tasks, scope = affected_sets(root, sets, changed), changed & set(tasks), "changed"
    else:
        selected_sets, selected_tasks = set(sets), set(tasks)
    if args.no_trigger:
        selected_sets = set()
    if args.no_tasks:
        selected_tasks = set()

    cli = ClaudeCli(args.claude, args.model) if runner is None else None
    runner = runner or cli
    evaluator = f"{cli.version() if cli else 'injected runner'} (claude -p), {args.model}"
    previous_path = args.previous or (latest_report(args.previous_dir, args.output) if args.previous_dir else None)
    previous = None
    if previous_path:
        try:
            previous = skill_eval.load_json(previous_path)
        except CannotRun as exc:
            # An unreadable baseline only loses the deltas; it must not block every later run.
            print(f"warning: ignoring the baseline report: {exc}", file=sys.stderr)
        if not isinstance(previous, dict) or previous.get("kind") != "skill-eval":
            previous = None

    # The long form of the path: Claude Code asks for approval before writing under a Windows 8.3 short name.
    workdir = Path(tempfile.mkdtemp(prefix="skill-eval-")).resolve()
    try:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = {skill: pool.submit(evaluate_trigger, root, skill, sets[skill], runner, args.seed, evaluator, workdir,
                                          sources.get(skill))
                       for skill in sorted(selected_sets)}
            triggers = {skill: future.result() for skill, future in futures.items()}
        replays = {skill: [run_task(root, task_dir, runner, workdir) for task_dir in tasks[skill]] for skill in sorted(selected_tasks)}
    finally:
        if args.keep_workdir:
            shutil.copytree(workdir, args.keep_workdir, dirs_exist_ok=True)
        shutil.rmtree(workdir, ignore_errors=True)

    skills = []
    for skill in sorted(selected_sets | selected_tasks):
        trigger = triggers.get(skill)
        replayed = replays.get(skill, [])
        failed = (trigger is not None and trigger.get("error")) or any(task["error"] for task in replayed)
        skills.append({"skill": skill, "status": "error" if failed else "ok", "trigger": trigger,
                       "tasks": replayed, "taskScore": score_of(replayed)})
    report = {
        "schemaVersion": SCHEMA_VERSION,
        "kind": "skill-eval",
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "event": args.event,
        "repository": "wbl-org/agent-context",
        "commit": git(root, "rev-parse", "HEAD"),
        "pullRequest": args.pull_request,
        "runUrl": args.run_url,
        "model": args.model,
        "evaluator": evaluator,
        "seed": args.seed,
        "scope": scope,
        "previous": None if previous is None else {
            "path": logical_name(previous_path), "generatedAt": previous.get("generatedAt"), "commit": previous.get("commit")},
        "skills": skills,
    }
    compare(report, previous)
    report["totals"] = totals(skills)
    return report


def percent(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.0f}%"


def signed(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:+.0f} pts"


def render_summary(report: dict) -> str:
    """Markdown table of the report for a job summary: one row per skill, errors and regressions first."""
    total = report["totals"]
    previous = report.get("previous") or {}
    lines = [
        "## Skill eval bench",
        "",
        f"Model `{report['model']}`, commit `{report['commit'][:12]}`, scope `{report['scope']}`; "
        f"trigger {total['triggerPassed']}/{total['triggerQueries']} ({percent(total['triggerScore'])}), "
        f"tasks {total['tasksPassed']}/{total['tasks']}, {total['regressions']} regression(s), {total['errors']} error(s), "
        f"cost ${total['costUsd']:.2f}.",
        "",
        f"Compared with {previous.get('path') or 'no earlier baseline report'}.",
        "",
        "| Skill | Trigger | Δ | Tasks | Regressions |",
        "|---|---:|---:|---:|---|",
    ]
    ordered = sorted(report["skills"], key=lambda entry: (entry["status"] != "error", not any(entry["regressions"].values()), entry["skill"]))
    for entry in ordered:
        trigger = entry.get("trigger") or {}
        if trigger.get("error"):
            trigger_cell = "error"
        elif trigger:
            trigger_cell = f"{trigger['passed']}/{trigger['total']} ({percent(trigger['score'])})"
        else:
            trigger_cell = "—"
        tasks = entry["tasks"]
        tasks_cell = f"{sum(task['passed'] for task in tasks)}/{len(tasks)}" if tasks else "—"
        regressed = [f"`{identifier}`" for identifier in entry["regressions"]["trigger"] + entry["regressions"]["tasks"]]
        lines.append(f"| `{entry['skill']}` | {trigger_cell} | {signed(entry['delta']['triggerScore'])} | {tasks_cell} | {', '.join(regressed) or '—'} |")
    errors = [(entry["skill"], (entry.get("trigger") or {}).get("error")) for entry in report["skills"]]
    errors += [(f"{entry['skill']}/{task['id']}", task["error"]) for entry in report["skills"] for task in entry["tasks"]]
    errors = [(name, error) for name, error in errors if error]
    if errors:
        lines += ["", "### Errors", "", *[f"- `{name}`: {error}" for name, error in errors]]
    return "\n".join(lines) + "\n"


def write(path: Path, content: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    except OSError as exc:
        raise CannotRun(f"cannot write {path}: {exc}") from exc


def main(argv: list[str] | None = None, runner: ModelRunner | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # A cp1252 pipe on Windows cannot encode the report's non-ASCII characters: replace them rather than fail.
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository-root", type=Path, default=Path("."), help="the Agent Context checkout (default: .)")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="evaluate the selected skills and write the report")
    run_parser.add_argument("--output", type=Path, required=True, help="the report to write")
    run_parser.add_argument("--summary", type=Path, help="also write the Markdown summary here")
    run_parser.add_argument("--skill", action="append", default=[], help="evaluate only this skill (repeatable)")
    run_parser.add_argument("--changed-from", help="evaluate only the skills affected since this base commit")
    run_parser.add_argument("--no-trigger", action="store_true", help="skip the trigger evaluations")
    run_parser.add_argument("--no-tasks", action="store_true", help="skip the replayed tasks")
    run_parser.add_argument("--model", default=os.environ.get("SKILL_EVAL_MODEL") or DEFAULT_MODEL)
    run_parser.add_argument("--claude", default="claude", help="the Claude Code executable")
    run_parser.add_argument("--seed", type=int, default=0)
    run_parser.add_argument("--workers", type=int, default=4, help="trigger evaluations run at once")
    previous = run_parser.add_mutually_exclusive_group()
    previous.add_argument("--previous", type=Path, help="the baseline report to compare with")
    previous.add_argument("--previous-dir", type=Path, help="compare with the newest report of this folder")
    run_parser.add_argument("--event", default="local", help="what started the run: schedule, pull_request, workflow_dispatch or local")
    run_parser.add_argument("--pull-request", type=int)
    run_parser.add_argument("--run-url")
    run_parser.add_argument("--keep-workdir", type=Path, help="copy the prompts, answers and replay repositories here")
    summary_parser = commands.add_parser("summary", help="print the Markdown summary of a report")
    summary_parser.add_argument("report", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "summary":
            report = skill_eval.load_json(args.report)
            if not isinstance(report, dict) or report.get("kind") != "skill-eval":
                raise CannotRun(f"{args.report} is not a skill-eval report")
            print(render_summary(report), end="")
            return 0
        report = run(args, runner)
        write(args.output, json.dumps(report, indent=2) + "\n")
        summary = render_summary(report)
        if args.summary:
            write(args.summary, summary)
    except CannotRun as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        return 2
    print(summary, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
