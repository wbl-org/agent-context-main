# Automation inventory and measured baseline

This inventory addresses [issue #406](https://github.com/wbl-org/agent-context/issues/406). The source snapshot is `5170afda9247`; the "Adopted decisions" below postdate it, and the bounds they changed are updated in the table. The snapshot contains 22 tracked workflow files and 12 task skill files (eight hosted task definitions and four desktop tasks). The hosted PR review and merge task uses a prompt outside those 12 files. GitHub reported two tracked workflows as manually disabled on December 21, 2026: New issue fixer and Check Setup Platforms. The source still defines both; Check Setup Platforms stays disabled by the user's decision of December 23 (#685).

## GitHub Actions inventory

Hosted agent tasks share the `run-agent-task.yml` ceiling of 240 minutes and a concurrency group keyed by task and, where supplied, issue number. That group bounds concurrent work within a task. The eligibility checks below address duplicated work across invocations. Manual dispatch is available where listed. Hosted agent schedules use Toronto time.

| Workflow file | Trigger and purpose | Existing bound or duplicate control | Outcome to count |
| --- | --- | --- | --- |
| `check-agent-context.yml` | Main push, PR events, nightly, manual. Validate repository rules. | 100 minutes. Qualifying PR runs supersede older runs for the same ref. | Validation result by event and SHA. |
| `test-agent-context.yml` | Main push, PR events, nightly, manual. Run tests. | 100 minutes. Qualifying PR runs supersede older runs for the same ref. | Tests executed and result by event and SHA. |
| `check-runner.yml` | Manual or reusable call. Check self-hosted runner availability. | 10 minutes, repository concurrency group. | Runner smoke result. |
| `check-setup-platforms.yml` | Disabled on purpose (#685): its GitHub-hosted runs spend the limited Actions quota, so it is never dispatched. After a setup-platform input change, `python scripts/run_checks.py --check powershell-tests` on Windows is the required step instead. | 45 minutes per matrix job, keyed by SHA and platform input. | None while disabled. |
| `ci-red-fixer.yml` | Weekdays hourly from 08:15 through 17:15, manual. Recover current main CI failures. | Shared ceiling. The gate skips green and superseded heads, failures already linked to an open fix PR, and a head that already had its attempt. | Attempts per failed run, no-op reason, linked repair and CI recovery. |
| `daily-improvement-pr.yml` | Weekdays at 14:30, manual. Find and address maintenance needs. | Shared ceiling and task concurrency. The gate needs a new check warning or a labelled backlog issue, and no open improvement PR. | No candidate, proposal, opened PR and disposition. |
| `daily-issue-fixer.yml` | Weekdays at noon, manual. Catch open defects the event path missed. | Shared ceiling. The gate needs an eligible issue list that no earlier run attempted; the task chooses one issue. | Issue selected, skip reason and linked PR. |
| `new-issue-fixer.yml` | Issue opened or reopened, manual. Address the supplied issue promptly. | Shared ceiling, issue-specific concurrency. The gate and the task check the common eligibility. | Issue selected, skip reason and linked PR. |
| `dependabot-merge.yml` | Weekdays at 10:00, manual. Process eligible dependency PRs. | Shared ceiling. The gate needs a ready update without an earlier attempt; the task applies the standing Dependabot merge criteria. | Eligible PR reported for a local session to land, or the reason it is not eligible. |
| `pr-review-merge.yml` | Weekdays at 16:30, manual. Review and integrate eligible agent PRs. | Shared ceiling. The gate needs an eligible PR; the prompt applies the scoped review and merge rules. | PR/head reviewed, verdict and merge outcome. |
| `weekly-agent-release-watch.yml` | Monday 11:00, manual. Turn actionable release notes into follow-ups. | Shared ceiling. Skip covered changes and existing open PRs. | New releases checked and actionable PRs or issues. |
| `weekly-anthropic-docs-watch.yml` | Tuesday 11:00, manual. Detect changes in watched documentation. | Shared ceiling. Compare snapshots, check open issues and advance only handled snapshots. | Pages changed, findings deduplicated and issues opened. |
| `weekly-instruction-drift.yml` | Wednesday 11:00, manual. Detect repository instruction drift. | Scan has 15 minutes. Start the shared agent job only when the scan reports a finding. | Findings and agent runs avoided by the scan. |
| `automation-gate.yml` | Reusable only. Decide with `automation_gate.py`, without a model, whether a daily or event task has work. | 10 minutes, read-only token. Disabled with the agent runner. | Agent starts avoided, by task and reason. |
| `run-agent-task.yml` | Reusable only. Execute a trusted hosted agent task. | 240 minutes and task/issue concurrency. Count caller results once. | Queue proxy, execution span, estimated usage and disposition by caller. |
| `refresh-generated-files.yml` | Reusable only. Regenerate a designated derived file. | 10 minutes, up to three fresh-main attempts. Skip a no-op. | Attempts, no-op or published generated change. |
| `refresh-knowledge-index.yml` | Path-filtered main push, manual. Regenerate the knowledge index. | Separate concurrency group and shared refresh bound. | Index changed, no-op or failed. |
| `refresh-skill-sync-lock.yml` | Path-filtered main push, manual. Regenerate the skill lock. | Separate concurrency group and shared refresh bound. | Lock changed, no-op or failed. |
| `publish-agent-context-release.yml` | Main push, manual. Publish the source release. | 10 minutes and release concurrency group. | Release and source SHA with successful publication evidence. |
| `publish-derived-repositories.yml` | Daily at 06:17 UTC when `main` changed, manual; GitHub-hosted. Project source to derived repositories and mirror their new releases. | 30-minute job bound (60 for a manual dispatch), per-target concurrency, early stop when `main` is unchanged. | Projection state by target and source SHA. |
| `publish-derived-repository-releases.yml` | Manual only; GitHub-hosted. Reconcile derived releases. | 10 minutes, concurrency group shared with the daily projection job. | Release published, already current or blocked. |
| `skill-eval-bench.yml` | Nightly, selected PR events, manual. Evaluate skills. | 150 minutes. Run-specific concurrency. | Cases run, verdict and observed model usage. |
| `update-pr-branches.yml` | Main push, PR opened/reopened/ready, manual. Bring eligible branches current. | Shared update group, fresh eligibility/head reads and at most three update attempts per PR. | Updates, already current, skipped eligibility and failures. |

## Task definitions

The eight hosted task skill files map to the workflow rows above and inherit their triggers and bounds.

| Task skill | Workflow file |
| --- | --- |
| `agent-context-agent-release-watch` | `weekly-agent-release-watch.yml` |
| `agent-context-anthropic-docs-watch` | `weekly-anthropic-docs-watch.yml` |
| `agent-context-ci-red-fixer` | `ci-red-fixer.yml` |
| `agent-context-daily-improvement-pr` | `daily-improvement-pr.yml` |
| `agent-context-dependabot-merge` | `dependabot-merge.yml` |
| `agent-context-instruction-drift` | `weekly-instruction-drift.yml` |
| `agent-context-new-issue-fixer` | `new-issue-fixer.yml` |
| `daily-agent-context-issue-fixer` | `daily-issue-fixer.yml` |

Desktop task times are local. Desktop task definitions and hosted run records provide different populations.

| Desktop task | Trigger and purpose | Existing bound or duplicate control | Outcome to count |
| --- | --- | --- | --- |
| `cleanup-docker-stacks` | Every two hours at :20. Reclaim resources from inactive stacks. | Check leases and scope cleanup to eligible resources. | Stacks inspected, skipped and cleaned. |
| `compact-docker-disk` | Friday 12:30. Reclaim workstation disk space. | Five-day unused-resource threshold before compaction. | Disk space before and after, cleanup and compaction result. |
| `correction-miner` | Monday 07:30. Analyze recurring corrections. | Skip a completed weekly period, reuse published evidence and reserve the closeout target. | Findings, applied changes and human messages per PR. |
| `follow-up-triage` | Wednesday 07:30. Close or file run-record follow-ups 14 days old or more. | Stops before any plan when none is that old; at most 8 issues a run, fewer checks when the machine is low. | Follow-ups closed per verdict, issues filed, follow-ups left. |
| `weekly-workstation-health` | Monday 08:30. Probe workstation dependencies. | Read-only checks and a 180-second application probe deadline with owned process cleanup. | Verified healthy, unhealthy and unknown probes. |

## Measured baseline

Observed Actions history for December 7–20, 2026 UTC inclusive, read on December 21. Counts include skipped, cancelled and unfinished runs. Across 843 records, Check Agent Context and Test Agent Context account for 500 (59.3%), including 237 manual dispatches across those two workflows. The table uses all observed events for each listed workflow. Zero means no matching run appeared in this query.

| Workflow | Runs | Success | Failure | Skipped | Cancelled | Unfinished |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Daily improvement PR | 3 | 1 | 0 | 1 | 1 | 0 |
| CI red fixer | 7 | 2 | 0 | 3 | 2 | 0 |
| Daily issue fixer | 3 | 1 | 0 | 1 | 1 | 0 |
| New issue fixer | 20 | 13 | 0 | 6 | 1 | 0 |
| Weekly agent release watch | 0 | 0 | 0 | 0 | 0 | 0 |
| Weekly Anthropic docs watch | 0 | 0 | 0 | 0 | 0 | 0 |
| Weekly instruction drift | 1 | 1 | 0 | 0 | 0 | 0 |
| Refresh Knowledge Index | 1 | 1 | 0 | 0 | 0 | 0 |
| Refresh Skill Sync Lock | 25 | 10 | 0 | 15 | 0 | 0 |
| Update Pull Request Branches | 70 | 5 | 20 | 39 | 3 | 3 |
| Publish Agent Context Release | 42 | 16 | 0 | 19 | 7 | 0 |
| Publish Derived Agent Context Repositories | 41 | 16 | 0 | 19 | 6 | 0 |
| Publish Derived Repository Releases | 81 | 27 | 0 | 50 | 4 | 0 |

Five completed agent runs with accessible result lines reported the following `total_cost_usd` estimates. These measure model usage values reported by the action. Invoiced cost and the financial value of avoided runs remain unknown.

| Run | Estimated USD |
| --- | ---: |
| [Daily improvement](https://github.com/wbl-org/agent-context/actions/runs/49946519544) | 0.1751 |
| [Daily issue fixer](https://github.com/wbl-org/agent-context/actions/runs/49930369203) | 4.5505 |
| [CI red fixer](https://github.com/wbl-org/agent-context/actions/runs/49912029567) | 0.1679 |
| [CI red fixer](https://github.com/wbl-org/agent-context/actions/runs/49958765395) | 0.1674 |
| [Instruction drift](https://github.com/wbl-org/agent-context/actions/runs/49924943146) | 4.1535 |
| Total, calculated from unrounded values | 9.2144 |

Use the workflow creation time and first executed job's start time as a start-delay proxy. The completed improvement and catch-up samples each show a two-second start delay, with job spans of 46 seconds and 18 minutes 16 seconds, respectively. One [cancelled improvement run](https://github.com/wbl-org/agent-context/actions/runs/50178421741) shows a one-second start delay and a recorded span of 24 hours. This elapsed span alone cannot establish active runner time or why GitHub cancelled the run. Workflow-level `run_started_at` often equals `created_at` and hides job-level timing. Separate GitHub dispatch lag from runner wait when collecting future measurements.

The sampled result lines did not supply reliable run-to-PR mappings. Accepted, abandoned and duplicate PR counts are **unknown** for this window. A successful workflow conclusion can include a no-op. Closed-unmerged and merged PRs should be counted only after linking a PR to its producing run. Likewise, skipped or cancelled invocations show overhead at the scheduling layer, but do not establish duplicated changes or repeated agent execution.

### Reproduce the baseline

```sh
gh api --paginate 'repos/wbl-org/agent-context/actions/runs?per_page=100&created=2026-12-07..2026-12-20' --jq '.workflow_runs[] | [.workflow_id,.name,.event,.conclusion,.created_at,.run_attempt,.html_url] | @tsv'
gh api 'repos/wbl-org/agent-context/actions/runs/49946519544/jobs' --jq '.jobs[] | [.name,.started_at,.completed_at,.conclusion] | @tsv'
```

Group by workflow ID and verify the workflow name against the Actions registry. Keep a blank conclusion as unfinished at extraction. If pagination reaches GitHub's result ceiling, partition by day or workflow and deduplicate by run ID. Use the jobs endpoint for timing. Extract only the numeric usage field from available result logs. Join confirmed PR numbers to live PR state and record the observation time. Publish summary counts and stable IDs without raw transcripts.

## Adopted decisions

Adopted on December 22, 2026. Every schedule stays: the gate removes agent starts, not checks. Each gate decision, its candidate and its reason are in the run summary, and the candidate is in the agent job's name, so the job history gives starts, skips and attempts per scheduled opportunity.

1. **Daily improvement:** the agent starts only on a measured defect (a warning of the latest Check Agent Context run on `main`) or an explicit backlog item (an eligible owner issue labelled `documentation`), one attempt per candidate and only while no improvement PR is open.
2. **Issue fixing:** the event path and the oldest-first catch-up path stay. Their gate and both task texts read one eligibility predicate, `automation_gate.py issues`. It also skips `local-agent-required`. The catch-up agent starts once per distinct list of eligible issues, so a list of requests it cannot fix does not start it every weekday. No claim closes the short gap between the catch-up agent's choice of an issue and its PR: New issue fixer is disabled on GitHub, so the paths cannot overlap now. Add the claim before enabling it again.
3. **CI recovery:** one attempt per failing `main` head, read from the job history. A manual run is the explicit retry after a transient failure. The hourly schedule stays because an idle hour now costs one short read-only job.
4. **Generated files and branches:** no change. The shared generator already skips a no-op, and the baseline does not show that the failed or skipped branch updates were redundant work. Preserve fresh-head reconciliation and bounded update attempts.
5. **Watch and release jobs:** no change. Documentation snapshots and release notes produce different outcomes, and the drift task already has its deterministic scan. Dependabot merge and PR review and merge get the same gate as the other daily tasks.

The hosted agents and this gate stay disabled until [runner isolation #226](https://github.com/wbl-org/agent-context/issues/226) allows them, so the saving is measurable only after that. Then compare agent starts, accepted PRs and estimated usage per scheduled opportunity with the baseline above.

Related work: [trusted-runner queues #317](https://github.com/wbl-org/agent-context/issues/317), [runner isolation #226](https://github.com/wbl-org/agent-context/issues/226) and [the workstation health schedule change #394](https://github.com/wbl-org/agent-context/pull/394).
