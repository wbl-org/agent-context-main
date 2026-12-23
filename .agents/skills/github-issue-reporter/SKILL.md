---
name: github-issue-reporter
description: "Files a deduplicated GitHub issue for a problem in wbl-org/agent-context, agent-context-logs or agent-context-ui that the current task leaves unfixed. Use for explicit reporting requests and automatically for unfixed failed or wrong hooks, scripts, commands, checks or setup (even when worked around), unrelated defects or gaps, and unfixed findings of a read-only audit or review, even when it is the current task. File in the same turn when the active permission profile allows it. Under trusted, file without asking; under ask, obtain the required authorization. Fixing the problem belongs to its implementation owner; Jira tickets to jira-task-planner."
compatibility: Requires Python 3.11+, the GitHub CLI authenticated with write access to the three repositories, and the local Agent Context checkout (its sensitive-content scanner).
---

# GitHub Issue Reporter

## Purpose

Record every problem of the three Agent Context repositories that the current task leaves unfixed as one GitHub issue in the repository that owns it (one issue per problem, or one per analysis for its related findings), so it is tracked without interrupting the user. Filing follows the permission boundary below: automatic under `trusted`, under `ask` only after required authorization. Never ask the user to file it themselves or propose a separate session for it; if authorization is not granted, continue independent work and report the unfiled finding.

## Trigger

Report, in the same turn the problem is observed:

- a script, command, hook, check, workflow or setup step of `wbl-org/agent-context`, `wbl-org/agent-context-logs` or `wbl-org/agent-context-ui` that fails, hangs, crashes or gives a wrong result, even when the task works around it;
- a defect, contradiction, stale rule, missing test, gap or improvement in those repositories that is unrelated to the current task;
- the unfixed findings of a read-only analysis, audit or review of those repositories (skills, scripts, instructions, docs), even when that analysis is the current task itself.

Group the findings of one analysis: related findings (same subject and same owning repository) go into one issue, unrelated findings or findings of another repository into one issue per subject. A finding the task fixes in its own change stays out. Leave none of them only in the final report unless permission or a technical blocker prevents filing.

Do not report: a mistake in the agent's own command line (wrong flag, typo, wrong path) once a corrected call works; a problem the current task fixes in its own change; an expected test failure the task is driving; a problem of another repository (it follows that repository's own process); unavailable external systems, denied permissions or missing credentials unless the repository handles them wrongly.

When the current task later fixes a reported problem, reference the issue in the commit body with `Fixes #<number>` so GitHub closes it.

## Workflow

1. **Resolve.** Pick the repository that owns the faulty file or behavior, the issue type and the labels from `references/issue-guide.md`.
2. **Write the body.** Write it in a file in the session scratchpad from the guide's body template: observed and expected behavior, exact command and a short redacted excerpt of the error, environment, impact, suspected cause or fix. Never put credentials, tokens, customer data, private screenshots, complete logs or transcripts in it. A grouped analysis issue lists its findings as a numbered list under `Suspected cause or fix`.
3. **Choose the key.** A stable problem key, such as the file path plus the error class or the rule broken, without volatile values (timestamps, temporary paths, SHAs, run IDs), so a repeat finds the same fingerprint. A grouped analysis issue keys on the analysis subject plus its date (`skills-audit:2026-12-02`); before filing, leave out the findings an open issue already lists, since this skill never edits an issue.
4. **File.** Apply the permission boundary below before any issue or label creation. If authorized, run the bundled script from the installed skill directory:

   ```bash
   python scripts/report_issue.py report --repository <owner/name> --type <Bug|Task|Feature> --area <area> --priority <high|medium|low> --title "<title>" --body-file <file> --key "<key>" [--run-id <run-id>] [--user-input]
   ```

   Add `--user-input` only when a person must finish the issue (a decision, a secret, an approval, an action outside the repository): it adds the `user-input` label, and the issue fixers (New issue fixer and Daily issue fixer) never take a labelled issue. Through the connector, add the same label.

   It refuses a body with sensitive content before any GitHub call, searches open and closed issues for the fingerprint, files nothing when an open issue holds it, marks a possible regression when only a closed one does, creates the missing standard labels and files the issue with its type.
   Where the script cannot run (no local checkout or GitHub CLI), search the repository's open issues for the same problem through the GitHub connector, then create the issue there with the same repository, type, labels, title and body template, the footer line `Fingerprint: none (connector)` included; a missing issue-creation capability is a reported limitation.
5. **Continue.** Delete the body file, resume the current task, and name each issue URL (created or duplicate) in the final report and in the run record's `limitations` or `followUps` line for that problem. An issue is not a required action of the user.

## Boundaries

- Create-only: never comment on, edit, close, reopen, transfer, label after creation, or delete an issue, and never delete or rename a label. Only this skill's script writes.
- Only the three repositories above; the script refuses any other.
- `ensure-labels --repository <owner/name>` (idempotent, never deletes) is the only label maintenance.
- A refused report (exit 3): redact the body and file again; a GitHub failure (exit 1): report the exact error and the unfiled problem in the final report, never retry in a loop or through another tool.
- Issue creation is this skill's standing grant under the `trusted` permission profile (rule 2 of Agent Context `docs/permission-profiles.md`, `.agents/permissions.json`); it authorizes no other GitHub publication. Under `ask`, that profile still asks once before the issue is created: "without asking" in this skill means under `trusted`.

## Output

The script prints one JSON object: `status` (`created`, `duplicate`, `dry-run`, `ensured`, `refused`, `invalid`, `failed`), `url`, `number`, `fingerprint`, and `regressionOf`. Report the URL and the status in one line.
