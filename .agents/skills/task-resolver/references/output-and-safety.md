# Output and safety

## Output contract

Return:

- resolved repository and task target;
- verified workspace and implementation-plan path or exact blocker;
- changed files and concise behavior changes;
- delegated specialist work and its observed result;
- validation commands actually run and their results;
- checks not run and the exact reason;
- remaining blockers, risks, or implementation steps;
- no claim that a commit, push, PR update, review, comment, or metadata mutation occurred unless a delegated workflow directly confirmed it.

Use `Task resolved` only when every required implementation item is complete and the available validation supports completion. Use `Task partially resolved` when a verified required item remains blocked, and identify its exact file, symbol, required change, and blocker.

## Completion checks

For a top-level mutation, execute the [owner closeout checklist](../../../../docs/mutation-finalization.md#owner-closeout-before-the-final-report) before reporting completion, routing publication and review work to their owners and completing stage 8 where applicable. When a parent workflow owns those stages, return the validated handoff to it instead of starting its next stage.

Before reporting completion, confirm that:

- the exact target, verified workspace, and current plan were used;
- applicable repository and task documentation was read;
- specialized defects, review feedback, CI failures, tests, and publication were delegated rather than reimplemented;
- every requested acceptance criterion is implemented or explicitly blocked;
- changed sections and the final diff were inspected;
- repository-specific validation was attempted and reported truthfully;
- the live target was revalidated when it could have changed;
- no unrelated repository or GitHub metadata was modified;
- no planning or logging-only artifact was added to the application repository.

## Failure behavior

When a required capability is unavailable, preserve completed safe work, report the exact limitation, and provide the smallest useful remaining implementation instructions. Do not fabricate repository, task, test, commit, or publication evidence.
