#!/usr/bin/env python3
"""Validate an Agent Skill folder for portable ChatGPT packaging.

Usage:
  quick_validate.py <skill-directory> [<skill-directory> ...] [--json]
  quick_validate.py --manifest <repository>/.agents/manifest.yaml [--json]

`--manifest` validates every skill the manifest and its `skill_manifests` extensions declare, with
paths relative to the repository that holds the manifest's `.agents` directory. `--json` prints one
result per skill with its errors and warnings.

Exit codes: 0 when every skill is valid, 1 when one is not, 2 when the arguments or the manifest
cannot be used.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

import yaml

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
RESERVED_NAME_WORDS = ("anthropic", "claude")
FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.DOTALL)
BRAND_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
ALLOWED_FRONTMATTER = {
    "name",
    "description",
    "license",
    "compatibility",
    "metadata",
    "allowed-tools",
}
OPENAI_TOP_LEVEL_KEYS = {"interface", "dependencies", "policy"}
OPENAI_INTERFACE_KEYS = {
    "display_name",
    "short_description",
    "icon_small",
    "icon_large",
    "brand_color",
    "default_prompt",
}
OPENAI_DEPENDENCY_TOOL_KEYS = {
    "type",
    "value",
    "description",
    "transport",
    "url",
}
OPENAI_POLICY_KEYS = {"products", "allow_implicit_invocation"}
TEMP_FILE_NAMES = {
    ".DS_Store",
    "Thumbs.db",
}
TEMP_SUFFIXES = {".pyc", ".pyo", ".tmp", ".bak", ".swp", ".swo"}
PLACEHOLDER_PATTERNS = (
    re.compile(r"\bTODO\b", re.IGNORECASE),
    re.compile(r"replace (this|or delete)", re.IGNORECASE),
    re.compile(r"notimplementederror", re.IGNORECASE),
)
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
INLINE_PATH_RE = re.compile(r"`((?:scripts|references|assets|agents)/[^`\s]+)`")
BARE_REFERENCE_RE = re.compile(r"`([A-Za-z0-9_.-]+\.md)`")
CONTENTS_HEADING = "## Contents"
CONTENTS_LINE_THRESHOLD = 100
SKILL_MD_MAX_BYTES = 20000


def is_link(path: Path) -> bool:
    """A symbolic link or a Windows junction; `Path.is_symlink()` is false for a junction."""
    if path.is_symlink():
        return True
    try:
        return getattr(os.lstat(path), "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
    except OSError:
        return False


def walk_files(root: Path) -> list[Path]:
    """Every file and link under `root`, without entering a link, so nothing outside it is listed."""
    found: list[Path] = []
    pending = [root]
    while pending:
        folder = pending.pop()
        for path in sorted(folder.iterdir()):
            if is_link(path) or path.is_file():
                found.append(path)
            elif path.is_dir():
                pending.append(path)
    return sorted(found)


def _is_temp(path: Path) -> bool:
    return (
        path.name in TEMP_FILE_NAMES
        or path.name.endswith("~")
        or path.suffix.lower() in TEMP_SUFFIXES
        or "__pycache__" in path.parts
    )


def _ignored_bytecode(root: Path, files: list[Path], repository: Path | None) -> set[Path]:
    """The bytecode caches under `root` that `repository`, a checkout the caller trusts, ignores. Git never runs
    inside the skill folder, whose own files could configure it."""
    if repository is None or not root.is_relative_to(repository.resolve()):
        return set()
    caches = {
        path.relative_to(repository.resolve()).as_posix(): path
        for path in files
        if "__pycache__" in path.parts and path.suffix.lower() in {".pyc", ".pyo"}
    }
    if not caches:
        return set()
    try:
        done = subprocess.run(
            ["git", "check-ignore", "-z", "--stdin"], cwd=repository, input="\0".join(caches).encode("utf-8"),
            capture_output=True, check=False,
        )
    except OSError:
        return set()
    return {caches[name] for name in done.stdout.decode("utf-8", "replace").split("\0") if name in caches}


def _local_references(skill_md: str) -> Iterable[str]:
    for target in MARKDOWN_LINK_RE.findall(skill_md):
        target = target.strip().split("#", 1)[0]
        if target and not re.match(r"^[a-z][a-z0-9+.-]*:", target, re.IGNORECASE):
            yield target
    for target in INLINE_PATH_RE.findall(skill_md):
        yield target.rstrip(".,;:)")


def _load_yaml(path: Path, errors: list[str]) -> object | None:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        errors.append(f"Cannot parse YAML file {path.relative_to(path.parents[1])}: {exc}")
        return None


def _non_empty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _validate_asset_path(root: Path, value: object, label: str, errors: list[str]) -> None:
    if not _non_empty_string(value):
        errors.append(f"{label} must be a non-empty relative path.")
        return
    relative = Path(str(value))
    if relative.is_absolute() or ".." in relative.parts:
        errors.append(f"{label} must stay inside the skill directory.")
        return
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        errors.append(f"{label} escapes the skill directory: {value}")
        return
    if not candidate.is_file():
        errors.append(f"Referenced icon does not exist: {value}")


def _validate_openai_yaml(
    root: Path,
    openai_yaml: Path,
    skill_name: str | None,
    errors: list[str],
    warnings: list[str],
) -> None:
    config = _load_yaml(openai_yaml, errors)
    if not isinstance(config, dict):
        if config is not None:
            errors.append("agents/openai.yaml must contain a top-level mapping.")
        return

    unknown_top = sorted(set(config) - OPENAI_TOP_LEVEL_KEYS)
    if unknown_top:
        warnings.append(
            "Unrecognized agents/openai.yaml top-level field(s): " + ", ".join(unknown_top)
        )

    interface = config.get("interface")
    if not isinstance(interface, dict):
        errors.append("agents/openai.yaml must contain an 'interface' mapping.")
        return

    unknown_interface = sorted(set(interface) - OPENAI_INTERFACE_KEYS)
    if unknown_interface:
        warnings.append(
            "Unrecognized interface field(s): " + ", ".join(unknown_interface)
        )

    display_name = interface.get("display_name")
    if not _non_empty_string(display_name):
        errors.append("agents/openai.yaml requires interface.display_name.")

    short_description = interface.get("short_description")
    if short_description is not None:
        if not _non_empty_string(short_description):
            errors.append("interface.short_description must be a non-empty string when present.")
        else:
            length = len(short_description.strip())
            if not 25 <= length <= 64:
                errors.append(
                    "interface.short_description must be 25-64 characters "
                    f"(got {length})."
                )

    for icon_key in ("icon_small", "icon_large"):
        icon = interface.get(icon_key)
        if icon is not None:
            _validate_asset_path(root, icon, f"interface.{icon_key}", errors)

    brand_color = interface.get("brand_color")
    if brand_color is not None:
        if not _non_empty_string(brand_color) or not BRAND_COLOR_RE.fullmatch(
            brand_color.strip()
        ):
            errors.append("interface.brand_color must use #RRGGBB hexadecimal format.")

    default_prompt = interface.get("default_prompt")
    if default_prompt is not None:
        if not _non_empty_string(default_prompt):
            errors.append("interface.default_prompt must be a non-empty string when present.")
        elif skill_name and f"${skill_name}" not in default_prompt:
            errors.append(
                "interface.default_prompt must explicitly mention the skill as "
                f"${skill_name}."
            )

    dependencies = config.get("dependencies")
    if dependencies is not None:
        if not isinstance(dependencies, dict):
            errors.append("agents/openai.yaml dependencies must be a mapping when present.")
        else:
            tools = dependencies.get("tools")
            if not isinstance(tools, list) or not tools:
                errors.append("dependencies.tools must be a non-empty list when dependencies is present.")
            else:
                for index, tool in enumerate(tools):
                    label = f"dependencies.tools[{index}]"
                    if not isinstance(tool, dict):
                        errors.append(f"{label} must be a mapping.")
                        continue
                    unknown_tool = sorted(set(tool) - OPENAI_DEPENDENCY_TOOL_KEYS)
                    if unknown_tool:
                        warnings.append(
                            f"Unrecognized {label} field(s): " + ", ".join(unknown_tool)
                        )
                    if tool.get("type") != "mcp":
                        errors.append(f"{label}.type must be 'mcp'.")
                    for key in ("value", "description"):
                        if not _non_empty_string(tool.get(key)):
                            errors.append(f"{label}.{key} must be a non-empty string.")
                    for key in ("transport", "url"):
                        value = tool.get(key)
                        if value is not None and not _non_empty_string(value):
                            errors.append(f"{label}.{key} must be a non-empty string when present.")
                    url = tool.get("url")
                    if _non_empty_string(url):
                        parsed = urlparse(url)
                        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                            errors.append(f"{label}.url must be an absolute HTTP(S) URL.")

    policy = config.get("policy")
    if policy is not None:
        if not isinstance(policy, dict):
            errors.append("agents/openai.yaml policy must be a mapping when present.")
        else:
            unknown_policy = sorted(set(policy) - OPENAI_POLICY_KEYS)
            if unknown_policy:
                warnings.append(
                    "Unrecognized policy field(s): " + ", ".join(unknown_policy)
                )
            allow_implicit = policy.get("allow_implicit_invocation")
            if allow_implicit is not None and not isinstance(allow_implicit, bool):
                errors.append("policy.allow_implicit_invocation must be a boolean when present.")
            products = policy.get("products")
            if products is not None:
                if not isinstance(products, list) or not products:
                    errors.append("policy.products must be a non-empty list when present.")
                elif any(not _non_empty_string(product) for product in products):
                    errors.append("policy.products entries must be non-empty strings.")


def _first_section_heading(lines: list[str]) -> str | None:
    """Return the first second-level heading outside fenced code blocks, or None."""
    fence = None
    for line in lines:
        marker = line.lstrip()[:3]
        if marker in ("```", "~~~"):
            fence = marker if fence is None else (None if marker == fence else fence)
            continue
        if fence is None and line.startswith("## "):
            return line.strip()
    return None


def reference_contents_warnings(root: Path) -> list[str]:
    """Return one warning per reference longer than the threshold that has no contents list."""
    found: list[str] = []
    references_dir = root / "references"
    if not references_dir.is_dir():
        return found
    for path in sorted(references_dir.glob("*.md")):
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if len(lines) > CONTENTS_LINE_THRESHOLD and _first_section_heading(lines) != CONTENTS_HEADING:
            found.append(
                f"{path.relative_to(root).as_posix()} has {len(lines)} lines; start it with a "
                f"'{CONTENTS_HEADING}' list of its sections."
            )
    return found


def _reached_files(root: Path, source: Path) -> set[Path]:
    text = source.read_text(encoding="utf-8", errors="replace")
    targets = [*_local_references(text), *BARE_REFERENCE_RE.findall(text)]
    reached: set[Path] = set()
    for target in targets:
        for start in (source.parent, root, root / "references"):
            try:
                candidate = (start / target).resolve()
                if candidate.is_file():
                    reached.add(candidate)
            except (OSError, ValueError):
                continue
    return reached


def reference_reachability_warnings(root: Path) -> list[str]:
    """Return one warning per reference that neither SKILL.md nor a reference it names points to."""
    references_dir = root / "references"
    if not references_dir.is_dir() or not (root / "SKILL.md").is_file():
        return []
    references = sorted(references_dir.glob("*.md"))
    direct = _reached_files(root, root / "SKILL.md")
    reached = set(direct)
    for guide in sorted(path for path in direct if path.parent == references_dir.resolve()):
        reached |= _reached_files(root, guide)
    return [
        f"{path.relative_to(root).as_posix()} is not reached from SKILL.md or from a reference "
        "it names; link it or remove it."
        for path in references
        if path.resolve() not in reached
    ]


def _message(errors: list[str], warnings: list[str]) -> str:
    if errors:
        return "Validation failed:\n- " + "\n- ".join(errors)
    message = "Skill is valid."
    if warnings:
        message += " Warnings:\n- " + "\n- ".join(warnings)
    return message


def validate_skill(skill_path: str | Path, repository: Path | None = None) -> tuple[bool, str]:
    errors, warnings = check_skill(skill_path, repository)
    return not errors, _message(errors, warnings)


def check_skill(skill_path: str | Path, repository: Path | None = None) -> tuple[list[str], list[str]]:
    """Return the errors and warnings of one skill folder."""
    root = Path(skill_path).resolve()
    errors: list[str] = []
    warnings: list[str] = []

    if not root.exists():
        return [f"Skill folder not found: {root}"], warnings
    if not root.is_dir():
        return [f"Skill path is not a directory: {root}"], warnings

    files = walk_files(root)
    skill_entries = [path for path in files if path.name.lower() == "skill.md"]
    if skill_entries != [root / "SKILL.md"]:
        errors.append("The folder must contain exactly one root SKILL.md entrypoint.")

    ignored = _ignored_bytecode(root, files, repository)
    for path in files:
        if is_link(path):
            errors.append(f"Symlinks and junctions are not allowed in packaged skills: {path.relative_to(root)}")
        if _is_temp(path) and path not in ignored:
            errors.append(f"Temporary or generated file must be removed: {path.relative_to(root)}")

    skill_md_path = root / "SKILL.md"
    if not skill_md_path.is_file():
        errors.append("SKILL.md not found at the skill root.")
        return errors, warnings

    try:
        content = skill_md_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return [*errors, f"Cannot read SKILL.md as UTF-8: {exc}"], warnings

    if content.startswith("\ufeff"):
        errors.append("SKILL.md starts with a UTF-8 byte-order mark; save it as UTF-8 without BOM.")
        content = content[1:]

    match = FRONTMATTER_RE.match(content)
    if not match:
        errors.append("SKILL.md must start with valid YAML frontmatter delimited by --- lines.")
        frontmatter = {}
        body = content
    else:
        body = content[match.end():]
        try:
            frontmatter = yaml.safe_load(match.group(1))
        except yaml.YAMLError as exc:
            errors.append(f"Invalid YAML frontmatter: {exc}")
            frontmatter = {}

    if not isinstance(frontmatter, dict):
        errors.append("Frontmatter must be a YAML mapping.")
        frontmatter = {}

    unexpected = sorted(set(frontmatter) - ALLOWED_FRONTMATTER)
    if unexpected:
        errors.append(
            "Unexpected frontmatter field(s): "
            + ", ".join(unexpected)
            + ". Allowed fields: "
            + ", ".join(sorted(ALLOWED_FRONTMATTER))
        )

    name = frontmatter.get("name")
    normalized_name: str | None = None
    if not isinstance(name, str) or not name.strip():
        errors.append("Frontmatter 'name' must be a non-empty string.")
    else:
        normalized_name = name.strip()
        if len(normalized_name) > 64:
            errors.append(
                f"Name is too long ({len(normalized_name)} characters; maximum 64)."
            )
        if not NAME_RE.fullmatch(normalized_name):
            errors.append("Name must use lowercase letters, digits, and single hyphens only.")
        reserved = [word for word in RESERVED_NAME_WORDS if word in normalized_name]
        if reserved:
            errors.append("Name must not contain the reserved word(s): " + ", ".join(reserved) + ".")
        if normalized_name != root.name:
            errors.append(
                f"Name '{normalized_name}' must match directory name '{root.name}'."
            )

    description = frontmatter.get("description")
    if not isinstance(description, str) or not description.strip():
        errors.append("Frontmatter 'description' must be a non-empty string.")
    elif len(description.strip()) > 1024:
        errors.append(
            f"Description is too long ({len(description.strip())} characters; maximum 1024)."
        )
    elif len(description.strip()) > 400:
        warnings.append(
            f"Description has {len(description.strip())} characters; keep it at most 400."
        )
    if isinstance(description, str) and ("<" in description or ">" in description):
        errors.append("Description must not contain angle brackets (< or >).")

    compatibility = frontmatter.get("compatibility")
    if compatibility is not None:
        if not isinstance(compatibility, str) or not compatibility.strip():
            errors.append("Optional 'compatibility' must be a non-empty string.")
        elif len(compatibility.strip()) > 500:
            errors.append("Compatibility is longer than the 500-character maximum.")

    for key in ("license", "allowed-tools"):
        value = frontmatter.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            errors.append(f"Optional '{key}' must be a non-empty string.")

    metadata = frontmatter.get("metadata")
    if metadata is not None:
        if not isinstance(metadata, dict):
            errors.append("Optional 'metadata' must be a mapping.")
        elif any(not isinstance(k, str) or not isinstance(v, str) for k, v in metadata.items()):
            errors.append("Metadata keys and values must all be strings.")

    if not body.strip():
        errors.append("SKILL.md must contain non-empty Markdown instructions after frontmatter.")
    if len(content.splitlines()) > 500:
        warnings.append("SKILL.md exceeds the recommended 500-line limit.")
    size = len(skill_md_path.read_bytes().replace(b"\r\n", b"\n"))
    if size > SKILL_MD_MAX_BYTES:
        errors.append(
            f"SKILL.md is {size} bytes; the maximum is {SKILL_MD_MAX_BYTES}. Claude Code keeps only the "
            "first 5,000 tokens of an invoked skill after compaction: put the rules that must survive "
            "first and move the tail to references/*.md read at the phase that needs it."
        )

    for pattern in PLACEHOLDER_PATTERNS:
        if pattern.search(content):
            errors.append(f"Unresolved placeholder content matches: {pattern.pattern}")
            break

    openai_yaml = root / "agents" / "openai.yaml"
    if not openai_yaml.is_file():
        errors.append("agents/openai.yaml is required for ChatGPT-facing packages.")
    else:
        _validate_openai_yaml(root, openai_yaml, normalized_name, errors, warnings)

    for relative in sorted(set(_local_references(content))):
        candidate = (root / relative).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            errors.append(f"Reference escapes the skill directory: {relative}")
            continue
        if not candidate.exists():
            errors.append(f"Referenced local file does not exist: {relative}")

    references_dir = root / "references"
    if references_dir.exists():
        for path in walk_files(references_dir):
            if path.parent != references_dir:
                errors.append(
                    "Nested reference files are not allowed; keep references one level deep: "
                    f"{path.relative_to(root)}"
                )
    warnings.extend(reference_contents_warnings(root))
    warnings.extend(reference_reachability_warnings(root))
    return errors, warnings


def _unsafe(relative: str) -> bool:
    normalized = relative.replace("\\", "/").rstrip("/")
    return (
        not normalized
        or normalized.startswith("/")
        or Path(normalized).is_absolute()
        or ":" in normalized
        or any(segment in {"", ".", ".."} for segment in normalized.split("/"))
    )


def _inside(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _manifest_entries(path: Path) -> tuple[list[dict], list[str]]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError(f"Cannot read the manifest {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"The manifest is not a mapping: {path}")
    skills = data.get("skills") or []
    extensions = data.get("skill_manifests") or []
    if not isinstance(skills, list) or not isinstance(extensions, list):
        raise ValueError(f"The manifest skills and skill_manifests must be lists: {path}")
    return skills, [str(pattern) for pattern in extensions]


def manifest_skills(manifest: str | Path) -> list[tuple[str, Path]]:
    """Return the name and folder of every skill a manifest and its extensions declare."""
    path = Path(manifest).resolve()
    root = path.parent.parent
    entries, patterns = _manifest_entries(path)
    for pattern in patterns:
        if _unsafe(pattern):
            raise ValueError(f"Unsafe skill_manifests pattern: {pattern}")
        for extension in sorted(root.glob(pattern.replace("\\", "/").rstrip("/"))):
            if not _inside(root, extension):
                raise ValueError(f"Unsafe skill_manifests pattern: {pattern}")
            extension_entries, _ = _manifest_entries(extension)
            entries.extend(extension_entries)
    skills: list[tuple[str, Path]] = []
    for entry in entries:
        if not isinstance(entry, dict) or not _non_empty_string(entry.get("name")) or not _non_empty_string(entry.get("path")):
            raise ValueError(f"A manifest skill needs a name and a path: {entry}")
        folder = root / entry["path"].replace("\\", "/").rstrip("/")
        if _unsafe(entry["path"]) or not _inside(root, folder):
            raise ValueError(f"Unsafe manifest skill path: {entry['path']}")
        skills.append((entry["name"], folder))
    return skills


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("skills", nargs="*", type=Path, help="skill folders to validate")
    parser.add_argument("--manifest", type=Path, help="validate every skill this manifest declares")
    parser.add_argument("--json", action="store_true", help="print the results as JSON")
    args = parser.parse_args(argv)
    targets = [(path.resolve().name, path) for path in args.skills]
    if args.manifest is not None:
        try:
            targets.extend(manifest_skills(args.manifest))
        except ValueError as exc:
            if args.json:
                print(json.dumps({"valid": False, "error": str(exc)}, indent=2))
            else:
                print(str(exc), file=sys.stderr)
            return 2
    if not targets:
        parser.print_usage(sys.stderr)
        print("quick_validate.py: error: name a skill folder or --manifest", file=sys.stderr)
        return 2

    results = []
    for name, path in targets:
        errors, warnings = check_skill(path)
        results.append({"skill": name, "path": str(path), "valid": not errors, "errors": errors, "warnings": warnings})
    valid = all(result["valid"] for result in results)
    if args.json:
        print(json.dumps({"valid": valid, "skills": results}, indent=2))
    elif len(results) == 1 and args.manifest is None:
        print(_message(results[0]["errors"], results[0]["warnings"]))
    else:
        for result in results:
            print(f"{result['skill']}: {_message(result['errors'], result['warnings'])}")
    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
