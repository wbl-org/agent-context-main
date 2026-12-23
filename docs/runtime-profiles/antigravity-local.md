# `antigravity-local` runtime profile

Antigravity setup under [`../../setup/antigravity-local/`](../../setup/antigravity-local/); shared local-agent baseline unless stated.

- Local Git, shell commands, and subagents (`invoke_subagent`) when the workspace exposes them. No other commit, push, or release exception.
- [`setup-antigravity-agent-context.ps1`](../../setup/antigravity-local/setup-antigravity-agent-context.ps1) installs only the managed block in `~/.gemini/config/GEMINI.md` and registers `~/.agents/skills` in `~/.gemini/config/skills.json` while preserving user-owned entries and unrelated `~/.gemini/config/` files.
