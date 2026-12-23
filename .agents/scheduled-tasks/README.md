# Versioned scheduled tasks

Each recurring Claude desktop scheduled task that works on a repository is versioned in that repository, reviewed like code, and installed on a workstation by the local setup. This directory holds the tasks of `wbl-org/agent-context`; another repository declares its own under the same path, `.agents/scheduled-tasks/<id>/`, in its own checkout.

## Format

```text
.agents/scheduled-tasks/<id>/
├── SKILL.md    native prompt file: frontmatter `name` and `description`, then the prompt
└── task.json   schedule metadata that Claude desktop keeps outside SKILL.md
```

A directory without `task.json` is not a desktop task: the local setup never installs it and no session is asked to register it. It holds a prompt that only a [hosted workflow](#github-actions-execution) runs, on that workflow's own schedule, or one kept unscheduled.

- `<id>` is the task id: lowercase kebab-case, unique across every declaring checkout, and equal to the `name` of `SKILL.md`. Claude desktop uses it as the folder name under `~/.claude/scheduled-tasks/`.
- `SKILL.md` frontmatter holds only `name` and `description`, each on one line; the body is the prompt, a non-empty text. The prompt holds no machine path: `{{checkoutPath}}` names the declaring checkout and `{{agentContextPath}}` the Agent Context checkout, both resolved at install time. Any other `{{…}}` placeholder, a drive-letter path, `%USERPROFILE%`, `/Users/`, or `/home/` is refused.
- **Closing step**, the single copy: every `SKILL.md` prompt here ends with a one-line pointer to this bullet (a hosted-only prompt of `.github/prompts/` needs none, since hosted runs archive nothing). In Claude desktop, the run archives its own session (`archive_session` `self`) as its last tool call once its report and publications are done, early stops included and whatever `Actions requises` holds, and keeps it, ending the report with one line saying why, only while a change of the run is uncommitted or unpushed, the session is pinned, or its worktree fails the [removal checks](../../docs/runtime-profiles/local-agent-worktrees.md#closure); the report stays readable in the task's Runs pane and the Archived list. Hosted runs follow the runner override and archive nothing.
- `task.json` holds exactly these keys:

| Key | Value |
| --- | --- |
| `schemaVersion` | `1` |
| `repository` | `<owner>/<repository>` the task works on; the run folder is the declaring checkout. A checkout whose `origin` names another repository (a fork, a mirror, or a copy) skips the task with a warning. |
| `cron` | Five numeric fields in local time, as the desktop app accepts them: minute 0-59, hour 0-23, day of month 1-31, month 1-12, day of week 0-6 with Sunday `0`; `*`, ranges, steps, and comma lists. |
| `enabled` | `true` for an active task, `false` for one registered paused. |
| `worktree` | Optional, default `false`: `true` runs each run in its own Git worktree of the checkout. |

There is no jitter key: the desktop app delays every task by a few minutes after its scheduled time, with a fixed offset per task that it does not let you set ([official documentation](https://code.claude.com/docs/en/desktop-scheduled-tasks#how-scheduled-tasks-run)). Model and permission mode are not versioned either: runs use the Claude Code settings, which the Claude settings fragment and the active permission profile manage. Write each prompt for a late catch-up run, since the app runs a missed task once when it next opens.

## Installation

Every setup run that selects Claude, and every Claude session sync, installs the tasks that hold a `task.json` in the Agent Context checkout and of each application checkout recorded with `-ClaudeRepositoryCheckouts`; [`../../setup/claude-local/README.md`](../../setup/claude-local/README.md#scheduled-tasks) describes the procedure, and [`claude_scheduled_tasks.py`](../../setup/claude-local/claude_scheduled_tasks.py) implements it.

## Tasks

Desktop tasks, installed by the local setup:

| ID | Cron | Enabled | Owner skill |
| --- | --- | --- | --- |
| [`cleanup-docker-stacks`](cleanup-docker-stacks/SKILL.md) | `20 */2 * * *` | yes | `cleanup` (its step 7d, `docker compose stop` only, [grant](../../docs/permission-profiles.md)); desktop-only, since it reads the workstation's sessions and containers |
| [`compact-docker-disk`](compact-docker-disk/SKILL.md) | `30 12 * * 5` | yes | `cleanup` (its steps 7a and 7c: stale Docker images, volumes and logs older than five days, then compaction of Docker Desktop's data disk through the elevated `DockerVhdxCompact` task, [grant](../../docs/permission-profiles.md)); desktop-only |
| [`correction-miner`](correction-miner/SKILL.md) | `30 7 * * 1` | yes | `agent-context-maintainer` for the change of each flagged cluster, `github-issue-reporter` when no safe change fits ([learning loop](../../docs/learning-loop.md)); then the local instruction-drift pass (`scripts/instruction_drift.py local`: `CLAUDE.md`, `settings.json`, memories, backups); desktop-only, since a hosted runner has no workstation transcripts or Claude configuration |
| [`weekly-workstation-health`](weekly-workstation-health/SKILL.md) | `30 8 * * 1` | yes | Read-only workstation and runner health using existing preflight and connection probes; desktop-only |

Prompts without `task.json`, never installed on a workstation:

| ID | Runs | Owner skill |
| --- | --- | --- |
| [`daily-agent-context-issue-fixer`](daily-agent-context-issue-fixer/SKILL.md) | [hosted workflow](#github-actions-execution) | `bug-fixer` |
| [`agent-context-new-issue-fixer`](agent-context-new-issue-fixer/SKILL.md) | hosted workflow, for each issue the owner account opens or reopens | `bug-fixer` |
| [`agent-context-ci-red-fixer`](agent-context-ci-red-fixer/SKILL.md) | hosted workflow | `gh-fix-ci` |
| [`agent-context-daily-improvement-pr`](agent-context-daily-improvement-pr/SKILL.md) | hosted workflow | `agent-context-maintainer` |
| [`agent-context-agent-release-watch`](agent-context-agent-release-watch/SKILL.md) | hosted workflow | `agent-context-maintainer`; `github-issue-reporter` for an entry that needs a design choice |
| [`agent-context-anthropic-docs-watch`](agent-context-anthropic-docs-watch/SKILL.md) | hosted workflow | `github-issue-reporter`; issues only, release notes stay with the release watch |
| [`agent-context-instruction-drift`](agent-context-instruction-drift/SKILL.md) | hosted workflow, after its deterministic scan finds something | `agent-context-maintainer`; `github-issue-reporter` for a contradiction that needs a decision |
| [`agent-context-dependabot-merge`](agent-context-dependabot-merge/SKILL.md) | hosted workflow, which only reports; a local session run on request lands the update | none; the "Dependabot merge" authorization of [`claude-local.md`](../../docs/runtime-profiles/claude-local.md) |
| `agent-context-pr-review-merge` (prompt [`.github/prompts/pr-review-merge.md`](../../.github/prompts/pr-review-merge.md), no directory here) | hosted workflow | `pr-reviewer`, then `review-follow-up`; the "Agent pull-request review and merge" authorization of [`claude-app.md`](../../docs/runtime-profiles/claude-app.md) |

The pull requests that the issue, CI, improvement, release-watch, and instruction-drift tasks open are reviewed and merged by `agent-context-pr-review-merge`, whose one runner is its [hosted workflow](#github-actions-execution); the local setup never installs it.

## GitHub Actions execution

The following workflows, on the `trusted` runners, run the hosted prompts with Claude Code
through the [reusable runner](../../.github/workflows/run-agent-task.yml), which normalizes the
OAuth token, isolates the job home and runs the model `claude-opus-5-5` by default.
Each supports manual dispatch on `main`. Schedules use `America/Toronto`, including
daylight saving time, and run Monday through Friday, except the three weekly tasks:

| Workflow | Local time | Task |
| --- | --- | --- |
| [Daily improvement PR](../../.github/workflows/daily-improvement-pr.yml) | 14:30 | `agent-context-daily-improvement-pr` |
| [CI red fixer](../../.github/workflows/ci-red-fixer.yml) | Every hour at :15, 08:15–17:15 | `agent-context-ci-red-fixer` |
| [Daily issue fixer](../../.github/workflows/daily-issue-fixer.yml) | 12:00 | `daily-agent-context-issue-fixer` |
| [New issue fixer](../../.github/workflows/new-issue-fixer.yml) | No schedule: each issue opened or reopened | `agent-context-new-issue-fixer` |
| [Dependabot merge](../../.github/workflows/dependabot-merge.yml) | 10:00 | `agent-context-dependabot-merge` |
| [Weekly agent release watch](../../.github/workflows/weekly-agent-release-watch.yml) | Monday 11:00 | `agent-context-agent-release-watch` |
| [Weekly Anthropic docs watch](../../.github/workflows/weekly-anthropic-docs-watch.yml) | Tuesday 11:00 | `agent-context-anthropic-docs-watch` |
| [Weekly instruction drift](../../.github/workflows/weekly-instruction-drift.yml) | Wednesday 11:00 | `agent-context-instruction-drift`, only when `scripts/instruction_drift.py repo` reports a finding |
| [Agent PR review and merge](../../.github/workflows/pr-review-merge.yml) | 16:30 | `agent-context-pr-review-merge` |

Except for the three weekly tasks, a read-only [gate](../../.github/workflows/automation-gate.yml)
runs before the agent and starts it only when [`automation_gate.py`](../../scripts/automation_gate.py)
finds work: a new warning of the `main` checks or an owner issue labelled `documentation` (daily
improvement), a failure of the current `main` head without an earlier attempt (CI red fixer), a
list of eligible issues that no earlier run attempted (daily issue fixer), an eligible new issue (new
issue fixer), a Dependabot update ready to land, or a pull request to review.
The candidate is part of the agent job's name, so the Actions history records each attempt. A
manual run ignores earlier attempts. When the gate cannot read GitHub, no agent starts. The gate
is disabled together with the reusable runner.

New issue fixer starts on GitHub's `issues` webhook event, when an issue is opened or reopened,
and on a manual run for a given issue number. Only an issue of the repository owner account
`WBLD4A` without the `user-input` label starts it, so that no other author can start a
write-enabled self-hosted run on text they wrote. The runner validates the issue number and
writes it in the prompt as the `Issue` line of "Verified run locations"; the gate
and the task check the issue's eligibility again, then the task fixes that issue only, and only when it describes a
defect. Each issue has its own concurrency group, so issues opened together do not replace each
other's pending run. Daily issue fixer keeps its schedule as catch-up for the other open defect
issues and skips an issue that a New issue fixer run not yet completed names. Both read their
eligibility from `automation_gate.py issues`. Both issue fixers
decide, before any edit, whether a fix needs a file under `.github/workflows/`, and leave such an
issue to a local session, named in their report: the Claude GitHub App token they push with has no
`workflows` permission, so GitHub rejects that push (#492). Their other `area:ci` defects stay
eligible. The Daily issue fixer of `wbl-org/agent-context-ui` still starts on that repository's
own `issues` event.

The [reusable runner](../../.github/workflows/run-agent-task.yml) consumes the eight native
task bodies unchanged and the existing cloud review/merge authorization. Its
[runtime override](../../.github/prompts/agent-task-runtime.md) replaces desktop setup
with Linux setup and prepares unique `worktree-*` branches for the tasks that open
PRs. It retains canonical evidence publication, independent approval of each exact
commit and the pre-push hook. Each task has its own concurrency group, and each issue of the
new issue task its own, so a new trigger replaces only the pending run of the same task and
issue; an active run is never cancelled. The job
also denies the forbidden commands (force push, `--no-verify`, admin or auto merge, branch
deletion) and `WebFetch` through `--disallowedTools`, and removes the evidence credential
from its private Git configuration when the agent stops.
The repository variable `AGENT_TASK_ENV_SCRUB=1` is set, since the runner hosts have bubblewrap
and socat: the agent's subprocesses no longer inherit the Claude and OIDC credentials (the
skill eval bench reads the same variable for its replayed agents). Claude Code then runs each
Bash command in a bubblewrap sandbox that needs both tools and a writable `/proc/sys/user`
([runner drop-in](../../docs/self-hosted-runner.md)), so the job fails at `Check the subprocess
sandbox tools` when one is missing or bubblewrap cannot start, instead of ending green with an
agent that ran no command.
The runner explicitly resolves the registry profile of the standing task owner, the
Windows account its `TASK_PERMISSION_USER` variable names, rather than the Linux `runner` account, and stops unless that
profile is `trusted`. Native task profile lookups use that same explicit owner.

One-time configuration in `wbl-org/agent-context`:

1. Install the Claude GitHub App on the repository. Its OIDC installation token lets
   agent pushes and PRs trigger the checks; do not replace it with `GITHUB_TOKEN`.
2. Set `CLAUDE_CODE_OAUTH_TOKEN` to the token from `claude setup-token`.
3. Set `AGENT_CONTEXT_LOGS_TOKEN` to a fine-grained token limited to
   `wbl-org/agent-context-logs`, with repository contents read/write access. The
   evidence publisher uses it only for the logs repository. No Agent Context read
   token is needed because this checkout already contains the skills/instructions.

`wbl-org/agent-context-ui`, the only other repository the runner's job accepts (add a repository
to its `if` to allow another), runs a task it declares under its own `.agents/scheduled-tasks/`
by calling `wbl-org/agent-context/.github/workflows/run-agent-task.yml@main` with the input
`task`, as needed `task_path`, `issue_number`, `model`, `allowed_tools`, `node_version_file` and `setup`,
and the secrets `CLAUDE_CODE_OAUTH_TOKEN` and `AGENT_CONTEXT_READ_TOKEN` (read access
to this repository's contents); the caller grants the permissions this workflow declares. The
runner clones Agent Context next to the caller's checkout and prepends the
[repository runtime override](../../.github/prompts/agent-task-runtime-repository.md), which keeps
plans and evidence in the pull request. The
[UI daily workflow](https://github.com/wbl-org/agent-context-ui/blob/main/.github/workflows/daily-improvement-pr.yml)
is such a caller. A call from another private repository needs this repository's
**Settings > Actions > General > Access** set to the organization's repositories, once.

Missing credentials fail before Claude starts. Configuration is never printed.
Plans and run records stay in the evidence repository; the runner keeps no Actions
artifact, neither the Claude transcript nor the generated task prompt.
These cloud schedules do not register, pause or remove desktop/cloud-app tasks. A
task that one of these workflows runs has no `task.json`, so only its workflow runs
it: two runs of the same task could open competing commits or pull requests for the
same red check or issue. Add a `task.json` to run it on the desktop only while its
workflow is disabled.
