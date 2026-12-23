# Code quality review knowledge

This directory stores reusable code-quality and performance patterns that have been repeatedly observed during advisory reviews and review follow-ups. It is a review knowledge base, not a substitute for current repository instructions, source code, tests, task requirements, or live review evidence.

Mandatory code-authoring rules for agent-authored changes live in [`authoring-rules.md`](authoring-rules.md). That file is not a review-pattern entry and does not follow the entry format below.

## Required behavior

1. During `pr-reviewer` and `review-follow-up`, read this file and the applicable pattern entries from the verified Agent Context context before final review classification, verdict, or implementation routing. An authoring context reads them too before it asks for a review, in the [author pre-review gate](../docs/author-pre-review-gate.md).
2. Treat every stored pattern only as an inspection heuristic. Never report a blocking or non-blocking finding because a pattern exists here; prove the issue against the current target head, requested range, repository rules, and task requirements.
3. Missing, stale, or unrefreshed generated documentation artifacts such as `app-map/**` are excluded from blocking and non-blocking review findings. Do not recommend generating them for the review or for a follow-up commit. A documentation-freshness check that fails only for these artifacts may be reported as CI or validation context when relevant, but not as a review item. This exclusion does not apply to generated runtime, deployment, migration, or other non-documentation artifacts required for the changed behavior to execute or ship.
4. After current feedback is classified, normalize any reusable quality concern by root cause and compare it with the entries listed in the [index](#index).
5. Update an existing entry when the same generalized pattern is observed in a new independent review event. Create a new entry only when recurrence is proven by at least two independent review events or the user explicitly asks to promote the pattern.
6. Re-reading the same unchanged unresolved comment, thread, or finding does not count as another observation. A later event on the same target counts only when it is a materially separate review round or head.
7. Keep exact PR numbers, Jira keys, paths, symbols, comments, commits, and task-specific evidence under `logs/Development/`. Entries here contain only generalized guidance and aggregate observation counts.
8. `pr-reviewer` and `review-follow-up` identify qualified updates; `agent-context-maintainer` owns the actual Agent Context persistence and final release verification through the canonical lifecycle. Never mutate the reviewed application repository merely to maintain this knowledge base.
9. When no new recurring observation or material guidance change exists, make no quality-knowledge write.
10. After changing an entry, run `python scripts/lint_knowledge_base.py --write-index`; [rule 5 of the common problems](../common-problems/README.md#required-behavior) describes the hook, the workflow and the `knowledge-base` check. Here the script also rejects a Jira key, commit SHA, pull-request number, or workflow run (rule 7) and warns when an entry has one observation or two titles share most of their words; whether two review events are independent still needs a reader.

## Baseline review dimensions

Use these dimensions to decide where targeted inspection is worthwhile. They are not automatic findings.

- **Correctness:** invariants, repeated actions, null/default/boundary behavior, ordering, idempotency, re-entry, concurrency, stale data, cancellation, and state transitions.
- **Maintainability:** duplicate ownership, unnecessary complexity, unclear contracts, redundant transformations, misleading names, dead code, documentation for non-obvious reasoning, and unrelated formatting churn.
- **Performance:** algorithmic complexity, repeated expensive work, excessive allocations, serial remote I/O, missing bounded concurrency, N+1 behavior, database set-based alternatives, SARGability, and index/contract alignment.
- **Reliability:** explicit failure semantics, retry durability, cleanup, rollback/cancellation behavior, partial failure, best-effort versus required side effects, and prevention of silent data loss.
- **Security and trust boundaries:** input validation, URL/data sanitization, authorization assumptions, unsafe parsing, injection risks, and boundary normalization.
- **Testing:** focused regression coverage for the changed behavior and meaningful edge cases, with test structure that isolates failures and follows repository-required frameworks. A bug fix carries its proof: a test at the lowest layer that reproduces the defect, shown failing before the fix and passing after, before and after captures for a visual defect, or a recorded exemption with its reason.
- **Accessibility and localization:** user-visible and assistive text localization, semantic labels, keyboard/pointer behavior, and equivalent accessible state. When the target repository has frontend localization, inspect every page the change adds, modifies or affects, in full and including strings that predate the change, against [Frontend string translation](frontend-authoring-rules.md#frontend-string-translation), and raise each miss as a blocking finding, also site data (a file name, a count, a server error detail) sent through the translation mechanism and a miss reported by the repository's own translation coverage check.
- **Diff quality:** preserve repository formatting, file endings, generated-file rules, and avoid unrelated reindentation or cleanup that obscures the functional change.

## Entry format

Create one lowercase kebab-case Markdown file per recurring root cause:

```markdown
# <Concise recurring pattern>

- Category: <quality | performance | reliability | testing | security | accessibility | maintainability>
- Last observed: <YYYY-MM-DD>
- Observation count: <positive integer>
- Distinct review targets: <positive integer>
- Scope: <generic applicability>

## Principle
<Reusable expectation stated without task-specific identifiers.>

## Review signals
<Concrete symptoms that should prompt inspection.>

## Preferred direction
<General implementation or design direction, without prescribing one repository-specific solution.>

## Validation
<What evidence should prove the concern is addressed when it applies.>

## Limits
<When the pattern does not apply or what must still be verified from current evidence.>
```

## Quality rules

- Keep one entry per generalized root cause. Update an existing entry instead of creating a near-duplicate.
- Increment `Observation count` at most once per independent review event for the same normalized root cause.
- Increment `Distinct review targets` only when the new observation comes from another PR, branch, issue, or task target.
- Update `Last observed` only when a new qualifying observation is verified.
- Prefer the smallest generic principle that explains repeated review feedback; do not convert one-off implementation details into durable rules.
- Replace obsolete guidance when later evidence changes the durable lesson instead of appending contradictory versions.
- Apply the privacy rule of [section 12 of the development workflows](../docs/development-workflows.md#12-privacy-and-retention), and do not store raw review comments.

## Index

<!-- knowledge-base-index:start -->
Generated by `python scripts/lint_knowledge_base.py --write-index`; do not edit it by hand.

| Entry | Category | Last observed | Observation count |
|---|---|---|---|
| [Async state release and stale responses](async-state-release.md) | reliability | 2026-11-12 | 9 |
| [Complete propagation of a changed rule or contract](complete-change-propagation.md) | maintainability | 2026-11-12 | 30 |
| [Deterministic row selection](deterministic-row-selection.md) | reliability | 2026-11-12 | 5 |
| [Decision rules that cover every state](exhaustive-rule-states.md) | quality | 2026-11-12 | 32 |
| [Fixes reach existing installs](existing-installs.md) | reliability | 2026-11-12 | 4 |
| [Explicit failure semantics](explicit-failure-semantics.md) | reliability | 2026-11-12 | 32 |
| [Focused regression coverage](focused-regression-coverage.md) | testing | 2026-11-12 | 71 |
| [Formatting and diff hygiene](formatting-and-diff-hygiene.md) | maintainability | 2026-11-12 | 21 |
| [Hardening against every form of an input class](hostile-input-hardening.md) | reliability | 2026-11-12 | 37 |
| [No secret echoed through diagnostics](no-secret-echo-in-diagnostics.md) | security | 2026-09-30 | 2 |
| [Reentrant and idempotent state updates](reentrant-idempotent-state-updates.md) | quality | 2026-08-10 | 2 |
| [Set-based and searchable data access](set-based-data-access.md) | performance | 2026-11-12 | 7 |
| [Single owner for shared definitions](single-owner-definitions.md) | maintainability | 2026-08-11 | 2 |
<!-- knowledge-base-index:end -->
