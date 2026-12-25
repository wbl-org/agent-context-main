#!/usr/bin/env python3
"""Detect instruction drift in the repository and in a workstation's Claude configuration.

`repo` reads the client fragments of `setup/` (`*.fragment.*`, the Copilot
instructions and the Codex preferences), `docs/` (without `docs/audits/`),
`.agents/preferences.md`, `.agents/publication-preferences.md`, `.agents/routing.json`
and every `.agents/skills/*/SKILL.md`, and reports:

- errors, each a reference that names nothing:
  - `dead-path`: a backticked repository path, or a `{{REPOSITORY_PATH}}` path
    of a fragment, that names no tracked file or directory, relative to the
    root, to the file's own directory or to its skill. Backticked
    `scripts/<name>.py` and Markdown links are left to the `script-references`
    and `instruction-coverage` checks, which already report them;
  - `dead-section`: a quoted section name, `"<name>" of|in <path or link>`,
    that is neither a heading nor a bold label of the Markdown file it names;
  - `dead-skill`: a skill that `.agents/routing.json` names, or that the text
    names as "`<name>` skill" or "skill `<name>`", without a `SKILL.md`;
- warnings, each a rule that may have drifted:
  - `duplicate`: one rule unit (a paragraph, list item or quote of at least
    12 words; tables and code blocks are left out) that two files hold word
    for word, unless every copy is a client fragment: each runtime's
    bootstrap stands alone, so only their divergent copies count;
  - `divergent-copy`: two units of two files whose word 3-grams mostly match
    (Jaccard at least 0.6, or one unit at least 85 % inside the other) but
    differ: a copy edited on one side, which may now contradict the other;
  - `stale-allowlist`: an allowlist entry that matches no finding any more.

`.agents/instruction-drift-allowlist.json` lists the findings judged
intentional, `{"kind", "id", "reason"}` each, so a weekly run reports only new
drift. A finding's `id` is the unit id for `duplicate`, the two unit ids joined
by `+` for `divergent-copy`, and `<file>|<reference>` for the errors.

`local` compares a workstation with the checkout and reports:

- errors: `claude-md-block`, the Agent Context managed block of `CLAUDE.md`
  missing or not equal to the rendered `setup/claude-local/CLAUDE.fragment.md`;
  `settings-drift`, a value of `setup/claude-local/settings.fragment.json`
  that `settings.json` lacks or holds differently (an array must contain the
  fragment's items, since setup merges other entries into it);
- warnings: `claude-md-unmanaged`, a section of `CLAUDE.md` outside the managed
  block other than the CodeGraph and graphify installer sections;
  `settings-unmanaged`, a top-level key or `env` variable that neither the
  fragment nor setup manages; `settings-shadowed`, a `modelSettings.<model>`
  key that overrides, for that model, a top-level key the fragment sets (the
  client's `/autocompact` and `/config` write them, and a per-model value wins
  in the same file); `memory-overlaps-rule`, a memory whose words
  mostly match a repository rule unit (a duplicate to retire, or a rule it
  contradicts); `memory-duplicate`, two memories of two projects that mostly
  match; `memory-promotion`, any other memory, with its type and date: the
  bootstrap puts instructions in Agent Context, and local memories were
  migrated there, so a memory present was written since; `memory-index`, a
  `MEMORY.md` pointer to a missing file or a memory file it does not list;
  `temporary-project-memory`, the memory folders of temporary projects (skill
  evaluations); `backups`, the `CLAUDE.md` and `settings.json` backups that
  setup leaves, counted per file. Retention stays with the `cleanup` skill's
  `machine_cleanup.py backups`.

The local allowlist, `<agents path>/instruction-drift-local-allowlist.json`
by default, has the same format; a memory's id holds a digest of its content,
so an accepted memory reappears once it changes.

`local` also measures `metrics.startupContext`: the median input context, in
tokens, of the first model call of each main session transcript of the last
seven days (system prompt, tools, MCP tool definitions, skills and the first
message), a drift metric only. With `--history <json>`, the run records that
day's value there and reports the latest earlier one beside it, so the trend
shows week after week.

Usage:
  python scripts/instruction_drift.py repo [--root <checkout>] [--output <json>] [--markdown <md>]
  python scripts/instruction_drift.py local --root <checkout> [--claude-home <dir>] [--agents-path <dir>]
      [--allowlist <json>] [--history <json>] [--output <json>] [--markdown <md>]

Exit status: 0 without errors, 1 with errors, 2 when an input cannot be read.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import math
import posixpath
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from script_helpers import run_git

sys.dont_write_bytecode = True

from instruction_rule_ledger import CODE_SPAN, FENCE, HEADING, LINK, SCHEME, TABLE_ROW, fence_after, rewrite_target, segment, unit_hash

ALLOWLIST_PATH = ".agents/instruction-drift-allowlist.json"
LOCAL_ALLOWLIST_NAME = "instruction-drift-local-allowlist.json"
ROUTING_PATH = ".agents/routing.json"
CLAUDE_FRAGMENT = "setup/claude-local/CLAUDE.fragment.md"
SETTINGS_FRAGMENT = "setup/claude-local/settings.fragment.json"
FRAGMENT_PATTERNS = ("setup/*/*.fragment.*", "setup/copilot-local/copilot-instructions.md", "setup/codex-local/preferences/*")
# Top-level folders whose backticked paths are checked; `benchmarks` moved to
# the evidence repository, so a reference to it is dead here.
PATH_ROOTS = {
    ".agents", ".github", "benchmarks", "claude-mods", "code-quality", "common-problems",
    "docs", "mods", "scripts", "setup", "templates",
}
PATH_TOKEN = re.compile(r"^(?:\./)?(?:[A-Za-z0-9_.@-]+/)+[A-Za-z0-9_.@-]*$")
PLACEHOLDER_PATH = re.compile(r"\{\{REPOSITORY_PATH\}\}((?:[\\/][^\s`\"'\\/<>|*?]+)+)")
QUOTED_SECTION = re.compile(r"\"([^\"\n]{3,80})\"\s+(?:of|in)\s+(?:the\s+)?(?:`([^`]+)`|\[[^\]]*\]\(([^)\s]+)\))")
SKILL_MENTION = re.compile(r"`([a-z0-9]+(?:-[a-z0-9]+)+)`\s+skill\b|\bskill\s+`([a-z0-9]+(?:-[a-z0-9]+)+)`")
BOLD_LABEL = re.compile(r"\*\*([^*\n]{2,80}?)\*\*")
WORD = re.compile(r"[a-z0-9]+(?:['_-][a-z0-9]+)*")
MIN_UNIT_WORDS = 12
SHINGLE = 3
JACCARD_THRESHOLD = 0.6
CONTAINMENT_THRESHOLD = 0.85
# A 3-gram that many units share ("the user asks") says nothing about a copy.
COMMON_SHINGLE_UNITS = 40
MEMORY_RULE_THRESHOLD = 0.45
MEMORY_PAIR_THRESHOLD = 0.6
STOPWORDS = frozenset(
    "a an and any are as at be by can do does each for from has have if in into is it its may must never no not "
    "of on once only or so such than that the their then there these this those to was were when which while "
    "who will with within without you your le la les un une des du de et ou en au aux pour par sur dans est "
    "sont pas ne que qui ce cette ces il elle on se sa son ses leur leurs avec sans".split()
)
INSTALLER_SECTION = re.compile(r"codegraph|graphify|code index", re.I)
CLAUDE_START = "<!-- BEGIN WBLD4A AGENT-CONTEXT CLAUDE MANAGED BLOCK -->"
CLAUDE_END = "<!-- END WBLD4A AGENT-CONTEXT CLAUDE MANAGED BLOCK -->"
# settings.json keys that setup, the permission overlay, plugins or the client
# itself write; a key outside this set and the fragment is a local addition.
MANAGED_ELSEWHERE = frozenset({
    "permissions", "hooks", "enabledPlugins", "extraKnownMarketplaces", "skillOverrides", "autoMode",
    "modelSettings", "model", "skipDangerousModePermissionPrompt", "skipWorkflowUsageWarning",
    "switchModelsOnFlag", "statusLine", "effortLevel", "feedbackSurveyState",
})
BACKUP_NAME = re.compile(r"^(?P<base>CLAUDE\.md|settings\.json)\.backup-\d{8}-\d+$")
TEMPORARY_PROJECT = re.compile(r"-(?:AppData-Local-)?Temp-", re.I)
MEMORY_TYPE = re.compile(r"^\s*type:\s*(\S+)", re.M)
SYNTHETIC_MODEL = "<synthetic>"
CONTEXT_FIELDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
STARTUP_WINDOW_DAYS = 7
HISTORY_ENTRIES = 104
INDEX_LINK = re.compile(r"\]\(([^)\s#]+\.md)\)")
DAY = 86400


class DriftError(RuntimeError):
    """An input that cannot be read."""


def git_files(root: Path) -> list[str]:
    output = run_git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z", error=DriftError).stdout
    return sorted(path for path in output.split("\0") if path and (root / path).is_file())


def directories_of(files: list[str]) -> set[str]:
    found = {""}
    for path in files:
        parent = posixpath.dirname(path)
        while parent and parent not in found:
            found.add(parent)
            parent = posixpath.dirname(parent)
    return found


def is_fragment(path: str) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in FRAGMENT_PATTERNS)


def corpus_paths(files: list[str]) -> list[str]:
    """The files whose rules and references are compared, in a stable order."""
    chosen = []
    for path in files:
        if path.startswith("docs/") and path.endswith(".md") and not path.startswith("docs/audits/"):
            chosen.append(path)
        elif path in (".agents/preferences.md", ".agents/publication-preferences.md", ROUTING_PATH) or is_fragment(path):
            chosen.append(path)
        elif re.fullmatch(r"\.agents/skills/[^/]+/SKILL\.md", path):
            chosen.append(path)
    return chosen


def read_text(root: Path, path: str) -> str:
    try:
        return (root / path).read_bytes().decode("utf-8", "replace").replace("\r\n", "\n")
    except OSError as error:
        raise DriftError(f"cannot read {path}: {error}") from error


def words_of(text: str) -> list[str]:
    """Lowercase words of a unit, with link targets and Markdown markers dropped."""
    text = LINK.sub(lambda match: match[1], text)
    return WORD.findall(text.replace("`", " ").replace("*", " ").lower())


def rule_units(root: Path, paths: list[str]) -> list[dict]:
    """Paragraphs, list items and quotes of the Markdown corpus with at least MIN_UNIT_WORDS words."""
    units = []
    for path in paths:
        if not path.endswith(".md"):
            continue
        data = (root / path).read_bytes()
        lines = data.decode("utf-8", "replace").replace("\r\n", "\n").split("\n")
        for unit in segment(path, data):
            raw = lines[unit["line"] - 1] if unit["line"] <= len(lines) else ""
            if TABLE_ROW.match(raw) or FENCE.match(raw):
                continue
            words = words_of(unit["text"])
            if len(words) < MIN_UNIT_WORDS:
                continue
            normalized = " ".join(words)
            units.append({
                "file": path,
                "line": unit["line"],
                "id": unit_hash(normalized),
                "words": words,
                "excerpt": unit["text"][:160],
            })
    return units


def shingles(words: list[str]) -> set[tuple[str, ...]]:
    return {tuple(words[index:index + SHINGLE]) for index in range(len(words) - SHINGLE + 1)}


def duplicate_findings(units: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for unit in units:
        groups[unit["id"]].append(unit)
    findings = []
    for identifier, members in sorted(groups.items()):
        sources = {member["file"] for member in members}
        if len(sources) < 2 or all(is_fragment(source) for source in sources):
            continue
        findings.append({
            "kind": "duplicate",
            "id": identifier,
            "locations": [f"{member['file']}:{member['line']}" for member in members],
            "excerpt": members[0]["excerpt"],
        })
    return findings


def divergent_findings(units: list[dict]) -> list[dict]:
    """Pairs of units of two files that share most of their 3-grams without being equal."""
    distinct: dict[str, dict] = {}
    for unit in units:
        distinct.setdefault(unit["id"], unit)
    ordered = list(distinct.values())
    grams = [shingles(unit["words"]) for unit in ordered]
    index: dict[tuple[str, ...], list[int]] = defaultdict(list)
    for position, unit_grams in enumerate(grams):
        for gram in unit_grams:
            index[gram].append(position)
    shared: Counter[tuple[int, int]] = Counter()
    for members in index.values():
        if len(members) > COMMON_SHINGLE_UNITS:
            continue
        for left_position, left in enumerate(members):
            for right in members[left_position + 1:]:
                shared[(left, right)] += 1
    findings = []
    for (left, right), count in shared.items():
        first, second = ordered[left], ordered[right]
        if first["file"] == second["file"] or count < SHINGLE:
            continue
        union = len(grams[left] | grams[right])
        jaccard = count / union if union else 0.0
        containment = count / min(len(grams[left]), len(grams[right]))
        if jaccard < JACCARD_THRESHOLD and containment < CONTAINMENT_THRESHOLD:
            continue
        pair = sorted((first, second), key=lambda unit: unit["id"])
        findings.append({
            "kind": "divergent-copy",
            "id": f"{pair[0]['id']}+{pair[1]['id']}",
            "jaccard": round(jaccard, 2),
            "containment": round(containment, 2),
            "locations": [f"{unit['file']}:{unit['line']}" for unit in pair],
            "excerpts": [unit["excerpt"] for unit in pair],
        })
    findings.sort(key=lambda finding: (-finding["jaccard"], finding["id"]))
    return findings


def skill_names(root: Path, files: list[str]) -> set[str]:
    return {posixpath.basename(posixpath.dirname(path)) for path in files if posixpath.basename(path) == "SKILL.md"}


def skill_root(path: str) -> str | None:
    match = re.match(r"(\.agents/skills/[^/]+)/", path)
    return match[1] if match else None


def path_exists(target: str, source: str, files: set[str], directories: set[str]) -> bool:
    bases = ["", posixpath.dirname(source)]
    skill = skill_root(source)
    if skill:
        bases.append(skill)
    for base in bases:
        candidate = posixpath.normpath(posixpath.join(base, target)) if base else posixpath.normpath(target)
        if candidate in files or candidate in directories:
            return True
    return False


def clean_path(token: str) -> str | None:
    """The repository path a backticked token names, or None when it is not a checkable path."""
    token = re.sub(r":\d+(?:-\d+)?$", "", token.strip().removeprefix("./"))
    if not PATH_TOKEN.match(token) or "..." in token:
        return None
    token = token.rstrip("/")
    if token.split("/", 1)[0] not in PATH_ROOTS:
        return None
    if re.fullmatch(r"scripts/[^/]+\.py", token):
        return None
    return token


def headings_and_labels(text: str) -> set[str]:
    names, opened = set(), None
    for line in text.split("\n"):
        before, opened = opened, fence_after(line, opened)
        if before or opened:
            continue
        heading = HEADING.match(line)
        if heading and heading[2]:
            bare = re.sub(r"^(?:\d+[.)]?|Stage \d+\s*[—-])\s*", "", heading[2])
            names.update(section_key(name) for name in (heading[2], bare, re.sub(r"\s*\([^)]*\)\s*$", "", bare)))
        for label in BOLD_LABEL.findall(line):
            names.add(section_key(label))
    return names


def section_key(name: str) -> str:
    return " ".join(name.replace("`", "").replace("*", "").strip().rstrip(":").lower().split())


def resolve_reference(source: str, backticked: str | None, link: str | None) -> str | None:
    """The repository path a section reference names, or None when it cannot be resolved here."""
    if link:
        if SCHEME.match(link) or link.startswith(("<", "/")):
            return None
        return rewrite_target(source, link).partition("#")[0]
    placeholder = PLACEHOLDER_PATH.search(backticked or "")
    if placeholder:
        return placeholder_target(placeholder[1])
    return clean_path(backticked or "")


def placeholder_target(captured: str) -> str | None:
    """The repository path after `{{REPOSITORY_PATH}}`, without trailing punctuation; None outside the checkout."""
    target = captured.replace("\\", "/").lstrip("/").rstrip(".,;:)")
    return None if not target or target.split("/", 1)[0] == ".." else target


def reference_findings(root: Path, paths: list[str], files: list[str]) -> list[dict]:
    file_set, directories = set(files), directories_of(files)
    skills = skill_names(root, files)
    texts: dict[str, str] = {}
    findings: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def report(kind: str, source: str, line: int, reference: str) -> None:
        identifier = f"{source}|{reference}"
        if (kind, identifier) in seen:
            return
        seen.add((kind, identifier))
        findings.append({"kind": kind, "id": identifier, "locations": [f"{source}:{line}"], "reference": reference})

    def resolve_section_target(source: str, target: str) -> str | None:
        for base in ("", posixpath.dirname(source), skill_root(source) or ""):
            candidate = posixpath.normpath(posixpath.join(base, target)) if base else posixpath.normpath(target)
            if candidate in file_set:
                return candidate
        return None

    for source in paths:
        text = texts.setdefault(source, read_text(root, source))
        opened = None
        for number, line in enumerate(text.split("\n"), 1):
            before, opened = opened, fence_after(line, opened) if source.endswith(".md") else None
            if before or opened:
                continue
            for match in PLACEHOLDER_PATH.finditer(line):
                target = placeholder_target(match[1])
                if target is None or target.split("/", 1)[0] in (".cache", "logs"):
                    continue
                if not path_exists(target, "", file_set, directories):
                    report("dead-path", source, number, target)
            for span in CODE_SPAN.findall(line):
                target = clean_path(span.strip("`"))
                if target and not path_exists(target, source, file_set, directories):
                    report("dead-path", source, number, target)
            for match in QUOTED_SECTION.finditer(line):
                target = resolve_reference(source, match[2], match[3])
                if not target or not target.endswith(".md"):
                    continue
                resolved = resolve_section_target(source, target)
                if resolved is None:
                    continue
                if section_key(match[1]) not in headings_and_labels(texts.setdefault(resolved, read_text(root, resolved))):
                    report("dead-section", source, number, f"{resolved}#{match[1]}")
            for match in SKILL_MENTION.finditer(line):
                name = match[1] or match[2]
                if name not in skills:
                    report("dead-skill", source, number, name)
    if ROUTING_PATH in file_set:
        try:
            routing = json.loads(read_text(root, ROUTING_PATH))
        except json.JSONDecodeError as error:
            raise DriftError(f"{ROUTING_PATH} is not JSON: {error}") from error
        named = [route.get("ownerSkill") for route in routing.get("routes", [])]
        named += list(routing.get("skillEfforts", {})) + list(routing.get("skillModels", {}))
        for name in named:
            if isinstance(name, str) and name not in skills:
                report("dead-skill", ROUTING_PATH, 1, name)
    return findings


def load_allowlist(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise DriftError(f"cannot read the allowlist {path}: {error}") from error
    entries = document.get("accepted") if isinstance(document, dict) else None
    if not isinstance(entries, list) or not all(
        isinstance(entry, dict) and isinstance(entry.get("kind"), str) and isinstance(entry.get("id"), str) for entry in entries
    ):
        raise DriftError(f"{path}: `accepted` must be a list of {{kind, id, reason}} entries")
    return entries


def apply_allowlist(findings: list[dict], entries: list[dict], source: str) -> list[dict]:
    """Drop the accepted findings and add a `stale-allowlist` warning for each entry that matched nothing."""
    accepted = {(entry["kind"], entry["id"]) for entry in entries}
    kept = [finding for finding in findings if (finding["kind"], finding["id"]) not in accepted]
    present = {(finding["kind"], finding["id"]) for finding in findings}
    for entry in entries:
        if (entry["kind"], entry["id"]) not in present:
            kept.append({"kind": "stale-allowlist", "id": f"{entry['kind']}|{entry['id']}", "locations": [source]})
    return kept


ERROR_KINDS = frozenset({"dead-path", "dead-section", "dead-skill", "claude-md-block", "settings-drift"})


def build_report(mode: str, findings: list[dict], extra: dict | None = None) -> dict:
    counts = Counter(finding["kind"] for finding in findings)
    errors = [finding for finding in findings if finding["kind"] in ERROR_KINDS]
    return {
        "schemaVersion": 1,
        "mode": mode,
        "errorCount": len(errors),
        "warningCount": len(findings) - len(errors),
        "counts": dict(sorted(counts.items())),
        **(extra or {}),
        "findings": findings,
    }


def scan_repository(root: Path) -> dict:
    files = git_files(root)
    paths = corpus_paths(files)
    units = rule_units(root, paths)
    findings = reference_findings(root, paths, files) + duplicate_findings(units) + divergent_findings(units)
    findings = apply_allowlist(findings, load_allowlist(root / ALLOWLIST_PATH), ALLOWLIST_PATH)
    return build_report("repo", findings, {"fileCount": len(paths), "unitCount": len(units)})


def bag(words: list[str]) -> Counter[str]:
    return Counter(word for word in words if len(word) > 2 and word not in STOPWORDS)


def cosine(left: Counter[str], right: Counter[str]) -> float:
    if not left or not right:
        return 0.0
    dot = sum(count * right.get(word, 0) for word, count in left.items())
    return dot / (math.sqrt(sum(value * value for value in left.values())) * math.sqrt(sum(value * value for value in right.values())))


def split_frontmatter(text: str) -> tuple[dict, str]:
    match = re.match(r"---\n(.*?)\n---\n?", text, re.S)
    if not match:
        return {}, text
    fields = {}
    for line in match[1].split("\n"):
        key, separator, value = line.strip().partition(":")
        if separator and value.strip():
            fields[key.strip()] = value.strip().strip("\"'")
    return fields, text[match.end():]


def memory_findings(claude_home: Path, units: list[dict]) -> list[dict]:
    projects = claude_home / "projects"
    findings: list[dict] = []
    memories: list[dict] = []
    temporary = {"folders": 0, "files": 0}
    unit_bags = [(unit, bag(unit["words"])) for unit in units]
    for folder in sorted(projects.glob("*/memory")) if projects.is_dir() else []:
        project = folder.parent.name
        files = sorted(path for path in folder.glob("*.md") if path.name != "MEMORY.md")
        if TEMPORARY_PROJECT.search(project):
            if files:
                temporary["folders"] += 1
                temporary["files"] += len(files)
            continue
        index = folder / "MEMORY.md"
        listed = set(INDEX_LINK.findall(index.read_text(encoding="utf-8", errors="replace"))) if index.is_file() else set()
        for name in sorted(listed - {path.name for path in files}):
            findings.append({"kind": "memory-index", "id": f"{project}/{name}|missing", "locations": [f"{project}/MEMORY.md"], "detail": f"points to missing {name}"})
        for path in files:
            text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
            fields, body = split_frontmatter(text)
            identifier = f"{project}/{path.name}@{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}"
            if path.name not in listed:
                findings.append({"kind": "memory-index", "id": f"{project}/{path.name}|unlisted", "locations": [f"{project}/{path.name}"], "detail": "not listed in MEMORY.md"})
            nested_type = MEMORY_TYPE.search(text)
            memory_type = fields.get("type") or (nested_type[1] if nested_type else None)
            modified = time.strftime("%Y-%m-%d", time.gmtime(path.stat().st_mtime))
            memories.append({
                "project": project, "file": path.name, "id": identifier, "type": memory_type,
                "bag": bag(words_of(body)), "name": fields.get("name", path.stem), "modifiedAt": modified,
            })
    for memory in memories:
        location = f"{memory['project']}/{memory['file']}"
        scored = sorted(((cosine(memory["bag"], unit_bag), unit) for unit, unit_bag in unit_bags), key=lambda item: -item[0])[:3]
        matches = [f"{unit['file']}:{unit['line']} ({score:.2f})" for score, unit in scored if score >= MEMORY_RULE_THRESHOLD]
        if matches:
            findings.append({"kind": "memory-overlaps-rule", "id": memory["id"], "locations": [location], "matches": matches, "modifiedAt": memory["modifiedAt"]})
        else:
            findings.append({
                "kind": "memory-promotion", "id": memory["id"], "locations": [location],
                "detail": memory["name"], "type": memory["type"], "modifiedAt": memory["modifiedAt"],
            })
    for position, left in enumerate(memories):
        for right in memories[position + 1:]:
            if left["project"] == right["project"]:
                continue
            score = cosine(left["bag"], right["bag"])
            if score >= MEMORY_PAIR_THRESHOLD:
                pair = sorted((left["id"], right["id"]))
                findings.append({
                    "kind": "memory-duplicate",
                    "id": "+".join(pair),
                    "locations": [f"{left['project']}/{left['file']}", f"{right['project']}/{right['file']}"],
                    "score": round(score, 2),
                })
    if temporary["files"]:
        findings.append({"kind": "temporary-project-memory", "id": "temporary-projects", "locations": [str(projects)], **temporary})
    return findings


def claude_md_findings(root: Path, claude_home: Path, agents_path: str, permission_profile: str | None) -> list[dict]:
    target = claude_home / "CLAUDE.md"
    if not target.is_file():
        return [{"kind": "claude-md-block", "id": "CLAUDE.md|missing", "locations": [str(target)], "detail": "CLAUDE.md is missing"}]
    text = target.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    rendered = render_claude_fragment(root, agents_path, permission_profile)
    findings = []
    start, end = text.find(CLAUDE_START), text.find(CLAUDE_END)
    if start < 0 or end < start:
        findings.append({"kind": "claude-md-block", "id": "CLAUDE.md|no-block", "locations": [str(target)], "detail": "no managed block"})
        outside = text
    else:
        inner = text[start + len(CLAUDE_START):end].strip("\n")
        if inner.strip() != rendered.strip():
            findings.append({"kind": "claude-md-block", "id": "CLAUDE.md|block", "locations": [str(target)], "detail": "managed block differs from the rendered fragment; rerun the Claude setup"})
        outside = text[:start] + "\n" + text[end + len(CLAUDE_END):]
    for heading, size in outside_sections(outside):
        if INSTALLER_SECTION.search(heading):
            continue
        findings.append({"kind": "claude-md-unmanaged", "id": f"CLAUDE.md|{heading}", "locations": [str(target)], "detail": f"{size} lines"})
    return findings


def outside_sections(text: str) -> list[tuple[str, int]]:
    """(heading, non-empty line count) of each `#` or `##` section; text before the first heading is `(top)`."""
    sections: list[list] = [["(top)", 0]]
    for line in text.split("\n"):
        heading = re.match(r"#{1,2}\s+(.*)", line)
        if heading:
            sections.append([heading[1].strip(), 0])
        elif line.strip() and not line.strip().startswith("<!--"):
            sections[-1][1] += 1
    return [(heading, size) for heading, size in sections if size or heading != "(top)"]


def render_claude_fragment(root: Path, agents_path: str, permission_profile: str | None) -> str:
    """The managed block's expected text, rendered by setup's own `render_fragment` from this script's checkout."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "setup" / "shared"))
    try:
        from agent_context_setup.adapters import PERMISSION_PROFILE_PLACEHOLDER, active_permission_profile, render_fragment
    finally:
        sys.path.pop(0)
    text = read_text(root, CLAUDE_FRAGMENT)
    if PERMISSION_PROFILE_PLACEHOLDER in text and permission_profile is None:
        permission_profile = active_permission_profile(str(root))
    return render_fragment(text, str(root), agents_path, permission_profile=permission_profile)


