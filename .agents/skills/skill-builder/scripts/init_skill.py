#!/usr/bin/env python3
"""Initialize a minimal Agent Skill directory."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
BRAND_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
ALLOWED_INTERFACE_KEYS = {
    "display_name",
    "short_description",
    "icon_small",
    "icon_large",
    "brand_color",
    "default_prompt",
}

SKILL_TEMPLATE = """---
name: {skill_name}
description: "TODO: Describe what this skill does and the concrete situations that should trigger it."
---

# {skill_title}

## Purpose

TODO: State the reusable capability in one or two sentences.

## Inputs and outputs

- Inputs: TODO
- Outputs: TODO

## Workflow

1. Resolve the exact input, target, and permitted scope.
2. Read the authoritative sources and only the references needed for this task.
3. Perform the smallest complete supported action.
4. Verify the saved, tested, or rendered result.
5. Report completed work, validation, limitations, and blockers honestly.

## Boundaries

- Capabilities: TODO
- Limitations: TODO
- Write or approval rules: TODO

## Resources

Add and reference files under `scripts/`, `references/`, or `assets/` only when they materially improve reliability, repeatability, or output quality. Delete this section when the skill does not need supporting resources.
"""

SCRIPT_TEMPLATE = '''#!/usr/bin/env python3
"""Deterministic helper for {skill_name}. Replace or delete this file."""


def main() -> int:
    raise NotImplementedError("Implement or delete scripts/main.py before packaging")


if __name__ == "__main__":
    raise SystemExit(main())
'''

REFERENCE_TEMPLATE = """# Workflow Guide

Replace this file with focused guidance that is too detailed for `SKILL.md`, or delete it when no reference is needed.

## Reading table

| Module | Covers | Read |
|---|---|---|
| `TODO.md` | TODO | always |
"""

ASSET_TEMPLATE = """Replace this placeholder with a real template or output asset, or delete it before packaging.
"""


def title_case_skill_name(skill_name: str) -> str:
    return " ".join(word.capitalize() for word in skill_name.split("-"))


def validate_name(skill_name: str) -> str | None:
    if not 1 <= len(skill_name) <= 64:
        return "Skill name must be 1-64 characters."
    if not NAME_RE.fullmatch(skill_name):
        return (
            "Skill name must use lowercase letters, digits, and single hyphens; "
            "it cannot start or end with a hyphen."
        )
    return None


def yaml_quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def generate_short_description(display_name: str) -> str:
    prefix = "Build and package reusable workflows for "
    available = max(1, 64 - len(prefix))
    compact_name = display_name[:available].rstrip() or "Skill"
    return f"{prefix}{compact_name}"


def parse_interface_overrides(raw_overrides: list[str]) -> dict[str, str]:
    overrides: dict[str, str] = {}
    for item in raw_overrides:
        if "=" not in item:
            raise ValueError(f"Invalid --interface value {item!r}; use key=value.")
        key, value = item.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key not in ALLOWED_INTERFACE_KEYS:
            allowed = ", ".join(sorted(ALLOWED_INTERFACE_KEYS))
            raise ValueError(f"Unknown interface field {key!r}. Allowed: {allowed}")
        if not value:
            raise ValueError(f"Interface field {key!r} must not be empty.")
        overrides[key] = value
    return overrides


def render_openai_yaml(skill_name: str, display_name: str, raw_overrides: list[str]) -> str:
    overrides = parse_interface_overrides(raw_overrides)
    resolved_display_name = overrides.get("display_name", display_name)
    short_description = overrides.get(
        "short_description", generate_short_description(resolved_display_name)
    )
    if not 25 <= len(short_description) <= 64:
        raise ValueError(
            "interface.short_description must be 25-64 characters "
            f"(got {len(short_description)})."
        )

    brand_color = overrides.get("brand_color")
    if brand_color is not None and not BRAND_COLOR_RE.fullmatch(brand_color):
        raise ValueError("interface.brand_color must use #RRGGBB hexadecimal format.")

    default_prompt = overrides.get("default_prompt")
    skill_token = f"${skill_name}"
    if default_prompt is not None and skill_token not in default_prompt:
        raise ValueError(
            f"interface.default_prompt must explicitly mention the skill as {skill_token}."
        )

    values = {
        "display_name": resolved_display_name,
        "short_description": short_description,
        "icon_small": overrides.get("icon_small"),
        "icon_large": overrides.get("icon_large"),
        "brand_color": brand_color,
        "default_prompt": default_prompt,
    }
    lines = ["interface:"]
    for key in (
        "display_name",
        "short_description",
        "icon_small",
        "icon_large",
        "brand_color",
        "default_prompt",
    ):
        value = values[key]
        if value is not None:
            lines.append(f"  {key}: {yaml_quote(value)}")
    return "\n".join(lines) + "\n"


def write_text(path: Path, content: str, executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if executable:
        path.chmod(0o755)


def init_skill(
    skill_name: str,
    path: Path,
    *,
    with_scripts: bool = False,
    with_references: bool = False,
    with_assets: bool = False,
    interface_overrides: list[str] | None = None,
) -> Path:
    error = validate_name(skill_name)
    if error:
        raise ValueError(error)

    skill_dir = path.resolve() / skill_name
    if skill_dir.exists():
        raise FileExistsError(f"Skill directory already exists: {skill_dir}")

    title = title_case_skill_name(skill_name)
    skill_dir.mkdir(parents=True)

    try:
        write_text(
            skill_dir / "SKILL.md",
            SKILL_TEMPLATE.format(skill_name=skill_name, skill_title=title),
        )
        write_text(
            skill_dir / "agents" / "openai.yaml",
            render_openai_yaml(skill_name, title, interface_overrides or []),
        )

        if with_scripts:
            write_text(
                skill_dir / "scripts" / "main.py",
                SCRIPT_TEMPLATE.format(skill_name=skill_name),
                executable=True,
            )
        if with_references:
            write_text(skill_dir / "references" / "workflow.md", REFERENCE_TEMPLATE)
        if with_assets:
            write_text(skill_dir / "assets" / "README.txt", ASSET_TEMPLATE)
    except Exception:
        # Avoid leaving a partial initialized skill behind.
        for child in sorted(skill_dir.rglob("*"), reverse=True):
            if child.is_file() or child.is_symlink():
                child.unlink(missing_ok=True)
            elif child.is_dir():
                child.rmdir()
        skill_dir.rmdir()
        raise

    return skill_dir


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("skill_name", help="Lowercase hyphen-case skill name")
    parser.add_argument("--path", required=True, type=Path, help="Parent output directory")
    parser.add_argument("--with-scripts", action="store_true", help="Add scripts/main.py placeholder")
    parser.add_argument("--with-references", action="store_true", help="Add references/workflow.md placeholder")
    parser.add_argument("--with-assets", action="store_true", help="Add assets/README.txt placeholder")
    parser.add_argument(
        "--interface",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help=(
            "Override a supported agents/openai.yaml interface field. "
            "Repeat for multiple fields."
        ),
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        skill_dir = init_skill(
            args.skill_name,
            args.path,
            with_scripts=args.with_scripts,
            with_references=args.with_references,
            with_assets=args.with_assets,
            interface_overrides=args.interface,
        )
    except (ValueError, FileExistsError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Created minimal skill: {skill_dir}")
    print("Complete all TODO fields, add only justified resources, then validate and package.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
