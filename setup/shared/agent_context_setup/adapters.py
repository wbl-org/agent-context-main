"""Managed client instruction blocks and Antigravity skill discovery.

Each client file holds one managed block between client-qualified markers.
Text outside the block, the file encoding with its byte-order mark, and the
newline style are preserved. Malformed or duplicate markers fail closed before
any change. A generic legacy block is migrated into the client block. The
Copilot file also needs top-level `applyTo: '**'` frontmatter so the
instructions apply everywhere.

Fragments write paths as `{{REPOSITORY_PATH}}` or `{{AGENTS_PATH}}` followed by
`\\` segments. The rendering keeps them on Windows and turns those separators
into `/` elsewhere; `{{PYTHON}}` renders `python` on Windows and `python3`
elsewhere. A new file uses the system newline.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass

from .manifest import sha256_text
from .paths import (
    IS_WINDOWS,
    SetupError,
    assert_no_links_below,
    assert_not_link,
    backup_path,
    default_paths,
    is_link,
    same_path,
    write_bytes_atomic,
)


LEGACY_START = "<!-- BEGIN WBLD4A AGENT-CONTEXT MANAGED BLOCK -->"
LEGACY_END = "<!-- END WBLD4A AGENT-CONTEXT MANAGED BLOCK -->"
CLIENT_ORDER = ("Codex", "Claude", "Copilot", "Antigravity")
_CLIENTS = {
    "Codex": (("setup", "codex-local", "AGENTS.fragment.md"), ("AGENTS.md",), "CODEX"),
    "Claude": (("setup", "claude-local", "CLAUDE.fragment.md"), ("CLAUDE.md",), "CLAUDE"),
    "Copilot": (("setup", "copilot-local", "copilot-instructions.md"), ("instructions", "COPILOT.md.instructions.md"), "COPILOT"),
    "Antigravity": (("setup", "antigravity-local", "GEMINI.fragment.md"), ("GEMINI.md",), "ANTIGRAVITY"),
}
_ENCODINGS = {
    "utf8-bom": ("utf-8", b"\xef\xbb\xbf"),
    "utf16-le": ("utf-16-le", b"\xff\xfe"),
    "utf16-be": ("utf-16-be", b"\xfe\xff"),
    "utf8-no-bom": ("utf-8", b""),
}
PERMISSION_PROFILE_PLACEHOLDER = "{{PERMISSION_PROFILE}}"
_PATH_TAIL = re.compile(r"(\{\{(?:REPOSITORY_PATH|AGENTS_PATH)\}\})((?:\\[^\s`\"'\\]*)+)")
_NEWLINES = re.compile(r"\r\n|\n|\r")
_ACTIVATION_LINE = "applyTo: '**'"


@dataclass
class TextFile:
    exists: bool
    text: str
    encoding: str
    newline: str


@dataclass
class ClientDefinition:
    client: str
    fragment_path: str
    target_path: str
    home: str
    start_marker: str
    end_marker: str
    rendered_fragment: str
    requires_copilot_activation: bool


def default_newline() -> str:
    return "\r\n" if IS_WINDOWS else "\n"


def read_text_file(path: str) -> TextFile:
    """Decode a text file strictly from its byte-order mark, as the PowerShell setup does."""
    if not os.path.isfile(path):
        return TextFile(False, "", "utf8-no-bom", default_newline())
    with open(path, "rb") as handle:
        data = handle.read()
    encoding = "utf8-no-bom"
    for name in ("utf8-bom", "utf16-le", "utf16-be"):
        if data.startswith(_ENCODINGS[name][1]):
            encoding = name
            break
    codec, preamble = _ENCODINGS[encoding]
    try:
        text = data[len(preamble):].decode(codec)
    except UnicodeDecodeError as exc:
        raise SetupError(f"Cannot decode '{path}' as {encoding}: {exc.reason} at byte {exc.start}.") from None
    if "\r\n" in text:
        newline = "\r\n"
    elif "\n" in text:
        newline = "\n"
    else:
        newline = default_newline()
    return TextFile(True, text, encoding, newline)


def encode_text(text: str, encoding: str) -> bytes:
    codec, preamble = _ENCODINGS.get(encoding, _ENCODINGS["utf8-no-bom"])
    return preamble + text.encode(codec)


def active_permission_profile(repository_path: str) -> str:
    """Return the permission profile of the current account from the checkout's registry."""
    from .native_config import PERMISSION_REGISTRY, load_helper

    module = load_helper(repository_path, ("scripts", "permission_profiles.py"), "Permission profiles module")
    try:
        return module.active_profile(module.load_registry(os.path.join(repository_path, *PERMISSION_REGISTRY)))
    except ValueError as exc:
        raise SetupError(str(exc)) from None


