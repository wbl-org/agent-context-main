# Agent Context Maintenance Guide

> Owner: `agent-context-maintainer`
> Scope: mutation-lifecycle audit, scoped governance, local handoff, canonical immutable runs, and repository-gated state projections

## Contents

- Execution spine
- Entry modes
- Lifecycle audit
- Stable plan versus volatile execution evidence
- Category ownership
- State projection persistence gate
- Local preparation
- Concurrent-head reconciliation
- Local-agent uncommitted handoff
- Canonical run and state projection
- Validation matrix
- Output contract

## Execution spine

Use **resolve -> prepare -> audit -> classify/delegate -> reconcile -> persist -> verify -> publish -> report**.

## Entry modes

- **Explicit maintenance** — the user asks to maintain, repair, reconcile, or update Agent Context.
- **Local-agent handoff** — `local-agent-handoff` validates locally prepared, uncommitted plan/run evidence plus the state-projection evidence required by the current repository contract and returns a delegated-persistence handoff without remote mutation. The shared `chatgpt-local`, `codex-local`, `claude-local`, `copilot-local`, and `antigravity-local` profiles and the `claude-app` cloud-clone profile map here unless a more specific verified client override changes the relevant capability.

`python scripts/resolve_lifecycle_mode.py --runtime-profile <profile>` reads the mode and the state-projection mode (always `derived`) from `.agents/lifecycle.json`. `--label <label>` checks a canonical mode label; any other label is unknown.

Pure read-only workflows do not create maintainer receipts, plans, runs, state projections, or releases merely for bookkeeping.

## Lifecycle audit

Require stages 1-7 in order using the selected runtime contract.

Require:

1. verified local-checkout identity and status;
2. scoped global instruction resolution with exact source-repository identity, mode/runtime profile, matched protected repository scope when any, and fingerprint;
3. selected `.agents/routing.json` route and owner, with its route rules read;
4. Jira evidence or exact Agent Context-only exception;
5. related target run/projection evidence or verified no-log result;
6. current run ID plus a local-uncommitted run-scoped plan created before source edits;
7. responsible specialist execution and validation evidence.

This applies to every shared local-agent profile, including `claude-local`, and to the `claude-app` cloud-clone profile; remote Agent Context persistence must be recorded as delegated, not inferred complete.

When evidence is missing, stale, contradictory, or out of order, resume from the earliest invalid stage and repeat dependent stages. A retrospective checklist cannot substitute for ordered evidence. Repository-specific context must come from the single matched protected repository scope; never duplicate it into generic project or runtime-profile instructions.

## Stable plan versus volatile execution evidence

The run-scoped plan is stable implementation intent. Do not rewrite it to record ordinary head changes, Jira timestamps, release identities, documentation inventories, review/CI identities, executed validation, persistence commits, or release results.

The final immutable run event owns volatile/completed evidence. The maintainer may update the plan only if objective, scope, sequence, acceptance coverage, validation strategy, risks, dependencies, blockers, or completion conditions materially changed during implementation.

## Category ownership

Update only categories for which current evidence requires a durable change. The central project-level owner is resolved from `.agents/routing.json`; specialist skills retain only their own necessary delegation edges.

Typical categories include protocol/root documentation, project instructions/memory, skill source/mirror/lock, deterministic scripts, optional ledgers/matrices, run-scoped plan, canonical run, state-projection validation/materialization, and release verification. Do not create a category write merely because the category was inspected.

## State projection persistence gate

Read the canonical derived-state contract in `docs/mutation-finalization.md#repository-wide-development-state-projection` before preparing final state evidence:

- Validate projection determinism from the complete current immutable runs but exclude `state.json` from the `main` changed-path inventory, exact-path concurrency reads, atomic final tree, retention bookkeeping, and post-persistence path verification.
- If the central contracts are missing or contradictory, stop and report it; never fall back to a tracked `state.json`.
- `stateProjection` in `.agents/lifecycle.json` records the current mode and its owner. `python scripts/resolve_lifecycle_mode.py --check` fails when it disagrees with `.gitignore` or the projector.

## Local preparation

Before final repository persistence:

