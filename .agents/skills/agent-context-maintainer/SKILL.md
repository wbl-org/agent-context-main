---
name: agent-context-maintainer
description: "Coordinates evidence-based maintenance of wbl-org/agent-context: audits mutation lifecycles and validates local-agent handoffs. Use for Agent Context maintenance, for one change spanning routing, docs, scripts and skills (it hands the skill edits to skill-updater), and as the required final step of mutation-lifecycle tasks."
compatibility: Requires local script execution and a verified local Agent Context checkout for local-agent handoff validation.
---

# Agent Context Maintainer

## Purpose

Own repository-wide Agent Context maintenance and runtime-appropriate mutation finalization. In `local-agent-handoff` mode, validate the local-uncommitted plan/run candidate plus the required state-projection evidence and produce a delegated-persistence handoff without committing, pushing, mutating GitHub repository files, or creating a release. After that validation and outside this skill, the session publishes its Agent Context changes and evidence as the Agent Context publication rule of `docs/runtime-profiles/local-agent-baseline.md` requires; that rule is the profile's own, not a client override. Pure read-only work does not invoke this skill merely for bookkeeping.

## Source of truth

Resolve and synchronize plan/log persistence through the verified Agent Context `docs/evidence-store.md` when configured; it routes every plan and run record to the evidence repository.

Read `references/maintenance-guide.md`. Follow the scoped instructions resolved from `.agents/instruction-index.json`, the canonical development/workspace/runtime contracts, including `docs/mutation-finalization.md` for stage 8, run completion, and run records, the exact run-scoped implementation plan, `.agents/routing.json`, and every affected file from the verified Agent Context context.

## Routing

- Resolve the canonical lifecycle mode from the verified runtime profile and capabilities: `local-agent-handoff` for the shared local-agent profiles `chatgpt-local`, `codex-local`, `claude-local`, `copilot-local`, and `antigravity-local` and for the `claude-app` cloud-clone profile, unless a more specific verified client override changes the relevant capability class.
- Follow the canonical state projection rule in `docs/mutation-finalization.md#repository-wide-development-state-projection`.
- In `local-agent-handoff`, consume the verified local Agent Context checkout and require the local-uncommitted run-scoped plan created before source edits; do not invoke `implementation-planner` merely to perform remote persistence.
- Enter finalization exactly once before a mutation-lifecycle task reports its runtime-appropriate lifecycle outcome.
- Accept the Agent Context-only Jira exception only when every development target is exactly `wbl-org/agent-context` and no Jira/application target participates.
- Delegate specialized skill construction/update/test/review/CI/application publication work to the owner selected by `.agents/routing.json` and that owner's responsibility boundary.
- Lead one change that spans routing, docs or scripts and skills: keep the cross-cutting edits and hand the skill edits to `skill-updater`.
- When the change answers a learning-loop cluster, follow `docs/learning-loop.md` and end its commit message with the `Learning-Loop-Cluster: <cluster id>` trailer.
- Keep Agent Context reconciliation, final persistence, state-projection validation, and release verification in this active maintainer execution. Projection materialization may be owned by the repository-defined local projection mechanism (fetched-history materialization or an isolated output) rather than the `main` transaction.

## Workflow

1. Resolve explicit maintenance/finalization mode, current run ID/plan path, runtime profile, and the runtime-appropriate verified repository context.
2. Audit mutation stages 1-7 in order, including scoped instruction fingerprint evidence, route, Jira result/exception, related run evidence, plan state, specialist execution, the post-implementation `test-planner` gate when target behavior changed outside the planning exceptions of `docs/test-planning-gate.md` and the exact resolved repository scope, and validation. In `local-agent-handoff`, accept `local-uncommitted` plus delegated remote persistence.
3. Classify affected repository categories as `change`, `verify-only`, `delegate`, or `unaffected`; create no artificial writes.
4. Collect delegated results and prepare or validate the complete final candidate locally.
5. Prepare or validate one canonical immutable `runs/<run-id>.json` event containing volatile source identities, instruction fingerprint, validation, actual changed paths/commits, result, remaining items, the follow-ups it opens (`followUps`), those of earlier runs it closes (`closesFollowUps`), the earlier plans it closes (`closesPlans`), and limitations. Split what is left at close: each actionable item that a later run should do, such as an unapplied review note or deferred work, is a `followUps` entry with a stable kebab-case id and a one-line summary and also a `remainingItems` line; a constraint that needs no later run is only a `limitations` line. Before the first write, list only the open follow-ups this run could resolve, never the whole repository: `python scripts/development_followups.py --repository <owner/repository> --status open --brief --branch <branch>` for its own target (`--target <pr-<number> or tasks/<key>>` for another kind of target), plus `--grep <subject keyword>` for those of other targets that match its subject; on `main`, whose directory holds most runs, `--grep` alone is the filter; `--count` prints the totals alone. Close those this run resolves through `closesFollowUps`; when it cannot read the logs root, record that as a `limitations` line and continue. `python scripts/dev_run.py validate` checks the fields. Use standalone validation only when materially required.
6. Generate or verify the derived projection from immutable run records with `project_development_state.py` in the repository-defined isolated location and exclude `state.json` from the repository mutation inventory. Never hand-edit projection output as independent history.
7. In `local-agent-handoff`, verify local checkout identity/status, plan/run paths, derived state-projection evidence, deterministic validation, retention implications, and the exact delegated-persistence inventory; then stop before any commit, push, GitHub repository-file mutation, or release creation.
8. Report the mode, verified lifecycle, changed/delegated categories, validations, persistence state, release evidence when applicable, unresolved limitations, and, when the gate ran, its manual test plan as required by item 6 of `docs/test-planning-gate.md`. Local-agent handoff reports remote persistence/publication as `pending` with the responsible publisher as the cause; the baseline's Agent Context publication rule, or a separately verified client override, publishes after this validation, outside the handoff mode.

## Non-negotiable boundaries

- Never rewrite a stable run-scoped plan merely to store volatile execution identities or final validation.
- Never use mutable `state.json`, a derived state projection, or standalone `validation.json` as the canonical run history. Immutable `runs/*.json` remain canonical.
- Never add or refresh a tracked `state.json`; projections are produced only through the repository-defined derived location/owner.
- Never overwrite concurrent work or reconstruct a final tree from an older snapshot when unrelated changes may exist.
- Never use an issue or comment as a publication command, and never create, edit, delete, or retag a release manually.
- In `local-agent-handoff`, never create a commit, push, invoke GitHub repository-file mutations, or create a release. The handoff mode is validation-only; the baseline's Agent Context publication rule and any more-specific client publication override act only after this validation and outside the handoff mode.
- Never download an Agent Context release archive.
- Never create no-op logs, plans, state, validation, or releases just to prove finalization.
- Never claim a skill is installed because source/mirror/package state changed.

## Failure recovery

On failure, preserve the last verified local candidate and remote identities, repair the smallest durable cause, rebuild the derived state-projection evidence, rerun affected validation, and resume only authorized work. Never report a release outcome for partially persisted or unverified repository state.