def render_fragment(
    text: str,
    repository_path: str,
    agents_path: str,
    windows: bool = IS_WINDOWS,
    permission_profile: str | None = None,
) -> str:
    """Substitute the fragment placeholders; only the fragment's own separators change per system."""
    if PERMISSION_PROFILE_PLACEHOLDER in text:
        if permission_profile is None:
            raise SetupError("The client bootstrap fragment names the permission profile, but none was resolved.")
        text = text.replace(PERMISSION_PROFILE_PLACEHOLDER, permission_profile)
    if not windows:
        text = _PATH_TAIL.sub(lambda match: match.group(1) + match.group(2).replace("\\", "/"), text)
    text = text.replace("{{PYTHON}}", "python" if windows else "python3")
    return text.replace("{{REPOSITORY_PATH}}", repository_path).replace("{{AGENTS_PATH}}", agents_path).strip()


def client_definition(
    client: str,
    repository_path: str,
    agents_path: str,
    codex_home: str,
    claude_home: str,
    copilot_home: str,
    antigravity_home: str | None = None,
) -> ClientDefinition:
    if client not in _CLIENTS:
        raise SetupError(f"Unsupported local client: {client}")
    fragment_parts, target_parts, label = _CLIENTS[client]
    homes = {"Codex": codex_home, "Claude": claude_home, "Copilot": copilot_home}
    home = (antigravity_home or default_paths()["antigravity"]) if client == "Antigravity" else homes[client]
    fragment = os.path.join(repository_path, *fragment_parts)
    if not os.path.isfile(fragment):
        raise SetupError(f"Client bootstrap fragment is missing: {fragment}")
    text = read_text_file(fragment).text
    profile = active_permission_profile(repository_path) if PERMISSION_PROFILE_PLACEHOLDER in text else None
    rendered = render_fragment(text, repository_path, agents_path, permission_profile=profile)
    return ClientDefinition(
        client=client,
        fragment_path=fragment,
        target_path=os.path.join(home, *target_parts),
        home=home,
        start_marker=f"<!-- BEGIN WBLD4A AGENT-CONTEXT {label} MANAGED BLOCK -->",
        end_marker=f"<!-- END WBLD4A AGENT-CONTEXT {label} MANAGED BLOCK -->",
        rendered_fragment=rendered,
        requires_copilot_activation=client == "Copilot",
    )


def add_copilot_activation(text: str, newline: str) -> str:
    """Return the text with top-level `applyTo: '**'` frontmatter, or fail on a conflicting one."""
    opening = re.match(r"---(\r\n|\n|\r)", text)
    if opening is None:
        return "---" + newline + _ACTIVATION_LINE + newline + "---" + newline + newline + text
    opening_newline = opening.group(1)
    body_start = opening.end()
    closing = re.search(r"^(---)[ \t]*(\r\n|\n|\r|$)", text[body_start:], re.MULTILINE)
    if closing is None:
        raise SetupError("Copilot personal instructions contain malformed YAML frontmatter.")
    closing_index = body_start + closing.start()
    frontmatter = text[body_start:closing_index]
    lines = [line for line in re.split(r"[\r\n]", frontmatter) if line]
    apply_lines = [line for line in lines if re.match(r"applyTo\s*:", line, re.IGNORECASE)]
    nested_lines = [line for line in lines if re.match(r"\s+applyTo\s*:", line, re.IGNORECASE)]
    if not apply_lines and nested_lines:
        raise SetupError(
            "Copilot personal instructions contain applyTo only as a nested field; "
            "a top-level globally applicable applyTo is required."
        )
    if len(apply_lines) > 1:
        raise SetupError("Copilot personal instructions contain duplicate applyTo fields.")
    if apply_lines:
        if not re.fullmatch(r"applyTo\s*:\s*(?:\"\*\*\"|'\*\*')\s*", apply_lines[0], re.IGNORECASE):
            raise SetupError(
                "Copilot personal instructions use a restrictive applyTo value. Preserve that file and choose "
                "a separate globally applicable personal instruction file before rerunning setup."
            )
        return text
    if not frontmatter:
        insert = _ACTIVATION_LINE + opening_newline
    else:
        insert = frontmatter.rstrip("\r\n") + opening_newline + _ACTIVATION_LINE + opening_newline
    return text[:body_start] + insert + text[closing_index:]


