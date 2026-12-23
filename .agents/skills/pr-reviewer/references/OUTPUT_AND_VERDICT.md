# Output and Verdict

Apply these rules only after all required review passes and freshness checks are complete.

## Contents

- Severity
- Scoring rubric
- Unofficial verdict
- CI boundary
- Review feedback accounting
- Advisory output
- Review coverage publication
- Final quality gate

## Severity

Tag every finding with exactly one severity:

- `🔴 Critical` — blocking: broken behavior, security or privacy defects, or data-loss or corruption risk.
- `🟠 Major` — blocking: significant logic, error-handling, task-fit, or contract gaps, tests that current repository rules make mandatory but that are missing or do not cover the changed behavior or its important edge cases (name the missing cases), missing or insufficient end-to-end test evidence for an application change as `REVIEW_PASSES.md` defines it, and unresolved prior blocking findings.
- `🟡 Minor` — non-blocking: real but lower-impact issues, optional but useful coverage, and maintainability concerns worth fixing soon.
- `🔵 Nit` — non-blocking: style, formatting, or low-risk clarity improvements.

`🔴 Critical` and `🟠 Major` are the blocking severities; `🟡 Minor` and `🔵 Nit` never block approval on their own. Repository-defined rules may fix the severity of specific cases, such as a version-gated test requirement; apply them from the reviewed repository and its resolved repository scope. When a change is genuinely untestable, such as build or packaging configuration, documentation, generated code, or mechanical formatting, say so instead of reporting missing tests.

A material residual inspection limitation is blocking for the verdict even when it is not itself a code defect.

## Scoring rubric

Score every review on the same six criteria, each out of 10 in steps of 0.5. Score from the evidence of the review passes, never from impression, and score the requested range only.

| Criterion | What it measures |
| --- | --- |
| Correctness | Behavior is right for the intended inputs, edge cases, and state transitions, and errors, failures, concurrency, and boundary conditions are handled and reported explicitly. |
| Task fit | The change delivers the stated requirements and acceptance criteria, with no missing or unrequested scope. |
| Regression safety | Existing behavior, consumers, contracts, and interactions stay intact; the regression analysis is complete. |
| Security and privacy | No injection, authorization, secret, data-exposure, or data-loss or corruption risk. |
| Tests and evidence | Mandatory tests and end-to-end evidence cover the changed behavior and its important edge cases, as `REVIEW_PASSES.md` and the repository require; a genuinely untestable change is scored on its other evidence, not penalized. |
| Maintainability and conformance | The design is simple, consistent with the surrounding code, duplicates nothing, and stays readable, and repository instructions, conventions, localization, formatting, version rules, and documentation are respected. |

Score caps follow the findings, so a score never contradicts the severity of a finding in that criterion:

- a `🔴 Critical` finding caps its criterion at 4;
- a `🟠 Major` finding caps it at 8;
- a `🟡 Minor` finding caps it at 9.5;
- a `🔵 Nit` finding caps it at 9.5, so it never fails a criterion on its own;
- a material area of that criterion that could not be verified caps it at 9;
- a finding is assigned to the one criterion it harms most, and counts against another only when it independently harms that one.

Severity comes first, including any repository-defined rule that fixes or downgrades the severity of a case, and the cap follows the resulting severity. A score of 9 or below requires a `🔴 Critical` or `🟠 Major` finding, or an unverified material area, in that criterion; without one, the criterion scores at least 9.5. A criterion passes only when its score is strictly above 9, so 9.5 or 10. Give 10 only when that criterion has no finding and nothing remains to improve. Never round up, and never raise a score to reach the pass threshold.

For every criterion scoring below 10, write what could be improved: one sentence naming the concrete, actionable change that would reach 10. A criterion at 10 needs no note. These improvement notes are not findings: they carry no severity, never enter the **Findings** table, and obey the recommendation rule below, so list only changes you recommend. An improvement that corresponds to a finding names that finding's path and line.

## Unofficial verdict

Use exactly one verdict:

- **Approved** when every one of the six criteria scores strictly above 9, no blocking finding remains, and every material in-scope area was inspected sufficiently.
- **Changes requested** when any criterion scores 9 or below, any blocking finding remains, or a material area could not be verified.

The two conditions agree by construction: a blocking finding or an unverified material area caps its criterion at 8 or 9, so check both and report the lower outcome.

The verdict is advisory only. Do not submit a formal GitHub review or change PR metadata. For an open PR, the only exception is the best-effort verdict label that `PR_AND_JIRA_WORKFLOW.md` defines.

## CI boundary

