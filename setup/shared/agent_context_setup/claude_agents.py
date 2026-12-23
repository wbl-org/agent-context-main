"""Install the two bounded Claude worker definitions without taking over user agents."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

from .paths import SetupError, assert_not_link, find_entry, is_link, is_regular_dir, is_regular_file, same_path, write_bytes_atomic


NAMES = ("ac-reviewer.md", "ac-tester.md")
MODEL_ALIASES = ("sonnet", "opus", "haiku", "fable")
_MARKER = re.compile(rb"\n<!-- Agent Context managed sha256: ([0-9a-f]{64}) -->\n\Z")


def _managed(content: bytes) -> bytes:
    digest = hashlib.sha256(content).hexdigest().encode("ascii")
    return content + b"\n<!-- Agent Context managed sha256: " + digest + b" -->\n"


def _owned(content: bytes) -> bool:
    match = _MARKER.search(content)
    return match is not None and hashlib.sha256(content[:match.start()]).hexdigest().encode("ascii") == match.group(1)


def _identity(path: str) -> str | None:
    """Read the effective scalar name without constructing YAML objects."""
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as exc:
        raise SetupError(f"Cannot inspect Claude agent identity: {path}") from exc
    if not lines or lines[0].strip() != "---":
        return None
    try:
        end = lines.index("---", 1)
    except ValueError as exc:
        raise SetupError(f"Unterminated Claude agent frontmatter: {path}") from exc
    try:
        import yaml
    except ImportError as exc:
        raise SetupError("Inspecting Claude agent identities requires PyYAML in the setup Python environment.") from exc

    def mapping_name(node, visiting):
        if not isinstance(node, yaml.MappingNode) or id(node) in visiting:
            raise ValueError("invalid or recursive agent mapping")
        visiting = visiting | {id(node)}
        explicit = []
        inherited = []
        for key, value in node.value:
            if not isinstance(key, yaml.ScalarNode):
                raise ValueError("non-scalar agent field")
            if key.tag == "tag:yaml.org,2002:merge":
                mappings = value.value if isinstance(value, yaml.SequenceNode) else [value]
                inherited.extend(mapping_name(mapping, visiting) for mapping in mappings)
            elif key.value == "name":
                if not isinstance(value, yaml.ScalarNode) or not value.value.strip():
                    raise ValueError("non-scalar or empty agent name")
                # YAML 1.1 implicitly tags some valid string names (e.g. on)
                # as booleans; inspect scalar text rather than coercing it.
                if value.tag not in ("tag:yaml.org,2002:str", "tag:yaml.org,2002:bool"):
                    raise ValueError("non-string agent name")
                explicit.append(value.value.strip())
        if len(explicit) > 1:
            raise ValueError("duplicate agent name")
        if explicit:
            return explicit[0]
        names = {name for name in inherited if name is not None}
        if len(names) > 1:
            raise ValueError("ambiguous inherited agent name")
        return next(iter(names), None)

    try:
        name = mapping_name(yaml.compose("\n".join(lines[1:end]), Loader=yaml.SafeLoader), set())
        if name is None:
            raise ValueError("missing agent name")
        return name
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise SetupError(f"Cannot establish Claude agent identity: {path}") from exc


def _reject_conflicts(root: str, allowed: set[str]) -> None:
    if not os.path.lexists(root):
        return
    if not is_regular_dir(root):
        raise SetupError(f"Claude agents path is not a regular directory: {root}")

    def onerror(exc: OSError) -> None:
        raise SetupError(f"Cannot inspect Claude agents: {root}") from exc

    reserved = {Path(name).stem for name in NAMES}
    for directory, subdirs, files in os.walk(root, onerror=onerror):
        for name in subdirs:
            path = os.path.join(directory, name)
            if is_link(path):
                raise SetupError(f"Cannot verify linked Claude agent directory: {path}")
        for name in files:
            if not name.lower().endswith(".md"):
                continue
            path = os.path.join(directory, name)
            if os.path.normcase(path) in allowed:
                continue
            if not is_regular_file(path):
                raise SetupError(f"Cannot verify non-regular Claude agent: {path}")
            identity = _identity(path)
            if identity in reserved:
                raise SetupError(f"Conflicting Claude agent identity '{identity}': {path}; move it aside before using managed roles.")


def plan(repository_path: str, claude_home: str) -> list[tuple[str, bytes]]:
    source = os.path.join(repository_path, "setup", "claude-local", "agents")
    if not os.path.lexists(source):
        # Older checkouts do not ship this projection.
        return []
    assert_not_link(source, "Claude agent source")
    if not is_regular_dir(source):
        raise SetupError(f"Claude agent source is not a directory: {source}")
    assert_not_link(claude_home, "Claude home")
    root = os.path.join(claude_home, "agents")
    existing_root = find_entry(root)
    if existing_root is not None:
        if not is_regular_dir(existing_root):
            raise SetupError(f"Claude agents path is not a regular directory: {existing_root}")
        root = existing_root
    result = []
    for name in NAMES:
        path = os.path.join(source, name)
        if not is_regular_file(path):
            raise SetupError(f"Missing or non-regular Claude agent source: {path}")
        if _identity(path) != Path(name).stem:
            raise SetupError(f"Unexpected managed Claude agent identity: {path}")
        desired = _managed(Path(path).read_bytes())
        target = os.path.join(root, name)
        existing = find_entry(target)
        if existing is not None:
            if not is_regular_file(existing):
                raise SetupError(f"Claude agent is not a regular file: {existing}")
            actual = Path(existing).read_bytes()
            if actual != desired and not _owned(actual):
                raise SetupError(f"Claude agent conflicts with user content: {existing}; move it aside before setup.")
            target = existing
        result.append((target, desired))
    _reject_conflicts(root, {os.path.normcase(path) for path, _ in result})
    return result


def install(entries: list[tuple[str, bytes]]) -> None:
    for path, content in entries:
        write_bytes_atomic(path, content)


def current(repository_path: str, claude_home: str) -> bool:
    return all(Path(path).is_file() and Path(path).read_bytes() == content
               for path, content in plan(repository_path, claude_home))


def managed_agent_dirs() -> list[str]:
    """Managed-settings agent directories, which outrank every other source."""
    if os.name == "nt":
        return [os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "ClaudeCode", ".claude", "agents")]
    if sys.platform == "darwin":
        return ["/Library/Application Support/ClaudeCode/.claude/agents"]
    return ["/etc/claude-code/.claude/agents"]


def _reject_project_config(parent: Path, claude_home: str) -> None:
    config = parent / ".claude"
    if same_path(config, claude_home):
        return
    assert_not_link(str(config), "Claude project configuration")
    _reject_conflicts(str(config / "agents"), set())


def verify_for_project(repository_path: str, claude_home: str, project_path: str,
                       add_dirs: tuple[str, ...] = (), managed_dirs: list[str] | None = None) -> None:
    """Require the installed roles and reject every higher-priority definition that files can reveal.

    Covers the managed directory, the project and its ancestors, and ``--add-dir`` folders. A
    ``--agents`` command-line definitions and plugins cannot be listed from files. A recorded
    probe can diagnose settings but cannot establish the selected definition or its turn cap.
    """
    entries = plan(repository_path, claude_home)
    if not entries or not all(Path(path).is_file() and Path(path).read_bytes() == content
                              for path, content in entries):
        raise SetupError("Claude managed agents are missing or stale; rerun setup for Claude.")
    project = Path(project_path).absolute()
    if not project.is_dir():
        raise SetupError(f"Claude project path is not a directory: {project}")
    for managed in managed_agent_dirs() if managed_dirs is None else managed_dirs:
        _reject_conflicts(managed, set())
    for extra in add_dirs:
        extra_path = Path(extra).absolute()
        if not extra_path.is_dir():
            raise SetupError(f"Claude added directory is not a directory: {extra_path}")
        for parent in (extra_path, *extra_path.parents):
            _reject_project_config(parent, claude_home)
    for parent in (project, *project.parents):
        _reject_project_config(parent, claude_home)


def _expected(repository_path: str, role: str) -> dict[str, object]:
    """Read the managed role's declared settings from the versioned source."""
    name = role + ".md"
    if name not in NAMES:
        raise SetupError(f"Unknown managed Claude role: {role}")
    path = os.path.join(repository_path, "setup", "claude-local", "agents", name)
    if not is_regular_file(path):
        raise SetupError(f"Missing or non-regular Claude agent source: {path}")
    try:
        import yaml
    except ImportError as exc:
        raise SetupError("PyYAML is required to read the managed Claude role settings.") from exc
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
        header = yaml.safe_load("\n".join(lines[1:lines.index("---", 1)]))
    except (OSError, UnicodeError, ValueError, yaml.YAMLError) as exc:
        raise SetupError(f"Cannot read the managed Claude role settings: {path}") from exc
    tools = header.get("tools") if isinstance(header, dict) else None
    tools = [item.strip() for item in tools.split(",")] if isinstance(tools, str) else tools
    if not tools or not all(isinstance(item, str) for item in tools):
        raise SetupError(f"Managed Claude role has no tool list: {path}")
    return {"tools": sorted(tools), "model": header.get("model"), "effort": header.get("effort"),
            "maxTurns": header.get("maxTurns")}


