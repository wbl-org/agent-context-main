---
name: compact-docker-disk
description: Every Friday at 12:30, remove the Docker images, volumes and logs unused for five days, then compact Docker Desktop's data disk so that the freed space returns to Windows.
---
Invoke the `cleanup` skill for its steps 7a and 7c only (stale Docker resources, then compaction of Docker Desktop's data disk), working in `{{checkoutPath}}`; run none of its other steps. The `cleanup` skill exists only in the source repository.

1. Resolve the scoped instructions for `wbl-org/agent-context` in `read-only` mode and apply the active permission profile. Under `trusted`, the `cleanup` skill's grant covers both steps; under `ask`, run only the two `plan` commands below, change nothing, and report the previews.
2. Save the plan: `python "{{agentContextPath}}/.agents/skills/cleanup/scripts/machine_cleanup.py" plan docker > <scratch>/plan-docker.json`, then apply it: `python "{{agentContextPath}}/.agents/skills/cleanup/scripts/machine_cleanup.py" apply docker --plan-file <scratch>/plan-docker.json`. It removes images, volumes and logs only by explicit name or id; never run `docker system prune` or any other prune.
3. Compact: `python "{{agentContextPath}}/.agents/skills/cleanup/scripts/machine_cleanup.py" apply compact --agent-context "{{agentContextPath}}" --session <this session's id>`. When running containers are the only blocker, follow "Running containers as the only blocker" in step 7c of the skill's `references/machine-steps.md`: if no other session uses Docker, stop them, compact and start the same ones again. Any other blocker, such as another live session's `docker` or `e2e` lease or a missing elevated task: report the reason and stop, never compact another way.
4. Report the images, volumes and logs removed (count and bytes) and, for the compaction, `bytesBefore`, the size after, `compacted`, `restarted` and `error`, or why it was blocked, and the containers stopped and started again, with any that did not come back.

Last step, in Claude desktop only: archive this run (`archive_session` `self`) as the last tool call, as the closing step of `{{agentContextPath}}/.agents/scheduled-tasks/README.md` (Format) says.
