---
name: agent-context-ci-red-fixer
description: Repair a red Check Agent Context run on main of wbl-org/agent-context during working hours with the gh-fix-ci skill.
---
Repair the CI of `main` in `wbl-org/agent-context` when it is red, working in this run's worktree of `{{checkoutPath}}`. This task is the user's standing CI repair request (`ci-repair`) for that branch only.

1. Read the latest completed run of `check-agent-context.yml` on `main` that passed or failed: `gh run list --repo wbl-org/agent-context --workflow check-agent-context.yml --branch main --status completed --limit 10 --json databaseId,headSha,conclusion,url`, without the cancelled and skipped ones.
2. Stop with one line, changing nothing, when its conclusion is `success`, when its `headSha` is no longer the head of `origin/main`, or when an open pull request into `main` already carries a fix for that run (its body links the run URL). The gate that started this run allows one attempt per failing head; a person retries it with a manual run.
3. Otherwise follow the Agent Context bootstrap (scoped instructions for `wbl-org/agent-context`, active permission profile, `.agents/preferences.md`) and invoke `gh-fix-ci` in read-only diagnosis mode on that run. Classify every failure and identify the files the repair needs before any edit. When the failure is external (an outage, an expired credential, a runner problem), change nothing and report what the user must do.
4. Before any edit, decide whether the repair needs to create, change or delete a file under `.github/workflows/`. If it does, stop and name the failed run and the required workflow change in the report as needing a local session. This run pushes with a GitHub App token that has no `workflows` permission (#536). Never change a credential, token or permission to get around it.
5. For a repair outside `.github/workflows/`, use `gh-fix-ci` in fix-coordination mode to route the repair to its owner skill and recheck it. Pass the workflow-file restriction to the owner. If later investigation reveals a required workflow change, stop before touching that file or publishing the repair and report the local handoff.
6. Publish the eligible repair through `yeet` as a pull request into `main` from this run's worktree branch, with the failed run URL in its body. Never create or rename a branch, push to `main` directly, or skip or disable a test. The `agent-context-pr-review-merge` hosted workflow reviews and merges it.

Report: the run examined, the failures and their classification, the pull request opened if any, and any workflow repair that needs a local session.

Last step, in Claude desktop only: archive this run (`archive_session` `self`) as the last tool call, as the closing step of `.agents/scheduled-tasks/README.md` (Format) says.
