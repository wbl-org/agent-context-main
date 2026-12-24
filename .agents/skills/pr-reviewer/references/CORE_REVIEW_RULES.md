# Core Review Rules

Apply these rules to every advisory code review or re-review.

## 1. Resolve the target

- Respect an exact repository, PR, branch, tag, commit, file, line, or comparison range supplied by the user.
- Validate explicit refs directly. Do not replace them with a newer-looking branch or PR.
- When the user requests the latest reviewable work without naming a target, inspect open PRs authored by `WBLD4A` and choose the PR containing the newest commit authored or committed by `WBLD4A`, using commit date rather than PR activity or number. Ask only when the available evidence cannot map that commit reliably to one target. With the Agent Context checkout and `gh` available, run its `scripts/pr_change_inventory.py latest --repo <owner/repo>`; it applies this rule and exits 1 with the candidates when no pull request or several qualify.
- Determine the base, head, and requested range before reviewing. By default, a pull-request or branch review covers the complete cumulative branch range from the validated base (or validated merge base for a branch without an open PR) through the current head, including every commit. Use a narrower range only when the user explicitly requests one.
- Search for an open PR whose head exactly matches the validated branch, for example with `pr_change_inventory.py for-branch --repo <owner/repo> --branch <branch>`. Continue as a branch-only review when none exists.
- If the request is a re-review, prior-feedback comparison, or post-commit code review, keep it in this skill. Treat prior reviews and feedback as evidence, re-evaluate them against the current head, and avoid repeating findings that current evidence shows are resolved. Route only non-review feedback handling to `review-follow-up`.

## 2. Obtain repository evidence

- Follow the verified context's declared repository-file source, its verified local checkout. Never create or repair a checkout in an advisory review.
- Do not clone, fetch, switch, reset, clean, stash, create worktrees, or select checkout reuse in this skill.
- Read the current target repository instructions and relevant documentation before judging implementation choices. Start with high-level files such as `README*`, `AGENTS.md`, `CLAUDE.md`, `.codex/**`, `.claude/**`, documentation indexes, and module-level guides, then follow only references relevant to the changed paths.
- When the Agent Context checkout or snapshot is available, also read the protected repository scope that the instruction resolver returns for the reviewed repository and the `Review` project, such as its repository review guidance. Those files orient the review; the reviewed revision's own files win when they differ.
- Inspect surrounding source, callers, tests, types, contracts, configuration, migrations, and history only as needed to understand the requested diff.
- Treat uploaded instruction archives as fallback or explicit override context, not as a replacement for accessible branch-local files.

## 3. Use supporting sources proportionally

- Use live GitHub metadata, commits, comments, and reviews to establish the current target and relevant PR context.
- Use Jira or another issue tracker when the task or PR identifies a related issue, acceptance criterion, reproduction, screenshot, or linked defect.
- Use connected company knowledge when internal terminology, product behavior, configuration, deployment, or operating expectations are materially relevant.
- Use current official or primary public sources when an external framework, library, browser, platform, standard, security rule, or API fact is material and may have changed. Keep public queries generic and exclude non-public information.
- Do not impose a mandatory wiki or public-web pass when current repository and task evidence are sufficient.

## 4. Preserve read-only boundaries

- Never edit repository files or metadata, create commits, move refs, rebase, reset, amend, squash, force-push, merge, or change labels, assignees, milestones, projects, PR state, issue state, or official review state, except for the verdict label of an open pull request.
- Treat branch history as evidence. When stale base or conflicts affect the review, report the condition and the required user action without changing history.
- GitHub comments are writable only for the single ordinary advisory summary on an open pull request, and labels only for its best-effort verdict label, both described in `PR_AND_JIRA_WORKFLOW.md`; without an open pull request, no GitHub comment or label is written.

## 5. Establish review scope

- Inventory every changed file and determine whether it existed on the base branch. `pr_change_inventory.py inventory --repo <owner/repo> --pr <number>` lists each file's status, `existedOnBase`, and line counts; `--base <ref> --head <ref>` does the same for a range in a local checkout; add `--repository <checkout>` when the command runs from another directory, such as the Agent Context checkout.
- Report only issues on changed lines or issues directly caused by the requested changes. Do not report unrelated pre-existing defects. One exception: an untranslated string or missing translation key on a page the change affects is reported even when it predates the change (`REVIEW_PASSES.md`, Frontend string translation).
- Read surrounding code for context, but keep findings tied to the requested range.
- Determine repository-defined test, localization, formatting, version, security, and architecture requirements from current repository documentation and configuration. Do not use a hardcoded path or version matrix from this skill.
- A cumulative integration pass may inspect the broader PR only when needed to validate contracts, persistence, or acceptance behavior introduced by the requested range.

## 6. Capture and revalidate freshness

- Record the reviewed head, base, requested range, package or application version when relevant, and task update timestamp when available.
- Immediately before the verdict and publication, re-read the target head and material task context.
- If the head or task context changed, inspect the new evidence and rerun affected review passes before publishing.
- Do not approve a stale snapshot.

## 7. Handle limitations and failures

- Exhaust targeted file, symbol, patch, base/current, caller, and test reads before declaring an area unverified.
- Continue independent review work when one area is blocked. Report only the residual path and exact symbol with the concrete access or tooling limitation.
- Do not approve while a material in-scope area remains unverified.
- If an installed skill causes an unintended stop, use `skill-updater` to repair that skill and resume from the last safe review point. Do not classify denied permission or unavailable external systems as a skill defect unless handled incorrectly.
