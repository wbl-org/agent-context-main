# Behavioral evaluation

Structural validation proves a skill is well formed, not that it triggers on the right requests or produces the intended result. This reference defines the behavioral check.

## When it is required

- Required for a new skill and for any change to a skill's frontmatter `description`, because the description alone decides triggering.
- Optional for other updates; run it when instructions change the skill's behavior materially.
- Record a skipped optional evaluation as `not-run`, never as passed.

## Where eval sets live

Store one set per skill at `.agents/skill-evals/<skill-name>/evals.json` in the repository that owns the skill mirror. Keep it outside the skill directory so the packaged archive and the mirror stay identical and runtimes never load test data. When no repository owns the skill, keep the set in a `skill-evals/<skill-name>/` directory next to the folder that holds your skills, never inside the skill itself (for a skill in `~/.claude/skills/csv-dedupe/`, use `~/.claude/skill-evals/csv-dedupe/evals.json`), and name that location in the report. Results do not go in the eval directory; record them in the run's validation evidence.

## Eval set format

```json
{
  "skill": "skill-name",
  "version": 1,
  "trigger": {
    "should_trigger": [{"id": "t1", "query": "realistic user request"}],
    "should_not_trigger": [{"id": "n1", "query": "near-miss request", "expected_owner": "sibling-skill"}]
  },
  "tasks": [
    {
      "id": "k1",
      "setup": "fixtures the runner prepares in the scratch directory, or an empty string",
      "prompt": "the user request",
      "expected": "what a good result looks like",
      "checks": ["objectively verifiable statement about the result"]
    }
  ]
}
```

- Write 8-10 `should_trigger` queries in the way users actually ask: casual wording, concrete paths or names, and requests that need the skill without naming it.
- Write 8-10 `should_not_trigger` near misses. Take them from sibling owners in `.agents/routing.json` and skills with overlapping keywords, and name the skill that should win in `expected_owner` (`none` when no skill applies). Obvious non-matches test nothing.
- Give a new skill at least three tasks. Tasks are optional for a description-only change.
- Tasks must be side-effect free: scratch directories and fixtures only, no pushes, comments, tickets, or production systems.

## Trigger evaluation

1. Build a catalog: the skill's candidate name and description, plus the current description of every `expected_owner` and of each route owner whose intents overlap.
2. Give the catalog and the queries, in shuffled order and without labels, to a fresh context that did not write or edit the skill: a subagent, a new chat, or a CLI session such as `claude -p` or `codex exec`. Ask it to pick, for each query independently, the single skill it would invoke first, or `none`.
3. A `should_trigger` query passes when the candidate is picked; a `should_not_trigger` query passes when it is not.
4. For an update, repeat with the previous description as the baseline to show the change does not regress. Equal scores show no regression but not the change's effect; to measure the effect, add near misses on the boundary the change moved.
5. Treat any failure as a finding: revise the description and rerun the whole set, or record the accepted miss with its reason.

In an Agent Context checkout, `python scripts/skill_eval.py` covers the mechanical steps:

- `check <evals.json>`, with `--new-skill` for a new skill, checks the set against the format above.
- `prepare-trigger <evals.json> --skill-md <SKILL.md> --output-dir <dir>` builds the catalog from the given description, every `expected_owner`, and the owners of the skill's routing project, then writes the shuffled, unlabeled `trigger-prompt.md` for the fresh context and an `answer-key.json` that context must not see. Add other overlapping owners with `--include <skill>`, and prepare the baseline from the previous `SKILL.md` in another directory.
- `score --answer-key <key> --answers <answers.json> --evaluator <runtime and model> --output <record.json>` scores the context's JSON answers, failing an answer that is neither `none` nor a catalog skill and an answer to a request the key does not hold; `--baseline-key` and `--baseline-answers` add the baseline and its regressions, and `--self-assessed` records an inline run.

## Task evaluation

1. Run each task twice in fresh contexts working in separate scratch directories: once with the saved skill loaded, once as a baseline without it (new skill) or with the previous version (update).
2. Grade in another fresh context that did not execute the task. Mark each check pass or fail and cite the evidence; unclear evidence is a fail.
3. Flag a check that passes in both runs as non-discriminating and strengthen it; it measures nothing about the skill. When the baseline already follows the rule being checked, keep the check only as a regression guard and record the reason.
4. Read the execution transcripts, not only the outputs: drop instructions that cause wasted steps, and bundle a script when every run rewrites the same helper.

## Without an independent context

When the runtime cannot open a fresh context, run the queries and tasks one at a time inline, state that the result is self-assessed and less rigorous, and ask the user to review the task outputs before claiming the behavior is verified.

## Recording results

Record in the run's validation evidence: the eval set path, the evaluator runtime and model, candidate and baseline pass counts for triggers and checks, failing IDs, non-discriminating checks, and limitations. Report the skill as behavior-evaluated only with this evidence.

## Description iteration

- Lead with the main capability and the intents the skill owns; write in the third person.
- Cover implicit requests for owned intents only; name real neighboring owners briefly instead of claiming their work.
- Keep the description at most 1024 characters, without angle brackets.
- Generalize from failures rather than adding the failing query's exact words, which overfits to the eval set.
