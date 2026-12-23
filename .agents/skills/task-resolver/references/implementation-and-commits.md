# Implementation and validation

## Scope

- Implement only the verified and planned task scope.
- Make the smallest complete change that satisfies every applicable acceptance criterion.
- Inspect enough surrounding code, callers, contracts, persistence paths, and configuration to preserve existing behavior outside the requested change.
- Include all directly required source, schema, migration, configuration, documentation, and caller updates.
- Avoid unrelated refactors, dependency upgrades, formatting sweeps, generated-file churn, or cleanup.
- Preserve repository style, naming, localization, indentation, line endings, and architecture outside intentional edits.
- When the repository has frontend localization, translate every user-visible string of every page your change adds, modifies or affects, including strings that predate it, in every maintained language, per `code-quality/frontend-authoring-rules.md` (Frontend string translation).

## Specialist delegation

- Route a discovered software defect to `bug-fixer` when root-cause diagnosis and regression correction become the primary work.
- Route prior review feedback or unresolved comment work to `review-follow-up`.
- Route GitHub Actions failure diagnosis and repair to `gh-fix-ci`.
- Invoke the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root when new, repaired, or substantial automated tests are required. Pass the verified workspace, current plan, affected behavior, and implementation context.
- Route commit, push, or pull-request publication to `yeet` after implementation and validation are complete.

Do not copy those skills' preflight, test matrices, commit rules, concurrency procedures, or output contracts into this module.

## Implementation workflow

1. Reproduce or trace the requested current behavior from verified evidence.
2. Identify the smallest responsible code and contract surface.
3. Apply the planned change in the verified workspace with targeted edits.
4. Check directly affected cross-layer contracts, asynchronous state, lifecycle, validation, persistence, database, or migration behavior only when relevant to the task.
5. Delegate test work when required; otherwise run the repository's existing targeted checks relevant to the touched area.
6. Reread changed sections and inspect the final diff for correctness, completeness, unintended churn, and opportunities for safe local simplification.
7. Revalidate acceptance criteria and the live target snapshot before reporting completion.

## Validation

- Follow the repository's current documented commands and version-specific requirements.
- Prefer focused tests, type checks, builds, lint, SQL checks, or manual flows tied to the changed behavior.
- Never invent unavailable infrastructure or claim a test passed when it did not run successfully.
- Report exact environment, permission, dependency, database, browser, device, or connector limitations.

## Mutation limits

- Modify application files only in the verified workspace and only for the requested implementation.
- Do not create commits, push, open pull requests, or move remote refs in this skill; delegate publication to `yeet`.
- Do not modify GitHub comments, reviews, labels, states, assignees, milestones, projects, or repository settings.
- Do not rewrite branch history.
- Do not provide raw unified diffs as the final fallback. When writes are blocked, provide exact file and symbol instructions with replacement snippets when useful.
