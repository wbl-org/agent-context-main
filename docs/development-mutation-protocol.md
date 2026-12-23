# Development mutation protocol

Companion to [`development-workflows.md`](development-workflows.md) and `mutation-lifecycle.md`.

## 3. Implementation plans

- Through [shared evidence storage](evidence-store.md), synchronize and publish the completed plan on evidence `main` before source edits. The governance checkout stays the template and instruction source.
- One plan per mutation execution: `<target-directory>/plans/<run-id>/implementation-plan.md` (run ID and persistence per runtime: stage 6 of `mutation-lifecycle.md`). Two executions for one PR, branch, or Jira target never write the same plan file. A target-level `implementation-plan.md` is legacy (runs before protocol version 1.20); never create or replace it.
- Keep the plan stable, in the structure of [`templates/development/implementation-plan.md`](../templates/development/implementation-plan.md), which also lists the volatile identities it must never hold (they belong to the execution context and the run record). Never invent paths, symbols, commands, or tests absent from current evidence.
- `python scripts/validate_plan.py <plan>` checks sections, identity fields, status, design checkpoint, and no full commit SHAs; a plan created at or after 2026-11-02 must also replace the template's text in its title and in every section to fill in; `--check-anchors --source-root <target checkout>` also checks affected files, line ranges, and backticked anchors. `scripts/evidence_store.py` runs the same checks, without the anchor check, before it publishes an implementation, review, or delivery plan.
- Every mutation workflow must read and revalidate its own run-scoped plan before editing repository, skill-source, or Agent Context files. Claude's `plan_guard.py` hook refuses a source edit or push without it.
- Rewrite the plan only when objective, scope, sequence, acceptance coverage, risk, dependency, blocker, or validation strategy changes materially; head, Jira, documentation, review, dependency, or CI movement alone triggers evidence revalidation only.
- <a id="compact-receipt"></a>**Compact receipt:** when every path of an Agent Context-only change has the `review_approval.py` tier `none` or `light`, `dev_run.py new ... --write-plan --compact` writes a short receipt at the plan path; validate and publish it as a plan. Run `python scripts/compact_receipt.py check <plan> --base origin/main --repository <checkout>` before each commit and push. When a path needs the full review, stop, do the stage 5 reads, and publish a full plan instead. No other gate changes.
- A plan never overrides newer user instructions, Jira acceptance criteria, repository documentation, source, tests, CI, runtime evidence, or workflow mutation limits.

## 4. Invalidation rules

Reopen affected state and plan sections when one changes:

- **Head:** a local-agent profile re-resolves local and remote head without resetting, stashing, discarding, or overwriting local work, fast-forwarding only a clean working tree. Then reopen entries touching changed paths, symbols, contracts, behavior, or tests (`python scripts/verify_head_freshness.py --expected <sha> --ref <branch> --allow-advance --path <path>`).
- **Base or conflicts:** recompute branch currency; stop unsafe writes when required.
- **Jira or linked defects:** reread changed requirements, comments, attachments, statuses, acceptance criteria.
- **Review activity:** collect new comments, reviews, threads, replies, resolution state, outdated anchors.
- **Documentation:** reread modified applicable instructions; invalidate decisions derived from them.
- **Package or dependency version:** recalculate version-gated tests and external behavior.
- **CI:** discard conclusions of superseded runs, jobs, checks, or artifacts.
- **Validation head:** validation of another head is not current.

Script: [`invalidate_development_state.py`](evidence-store.md#invalidation-script).

Never reread unrelated files or rebuild unaffected entries only because a new run started.

## 5. Feedback ledger

[Feedback ledger](review-workflows.md#5-feedback-ledger).

## 6. Acceptance matrix

For requirement-heavy work, map each applicable Jira requirement, acceptance criterion, reproduction, visual expectation, and relevant test comment to implementation, validation evidence, `covered`/`partial`/`missing` status, and the verifying head and Jira snapshot. Never declare completion while a required entry is `partial` or `missing`.

## 7. Validation evidence

[Validation evidence](mutation-finalization.md#validation-evidence).

## 8. GitHub-backed concurrency and completion

The evidence repository owns development logs; never create logging-only files or branches in a target application repository ([workspace contract](workspace-consumption-contract.md)). See [local persistence](runtime-profiles/local-agent-workspace.md#8-local-agent-persistence) and [run completion](mutation-finalization.md#8-run-completion).

## 10. Interruption recovery

[Evidence storage](evidence-store.md#interruption-recovery).

## 11. Run records

[Run records](mutation-finalization.md#11-run-records).
