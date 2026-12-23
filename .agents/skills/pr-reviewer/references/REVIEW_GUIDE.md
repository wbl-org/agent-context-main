# Review Guide

Use this guide for any advisory code review or re-review of a pull request, branch, commit, or requested range. Prior-review and feedback evidence stay in this workflow when the requested outcome is a new code-review verdict.

## Reading table

| Module | Covers | Read |
|---|---|---|
| `CORE_REVIEW_RULES.md` | target resolution, source use, repository documentation, review scope, workspace handoff, freshness, and read-only limits | every review, first |
| `PR_AND_JIRA_WORKFLOW.md` | open-PR metadata, Jira and visual task context, advisory-comment publication, the verdict label, and GitHub mutation boundaries | only after `CORE_REVIEW_RULES.md` confirms that the validated branch has an open pull request |
| `REVIEW_PASSES.md` | complete-file coverage, correctness and risk passes, repository-defined test expectations, and residual limitations | every review |
| `OUTPUT_AND_VERDICT.md` | severity, the six-criterion scoring rubric (each /10, pass strictly above 9), unofficial verdict, canonical advisory output, publication evidence, and final quality gates | every review; apply after the review passes and freshness checks |

## Execution order

1. Apply `CORE_REVIEW_RULES.md` to resolve the exact target, scope, repository instructions, evidence sources, package context, and read-only boundaries.
2. When an open PR exists, apply `PR_AND_JIRA_WORKFLOW.md` to resolve task context, capture freshness, and publish the advisory summary.
3. Apply every relevant technical and test pass in `REVIEW_PASSES.md`.
4. Revalidate the head and task snapshot.
5. Apply `OUTPUT_AND_VERDICT.md`, verify authorized publication for an open PR, set the best-effort verdict label of `PR_AND_JIRA_WORKFLOW.md`, and report the result.

## Invariants

- The review is unofficial and advisory. Do not submit a formal GitHub review or change repository, PR, issue, label, branch, or file state, except for the best-effort verdict label of an open PR defined in `PR_AND_JIRA_WORKFLOW.md`.
- Review only the requested range and issues introduced by or directly caused by that range.
- Use live repository and task evidence; do not review from memory or stale persisted conclusions.
- Apply the current instruction hierarchy. Repository-specific rules come from the reviewed target, not from duplicated skill policy.
- Use company knowledge or public technical sources only when they materially help establish expected behavior or validate an external fact. Public research is not mandatory when repository and task evidence are sufficient.
- For an open PR, publish one new marked ordinary top-level advisory comment only as authorized by `SKILL.md`, step 7. When permission is withheld or a technical failure prevents publication, return the complete review in chat and report the actual publication status. Verify the comment URL before claiming publication.
- If review state is persisted, follow the current `wbl-org/agent-context` protocol directly. Persisted state is historical context, not review authority, and this skill never creates or changes `implementation-plan.md`.

## Follow-up boundary

Keep the work in `pr-reviewer` whenever the requested outcome is a code review or re-review, including:

- re-review after new commits;
- compare an earlier review with the current head;
- verify whether blocking or non-blocking feedback was addressed as part of a new review verdict;
- inspect unresolved review threads or comments as evidence for the current review.

Route to `review-follow-up` only when the requested outcome is handling existing feedback without performing a code review, such as triage, implementation, fixing, resolving, or closing feedback.

## Maintenance

Add durable review rules to the module that owns them. Update this index only when loading order, module responsibilities, routing, or an invariant changes. Remove superseded wording rather than preserving competing versions.