A workflow, check, runner, or job status is never a review finding and never makes the verdict `Changes requested` or a finding blocking, under the CI rule of Agent Context `.agents/preferences.md`; a failed or pending CI job only supplies no end-to-end evidence under "End-to-end test evidence" in `REVIEW_PASSES.md`. When CI evidence proves an in-scope code or test defect, report the underlying defect at the changed path. Keep CI or runner limitations out of the advisory PR comment; mention them in the final chat response only when they materially limit validation.

## Review feedback accounting

Before rendering the advisory body of an open PR, build the prior review-feedback inventory from all relevant review surfaces:

- substantive top-level PR conversation or review-summary comments that contain findings, status, or actionable feedback;
- submitted review bodies;
- inline review comments or threads and their replies.

Exclude review-trigger prompts, empty review containers, administrative-only events, reactions, and purely informational entries that contain no classifiable review requirement. A summary comment may contribute several distinct requirements. Deduplicate repeated feedback by requested behavior or root cause.

Classify each distinct requirement against the current reviewed head and available evidence:

- **resolved:** the current code and evidence fully satisfy the requested behavior;
- **unresolved:** the feedback is still open, only partially resolved, needs clarification, or is blocked;
- **not applicable:** current evidence proves the feedback is invalid, outdated, or no longer applicable to the current target.

GitHub thread `isResolved`, outdated state, anchors, and resolver metadata are supporting evidence only; they do not determine the classification by themselves. Use the classification as review evidence: never repeat resolved feedback as a current finding, and report an unresolved requirement as a current finding only when current-head evidence establishes it under the review passes. If a material review surface, required pagination, thread replies, or resolution evidence cannot be verified, treat the missing coverage as a material inspection limitation.

When the requirements are recorded in a feedback ledger, map its statuses this way: `verified` is resolved; `open`, `outdated-but-applicable`, `partially-resolved`, `needs-clarification`, and `blocked` are unresolved; `not-applicable` is not applicable.

## Advisory output

Use the following visible template for every advisory review. It follows the visible layout of the official Claude Code review summary while keeping the rules of this skill. For an open PR, publish one ordinary top-level comment with this visible structure only when authorized under `SKILL.md`, steps 7–8. A review request alone does not authorize publication under `ask`; honor explicit read-only limits. When authorization is withheld or not obtained, or when no open PR exists, complete the review in chat without hidden comment metadata and report publication as not performed when applicable. If authorized publication fails technically, return the same complete review in chat without hidden comment metadata and report publication as incomplete.

For a published PR comment, place the stable review marker first and the reviewed-head marker second; both are HTML comments and are not part of the visible template:

```markdown
<!-- chatgpt-advisory-review -->
<!-- chatgpt-advisory-head: <full reviewed head SHA> -->
## Review Summary

> Unofficial review: This is advisory only. Claude Code owns the official PR review outcome.

**Verdict:** Approved / Changes requested

<One short sentence explaining the verdict.>

### Scorecard
| Criterion | Score | What could be improved |
| --- | --- | --- |
| Correctness | 9.5/10 | One sentence naming the change that would reach 10. |

**Criteria at 10/10:** Task fit, Regression safety, Security and privacy, Tests and evidence, Maintainability and conformance.

**Pass threshold:** every criterion above 9/10. <Pass, or the failing criteria with their scores.>

**Detected package version:** <version> (<effect of the repository version gate on test requirements>)

**Since last review:**
- Fixed: `<severity>` <prior finding>
- Partially fixed: `<severity>` <prior finding>
- Not fixed: `<severity>` <prior finding>
- No longer applicable: `<severity>` <prior finding>

### Review coverage

- Range: `<full base SHA>..<full head SHA>`
- Head: `<full head SHA>`
- Inspected paths/statuses: <inventory, including deletions and both rename endpoints>
- Affected contracts: <inspected contracts/consumers>
- Rules and review passes: <applicable bundle sections/rules and completed passes>
- Plan requirements: <covered requirements or not applicable with reason>
- End-to-end evidence: <each planned, fallback or added journey with its accepted evidence source and tested head (or `deferred until approval` with its test code reviewed statically), journeys added by this review, changed behaviors the plan omitted, or the infrastructure-only exemption and its basis>
- Prior findings: <dispositions or not applicable with reason>
- Residual omissions: <explicit list or none>

### Findings
| Severity | File | Issue |
| --- | --- | --- |
| `🟠 Major` | `path/to/file.ext:line` | Short summary of the issue. |

**Blocking items:**
- [ ] `🔴 Critical` or `🟠 Major` `path/to/file.ext:line` — issue, impact, and required fix.

**Non-blocking suggestions:**
1. `🟡 Minor` or `🔵 Nit` `path/to/file.ext:line` — suggestion and recommended change.
```

Rules:

