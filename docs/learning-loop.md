# Learning loop

The weekly [`correction-miner`](../.agents/scheduled-tasks/correction-miner/SKILL.md) scheduled task turns what the user had to repeat to agents, and the tool errors that recur, into pushed changes, and measures whether each change worked. [`scripts/correction_miner.py`](../scripts/correction_miner.py) counts; [`scripts/learning_loop.py`](../scripts/learning_loop.py) picks the clusters to change, records each pushed change, measures its effect and writes the weekly report.

The same task then reconciles the workstation with Agent Context (its step 8): [`scripts/instruction_drift.py`](../scripts/instruction_drift.py) `local` compares `~/.claude/CLAUDE.md` and `settings.json` with the fragments and lists the memories that repeat, contradict or should become rules, and the run promotes, retires or allowlists each one and prunes the backups. The repository side of the same check runs weekly in `weekly-instruction-drift.yml`.

## Weekly run

1. The miner reads the last seven days of local Claude transcripts and writes a report of counts and redacted excerpts. A cluster (an error class, a shell-guard entry, or a repeated short message) is flagged when it reaches `correction_miner.py --threshold` (default 10) while new or growing.
2. `learning_loop.py measure` measures every earlier change against the new report.
3. `learning_loop.py candidates` lists the flagged clusters that need a change. A cluster is skipped when the ledger holds a change for it whose effect is not `worse`, when a commit of `origin/main` carries its `Learning-Loop-Cluster:` trailer without a ledger entry (listed under `unrecorded`, which the run then records), or when an open issue of `wbl-org/agent-context` names its id. A `worse` change makes its cluster a candidate again. There is no weekly cap and no automatic retirement of a change.
4. For each candidate, the run makes the change its routing asks for, in one commit whose message ends with the trailer `Learning-Loop-Cluster: <cluster id>`, and pushes it to `main` through the independent-review pre-push gate of `local-agent-baseline.md`:
   - `hook-or-check`: a shell-guard rule (`claude-mods/shell-guard/hooks/rules.ts`, with its `common-problems/` entry), a hook, or a script check; for an error the client already refuses by itself, such as Claude Code's foreground-sleep block, a shell-guard session-start lesson line (`NOTICES` in `claude-mods/shell-guard/hooks/teach.ts`, with its `common-problems/` entry) instead of a second refusal;
   - `eval-case`: a case in `.agents/skill-evals/<skill>/evals.json` for the skill the repeated correction concerns;
   - `rule-line`: one scoped instruction line, or a `common-problems/` entry;
   - `allow-list-review`: the user declining a tool call in a permission prompt, which no change of the loop can prevent; the miner never flags it, and its count in the miner report, also in the weekly report's `topClusters` while it ranks among them, tells the user when to review their permission allow-list;
   - `expected-outcome`: a test run's own failure report (`test failure`), an expected step of development rather than a preventable mistake; the miner never flags it. Usage errors (`command usage error`) and other failed commands keep `hook-or-check`.

   When the redacted evidence supports no safe change, the run files the issue through `github-issue-reporter` instead.
5. `learning_loop.py record` adds each pushed change to the ledger; `learning_loop.py weekly` writes the weekly report; the run publishes the miner report, the ledger and the weekly report to the evidence repository.

## End-of-task retro

At the close of a delivery, after `dev_run.py metrics` (see the controller's final run record), `learning_loop.py retro` lists what cost the delivery time or rework and places each lesson the delivery drew from it. It writes nothing: it prints JSON, and the delivery applies each placement through its owner.

```text
python scripts/learning_loop.py retro --run-record <run.json> --delivery-plan <delivery-plan.md> \
  --projects-root ~/.claude/projects --lessons <lessons.json> --ledger <ledger.json> \
  --repository-root <target checkout> --memory-dir <client memory directory>
```

- `signals`: counts only, rework first. From the run record's `metrics`: review revisions, defects after review, gate refusals, interrupts and follow-up human messages. From the delivery plan: correction cycles, regression passes that found a regression, and recoveries. With `--projects-root`, the run's own transcript (`metrics.source.transcriptSession`, between its `since` and `until`), counted with the miner's classes: each tool-error class and shell-guard entry carries its miner `clusterId`.
- `lessons`: the delivery writes a JSON list of lessons, one object each, with `id` (kebab-case, at most 58 characters so `retro-<id>` fits a follow-up id), `kind`, `summary` (one line), `match` (the phrase, 8 to 120 characters, that an existing line holding the lesson would contain), and `clusterId`, required when the lesson comes from a signal that carries one; a `repository-fact` also needs `repository` (`<owner>/<name>`) and may name `path`. An invalid lesson exits 1.

| `kind` | Destination | Applied by the delivery |
| --- | --- | --- |
| `workflow-rule` | `agent-context` | through `agent-context-maintainer` (`skill-updater` for a skill) under the pre-push gate, or `github-issue-reporter` when this session cannot complete it |
| `repository-fact` | `repository-doc` | as a run-record `followUps` entry `retro-<id>` naming the doc; the next delivery on that repository applies it |
| `personal-fact` | `memory` | by updating the named memory file, or adding one fact file and its index line |

Each lesson gets one action. A lesson whose `match` repeats an earlier lesson's is a `duplicate`. A lesson with a `clusterId` is deferred to the weekly run (`weekly-loop`, with the ledger's latest change and effect for that cluster): the retro never makes a change of its own for a cluster the miner counts, so the two loops never compete. Otherwise the retro searches the destination (the Agent Context instruction directories, the target checkout, or the memory directory) for the `match` phrase, case and spacing ignored, and answers `update-existing` with the file and line of each hit, or `add`; an unsearched destination answers `add` with `searched: false`. The report names the lessons in one to three lines, or nothing when there is no new lesson.

