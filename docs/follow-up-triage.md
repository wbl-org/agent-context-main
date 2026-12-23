# Follow-up triage

A run records the work it leaves for later as `followUps` in its run record ([mutation finalization](mutation-finalization.md)), and a later run closes one through `closesFollowUps`. Intake closes the follow-ups of its own target, but nothing else does: an old follow-up stays open in the evidence repository and never shows among the issues. Triage closes each follow-up that is old enough, or moves it into a GitHub issue, so the open issues hold all the known work.

The weekly [`follow-up-triage`](../.agents/scheduled-tasks/follow-up-triage/SKILL.md) scheduled task runs this procedure. A session may run it on request too. `agent_context_health.py` names this page when an open follow-up of `wbl-org/agent-context` is 14 days old or more. The follow-ups of other repositories are left to the deliveries of those repositories.

## Procedure

1. **List.** `python scripts/development_followups.py --repository wbl-org/agent-context --status open --older-than 14 --brief` lists the open follow-ups at least 14 days old. Younger ones stay open: intake and the next delivery on their target usually close them.
2. **Check each one against `origin/main`**, never the working tree. Use the code, `git log --grep` and an issue search. Give each follow-up one verdict, with its evidence:
   - `fixed`: main already does what it asks. The evidence is a commit or a `file:line`.
   - `obsolete`: what it names is gone, or its premise no longer holds, such as a merged pull request it waited for.
   - `covered`: an open issue tracks the same work, or a closed issue settled it.
   - `open`: the work is still missing.

   When a few commands cannot settle a follow-up, mark it `open` and say that it is unverified.
3. **Group the open ones by subject** (one hook, one script, one skill, one workflow), never one issue per follow-up. File each group through `github-issue-reporter`, which deduplicates against the open issues. The issue lists every ref (`<run ID>#<id>`) with its summary and evidence. A group that needs a person, a decision or another repository becomes one issue saying so, in the tracker the reporter supports. Work for a repository outside that scope is dropped with a reason that names the repository, not filed.
4. **Close everything triaged in one run record.** The triage run writes its own plan and run record (`python scripts/dev_run.py new`, target `branches/main` of `wbl-org/agent-context`). The record lists each triaged follow-up under `closesFollowUps`, with a resolution that names the evidence: `fixed by <commit or file:line>`, `obsolete: <reason>`, `tracked in #<issue>` (for `covered` and for the newly filed groups) or `dropped: <reason>`. A closing entry never edits the run that opened the follow-up, since run records are immutable. Publish the plan and record with `dev_run.py publish`, as for any run.

## Bounds

- File at most 8 issues in one run. When more groups remain, keep the rest open for the next run and report the count.
- Check at most 20 follow-ups in one run, oldest first, when the machine is loaded (`scripts/machine_load.py check` exits 1) or its load is unknown.
- Never comment on, edit or close an existing issue during triage; a `covered` follow-up only cites it.
- A follow-up of the run doing the triage, or of a run still in progress (its pull request open, its branch unmerged), stays open: its own delivery closes it.
