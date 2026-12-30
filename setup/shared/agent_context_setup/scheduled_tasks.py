"""Versioned Claude desktop scheduled tasks: parse, install, check, and confirm.

A repository declares each recurring task it owns under
`.agents/scheduled-tasks/<id>/`: `SKILL.md` holds the native prompt file (YAML
frontmatter `name` and `description`, then the prompt) and `task.json` the
schedule metadata that Claude desktop keeps outside that file (`cron`,
`enabled`, `worktree`, and the target `repository`). Setup renders the prompt
into `<ClaudeHome>/scheduled-tasks/<id>/SKILL.md`, the file the desktop app
reads at each run, and records what it wrote in
`<agents>/agent-context.scheduled-tasks.json`. A directory that holds no
`task.json` is a prompt that only a hosted workflow runs: setup never installs
it.

The desktop app stores the schedule, folder, and enabled state privately and
only changes them through its form or its `scheduled-tasks` MCP tools, so setup
never writes them: each task whose registration differs from the last one
confirmed with `confirm` stays pending, and the Claude session sync asks Claude
to register it with those tools. Definitions hold no machine path: the prompt
names the declaring checkout as `{{checkoutPath}}` and the Agent Context
checkout as `{{agentContextPath}}`, resolved at install time.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator

from .paths import (
    SetupError,
    find_entry,
    is_link,
    is_regular_file,
    json_bytes,
    move_to_backup,
    normalize,
    read_json_file,
    same_name,
    write_bytes_atomic,
)
from .repository import git_result, remote_identity


SOURCE_DIRECTORY = (".agents", "scheduled-tasks")
PROMPT_FILE = "SKILL.md"
DEFINITION_FILE = "task.json"
OWNERSHIP_FILE = "agent-context.scheduled-tasks.json"
RELEASE_DIRECTORY = "agent-context.scheduled-task-releases"
TARGET_DIRECTORY = "scheduled-tasks"
SCHEMA_VERSION = 1
LOCK_TIMEOUT_SECONDS = 30
TASK_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
PLACEHOLDER = re.compile(r"\{\{([^{}]*)\}\}")
PLACEHOLDERS = ("checkoutPath", "agentContextPath")
DEFINITION_KEYS = {"schemaVersion", "repository", "cron", "enabled", "worktree"}
FRONTMATTER_KEYS = ("name", "description")
CONFIRM_OUTCOMES = ("registered", "skipped", "retired")
# The exit code of `git remote get-url` for a remote that is not configured.
NO_SUCH_REMOTE = 2
# Stands for a Git process that the system could not start, which has no exit code.
GIT_NOT_STARTED = 126
# Minute, hour, day of month, month, day of week: Claude desktop evaluates the
# expression in local time and accepts numbers only, with Sunday as 0, never 7.
CRON_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 6))
# A machine path would make the definition unusable on another workstation.
MACHINE_PATH = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]|%USERPROFILE%|/Users/|/home/", re.IGNORECASE)


class ForeignTask(ValueError):
    """A task that targets another repository than its checkout's origin, as in a fork or mirror."""


@dataclass
class TaskSource:
    """One checkout that declares tasks, with the repository its origin names."""

    checkout: str
    repository: str
    required: bool
    available: bool = True


@dataclass
class TaskDefinition:
    """A parsed, valid task ready to render for one checkout."""

    task_id: str
    description: str
    cron: str
    enabled: bool
    worktree: bool
    repository: str
    checkout: str
    source_path: str
    prompt_template: str


@dataclass
class Discovery:
    """The valid tasks of every source, plus the problems found while reading them."""

    tasks: list[TaskDefinition] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    skipped: set[str] = field(default_factory=set)


def ownership_path(agents_path: str) -> str:
    return os.path.join(agents_path, OWNERSHIP_FILE)


def target_root(claude_home: str) -> str:
    return os.path.join(claude_home, TARGET_DIRECTORY)


def repository_name(identity: str) -> str:
    """Return the `<owner>/<repository>` tail of a remote identity, aliases resolved."""
    parts = [part for part in identity.replace("\\", "/").split("/") if part]
    name = "/".join(parts[-2:])
    return name[:-4] if name.lower().endswith(".git") else name


def canonical_repository(name: str) -> str:
    """Return `<owner>/<repository>` as a GitHub origin of that name resolves, aliases included."""
    return repository_name(remote_identity(f"https://github.com/{name}"))


