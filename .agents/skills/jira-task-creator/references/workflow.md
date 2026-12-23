# Jira creator workflow contract

This reference is the detailed contract for `jira-task-creator`. Keep the entrypoint as the policy router and use this file for field preparation, assignment, verification, and recovery decisions.

## Required plan gate

Read the exact run-scoped `task-creation-plan.md` created by `jira-task-planner`. Before any Jira write, all of these must be true:

- the file is under the canonical Agent Context target and is adjacent to the same run's implementation plan;
- `Status` is `ready`;
- `Approval` is `approved` and `Creation approval` is `approved`; the two approval fields agree;
- `Creation owner` is `jira-task-creator`;
- Jira project, issue type, summary, description, and required fields are complete enough to create without invention;
- `Assignment` says exactly `Strategy: automatic` and `Manual assignee: not permitted`;
- `Jira issue write` is `not performed`;
- no open question or blocker changes the target or required payload.

The Agent Context `scripts/check_task_creation_plan.py <task-creation-plan.md> --for-creation`, run from the checkout (under the ChatGPT profile, from the verified snapshot), checks every condition above except two, which stay manual: that the plan's directory is the run's canonical Agent Context target (the script checks only its `plans/<run-id>/` shape and the adjacent implementation plan), and that the content and required fields are complete, a judgment against current Jira metadata. Require exit 0.

If any condition fails, stop before the create operation and return the exact reason to the planner/user. Do not create a best-effort issue.

## Preflight and field preparation

1. Re-read the current Agent Context instructions and the saved plan.
2. Resolve the authorized Jira connector's current issue-create capability, authenticated-current-user read capability, and exact-issue read-back capability by schema, not by runtime-specific internal function names. Resolve an assignable-user read capability too when the connector provides one.
3. Confirm the Jira cloud/site, project, issue type, and required create fields using current authorized read capabilities.
4. Resolve the authenticated Jira user immediately before creation. Require a stable account identifier. If the current-user response exposes active status and the user is inactive, block before the write.
5. When an assignable-user read capability is available, check the target project and require the authenticated user's account identifier to be present among assignable users. If current evidence proves the user is not assignable, block before creation. Absence of that optional read capability is not itself a blocker when the create operation validates assignee permission.
6. Build the smallest supported request from the plan:
   - cloud/site, project key, and verified issue type;
   - approved summary and normalized description;
   - parent only when the verified issue type supports a parent and the plan contains an exact parent identifier;
   - additional fields only when they are explicitly present in the plan and current metadata confirms they are writable for that issue type;
   - `assignee` set to the authenticated Jira user's account identifier.
7. Do not turn proposed issue links, comments, transitions, or post-create adjustments into extra operations. They are outside this creator's single-write contract.

The resolved create operation must semantically support cloud/site, project key, issue type, summary, optional description, optional parent, explicit additional fields, and an assignee identifier in the same request. If the current connector cannot express the approved request without another Jira write operation, stop before creation.

## Automatic current-user assignment

Automatic assignment is a hard invariant and means assignment to the authenticated Jira user executing the workflow:

- never ask the user to select a person for this creation;
- resolve the caller from the connector's authenticated-current-user capability rather than by display-name/email search;
- use the returned account identifier only as ephemeral preflight, create-request, and read-back comparison data;
- never persist the account identifier in Agent Context, the skill package, immutable run evidence, or the user-visible report;
- pass that account identifier in the single Jira issue-create request;
- never omit the assignee to fall back to project/component defaults and never use a guessed default marker;
- after creation, reread the exact issue and require its assignee account to match the authenticated user resolved during preflight; report only the display identity needed by the user.

`Unassigned` or assignment to another account is a verification mismatch. Report the returned key as `partial` and do not edit, assign, delete, or recreate the issue.

## Single-write and verification sequence

Use this sequence exactly:

1. Display the resolved project, issue type, summary, field scope, and that assignment will be to the authenticated current Jira user; do not display the account identifier.
2. Confirm `Status: ready`, both approved approval fields, the creation owner, `Jira issue write: not performed`, current-user resolution, and capability preflight.
3. Invoke the resolved Jira issue-create operation once with the authenticated Jira user's account identifier as `assignee`.
4. Capture the returned key/id immediately. If no stable identifier is returned, treat the outcome as ambiguous and do not retry blindly.
5. Fetch the exact returned issue with a read-only operation.
6. Compare project, issue type, summary, Jira-normalized description, explicitly planned fields, and the returned assignee account against the authenticated Jira user resolved during preflight. Do not attempt repair.

The create response alone is not sufficient evidence. A matching reread, including current-user assignment, is required for `complete`; a returned key with an unavailable reread, a material planned-field mismatch, `Unassigned`, or another assignee is `partial`. Jira normalization that preserves the approved semantic content is not a mismatch.

## Failure matrix

| Checkpoint | Safe result | Required response |
|---|---|---|
| Plan gate | Missing, stale, blocked, inconsistent, or unapproved plan | `blocked`; no Jira write; return to planner. |
| Capability/metadata preflight | Missing create/current-user/read-back capability, unresolved current user, project/type/required field, or current evidence that the authenticated user is not assignable | `blocked`; no Jira write; preserve the exact blocker. |
| Create response | Explicit error before a key is returned, including assignee rejection | `blocked` or failed; no blind retry. |
| Create response | Timeout or ambiguous response | `ambiguous`; use read-only evidence before any further action. |
| Post-create reread | Key exists but exact reread is unavailable | `partial`; report the key and verification limitation; no repair or retry. |
| Post-create reread | Planned fields materially mismatch | `partial`; report the key and mismatches; no repair or retry. |
| Post-create reread | Assignee is `Unassigned` or does not match the authenticated Jira user resolved during preflight | `partial`; report the key and assignment mismatch; no repair or retry. |
| Post-create reread | Planned fields match and the assignee matches the authenticated Jira user | `complete`; report the verified issue and current-user assignment. |

Never use an issue deletion as rollback. The skill has no rollback mutation.

## Report evidence

Return the exact plan path, Jira key/id/link, project, issue type, summary, field comparison, confirmation that the Jira-resolved assignee matches the authenticated current user, create-call status, reread status, and any mismatch or limitation. Do not include credentials, tokens, raw connector payloads, or account identifiers.
