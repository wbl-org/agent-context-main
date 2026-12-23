"""The required user environment variables of `setup/required/environment.json`.

`setup/required/set-user-environment.ps1` asks for them; the validator only
names the ones still unset, as a warning, and never reads or reports a value.
A variable counts as set when this process has it or, on Windows, when the
user scope (`HKCU\\Environment`) holds it, since a client started before the
script ran does not see the new value until it restarts.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable

REGISTRY = os.path.join("setup", "required", "environment.json")
SCRIPT_NAME = "required:env"


def registry_names(repository_path: str) -> list[str]:
    """The variable names the registry lists; none when the checkout has no registry."""
    path = os.path.join(repository_path, REGISTRY)
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8-sig") as handle:
        body = json.load(handle)
    variables = body.get("variables") if isinstance(body, dict) else None
    if not isinstance(variables, list):
        raise ValueError(f"{REGISTRY} has no \"variables\" list.")
    names = [entry.get("name") for entry in variables if isinstance(entry, dict)]
    if len(names) != len(variables) or not all(isinstance(name, str) and name.strip() for name in names):
        raise ValueError(f"{REGISTRY}: every variable needs a name.")
    return names


def user_scope_has(name: str) -> bool:
    """Whether the Windows user environment holds a non-empty `name`; always false elsewhere."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, name)
    except OSError:
        return False
    return bool(str(value).strip())


def missing_variables(repository_path: str, has_user_value: Callable[[str], bool] = user_scope_has) -> list[str]:
    """The registry's variables that neither this process nor the user scope sets."""
    return [name for name in registry_names(repository_path) if not os.environ.get(name, "").strip() and not has_user_value(name)]


def missing_warning(repository_path: str, has_user_value: Callable[[str], bool] = user_scope_has) -> str | None:
    """The validator warning for the unset required variables, or None when all are set."""
    try:
        missing = missing_variables(repository_path, has_user_value)
    except (OSError, ValueError) as exc:
        return f"The required environment variables could not be checked: {exc}"
    if not missing:
        return None
    script = REGISTRY.replace(os.sep, "/").replace("environment.json", "set-user-environment.ps1")
    return f"Required environment variables are not set: {', '.join(missing)}. Run the '{SCRIPT_NAME}' script ({script})."