def _probe_candidates(transcripts_root: str, session_id: str, role: str) -> list[Path]:
    """Subagent runs of this session that Claude Code recorded for the role, newest first."""
    if not re.fullmatch(r"[0-9A-Za-z_-]{8,64}", session_id):
        raise SetupError("The Claude session id is not valid.")
    found = []
    for meta in Path(transcripts_root).glob(f"*/{session_id}/subagents/agent-*.meta.json"):
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("agentType") == role:
                found.append((meta.stat().st_mtime_ns, meta))
        except FileNotFoundError as exc:
            raise SetupError(f"Recorded probe evidence disappeared: {meta}") from exc
        except (OSError, ValueError):
            continue
    return [meta for _, meta in sorted(found, key=lambda item: item[0], reverse=True)]


def verify_probe(repository_path: str, claude_home: str, role: str, session_id: str,
                 transcripts_root: str | None = None) -> dict[str, object]:
    """Inspect recorded settings for diagnostics, not as authorization to dispatch.

    Claude's run metadata and transcript do not bind the selected definition or its turn
    limit to the active session. A matching record can come from a cached definition or
    a file-invisible override. Never infer effective limits from installed source bytes.
    """
    expected = _expected(repository_path, role)
    entries = plan(repository_path, claude_home)
    if not entries or not all(Path(path).is_file() and Path(path).read_bytes() == content
                              for path, content in entries):
        raise SetupError("Claude managed agents are missing or stale; rerun setup for Claude.")
    candidates = _probe_candidates(transcripts_root or os.path.join(claude_home, "projects"), session_id, role)
    if not candidates:
        raise SetupError(f"No recorded run of '{role}' in this session: diagnostic evidence is unavailable. "
                         "Do not dispatch the role to obtain evidence.")
    meta_path = candidates[0]
    transcript = meta_path.with_name(meta_path.name[:-len(".meta.json")] + ".jsonl")
    try:
        # Records predating replacement are stale even for diagnostics; newer records
        # still cannot establish effective definition provenance.
        installed_ns = max(Path(path).stat().st_mtime_ns for path, _ in entries)
        if min(meta_path.stat().st_mtime_ns, transcript.stat().st_mtime_ns) <= installed_ns:
            raise SetupError(f"Recorded run of '{role}' predates the current managed agent installation; "
                             "diagnostic evidence is stale. Do not dispatch the role to obtain evidence.")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            raise ValueError("the run metadata is not an object")
        models, efforts, tool_sets = _recorded_settings(transcript)
    except FileNotFoundError as exc:
        raise SetupError(f"Recorded probe evidence disappeared for '{role}': {meta_path}") from exc
    except (OSError, ValueError) as exc:
        raise SetupError(f"Cannot read the recorded run of '{role}': {meta_path}") from exc
    models += [meta["model"]] if "model" in meta else []
    efforts += [meta["effort"]] if "effort" in meta else []
    problems = []
    if meta.get("isBuiltIn") is not False:
        problems.append("the run is not a user-defined agent")
    if not models or not all(_model_matches(value, expected["model"]) for value in models):
        problems.append(f"models {sorted(set(map(repr, models)))} differ from {expected['model']!r}")
    if not efforts or any(value != expected["effort"] for value in efforts):
        problems.append(f"efforts {sorted(set(map(repr, efforts)))} differ from {expected['effort']!r}")
    if not tool_sets or any(tools != expected["tools"] for tools in tool_sets):
        problems.append(f"tools {tool_sets[:1]!r} differ from {expected['tools']!r}")
    if meta.get("finished") is not True:
        problems.append("the probe run did not finish")
    if problems:
        raise SetupError(f"Effective '{role}' identity is not established: " + "; ".join(problems) + ".")
    return {"role": role, "model": sorted(set(models)), "effort": expected["effort"], "tools": expected["tools"],
            "declaredMaxTurns": expected["maxTurns"], "effectiveMaxTurns": None,
            "definitionProvenanceVerified": False,
            "record": str(meta_path)}


