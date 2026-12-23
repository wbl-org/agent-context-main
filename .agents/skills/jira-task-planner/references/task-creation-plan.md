# Jira task-creation plan artifact

Use this reference when writing the run-scoped `task-creation-plan.md` owned by `jira-task-planner`.

## Path and ownership

- Reuse exactly the `<target-directory>` and `<run-id>` established for the same execution's canonical `implementation-plan.md`; store the artifact at `<target-directory>/plans/<run-id>/task-creation-plan.md`.
- Do not independently resolve a second Agent Context target from a prospective Jira key, PR, branch, or coordination fallback. If the canonical target directory or run ID is unavailable or unverified, stop before persistence and report that blocker.
- Never invent a Jira key or replace a target-level legacy plan.
- The planner owns the artifact. The future `jira-task-creator` reads this exact path; it must not be replaced by a chat paraphrase or an unverified temporary copy.

## Required artifact structure

```markdown
# Jira task-creation plan: <summary>

## Plan identity
- Run ID: `<run-id>`
- Jira project: `<project-key>`
- Issue type: `<verified type>`
- Status: `draft`, `ready`, `partial`, or `blocked`
- Approval: `pending` or `approved`

## Proposed task
- Summary: `<concise summary>`
- Description: `<normalized context and requested behavior>`
- Acceptance criteria:
  - `<observable criterion>`
- Priority: `<value or not specified>`
- Labels/components: `<values or not specified>`
- Parent/links: `<exact identifiers or none>`

## Assignment
- Strategy: `automatic`
- Manual assignee: `not permitted`

## Source context
- User request: `<concise source description>`
- Repository/PR/issue context: `<exact identifiers or none>`
- Jira metadata/examples used: `<concise identifiers and conclusions>`

## Handoff
- Creation owner: `jira-task-creator`
- Creation approval: `<pending or approved>`
- Jira issue write: `not performed`
- Open questions/blockers: `<none or exact items>`
```

## Content rules

- Keep the artifact sufficient for the creator to construct the issue without guessing, while preserving the user's wording where it carries acceptance meaning.
- Separate verified metadata, user-provided requirements, inferred suggestions, and unresolved questions.
- Apply the privacy rule of section 12 of `docs/development-workflows.md` in the verified Agent Context root, and do not store raw comments. Store concise identifiers and conclusions only.
- Do not add an account ID for assignment. `automatic` is the only supported assignment strategy for this pair of skills.
- Record the duplicate check in the existing fields as defined in [`duplicate-detection.md`](duplicate-detection.md#recording); never mark the artifact `ready` while that check did not run or a covering or overlapping open task awaits the user's confirmation.
- Do not mark the artifact `ready` when project/type metadata or required fields remain ambiguous. Use `partial` or `blocked` and state the missing evidence.
- Approval of the plan is not proof that a Jira issue was created. The creator must perform and verify the only permitted issue-create mutation in its own workflow.

## Verification checklist

- The saved file is in the exact run-scoped directory and is reread after persistence.
- Summary, description, and acceptance criteria are complete enough to create without invention.
- Project and issue type are current and supported; required fields are identified.
- Assignment is exactly `automatic`; no manual assignee instruction is present.
- Creation owner is exactly `jira-task-creator`.
- Jira write status remains `not performed`.
- The duplicate check ran and its result, with any confirmed overlap decision, is recorded.
- The Agent Context `scripts/check_task_creation_plan.py <path>` exits 0. It checks the structure (the title, then each section and each of its fields once, refusing any other section, field, or heading however indented, a setext underline or rule, a code fence, text outside a field, and a line under a field that reads as a field once its quote, list, HTML, emphasis, or code markup is set aside), a single value for the identity fields and the summary, and these fixed values. Text inside a field is not interpreted, so whether the content suffices to create the issue remains a judgment.
