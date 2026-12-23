# Review plan: <short review title>

## Plan identity
- Run ID: `<run-id>`
- Repository: `<owner/repository>`
- Target: `<PR, branch, commit range, or review target>`
- Review type: `<review | re-review>`
- Created at: `<ISO-8601 timestamp>`
- Status: `<ready | partial | blocked>`

## Review objective
<What the advisory review must establish. Keep this neutral; do not state an expected verdict.>

## Stable context
- <Verified requirement, repository rule, or durable constraint that shapes review coverage.>
- <Stable target behavior or acceptance requirement.>

## Assumptions and open questions
- <Assumption or unresolved question that affects coverage.>

## Review scope
### In scope
- <Changed area, behavior, contract, or acceptance criterion to inspect.>

### Out of scope
- <Explicitly excluded area and why it is outside the requested range.>

## Review inventory
| Area | Why it requires review | Planned evidence/pass |
|---|---|---|
| `<path, layer, behavior, or contract>` | <risk or requirement> | <neutral review pass/evidence> |

### Regression coverage

Record neutral inspection intent for each material behavior the requested changes can affect, including unchanged consumers. Separate intended differences supported by current requirements from guarantees to preserve. Use the regression analysis pass in `pr-reviewer`'s `references/REVIEW_PASSES.md` to select applicable state, failure, compatibility, and interaction scenarios; do not pre-classify a defect or prescribe a verdict. For a change with no runtime effect, name the affected workflow/contract and the basis for excluding runtime scenarios.

| Affected behavior / consumer | Intended difference | Existing guarantee to preserve | Scenario / precondition | Expected observable result | Evidence to inspect |
|---|---|---|---|---|---|
| <behavior or consumer causally affected by the change> | <verified intended difference, or none> | <requirement or existing contract> | <relevant input, state, action sequence, or failure> | <observable behavior to verify> | <base/current source, test, contract, or execution evidence> |

### End-to-end evidence scope

For each materially changed application behavior, record one representative end-to-end journey and its expected observable result. Group paths that participate in the same behavior; do not create one journey per changed path. A bounded re-review does not rewrite this plan: `pr-reviewer` preserves these rows and records in its coverage report one added journey for a distinct application behavior introduced by later commits within the existing review objective. Start a fresh review plan when the objective or scope changes, and when an older plan has no explicit E2E set. If no changed behavior reaches the running application, record that no journeys are required and state the infrastructure-only basis.

| Application behavior | Representative journey | Expected observable result | Evidence source to inspect |
|---|---|---|---|
| <one row per materially changed application behavior; or the explicit infrastructure-only exemption> | <user actions that exercise this behavior> | <visible or behavioral result> | <test/run evidence source; not a CI status alone> |

## Planned review sequence
1. <Target/task fit and changed-area inventory.>
2. <Per-file and cross-contract inspection.>
3. <Lifecycle, failure, security, data, or UI passes that materially apply.>
4. <Repository-required and risk-driven test evidence inspection.>
5. <Prior-feedback re-evaluation for a re-review, when applicable.>
6. <Final head/task/feedback freshness revalidation.>

## Acceptance coverage
| Requirement | Planned review evidence | Coverage status |
|---|---|---|
| <verified requirement> | <code/test/contract evidence to inspect> | `<covered | partial | blocked>` |

Meet the senior-engineer acceptance bar of the review-planner guide: for each requirement, plan source evidence and test evidence (or the basis of an exemption), inspect whether each relied-on test asserts the result and would fail on regression, and phrase every consumer and failure path of a changed contract as a neutral `inspect whether ...` question. A CI result alone is never test evidence.

## Evidence strategy
- <Repository instructions, source, tests, Jira, prior feedback, CI, runtime, or external primary source needed to establish correctness.>
- <Material limitation that the reviewer must resolve or carry into the verdict gate.>

## Review risks and safeguards
- <Risk of omission, stale evidence, anchoring, or incomplete contract coverage and how the review will guard against it.>

## Dependencies and blockers
- <Dependency, unavailable evidence, or blocker that affects review coverage.>

## Completion conditions
- <Every material changed area and applicable pass is inspected or has an explicit residual limitation.>
- <Acceptance and repository-required test evidence is accounted for.>
- <Current head/task/feedback context is revalidated before verdict/publication.>

## Plan stability
Keep volatile head/base SHAs, Jira timestamps, comment/review/thread/check IDs, CI run identities, artifact IDs, temporary paths, executed findings, severity, verdict, and publication results out of this file. Return those identities as `review_planning_evidence` and let `pr-reviewer` independently revalidate and classify them.
