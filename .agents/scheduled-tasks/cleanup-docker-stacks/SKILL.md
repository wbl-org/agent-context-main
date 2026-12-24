---
name: cleanup-docker-stacks
description: Every two hours, stop the Docker compose stacks of worktrees whose session is archived or that show no commit, file change or session activity for four hours, so that few containers stay open at once.
---
Invoke the `cleanup` skill for its step 7d only (stop the compose stacks of idle or archived worktrees), working in `{{checkoutPath}}`; run none of its other steps. The `cleanup` skill exists only in the source repository.

1. Resolve the scoped instructions for `wbl-org/agent-context` in `read-only` mode and apply the active permission profile. Under `trusted`, the `cleanup` skill's grant covers the stop; under `ask`, run step 3 without `--apply`, stop nothing, and report the preview.
2. In Claude desktop, call `list_sessions` with `limit` 200 and `include_archived` true, and write its result unchanged, with the file-write tool, to `sessions.json` in the run's scratch folder.
3. Run `python "{{agentContextPath}}/.agents/skills/cleanup/scripts/worktree_cleanup.py" stacks --discover --agent-context "{{agentContextPath}}" --sessions <scratch>/sessions.json --self-cwd "{{checkoutPath}}" --apply`, saving its output. It runs `docker compose stop` only and exits 1 when a stop failed; never run `down`, `rm`, a volume command or any other Docker command, and never stop a project it keeps.
4. Report one line per project that has a running container: its action, reason and, for a stop, `result.stopped`; report `result.error` when present and `result.sharedNotRunning` when nonempty or null (verification unavailable), then the free memory `freeMemoryBytes.before` and `after` in GB. A Docker daemon that does not answer (`docker` field `unavailable`) ends the run with that one line.

Last step, in Claude desktop only: archive this run (`archive_session` `self`) as the last tool call, as the closing step of `{{agentContextPath}}/.agents/scheduled-tasks/README.md` (Format) says.
