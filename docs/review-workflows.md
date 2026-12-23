# Review workflows

Companion to [`development-workflows.md`](development-workflows.md).

## 2. Review workflows

### Advisory review plans

- One neutral plan per fresh review: `<target-directory>/plans/<run-id>/review-plan.md`, owned by `review-planner`, whose content and exclusions `templates/development/review-plan.md` fixes (persistence: [section 4](#4-review-plan-persistence-on-the-read-only-path)).
- The plan records one representative end-to-end journey per materially changed application behavior, not one per changed path. `pr-reviewer` may expand ordinary inspection coverage as evidence requires, but cannot widen this E2E set for unchanged behavior or because more paths changed. Rewrite it only on material change.
- Bounded re-review: when the objective is unchanged, the last reviewed head is an ancestor of the new head, and the commits stay within the planned scope, reuse the latest plan and run ID. Inspect the delta, its consumers, and prior findings; retain every existing E2E journey (the plan's plus those recorded by earlier reviews) and add one only for each distinct application behavior newly introduced by that delta. `pr-reviewer` records an added journey in its coverage report and does not edit the plan, which a bounded re-review does not rewrite. If the objective or scope changed, start a fresh review plan. If a legacy plan lacks an explicit E2E set, establish one through fresh review planning before bounded re-reviews resume.

### Regression review

Check existing behavior the change can affect, consumers outside the diff included, apart from requirement-backed changes (do not assume every historical behavior is correct), through the [regression pass](../.agents/skills/pr-reviewer/references/REVIEW_PASSES.md#regression-analysis). The change's `regression-finder` report, when one exists, is input to re-verify at the reviewed head, never a substitute for the pass. A risk is a question until evidence shows a defect; test and verdict gates still apply. Report coverage and limits; claim nothing uninspected.

### Review quality knowledge maintenance

1. `pr-reviewer` and classifying `review-follow-up` modes read [`../code-quality/README.md`](../code-quality/README.md) and relevant entries before classifying.
2. Entries are heuristics: never a finding without current-head evidence, instructions and requirements.
3. A root-cause pattern qualifies after two independent review events (new round or head) or on user request.
4. Entries hold generalized guidance and counts, target evidence stays in `logs/Development/`; update, never duplicate.
5. Reviewers report candidates read-only; persisting is a separate `agent-context-maintainer` mutation, never a reason to delay or fake a review, touch the reviewed repository, or update with no change.

### Review independence and context separation

1. A top-level context that changed repository files never gives an advisory verdict on them.
2. A separate top-level context reviews them after finalization. Under `local-agent-handoff`, `task-delivery-controller` may use an item-6 subagent, a non-interactive CLI or a user-opened session with its brief, if it lacks the parent conversation, gets only item 6's inputs (plan path once it exists), the task source and earlier plans (Agent Context: the independent review brief), and its plan and verdict are recorded unedited. It starts once the change is committed, validated through stage 7 and published as the level allows (`none`: local branch; Agent Context: push awaits its approval); stage 8 runs once, at close. It re-resolves target, head, instructions and evidence, except for a bounded Claude worker, whose parent performs the live resolution and revalidation under item 6.
3. Same across delegated skills: after `review-follow-up` or an implementation skill edits, that context never runs `pr-reviewer` on the edits.
4. Read-only triage may precede mutation in one context, but allows no post-mutation verdict.
5. A review turning mutating: its verdict covers only the earlier snapshot.
6. Local-agent profile: a fresh subagent is separate; its prompt holds only target, head, plan path, bundle path and fingerprint, exact review base/range and head, prior reviewed head when applicable, changed-file inventory and size, affected contracts/consumers, risk and focused/full coverage classification, applicable bundle section references (see [independent review and test workers](delegation-context.md#independent-review-and-test-workers)), and the latest `implementation-tester` e2e results (verdict, tested head, each case's outcome and evidence source, or none if not applicable), judged against its head, never the conversation or implementer conclusions. It runs `pr-reviewer`; relay its verdict and items unchanged. When Claude lists `bounded-roles:reviewer`, that bounded role uses the split below instead of executing the entire skill; otherwise, or for a range that cannot be split into parts that each fit one bounded run, Claude uses this item-6 subagent.

#### Bounded Claude review handoff

Applies only when `bounded-roles:reviewer` is listed; otherwise Claude uses the item-6 subagent above. Its procedure is in the [Claude setup guide](../setup/claude-local/README.md#bounded-review-handoff).

### Repeat-until-clean review loop

Local-agent profile, per the [profile rule](permission-profiles.md#commits-reviews-and-follow-ups): `trusted` runs it automatically after a published change, except for Agent Context (see the end of this section); any other profile runs a review, a follow-up, or rounds until no item remains only when the user asks:

1. Publish under the profile's permission (pushed head required; if delegated, ask before the first push, except under `trusted`).
2. `review-planner`: a new plan and run ID, except for a [bounded re-review](#advisory-review-plans), which reuses the latest plan.
3. `pr-reviewer` in a fresh item-6 subagent on the head (Claude: through the bounded handoff when `bounded-roles:reviewer` is listed) (direct push: the pushed range; bounded re-review: the commits since the last reviewed head), also classifying the bot comments present when the round starts.
4. Nothing unresolved: stop. `Approved` with only Minor/Nit notes left: apply them in one `review-follow-up` commit, publish, stop. Else fix via `review-follow-up`, publish, go to 2; do not wait for CI. At an `Approved` stop, `yeet` marks an open draft pull request ready ([publication routing](mutation-lifecycle.md#publication-routing)).
5. Items left after round 3: ask to continue, accept or rescope; `trusted`: continue until `Approved`; stop and report only when the same item survives three consecutive rounds.

No item-2 finalization between rounds; stage 8 runs once at the end. Refresh the implementation plan only if a fix changes scope, sequence or acceptance coverage. Not for `task-delivery-controller` (own loop), nor automatic for Agent Context.

## 4. Review-plan persistence on the read-only path

- A fresh review may write only `plans/<run-id>/review-plan.md` outside the mutation lifecycle, after consuming the matching Agent Context context and current Review-project instruction scope; any other Agent Context write enters it first. The plan authorizes no target change and lifts no `pr-reviewer` freshness or verdict duty.
- Publish it to evidence `main` through [shared evidence storage](evidence-store.md).

## 5. Feedback ledger

Group items by root cause, keeping distinct requirements; fields as in `templates/development/feedback-ledger.json`.

Each `review-follow-up` classification maps to one status, totalled as: resolved `verified`; unresolved `open`, `outdated-but-applicable` (still open, moved anchor), `partially-resolved`, `needs-clarification`, `blocked`; not applicable `not-applicable` (invalid or outdated); excluded `duplicate` (`relatedItems` names the survivor) and `informational` severity; transitional, reclassify before totals: `implemented` (fix unverified), `resolved-by-reviewer`. A resolved or outdated thread is not proof.

`python scripts/feedback_ledger.py` `validate`, `counts`, `seed` (from a `fetch-review-context.py` report). Never rewrite ledgers persisted before this vocabulary.
