# Workflow Patterns

Select only the workflow patterns needed by the skill.

## Contents

- Default execution spine
- Sequential workflow
- Conditional routing
- Source-of-truth router
- Capability preflight
- Transactional write workflow
- Artifact verification loop
- Failure-recovery workflow
- Multi-item workflow

## Default execution spine

For most operational skills, use:

1. **Resolve** the exact target, input, mode, and permitted scope.
2. **Read** authoritative instructions, current state, and required references.
3. **Act** with the smallest complete supported operation.
4. **Verify** the saved or rendered result using evidence appropriate to the output.
5. **Report** completed work, validation, limitations, and blockers honestly.

## Sequential workflow

Use when every task follows a stable order:

```markdown
## Workflow

1. Inspect the source file.
2. Build the requested change.
3. Run targeted validation.
4. Reopen and compare the result.
5. Return the final artifact and validation status.
```

## Conditional routing

Use named modes when the work materially differs:

```markdown
## Routing

- Use **read mode** for inspection and explanation. Never mutate external state.
- Use **edit mode** for approved changes. Follow the transaction and verification rules.
- Use **maintenance mode** for durable updates to this skill. Edit the relevant reference module, then reinstall or repackage the complete skill.
```

## Source-of-truth router

For large skills, keep `SKILL.md` compact:

```markdown
## Source of truth

Read `references/GUIDE.md` first and follow its reading table. The routed references are authoritative over chat summaries and general habits.
```

The guide may route to focused one-level-deep modules through a reading table with one row per module: the module, what it covers, and when it is read (`always`, or the condition the module itself states). Do not create deep reference chains.

## Capability preflight

Use for tool, connector, or environment-dependent skills:

```markdown
1. Verify the target identifier and required tool or connector.
2. Confirm authentication and the requested operation are supported.
3. Record returned state needed by later calls.
4. Stop with the exact limitation when the operation is unsupported; do not invent a workaround.
```

## Transactional write workflow

Use when changes are draftable, permanent, destructive, or concurrency-sensitive:

```markdown
1. Fetch current state and version or blob SHA.
2. Start the transaction or prepare the complete replacement.
3. Apply a scoped batch of operations.
4. Show or inspect the preview/diff.
5. Obtain required approval.
6. Commit using the current transaction ID or version.
7. Reread the saved result and compare it with the intended state.
8. Cancel or clean up abandoned drafts.
```

State whether up-front approval covers a known batch and whether a failed commit invalidates the transaction.

## Artifact verification loop

Use for visually or structurally sensitive outputs:

```markdown
1. Create or edit the artifact using the retained source/template.
2. Render or recalculate it.
3. Inspect layout, content, formulas, references, and errors.
4. Correct defects.
5. Re-render and verify before delivery.
```

## Failure-recovery workflow

Use when the skill executes code, mutates state, or delegates fragile steps:

```markdown
1. Identify the failed step, responsible instruction/tool/script, and root cause.
2. Return to the last verified safe checkpoint.
3. Apply the smallest durable correction.
4. Retest and reverify the correction.
5. Resume the original task when it remains authorized and safe.
```

Do not blindly repeat destructive or already completed operations.

## Multi-item workflow

For independent items:

1. Resolve the complete ordered set.
2. Decide whether items can be processed safely in one batch or must be serialized.
3. Preserve per-item status and evidence.
4. Continue through independent safe items when one item is blocked.
5. Report only genuine remaining blockers.

Use serial processing when writes share a versioned target, branch, transaction, or file path.
