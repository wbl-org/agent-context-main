"""Check the Codex instruction block without requiring unrelated setup state to be current."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup" / "shared"))

from agent_context_setup.adapters import adapter_map, check_instruction, client_definition
from agent_context_setup.paths import SetupError, normalize, same_path


def native_home(repository: Path, agents: Path, explicit: Path | None) -> Path:
    """Honor the active home, then the installer's recorded adapter, before using the native default."""
    if explicit is not None:
        return Path(normalize(explicit.expanduser()))
    if os.environ.get("CODEX_HOME"):
        return Path(normalize(Path(os.environ["CODEX_HOME"]).expanduser()))
    state_path = agents / "agent-context.setup-state.json"
    if state_path.is_file():
        state = json.loads(state_path.read_text(encoding="utf-8-sig"))
        if not isinstance(state, dict):
            raise SetupError("Setup state must be a JSON object.")
        recorded_repository = state.get("repositoryPath")
        if not isinstance(recorded_repository, str) or not same_path(recorded_repository, repository):
            raise SetupError("Setup state repository path does not match the requested checkout.")
        adapter = adapter_map(state).get("Codex")
        if adapter is not None:
            target = Path(str(adapter.get("path") or ""))
            if not target.is_absolute() or target.name != "AGENTS.md":
                raise SetupError("Recorded Codex instruction path must be an absolute AGENTS.md path.")
            return target.parent
    return Path.home() / ".codex"


def verify(repository: Path, agents: Path, codex_home: Path | None = None) -> dict:
    """Reuse the setup adapter comparison; skill trees and upstream freshness have separate checks."""
    repository, agents = Path(normalize(repository)), Path(normalize(agents))
    home = native_home(repository, agents, codex_home)
    definition = client_definition("Codex", str(repository), str(agents), str(home), "", "")
    error = check_instruction(definition)
    override = home / "AGENTS.override.md"
    warnings = []
    if override.is_file() and override.stat().st_size:
        warnings.append(f"Codex override takes precedence over the managed AGENTS.md bootstrap: {override}")
    return {
        "status": "drift" if error else "match",
        "client": "Codex",
        "path": definition.target_path,
        "errors": [error] if error else [],
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    """Return 0 for a matching block, 2 for drift, and 1 for unreadable inputs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--agents-path", type=Path, default=Path.home() / ".agents")
    parser.add_argument("--codex-home", type=Path)
    args = parser.parse_args(argv)
    try:
        result = verify(args.repository_root, args.agents_path, args.codex_home)
    except (SetupError, OSError, ValueError) as error:
        print(json.dumps({"status": "error", "errors": [str(error)]}))
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "match" else 2


if __name__ == "__main__":
    raise SystemExit(main())
