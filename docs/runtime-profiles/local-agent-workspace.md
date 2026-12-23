# Local-agent workspace contract

## 1. Agent Context pre-access gate

Use the configured checkout for content. Never download an Agent Context release archive. Verify identity, branch, HEAD, path, and status; never reset, stash, discard, or overwrite unrelated changes. Metadata integrations never serve files or persistence.

## 3. Required local evidence

Record the repository, target ref, HEAD SHA, verified absolute checkout/worktree path, read-only or mutable scope, dirty paths and blockers. The `repository_file_read_source` is `local-checkout`. Record commit/publication permission (`allowed`, `disallowed`, or `delegated`) and the applicable publication rule using the [runtime capability vocabulary](../runtime-profiles.md#capability-vocabulary).

## 4. Repository-file reads

Read and run locally; record status. Apply repository validation files only when scoped to the exact active repository; keep their focused selectors; record a failed or unavailable command's exact limitation, never widen.

## 6. Local-agent mutability

Edit and validate locally. Never commit, push, publish, or write through GitHub unless a verified client override or the active [permission profile](../permission-profiles.md) authorizes that exact action. Remote Agent Context persistence follows the profile's Agent Context publication rule ([`local-agent-baseline.md`](local-agent-baseline.md); for `claude-app`, the commit and publication permission of [`claude-app.md`](claude-app.md)).

## 8. Local-agent persistence

[Shared evidence storage](../evidence-store.md) holds the plan and run paths (`dev_run.py new`/`pending`, `evidence_store.py sync`, `evidence_store.py publish`); the receipt proves only its head.

1. Verify checkout, HEAD, status, scope, project, Jira evidence or exception.
2. Save `plans/<run-id>/implementation-plan.md` before source edits (`local-uncommitted`); [the publication rule](#6-local-agent-mutability) publishes it at once.
3. Edit, validate and prepare `runs/<run-id>.json`; follow the [canonical state projection rule](../mutation-finalization.md#canonical-run-and-generated-state).
4. `agent-context-maintainer` `local-agent-handoff` validates lifecycle, plan/run, projection, retention, changed paths; it never commits, pushes, or releases.
5. Hand off head/dirty evidence, exact paths, validation, concurrency assumptions.
6. [The publication rule](#6-local-agent-mutability) publishes before the final report, which states `complete`, or `pending` with the cause.
7. Publishers revalidate remote head and content before writing, verify exact paths after. Only the release workflow releases.
