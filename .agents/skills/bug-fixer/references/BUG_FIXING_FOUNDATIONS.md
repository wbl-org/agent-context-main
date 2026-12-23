# Bug Fixing Foundations

## Required sequence

1. Resolve the exact defect target and available evidence.
2. Obtain the verified workspace as step 2 of `SKILL.md` requires.
3. Obtain and revalidate the current implementation plan through `implementation-planner` before source edits.
4. Read applicable repository instructions and inspect the current implementation and evidence.
5. Reproduce the defect when feasible, or trace the failing path and state the reproduction limitation.
6. Identify the most likely root cause.
7. Implement the smallest complete correction.
8. Delegate required regression-test authoring or repair to the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root and run targeted validation.
9. Inspect the final diff, revalidate the target snapshot, and report observed results.

## Specialist handoffs

Do not copy another skill's detailed workflow. Pass the resolved target and verified evidence, invoke the specialist, then consume its verified result.

- Review-centric request: `review-follow-up`.
- CI-centric request: `gh-fix-ci`.
- Test-centric request: the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root.
- Plan persistence or refresh: `implementation-planner`.
- Commit push or PR creation: `yeet`.

## Failure recovery

If this skill's durable instructions cause an avoidable error or unintended stop:

1. identify the failed step, responsible instruction, and last safe checkpoint;
2. invoke `skill-updater` for the smallest durable repair;
3. verify the saved and packaged repair;
4. resume the original task when it remains authorized and safe.

Do not treat denied access, explicit cancellation, unavailable services, safety restrictions, or platform limitations as skill defects unless this skill handled them incorrectly.