def source_for(checkout: str, required: bool, warnings: list[str], *, keep_on_git_failure: bool = False) -> TaskSource | None:
    """Return the task source of a checkout, named after its `origin`.

    A Git failure other than a missing origin is retried once, since Git can fail
    for a moment, for example when memory runs out. A required checkout (Agent
    Context) without a readable origin stops setup, unless `keep_on_git_failure`
    is set and the origin is not known to be missing. Every other unreadable
    checkout is returned unavailable, with a warning, so its installed tasks are
    kept rather than retired.
    """
    for _ in range(2):
        try:
            code, output = git_result(["-C", checkout, "remote", "get-url", "origin"], checkout, advisory_timeout=True)
        except SetupError as exc:
            code, output = GIT_NOT_STARTED, [str(exc)]
        if code in (0, NO_SUCH_REMOTE):
            break
    origin = output[0].strip() if code == 0 and output else ""
    if not origin:
        detail = " ".join(line.strip() for line in output if line.strip()) or f"git exited with code {code}"
        message = f"Scheduled tasks of '{normalize(checkout)}' were skipped: its Git origin could not be read: {detail}"
        if required and not (keep_on_git_failure and code not in (0, NO_SUCH_REMOTE)):
            raise SetupError(message)
        warnings.append(message)
        return TaskSource(checkout=normalize(checkout), repository="", required=required, available=False)
    return TaskSource(checkout=normalize(checkout), repository=canonical_repository(repository_name(remote_identity(origin))), required=required)


def sources_for(
    agent_context_path: str, checkouts: list[str], warnings: list[str], *, keep_on_git_failure: bool = False
) -> list[TaskSource]:
    """Return the Agent Context source first, then each distinct application checkout."""
    sources = [source_for(agent_context_path, True, warnings, keep_on_git_failure=keep_on_git_failure)]
    seen = {normalize(agent_context_path).casefold()}
    for checkout in checkouts:
        key = normalize(checkout).casefold()
        if key in seen:
            continue
        seen.add(key)
        if find_entry(os.path.join(checkout, *SOURCE_DIRECTORY)) is None:
            continue
        sources.append(source_for(checkout, False, warnings))
    return [source for source in sources if source is not None]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_cron(expression: object) -> str | None:
    """Return why a five-field numeric cron expression is invalid, or None.

    Each field takes `*`, a number, a range `a-b`, a step on either, or a comma
    list of those, within the bounds Claude desktop accepts.
    """
    if not isinstance(expression, str) or not expression.strip():
        return "cron must be a non-empty string"
    fields = expression.split()
    if len(fields) != 5 or " ".join(fields) != expression:
        return "cron must hold exactly five fields separated by single spaces"
    for value, (low, high) in zip(fields, CRON_RANGES):
        for part in value.split(","):
            match = re.fullmatch(r"(\*|(\d+)(?:-(\d+))?)(?:/(\d+))?", part)
            if match is None:
                return f"cron field '{value}' must use numbers, '*', ranges, steps, or lists"
            start = int(match.group(2)) if match.group(2) is not None else low
            end = int(match.group(3)) if match.group(3) is not None else start
            if match.group(1) == "*":
                end = high
            if not (low <= start <= high and low <= end <= high) or start > end:
                return f"cron field '{value}' must stay within {low}-{high}"
            if match.group(4) is not None and int(match.group(4)) < 1:
                return f"cron field '{value}' has a step below 1"
    return None


def _scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        inner = value[1:-1]
        return inner.replace('\\"', '"') if value[0] == '"' else inner.replace("''", "'")
    return value


def parse_prompt(text: str) -> tuple[dict[str, str], str]:
    """Split a prompt file into its frontmatter values and its body.

    Only the native keys `name` and `description` are allowed, each as one
    single-line scalar, so the installed file stays what Claude desktop writes.
    """
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        raise ValueError("must start with a '---' frontmatter line")
    values: dict[str, str] = {}
    for index, line in enumerate(lines[1:], start=1):
        stripped = line.rstrip("\r\n")
        if stripped == "---":
            body = "".join(lines[index + 1 :])
            missing = [key for key in FRONTMATTER_KEYS if not values.get(key)]
            if missing:
                raise ValueError(f"frontmatter lacks {', '.join(missing)}")
            if not body.strip():
                raise ValueError("has an empty prompt")
            return values, body
        key, separator, value = stripped.partition(":")
        if not separator or key not in FRONTMATTER_KEYS or key in values:
            raise ValueError(f"frontmatter line '{stripped}' is not one of: {', '.join(FRONTMATTER_KEYS)}")
        values[key] = _scalar(value)
    raise ValueError("frontmatter is not closed by a '---' line")


