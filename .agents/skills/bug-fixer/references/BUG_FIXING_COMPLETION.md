# Bug Fixing Completion

## Final quality gate

For a top-level mutation, execute the [owner closeout checklist](../../../../docs/mutation-finalization.md#owner-closeout-before-the-final-report) before reporting completion, including delegated publication, review corrections and stage 8 where applicable. When a parent workflow owns those stages, return the validated handoff to it instead of starting its next stage.

Before reporting completion, confirm that:

- the exact target and current revision were resolved and revalidated;
- a verified workspace was supplied or the configured checkout was verified;
- the current implementation plan was supplied or refreshed through `implementation-planner` before source edits;
- applicable repository instructions and defect evidence were read;
- the root cause is supported by reproduction or clearly labeled reasoning;
- the implementation is the smallest complete correction and contains no unrelated churn;
- the proof of the fix exists: a regression test observed failing before the fix and passing after, before and after captures for a visual defect, or a recorded exemption with its reason;
- required regression-test work was delegated to the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root and integrated when applicable;
- targeted validation ran against the current snapshot, or each unavailable check has an exact limitation;
- changed files and the final diff were inspected;
- existing history was not rewritten;
- no comments, labels, PR state, issue state, repository settings, or unrelated metadata were changed;
- every reported write, test, commit, and result was directly verified;
- unresolved assumptions, risks, and blockers are stated explicitly.