- Keep `<!-- chatgpt-advisory-review -->` as the first line and `<!-- chatgpt-advisory-head: <full reviewed head SHA> -->` as the second line of every published advisory comment. These hidden lines do not change the visible template.
- Never add the official reviewer's `<!-- claude-reviewed-head: ... -->` marker or any other reviewer's marker. The official review uses its own marker to select its re-review range, so an advisory comment that carried it would corrupt that range.
- The visible body must start with `## Review Summary`, followed by the unofficial-review notice, and keep the exact visible section order shown above. Do not include unused placeholder sections or the template's sample rows.
- When Claude performs the review (the `claude-local` or `claude-app` runtime profile), omit the unofficial-review notice line: the review is Claude's own, so `**Verdict:**` follows `## Review Summary` directly, with no other notice or attribution in its place. Every other runtime keeps the notice.
- Write one short sentence under the verdict that explains it.
- Always include the **Scorecard**, scoring all six criteria as `<n>/10`. When every criterion is 10/10, replace the table, the **Criteria at 10/10** line, and the **Pass threshold** line with the single line `**Scorecard:** all six criteria 10/10 (pass threshold: above 9/10).` Otherwise the table lists only the criteria below 10, in the rubric's order, each with its one-sentence improvement note; the **Criteria at 10/10** line names the others, and the **Pass threshold** line follows. The sample row and scores are placeholders: never copy them. The scorecard is the only place improvement notes appear, and a failing criterion's note must name the change that lifts it above 9, tied to the finding that capped it when there is one. The verdict must follow the scorecard: `Approved` only when every score is above 9.
- Include **Detected package version** only when a repository-defined version gate relaxes or skips the test requirements of the reviewed head, such as skipped unit-test requirements; otherwise omit the line. Determine the version from the reviewed head, not from the base branch.
- Include **Since last review** only when the current PR already contains at least one earlier top-level conversation comment whose body starts with `<!-- chatgpt-advisory-review -->`. If no such earlier comment exists, this is the first advisory review comment in the PR: omit the `**Since last review:**` line and its entire list. For branch-only or chat-only reviews without a verified earlier marked PR review, omit the section as well.
- When **Since last review** is included, compare against the latest earlier marked advisory comment. Prefer its hidden `chatgpt-advisory-head` SHA; for legacy marked comments without that metadata, use the prior `Review basis: head ...` value when present. If the exact prior head cannot be established, or it is not an ancestor of the current head after a rebase or force-push, review the complete PR range, summarize only differences directly supported by current GitHub evidence, and report the comparison limitation in chat rather than inventing a baseline.
- List every finding of that earlier comment exactly once under **Since last review**, with exactly one status (Fixed, Partially fixed, Not fixed, or No longer applicable) and its prior severity tag. For a legacy prior finding without a tag, keep its prior blocking or non-blocking class and choose the tag within that class from the severity definitions above. Re-evaluate blocking and non-blocking prior findings alike across the complete range since that comment.
- A prior finding that is Partially fixed or Not fixed must also appear exactly once under **Findings** and in the matching **Blocking items** or **Non-blocking suggestions** section, keeping its prior severity: a non-blocking finding is not promoted merely because it is carried forward. Fixed and No longer applicable prior findings are not repeated as current findings.
- Every finding carries its severity tag. When findings exist, the **Findings** table indexes every blocking item and non-blocking suggestion exactly once, ordered by severity (`🔴`, `🟠`, `🟡`, `🔵`); the sections below it give the detail. When there are no current findings, replace the entire **Findings** section with the standalone line `No findings found`: omit the `### Findings` heading and the table, including its header and separator rows.
- Under **Blocking items**, list every `🔴 Critical` and `🟠 Major` finding as an unchecked checklist entry. When there is none, write exactly `No blocking items.` under the label.
- Under **Non-blocking suggestions**, list `🟡 Minor` and `🔵 Nit` findings as a numbered list, carried-forward unresolved findings included. Omit the section when there is none.
- Include a non-blocking finding only when you recommend implementing the change. If analysis concludes that the change is not worth implementing, is too speculative, or should be deferred unless future evidence establishes a real problem (for example, keep the PR focused unless profiling shows an issue), omit it entirely from the advisory output rather than surfacing it as a suggestion. Do not impose a suggestion quota.
- Use path-first findings and changed-line numbers when available; otherwise name the exact symbol. Be concise and specific, skip praise-only remarks, and do not comment on unchanged code.
- Do not add separate visible `Review basis`, `Validation`, `Review limitations`, review-thread counts, official review actions, label outcomes, implementation plans, raw research logs, or workflow-status narratives to the advisory body. The required `### Review coverage` section is the sole exception for the reviewed range and bounded coverage/omissions. Report validation evidence and material limitations in the final chat response instead; the end-to-end evidence, the journeys it added and the infrastructure-only exemption belong to the coverage section's End-to-end evidence field.
- Do not include Jira ticket keys in the advisory PR comment. Refer to the underlying requirement without reproducing the issue key.
- When publication is authorized and succeeds, verify the comment URL and include `Commentaire GitHub publié : <comment_url>` in chat. When authorization is withheld or not obtained, report that publication was not performed and do not write the verdict label.
- If publication is technically blocked, include the exact blocker in chat and state that publication and the open-PR review remain incomplete; do not use completed language.

