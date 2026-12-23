# Development runtime profiles

Decide from verified capabilities (integrations, approvals, skill discovery, tools), never inferred from client names; a more specific verified context or user instruction wins.

## Capability vocabulary

Record only relevant entries, the profile, the mode, and material exceptions:

- Repository file source: `local-checkout`.
- Local Git, native validation: available or not (Git grants no commit right).
- Commit/publication: allowed, disallowed, or delegated.
- Jira mutation: allowed (optionally for named owner skills), read-only, or not applicable.

## Lifecycle mode selection

- `local-agent-handoff`: the maintainer validates local changes and evidence without remote writes; the session's authorized publisher acts afterwards and reports `complete` or `pending` with the cause. The `chatgpt-local`, `codex-local`, `claude-local`, `copilot-local`, and `antigravity-local` profiles map to this mode unless a verified override applies. The `claude-app` profile also maps to this mode.
- `.agents/skills` remains authoritative; adapters add no second skill source.

Machine form: [`.agents/lifecycle.json`](agent-context-maintenance.md#lifecycle-mode-registry). State projection: [canonical run and generated state](mutation-finalization.md#canonical-run-and-generated-state).

## Profiles

[`chatgpt-local`](runtime-profiles/chatgpt-local.md), [`codex-local`](runtime-profiles/codex-local.md), [`claude-local`](runtime-profiles/claude-local.md), [`claude-app`](runtime-profiles/claude-app.md), [`copilot-local`](runtime-profiles/copilot-local.md), [`antigravity-local`](runtime-profiles/antigravity-local.md); non-app local profiles add the [baseline](runtime-profiles/local-agent-baseline.md), all local ones [workspace](runtime-profiles/local-agent-workspace.md).

Never run, call, or adapt the deprecated ChatGPT orchestrator, archived in a private repository.
