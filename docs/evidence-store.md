# Shared evidence storage

## Routing and authority

`.agents/evidence-store.json` selects the canonical private evidence repository and its `main` branch. Governance, scripts, templates, skills and releases remain in `wbl-org/agent-context`; `logs/**`, including run-scoped plans, belong to the configured evidence repository. A governance range that adds or edits a `logs/**` path fails the `forbidden-paths` check of `run_checks.py`. Never write to both stores or fall back to a governance copy when synchronization fails.

This routing takes precedence over any older co-located-repository, plan-staging or single-transaction assumption; the other lifecycle, privacy, validation, ownership and review gates still apply. The evidence repository is a persistence destination, not an application development target or a generated repository projection.

## Local use

Each script finds its governance checkout from its own location: call it by full path from any directory and never `cd` into the checkout, since the Bash tool keeps that directory and the target repository's relative hooks then fail. Use logical paths, with no local machine paths in stable plans.

```powershell
python scripts/dev_run.py new --repository owner/repo --branch main --slug fix-grid --write-plan
python scripts/evidence_store.py sync --target logs/Development/owner__repo/branches/main
python scripts/dev_run.py pending logs/Development/owner__repo/branches/main --run-id <run-id>
python scripts/dev_run.py publish <absolute plan or run record path> [--base <commit> [--target-root <checkout>] | --no-handoff]
python scripts/evidence_store.py publish --receipt <receipt.json> --run-id <run-id> --path <logical-path> --message "docs(logs): save execution evidence"
python scripts/delivery_plan.py record --plan logs/Development/owner__repo/branches/main/plans/<run-id>/delivery-plan.md --row "<stage>|<owner>|<context>|<outcome>|<evidence>" --state current-stage=<stage>
python scripts/delivery_plan.py close --plan <delivery-plan path> --run-record <run.json> --row "close|<owner>|<context>|<outcome>|<evidence>" --state "Session status=SUCCESS" [--base <commit>] [--target-root <checkout>]
```

`new` synchronizes the new run's plan directory automatically, writes plans under the returned `evidence.root`, and returns absolute plan/run paths plus `evidence.receipt`. Templates still come from governance. Publish the completed plan immediately with that receipt; the generated template must be filled and validated first, and publication refuses an implementation, review, or delivery plan that `validate_plan.py` rejects, such as a delivery plan without its run's implementation plan. For final evidence, synchronize the target again, edit only the run-owned files under that new root, then publish their explicit paths, repeating `--path` as needed; an earlier receipt reports a concurrent evidence conflict for any path whose current bytes differ from both its receipt bytes and the candidate. A receipt also remembers the bytes its snapshot published or found already published, so the same snapshot can republish a plan it published, such as a task-creation plan set to `approved`, while bytes another writer published there since still conflict. `pending` synchronizes its logical target before inspecting plans and runs; configured storage refuses absolute snapshot paths so they cannot select stale legacy reads. Other consumers, including the state projector, use the synchronized target path under `evidence.root`; final state output stays isolated and untracked.

