# Implementation plan: <concise target title>

## Plan identity
- Run ID: `<run-id>`
- Repository: `<owner>/<repository>`
- Target: `<PR, branch, Jira key, issue, or explicit request>`
- Created at: `<ISO-8601 timestamp>`
- Status: `ready`, `partial`, or `blocked`

## Objective
<Expected user-visible or system behavior and why the change is needed.>

## Stable context
- <Only verified facts expected to remain relevant to the implementation approach.>

Do not store volatile head/base SHAs, Jira update timestamps, complete documentation inventories, review/CI run identifiers, artifact IDs, or transient workspace paths here. Those identities belong to the execution context and final immutable run record.

## Assumptions and open questions
- <Only unresolved items that could materially change implementation. Mark assumptions explicitly.>

## Design classification and checkpoint
- Classification: `new implementation` or `existing-behavior change`
- Design checkpoint: `pending`, `answered`, or `decided`
- Questions asked to the user: <For every plan, record the task-start understanding round asked before source edits: 1-4 questions on goal, scope, success criteria, constraints, and open choices, each with 2-4 options. If authoritative evidence resolves everything, record the restatement-confirmation question under `ask`. Under `trusted`, record `none open: settled by evidence and/or trusted defaults or recorded answers` when nothing is open; if its session round is spent and a material choice remains, record that choice and the profile's pending-intake handoff or missing-answer status instead of asking again.>
- Recorded answers / design decisions: <User answers, the confirmed restatement under `ask` (under `trusted` the answers are the approval and no restatement is asked), plus each decision that constrains implementation and its actual source (verified task/repository evidence, specific trusted policy default, or recorded user answer).>

A new implementation introduces a new feature, behavior, API, workflow, component, schema, data model, integration, or other materially new contract. No plan can be `ready` and implementation cannot begin until its design checkpoint is `answered` or `decided` (evidence, applicable trusted defaults or recorded answers settled every choice, and under `ask` the restatement was confirmed). `not required` is no longer valid for an implementation plan; unresolved material choices still belong above.

## Scope
### In scope
- <Required behavior, paths, symbols, contracts, migrations, or tests.>

### Out of scope
- <Related work intentionally excluded.>

## Affected areas
| Exact file | Current line(s) | Symbol / anchor | Stable evidence | Planned change |
|---|---:|---|---|---|
| `<repository-relative path>` | `<current range(s), e.g. 120-148; or \`new file — no current lines\`>` | `<function, class, section, route, schema, or insertion anchor>` | `<verified behavior>` | `<smallest complete change>` |

For every existing file, use the exact current planning-time line range or ranges from verified source evidence and pair them with a stable symbol/anchor. For a file that does not exist yet, use the exact intended path and `new file — no current lines`; never invent future line numbers. Revalidate these ranges and anchors immediately before source edits and refresh the same run-scoped plan if they no longer identify the intended code.

## Implementation sequence
1. <Ordered, concrete step naming the exact file and current line range/symbol/anchor when verified.>
2. <Next dependency-aware step.>

## Acceptance coverage
| Case | Scenario / precondition | Expected behavior | Implementation location | Planned validation | Why covered | Status |
|---|---|---|---|---|---|---|
| `<case name>` | `<input, state, trigger, boundary, or failure condition>` | `<observable result>` | `<exact file + line range/symbol or new-file path>` | `<test or check>` | `<why this case is necessary for the requirement/risk>` | `covered`, `partial`, or `blocked` |

Cover the normal path plus only materially applicable boundary, error, backward-compatibility, migration, concurrency, security, rollout, or other risk cases. Do not add categories that do not apply.

Meet the senior-engineer acceptance bar of the implementation-planner guide: exact observable expected results, requirement-and-risk traceability, a risk pass scoped to what the change touches, named preserved behavior, and validation (automated, SQL, or a manual flow with its steps and observed result) that would fail on regression.

## Validation strategy
- `<targeted command, test, manual flow, SQL check, browser/device check, or CI evidence expected>`
- State environment or permission dependencies explicitly.

## Risks and safeguards
- `<regression risk>` — `<mitigation, fallback, or rollback>`

## Dependencies and blockers
- `<dependency, access limitation, missing evidence, or none>`

## Completion conditions
- <Observable conditions required before implementation can be reported complete. Each is checkable: every case's named validation passed with evidence, preserved-behavior checks passed, no change outside scope, rollback path stated for a hard-to-reverse change.>