def managed_block(definition: ClientDefinition, newline: str) -> str:
    fragment = _NEWLINES.sub(lambda _match: newline, definition.rendered_fragment)
    return definition.start_marker + newline + fragment + newline + definition.end_marker


def _block_pattern(start: str, end: str) -> re.Pattern[str]:
    return re.compile(re.escape(start) + ".*?" + re.escape(end), re.DOTALL)


def assert_marker_state(text: str, start: str, end: str, label: str) -> int:
    start_count = text.count(start)
    end_count = text.count(end)
    if start_count != end_count or start_count > 1:
        raise SetupError(f"Malformed or duplicate {label} managed instruction markers.")
    if start_count == 1 and _block_pattern(start, end).search(text) is None:
        raise SetupError(f"Malformed {label} managed instruction block.")
    return start_count


def _assert_target(definition: ClientDefinition) -> None:
    target = definition.target_path
    if os.path.lexists(target) and (is_link(target) or os.path.isdir(target)):
        raise SetupError(f"Client instruction target is not a regular file: {target}")
    assert_no_links_below(target, definition.home, f"{definition.client} instruction target")


def install_instruction(definition: ClientDefinition, preflight_only: bool = False) -> dict[str, str]:
    """Install or refresh the client block; with `preflight_only`, only check that it can be done."""
    _assert_target(definition)
    file = read_text_file(definition.target_path)
    base = add_copilot_activation(file.text, file.newline) if definition.requires_copilot_activation else file.text
    specific = assert_marker_state(base, definition.start_marker, definition.end_marker, definition.client)
    legacy = assert_marker_state(base, LEGACY_START, LEGACY_END, "legacy")
    if legacy and specific:
        raise SetupError(
            f"Both generic legacy and client-qualified managed instruction blocks exist in "
            f"'{definition.target_path}'. Reconcile them manually."
        )

    block = managed_block(definition, file.newline)
    if specific == 1:
        new_text = _block_pattern(definition.start_marker, definition.end_marker).sub(lambda _match: block, base)
    elif legacy == 1:
        new_text = _block_pattern(LEGACY_START, LEGACY_END).sub(lambda _match: block, base)
    elif not base:
        new_text = block + file.newline
    else:
        if base.endswith(file.newline + file.newline):
            separator = ""
        elif base.endswith(file.newline):
            separator = file.newline
        else:
            separator = file.newline + file.newline
        new_text = base + separator + block + file.newline

    if not preflight_only and new_text != file.text:
        if file.exists:
            shutil.copy2(definition.target_path, backup_path(definition.target_path))
        write_bytes_atomic(definition.target_path, encode_text(new_text, file.encoding))
    return {
        "client": definition.client,
        "path": definition.target_path,
        "fragmentSha256": sha256_text(definition.rendered_fragment),
    }


