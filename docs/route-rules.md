# Route rules

> Owner: stage 3 of the [mutation lifecycle](mutation-lifecycle.md)
> Scope: the rules each route of [`routing.json`](../.agents/routing.json) adds to its owner skill; read the section of the selected route before its owner acts

[Source priority](source-priority.md#source-priority) and [target defaults](source-priority.md#target-defaults) apply to every route. The selected skill owns its procedures; this file holds only route-level deltas that no skill or other document owns.

## Default actions

A one-character non-letter message ([preferences](../.agents/preferences.md)) runs the default action of the conversation's current route:

- `planning`: create or refresh an implementation plan for the exact development target resolved from the current authoritative context. An explicit target with no other requested operation is an implementation-plan request: invoke `implementation-planner`. Never substitute analysis, summary, implementation, review, testing or another operation for this default; an explicit user-requested action always wins.
- `agent-context-maintenance` and the other Skills routes: `agent-context-maintainer` inspects the repository, finds pending useful differences, validates affected contexts, updates indexes only if needed, publishes requested ready changes. Never create artificial changes.

## Route selection

- Default route `general-implementation`; use the narrower bug-fix, review-follow-up, CI-repair, fresh-review or repository-publication route when it matches, and task-delivery when the user wants the whole task carried to a ready pull request in one session. For test planning, writing, repair or review, select only the applicable unit or E2E planner/writer routes using the [test-authoring rules](test-authoring.md). Add domain skills for specialized product knowledge.
- Defect work defaults to `bug-fix`. Use another route only when review follow-up, CI repair, dedicated test work, general implementation, coding-agent prompting or publication owns the request more specifically. A terse continuation keeps the active target and route only when unambiguous.
- Use GitHub and Atlassian Rovo only for current evidence the target needs; the Agent Context-only Jira exception stays in [stage 4](mutation-lifecycle.md#stage-4--complete-the-jira-checkpoint).

## Repository task routes

These rules apply to `general-implementation`, `bug-fix`, `ci-repair`, `task-delivery`, `regression-analysis`, the unit and E2E test routes, the Jira task routes and `repository-publication`.

- Read the exact validated target revision's instructions before changing it.
- Commit with the [commit identity](../.agents/preferences.md#development-orientation). Never rebase, reset, amend, squash, reword, force-push, drop commits or move a branch backward.
- Never change labels, assignees, milestones, projects, reviewers, merge settings, official review, issue or PR state, comments, threads or other metadata unless the user requests that exact action and the skill permits it. Advisory comments and verdict labels follow [the active profile's review permissions](permission-profiles.md#commits-reviews-and-follow-ups).
- The [trusted Agent Context merge grant](permission-profiles.md#automatic-agent-context-pull-request-merge) authorizes the PR merge as a delivery step once its conditions pass.
- Prefer current repository instructions, authorized internal sources and official primary sources.
- Report only directly observed validations and mutations, separating facts, deductions, assumptions and limits.

## `planning`

- `implementation-planner` owns the run ID and `plans/<run-id>/implementation-plan.md`, which holds durable intent; volatile head, Jira, instruction-fingerprint, review, CI and workspace identities are run-record evidence.
- Route any continuation through `routing.json`. Plans and target state stay under `logs/Development/`.

## Review routes

- Reviews are advisory; an external reviewer may own the official review outcome.
- `review-planning`: the target may also be a review request, range, or feedback scope. Planning-only under section 4 of [`review-workflows.md`](review-workflows.md#4-review-plan-persistence-on-the-read-only-path): never analyze or pre-judge findings, severity or verdict, implement, comment, or create an implementation plan. Return the target and verified plan identity. A controller waits for this before starting a new `Review` agent, which revalidates and runs `fresh-review`; never act as the reviewer. Each iteration gets a new review-planning agent, run ID and plan; never reuse one.
- `fresh-review`: in an orchestrated iteration, give `pr-reviewer` the verified `review-plan.md` handoff of the preceding review-planning agent with current evidence; never duplicate it. Without a valid handoff, run `review-planner` before technical passes. Never use `implementation-plan.md` for a review. `pr-reviewer` solely owns every review or re-review verdict, except when the user explicitly names a runtime's built-in review command, which then runs instead; this includes later-commit review, prior-review comparison and verification of earlier feedback. A review stays read-only for repository files and official GitHub review state. `pr-reviewer` publishes append-only: exactly one new ordinary top-level PR comment per review; never edit, replace or delete earlier ones. [`development-comment-policy.md`](../.agents/development-comment-policy.md) governs other comment mutations of skills under `skill_groups.development.members`.
- `review-follow-up`: target fallback, after the request and unambiguous context: among open PRs by `WBLD4A` in the default repository, take the one whose head commit has the latest commit timestamp (never `updated_at`, comment or review activity), then verify branch, head and linked Jira context. A terse follow-up keeps the active target and operation only if unambiguous; otherwise fall back, or ask one question when materially different targets remain. `review-follow-up` only handles existing feedback (triage, fix, resolve, close); every review verdict belongs to `fresh-review`. As an orchestrated loop's correction stage, finish the whole follow-up, with planning, implementation, validation, publication and finalization when changes are needed, before returning; the next iteration starts in a fresh review-planning context.

## `test-planning`

- The target may also be a run, plan, or test scope; revalidate historical evidence before it excludes coverage.
- Invoke `test-planner` after implementation changed behavior, before implementation testing. Planning-only: never run tests, modify files, publish, or give a review verdict.
- `test-planner` uses the implementation plan and live task, change, test, failure, environment and fake/mock/seed-data evidence and returns `implementation_tester_handoff` (ordered remaining cases, prerequisites, data, known failures and error codes, interaction groups, blocked coverage, exclusions, identities to revalidate), passed to `implementation-tester` via `implementation-testing`. Earlier specialist validation is evidence, not a substitute.
- Apply the exceptions and non-recursion of [`test-planning-gate.md`](test-planning-gate.md); rerun `test-planner` after a material implementation change.
- No persistent `test-plan.md`; intent stays in `implementation-plan.md`, evidence in the mutation lifecycle.

### Manual test plan

- Skeleton [`templates/testing/manual-test-plan.md`](../templates/testing/manual-test-plan.md); English and title `Test Plan` unless asked; no PR number by default.
- The file holds only the plan (no preamble, evidence, notes, excluded cases, handoff or postamble unless asked); keep those out of the reply; never drop required coverage for brevity.
- Cases numbered `1`, `2`, `3`, not `TP-001`. No `Preconditions`, `Expected Result` or `Success Criteria` sections: setup in the steps, outcome in the last step(s). Headings unbolded unless the emphasis is material.
- Keyword companion, in the plan's language: `# <plan title> Keywords`, the same `### <n>. <title>` headings in order, then short action keywords, one per line in blocks each ending with the triggering action (`Save`, `Confirm`, `Cancel`, `Reload`), blocks separated by a blank line. Each click (`Delete (<line>)`) and field clear (`Clear Comment`) gets its own line. `+` joins only values entered together (`Quantity 0 + Count 50`), on a line opened by its Edit or Add without `+` (`Edit (next) Item + Quantity 10`). Prefix setup with `Setup:`. No numbered steps, sentences or verifications.
- Before replying, run `python .agents/skills/test-planner/scripts/validate_manual_test_plan.py <plan.md> --keywords <keywords.md>` (or the installed copy; add `--title`, `--language` or `--allow-bold-headings` as needed); fix every error, treat warnings as prompts to check.
- Plans delivered under that gate's item 6 follow these rules.

#### Link delivery

Deliver every manual plan as a link to the saved file, never its steps in the response. Save it outside every repository working tree: a local agent's scratchpad or temp directory, `claude-app`'s user-downloadable output area if any, ChatGPT's downloadable file area. Name it `test-plan-<run-id>.md`, else `test-plan-<YYYYMMDDTHHMMSSZ>.md` in UTC, with the companion beside it as `test-plan-<run-id>-keywords.md`. Validate both; reply with an openable link (file link locally, download link in ChatGPT), the companion link and the numbered case titles; a direct request adds nothing else unless asked. If the file cannot be made openable, give both paths and the titles, and paste the plan only on request.

## Test execution routes

These rules apply to `implementation-testing`, `exploratory-qa` and `test-evidence-publication`.

- The exact `implementation_tester_handoff`, mutation run, repository, Jira task, pull request, branch, implementation plan and change identity are authoritative; revalidate volatile target, runtime and data evidence before execution and before the verdict.
- Follow [`test-planning-gate.md`](test-planning-gate.md) and [`implementation-testing-gate.md`](implementation-testing-gate.md).
- Default to the narrowest repository-native test commands that cover the current change and every required case in the handoff. Expand to affected dependants, packages or the full suite only when required coverage, repository rules, regression risk or an explicit request justifies it; record the reason. Run long commands in the background and await completion through the notification or Monitor, not sleep-and-poll loops, per the active runtime baseline.
- `implementation-tester` consumes the exact planner handoff, assigns cases to verified executors by capability, runs or coordinates every remaining required case, records per-case evidence and cleanup state, and returns one verdict, keeping planner case IDs and coverage semantics.
- The coordinating session owns live target, Jira, PR and CI evidence, coordination, case accounting, evidence sufficiency and the verdict; Codex/local execution owns local commands, builds, database/runtime checks, services, filesystem/process behavior and temporary test data, only when verified. Without a local executor, local-only cases stay blocked. No executor may infer another ran a test; a build, command or suite proves only the cases its evidence asserts.
- Execution-only: never modify production code, test source, durable fixtures, dependencies, workflows or repository metadata. Route production defects to `bug-fixer`/`task-resolver`, test infrastructure to the writer chosen by [test specialty ownership](test-authoring.md), GitHub Actions to `gh-fix-ci` only on a CI repair request (CI never blocks: [preferences](../.agents/preferences.md#development-orientation)); after a material durable mutation, get a fresh `test-planner` handoff.
- Temporary runtime data only in an authorized test environment with known cleanup/reset; failed cleanup prevents a clean pass. Unavailable permissions, hardware, services or platforms stay explicit blockers.
- `passed` requires planner status `ready`, current sufficient evidence for every required case, no blocked required coverage, complete known-failure and interaction coverage, successful cleanup, and a final tested identity matching the planner/test identity; otherwise `failed`, `partial` or `blocked`.
- The `exploratory-qa` route belongs to `pr-page-explorer`: an exploration of the pages a task's pull request affects, with traces under `logs/QA/` of the evidence repository. Its observations are evidence for the identity they name, never an implementation-test verdict; a problem it finds goes to `bug-fixer` or `task-resolver` like any other defect.
- No route-level `test-results.md`: return the tester ledger to the mutation workflow; evidence persists through the run/finalization lifecycle.

## `fix-summary-publication`

- `jira-fix-summary` publishes only under its [comment-policy exception](../.agents/development-comment-policy.md#fix-summary-comment-exception), from evidence that already exists: it records, tests, reviews and fixes nothing, and reports a missing recording or test result instead of producing it.
- The end-to-end test-evidence comment stays with `test-evidence-publication`, and the QA-readiness PR comment with the repository's precheck skill; a fix summary never replaces either.

## Skills routes

These rules apply to `skill-create`, `skill-update`, `agent-context-maintenance`, `mod-publication` and `github-issue-report`; `agent-context-maintainer` owns repository-wide maintenance and finalization.

- An explicitly named target (skill, archive, repository, revision, file, failure, package, mirror) is authoritative; never substitute a similar one.
- Never present one state as another: proposed, saved, validated, mirrored, packaged, offered, installed by the user.
- Prefer `skill-builder` for new skills and creation-oriented validation or packaging, and `skill-updater` for changes to an existing skill. Do not intentionally use `skill-creator` unless a platform rule requires it.
- Read-only inspection, comparison or audit of skills creates no implementation plan and invokes no `agent-context-maintainer` for bookkeeping.
- Changing skills, mirrors, protocols, route rules, development state or other Agent Context files runs the mutation lifecycle before the first write (Agent Context-only Jira exception when it applies).
- The [`skill-maintenance.md`](../.agents/skill-maintenance.md) compatibility check is part of validation when the installed source is inspectable: `match` passes; `drift` and `missing` block until reconciled; UI-only differences (`differentPaths`, `uiDifferentPaths`) stay `match`. An inaccessible source is unverified.
- Edit only the real writable source. First read the skill and its resources, the exact revision's `README*`, `AGENTS.md`, `CLAUDE.md`, `.agents/manifest.yaml`, relevant `.codex/**` or `.claude/**`, and comparable skills. Public docs only for external formats, APIs or platforms, never with private material. Use authorized internal connectors for private repository, Jira, review, or company context.
- Revalidate the skill source, repository revision, manifest set, mirror state, official specifications and installed skill guidance for every task; never store temporary skill errors, package paths, active branches, validation results or installation status as durable memory.
- Skills hold reusable workflow, triggers, tool contracts, safety, verification and recovery; never turn a one-off into a permanent rule; repository conventions go in repository docs, user preferences in global memory, task details in `logs/Development/` (with plans, validation, failure evidence and run records), and only these route rules in this file. `SKILL.md` is a compact control plane; details in referenced `references/`; scripts only for deterministic or fragile repeated steps; assets only when used.
- Directory name equals frontmatter `name`; concrete triggers in the description; every referenced file exists.
- These routes maintain portable Agent Skills: keep the canonical `SKILL.md` portable across runtimes whenever the workflow is. ChatGPT packages carry coherent `agents/openai.yaml` metadata, UI only and never a second canonical skill source. Do not create independently maintained ChatGPT-, Claude-, Codex-, Copilot-, or Antigravity-specific forks of a shared skill; use runtime profiles and thin adapters.
- Capture a pre-edit baseline; smallest complete change; reopen, diff, remove obsolete rules; run changed scripts; validate the whole skill against `skill-builder` criteria.
- One complete skill per archive (`skill.zip` from `skill-builder`, `<skill-name>.zip` from `skill-updater`), no caches, within limits, matching source and every required mirror.
- When `.agents/manifest.yaml` requires sync, sync the whole skill directory in the same run: fetch blob SHAs, serialize writes, reopen and compare, update manifest or index, verify the commit SHA.
- Installation needs the user's import; claim no unobserved state.
- On failure, report step, dependency, last safe checkpoint and each state; fix the smallest root cause, then retest, resync and repackage before resuming.