def same_value(expected: object, actual: object) -> bool:
    if isinstance(expected, str) and isinstance(actual, str):
        return expected.replace("\\", "/").casefold() == actual.replace("\\", "/").casefold()
    if isinstance(expected, list) and isinstance(actual, list):
        return all(any(same_value(item, other) for other in actual) for item in expected)
    if isinstance(expected, dict) and isinstance(actual, dict):
        return all(key in actual and same_value(value, actual[key]) for key, value in expected.items())
    return expected == actual


def same_keys(expected: object, actual: object) -> bool:
    """A whole object leaf (a marketplace entry or an empty object) holds exactly the fragment's keys, at every depth."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        return set(expected) == set(actual) and all(same_keys(value, actual[key]) for key, value in expected.items())
    return True


def leaves(data: dict, prefix: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], object]]:
    """Fragment leaves as setup owns them: nested objects are walked; scalars, arrays, empty objects and marketplace entries are whole."""
    found = []
    for key, value in data.items():
        if isinstance(value, dict) and value and prefix != ("extraKnownMarketplaces",):
            found.extend(leaves(value, prefix + (key,)))
        else:
            found.append((prefix + (key,), value))
    return found


def resolve_placeholders(value: object, root: Path) -> object:
    if isinstance(value, str):
        return value.replace("{{repositoryPath}}", str(root))
    if isinstance(value, list):
        return [resolve_placeholders(item, root) for item in value]
    if isinstance(value, dict):
        return {key: resolve_placeholders(item, root) for key, item in value.items()}
    return value


def settings_findings(root: Path, claude_home: Path) -> list[dict]:
    target = claude_home / "settings.json"
    try:
        fragment = resolve_placeholders(json.loads(read_text(root, SETTINGS_FRAGMENT)), root)
        settings = json.loads(target.read_text(encoding="utf-8")) if target.is_file() else {}
    except (OSError, json.JSONDecodeError) as error:
        raise DriftError(f"cannot read the Claude settings: {error}") from error
    findings = []
    for path, expected in leaves(fragment):
        actual: object = settings
        for key in path:
            actual = actual.get(key) if isinstance(actual, dict) else None
        if actual is None or not same_value(expected, actual) or not same_keys(expected, actual):
            pointer = "/" + "/".join(path)
            findings.append({"kind": "settings-drift", "id": f"settings.json|{pointer}", "locations": [str(target)], "detail": f"{pointer} differs from the fragment"})
    for key in sorted(set(settings) - set(fragment) - MANAGED_ELSEWHERE):
        findings.append({"kind": "settings-unmanaged", "id": f"settings.json|/{key}", "locations": [str(target)]})
    for key in sorted(set(settings.get("env") or {}) - set(fragment.get("env") or {})):
        findings.append({"kind": "settings-unmanaged", "id": f"settings.json|/env/{key}", "locations": [str(target)]})
    models = settings.get("modelSettings")
    for model, values in sorted(models.items()) if isinstance(models, dict) else []:
        for key in sorted(set(values) & set(fragment)) if isinstance(values, dict) else []:
            findings.append({
                "kind": "settings-shadowed",
                "id": f"settings.json|/modelSettings/{model}/{key}",
                "locations": [str(target)],
                "detail": f"{model} uses {values[key]!r} instead of the fragment's top-level {key}",
            })
    return findings


def backup_findings(claude_home: Path, now: float) -> list[dict]:
    groups: dict[str, list[float]] = defaultdict(list)
    if claude_home.is_dir():
        for entry in claude_home.iterdir():
            match = BACKUP_NAME.match(entry.name)
            if match and entry.is_file():
                groups[match["base"]].append(entry.stat().st_mtime)
    return [
        {
            "kind": "backups",
            "id": f"{base}.backup-*",
            "locations": [str(claude_home)],
            "count": len(stamps),
            "oldestDays": int((now - min(stamps)) // DAY),
        }
        for base, stamps in sorted(groups.items())
    ]


def first_call_context(path: Path) -> int | None:
    """Input tokens of a transcript's first main-thread model call: everything loaded before the first answer."""
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict) or event.get("type") != "assistant" or event.get("isSidechain"):
                    continue
                message = event.get("message") if isinstance(event.get("message"), dict) else {}
                usage = message.get("usage")
                if message.get("model") == SYNTHETIC_MODEL or not isinstance(usage, dict):
                    continue
                return sum(int(usage.get(field) or 0) for field in CONTEXT_FIELDS)
    except OSError:
        return None
    return None


