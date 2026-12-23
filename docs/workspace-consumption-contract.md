# Workspace Consumption Contract

Local-agent profiles follow the [local workspace contract](runtime-profiles/local-agent-workspace.md#6-local-agent-mutability) for commit/push rights.

## Contexts and evidence

- Each repository is its own context; never merge paths or capabilities. Target: the repository inspected or changed. Reference: Agent Context (the persistent local checkout). One repository fills both only if identity and use match both; keep role names. [Shared evidence storage](evidence-store.md) is a separate context owning `logs/**`; governance snapshots and their legacy logs are not current evidence.
- Never put Agent Context state, protocols, route rules, or logging-only branches in an application repository ([README](../README.md)).
- Mutation pre-planning evidence: `runtime_profile`, `instruction_scope` (mode, route, source repository, fingerprint, files read), `jira` status (`resolved`, `not-applicable`, `agent-context-only-exception`, `blocked`), key, update time, logs read, stages completed. Modes: [workflows](development-workflows.md#2-development-execution-modes); stages: [lifecycle](mutation-lifecycle.md). The local run revalidates fingerprint and live evidence before saving the plan; read-only work invents no mutation evidence.
- Before use verify identity, target, head, path, capabilities, persistence permission, blockers.
- Read repository files from the verified `local-checkout`; metadata integrations do not supply file contents. Review plans: [review workflows](review-workflows.md).

## 9. Downstream handoff

Preserve: target/reference identities, paths, SHAs, kinds, mutability, read source; head SHA; instructions read; profile and material exceptions; plan state (`local-uncommitted`) and publication state (`complete` or `pending` with the cause); blockers.