## Review coverage publication

This section owns the advisory producer/consumer contract. Every new advisory summary, including a direct invocation or an external review session, includes exactly one `### Review coverage` section after the scorecard and optional version/comparison lines, before findings (or `No findings found`). Keep the two existing hidden markers first and second; the coverage Head must equal the reviewed-head marker on a published comment. Use the actual reviewed range (full base and head SHAs), including the validated prior head for a bounded re-review. Never report requested but uninspected items as inspected.

Use the inline report in the template by default. List actual inspected changed paths and statuses, including both rename endpoints and deleted paths, affected contracts, applicable rules/bundle sections and completed review passes, plan requirements, end-to-end evidence (a changed behavior the plan omitted, with its fallback journey, goes here and is not a residual omission when that journey has passing evidence) and prior unresolved finding dispositions. Identify genuinely inapplicable categories with a reason. Explicitly list every residual omission or write `none`; uncertainty is not coverage. A material omission blocks approval under the verdict rules.

When the report is too large, replace the six inventory bullets (Inspected paths/statuses through Prior findings) with a single `- Coverage artifact: <immutable commit-pinned GitHub file URL>` bullet. Keep Range, Head and Residual omissions inline. The referenced report must already exist through an authorized evidence workflow, be readable by the consuming controller, and contain all the inline report fields including the same full range, head and omissions. Verify the exact artifact contents before publishing; use inline coverage if the reference is unavailable. Do not create an extra comment, mutate official review state, disclose secrets, or publish otherwise prohibited evidence to satisfy this format. If neither format can safely carry sufficient coverage, state the omission and do not approve.

A resumed controller reads the exact published comment body and resolves any artifact through authorized read access. A missing or duplicate section, malformed or mismatching range/head (including mismatch with the hidden marker), missing or unreadable artifact, missing fields or required entries, or unresolved material omission cannot establish approval, even if the scores pass. Compare the report with the required current range, inventory, applicable rules, plan and prior findings; do not infer coverage from a verdict or a link alone. Historical comments without coverage remain usable as prior feedback, not as new approval evidence. Use a complete matching independent result to resume without launching another review merely because the original worker context ended.

## Final quality gate

Before reporting completion, confirm:

- the exact target, range, head, and material task context are current;
- all changed files and applicable passes were completed or have explicit residual limitations;
- regression analysis accounts for intended changes, preserved behavior, affected consumers, and applicable interaction scenarios; the final chat response summarizes the coverage, evidence, and unverified limits without claiming broader absence of regressions;
- findings are distinct, actionable, tied to the requested range, and tagged with one severity, and every non-blocking suggestion is a change you recommend implementing;
- the verdict follows the severity rules and the scoring rubric: all six criteria are scored from evidence, within the caps of their findings, each below-10 score carries a concrete improvement note, and `Approved` shows every score strictly above 9;
- the mandatory visible advisory template was used, with its **Scorecard** and **Pass threshold** line, or the single-line scorecard when every criterion is 10/10: when findings exist, the **Findings** table indexes every listed finding once in severity order; otherwise, the standalone line `No findings found` replaces the entire **Findings** section with no heading or table; **Since last review** was omitted for a first marked advisory review comment, and on a re-review lists every prior finding once with one status and its preserved severity;
- for a published advisory comment, the hidden markers are the two `chatgpt-advisory-*` lines, and no other reviewer's marker appears;
- the required Review coverage section follows the canonical publication contract, matches the actual range/head, and any artifact was read and verified; material omissions are incompatible with approval;
- no prohibited repository or GitHub mutation occurred;
- for an open PR, authorized publication was verified by comment URL, or a technical publication blocker is reported as incomplete; when authorization was withheld or not obtained, the review is complete in chat and publication is reported as not performed;
- for an open PR, the authorized verdict label was set and the opposite label removed, or the skipped label change and its cause are stated in chat; no label is written without authorization under `SKILL.md`, steps 7–8;
- any persisted review record followed the current `agent-context` protocol and no implementation plan was created or modified.
