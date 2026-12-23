# Checks and logs

## Preferred inspection path

Run the bundled script from inside the target repository:

```text
python "<path-to-skill>/scripts/inspect_pr_checks.py" --repo "." --pr "<number-or-url>" --json
```

Useful options:

```text
python "<path-to-skill>/scripts/inspect_pr_checks.py" --repo "." --max-lines 200 --context 40
```

The script classifies every check as failing, pending, passing, or skipped. For each failing GitHub Actions check it reports the run and its head SHA, `stale: true` when that head is not the current PR head, the failed jobs and steps (`runMetadataError`, without `stale` or failed jobs, when the run cannot be read: staleness is then unknown), the job's check-run `annotations` (`annotationsError` when they cannot be read), and `logSnippet` and `logTail` from that job's log: its failed steps, or its full log when gh reports no failed step. A check link without a job ID reads the failed steps of the whole run. An annotation can hold a cause the log never states, such as a lost self-hosted runner, so read both. A PR URL from another repository is inspected in that repository, on its own host for GitHub Enterprise. On a recheck, `--expected-head <sha>` also reports whether the PR head is still that commit.

It exits 0 when a check passed and none fails or waits (and the head is the expected one), 1 when a check fails or waits, no check passed (none is reported or all were skipped), or the head moved, and 2 when it cannot inspect (no repository, no authenticated `gh`, no PR, unreadable checks). Treat exit 1 and its structured output as an investigation result, not a script error.

## Manual fallback

List PR checks using fields supported by the installed `gh` version:

```text
gh pr checks <pr> --json name,state,bucket,link,workflow,startedAt,completedAt
```

When fields are rejected, use the available-field list reported by `gh` and retry with the fields it accepts.

For each GitHub Actions run or job:

```text
gh run view <run-id> --json name,workflowName,conclusion,status,url,event,headBranch,headSha,jobs
gh run view <run-id> --job <job-id> --log-failed
gh run view <run-id> --job <job-id> --log
gh api --paginate repos/<owner>/<repository>/check-runs/<job-id>/annotations
```

`gh run view <run-id> --log` without `--job` concatenates every job, so its end can belong to a job that succeeded; do not take a failure excerpt from it. Use direct job-log downloads only when necessary. Save logs outside the repository and remove them after analysis. Never persist signed log URLs or unrestricted raw logs.

## Complete failure ledger

Inspect every failing in-scope GitHub Actions check. Record:

- check and workflow name;
- current status and conclusion;
- run URL, run ID, job ID, and failing step when available;
- run head SHA and whether it matches the current PR head;
- the earliest actionable error with minimal surrounding context;
- root-cause category and confidence;
- relationship to the PR diff or repository state;
- required fix, no-code action, or blocker;
- the narrowest reproduction or validation command.

Do not stop after the first failure. Merge duplicate symptoms only when one verified root cause explains them, while retaining every affected check.

## Root-cause categories

- source-code defect or regression;
- test defect or incorrect test expectation;
- workflow YAML, expression, permissions, trigger, matrix, cache, artifact, or reusable-workflow defect;
- dependency, lockfile, package-manager, compiler, runtime, or toolchain drift;
- generated-file, formatting, or tracked-output mismatch;
- repository configuration or missing tracked file;
- protected secret, environment, permission, quota, runner, network, or external-service issue;
- cancellation, superseded run, stale commit, or concurrency behavior;
- likely flaky or timing-sensitive behavior;
- external CI provider outside GitHub Actions.

State when a cause is only likely. Do not present correlation as confirmed causation.

## Report-only invocations

When another task's workflow invoked this skill rather than a user request to fix CI, every failure is report-only under the CI rule of Agent Context `.agents/preferences.md`: its required action is a non-blocking report, and it routes no fix. Still classify each failure by its relation to that task's change, as evidence: `unrelated` when the check also fails at the current head of the base branch, or its log shows a cause outside the change, such as a runner, secret, external service, or pre-existing defect. Record that evidence in the ledger entry. Under a user request to fix CI, this classification does not apply: classify and route every failing in-scope check by those categories.

## External and unavailable checks

If a check does not point to a GitHub Actions run, classify it as external and report-only. When logs are pending, expired, inaccessible, or missing, record the exact limitation and continue with metadata, workflow definitions, and local reproduction evidence without inventing log content.

## Sensitive log handling

Never quote tokens, passwords, private keys, authorization headers, signed URLs, secret values, or sensitive environment dumps. Redact suspicious values and include only the smallest excerpt needed to identify the command, error, file, and line.

With the Agent Context checkout, `python scripts/scan_sensitive_content.py redact <log file>` writes the log with each recognized value replaced by `[REDACTED:<rule>]` and reports the counts on stderr. Pipe a log through `redact` with no path. Still read the excerpt before quoting it, because the rules only recognize known credential shapes.
