# Implementation Plan Guide

## Contents

- Execution order
- Context and instruction evidence
- Run identity and storage
- Stable plan contents
- Revalidation and plan changes
- Persistence
- Output

## Execution order

Use **resolve -> read -> plan -> persist -> verify -> report**.

1. Resolve the exact target and current live identities.
2. Consume verified target/reference contexts plus mutation stages 1-5 evidence.
3. Assign or reuse the current run ID.
4. Inspect only evidence needed to plan the requested mutation.
5. Create the stable run-scoped plan from the repository template.
6. Persist and verify that unique path before source edits.
7. Return volatile planning evidence separately for the immutable run record.

## Context and instruction evidence

Workspace preparation is an input, not a responsibility of this skill. Follow `docs/workspace-consumption-contract.md` and each context's declared repository-file read source. Local-only capabilities that are unavailable remain limitations, not reasons to create a checkout.

For Agent Context governance, consume the stage 2-5 evidence produced from `.agents/instruction-index.json` and `scripts/resolve_instruction_scope.py`. Require the exact source-repository identity, selected runtime profile, project, and deterministic instruction fingerprint. Reread the resolved generic and repository-specific scope when its fingerprint changes. Do not copy the complete resolved file inventory into the stable plan.

Use live GitHub/Jira/CI/review/runtime identities to plan correctly, but keep those volatile identities in the returned `planning_evidence` rather than the plan body.

## Run identity and storage

Every mutation execution owns one unique run ID. If the caller already assigned a run ID, preserve it. Otherwise create a deterministic unique execution identifier consistent with the Agent Context protocol before persistence.

Store the plan at:

```text
<target-directory>/plans/<run-id>/implementation-plan.md
```

Never create or replace the legacy target-level `implementation-plan.md` for a new run. Never reuse another run's plan path merely because the repository target is the same.

## Stable plan contents

Start from `templates/development/implementation-plan.md`; a low-risk Agent Context change may instead use the compact receipt of `docs/development-mutation-protocol.md` section 3, to which the rest of this guide does not apply. The plan contains only implementation intent that should remain useful while current evidence is revalidated:

- run ID, repository, target, creation time, and plan status;
- objective and stable verified context;
- assumptions/open questions plus the design classification/checkpoint;
- scope and affected areas with exact file/location evidence;
- implementation sequence;
- concrete acceptance cases and validation strategy;
- risks/safeguards, dependencies/blockers, and completion conditions.

### Exact file and line evidence

For every planned repository or skill-source change:

1. Record the exact repository-relative file path when the target is repository-backed. For an installed skill source, also retain the exact writable-source path as execution evidence when it is needed to perform the edit.
2. For every existing file, inspect the current source and record the planning-time line range or ranges plus a stable function/class/section/route/schema/insertion anchor. Do not use a directory, broad module name, or symbol alone when exact file and line evidence is available.
3. For a file that does not exist yet, record the exact intended path and the literal status `new file — no current lines`; never invent future line numbers.
4. Revalidate each range and anchor immediately before source edits. A numeric shift is harmless only while the recorded range still identifies the intended code. If it no longer does, refresh the affected-area evidence in the same run-scoped plan before editing.

Line ranges are planning-time coordinates. They are precise evidence for where the change is expected, but they never override newer source content.

### Concrete covered cases

Translate requirements and risks into explicit cases. Each materially applicable case records:

- the scenario, input, precondition, state, trigger, boundary, or failure condition;
- the expected observable behavior;
- the exact implementation file/location when known;
- the planned automated or manual validation;
- a short explanation of why that case is covered.

Cover the normal path and only the boundary, error, backward-compatibility, migration, concurrency, security, rollout, or other risk cases that materially apply. Do not manufacture irrelevant categories to make the table look exhaustive.

When the repository has frontend localization, plan the translation of every user-visible string of every page the change adds, modifies or affects, per `code-quality/frontend-authoring-rules.md` (Frontend string translation).

### Senior-engineer acceptance bar

Write acceptance cases and completion conditions as an experienced engineer would sign off on them, not as a restatement of the ticket.

1. **Observable and falsifiable.** Every case names the exact input or state and the exact expected result: value, message, status, ordering, persisted row, or visible state. Never accept `works`, `handles`, `is correct`, `no error`, or `as expected`. A case no check could fail is not a criterion.
2. **Traceable both ways.** Each requirement maps to at least one case, and each case maps to a requirement or a named risk. Split a compound requirement that can fail in independent parts.
3. **Risk pass scoped to the change.** Walk these dimensions against what the change materially touches and add a case for each one that applies: invalid, empty, minimum, maximum and malformed input; failure of a dependency and partial failure with rollback, idempotency and retry; concurrency, ordering and stale data; backward compatibility for every existing consumer (callers, importers, API, SQL, configuration, events, persisted data); migration of legacy data and the way back; permissions and trust boundaries; realistic volume and cardinality; accessibility and localization for user-visible change; rollout and reversibility. Add no case for a dimension the change does not touch, as the rule above says. When a dimension looks relevant but evidence shows it does not apply (a touched input whose boundaries are already enforced upstream, a shared contract with no other consumer), record that reason in one line under `Stable context`.
4. **Preserved behavior is a criterion.** Name each existing behavior or contract the change must not alter, with the check that proves it. A change with a consumer outside the edited files has a case for that consumer.
5. **Quantified non-functional limits.** When a requirement or measured evidence defines a limit (volume, latency, size, precision), state it as a number with its unit. Otherwise record the assumption instead of inventing a threshold.
6. **Validation that can fail.** Name the test or check that would fail if the behavior regressed, and what it asserts. An automated test, a SQL check, or a manual or browser flow qualifies when it names its steps and the exact result it observes. Compilation, a type check, a code read, or an unspecified `manual check` asserts no behavior: rewrite such a validation into one that does, since this needs no new evidence.
7. **Measurable completion conditions.** Each is a checkable statement: the named validation of every case passed with its evidence, the preserved-behavior checks passed, no change outside the planned scope, and the rollback or recovery path stated for any change that is hard to reverse.

