# Output and safety

## Diagnosis output

```markdown
CI diagnosis: <short conclusion>

Target:
- Repository: <owner/repo>
- PR: <number and URL>
- Head: <branch and SHA>

Failing checks:
- `<check>` - <current status, evidence, classification, and relation to current head>

Recommended action:
- <delegated skill and smallest verified next action, or exact no-code blocker>

Validation:
- Inspected: <checks, runs, jobs, logs, workflow files, or commands>
- Not verified: <exact limitations, or omit when none>
```

## Fix-coordination output

```markdown
CI fix coordinated / CI partially resolved: <short summary>

Target:
- Repository: <owner/repo>
- PR/branch: <PR and branch>
- Head: <starting SHA -> current SHA>

Root cause:
- <verified cause and affected checks>

Delegated work:
- <skill used and verified result>

Current checks:
- `<check>` - <passed, failed, pending, stale, external, unrelated with its evidence, or not rerun>

Remaining action:
- <exact blocker or next step, or omit when none>
```

Include changed files or commits only when the delegated workflow actually produced and verified them.

## Reporting rules

- Include every current failing check or group verified duplicates under one cause.
- State whether each run belongs to the current PR head.
- Distinguish verified facts, likely causes, and hypotheses.
- Quote only concise redacted log evidence.
- Report external providers separately.
- Use `pending` for queued or running checks and `not rerun` when no new run exists.
- Do not imply that repository files, commits, branches, or checks changed unless that state was verified.

## Mutation limits

This skill treats repository code changes, test changes, commits, pushes, and PR publication as delegated operations. It does not create or modify comments, reviews, labels, assignees, milestones, issue or PR state, merge state, repository settings, branch protections, secrets, variables, or environments.

It does not rerun, cancel, approve, or delete workflow runs or deployments unless the user explicitly requests that exact action and the supported tool is available.

## Completion checklist

Before finalizing:

- The exact repository, PR, branch, and current head SHA were verified.
- `gh` authentication and access were checked when CLI inspection was used.
- Relevant repository instructions, workflow files, runtime configuration, and commands were read.
- Every current failing in-scope GitHub Actions check was inspected or has an exact access or log blocker.
- Stale runs were separated from current-head failures.
- External providers were not presented as GitHub Actions failures.
- The failure ledger includes evidence, classification, confidence, scope, and required action.
- Sensitive log content was redacted.
- Repository work was routed to the correct specialized skill rather than duplicated here.
- The PR head and checks were re-fetched after delegated changes.
- Every claimed fix, commit, push, rerun, passing command, or green check was actually verified.