def check_instruction(definition: ClientDefinition) -> str | None:
    """Return the first problem with the installed client block, or None when it is current."""
    if not os.path.isfile(definition.target_path):
        return f"Missing {definition.client} instruction bootstrap: {definition.target_path}"
    try:
        assert_no_links_below(definition.target_path, definition.home, f"{definition.client} instruction target")
        file = read_text_file(definition.target_path)
        if definition.requires_copilot_activation and add_copilot_activation(file.text, file.newline) != file.text:
            return "Copilot personal instructions are missing globally applicable applyTo metadata."
        if assert_marker_state(file.text, LEGACY_START, LEGACY_END, "legacy"):
            return f"Legacy managed instruction block remains beside or instead of the {definition.client} managed block."
        if assert_marker_state(file.text, definition.start_marker, definition.end_marker, definition.client) != 1:
            return f"Missing {definition.client} managed instruction block: {definition.target_path}"
        actual = _block_pattern(definition.start_marker, definition.end_marker).search(file.text)
        if actual is None or actual.group(0) != managed_block(definition, file.newline):
            return f"{definition.client} managed instruction block does not match the current repository fragment."
        return None
    except (SetupError, OSError) as exc:
        return str(exc)


def _antigravity_manifest_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate object keys")
    return result


def _read_antigravity_skills_config(path: str, home: str) -> tuple[TextFile, dict, list]:
    assert_not_link(home, "Antigravity home")
    assert_no_links_below(path, home, "Antigravity skills manifest")
    if os.path.lexists(path) and not os.path.isfile(path):
        raise SetupError(f"Antigravity skills manifest is not a regular file: {path}")
    file = read_text_file(path)
    try:
        document = json.loads(file.text, object_pairs_hook=_antigravity_manifest_object) if file.exists else {}
    except ValueError as exc:
        raise SetupError(f"Invalid Antigravity skills manifest '{path}': {exc}") from exc
    if not isinstance(document, dict) or not isinstance(document.get("entries", []), list):
        raise SetupError(f"Antigravity skills manifest must be an object with an optional entries array: {path}")
    return file, document, document.get("entries", [])


def _has_antigravity_skills_entry(entries: list, home: str, skills: str) -> bool:
    for entry in entries:
        value = entry.get("path") if isinstance(entry, dict) else None
        if isinstance(value, str) and value and same_path(os.path.join(home, value), skills):
            if not entry.get("exclude") and "include_only" not in entry:
                return True
    return False


def install_antigravity_skills_config(home: str, agents_path: str, preflight_only: bool = False) -> None:
    path = os.path.join(home, "skills.json")
    skills = os.path.join(agents_path, "skills")
    file, document, entries = _read_antigravity_skills_config(path, home)
    if preflight_only or _has_antigravity_skills_entry(entries, home, skills):
        return
    document["entries"] = [*entries, {"path": skills}]
    content = json.dumps(document, indent=2, ensure_ascii=False).replace("\n", file.newline) + file.newline
    if file.exists:
        shutil.copy2(path, backup_path(path))
    write_bytes_atomic(path, encode_text(content, file.encoding))


def check_antigravity_skills_config(home: str, agents_path: str) -> str | None:
    path = os.path.join(home, "skills.json")
    skills = os.path.join(agents_path, "skills")
    _, _, entries = _read_antigravity_skills_config(path, home)
    if not _has_antigravity_skills_entry(entries, home, skills):
        return f"Missing unrestricted Antigravity skills entry for '{skills}' in {path}"
    return None


def adapter_map(state: object) -> dict[str, dict[str, object]]:
    """Return the recorded adapters by client, keeping the last record of each client."""
    adapters = state.get("adapters") if isinstance(state, dict) else None
    result: dict[str, dict[str, object]] = {}
    for adapter in adapters if isinstance(adapters, list) else []:
        if isinstance(adapter, dict) and adapter.get("client") in CLIENT_ORDER:
            result[str(adapter["client"])] = adapter
    return result


def adapter_records(adapters: dict[str, dict[str, object]]) -> list[dict[str, str]]:
    records = []
    for client in CLIENT_ORDER:
        adapter = adapters.get(client)
        if adapter is not None:
            records.append(
                {
                    "client": str(adapter.get("client") or client),
                    "path": str(adapter.get("path") or ""),
                    "fragmentSha256": str(adapter.get("fragmentSha256") or ""),
                }
            )
    return records
