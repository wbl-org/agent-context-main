# Codex-only preferences

Codex-only overrides of [`codex-local`](../../../docs/runtime-profiles/codex-local.md); never copy shared rules here.

- For exactly `wbl-org/agent-context`, the baseline's automatic Agent Context publication applies; never use the GitHub integration for file persistence. The [evidence repository](../../../docs/evidence-store.md) is published automatically for `logs/**` only, with its isolated publisher.
- For every repository other than exactly `wbl-org/agent-context`, the [permission profile](../../../docs/permission-profiles.md) decides. Under `ask`, Codex must never create commits or push changes by local Git, the integration, or publication tooling: leave edits uncommitted after validation, still publishing Agent Context changes. Under `trusted`, Codex commits, pushes the task branch, and opens or updates a draft pull request without asking, and refuses merges or base or release branch pushes without prior authorization.
- Agent Context commit/push permission authorizes no manual release or other GitHub metadata mutation.
