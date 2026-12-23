# Bug Fixing Target and Root Cause

## Snapshot and freshness

Record the current target revision and the identifiers needed to detect newer work, such as head SHA, base, issue update time, CI run, failing test, log timestamp, or reproduction version.

Revalidate the affected snapshot before writing and before final completion. When the target advances or requirements change, inspect the new evidence and repeat only the diagnosis and validation affected by that change.

## Reproduction

- Reproduce the failure with the narrowest repository-native command or interaction when feasible.
- Preserve exact observed behavior, inputs, environment, and error evidence.
- When reproduction is unavailable, trace the code path and clearly identify which conclusions are verified, inferred, or assumed.
- Do not treat a closed issue, resolved comment, changed file, or passing unrelated test as proof that the defect is fixed.

## Root-cause workflow

1. Trace the failing input or event through relevant callers, transformations, state, persistence, and outputs.
2. Compare actual behavior with current requirements and nearby tests.
3. Identify the earliest incorrect decision, state transition, contract violation, or missing guard that explains the observed failure.
4. Check whether the cause affects adjacent paths, repeated execution, failure handling, or persisted state.
5. Prefer the narrowest correction at the root cause rather than masking symptoms downstream. Before accepting a guard, retry, default or swallowed error as the correction, check that the requirements allow the state it handles; when they do not, correct whatever creates that state.
6. Record alternative hypotheses only when evidence remains incomplete; state what would distinguish them.
7. After a second fix built on the same assumption fails the same check, stop editing. State the assumption, run the cheapest check able to disprove it, and base the third fix on that outcome.