1. construct every changed file in a writable isolated work area or the real installed skill source;
2. reopen/diff-check every saved local change;
3. execute responsible skill validation and package comparisons;
4. run targeted runtime/mirror compatibility checks for every changed/critical manifest skill when the runtime is inspectable;
5. run deterministic scripts, schema/workflow checks, and cross-contract assertions relevant to the changed categories;
6. prepare the final immutable run record with the selected runtime profile, instruction fingerprint, source identities, validation, actual change evidence, result, remaining items, follow-ups opened as `followUps` `{id, summary}` and earlier ones closed as `closesFollowUps` `{ref: "<opening run ID>#<id>", resolution}` (listed by `scripts/development_followups.py`; list only those of the run's own target with `--branch <branch>` or `--target <dir>` and those matching its subject with `--grep <text>`, with `--brief`, never the whole repository, and `--count` for totals alone), earlier plans that no repository-complete run will cover, closed as `closesPlans` `{planPath, resolution, supersededBy, reason}` (read by `scripts/dev_run.py pending`), and limitations. Every actionable remaining item is both a `followUps` entry and a `remainingItems` line, a constraint that needs no later run only a `limitations` line, and each open follow-up of the target that this run resolved, as listed by `scripts/development_followups.py --repository <owner/repository> --status open`, a `closesFollowUps` entry. A record with commits also carries the pipeline-gate `validation` lines: `regression-finder <range>: REGRESSION: NONE` (or `INCOMPLETE`) or `regression-finder: exempt (<reason>)`, `independent review <range>: VERDICT: APPROVE`, and `<test or check command>: passed` or `tests: exempt (<reason>)`; a `limitations` line `pipeline gate <regression|review|tests> waived: <reason>` stands in for one where `docs/mutation-finalization.md` (section 11, Run records) allows it, and `python scripts/pipeline_gate.py <run-record>` checks the record before `publish`;
7. generate/verify the deterministic derived projection with `project_development_state.py` in the repository-defined isolated output location and keep `state.json` out of the persisted `main` candidate.

Standalone `validation.json` is optional. Create it only when validation evidence is too large for a concise run, is reused by several runs, or another protocol explicitly requires it.

## Concurrent-head reconciliation

Immediately before persistence, revalidate the live repository head and fetch every exact path that will change.

If a concurrent change affects an intended path, reconcile it locally and rerun affected validation. If it changes material governance/scope, refresh the current Agent Context context, then reread the scoped instructions and revalidate the plan. In `local-agent-handoff`, reread the local checkout after the fast-forward that the development mutation protocol's head invalidation rule allows; never download a release archive.

Never overwrite a changed blob blindly.

`python scripts/verify_head_freshness.py --expected <sha> --ref main --allow-advance --path <path>` performs the head check: it reads the live head, lists the commits and paths changed since the expected commit, and fails when the head was rewritten or a new commit changes a listed path. Without a Git checkout, pass the GitHub comparison of `<expected>...<current>` with `--compare-json` and `--current`; a comparison that lists 300 files counts as incomplete.

## Local-agent uncommitted handoff

Validate the local checkout identity and dirty-state inventory, the run-scoped plan saved before source edits, the final immutable run candidate, derived state-projection evidence, retention plan/check, changed files, and validation evidence. Never include a `state.json` in the delegated persistence inventory. Preserve unrelated local changes and produce a handoff that names exact candidate paths and remote assumptions. Do not commit, push, call GitHub repository-file mutations, or create or edit a release.

`python scripts/validate_local_handoff.py <run record> --base <commit the run started from>` performs these checks on the local checkout:

- the checkout identity, and that the base is an ancestor of HEAD;
- the strict run-record checks;
- that the profile maps to `local-agent-handoff`, and that `lifecycle.maintainerMode`, when present, is exactly `local-agent-handoff`, with no appended description;
- the plan;
- that no `state.json` is tracked, and that the target projection renders deterministically; `--projection-dir` writes it outside the checkout;
- the exact inventory, measured from the base and including committed, staged, unstaged, and untracked changes: the run record, the run's own plan, and for an Agent Context target, or with `--target-root <checkout>` for an application run, plus `--target-without-remote` when it has no remote (the check then inspects that checkout and not the Agent Context one), every `filesModified` path.

A changed path outside that inventory fails unless `--allow-unrelated` is given, and it is always listed so the handoff leaves it untouched. `--include <path>` adds a path of the inspected checkout (the `--target-root` one for an application run, so an Agent Context path of such a run is not inspected). The output reports `remotePersistence: pending/delegated`.

Any authorized publisher operating after the local-agent handoff must independently revalidate the live remote head and concurrency state before persisting it. Until that succeeds, the local-agent lifecycle report states remote persistence/publication as `pending` with the responsible publisher as the cause (the validator's `pending/delegated` field is machine output). A more-specific client publication override does not turn the handoff mode itself into a publisher.

## Canonical run and state projection

`runs/<run-id>.json` is the canonical immutable execution event. It may include:

- run/timestamp/workflow/mode/runtime profile/plan path;
- target and volatile source snapshot identities;
- scoped instruction fingerprint;
- files inspected/modified and observed persistence commits;
- validation actually run or explicit limitations;
- result, remaining items, and publication reference when known without self-referential commit requirements.

Follow the canonical projection rule linked above. Do not hand-edit recovery facts into either form.

## Validation matrix

- **Protocol/templates/scripts** — syntax, deterministic positive/negative/idempotence tests, stale-contract search.
- **Skills/mirrors** — source reread/diff, validator, script tests, package inventory/hash equality, runtime/mirror compatibility, lock regeneration.
- **Project/routing/runtime docs** — central routing ownership, runtime capability consistency, scoped instruction resolver output/fingerprint.
- **Run/state projection** — canonical run schema/content, projector determinism/idempotence, and projection reference to the exact latest completed run without any tracked state.

## Output contract

Report only observed lifecycle conformance, actual changed files/categories, delegated workflows, validation results, the persistence mode actually used, and unresolved limitations. In `local-agent-handoff`, report the local checkout/head/dirty-state evidence and exact delegated paths, and explicitly state that remote persistence/release publication remain pending unless a separately verified post-handoff publisher completes them. Do not report proposed edits as saved, generated state as canonical history, or a skill package as installed.
