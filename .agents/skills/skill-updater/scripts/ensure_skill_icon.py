#!/usr/bin/env python3
"""Ensure managed skills have the canonical assets/icon.svg and OpenAI icon references."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

import yaml

sys.dont_write_bytecode = True

from quick_validate import manifest_skills

CANONICAL_ICON = Path(__file__).resolve().parents[1] / "assets" / "icon.svg"


def _targets(args: argparse.Namespace) -> list[tuple[str, Path]]:
    result: list[tuple[str, Path]] = []
    if args.manifest:
        result.extend(manifest_skills(args.manifest))
    for raw in args.skills:
        path = raw.resolve()
        result.append((path.name, path))
    dedup: dict[str, Path] = {}
    for name, path in result:
        dedup[name] = path
    return sorted(dedup.items(), key=lambda item: item[0].casefold())


def _insert_icon_fields(text: str) -> tuple[str, bool]:
    data = yaml.safe_load(text)
    if not isinstance(data, dict) or not isinstance(data.get("interface"), dict):
        raise ValueError("agents/openai.yaml must contain an interface mapping")
    interface = data["interface"]
    need_small = "icon_small" not in interface
    need_large = "icon_large" not in interface
    if not (need_small or need_large):
        return text, False

    lines = text.splitlines()
    interface_line = next((i for i, line in enumerate(lines) if line.strip() == "interface:"), None)
    if interface_line is None:
        raise ValueError("agents/openai.yaml has no interface section")

    insert_after = interface_line
    for i in range(interface_line + 1, len(lines)):
        line = lines[i]
        if line and not line.startswith((" ", "\t")):
            break
        if line.strip().startswith(("display_name:", "short_description:")):
            insert_after = i

    indent = "  "
    additions: list[str] = []
    if need_small:
        additions.append(f'{indent}icon_small: "assets/icon.svg"')
    if need_large:
        additions.append(f'{indent}icon_large: "assets/icon.svg"')
    lines[insert_after + 1:insert_after + 1] = additions
    suffix = "\n" if text.endswith("\n") else ""
    return "\n".join(lines) + suffix, True


def normalize_skill(name: str, root: Path, *, check: bool = False) -> dict[str, object]:
    changed: list[str] = []
    errors: list[str] = []

    if not root.is_dir():
        return {"skill": name, "changed": [], "errors": [f"Skill folder not found: {root}"]}
    if not CANONICAL_ICON.is_file():
        return {"skill": name, "changed": [], "errors": [f"Canonical icon not found: {CANONICAL_ICON}"]}

    icon = root / "assets" / "icon.svg"
    if not icon.is_file():
        changed.append("assets/icon.svg")
        if not check:
            icon.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(CANONICAL_ICON, icon)

    openai = root / "agents" / "openai.yaml"
    if not openai.is_file():
        errors.append("agents/openai.yaml is required before icon normalization")
    else:
        try:
            original = openai.read_text(encoding="utf-8")
            updated, did_change = _insert_icon_fields(original)
            if did_change:
                changed.append("agents/openai.yaml")
                if not check:
                    openai.write_text(updated, encoding="utf-8")
        except (OSError, UnicodeError, yaml.YAMLError, ValueError) as exc:
            errors.append(str(exc))

    return {"skill": name, "changed": changed, "errors": errors}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("skills", nargs="*", type=Path, help="skill directories")
    parser.add_argument("--manifest", type=Path, help="Agent Context root manifest")
    parser.add_argument("--check", action="store_true", help="report repairs without writing")
    parser.add_argument("--json", action="store_true", help="print JSON")
    args = parser.parse_args()

    targets = _targets(args)
    if not targets:
        parser.error("provide skill directories or --manifest")

    results = [normalize_skill(name, path, check=args.check) for name, path in targets]
    payload = {
        "ok": not any(item["errors"] for item in results),
        "check": args.check,
        "changedSkills": [item["skill"] for item in results if item["changed"]],
        "skills": results,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        for item in results:
            if item["errors"]:
                print(f"{item['skill']}: ERROR: {'; '.join(item['errors'])}")
            elif item["changed"]:
                action = "needs" if args.check else "updated"
                print(f"{item['skill']}: {action} {', '.join(item['changed'])}")
            else:
                print(f"{item['skill']}: up to date")
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
