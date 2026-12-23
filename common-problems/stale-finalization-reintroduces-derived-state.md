# Stale finalization reintroduces tracked derived state

- Last verified: 2026-11-30
- Context: `wbl-org/agent-context` evidence repository; a tracked `logs/Development/**/state.json` projection reintroduced by a stale persistence candidate
- Occurrences: 1
- Last occurred: 2026-11-30

## Problem
Development-record validation or evidence synchronization refuses a tracked `logs/Development/**/state.json`, even though derived-state mode requires projections to stay outside the persisted tree.

## Cause
A long-running finalizer whose base predates the derived-state activation can finish later with a candidate that still contains a tracked `state.json`. If it does not re-resolve the current governance before persistence, an explicit Git Data tree entry can reintroduce the projection on top of a current parent where it had been removed. `.gitignore` does not prevent an explicit Git object write.

The evidence publisher refuses projection paths, and record validation rejects tracked projections. These guards keep immutable runs as the canonical history.

## Solution
1. Read `.agents/evidence-store.json` in the current governance checkout, resolve the canonical evidence repository, and identify the tracked projection at its current `main` head.
2. Confirm that the immutable `runs/*.json` hold the canonical target history.
3. With authorization for that recovery, remove only the stale tracked projection from the exact current tree and advance `main` non-force. The normal evidence publisher deliberately offers no deletion operation. Synchronize the affected evidence target again after verifying the removal.
4. Do not regenerate or persist repository `state.json`; run `scripts/project_development_state.py` on synchronized immutable runs and write compatibility projections only to an isolated execution directory outside the governance checkout and evidence snapshot.
5. For a finalizer whose base predates a material governance change, discard its stale persistence candidate, re-resolve the current instruction scope, rebuild from the exact current head, and exclude tracked development state before persistence.
6. Keep the evidence publication and tracked-state validation guards enabled; do not bypass them to make synchronization succeed.

## Validation
Evidence-store tests reject projection paths before publication, and development-record tests reject a tracked projection while accepting an untracked derived projection.

## Scope and limits
This recovery applies to tracked development projections reintroduced after derived-state activation, especially across overlapping finalization executions. Isolated untracked projections are expected compatibility outputs. It never justifies deleting immutable run records or disabling concurrency and publication safety checks.
