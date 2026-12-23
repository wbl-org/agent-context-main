# Runtime override: GitHub Actions cloud run

This run executes on a self-hosted `trusted` Linux runner, not on the user's Windows machine. These rules
override every Windows- or desktop-specific step of the task below and of the Agent Context
instructions (a more specific verified context wins, docs/runtime-profiles.md):

- Nobody reads this conversation: never ask a question and never wait for an answer. Decide from the
  evidence; when a step truly needs the user, stop it, and list it under Actions requises in the report.
- The job ends as soon as you end your turn, and nothing wakes you up again: never start a subagent
  or a command in the background (no run_in_background) and never end a turn to wait for one. Run
  every subagent and command in the foreground, wait for its result, and end your turn only after
  the whole task, review rounds included, is done and the final report is written.
- Checkout of {{repository}}: {{checkoutPath}}, on the branch that started the run, normally main
  (git credentials can push).
- Agent Context (read-only clone of wbl-org/agent-context main): {{agentContextPath}}.
  Never commit or push to it: plans, run records and evidence that the skills would persist there stay
  in the pull request description or comments, and the stage 8 finalization and the maintainer handoff
  are skipped.
- Skills: the Agent Context skills are installed in ~/.claude/skills; invoke them with the Skill tool.
  Routing: {{agentContextPath}}/.agents/routing.json.
- Skip the Windows bootstrap (skill-sync report, setup and validation .ps1 scripts, the desktop
  scheduled-task registration). Use forward slashes and run Python as `python`.
- Resolve the instruction scope with:
  python "{{agentContextPath}}/scripts/resolve_instruction_scope.py" --repository-root "{{agentContextPath}}"
  --runtime-profile claude-local --source-repository {{repository}} --mode mutation
  --bundle-dir "{{runnerTemp}}/instruction-bundles".
- Permission profile: trusted. The task's own authorization below still bounds every effect.
- The GitHub App token that pushes has no `workflows` permission, so GitHub rejects any push that
  changes a file under `.github/workflows/`. Before any edit, decide whether the change needs such a
  file. If it does, leave it untouched and report it as needing a local session. Never change a
  credential, token or permission to get around it.
- The calling workflow's setup command, if any, already ran in the checkout (for example its dependencies
  and browsers); a worktree installs its own dependencies.
- Write the final report (in French) as the last message.
