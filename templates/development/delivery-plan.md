# Delivery plan: <concise task title>

## Plan identity
- Run ID: `<run-id>`
- Repository: `<owner>/<repository>`
- Target: `<Jira key, issue, branch, or explicit request>`
- Created at: `<ISO-8601 timestamp>`
- Status: `ready`, `partial`, or `blocked`

`task-delivery-controller` owns this file. It sits next to the implementation plan of the same run and holds what a later session needs to resume the delivery. Keep the sections from Intake to Definition of done stable after completed intake. During the controller's provisional pending-intake pause, use `blocked`, `RUNNING`, current stage `intake`, and the appropriate waiting state; preserve the same run ID and append-only ledger while filling pending decisions on resume. Finalize both plans at intake step 9 before normal delivery. Update Session state in place. Only append to the Stage ledger, and never rewrite a recorded row. Record commits as 12-character abbreviations; full SHAs belong in the run record.

## Intake
- Task source: <Jira key, issue, or the request as the user stated it>
- Acceptance source: <where the acceptance criteria come from>
- Base branch: `<base branch>`
- Work branch: `<branch name, or "named by yeet at publication">`
- Implementation owner: `<task-resolver, bug-fixer, gh-fix-ci, or a unit or E2E test planner and writer>`

## Authorizations
- Publication level: `ready`, `draft`, or `none`
- Granted operations: <what the user authorized at intake, such as commits on the work branch, pushes without force, a draft pull request, its ready-for-review transition, and the test-evidence Jira comment at the final head unless the user opted out>
- Excluded operations: <merge, auto-merge, force-push, history rewrites, and anything else the user excluded>
- Answers recorded at intake: <every question asked once at intake and its answer>

## Bounds
- Correction cycle bound: `5`

## Definition of done
- <Each observable condition the session must prove before it reports SUCCESS.>

## Session state
- Session status: `RUNNING`, `SUCCESS`, `FAILED`, `NEEDS_HUMAN_DECISION`, or `CANCELLED`
- Current stage: `intake`
- Correction cycles used: `0`
- Review iterations started: `0`
- Pull request: `none`
- Instruction fingerprint: `<sha256 fingerprint of the controller's instruction bundle>`
- Waiting for: `nothing`

## Stage ledger
| # | Stage | Owner | Context | Outcome | Evidence | Recorded at |
|---|---|---|---|---|---|---|