def _model_matches(value: object, expected: object) -> bool:
    """A recorded model matches the declared one exactly, or as a resolved ID of a declared alias."""
    if not isinstance(value, str) or not isinstance(expected, str):
        return False
    if expected in MODEL_ALIASES:
        return value == expected or re.fullmatch(rf"claude-{expected}-\d[0-9A-Za-z.-]*", value) is not None
    return value == expected


def _recorded_settings(transcript: Path) -> tuple[list[object], list[object], list[object]]:
    """Every model, effort and tool set that a subagent transcript records for its own requests."""
    models: list[object] = []
    efforts: list[object] = []
    tool_sets: list[object] = []
    with transcript.open(encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            if not isinstance(record, dict):
                raise ValueError("a transcript record is not an object")
            limits = record.get("toolLimits")
            if limits is not None:
                tools = limits.get("tools") if isinstance(limits, dict) else None
                tool_sets.append(sorted(tools) if isinstance(tools, list) and all(isinstance(item, str) for item in tools)
                                 else tools)
            if record.get("type") == "assistant":
                message = record.get("message")
                models += [record["requestedModel"]] if "requestedModel" in record else []
                models += [message["model"]] if isinstance(message, dict) and "model" in message else []
                efforts += [record["effort"]] if "effort" in record else []
            elif record.get("type") == "api-request":
                params = record.get("params") if isinstance(record.get("params"), dict) else {}
                config = params.get("output_config") if isinstance(params.get("output_config"), dict) else {}
                models += [params["model"]] if "model" in params else []
                efforts += [config["effort"]] if "effort" in config else []
    return models, efforts, tool_sets


def action(name: str, repository_path: str, claude_home: str) -> dict[str, object]:
    """Entry for the PowerShell setup: preflight, install, check or sync."""
    errors: list[str] = []
    actions: list[str] = []
    try:
        entries = plan(repository_path, claude_home)
        stale = [(path, content) for path, content in entries
                 if not (Path(path).is_file() and Path(path).read_bytes() == content)]
        if name in ("install", "sync") and stale:
            install(stale)
            actions.extend(f"Installed Claude managed agent {os.path.basename(path)}." for path, _ in stale)
        elif name == "check" and stale:
            errors.append("Claude managed agents are missing or stale; rerun setup for Claude.")
    except (SetupError, OSError) as exc:
        errors.append(str(exc))
    return {"status": "failed" if errors else "passed", "agentCount": len(NAMES), "actions": actions, "errors": errors}
