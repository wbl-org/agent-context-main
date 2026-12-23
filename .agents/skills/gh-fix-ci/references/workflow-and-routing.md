# Workflow and routing

## Diagnosis mode

Use when the user requests status, explanation, verification, or investigation without repository changes.

1. Resolve the exact target and current PR head.
2. Collect every failing in-scope GitHub Actions check.
3. Build the failure ledger from current runs and redacted logs.
4. Classify each failure and identify the smallest supported next action.
5. Return the diagnosis without changing repository or GitHub state.

## Fix-coordination mode

Use when the user asks to fix or repair failing GitHub Actions checks.

1. Complete diagnosis mode first.
2. Group duplicate symptoms by verified root cause without dropping affected checks.
3. Route repository changes for the failures by cause (a report-only invocation routes none; see "Report-only invocations" in `checks-and-logs.md`):
   - source defect or regression -> `bug-fixer`;
   - workflow, build, dependency, configuration, generated-file, or general repository defect -> `task-resolver`;
   - dedicated test creation or repair -> the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root.
4. Pass the exact target, current-head SHA, failing checks, redacted evidence, affected paths, reproduction command, and required validation to the delegated skill.
5. Let the delegated implementation workflow own workspace preparation, implementation planning, edits, tests, commits, and publication.
6. After delegated changes, re-fetch the PR head and current checks through this skill.

Do not implement a repository fix directly from an incomplete failure sample. Do not weaken, skip, or suppress meaningful checks merely to obtain a green result.

## Guide-maintenance mode

Use when the user changes repeatable CI-diagnosis or routing behavior. Update the most relevant reference and remove conflicting wording.

## Information use

- Apply the user's explicit current target first.
- Read current branch-local repository instructions, workflow definitions, configuration, package scripts, runtime files, and relevant code before concluding that the repository is defective.
- Use current check and log evidence as the authority for the observed CI state.
- Use connected Jira or company knowledge only when it materially clarifies the expected repository behavior.
- Consult current official documentation when an external Action, runtime, API, or dependency behavior is uncertain or version-sensitive.
- Do not maintain a competing global source hierarchy inside this skill.

## Failure recovery

When this skill, its script, or a delegated installed skill fails unexpectedly, identify the responsible component. Repair an installed skill through `skill-updater` only when its durable workflow caused the failure; otherwise report the exact external, permission, authentication, or platform limitation.
