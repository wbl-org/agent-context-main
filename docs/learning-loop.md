# Learning loop

The weekly [`correction-miner`](../.agents/scheduled-tasks/correction-miner/SKILL.md) scheduled task turns what the user had to repeat to agents, and the tool errors that recur, into pushed changes, and measures whether each change worked. [`scripts/correction_miner.py`](../scripts/correction_miner.py) counts; [`scripts/learning_loop.py`](../scripts/learning_loop.py) picks the clusters to change, records each pushed change, measures its effect and writes the weekly report.

The same task then reconciles the workstation with Agent Context (its step 8): [`scripts/instruction_drift.py`](../scripts/instruction_drift.py) `local` compares `~/.claude/CLAUDE.md` and `settings.json` with the fragments and lists the memories that repeat, contradict or should become rules, and the run promotes, retires or allowlists each one and prunes the backups. The repository side of the same check runs weekly in [`weekly-instruction-drift.yml`](../.github/workflows/weekly-instruction-drift.yml).

## Weekly run

1. The miner reads the last seven days of local Claude transcripts and writes a report of counts and redacted excerpts. A cluster (an error class, a shell-guard entry, or a repeated short message) is flagged when it reaches `correction_miner.py --threshold` (default 10) while new or growing.
2. `learning_loop.py measure` measures every earlier change against the new report.
3. `learning_loop.py candidates` lists the flagged clusters that need a change. A cluster is skipped when the ledger holds a change for it whose effect is not `worse`, when a commit of `origin/main` carries its `Learning-Loop-Cluster:` trailer without a ledger entry (listed under `unrecorded`, which the run then records), or when an open issue of `wbl-org/agent-context` names its id. A `worse` change makes its cluster a candidate again. There is no weekly cap and no automatic retirement of a change.
4. For each candidate, the run makes the change its routing asks for, in one commit whose message ends with the trailer `Learning-Loop-Cluster: <cluster id>`, and pushes it to `main` through the independent-review pre-push gate of [`local-agent-baseline.md`](runtime-profiles/local-agent-baseline.md):
   - `hook-or-check`: a shell-guard rule (`claude-mods/shell-guard/hooks/rules.ts`, with its `common-problems/` entry), a hook, or a script check; for an error the client already refuses by itself, such as Claude Code's foreground-sleep block, a shell-guard session-start lesson line (`NOTICES` in `claude-mods/shell-guard/hooks/teach.ts`, with its `common-problems/` entry) instead of a second refusal;
   - `eval-case`: a case in `.agents/skill-evals/<skill>/evals.json` for the skill the repeated correction concerns;
   - `rule-line`: one scoped instruction line, or a `common-problems/` entry;
   - `allow-list-review`: the user declining a tool call in a permission prompt, which no change of the loop can prevent; the miner never flags it, and its count in the miner report, also in the weekly report's `topClusters` while it ranks among them, tells the user when to review their permission allow-list;
   - `expected-outcome`: a test run's own failure report (`test failure`), an expected step of development rather than a preventable mistake; the miner never flags it. Usage errors (`command usage error`) and other failed commands keep `hook-or-check`.

   When the redacted evidence supports no safe change, the run files the issue through `github-issue-reporter` instead.
5. `learning_loop.py record` adds each pushed change to the ledger; `learning_loop.py weekly` writes the weekly report; the run publishes the miner report, the ledger and the weekly report to the evidence repository.

## End-of-task retro

