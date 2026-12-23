# Workflow and Modes

## Mode selection

Choose the mode from the user's current request. A request to re-review later commits, look for new issues, or obtain a new advisory verdict belongs to `pr-reviewer`, not to this skill; checking whether prior feedback was addressed by later commits without a verdict stays in triage-only.

### Fix follow-up

Use by default when the user provides a PR, branch, issue, unresolved feedback, or a generic follow-up request without requesting read-only output.

1. Resolve the exact target.
2. Collect complete thread-aware feedback.
3. Build one ledger containing every applicable still-open blocking and non-blocking item.
4. Group items by implementation owner:
   - defect or regression -> `bug-fixer`;
   - feature, refactor, migration, configuration, or documentation change -> `task-resolver`;
   - GitHub Actions failure -> `gh-fix-ci` only when the user asks to repair CI, otherwise a non-blocking report;
   - dedicated test work -> the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root.
5. Delegate the complete batch with verified context. The implementation skill owns workspace setup, planning, repository edits, validation, commits, and publication routing.
   - Under a local-agent profile, before the delegated work commits to the PR branch, take or check the pull request's `pr` lease and its `branch` lease (Agent Context `docs/runtime-profiles/local-agent-leases.md`, `python <Agent Context checkout>/scripts/session_lease.py`), stop when another live session holds one, and release them at the end.
   - Before a re-review is requested, the implementation owner applies the Agent Context author pre-review gate (`docs/author-pre-review-gate.md`).
6. Re-read the target head and feedback context after delegated work and after each subsequent authorized push, including deferred publication in step 8. Reclassify affected items against the verified remote head before reporting completion; do not treat a local-only fix as published.
7. After each verified push to the PR branch of a fix commit that edits files of the pull request, invalidate the previous head's `request-changes` and `approved` labels before requesting a new review, because their review verdict no longer matches the new head. Preserve a verdict verified to cover the current head. Read the PR's current labels first and remove only those it carries, one call per label, for example `gh pr edit <number> --repo <owner/repo> --remove-label approved`. Do not remove them while the commit is only local or the edits are uncommitted, and never add, create, or remove another label. This step is best-effort: when it fails, skip it, state the label left and its cause in the final response, and continue.

8. Before reporting a standalone fix follow-up complete, execute the applicable end-of-task checklist in `docs/mutation-finalization.md` (Mandatory mutation final maintenance handoff). Delegate any outstanding authorized publication before stage 8; after each such push, repeat steps 6 and 7 on the verified remote head before the applicable independent review or closure. Complete the applicable review/correction loop and reconcile the whole feedback ledger and publication state before entering stage 8 once through the top-level lifecycle. When a parent delivery owns closure, return the reconciled ledger and handoff, including any pending publication and required steps 6 and 7 after its verified push; the parent owns that reconciliation and the applicable review loop. Do not start a second finalization.

Do not defer applicable non-blocking feedback merely because blocking feedback exists. A reviewer verdict such as `Approved`, `No blocking items`, `Ready to merge`, or equivalent is not a completion gate: inspect the findings and suggestions in the same review context and keep every actionable non-blocking item in the ledger until it is fixed or has a verified exclusion. Exclude an item only when it is resolved, duplicate, invalid or outdated, outside the approved scope, unsafe, contradictory to higher-priority requirements, or blocked by a verified capability limit.

### Triage-only

Use when the user explicitly requests status, verification, analysis, chat-only output, or no code changes.

Allowed actions:

- collect review context;
- inspect later commits and current code;
- classify feedback;
- report what remains and the next action.

Do not prepare a workspace, create a plan, edit files, run implementation workflows, or mutate GitHub or issue-tracker state.

### Codex-prompt handoff

Use when the user requests a Codex prompt.

1. Resolve the exact target and collect complete review context.
2. Build the same unresolved feedback ledger used by fix follow-up.
3. Put only verified actionable context in the prompt, including direct comment or thread URLs when available instead of copying long review text.
4. Follow the coding-agent prompt rules of Agent Context `docs/delegation-context.md`.

Do not edit repository files, create commits, or mutate GitHub or issue-tracker state.

### Guide maintenance

Use when the user changes durable follow-up behavior. Invoke `skill-updater`, edit the module that owns the rule, and remove conflicting wording; `skill-updater` validates the skill, synchronizes the mirror, and installs or packages it.

## Failure handling

- Distinguish a skill defect from denied permission, unavailable systems, incomplete API data, rate limits, safety restrictions, and platform limits.
- Repair the responsible installed skill rather than changing this orchestrator automatically.
- Preserve completed evidence and delegated work, then resume from the last verified target and feedback snapshot when safe.
