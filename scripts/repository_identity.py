#!/usr/bin/env python3
"""Resolve transferred repository names through `.agents/repository-aliases.json`.

A transferred repository keeps its old `<owner>/<repository>` name as an
accepted alias of the canonical new name. Evidence directories stay where they
were: a transfer may name the preserved `evidenceDirectory`, which every alias
and the canonical name map to.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

REGISTRY_PATH = Path(__file__).resolve().parents[1] / ".agents" / "repository-aliases.json"
# A GitHub `<owner>/<repository>` name; match whole values with `fullmatch`.
REPOSITORY_PATTERN = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
AGENT_CONTEXT_REPOSITORY = "wbl-org/agent-context"
# A reader's evidence root: a synchronized snapshot root or a clone of the evidence repository.
LOGS_ROOT_VARIABLE = "AGENT_CONTEXT_LOGS"


@lru_cache(maxsize=None)
def _registry() -> tuple[dict[str, str], dict[str, str], dict[str, list[str]]]:
    data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    canonical, directories, aliases = {}, {}, {}
    for transfer in data["transfers"]:
        target = transfer["to"]
        canonical[transfer["from"].casefold()] = target
        canonical[target.casefold()] = target
        aliases.setdefault(target.casefold(), []).append(transfer["from"])
        if "evidenceDirectory" in transfer:
            directories[target.casefold()] = transfer["evidenceDirectory"]
    return canonical, directories, aliases


def canonical_repository(repository: str) -> str:
    """Return the canonical name of a transferred repository, else `repository` unchanged."""
    return _registry()[0].get(repository.casefold(), repository)


def repository_names(repository: str) -> list[str]:
    """Return the canonical name of `repository` followed by each old name that maps to it."""
    canonical = canonical_repository(repository)
    return [canonical, *_registry()[2].get(canonical.casefold(), [])]


def same_repository(left: str, right: str) -> bool:
    return canonical_repository(left).casefold() == canonical_repository(right).casefold()


def evidence_directory_name(repository: str) -> str:
    """Return the evidence directory of `<owner>/<repository>`, kept stable across transfers."""
    canonical = canonical_repository(repository)
    return _registry()[1].get(canonical.casefold(), canonical.replace("/", "__"))
