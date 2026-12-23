---
name: jira-task-creator
description: "Creates one new Jira task from an approved Agent Context task-creation plan. Use when the planner's complete issue draft is approved and the user authorizes the creation step; the only skill that may write a new issue under an Agent Context runtime profile. A creation request without an approved plan starts in jira-task-planner."
compatibility: "Requires an authorized Atlassian Rovo connection with Jira issue-create, current-user read, and exact-issue read-back capabilities, plus access to the exact Agent Context task-creation plan."
---

# Jira Task Creator

## Purpose

Create exactly one new Jira issue from the exact, approved, run-scoped artifact produced by `jira-task-planner`. Resolve the authenticated Jira user and assign the issue to that user in the same create operation, then verify the saved issue before reporting success.

This is the sole skill owner of the direct Jira issue-create capability. The planner remains read-only and owns task planning; it is never a fallback for this write.

## Source of truth

Read the current Agent Context instructions, the exact `task-creation-plan.md`, the current authorized Jira connector schema, and current Jira project/issue-type metadata before writing. The task-creation plan is authoritative for requested content, while the live connector schema and Jira metadata are authoritative for supported operations, fields, and required values. Do not create from a chat paraphrase, stale copy, or invented Jira key.

## Routing

- Use this skill only for a new Jira issue whose creation plan is available.
- If the plan is missing, malformed, not `ready`, not explicitly approved in both approval fields, blocked, stale, or owned by another skill, stop before any Jira write and route back to `jira-task-planner`.
- If an existing Jira key is the target, read the existing task with the authorized Jira integration and return proposed update text in chat; never create a duplicate or mutate Jira outside an explicitly owned, runtime-authorized workflow.
- If the required Jira create, authenticated-current-user read, or exact-issue read-back capability is unavailable, stop and report the blocker. Do not substitute a script, REST request, edit call, or manual workaround.

## Inputs and outputs

- Inputs: the exact run-scoped `task-creation-plan.md` path, its matching approval fields, the resolved Jira cloud/site, current metadata required to validate the project, issue type, and fields, and the live authenticated Jira user resolved during preflight.
- Outputs: the created Jira key/id or a precise partial/blocked result, the verified project/type/summary/description/field comparison, confirmation that the created issue is assigned to the authenticated Jira user, the Jira write status, and any remaining blocker. Do not rewrite the planner artifact or persist the resolved account identifier.

## Allowed Jira operations

- The only Jira write this skill may invoke is one issue-create operation exposed by the authorized Atlassian/Jira connector for the approved task. Resolve the runtime-specific operation by capability rather than by a hardcoded internal function name.
- The create capability must accept the resolved cloud/site, project key, issue type, summary, supported planned fields, and an assignee identifier in the same request. It may also accept description, parent, and additional fields.
- Read-only project, issue-type, field-metadata, search, authenticated-current-user, assignable-user, and exact-issue fetch operations are allowed for preflight and verification.
- Resolve the authenticated Jira user from the connector's current-user capability. Use that account identifier only as ephemeral create/verification input; never ask the user to select a person and never persist the account identifier in Agent Context, the package, or the user-visible report.
- Never edit, assign, transition, link, log work, comment on, delete, or otherwise mutate an issue after creation. The global development comment policy remains in force.

## Workflow

1. **Resolve.** Locate the exact `task-creation-plan.md` under the same run-scoped directory as its canonical implementation plan. Confirm the run ID, creation owner `jira-task-creator`, project, issue type, required fields, `Status: ready`, `Approval: approved`, and `Creation approval: approved`. The two approval fields must agree. The Agent Context `scripts/check_task_creation_plan.py <plan> --for-creation` checks these fields except the completeness of the required fields, and the location except that it is the canonical target; any finding blocks the write. Do not independently select another Agent Context target.
2. **Read and revalidate.** Read [`references/workflow.md`](references/workflow.md), current scoped instructions, the live Jira connector schema, and current project/issue-type metadata. Confirm that the resolved create capability supports an assignee identifier in the create request and that the project and type still support the planned fields. Resolve the authenticated Jira user with the connector's current-user read capability and require a stable account identifier. When an assignable-user read capability is available, use it as a preflight guard for the target project. If the plan needs new content or metadata, the current user cannot be resolved, or current evidence proves that user cannot be assigned, stop before creation.
3. **Preview.** Normalize only the approved summary, description, parent when supported, and explicitly planned fields into the create request. Show the exact intended target, field scope, and that assignment will be to the authenticated Jira user; do not expose the account identifier. Treat the two matching approved plan fields as the write approval; do not infer approval from a vague request or an old conversation.
4. **Create once.** Invoke the resolved Jira issue-create capability once with the verified cloud/site, project key, issue type, summary, description, supported parent, supported additional fields, and the authenticated Jira user's account identifier as the assignee. Do not omit the assignee and do not issue a second Jira write.
5. **Verify.** Preserve the returned issue key/id and reread that exact issue with a read-only Jira operation. Compare the project, issue type, summary, Jira-normalized description, explicitly planned fields, and returned assignee with the approved plan and the authenticated user resolved during preflight. Completion requires the created issue to be assigned to that same Jira account. A successful create response without a matching reread is not completion.
6. **Report.** Return the exact issue key/link when available, the resulting assignment state, the fields compared, the one-write evidence, limitations, and blockers. If creation or verification is partial, report the key if one exists and do not retry, edit, assign, or delete automatically.

## Boundaries

- **Creation boundary:** this skill may create one new Jira issue only after the exact planner artifact is ready and both approval fields are approved. It must not create multiple issues from an ambiguous batch or silently split one request.
- **Assignment:** `automatic` means authenticated-current-user assignment. Resolve the current Jira account live, pass that account identifier in the single create request, and verify the saved issue is assigned to that same account. Never fall back to Jira/project-default or `Unassigned` behavior, never guess another user, and never repair assignment after creation.
- **Post-create mutations:** prohibited. No issue edit, assignment repair, transition, issue link, worklog, comment, deletion, or rollback call is allowed.
- **Agent Context:** read the planner artifact but do not replace it or hand-edit `state.json`. The normal run record, state projection, and maintainer handoff belong to the Agent Context lifecycle.
- **Application repositories:** out of scope. This skill does not change source, tests, CI, branches, or pull requests.

## Failure recovery

- If preflight fails, including inability to resolve the authenticated Jira user or proof that the user is not assignable, preserve the exact missing field/capability and stop before the write.
- If the create call returns an error, do not blindly repeat it. If the response is ambiguous, use only read-only evidence to determine whether an issue was accepted before considering any user-directed next step.
- If a key is returned but reread verification fails, planned fields do not match after Jira normalization, or the assignee is `Unassigned` or a different account than the authenticated Jira user resolved during preflight, report `partial` with the key and mismatch. Never retry creation or issue a repair mutation because verification failed.
- Resume only from the last verified checkpoint with a fresh plan/metadata read and explicit authorization; never reuse a stale success response.

## Output contract

Report in this order:

1. Creation target and exact plan path.
2. Jira issue key/id/link, if returned.
3. Fields verified and confirmation that the Jira-resolved assignee matches the authenticated current user.
4. Jira write status: `performed once`, `not performed`, or `ambiguous`.
5. Validation status: `complete`, `partial`, or `blocked`.
6. Remaining blockers and the next safe action, if any.