## Files

Under `logs/Research/correction-miner/` of the evidence repository:

| Path | Content |
| --- | --- |
| `<YYYY-MM-DD>.json` | Miner report of the week (`correction_miner.py`). |
| `ledger.json` | Every change the loop pushed, with its measurements. |
| `weekly/<YYYY-MM-DD>.json` | Weekly learning-loop report. |

They hold only cluster ids, counts, commits, changed paths, one-line summaries and the miner's redacted excerpts: never message text, transcript content, paths of the workstation, or identities. The two dated report paths are first-publication-wins: evidence_store refuses replacement with different bytes even after a fresh sync. The ledger remains mutable under the normal conflict checks.

## Subagent refusals

Miner reports include `shellGuardSubagentEntries`, a per-entry count of refusals in subagent transcripts. It is a subset of `shellGuardEntries`; subtract it from the total to obtain the non-subagent count. An absent entry in a present map means zero; an absent map in an older report means the split was not collected, not zero. The existing cluster counts, flags and ledger measurements still use the aggregate.

## Effect rule

A change is measured only on a miner report dated after the week of the change. With `before` the cluster's count in the week of the change and `count` its count in the later report (0 when the cluster is absent):

| Effect | Condition |
| --- | --- |
| `effective` | `count <= 0.75 × before` |
| `worse` | `count >= 1.25 × before` and `count > before` |
| `neutral` | otherwise |
| `pending` | no later report yet |

The latest measurement is the change's effect; every measurement is kept, one per report date.

## Ledger schema

`ledger.json`:

```json
{
  "schemaVersion": 1,
  "entries": [
    {
      "clusterId": "shell-guard:large-file-printed-through-a-shell",
      "routing": "hook-or-check",
      "commit": "<40-hex commit on main>",
      "date": "2026-11-16",
      "countBefore": 14,
      "paths": ["claude-mods/shell-guard/hooks/rules.ts"],
      "summary": "One line: what the change does",
      "measurements": [{"date": "2026-11-23", "count": 6, "delta": -8, "effect": "effective"}],
      "effect": "effective"
    }
  ]
}
```

## Weekly report schema

`weekly/<YYYY-MM-DD>.json`, `schemaVersion` 1:

| Field | Content |
| --- | --- |
| `date` | Local date of the miner report. |
| `minerReport` | Logical path of the miner report it summarizes. |
| `window` | The miner window: `since`, `until`, `days`. |
| `headline` | `humanMessages`, `pullRequestsCreated`, `humanMessagesPerPullRequest` (human messages per pull request created; `null` without pull requests) and `headlineDelta` against the previous report. |
| `headlineTrend` | Up to 26 points, oldest first, one per miner report up to `date`: `date`, `humanMessages`, `pullRequestsCreated`, `humanMessagesPerPullRequest`. |
| `flaggedCount` | Number of flagged clusters this week. |
| `topClusters` | The ten largest clusters: `id`, `routing`, `count`, `previous`, `delta`, `flag`. |
| `pushed` | Changes recorded this week: `clusterId`, `routing`, `commit`, `countBefore`, `paths`, `summary`. |
| `effects` | Every earlier change: `clusterId`, `routing`, `commit`, `date`, `countBefore`, `count` and `delta` of its latest measurement, `effect`, `weeksMeasured`. |
| `effectSummary` | Number of ledger changes per effect: `effective`, `neutral`, `worse`, `pending`. |
| `outcomes` | Flagged clusters not changed this week: `id`, `outcome` (`issue` or `skipped`), `detail` (issue link or reason). |
| `subagentLesson` | Only in reports published while issue #263 was open: its decision, counts and redacted evidence. No longer written. |

The team portal ([`agent-context-ui`](https://github.com/wbl-org/agent-context-ui)) shows the latest weekly report and the ledger in the "Learning loop" section of its Stats page.
