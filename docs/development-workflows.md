# Development Run-State Protocol

Local-agent profiles: `chatgpt-local`, `codex-local`, `claude-local`, `copilot-local`, `antigravity-local`, `claude-app`. Sections 3–8, 10, 11: `development-mutation-protocol.md`. Files not inline are under `Load on demand`.

## 1. Target identity

Plan/log paths: `.agents/evidence-store.json` and [evidence storage](evidence-store.md#target-directories-and-run-ids) (directories, run IDs, `scripts/dev_run.py`), read before touching plans or logs. Sync only the selected target, publish only run-owned paths, one state directory per target. A rule naming a repository that moved, such as exactly `wbl-org/agent-context`, also matches each old name that `.agents/repository-aliases.json` maps to it, such as `WBLD4A/agent-context`.

## 2. Development execution modes

Pick the mode from the work that will occur; talk targeting no development artifact is out of scope.

### Read-only development path

No repository, skill-source, or Agent Context write except the review plan; advisory PR comments do not count.

1. Resolve the exact target and its current identity.
2. Get the verified context: read the local checkout once its identity, branch and HEAD are verified.
3. Read applicable instructions and only needed live evidence.
4. Before each fresh review, and a re-review that [the bounded re-review rule](review-workflows.md#advisory-review-plans) does not cover, run `review-planner`: `plans/<run-id>/review-plan.md` from the template, persisted and verified; neutral coverage only (no finding, severity, verdict, recommendation, or volatile identity); no implementation plan, `state.json`, `validation.json`, or run record.
5. Run the most specific specialist; `pr-reviewer` revalidates evidence and alone owns findings, severity, verdict, freshness, and advisory publication. No plan just to prove other work.
6. Revalidate the head and time-sensitive evidence before reporting.
7. Report result and evidence limits; no `agent-context-maintainer`.

If any other repository, skill-source, or Agent Context write is required, stop before the first such write and enter the mutation lifecycle below, reusing only current evidence whose stage is provable. Keep enough identity for the result, no mutation state.

### Runtime/mirror compatibility gate

Before using a skill whose installed and mirrored sources are inspectable: `python scripts/verify_skill_sync.py --repository-root <agent-context-snapshot> --compare-root <installed-skills-root> --skill <skill-name>`. `drift`/`missing`: never claim compatibility; reconcile before a critical mutation or verdict; uninspectable: record `unverified`. The sync lock proves only the mirror.

### Mutation lifecycle

Any other write, plan-only included, runs stages 1–8 in order, ending with `agent-context-maintainer`. Read [mutation-lifecycle.md](mutation-lifecycle.md) before stage 1, [mutation-finalization.md](mutation-finalization.md) before stage 8, [review-workflows.md](review-workflows.md) before any review, follow-up, review plan, or review of this run's changes.

### Post-implementation regression gate

An **executable-behavior change** changes behavior consumed by an application, script, workflow, test, database, configuration, or agent (including skill and instruction Markdown). Pure prose with no executable consumer is exempt; record why. After every such change, in every repository including `wbl-org/agent-context` and in local files outside any repository (client settings, a local Docker or compose stack, scripts), and before test planning or any review, run `regression-finder` in the context its skill requires; a found regression returns to the implementation owner and the gate reruns.

### Post-implementation test gates

After an executable-behavior change as defined in the regression gate above, read the [test-planning gate](test-planning-gate.md) before `test-planner` and the [implementation-testing gate](implementation-testing-gate.md) before tester handoff.

#### Agent Context exception

When every target is `wbl-org/agent-context`, skip the gate (checks and review validate); on explicit request read it and run `test-planner` per item 6, `implementation-tester` only if asked. `logs/Development/` writes are not targets; another changed repository keeps the gate.

### Instruction scope resolution

#### Stage 2, items 3 through 7

3. Run `scripts/resolve_instruction_scope.py` with source repository, profile, and mode (a plan-only run passes `--mode planning`; a run that will change any other file passes `--mode mutation`, plus `--mode skill-maintenance` for skill sources, manifests, or sync lock); read every file; keep the fingerprint. `always` never replaces a protected repository scope.
4. Unusable index or resolver: record it, read root `README.md`, every `.agents/*.md`, `.agents/manifest.yaml`, applicable `.agents/repository/**`, all `docs/*.md`, all `docs/runtime-profiles/*.md`, `code-quality/authoring-rules.md`, all `templates/development/*`.
5. A fingerprint (LF-normalized SHA-256) proves bytes, not applicability: reread on change, reopen nothing unrelated otherwise.
6. `--bundle-dir <dir>` (untracked) writes one `<fingerprint>.md` bundle; reading it satisfies item 3. Read each `Load on demand` file at its SHA-256 when its trigger applies or its owner skill runs. Read bundle sections as its header says; save the resolver JSON (`--brief` saves it beside the bundle and prints only its path, the fingerprint, and the counts), and every later resolution in the session passes `--known <latest saved JSON>` and reads only its delta bundle (new or changed files and on-demand rows).
7. Governed subagents get the bundle path and fingerprint, never rerun the resolver; brief pre-push reviewers with `scripts/review_approval.py brief` ([brief](../templates/development/independent-review-brief.md)); fact-finders get only question and paths. See [delegation](delegation-context.md).

#### Stage 3, item 2

2. Read the selected route's section of [route rules](route-rules.md), listed under `Load on demand`; stage 3 needs no new resolution, since routes add no instruction layer.

#### Stage 7, item 3

3. Revalidate from the earliest affected stage when head, docs, routing, Jira, logs, plan, reviews, CI, or capability change; before a new write to skill sources, a skill manifest, or the skill-sync lock rerun the resolver with `--mode skill-maintenance` added and `--known` (item 6), and read the delta.

## 12. Privacy and retention

This section owns both rules for every file Agent Context stores or publishes: instructions, skills, plans, run records, reports, handoffs, memory, and evidence. Other documents and skills link here instead of restating them.

- **Privacy:** never store credentials, tokens, secrets, customer data, private screenshots, proprietary source copies, complete patches, raw or private logs, unrestricted connector payloads, or long transcripts. Prefer identifiers, paths, hashes, timestamps, check results, and short conclusions. `python scripts/scan_sensitive_content.py scan --base origin/main` finds credential shapes in added lines (CI's `sensitive-content` check runs it); a clean scan does not replace reading what you store.
- **Retention:** keep active plans and optional ledgers while follow-up is possible; keep immutable run records and their run-scoped plans without a count limit, never pruned because a target gains runs; commit no raw data and remove temporary raw data once no longer needed; compact a closed target only when no follow-up is expected ([report](agent-context-maintenance.md#development-log-retention-report)).
- If persistence is unavailable, continue and report it.
