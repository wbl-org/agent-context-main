---
name: jira-task-planner
description: "Plans a new Jira task from notes, requirements, or a defect description: searches open Jira tasks for one already covering it and asks for confirmation when one does, then drafts, normalizes, reviews, and records it in Agent Context. Use for any new Jira issue request without an approved creation plan. Planning only, never creates or changes an issue; jira-task-creator files the approved draft."
compatibility: "Requires access to the current Agent Context context; Jira project and example reads require an authorized Atlassian Rovo connection."
---

# Jira Task Planner

## Purpose

Prepare a complete, reviewable Jira task draft and persist its run-scoped task-creation plan in Agent Context. Keep the creation boundary explicit: the companion `jira-task-creator` skill is the only owner allowed to create the Jira issue, and it is not a fallback that this skill may simulate.

## Source of truth

Follow the current Agent Context `docs/development-workflows.md`, `docs/mutation-lifecycle.md` for the stage detail, `docs/workspace-consumption-contract.md`, `.agents/routing.json`, scoped instructions, and development templates from the verified Agent Context context. Use current Jira project and issue-type metadata from authorized Atlassian Rovo reads only when the draft requires it. Keep repository-wide lifecycle rules and project-specific Jira defaults in their owning sources rather than duplicating them here.

## Routing

- Use this skill for a new Jira issue that still needs its project, type, content, acceptance criteria, or creation handoff planned.
- If an existing Jira key is the target, read the existing task with the authorized Jira integration and return proposed update text in chat; do not reinterpret an update as a new issue or mutate Jira outside an explicitly owned, runtime-authorized workflow.
- If a user asks to create an issue but no approved task-creation plan exists, complete this planning workflow first. Hand off only the exact saved plan to `jira-task-creator` after the user explicitly approves creation.
- If `jira-task-creator` is unavailable, stop after producing the plan and report the handoff blocker. Never call another skill or tool to create the issue.

## Inputs and outputs

- Inputs: a request, notes, requirements, reproduction, or specification; the Jira project/cloud when known; optional repository, PR, issue, parent, or linked-task context; and any requested issue-type or field constraints.
- Outputs: the duplicate-check result with any overlapping open task and the user's decision, a normalized Jira task draft, the saved run-scoped `task-creation-plan.md` path and persistence state, the automatic-assignment strategy, approval/handoff state, validation evidence, and blockers.

## Workflow

