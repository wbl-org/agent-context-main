"""Cross-platform Agent Context local-agent setup.

The package ports `setup/shared/AgentContext.Setup.psm1` to the Python standard
library so that one implementation installs and validates the shared skill
surface on Windows, macOS, and Linux. Every installed skill is an
installer-managed copy that carries `.agent-context-managed.json`; a junction or
symbolic link left by the PowerShell setup is replaced by such a copy without
touching its target.
"""

from __future__ import annotations

STATE_SCHEMA_VERSION = 1