def _definition_problem(definition: object) -> str | None:
    if not isinstance(definition, dict):
        return "must be a JSON object"
    unknown = sorted(set(definition) - DEFINITION_KEYS)
    if unknown:
        return f"has unknown key(s): {', '.join(unknown)}"
    version = definition.get("schemaVersion")
    if isinstance(version, bool) or version != SCHEMA_VERSION:
        return f"schemaVersion must be {SCHEMA_VERSION}"
    repository = definition.get("repository")
    if not isinstance(repository, str) or not REPOSITORY.match(repository):
        return "repository must be '<owner>/<repository>'"
    problem = validate_cron(definition.get("cron"))
    if problem:
        return problem
    if not isinstance(definition.get("enabled"), bool):
        return "enabled must be true or false"
    if not isinstance(definition.get("worktree", False), bool):
        return "worktree must be true or false"
    return None


def read_task(directory: str, source: TaskSource) -> TaskDefinition:
    """Read and validate one `.agents/scheduled-tasks/<id>/` directory; raise ValueError with the reason."""
    task_id = os.path.basename(directory)
    if not TASK_ID.match(task_id):
        raise ValueError("directory name must be a lowercase kebab-case task id")
    prompt_path = os.path.join(directory, PROMPT_FILE)
    definition_path = os.path.join(directory, DEFINITION_FILE)
    for path in (prompt_path, definition_path):
        if not is_regular_file(path) or is_link(path):
            raise ValueError(f"{os.path.basename(path)} must be a regular file")
    extra = sorted(set(os.listdir(directory)) - {PROMPT_FILE, DEFINITION_FILE})
    if extra:
        raise ValueError(f"holds unexpected file(s): {', '.join(extra)}")
    try:
        definition = read_json_file(definition_path)
    except SetupError as exc:
        raise ValueError(str(exc)) from None
    problem = _definition_problem(definition)
    if problem:
        raise ValueError(f"{DEFINITION_FILE} {problem}")
    if not same_name(canonical_repository(definition["repository"]), source.repository):
        raise ForeignTask(
            f"{DEFINITION_FILE} repository '{definition['repository']}' is not the declaring checkout's origin "
            f"'{source.repository}', so the task is not installed from this checkout"
        )
    with open(prompt_path, "rb") as handle:
        raw = handle.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{PROMPT_FILE} is not UTF-8") from None
    try:
        frontmatter, _ = parse_prompt(text)
    except ValueError as exc:
        raise ValueError(f"{PROMPT_FILE} {exc}") from None
    if frontmatter["name"] != task_id:
        raise ValueError(f"{PROMPT_FILE} name '{frontmatter['name']}' must equal the directory name")
    unknown = sorted({name for name in PLACEHOLDER.findall(text) if name not in PLACEHOLDERS})
    if unknown:
        raise ValueError(f"{PROMPT_FILE} uses unknown placeholder(s): {', '.join(unknown)}")
    if MACHINE_PATH.search(text):
        raise ValueError(f"{PROMPT_FILE} holds a machine-specific path; use {{{{checkoutPath}}}} or {{{{agentContextPath}}}}")
    return TaskDefinition(
        task_id=task_id,
        description=frontmatter["description"],
        cron=definition["cron"],
        enabled=definition["enabled"],
        worktree=definition.get("worktree", False),
        repository=definition["repository"],
        checkout=source.checkout,
        source_path=normalize(directory),
        prompt_template=text,
    )


def discover(sources: list[TaskSource]) -> Discovery:
    """Read the tasks of every source; a task id declared twice is refused everywhere.

    A problem in a required source (the Agent Context checkout) is an error; one
    in an application checkout is a warning that skips only that task. A task
    whose repository is not its checkout's origin (a fork, a mirror, or a copy)
    is skipped with a warning in every source: its prompt targets the declared
    repository, not this checkout. A duplicate id is an error when the Agent
    Context checkout declares one of the copies, else a warning. A directory
    without `task.json` is not a desktop task and is left out.
    """
    result = Discovery()
    found: dict[str, list[TaskDefinition]] = {}
    for source in sources:
        if not source.available:
            continue
        root = os.path.join(source.checkout, *SOURCE_DIRECTORY)
        if find_entry(root) is None:
            continue
        if is_link(root) or not os.path.isdir(root):
            message = f"Scheduled task directory is not a regular directory: {normalize(root)}"
            (result.errors if source.required else result.warnings).append(message)
            continue
        for name in sorted(os.listdir(root)):
            directory = os.path.join(root, name)
            if not os.path.isdir(directory) or is_link(directory):
                continue
            # No task.json: a prompt that only a hosted workflow runs, never a desktop task.
            if find_entry(os.path.join(directory, DEFINITION_FILE)) is None:
                continue
            try:
                task = read_task(directory, source)
            except ForeignTask as exc:
                result.skipped.add(name)
                result.warnings.append(f"Scheduled task '{name}' in '{normalize(directory)}' was skipped: {exc}")
                continue
            except (OSError, ValueError) as exc:
                result.skipped.add(name)
                message = f"Scheduled task '{name}' in '{normalize(directory)}' is invalid: {exc}"
                (result.errors if source.required else result.warnings).append(message)
                continue
            found.setdefault(task.task_id, []).append(task)
    for task_id in sorted(found):
        tasks = found[task_id]
        if len(tasks) > 1:
            result.skipped.add(task_id)
            places = ", ".join(task.source_path for task in tasks)
            message = f"Scheduled task '{task_id}' is declared more than once: {places}"
            required = {source.checkout for source in sources if source.required}
            (result.errors if any(task.checkout in required for task in tasks) else result.warnings).append(message)
            continue
        result.tasks.append(tasks[0])
    return result