Use `partial` for a case, and for the plan, only under the existing rule: material evidence is missing. Never write a vague criterion to reach `ready`, and never mark a case `partial` for a weakness the planner can fix by writing a sharper criterion or validation.

### Mandatory task-start understanding checkpoint

Classify every plan before it can become `ready`:

- `new implementation`: introduces a new feature, behavior, API, workflow, component, schema, data model, integration, or other materially new contract;
- `existing-behavior change`: restores, fixes, refactors, or preserves an existing contract without introducing materially new behavior.

For every implementation plan, `new implementation` and `existing-behavior change` alike, complete the task-start understanding round of Agent Context `.agents/preferences.md` before implementation or source edits:

1. Research the conversation, files, repository documentation, connected applications, existing code/tests, logs, and other authorized evidence first.
2. Subject to the `trusted` profile's defaults, session round limit and intake handoff rule below, ask one batch of 1-4 questions about what the evidence leaves open: the goal, the scope, the success criteria (observable definition of done), constraints, and each applicable material choice. Typical choice dimensions include architecture/placement, UX or API/interface contract, data/persistence/migration, backward compatibility, failure handling, security, observability, testing strategy, and rollout. Ask only what can materially change the implementation; give each question 2-4 concrete options, the recommended one first.
3. Do not repeat already-known facts or ask the user to rediscover repository evidence. Under `ask`, restate the understanding in a few lines (goal, scope, done criteria, decisions taken) and obtain an explicit yes; when authoritative sources resolve everything, that restatement is the only question.
4. Record the questions, answers, confirmation, and resulting decisions in the plan. Keep status `blocked` or `partial` until the checkpoint is answered; only then may the plan become `ready` and downstream source edits begin.

Under the `trusted` profile, apply the task-start defaults and session-wide round limit in Agent Context `docs/permission-profiles.md` before asking; the user's answers are the approval, without restatement or go-ahead. When evidence, trusted defaults or recorded answers settle every choice, ask nothing, record `none open: settled by evidence and/or trusted defaults or recorded answers`, and set the checkpoint to `decided` (or retain `answered` for a completed round). In the existing recorded answers / design decisions field, name each decision and identify its actual source: verified task/repository evidence, the specific trusted policy default, or the recorded user answer. Never call a default evidence of intent. For a new independent task after the session round is spent, follow the profile's fresh-session handoff rule if a material choice remains open; record the pending choice and handoff status in the questions and decisions fields, keep the checkpoint `pending` and the plan `blocked`, and make no dependent source edits. For the same task, reuse the recorded answers and round state on continuation or resumption; never repeat settled questions or reset the round. A missing answer stays pending until supplied; only a genuinely new major blocker permits a further blocking question. The questions section is never empty and the checkpoint is never `not required`. The unattended rule in preferences remains unchanged.

Do not persist these volatile values in the plan:

- current/prior/base head SHAs or comparison ranges;
- Jira/source update timestamps;
- complete global/project documentation inventories;
- artifact IDs/digests or local materialization paths;
- review/check/workflow run identities;
- executed validation results or final publication identity.

Return materially used volatile values as `planning_evidence` so the final immutable `runs/<run-id>.json` can record them.

## Revalidation and plan changes

A persisted plan guides only its run. Revalidate live evidence before source edits and whenever current protocols require it.

Do not rewrite the plan for ordinary source-head, Jira timestamp, instruction fingerprint, review activity, CI run, or artifact changes when the planned implementation remains valid and the recorded affected-file line ranges/anchors still identify the intended code. Refresh the same run-scoped plan before source edits when those location coordinates become stale, or when evidence materially changes objective, scope, design decisions, affected areas, sequence, acceptance coverage, validation strategy, risks, dependencies, blockers, or completion conditions. Preserve optimistic-concurrency protection on that path.

A separate execution creates a separate run ID and plan instead of refreshing the previous run's file.

## Persistence

The pre-edit plan write is intentionally separate from the final Agent Context transaction. It still requires concurrency-safe persistence and never authorizes `state.json`, routine standalone validation, immutable run records, or other repository changes while planning.

### Local-agent persistence

Under a local-agent profile, save the plan under the evidence root that `dev_run.py new` or `evidence_store.py sync` returns before source edits, then publish it right away with `evidence_store.py publish` under the profile's Agent Context publication rule, named in section 6 of `docs/runtime-profiles/local-agent-workspace.md`, whatever repository the planned work targets. Return the plan's persistence state as `local-uncommitted` and its remote publication as `complete`, or as `pending` with the exact cause when the publication is blocked. Preserve unrelated dirty paths and do not use GitHub repository-file mutations from this skill.

## Output

Return the resolved target, contexts, run ID, run-scoped plan path, status (`ready`, `partial`, or `blocked`), verified plan persistence identity, concise `planning_evidence` for final run construction, assumptions, unavailable evidence, and blockers. Do not claim that application implementation or validation occurred.
