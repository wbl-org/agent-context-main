# Bug Fixing Proposals and Output

## Proposal fallback

When repository writes are unavailable or the user asks for implementation instructions only:

1. group changes by file in implementation order;
2. identify exact functions, components, procedures, selectors, tests, or configuration keys;
3. provide complete replacement snippets only where they materially improve usability;
4. explain deletions by location and purpose;
5. include targeted validation steps;
6. state which conclusions are verified and which depend on unavailable evidence.

Do not imply that proposed changes were saved, tested, committed, or published.

## CI and review evidence

- Use CI failures and review comments as evidence for the bug diagnosis.
- Route a primarily CI-repair task to `gh-fix-ci`.
- Route a request to verify or implement review feedback to `review-follow-up`.
- Do not mark feedback resolved merely because related files changed.
- Do not mutate comments or review-thread state from this skill.

## Output contract

Report:

- resolved repository, target, and verified workspace;
- implementation-plan path and freshness result supplied by `implementation-planner`, or the exact limitation;
- verified or inferred root cause;
- every changed file and the behavioral change;
- tests and validation actually run, with results;
- checks not run and why;
- commit created only as the permission profile allows, and verified;
- exact residual blockers or risks;
- no claim that comments, PR state, labels, pushes, or publications changed unless another authorized workflow confirmed them.

Use `Bug fixed`, `Bug partially fixed`, or `No repository change made` only when supported by the observed state.
