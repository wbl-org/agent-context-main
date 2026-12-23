---
name: follow-up-triage
description: Every Wednesday, close the run-record follow-ups of Agent Context that are 14 days old or more and already fixed, obsolete or tracked, and file the rest as a few issues grouped by subject.
---
Triage the old follow-ups of `wbl-org/agent-context` by the procedure of `{{agentContextPath}}/docs/follow-up-triage.md`, working in `{{checkoutPath}}`.

1. Follow the Agent Context bootstrap: resolve the scoped instructions for `wbl-org/agent-context` in `mutation` mode, apply the active permission profile, and read `docs/follow-up-triage.md`.
2. Bring `{{agentContextPath}}` current, then count: `python "{{agentContextPath}}/scripts/development_followups.py" --repository wbl-org/agent-context --status open --older-than 14 --count`. When it reports 0 open, or the logs cannot be read (exit 2), report that and stop here: no plan, no record. When the count is marked INCOMPLETE (exit 1), say so in the report, since unreadable records may hide follow-ups.
3. When `{{agentContextPath}}/scripts/machine_load.py` exists, run `python "{{agentContextPath}}/scripts/machine_load.py" check --kind session` before the checks. When it exits with any status but 0 (1 means memory, disk or sessions over the limit), or the script is missing, apply the 20-check bound of the procedure.
4. Run the procedure: check each listed follow-up against `origin/main`, file the open ones grouped by subject through `github-issue-reporter` (at most 8 issues), then write, validate and publish one plan and one run record that close every follow-up triaged.
5. Report the counts per verdict, each issue filed (URL and the refs it holds), the follow-ups left for the next run, and the published run record.

Last step, in Claude desktop only: archive this run (`archive_session` `self`) as the last tool call, as the closing step of `{{agentContextPath}}/.agents/scheduled-tasks/README.md` (Format) says.
