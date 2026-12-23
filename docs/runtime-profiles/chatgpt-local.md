# `chatgpt-local` runtime profile

Only when this ChatGPT execution has verified access to the configured Agent Context checkout, the target checkout or worktree, and local commands (verify identity, path, branch, HEAD, status, tools, permissions here); a desktop client name, a local file attachment, or another task's local executor is insufficient. Otherwise no ChatGPT profile applies. Shared local-agent baseline, with `--runtime-profile chatgpt-local`:

- Never use connector repository-file reads or writes; integrations may supply live metadata. Local Git only when verified here.
- Outside `wbl-org/agent-context`, commits and publication follow the [permission profile's rule](../permission-profiles.md#commits-reviews-and-follow-ups), through local Git only, never an integration. Codex's bootstrap and config do not apply.
- **Jira mutation:** read-only. **Lifecycle mode:** `local-agent-handoff`.
- Before first skill use per task, verify the shared `.agents/skills` installation against the fetched upstream SHA as [the Codex freshness contract](../../setup/codex-local/README.md#mandatory-task-start-skill-check) defines (not its native-instruction check). The installer does not install a ChatGPT-native instruction adapter; never infer Skill library discovery from it. Unreadable skills: report unavailable; never download an archive or use an older plugin copy.
