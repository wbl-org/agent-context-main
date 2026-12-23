---
name: pr-reviewer
description: "Reviews or re-reviews a GitHub pull request, branch or commit range as an unofficial advisory reviewer. Use when asked for a new review, a verdict on merge readiness, or a re-review of a changed head against earlier feedback. Finds blocking defects and non-blocking improvements, checks task fit and validation evidence. Triage or implementation of existing review comments belongs to review-follow-up; explicit built-in review commands remain with their named owner."
compatibility: Requires read access to the target repository and, when applicable, connected issue-tracker or company-knowledge sources. Publishing an advisory PR comment requires GitHub comment permission; setting the verdict label requires pull-request label permission.
---

# PR Reviewer

## Purpose

Perform one evidence-based advisory code review or re-review of an exact pull request, branch, or commit range. Review code and repository state without editing application files or changing official GitHub review state.

## Routing

- Use this skill for every PR, branch, commit, or requested-range code review, including re-reviews after later commits, comparisons with an earlier review, and verification of prior feedback when the requested outcome is a new advisory code-review verdict.
- When the user explicitly names a runtime's built-in review command, run that command instead; this skill owns every other advisory review.
- Route to `review-follow-up` only when the requested outcome is non-review handling of existing feedback, such as triage, implementation, fixing, resolving, or closing feedback without performing a code review.
- Route other implementation requests to `task-resolver` or `bug-fixer`, failing GitHub Actions investigation to `gh-fix-ci`, and dedicated test changes to the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root.

## Workflow

Use **resolve -> read -> review -> verify -> publish -> report**:

1. Read `references/REVIEW_GUIDE.md` and the modules its reading table requires. Consume the verified review-plan path and run ID from `review-planner` (or the latest plan for a bounded re-review), as `docs/review-workflows.md` defines. Independently revalidate and expand coverage as needed; the plan supplies no findings or verdict.
2. Resolve the exact repository, PR or branch, base, head, and requested diff range without replacing an explicit target.
3. Inspect repository content through the verified target context: consume its verified local checkout without preparing or repairing checkouts in this skill.
4. Read applicable repository instructions and documentation, then gather the live GitHub, Jira, company, runtime, and external technical evidence materially needed for the review.
5. Inspect every in-scope changed file and applicable review pass. Report only issues introduced by or directly caused by the requested range.
6. Revalidate the target head and task context before deciding the verdict.
7. For an open PR, publish exactly one new ordinary top-level advisory summary comment when authorized under `docs/permission-profiles.md` (Commits, reviews, and follow-ups). Under `ask`, obtain authorization for the comment and label together unless already explicitly requested; under `trusted`, apply the invoked skill's grant. Honor explicit read-only limits. If authorization is withheld or a technical failure prevents publication, return the full review in chat and report publication as not performed or incomplete. Verify the resulting comment URL. Never submit an official GitHub review.
8. For an open PR with the required publication authorization, set the verdict label as `references/PR_AND_JIRA_WORKFLOW.md` defines: `request-changes` for **Changes requested** or `approved` for **Approved**, removing the opposite label. This step is best-effort: when it fails, skip it, state the cause in chat, and continue.
9. Return the reviewed target, verdict, scorecard, findings, validation evidence, limitations, label outcome, and verified publication URL when a comment was posted.

## Boundaries

- Keep branch history and repository contents read-only. Do not edit files, create commits, move refs, rebase, reset, amend, squash, force-push, merge, or change PR or issue metadata, except for the verdict label of step 8.
- Do not duplicate repository-specific test, localization, formatting, version, or architecture rules. Read them from the current target repository.
- When review records are persisted, follow the current `wbl-org/agent-context` repository protocol directly. Do not embed that protocol here and never create or modify an implementation plan during an advisory review.
- Do not treat workflow status alone as a code-review finding, except missing or failed end-to-end evidence for an application change, as `references/REVIEW_PASSES.md` defines it. Report the underlying in-scope code or test defect when one is proven.
- Do not approve while a material in-scope file or contract remains unverified.
- Score the six criteria of the rubric in `references/OUTPUT_AND_VERDICT.md`, each out of 10 with a note on what could be improved. Approve only when every criterion scores strictly above 9/10.

## Maintenance

Durable changes to this skill: `.agents/skill-maintenance.md` (Agent Context) and `skill-updater`.