def render(task: TaskDefinition, agent_context_path: str) -> bytes:
    """Return the installed prompt bytes with every placeholder resolved."""
    values = {"checkoutPath": normalize(task.checkout), "agentContextPath": normalize(agent_context_path)}
    return PLACEHOLDER.sub(lambda match: values[match.group(1)], task.prompt_template).encode("utf-8")


def registration(task: TaskDefinition, prompt_path: str) -> dict[str, object]:
    """Return what Claude desktop must hold for the task, in a stable key order."""
    return {
        "taskId": task.task_id,
        "description": task.description,
        "cronExpression": task.cron,
        "enabled": task.enabled,
        "folder": normalize(task.checkout),
        "worktree": task.worktree,
        "repository": task.repository,
        "promptPath": prompt_path,
    }


def registration_digest(record: dict[str, object]) -> str:
    return _sha256(json.dumps(record, sort_keys=True, ensure_ascii=False).encode("utf-8"))


def read_ownership(path: str) -> dict[str, object]:
    """Return the recorded ownership, an empty record when absent; refuse an unknown one."""
    if find_entry(path) is None:
        return {"schemaVersion": SCHEMA_VERSION, "tasks": {}, "retired": {}}
    data = read_json_file(path)
    if not isinstance(data, dict) or data.get("schemaVersion") != SCHEMA_VERSION:
        raise SetupError(f"Unsupported scheduled task ownership file: {path}")
    tasks = data.get("tasks")
    retired = data.get("retired", {})
    if not isinstance(tasks, dict) or not isinstance(retired, dict):
        raise SetupError(f"Unsupported scheduled task ownership file: {path}")
    return {"schemaVersion": SCHEMA_VERSION, "tasks": tasks, "retired": retired}


def _read_bytes(path: str) -> bytes | None:
    found = find_entry(path)
    if found is None or not is_regular_file(found) or is_link(found):
        return None
    with open(found, "rb") as handle:
        return handle.read()


def _file_sha256(path: str) -> str | None:
    data = _read_bytes(path)
    return None if data is None else _sha256(data)


def _prompt_text(body: str) -> str:
    return "\n".join(line.rstrip() for line in body.strip().splitlines())


