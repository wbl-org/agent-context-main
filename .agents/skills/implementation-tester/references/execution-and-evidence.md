# Test data, execution ordering and evidence

## Contents

- 5. Test data and temporary state
- Allowed temporary setup
- Durable source changes are not setup
- Cleanup
- 6. Execution ordering
- Interaction groups
- 7. Evidence ledger
- Evidence sufficiency

## 5. Test data and temporary state

Interpret planner data requirements as execution prerequisites.

### Allowed temporary setup

The tester may create temporary runtime data when the active executor is authorized and cleanup is deterministic, for example:

- disposable database rows in a test database;
- temporary files under an isolated test directory;
- temporary in-memory/mock state;
- ephemeral service configuration or process state;
- test accounts/entities already allowed by the verified environment.

Prefer transaction rollback, existing reset scripts, isolated fixtures, or reversible setup.

For an application database, prefer a disposable instance of the test database that the target repository's context (`.agents/repository/<repo>/context.md`) names, when it names one, over a shared or dev-stack database: `up` migrates the branch's database scripts with tSQLt and seeds, `reset` returns to that baseline between cases, `test` runs tSQLt in the container, and `down` is the cleanup.

A browser profile (a Playwright persistent context or a Chrome `--user-data-dir`, which holds cookies, IndexedDB, and Local and Session Storage) and an ad hoc driver's scratch state go in a directory under the operating system's temporary directory, outside every repository, including the target, Agent Context, and the evidence repository; remove it at cleanup. Keep only evidence (screenshots, videos, reports) in the evidence location.

### Durable source changes are not setup

Do not edit committed fixture factories, test source, application source, migration source, workflow YAML, or dependency files from this skill. When a required case needs durable test infrastructure:

- classify the case as blocked by missing test infrastructure (`test-infrastructure`), never as an external or environment blocker, since seeding can supply it ("Missing test data: seed, then test" of `docs/test-authoring.md`);
- route the change to the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root when test/fixture/harness source is the missing piece;
- require a fresh `test-planner` handoff after that durable mutation before final testing resumes.

### Cleanup

For each case or shared group that mutates temporary state, record:

- setup performed;
- reset/cleanup method;
- cleanup result;
- residue or side effects if cleanup failed.

A required cleanup failure prevents `tester_status: passed`.

## 6. Execution ordering

Use the planner's priority and dependency order, refined by execution safety.

Recommended order:

1. target/freshness and prerequisite checks;
2. deterministic narrow automated cases that can fail fast;
3. exact known-failure/error-code regressions;
4. state-transition and persistence cases;
5. interaction groups in planner-specified order;
6. broader integration/build/CI evidence;
7. environment-specific/manual cases;
8. final cleanup and freshness verification.

### Interaction groups

Preserve group semantics. If the planner requires `A -> B`, `B -> A`, concurrent execution, reload between actions, or failure/cancellation followed by another feature, execute and ledger those sequences distinctly unless one execution genuinely proves all required variants.

Do not mark the entire group passed because each feature passed in isolation.

## 7. Evidence ledger

Maintain one logical entry per planner case.

Each entry should contain:

- `case_id`;
- `planner_priority`;
- `executor` (`chatgpt-local`, `codex-local`, `claude-local`, `copilot-local`, `claude-app`, or `external-manual`);
- `status` (`passed`, `failed`, `blocked`, or `not-executed`);
- `tested_change_identity`;
- `preconditions_verified`;
- `environment_identity` relevant to the case;
- `data_setup` and data-state identity;
- `execution` — command, API/tool action, or concise manual steps actually performed;
- `expected_result`;
- `observed_result`;
- `assertion_evidence` — what proves or disproves the expected result;
- `error_code_or_message` when material;
- `known_failure_mapping` when applicable;
- `interaction_group` when applicable;
- `variant_results` for a grouped case — one result per variant the case `covers`: `passed`, `failed`, `blocked`, `insufficient`, or `not-reached` with the variant or condition that prevented it;
- `cleanup_required`;
- `cleanup_status`;
- `blocker` when blocked/not executed;
- `evidence_source` — concise source/tool/run identity, not a raw log dump.

The ledger that `scripts/compute_test_verdict.py` reads (section 11) condenses this entry: its `id` is the `case_id`, its `outcome` the `status`, and its `evidence` the `assertion_evidence` and `evidence_source`. Its extra `insufficient` outcome records the real but weaker evidence that the next subsection keeps `blocked` or `not-executed`, so the script never counts it as passed.

A grouped case keeps one entry. Derive its condensed `outcome` from its `variant_results`, taking the first rule that applies: `failed` when any variant failed; `blocked` when any variant was blocked; `not-executed` when any variant was not reached; `insufficient` when any variant's evidence is insufficient; otherwise `passed`. Its entry `status` is the same value, except that an `insufficient` outcome keeps the status `blocked` or `not-executed` as `Evidence sufficiency` requires. Name the failed, blocked, unreached, or insufficient variants in the entry's evidence or blocker, so the condensed ledger still shows which part of the case is missing.

### Evidence sufficiency

A case may be `passed` only when the observed evidence materially establishes its expected result under the required preconditions.

Examples of insufficient evidence:

- process exit code 0 when the planner case requires a particular persisted value that the test never asserts;
- build success when the planner case is functional behavior;
- reading test source without running it;
- an older CI result from a different head;
- a screenshot with no verified setup when state matters;
- a local-agent summary saying "tests passed" without commands/results;
- fake data existing without exercising the behavior.

When evidence is real but weaker than required, keep the case `blocked` or `not-executed` and explain what assertion/evidence is missing.