1. **Resolve.** Classify the request as a new issue, resolve the exact Jira cloud/site and project, and verify that the requested issue type is available. Preserve exact repository, PR, issue, parent, and linked-task identifiers supplied by the user. Ask only for information that cannot be resolved safely; do not invent a project, issue type, Jira key, or assignee.
2. **Read.** Follow the current Agent Context mutation lifecycle and scoped instruction resolver before writing any Agent Context file. When Jira context is required, use only authorized read operations to inspect project and issue-type metadata and a bounded, paginated set of comparable tasks. Reopen exact source issues when their fields materially inform the draft. Treat aggregate results as discovery, not as an unrestricted payload to copy.
3. **Detect duplicates.** Before drafting, search the open Jira tasks (`statusCategory != Done`) in detail for one that already covers the requested content, following [`references/duplicate-detection.md`](references/duplicate-detection.md): several JQL queries on summary, text, components, labels, distinctive identifiers, parent and links, plus a Rovo search when available, then reopen and compare each shortlisted candidate. When a candidate covers or partly overlaps the request, stop and ask the user to confirm how to continue (under `trusted`, major blocker item 2 of Agent Context `docs/permission-profiles.md`: ask it as the one `Bloquantes` question; a delivery stops with `NEEDS_HUMAN_DECISION`), showing its key, summary, type, status, assignee, last update, and the concrete overlap. Continue only with the user's choice; if they choose the existing task, do not save a creation plan.
4. **Draft.** Normalize the summary, description, business or technical context, reproduction when present, scope, acceptance criteria, priority, labels, components, parent, and links. Preserve unknowns as explicit open questions. Set the assignment strategy to `automatic`; do not resolve or persist a manually selected assignee as a creation instruction.
5. **Persist.** Create the canonical run-scoped implementation plan locally as required by the current Agent Context workflow. Then save `task-creation-plan.md` beside that plan using [`references/task-creation-plan.md`](references/task-creation-plan.md); do not perform a second target-resolution pass. Under a local-agent profile, the profile's Agent Context publication rule, named in section 6 of `docs/runtime-profiles/local-agent-workspace.md`, publishes each plan with `evidence_store.py publish` right after it is saved. Never hand-edit `state.json`, invent a target-level singleton plan, or store credentials, unrestricted connector payloads, private screenshots, or raw logs.
6. **Verify.** Reread the exact saved plan, compare it with the normalized draft, confirm the run ID and target path, and revalidate any Jira metadata used for required fields. Run the Agent Context `scripts/check_task_creation_plan.py <task-creation-plan.md>` from the checkout or the verified snapshot; it checks the `plans/<run-id>/` location beside the implementation plan (not that it is the canonical target), the fields, assignment, handoff, and credentials, and exits 1 on any finding. Report the local-uncommitted state separately from remote persistence.
7. **Report and hand off.** Show the proposed task and the saved plan status before creation. Report `Jira write: not performed by design`. Only after explicit approval may the exact plan be handed to `jira-task-creator`. Under the `trusted` permission profile of Agent Context `docs/permission-profiles.md`, a request to create the issue is that approval: save a `ready` plan with both approval fields `approved` and hand it off without asking; a request for a draft only keeps them `pending`. A caller may pass an explicit creation approval that the user gave in the current request before the draft existed, as `task-delivery-controller` does from its intake. Then save a `ready` plan with both approval fields `approved` and do not ask again, except for the duplicate confirmation of step 3, which no prior approval replaces; a plan that cannot be `ready` keeps them `pending`. This skill must not create, edit, assign, transition, link, comment on, or log work against Jira.

## Boundaries

- **Jira writes:** prohibited. Do not invoke or delegate Jira issue creation, editing, assignment, transitions, issue links, worklogs, or comment mutations. Read-only Jira discovery is allowed when it is needed to make the plan accurate.
- **Assignment:** always record `automatic`. Do not ask the user to choose an assignee, call account lookup to manufacture one, or pass a manual assignee override to the future creator. The creator resolves `automatic` as its own Assignment boundary defines (the authenticated current user, never the project default) and verifies the returned assignee.
- **Agent Context:** this skill may persist its run-scoped plan and task-creation artifact under the canonical lifecycle. It must preserve unrelated changes, use current parent/head or blob evidence, and leave final run/state projection and publication to the required maintainer workflow.
- **Application repositories:** out of scope. Route implementation, tests, reviews, CI, and publication to their responsible skills rather than changing source from this planner.
- **Comments:** the development comment policy forbids creating, editing, replying to, deleting, or delegating GitHub or Jira comments. Return any proposed text in chat only.

## Failure recovery

- If the duplicate check cannot run, or a covering candidate awaits a confirmation the user cannot give in this run, save a `blocked` plan listing the candidates or the missing check and do not hand off.
- If Jira reads are unavailable or ambiguous, save a `partial` or `blocked` plan only when Agent Context persistence is available, identify the missing evidence, and do not hand off a creation-ready plan.
- If the Agent Context write fails, return the complete proposed artifact and the exact attempted path without claiming it was saved or synchronized.
- If the plan path or repository head becomes stale, return to the last verified checkpoint, rebuild from current state, and preserve unrelated concurrent work. Do not overwrite another run's plan.
- If the creator skill or its required create capability is unavailable, stop after verification and report that creation remains pending.

## Output contract

Report, in this order:

1. Resolved Jira target and source context.
2. Duplicate check: queries run, open candidates with their overlap, and the user's decision, or no covering task found.
3. Proposed task fields and explicit open questions.
4. `task-creation-plan.md` path, status, and persistence state.
5. Automatic-assignment strategy and approval/handoff state.
6. Validation performed and limitations.
7. Jira mutation status: always `not performed` for this skill.