def _equivalent(installed: bytes, expected: bytes) -> bool:
    """Tell whether an installed prompt says the same as the rendered one.

    Registering a task through the desktop app's tools can rewrite its SKILL.md
    with other quoting or line endings; the same name, description, and prompt
    text is then restored without a backup.
    """
    try:
        current = parse_prompt(installed.decode("utf-8"))
        wanted = parse_prompt(expected.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    return current[0] == wanted[0] and _prompt_text(current[1]) == _prompt_text(wanted[1])


def _assert_target(path: str) -> None:
    found = find_entry(path)
    if found is not None and (is_link(found) or not is_regular_file(found)):
        raise SetupError(f"Refusing to replace a scheduled task prompt that is not a regular file: {path}")
    parent = os.path.dirname(path)
    if find_entry(parent) is not None and (is_link(parent) or not os.path.isdir(parent)):
        raise SetupError(f"Refusing to install into a scheduled task folder that is not a regular directory: {parent}")


def _contained(root: str, target: str, task_id: str) -> bool:
    """Tell whether a recorded task id is well formed and its prompt resolves under `root`."""
    if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        return False
    base = os.path.realpath(root)
    return os.path.commonpath([base, os.path.realpath(target)]) == base


def _unavailable_tasks(sources: list[TaskSource], ownership: dict[str, object]) -> set[str]:
    """Return the recorded tasks of checkouts that could not be read, which stay installed as they are."""
    folders = {source.checkout.casefold() for source in sources if not source.available}
    return {
        task_id
        for task_id, record in ownership["tasks"].items()
        if isinstance(record, dict)
        and isinstance(record.get("registration"), dict)
        and str(record["registration"].get("folder", "")).casefold() in folders
    }


def _keep_unavailable(discovery: Discovery, sources: list[TaskSource], ownership: dict[str, object]) -> set[str]:
    """Return the recorded tasks of unread checkouts, after dropping any other declaration of their ids.

    Discovery cannot see that an unread checkout declares the same id, so another
    checkout's copy would otherwise replace the installed prompt.
    """
    kept = _unavailable_tasks(sources, ownership)
    for task in [task for task in discovery.tasks if task.task_id in kept]:
        discovery.tasks.remove(task)
        discovery.warnings.append(
            f"Scheduled task '{task.task_id}' of '{task.checkout}' was skipped: the checkout it is installed from could not be read."
        )
    return kept


def _pending(ownership: dict[str, object]) -> list[dict[str, object]]:
    """List what Claude must still do in the desktop app.

    A recorded task that the app does not hold (never confirmed, or skipped
    before its definition changed) is `register`; a registered one whose
    registration digest changed (its cron, state, folder, worktree, or
    description) is `update`; a task retired after a confirmed registration is
    `retire` until Claude confirms it paused.
    """
    pending: list[dict[str, object]] = []
    for task_id, record in sorted(ownership["tasks"].items()):
        confirmed = record.get("confirmed") if isinstance(record, dict) else None
        digest = record.get("registrationSha256") if isinstance(record, dict) else None
        if not isinstance(confirmed, dict) or confirmed.get("sha256") != digest:
            registered = isinstance(confirmed, dict) and confirmed.get("outcome") == "registered"
            action = "update" if registered else "register"
            details = record.get("registration") if isinstance(record, dict) else None
            pending.append({"action": action, **(details if isinstance(details, dict) else {"taskId": task_id})})
    for task_id, record in sorted(ownership["retired"].items()):
        entry = {"action": "retire", "taskId": task_id}
        if isinstance(record, dict) and isinstance(record.get("registration"), dict):
            entry.update({key: value for key, value in record["registration"].items() if key != "taskId"})
        pending.append(entry)
    return pending


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def preflight(sources: list[TaskSource], claude_home: str, agents_path: str) -> dict[str, object]:
    """Check, without writing, that install can run: valid definitions, safe targets, readable ownership."""
    discovery = discover(sources)
    errors = list(discovery.errors)
    try:
        _keep_unavailable(discovery, sources, read_ownership(ownership_path(agents_path)))
        for task in discovery.tasks:
            _assert_target(os.path.join(target_root(claude_home), task.task_id, PROMPT_FILE))
    except SetupError as exc:
        errors.append(str(exc))
    return {
        "status": "ready" if not errors else "invalid",
        "taskCount": len(discovery.tasks),
        "errors": errors,
        "warnings": list(discovery.warnings),
    }


def install(
    sources: list[TaskSource],
    agent_context_path: str,
    claude_home: str,
    agents_path: str,
) -> dict[str, object]:
    """Install the prompt of every valid task and reconcile the recorded ones.

    The repository wins: an installed prompt that differs from its definition is
    replaced, after a backup when it is not exactly what setup last wrote (a
    task created by hand under the same id, or a local edit). A task no longer
    declared loses its prompt when setup still owns it unchanged, and stays
    pending as `retire` until Claude pauses it and confirms. A task skipped for
    an invalid definition keeps its installed prompt and its record. Invalid
    definitions in the Agent Context checkout write nothing and return
    `invalid`.
    """
    discovery = discover(sources)
    root = target_root(claude_home)
    store = ownership_path(agents_path)
    ownership = read_ownership(store)
    kept = _keep_unavailable(discovery, sources, ownership)
    previous = json.dumps(ownership, sort_keys=True)
    result: dict[str, object] = {
        "installed": [],
        "updated": [],
        "removed": [],
        "backups": [],
        "warnings": list(discovery.warnings),
        "errors": list(discovery.errors),
    }
    if discovery.errors:
        result["status"] = "invalid"
        result["pending"] = _pending(ownership)
        result["taskCount"] = len(discovery.tasks)
        return result
    plans = []
    for task in discovery.tasks:
        target = os.path.join(root, task.task_id, PROMPT_FILE)
        _assert_target(target)
        plans.append((task, target, render(task, agent_context_path)))
    tasks = ownership["tasks"]
    current_ids = {task.task_id for task in discovery.tasks}
    for task, target, data in plans:
        record = tasks.get(task.task_id) if isinstance(tasks.get(task.task_id), dict) else {}
        installed = _read_bytes(target)
        current = None if installed is None else _sha256(installed)
        expected = _sha256(data)
        if current != expected:
            if current is not None and current != record.get("sha256") and not _equivalent(installed, data):
                backup = move_to_backup(find_entry(target) or target)
                result["backups"].append(backup)
                result["warnings"].append(
                    f"Scheduled task '{task.task_id}' had a prompt that setup did not write; it was backed up to '{backup}'."
                )
            write_bytes_atomic(target, data)
            result["installed" if current is None else "updated"].append(task.task_id)
        details = registration(task, normalize(target))
        digest = registration_digest(details)
        updated = {"sha256": expected, "registration": details, "registrationSha256": digest}
        if isinstance(record.get("confirmed"), dict):
            updated["confirmed"] = record["confirmed"]
        tasks[task.task_id] = updated
        ownership["retired"].pop(task.task_id, None)
    for task_id in sorted(set(tasks) - current_ids - discovery.skipped - kept):
        record = tasks.pop(task_id)
        target = os.path.join(root, task_id, PROMPT_FILE)
        if not _contained(root, target, task_id):
            result["warnings"].append(f"Recorded scheduled task '{task_id}' has an invalid id; its record was dropped and nothing was removed.")
            continue
        current = _file_sha256(target)
        if current is not None and isinstance(record, dict) and current == record.get("sha256"):
            os.remove(find_entry(target) or target)
            folder = os.path.dirname(target)
            if not os.listdir(folder):
                os.rmdir(folder)
            result["removed"].append(task_id)
        elif current is not None:
            result["warnings"].append(
                f"Scheduled task '{task_id}' is no longer declared, but its prompt changed locally and was kept: {normalize(target)}"
            )
        confirmed = record.get("confirmed") if isinstance(record, dict) else None
        if isinstance(confirmed, dict) and confirmed.get("outcome") == "registered":
            ownership["retired"][task_id] = {"registration": record.get("registration", {}), "retiredAtUtc": _now()}
    if json.dumps(ownership, sort_keys=True) != previous:
        write_bytes_atomic(store, json_bytes(ownership))
    result["status"] = "installed"
    result["taskCount"] = len(discovery.tasks)
    result["tasks"] = sorted(current_ids)
    result["pending"] = _pending(ownership)
    return result


def check(sources: list[TaskSource], agent_context_path: str, claude_home: str, agents_path: str) -> dict[str, object]:
    """Report, without writing, whether every declared task is installed as defined.

    `present` means each valid task's installed prompt equals its rendering and
    is recorded with its current registration; `drift` lists what differs. A
    task waiting for registration is reported under `pending`, never as drift,
    since only Claude can register it.
    """
    discovery = discover(sources)
    errors = list(discovery.errors)
    try:
        ownership = read_ownership(ownership_path(agents_path))
    except SetupError as exc:
        errors.append(str(exc))
        ownership = {"schemaVersion": SCHEMA_VERSION, "tasks": {}, "retired": {}}
    kept = _keep_unavailable(discovery, sources, ownership)
    warnings = list(discovery.warnings)
    root = target_root(claude_home)
    for task in discovery.tasks:
        target = os.path.join(root, task.task_id, PROMPT_FILE)
        expected = _sha256(render(task, agent_context_path))
        current = _file_sha256(target)
        if current is None:
            errors.append(f"Scheduled task '{task.task_id}' is not installed: {normalize(target)}")
        elif current != expected:
            errors.append(f"Scheduled task '{task.task_id}' differs from its definition: {normalize(target)}")
        record = ownership["tasks"].get(task.task_id)
        details = registration(task, normalize(target))
        if not isinstance(record, dict) or record.get("registrationSha256") != registration_digest(details):
            errors.append(f"Scheduled task '{task.task_id}' is not recorded with its current definition; rerun setup.")
    declared = {task.task_id for task in discovery.tasks} | discovery.skipped | kept
    for task_id in sorted(set(ownership["tasks"]) - declared):
        errors.append(f"Obsolete scheduled task '{task_id}' is still recorded; rerun setup.")
    return {
        "status": "present" if not errors else "drift",
        "taskCount": len(discovery.tasks),
        "tasks": sorted(task.task_id for task in discovery.tasks),
        "pending": _pending(ownership),
        "errors": errors,
        "warnings": warnings,
    }


@contextmanager
def _ownership_lock(agents_path: str) -> Iterator[None]:
    """Hold the lock of the session sync and setup, so no other run rewrites the ownership file meanwhile.

    `install` and `session_sync` run under that lock, which is not re-entrant, so only the commands Claude runs on
    their own take it here.
    """
    from .session_sync import LOCK_FILE, SyncLock  # Imported late: session_sync imports this module.

    lock = SyncLock(os.path.join(normalize(agents_path), LOCK_FILE), LOCK_TIMEOUT_SECONDS)
    if not lock.acquire():
        raise SetupError("Another Agent Context skill sync or setup is still running; nothing changed, run the command again.")
    try:
        yield
    finally:
        lock.release()


def confirm(agents_path: str, task_id: str, outcome: str) -> dict[str, object]:
    """Record that Claude registered, skipped, or retired a pending task.

    `registered` and `skipped` match the task's current registration, so a later
    definition change makes it pending again; `retired` closes the reminder for
    a task no longer declared.
    """
    if outcome not in CONFIRM_OUTCOMES:
        raise SetupError(f"Unknown confirmation outcome '{outcome}'; use one of: {', '.join(CONFIRM_OUTCOMES)}.")
    with _ownership_lock(agents_path):
        return _confirm_locked(agents_path, task_id, outcome)


def _confirm_locked(agents_path: str, task_id: str, outcome: str) -> dict[str, object]:
    store = ownership_path(agents_path)
    ownership = read_ownership(store)
    if outcome == "retired":
        if ownership["retired"].pop(task_id, None) is None:
            raise SetupError(f"Scheduled task '{task_id}' is not waiting to be retired.")
    else:
        record = ownership["tasks"].get(task_id)
        if not isinstance(record, dict) or not record.get("registrationSha256"):
            raise SetupError(f"Scheduled task '{task_id}' is not installed by setup.")
        record["confirmed"] = {"sha256": record["registrationSha256"], "outcome": outcome, "atUtc": _now()}
    write_bytes_atomic(store, json_bytes(ownership))
    return {"status": "confirmed", "taskId": task_id, "outcome": outcome, "pending": _pending(ownership)}


def release(agents_path: str, task_id: str) -> dict[str, object]:
    """Free a recorded task's id for `create_scheduled_task` and return what to create it with.

    The desktop app refuses to create a task whose folder already exists under
    its `scheduled-tasks` directory, and its update tool only knows the tasks it
    registered, so a task that setup installed but the app never registered
    cannot be registered in place. This moves setup's folder, backups included,
    to `<agents>/agent-context.scheduled-task-releases/<id>-<UTC stamp>`, outside
    the app's directory, and returns the description, schedule, state, and
    prompt to create the task with. The app then writes the same prompt, which
    the next install keeps or restores byte for byte without a backup.
    """
    if not TASK_ID.fullmatch(task_id):
        raise SetupError(f"Scheduled task id '{task_id}' is not valid.")
    with _ownership_lock(agents_path):
        return _release_locked(agents_path, task_id)


def _release_locked(agents_path: str, task_id: str) -> dict[str, object]:
    ownership = read_ownership(ownership_path(agents_path))
    record = ownership["tasks"].get(task_id)
    details = record.get("registration") if isinstance(record, dict) else None
    if not isinstance(details, dict) or not details.get("promptPath"):
        raise SetupError(f"Scheduled task '{task_id}' is not installed by setup.")
    target = str(details["promptPath"])
    folder_path = os.path.dirname(os.path.abspath(target))
    if (
        os.path.basename(target) != PROMPT_FILE
        or os.path.basename(folder_path) != task_id
        or os.path.basename(os.path.dirname(folder_path)) != TARGET_DIRECTORY
    ):
        raise SetupError(f"Scheduled task '{task_id}' records a prompt path outside a '{TARGET_DIRECTORY}/{task_id}' folder: {target}")
    data = _read_bytes(target)
    if data is None or _sha256(data) != record.get("sha256"):
        raise SetupError(
            f"Scheduled task '{task_id}' does not hold the prompt setup installed at '{target}'; rerun setup, then release it."
        )
    frontmatter, body = parse_prompt(data.decode("utf-8"))
    folder = os.path.dirname(find_entry(target) or target)
    if is_link(folder) or not os.path.isdir(folder):
        raise SetupError(f"Refusing to move a scheduled task folder that is not a regular directory: {folder}")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S%f")[:-3]
    parent = os.path.join(normalize(agents_path), RELEASE_DIRECTORY)
    destination = os.path.join(parent, f"{task_id}-{stamp}")
    index = 1
    while find_entry(destination) is not None:
        destination = os.path.join(parent, f"{task_id}-{stamp}-{index}")
        index += 1
    os.makedirs(parent, exist_ok=True)
    shutil.move(folder, destination)
    return {
        "status": "released",
        "taskId": task_id,
        "movedTo": destination,
        "description": frontmatter["description"],
        "cronExpression": details.get("cronExpression"),
        "enabled": details.get("enabled"),
        "folder": details.get("folder"),
        "worktree": details.get("worktree"),
        "prompt": body.strip(),
    }


def pending_lines(
    pending: list[dict[str, object]], confirm_command: str, release_command: str | None = None
) -> list[str]:
    """Return the session hook context for the pending tasks: one line per task, then the steps once.

    The steps and their helper commands are the same for every task, so they
    follow the task lines once instead of repeating in each one. A task to
    register may not be listed by the app yet while setup's folder holds its
    id, so the steps say to release that folder before creating it.
    """
    lines = []
    actions = set()
    release = release_command or "python setup/claude-local/claude_scheduled_tasks.py release --agents-path <agents>"
    for item in pending:
        task_id = item.get("taskId")
        action = item.get("action")
        if action == "retire":
            actions.add("retire")
            lines.append(f"- Retire scheduled task `{task_id}`: it is no longer declared.")
            continue
        action = "update" if action == "update" else "register"
        actions.add(action)
        state = "active" if item.get("enabled") else "paused"
        worktree = "on" if item.get("worktree") else "off"
        lines.append(
            f"- {action.capitalize()} scheduled task `{task_id}`: cron `{item.get('cronExpression')}`, {state}, "
            f"folder `{item.get('folder')}`, worktree {worktree}, description and prompt from `{item.get('promptPath')}`."
        )
    if not actions:
        return lines
    steps = []
    if "register" in actions:
        steps.append(
            "To register a task in the Claude desktop app: when `list_scheduled_tasks` lists it, update it with "
            "`update_scheduled_task`. Otherwise the app refuses to create a task whose folder exists, so run "
            f"`{release} --task <id>` and call `create_scheduled_task` with the `taskId`, `description`, "
            "`cronExpression`, and `prompt` it prints, then `update_scheduled_task` with `enabled: false` when it is paused."
        )
    if "update" in actions:
        steps.append("To update a task, call `update_scheduled_task` with the values of its line.")
    if actions - {"retire"}:
        steps.append(
            "The tools cannot set the folder or the worktree choice: ask the user to set those of the task's line "
            f"in its Edit form. Then run `{confirm_command} --task <id> --outcome registered` "
            "(or `--outcome skipped` when the user does not want it on this machine)."
        )
    if "retire" in actions:
        steps.append(
            "To retire a task, pause it with the scheduled-tasks tools (deleting it is a desktop-app action for the "
            f"user), then run `{confirm_command} --task <id> --outcome retired`."
        )
    lines.append(
        "- Scheduled task steps, which a session started by a scheduled task run, or one without the Claude desktop "
        "scheduled-tasks tools, leaves to an interactive desktop session. "
        + " ".join(steps)
    )
    return lines


def helper_command(repository_path: str, agents_path: str, action: str) -> str:
    """Return a helper command Claude runs for a pending task, with this installation's paths."""
    helper = os.path.join(normalize(repository_path), "setup", "claude-local", "claude_scheduled_tasks.py")
    return f'python "{helper}" {action} --agents-path "{normalize(agents_path)}"'


def confirm_command(repository_path: str, agents_path: str) -> str:
    """Return the command Claude runs to confirm a pending task, with this installation's paths."""
    return helper_command(repository_path, agents_path, "confirm")


def session_sync(repository_path: str, agents_path: str, claude_home: str, checkouts: list[str]) -> dict[str, object]:
    """Install the tasks for the Claude session sync and describe what the session must hear.

    It runs at every session start, after any reconciliation, so a task that an
    application checkout added or changed, or a prompt deleted by hand, is
    installed without waiting for an Agent Context commit. `lines` holds the
    hook context lines: one per pending task, then the steps they share. A passing
    Git failure on the Agent Context origin only warns and keeps the installed
    tasks: the next session start reads it again.
    """
    warnings: list[str] = []
    actions: list[str] = []
    sources = sources_for(repository_path, checkouts, warnings, keep_on_git_failure=True)
    result = install(sources, repository_path, claude_home, agents_path)
    for key, verb in (("installed", "Installed"), ("updated", "Updated"), ("removed", "Removed")):
        if result[key]:
            actions.append(f"{verb} scheduled task prompt(s): {', '.join(result[key])}.")
    command = confirm_command(repository_path, agents_path)
    release_command = helper_command(repository_path, agents_path, "release")
    return {
        "actions": actions,
        "warnings": warnings + list(result["warnings"]),
        "errors": list(result["errors"]),
        "pending": result["pending"],
        "confirmCommand": command,
        "releaseCommand": release_command,
        "lines": pending_lines(result["pending"], command, release_command),
    }