`dev_run.py publish` is the one command for a plan or a run record: it takes the snapshot of the files of one run from their path, moves them to a new snapshot of the target when they are outside the receipt's scope, as a run record is after `new` (a file whose bytes at the new head differ both from the first snapshot's and from the local file is a concurrent evidence conflict, so an older plan never replaces a newer one), validates them there, so that a record is checked against the target's published plans and records, and publishes them in one commit; a run record needs `--base` and must also pass `validate_local_handoff.py` within `--handoff-timeout` seconds (600 by default), a failed check publishes nothing, and without `--base` the command refuses the record unless `--no-handoff` states that its handoff is deliberately unchecked; plans publish without either. The handoff check inspects the checkout that holds the run's changes: for a run of another repository, such as an application, that is the application checkout, given as `--target-root` or taken from the working directory when one of its remotes (`origin`, or a fork's push remote) names the record's target repository, and `--base` is then a commit of that checkout (`--repository-root` stays the Agent Context checkout). A run of another repository that finds no such checkout is refused with that rule; `--no-handoff` then publishes its record unchecked. A local repository without any remote is recorded as `local/<folder>` and keeps plans and run records like any other: pass `dev_run.py publish` `--target-root <checkout> --target-without-remote`; `delivery_plan.py close` has no such option, since a delivery ends on a pull request. `evidence_store.py publish` remains for other evidence files; it refuses a path outside its receipt's target and names that target, the target to synchronize instead, and, for a plan or run record, the command that publishes it.

`delivery_plan.py` performs that republication for the delivery plan of `task-delivery-controller`. `record` synchronizes the plan's directory, appends each `--row` as the next numbered ledger row with the UTC time, writes `--state` values, adds a `--handoff` file as `handoff-<phase>.md`, validates the plan, and publishes the plan and the handoff together. `close` synchronizes the whole target, saves `--run-record` as `runs/<run-id>.json`, appends the final rows and the terminal status, runs the checks of `validate_plan.py`, `dev_run.py validate`, and `validate_local_handoff.py`, and publishes the plan, the record, and the handoff together. For a run of an application repository, run `close` from that repository's checkout or pass `--target-root <checkout>`, with `--base` a commit of it; `close` has no unchecked mode, so such a run closes only where its checkout is available. Neither publishes when a check fails, and `--dry-run` only runs the checks.

On Windows, snapshot paths start inside this checkout's `.cache/evidence-store/workspaces/`, so long target and run names exceed the 260-character limit: enable Windows long paths (`LongPathsEnabled`) on every machine that synchronizes, or the sync stops with that instruction.

Every sync performs a fresh fetch and creates a separate editable snapshot. Its compact JSON receipt records the repository, branch, head, scope and local root; it contains no transcript, complete history or mutable active-plan pointer. Read only materially relevant files. Retain the caller's snapshot while its edits or recovery remain useful; another sync never overwrites it. Workspaces and bare objects are ignored cache data, not Git worktrees or application files.

Publication stages only explicit files in an isolated index. It scans their exact bytes for secrets, validates new plans/runs, enforces plan/run ownership and run immutability, then compares those paths with the receipt's immutable base. Unrelated remote advances preserve the complete current remote tree and allow at most four attempts by default. Divergent same-path edits stop with a conflict and preserve the local candidate; equal bytes are idempotent. An uncertain push is fetched and verified before retrying; a failed push that left the remote unchanged is not retried and stops as a refused push, with Git's short status of the ref and never its other output. There is no force push, destructive reset, automatic conflict resolution or deletion operation. A local OS lock protects the object cache and is released by the OS after a crash. Fetch/access failures report `blocked`, never `fresh`.

`logs/**` publication to the configured repository is automatic under `.agents/permissions.json`, at the same plan/final-evidence checkpoints as before, unless a user limit forbids publishing for the target ([local-only exception](mutation-finalization.md#mandatory-mutation-final-maintenance-handoff)). Use the reusable publisher instead of creating a shared evidence checkout or staging unrelated files. Source commits still use the source repository's CI checks and its pre-push exact-commit independent review approval. The evidence repository has no source release workflow.

## Target directories and run IDs

Read before choosing a target directory, assigning a run ID, or creating a plan or run record; [`development-workflows.md`](development-workflows.md) section 1 links here.

Store one active state directory under:

```text
logs/Development/<owner>__<repository>/pr-<number>/
logs/Development/<owner>__<repository>/branches/<encoded-branch>/
logs/Development/<owner>__<repository>/tasks/<jira-key>/
```

A moved repository keeps its directory: the `evidenceDirectory` that [`.agents/repository-aliases.json`](../.agents/repository-aliases.json) names replaces `<owner>__<repository>`, so `wbl-org/agent-context` records under `WBLD4A__agent-context/`.

Select exactly one target directory in this order:

1. `pr-<number>` when an open pull request exists for the work;
2. otherwise `tasks/<jira-key>` when a Jira issue key identifies the work;
3. otherwise `branches/<encoded-branch>`.

`<encoded-branch>` is the branch name percent-encoded with no safe characters, equal to Python `urllib.parse.quote(name, safe="")`: `agent/project-navigation` becomes `agent%2Fproject-navigation`.

A run ID must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$` and must neither contain `..` nor end with `.` or `.lock`, because it can also name a Git branch. `scripts/project_development_state.py` defines this grammar, the `<run-id>#<id>` follow-up ref grammar, and `run_id_time`, which reads the time prefix of the four run-ID forms that the projection orders; the other development scripts import what they use from it, so that every reader orders and matches records alike. New runs use `YYYYMMDDTHHMMSSZ-<slug>` in UTC, with a lowercase kebab-case slug; the timestamp prefix orders runs when a record has no `completedAt`, `createdAt`, or `startedAt`.

`python scripts/dev_run.py new --repository <owner>/<repository> --slug <slug>` with the known `--pull-request <number>` (open pull request), `--jira-key <key>`, and `--branch <name>` applies these rules and prints the run ID, target directory, plan path, and run path; `--write-plan` also writes the plan from the template and refuses to replace an existing one.

Keep aliases in the immutable run target identity; the [isolated state projection](mutation-finalization.md#canonical-run-and-generated-state) exposes the latest aliases. An existing run keeps its original target directory and plan paths even if a pull request opens later. Resume it with its original target directory and known run ID; choose the PR directory for new runs only. Do not copy or move pending plans to the PR directory.

A run's plans sit in `<target>/plans/<run-id>/`, its record at `<target>/runs/<run-id>.json`, and its metrics corrections in `<target>/metrics/<run-id>/`. The publisher refuses a `logs/Development` path in a new directory outside a target of this layout or under another directory than the repository's evidence directory; earlier evidence, and new files in its existing directories, stay where they are.

### Run record contract

[`templates/development/run.json`](../templates/development/run.json) lists every field a reader may rely on; a reader treats any other field of an older record as absent. `dev_run.py validate`, which the publisher runs, also checks:

- **Responsible skill.** The leading skill name of `workflow`, before any `->`, `→`, `,`, `+`, `/` or space, is the skill responsible for the run: a route owner of `.agents/routing.json` or a skill under `.agents/skills`. Later names are supporting skills. `responsible_skill` of `scripts/project_development_state.py` is the one rule every reader applies, older records included.
- **Repository status.** `repository-complete`, `partial`, `blocked`, or `local-uncommitted`, which only a local-agent profile may record while its evidence publication is pending; the projection reads it as `partial`.

A published record never changes. `delivery_plan.py close` accepts a record already published when the one given holds the same JSON, or none. To fix its `metrics` block, `dev_run.py metrics <record> --correction "<reason>"` writes a correction `<target>/metrics/<run-id>/<UTC stamp>.json` (`schemaVersion` 1, `runId`, `correctedAt`, `reason`, `metrics`), published with `dev_run.py publish`. It keeps the record's required actions unless `--blocking`, `--non-blocking` or `--no-required-actions` (empty lists) states new ones; an action made only of digits is refused. `delivery_scorecard.py` reads the latest correction instead of the record's block.

## Readers

Every reader of development state takes `--logs-root`, else `AGENT_CONTEXT_LOGS`: a synchronized snapshot root or a clone of the evidence repository, holding `logs/Development`. Without either, `validate_development_records.py` and `report_development_retention.py` synchronize `logs/Development` afresh (`evidence_store.reader_root`), and `development_followups.py` reads the run records of a freshly fetched head from Git without materializing a snapshot (`EvidenceStore.read_files`). `lint_knowledge_base.py` lists the tracked repositories at a freshly fetched head without materializing a snapshot, and warns when the repository cannot be read. The `development-records` check of `run_checks.py` never synchronizes: it checks `AGENT_CONTEXT_LOGS` when set and is skipped otherwise, because publication already validates every new plan and run. `review_approval.py brief --plan` resolves the plan under `--logs-root`, and `validate_local_handoff.py` accepts a run record inside a snapshot: its inventory adds the snapshot files that are new or differ from the receipt head, and treats evidence already published unchanged, such as the plan, as persisted.

## Indexes

The evidence repository's root `INDEX.md` lists every repository with its target, run and plan counts and the most recent runs; each `logs/Development/<owner>__<repository>/INDEX.md` lists that repository's targets, most recent activity first, with the last run record and latest plan. Its own `scripts/build_index.py` derives them from the tree alone, so an unchanged tree regenerates identical files, and its `Refresh index` workflow is their only writer: after each push to `main` it regenerates them and pushes a `chore(index)` commit without force, retrying when `main` moved. Runs never publish an index. An index can trail `main` by one refresh, so list the repository directory when a target is missing from it.

A final handoff must synchronize the complete target, including its `plans/` and `runs/`, rather than reuse the plan-only receipt returned by `dev_run.py new`. The validator rejects required evidence outside the receipt scope and counts a local file as already persisted only when its exact Git blob exists at the receipt head.

## Interruption recovery

1. Read the latest immutable run records; use only a fresh isolated projection if needed ([canonical state rule](mutation-finalization.md#canonical-run-and-generated-state)).
2. Inspect run-scoped plans without a completed run record (`python scripts/dev_run.py pending <target-directory> [--run-id <run-id>]`); use the caller's known run ID instead of guessing from recency. A plan that a later record closed under `closesPlans` is listed under `closed`, with its resolution and closing run, instead of `pending`.
3. Revalidate GitHub, Jira, the instruction fingerprint, review, CI, and validation (section 4 of [`development-mutation-protocol.md`](development-mutation-protocol.md#4-invalidation-rules)).
4. Resume only still-applicable steps. Rebuild the projection from immutable runs in the repository-defined isolated output; never edit recovery facts into a tracked `state.json`.

Never infer that a pending mutation, test, publication, cleanup, plan update, or projection succeeded from an incomplete execution.

## Retention

Section 12 of [development workflows](development-workflows.md#12-privacy-and-retention) owns the retention of the evidence repository.

## Invalidation script

For the invalidation rules of section 4 of [`development-mutation-protocol.md`](development-mutation-protocol.md#4-invalidation-rules): `python scripts/invalidate_development_state.py --run <previous runs/<run-id>.json> --repository <checkout> --head <ref> --plan <plan>` (with `--base`, `--jira-updated-at`, `--review-identity`, `--ci-identity`, `--fingerprint`, `--validation-head`) names each changed category and the plan rows it touches. An identity not passed is unchecked, not current, and a run with no category checked exits 2 with `"complete": false`; a current dependency category does not check installed or external versions.
