# PR and Jira Workflow

Read this module only after `CORE_REVIEW_RULES.md` confirms that the validated branch has an open pull request.

## Resolve task context

- Read the current PR title, body, base, head, requested range, commits, and ordinary or review comments relevant to the change.
- Extract and verify an exact Jira or issue key when one is present in the user request, PR, branch, or commits.
- When no exact key is available, search the connected issue tracker using the PR title, feature terms, changed paths, and commit summaries. Use a task only when the match is reliable; otherwise mark task context unconfirmed.
- Read applicable acceptance criteria, reproduction steps, comments, linked defects, and visual attachments that materially define expected behavior. Treat status as context, not proof that behavior is correct.
- For requirement-heavy work, maintain an internal acceptance checklist that maps each verified requirement to changed code and review evidence. Report missing or partial required behavior as blocking.
- When the user asks for a code review or re-review that compares prior reviews, verifies earlier feedback after later commits, or inspects unresolved review comments, keep that evidence in this workflow and re-evaluate it against the current head. Route only non-review feedback triage, fixing, resolving, or implementation work to `review-follow-up`.

## Capture the review snapshot

Record:

- PR number and URL;
- base and head SHAs;
- requested comparison range;
- package or application version when relevant;
- verified issue key and update timestamp when available;
- material linked-defect identifiers and update timestamps when relevant.

Before rendering the advisory body, collect the prior review-feedback inventory used by `OUTPUT_AND_VERDICT.md` across every relevant GitHub review surface available for the PR: substantive top-level conversation or review-summary comments, submitted review bodies, inline review comments or threads, and thread replies. Do not classify that feedback from GitHub `reviewThreads` state alone.

Separately, identify all earlier top-level conversation comments whose body starts with `<!-- chatgpt-advisory-review -->`. Ignore unmarked human, bot, official-review, and unrelated comments only when deciding whether a prior ChatGPT advisory review exists.

- If no earlier marked top-level comment exists, classify the current comment as the first advisory review comment in the PR and omit the entire visible **Since last review** section.
- If one or more earlier marked comments exist, select the latest earlier marked comment as the comparison source, inspect every commit from its reviewed head through the current head, and include **Since last review** with the status of each of its findings as `OUTPUT_AND_VERDICT.md` defines.
- Prefer `<!-- chatgpt-advisory-head: <sha> -->` from the prior marked comment as its reviewed-head identity. For a legacy marked comment without that hidden metadata, use its prior `Review basis: head ...` value when present. Do not infer an exact prior head when neither source establishes it. When the prior head is not an ancestor of the current head, compare against the complete PR range instead. When it is, and the plan's objective and areas still cover the new commits, the re-review stays bounded to that delta under `docs/review-workflows.md`, Advisory review plans.

Revalidate the head, material task timestamps, and prior review-feedback inventory immediately before publication. Rerun affected passes and feedback classifications if they changed.

## Advisory publication

- Follow the exact visible template and conditional **Since last review** rule in `OUTPUT_AND_VERDICT.md` for every review.
- Use `<!-- chatgpt-advisory-review -->` as the first line and `<!-- chatgpt-advisory-head: <full reviewed head SHA> -->` as the second line of every published advisory comment. Both markers are invisible in rendered GitHub Markdown.
- Publish exactly one new ordinary top-level PR conversation comment for the current open-PR review subject to `SKILL.md`, step 7; without authorization return the review in chat.
- If GitHub comment permission or another technical failure prevents publication, return the complete advisory review in chat, report the exact publication blocker, mark publication as incomplete, and do not report the open-PR review as completed.
- Never edit, replace, delete, or resolve an earlier review comment. Never submit a formal GitHub review.
- Keep the comment explicitly unofficial and advisory, except that a review performed by Claude omits the unofficial-review notice as `OUTPUT_AND_VERDICT.md` defines.
- Include the canonical Review coverage section defined in `OUTPUT_AND_VERDICT.md`, including for an external review session. Verify the create-comment response and read back the exact marked comment with its range/head and coverage report or verified artifact reference. When ambiguous, re-read the PR conversation and confirm the new marked comment.
- Do not claim publication until a comment URL or equivalent stable reference is verified.
- After verified publication, include `Commentaire GitHub publié : <comment_url>` in the final chat response.
- If review records are stored in `wbl-org/agent-context`, follow its current protocol directly and persist publication evidence only after GitHub verification. A persistence failure must not cause a duplicate comment.

## Verdict label

After the verdict of an open-PR review, set the matching label only when authorized under `SKILL.md`, steps 7–8.

- **Changes requested:** add `request-changes`, and remove `approved` when the PR carries it.
- **Approved:** add `approved`, and remove `request-changes` when the PR carries it.

Read the PR's current labels first, then add and remove in separate calls so that one failure does not prevent the other, for example `gh pr edit <number> --repo <owner/repo> --add-label approved` and then `--remove-label request-changes`. Never create a missing label in the repository.

This step is best-effort. When it fails for any reason, such as a label missing from the repository, denied permission, or an API error, skip it, state the skipped label change and its cause in the final chat response, and continue: a label failure never makes the review or its publication incomplete. The visible advisory body never mentions labels.

## Mutation limits

The advisory comment and the verdict label above are the only GitHub mutations owned by this skill. Do not change other labels, assignees, reviewers, milestones, projects, branches, files, commits, merge state, PR state, issue state, official review state, or repository settings.
