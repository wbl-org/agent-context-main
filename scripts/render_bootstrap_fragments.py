"""Render the checked-in client bootstrap shared blocks from their single source."""

from __future__ import annotations

import argparse
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
COMMON = "setup/shared/bootstrap-common.md"
BEGIN = "<!-- BEGIN GENERATED SHARED BOOTSTRAP -->"
END = "<!-- END GENERATED SHARED BOOTSTRAP -->"
CLIENTS = (
    ("setup/claude-local/CLAUDE.fragment.md", "claude-local", "python"),
    ("setup/codex-local/AGENTS.fragment.md", "codex-local", "python"),
    ("setup/copilot-local/copilot-instructions.md", "copilot-local", "python"),
    ("setup/antigravity-local/GEMINI.fragment.md", "antigravity-local", "{{PYTHON}}"),
)


def expected_fragment(fragment: str, common: str, profile: str, python: str) -> str:
    if fragment.count(BEGIN) != 1 or fragment.count(END) != 1:
        raise ValueError("Expected exactly one generated shared bootstrap block")
    before, _, rest = fragment.partition(BEGIN)
    _, separator, after = rest.partition(END)
    if not separator:
        raise ValueError("Generated shared bootstrap markers are out of order")
    shared = common.replace("{{RUNTIME_PROFILE}}", profile).replace("{{PYTHON_COMMAND}}", python)
    return before + BEGIN + "\n" + shared.rstrip("\n") + "\n" + END + after


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Regenerate the checked-in blocks")
    args = parser.parse_args()
    common = (ROOT / COMMON).read_text(encoding="utf-8")
    stale = []
    for relative, profile, python in CLIENTS:
        path = ROOT / relative
        fragment = path.read_text(encoding="utf-8")
        expected = expected_fragment(fragment, common, profile, python)
        if fragment == expected:
            continue
        if args.write:
            path.write_text(expected, encoding="utf-8", newline="\n")
        else:
            stale.append(relative)
    for relative in stale:
        print(f"Stale shared bootstrap block: {relative}")
    return int(bool(stale))


if __name__ == "__main__":
    raise SystemExit(main())
