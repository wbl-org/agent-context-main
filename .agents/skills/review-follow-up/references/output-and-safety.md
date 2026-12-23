# Output and Safety

## Contents

- Compact AI review counts
- Triage-only output
- Fix follow-up output
- Codex-prompt handoff
- Mutation boundaries
- Completion checklist

## Compact AI review counts

Every normal triage-only and fix-follow-up response must include one brief line near the status summary:

```text
AI review entries: <raw> · feedback: resolved <n> · unresolved <m>
```

`<raw>` is the number of substantive Claude, ChatGPT, Codex, and GitHub Copilot review entries counted before deduplication under `thread-aware-review-context.md`. Do not inflate it with empty submitted-review containers, review-trigger prompts, administrative events, or duplicate representations of the same GitHub object.

`resolved` and `unresolved` are counts from the deduplicated actionable feedback ledger after current-code classification. Count `Resolved` items as **resolved**. Count `Still open`, `Partially resolved`, `Needs clarification`, and `Blocked` items as **unresolved**. Keep `Duplicate`, `Invalid or outdated`, and purely informational items in the inventory, but exclude them from both feedback totals. One raw review entry may contribute multiple ledger items, and repeated review entries about the same requirement must collapse to one ledger item.

Keep the user-facing response concise. Add reviewer subtotals only when they clarify attribution without adding a list, for example `AI review entries: 24 (Claude 14 · ChatGPT 6 · Codex 4) · feedback: resolved 16 · unresolved 5`. Omit zero subtotals when they do not help.

Thread resolution state is evidence only; use the current feedback classification after revalidating the code and later commits. If reviewer attribution or review-context completeness is limited, prefix the line with `Known` rather than presenting it as complete.

With the Agent Context checkout available and a persisted ledger, `scripts/feedback_ledger.py counts <ledger> --inventory <review_inventory.py report>` prints this line under `lines.reviewFollowUp`. It exits 1 while an item is still `implemented` or `resolved-by-reviewer`; reclassify those first.

## Triage-only output

```markdown
Review follow-up: <summary>

Target:
- Repository: <repository>
- Branch/PR: <branch and PR when available>
- Issue: <verified issue or not confirmed>

Feedback status:
- Resolved: <item and evidence>
- Still open: <item and next action>
- Partially resolved: <item and remaining gap>
- Invalid/outdated: <item and evidence>
- Blocked: <item and blocker>

Next action:
- <recommended delegated workflow or clarification>
```

Omit empty categories.

## Fix follow-up output

Use the evidence returned by the delegated implementation skills:

```markdown
Review follow-up resolved / partially resolved: <summary>

Target:
- Repository: <repository>
- Branch/PR: <branch and PR when available>
- Issue: <verified issue or not confirmed>

Feedback resolved:
- <item and evidence>

Feedback remaining:
- <item, status, owner, and exact blocker>

Changes made:
- `<path>` - <change>

Validation:
- Passed: <checks actually run>
- Not run: <checks and exact reason>

Commits or publication:
- <verified references, or omitted>

Labels:
- <verdict labels removed or left with the cause, or omitted when no commit was pushed>
```

Do not claim a repository change, test result, commit, push, PR update, or publication unless the delegated workflow verified it.

## Codex-prompt handoff

Return only the prompt. Include direct PR, issue, comment, and thread URLs plus the concise unresolved ledger. Do not copy long review bodies when URLs identify the authoritative feedback.

## Mutation boundaries

- GitHub comments and review threads are read-only from this skill.
- Do not submit an official review or modify labels, PR state, issue state, merge state, branches, files, commits, assignees, milestones, projects, or repository settings directly. The only exception is removing the `request-changes` and `approved` labels under fix follow-up step 7 of `workflow-and-modes.md`.
- Do not bypass delegated skill mutation limits.
- Do not expose non-public repository or issue content to public search.

## Completion checklist

In top-level fix-follow-up mode, execute the [owner closeout checklist](../../../../docs/mutation-finalization.md#owner-closeout-before-the-final-report) before final output. Route any authorized publication and remaining review corrections to their owners; do not return merely because delegated edits are validated. When a parent owns the delivery loop, return the feedback ledger and validated handoff to it instead. Read-only modes skip mutation closeout.

Before final output confirm that:

- the exact target and requested mode were resolved;
- complete thread-aware context was collected, or the precise completeness limitation is stated;
- all relevant feedback was deduplicated and classified from current code and later commits;
- the target head and feedback snapshot were rechecked;
- no resolved item was repeated as open;
- fix mode included every applicable blocking and non-blocking item in the delegated batch;
- fix mode did not treat `Approved`, `No blocking items`, `Ready to merge`, or equivalent as completion while actionable non-blocking feedback remained;
- fix mode removed the `request-changes` and `approved` labels the PR carried after a pushed commit edited its files, or states why a label was left;
- fresh review, implementation, CI, tests, publication, and prompt generation were routed to their owning skills;
- claims about changes and validation are supported by observed delegated results;
- no prohibited GitHub or issue-tracker mutation was performed.
