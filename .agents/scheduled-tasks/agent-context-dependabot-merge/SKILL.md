---
name: agent-context-dependabot-merge
description: Land at most one eligible Dependabot minor or patch update on main of wbl-org/agent-context per run.
---
Land at most one eligible Dependabot pull request on `main` of `wbl-org/agent-context`, from the checkout `{{checkoutPath}}`. The "Dependabot merge" standing authorization of `docs/runtime-profiles/claude-local.md` governs this task; read it first and apply it exactly.

1. Follow the Agent Context bootstrap and read the active permission profile with `python scripts/permission_profiles.py show`. Under any profile other than `trusted`, change nothing and report that the authorization applies to `trusted` only.
2. List the open pull requests of `dependabot[bot]`: `gh pr list --repo wbl-org/agent-context --author app/dependabot --state open --json number,title,headRefName,headRefOid,files,url`.
3. A pull request is eligible only when all of these hold; report every other one with the condition it fails, and name `skill-updater` for those that touch `.agents/skills/`:
   - it comes from the `actions-minor-patch` group of `.github/dependabot.yml` and changes only `.github/workflows/`;
   - its diff (`gh pr diff <number>`) changes nothing but versions: every added or removed line is a `uses:` line whose action name stays the same (only the ref and its version comment change);
   - `check-agent-context.yml` and `test-agent-context.yml` each have a completed run with conclusion `success` for its exact head (`gh run list --repo wbl-org/agent-context --workflow <file> --commit <headRefOid> --json conclusion,status`). Dependabot pull requests run them only when the user adds the `run-ci` label: without such runs, report it as waiting for that label.
4. A hosted run lands nothing: it pushes with a GitHub App token that has no `workflows` permission, and an eligible pull request changes only `.github/workflows/` (#536). It names the oldest eligible pull request in the report as needing a local session, skips step 5 and creates no worktree or commit; the bans of step 6 still apply. Never change a credential, token or permission to get around it. In a local run, for the oldest eligible pull request: fetch `origin`, create a worktree detached at `origin/main`, apply the pull request's combined changes there as one new commit (no existing commit is squashed or rewritten) with a conventional message (`python scripts/validate_commit_message.py --message-file <file>`), authored and committed as `WBLD4A`. When it does not apply cleanly, skip it and report it.
5. Have the change approved independently as the pre-push gate requires, then push the commit to `main` through that gate, without `--no-verify` or force.
6. Never run `gh pr merge`, comment on, close, or edit the pull request: Dependabot closes it once the change is on `main`. Remove the worktree this run created.

Report: the pull request landed and its commit, or the eligible one that needs a local session, the ones skipped with their reason, and the ones left to the user or to `skill-updater`.

Last step, in Claude desktop only: archive this run (`archive_session` `self`) as the last tool call, as the closing step of `.agents/scheduled-tasks/README.md` (Format) says.
