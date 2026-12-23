# Agent context

Overview and setup: [README](../README.md); checks, releases, layout: [repository reference](../docs/repository-reference.md).

- Resolve scope with `python scripts/resolve_instruction_scope.py --repository-root . --mode <mode> --runtime-profile <profile> --source-repository <owner/repository>` and read every returned path, or, with `--bundle-dir` and `--brief` as the local bootstraps do, the bundle's header and the sections each step needs ([details](../docs/development-workflows.md#instruction-scope-resolution)). An explicit repository wins and never falls back to company context; without one, only a protected scope's single declared default applies, never the last-used repository.
- Maintenance: [instructions](../docs/agent-context-maintenance.md), [skills](skill-maintenance.md), [projections](../docs/repository-projections.md), [test ownership](../docs/test-authoring.md). Routing: `.agents/routing.json`.
- Shared skill scripts and role boundaries: [ownership](shared-skill-implementation.md).
- Live evidence is authoritative; context and memory files are orientation. Revalidate a `repository/*/context.md` that `python scripts/check_repository_context.py` reports stale before relying on it.
- Templates: [plan](../templates/development/implementation-plan.md), [compact receipt](../templates/development/compact-receipt.md), [run](../templates/development/run.json), [state](../templates/development/state.json); never hand-edit a derived state projection.
- Before a development specialist acts, and before any comment, review or Jira mutation: the [comment policy](development-comment-policy.md#mandatory-registry-preflight), whose registry preflight reads [`.agents/manifest.yaml`](manifest.yaml) and fails closed.
- Data that scripts read, loaded on demand before the effect that uses them: [evidence repository](evidence-store.json), [internal-path exclusions](company-internal-paths.txt), [content sync paths](repository-content-sync-paths.txt).
- Privacy and retention: section 12 of [development workflows](../docs/development-workflows.md#12-privacy-and-retention).