def startup_context(claude_home: Path, now: float) -> dict:
    """Median first-call context of the main session transcripts changed in the last seven days."""
    values = []
    projects = claude_home / "projects"
    for path in sorted(projects.glob("*/*.jsonl")) if projects.is_dir() else []:
        if TEMPORARY_PROJECT.search(path.parent.name) or now - path.stat().st_mtime > STARTUP_WINDOW_DAYS * DAY:
            continue
        value = first_call_context(path)
        if value:
            values.append(value)
    values.sort()
    median = None
    if values:
        middle = len(values) // 2
        median = values[middle] if len(values) % 2 else round((values[middle - 1] + values[middle]) / 2)
    return {"windowDays": STARTUP_WINDOW_DAYS, "sessions": len(values), "medianTokens": median}


def record_history(path: Path, metric: dict, now: float) -> dict:
    """Store today's startup metric in the history file and return the metric with the latest earlier value."""
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    try:
        document = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"schemaVersion": 1, "entries": []}
    except (OSError, json.JSONDecodeError) as error:
        raise DriftError(f"cannot read the history {path}: {error}") from error
    entries = [entry for entry in document.get("entries", []) if isinstance(entry, dict) and entry.get("date") != today]
    earlier = [entry for entry in entries if str(entry.get("date")) < today]
    previous = max(earlier, key=lambda entry: entry["date"]) if earlier else None
    entries.append({"date": today, "medianTokens": metric["medianTokens"], "sessions": metric["sessions"]})
    entries.sort(key=lambda entry: entry["date"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schemaVersion": 1, "entries": entries[-HISTORY_ENTRIES:]}, indent=2) + "\n", encoding="utf-8")
    result = dict(metric)
    if previous:
        result["previous"] = previous
        if metric["medianTokens"] is not None and previous.get("medianTokens") is not None:
            result["deltaTokens"] = metric["medianTokens"] - previous["medianTokens"]
    return result


def scan_local(
    root: Path,
    claude_home: Path,
    agents_path: Path,
    allowlist: Path,
    now: float,
    permission_profile: str | None = None,
    history: Path | None = None,
) -> dict:
    files = git_files(root)
    units = rule_units(root, corpus_paths(files))
    findings = (
        claude_md_findings(root, claude_home, str(agents_path), permission_profile)
        + settings_findings(root, claude_home)
        + memory_findings(claude_home, units)
        + backup_findings(claude_home, now)
    )
    findings = apply_allowlist(findings, load_allowlist(allowlist), str(allowlist))
    metric = startup_context(claude_home, now)
    if history is not None:
        metric = record_history(history, metric, now)
    extra = {"claudeHome": str(claude_home), "allowlist": str(allowlist), "metrics": {"startupContext": metric}}
    return build_report("local", findings, extra)


def markdown_summary(report: dict) -> str:
    lines = [
        f"## Instruction drift ({report['mode']})",
        "",
        f"{report['errorCount']} errors, {report['warningCount']} warnings.",
        "",
    ]
    if report["counts"]:
        lines += ["| Kind | Count |", "| --- | --- |"]
        lines += [f"| `{kind}` | {count} |" for kind, count in report["counts"].items()]
    startup = report.get("metrics", {}).get("startupContext")
    if startup:
        change = f", {startup['deltaTokens']:+} since {startup['previous']['date']}" if "deltaTokens" in startup else ""
        lines += ["", f"Startup context: median {startup['medianTokens']} tokens over {startup['sessions']} sessions{change}."]
    errors = [finding for finding in report["findings"] if finding["kind"] in ERROR_KINDS]
    if errors:
        lines += ["", "Errors:", ""]
        lines += [f"- `{finding['kind']}` {', '.join(finding['locations'])}: `{finding.get('reference') or finding.get('detail') or finding['id']}`" for finding in errors[:50]]
    return "\n".join(lines) + "\n"


def write_outputs(report: dict, output: str | None, markdown: str | None) -> None:
    text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if output:
        Path(output).write_text(text, encoding="utf-8")
        print(json.dumps({key: report[key] for key in ("mode", "errorCount", "warningCount", "counts", "metrics") if key in report}))
    else:
        sys.stdout.write(text)
    if markdown:
        with open(markdown, "a", encoding="utf-8") as handle:
            handle.write(markdown_summary(report))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("repo", "local"):
        command = commands.add_parser(name)
        command.add_argument("--root", default=str(Path(__file__).resolve().parent.parent), help="Agent Context checkout")
        command.add_argument("--output", help="Write the JSON report here and print only its counts")
        command.add_argument("--markdown", help="Append a Markdown summary to this file, such as $GITHUB_STEP_SUMMARY")
    local = commands.choices["local"]
    local.add_argument("--claude-home", default=str(Path.home() / ".claude"))
    local.add_argument("--agents-path", default=str(Path.home() / ".agents"))
    local.add_argument("--allowlist", help=f"Default: <agents path>/{LOCAL_ALLOWLIST_NAME}")
    local.add_argument("--history", help="Record the startup-context metric in this JSON file and report the previous value")
    args = parser.parse_args(argv)
    root = Path(args.root).expanduser().resolve()
    try:
        if args.command == "repo":
            report = scan_repository(root)
        else:
            # A shell that leaves `~` unexpanded, such as Windows PowerShell, would otherwise make these
            # paths relative to the run's folder, a checkout.
            agents_path = Path(args.agents_path).expanduser()
            allowlist = Path(args.allowlist).expanduser() if args.allowlist else agents_path / LOCAL_ALLOWLIST_NAME
            history = Path(args.history).expanduser() if args.history else None
            claude_home = Path(args.claude_home).expanduser()
            report = scan_local(root, claude_home, agents_path, allowlist, time.time(), history=history)
    except (DriftError, OSError) as error:
        print(f"instruction_drift: {error}", file=sys.stderr)
        return 2
    write_outputs(report, args.output, args.markdown)
    return 1 if report["errorCount"] else 0


if __name__ == "__main__":
    sys.exit(main())