At the close of a delivery, after `dev_run.py metrics` (see the controller's [final run record](../.agents/skills/task-delivery-controller/references/final-run-record.md)), `learning_loop.py retro` lists what cost the delivery time or rework and places each lesson the delivery drew from it. It writes nothing: it prints JSON, and the delivery applies each placement through its owner.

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

They hold only cluster ids, counts, commits, changed paths, one-line summaries, structured lesson evidence and the miner's redacted excerpts: never message text, transcript content, paths of the workstation, or identities. The two dated report paths are first-publication-wins: evidence_store refuses replacement with different bytes even after a fresh sync. The ledger remains mutable under the normal conflict checks.

## Measuring subagent lessons

Miner reports now include `shellGuardSubagentEntries`, a per-entry count of refusals in subagent transcripts. It is a subset of `shellGuardEntries`; subtract it from the total to obtain the non-subagent count. An absent entry in a present map means zero; an absent map in an older report means the split was not collected, not zero. The existing cluster counts, flags and ledger measurements still use the aggregate.

For [issue #263](https://github.com/wbl-org/agent-context/issues/263), the published [November 30](https://github.com/wbl-org/agent-context-logs/blob/b305e75b83dcda7b3df08b271032cc78f1f93499/logs/Research/correction-miner/2026-11-30.json) and [December 7](https://github.com/wbl-org/agent-context-logs/blob/b305e75b83dcda7b3df08b271032cc78f1f93499/logs/Research/correction-miner/2026-12-07.json) seven-day reports show that `shell-guard:large-file-printed-through-a-shell` fell from 124 to 90 refusals (-34, -27.4%), while session transcripts decreased from 97 to 95 and subagent transcripts increased from 311 to 409. The aggregate meets the loop's reduction threshold below, but the historical reports lack the subagent split. The December 7 total bounds subagent refusals to at most 90 without establishing their exact decrease; the issue's separate baseline (98 subagent refusals out of 117) must not be treated as the split of the 124-count report. The December 7 window also starts before shell-guard 0.7.0 was released, and the reports do not establish which sessions had loaded it.

The refusal already recommends the Read tool with `offset` and `limit`; the aggregate decrease alone does not justify changing that guidance. The instrumentation does not complete #263. Keep it open until the weekly run records the comparison and follows through on the decision. Each week while it is open:

1. Verify a full seven-day post-deployment window (exactly 168 elapsed hours between timezone-aware instants, not seven civil date changes; the miner subtracts seven days from its fixed-offset run timestamp) with shell-guard 0.7.0 (or a later version retaining the lesson) installed and all relevant sessions restarted before its start. Record the window, version/exposure evidence, subagent transcript count and population/counting-method comparability with the baseline. The issue's 98 refusals are a usable baseline only if those checks establish equivalence; otherwise obtain a verified comparable pre-deployment count. The current miner only accepts a trailing `--days` window, so do not claim it can replay a fixed historical interval.
2. Save the verified facts as a scratch JSON object outside the evidence root (use `{}` when none are verified). Run `learning_loop.py subagent-lesson --report <new report> --evidence <file>`. The command reads only the subagent map, never the aggregate, and returns `pending` with fixed reason codes when prerequisites are missing. A present map missing the target key means zero refusals. The standalone `--baseline-count` interface remains for ad hoc comparisons, but the scheduled publication must use structured evidence.
3. Pass the same scratch file to `learning_loop.py weekly --subagent-evidence <file>`; the command recomputes the decision and includes it under `subagentLesson` in the weekly JSON. Preserve the original file and miner report across conflict retries when neither dated report has been published. Before retrying, inspect the fresh snapshot: if both dated reports exist, adopt them without overwriting or regenerating either and reconcile only the ledger (measure against the published miner report; record missing already-pushed changes with their original counts). If only one exists, preserve it and leave the issue open. Recover the published weekly decision, not the losing run's scratch comparison. No conflict retry replays a candidate change or guidance mutation. This is a measurement-only phase: no guidance mutation or issue closure. `effective` means a reduction of at least 25% (for a verified baseline of 98, at most 73 refusals); `revise` means the reduction is smaller; `pending` leaves #263 open. Never infer an effect from aggregate counts. The aggregate ledger continues to operate independently.
4. Publish the weekly JSON and verify its exact content in a fresh evidence-store sync snapshot. Run `learning_loop.py subagent-closeout --weekly-report <expected weekly JSON> --receipt <fresh sync receipt>`. A missing or different remote report yields `awaiting-publication`; a non-decisive report yields `pending`. Neither authorizes mutation or closure. The command is read-only, and the caller must obtain a fresh sync receipt rather than reuse a mutable publication workspace. The immutable report link uses the synchronized remote commit.
5. Only after verified publication, acquire the issue-wide shared reservation with `evidence_store.py subagent-closeout-lock acquire` before either corrective or close-only mutations. The canonical evidence store CAS serializes acquisitions across checkouts using `logs/Research/correction-miner/closeout-263.json`; only `acquired` grants authority. On `held` or error, stop the closeout without mutations. Under the reservation, reread the issue (stop if closed), fresh published report, gate result, main history and release records. On `action-required` (revise), check #263 comments and main/release history for an existing correction, reuse an existing pushed correction and resume only any unfinished mod publication/verification, or, if no correction exists on main, route the bounded Read offset/limit guidance change through `agent-context-maintainer` and `mod-publisher` under the normal publication gate with a non-closing reference. Record its full commit and release in the issue with the report link. Supply the verified full SHA to `subagent-closeout --correction-commit <SHA>` to obtain `ready-to-close`. Effective goes directly to `ready-to-close` without a correction. Record and verify an issue comment containing the immutable report link, decision and, for revise, correction commit and release before closing. If any action, publication or comment verification fails, leave the issue open. Resume from the already published decisive report and existing correction/comment, including on catch-up runs; do not repeat a released change or replay mutations in publication retries. Hold the reservation through correction, release verification, issue comment and closure; release with `evidence_store.py subagent-closeout-lock release --owner <acquired owner>` only when all external actions are finished or definitively stopped. The reservation never expires: after interruption or an uncertain external action, an operator must verify that the recorded owner and all its delegated/external actions have stopped before releasing that exact owner (inspect with `subagent-closeout-lock status`). A subsequent run acquires a new owner and repeats the state checks, reusing existing commits, releases and comments. No automatic stale takeover is safe without fencing the external actions.

### Structured subagent evidence

Only the following fields are retained; omitted or invalid values become null or false. No free-text evidence, transcript paths or message content is copied. These are attestations of checks performed by the scheduled agent, not automatic detection of installed versions.

| Input field | Meaning |
| --- | --- |
| `baselineCount`, `baselineSubagentTranscripts` | Verified positive baseline refusal and transcript counts. |
| `baselineSince`, `baselineUntil` | Timezone-aware ISO timestamps bounding exactly 168 elapsed hours, ending no later than the new report's start. Offset changes are allowed only when the elapsed interval remains seven days. |
| `baselineVerified` | True only when the baseline count and window were verified against the source. |
| `shellGuardVersion` | Verified installed numeric major.minor.patch version (at least 0.7.0). |
| `sessionsRestartedBy` | Timezone-aware ISO timestamp by which all relevant sessions had restarted, no later than the new window's start. |
| `exposureVerified`, `lessonRetained` | True only when the verified version retained the lesson and all relevant sessions were exposed throughout the window. |
| `populationComparable`, `countingMethodComparable` | True only after verifying equivalence with the baseline. |

The optional weekly `subagentLesson` object contains the normalized `evidence`, `baselineCount`, `count`, `subagentTranscripts`, `decision` and `pendingReasons`. The outer `window` identifies the post window. Pending reasons are fixed codes: `baseline-unverified`, `post-window-unverified`, `deployment-exposure-unverified`, `comparability-unverified`, `subagent-split-missing`, `subagent-transcripts-missing`. Effective and revise have an empty reasons list. Older weekly reports and runs without the optional input remain valid, but absence of the object does not establish a decision.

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
| `subagentLesson` | Optional structured #263 decision, counts, pending reason codes and redacted evidence; see Measuring subagent lessons. |

The team portal ([`agent-context-ui`](https://github.com/wbl-org/agent-context-ui)) shows the latest weekly report and the ledger in the "Learning loop" section of its Stats page.
