# Bug Fixing Risk and Implementation

## Targeted risk passes

Apply only the passes relevant to the defect and changed paths:

- **Contracts and callers:** trace changed parameters, props, API fields, database values, configuration, schemas, and consumers.
- **Asynchronous and state behavior:** check stale captures, ordering, cancellation, retries, duplicate actions, cleanup, and failure paths.
- **Lifecycle and persistence:** check create, edit, delete, undo, redo, save, reload, rollback, idempotence, and physical side effects.
- **Validation and files:** check every input path and treat client-provided filenames, extensions, and MIME types as untrusted unless the repository guarantees them.
- **Database and volume:** check keys, NULL semantics, cardinality, grouping, date boundaries, transactions, retries, migrations, and query scope. Require performance evidence when performance is part of correctness, measured as `docs/mutation-finalization.md` (Validation evidence) in the verified Agent Context root requires.
- **Security and permissions:** check authorization, trust boundaries, data exposure, and unsafe fallback behavior when relevant.

## Implementation rules

- Make the smallest complete change that fixes the verified root cause.
- Include every application file, caller, type, schema, migration, configuration, or generated artifact required for behavioral consistency.
- Follow current repository architecture, naming, localization, formatting, line endings, and code-generation rules.
- When the repository has frontend localization, translate every user-visible string of every page the fix adds, modifies or affects, including strings that predate it, in every maintained language, per `code-quality/frontend-authoring-rules.md` (Frontend string translation).
- Avoid broad refactors, dependency upgrades, lockfile churn, formatting sweeps, and unrelated cleanup.
- Preserve unrelated existing behavior unless the current requirements explicitly change it.
- Prefer targeted edits over full-file rewrites; inspect the final diff for accidental churn.
- Do not leave dependent partial changes that make the branch uncompilable or behaviorally inconsistent.
- When part of the fix is blocked, complete only independent safe changes and identify the exact remaining file and symbol with the verified blocker.
- Perform a focused integration check across changed contracts, callers, state, and persistence paths before completion.
