# Bug Fixing Tests and Commits

## Test and validation rules

- Follow the repository's documented test requirements, package manager, tooling, and version-specific rules.
- When regression-test creation or repair is required, invoke the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root with the verified workspace, defect reproduction, affected behavior, and implementation context.
- Run the narrowest meaningful validation first: original failing test, focused unit or integration test, type check, lint, build target, SQL check, or manual interaction.
- Expand validation only when repository instructions require it or the change is cross-cutting.
- Validate relevant empty, null, default, failure, repeated, concurrent, and boundary cases when they are part of the defect risk.
- Never claim a check passed unless it actually ran successfully against the current target snapshot.
- State exact dependency, permission, service, database, browser, device, or environment limitations for checks not run.

## Proof of the fix

Every fix keeps evidence that it corrects the reported failure:

- **Logic defect:** a regression test at the lowest layer (unit, then integration, then E2E) that reproduces the defect. Hand the reproduction to the applicable test writer before or with the fix, run the test on the unfixed code and record that it fails for the reported reason, then record that it passes with the fix. A test written only after the fix and never seen failing is not proof.
- **Visual defect** (layout, rendering, styling, a visible state): a before capture on the unfixed code and an after capture of the same view, inputs and viewport with the fix, kept with the run's validation evidence.
- **Exemption:** when neither is feasible (no test harness for the layer, a defect that needs production data or hardware, a fix that only removes dead code), record the exemption and its reason in the final report and the run's validation evidence, with the manual reproduction used instead.
- The final report names the proof: the test and its failing and passing runs, the two captures, or the exemption.

## Commit boundary

- Delegate normal commits to `yeet`. Create a local checkpoint commit only under the explicit controller delegation and authorized level in `SKILL.md` and `docs/permission-profiles.md`; validate the subject using `yeet`'s commit-message contract before committing.
- Follow the current user-wide Git identity instruction and the repository's current commit conventions; do not maintain competing identity or message rules in this skill.
- Create only forward commits on the validated head. Never amend, rebase, reset, squash, force-push, or rewrite existing commits.
- Re-read the target head and inspect the final diff immediately before committing.
- Verify the resulting commit metadata and contents before reporting success.
- Delegate pushing, branch publication, and pull-request creation to `yeet` or the applicable publication workflow.
