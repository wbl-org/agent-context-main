# Output structure, handoff and completeness gate

## Contents

- Output structure
- Resolved target
- Evidence inventory
- Remaining test cases
- Cross-feature interaction matrix
- Failure and error-code coverage
- Environment and data requirements
- Excluded candidates
- Blocked required coverage
- `implementation_tester_handoff`
- Completeness gate

## Output structure

Return a concise but complete plan using this structure.

Keep this execution handoff and its evidence distinct from the manual presentation delivered to the user. Under item 6 of `docs/test-planning-gate.md`, the automatic manual plan contains only required cases and variants still outstanding at delivery time that require human execution (`automation: manual`), excluding current equivalent validation completed before or after planning. Refresh the manual plan and matching keyword companion after downstream execution without rewriting the original handoff or historical evidence. For automatic delivery, if no required manual case or variant remains, produce neither manual file nor a case-title section; retain nonmanual outstanding coverage in the execution handoff and validation report. For an explicit human-executed plan, retain all required outstanding cases and variants in the requested scope regardless of automation classification; subtract only current materially equivalent evidence.

### Resolved target

- mutation run ID;
- repository and PR/branch/task identity;
- current head/change identity as volatile evidence;
- runtime/environment identity when material.

### Evidence inventory

Summarize:

- implementation plan status;
- Jira/task source status;
- changed-area evidence;
- prior test evidence;
- observed failures/error codes;
- environment evidence;
- fake-data evidence;
- missing/unverified evidence.

### Remaining test cases

Use one row/item per grouped case from `Grouping and minimization` with:

- `id`;
- `covers` — the grouped candidates (requirements, variants, boundaries, error codes, or interactions) the case exercises;
- `priority`: `critical`, `high`, `normal`, or `low` based on user impact/risk, not convenience;
- `layer`: UI, API, DB, integration, unit, manual, performance, or other accurate layer;
- `automation`, exactly one of `existing: <test, file or filter that runs the case>`; `missing: unit`, `missing: integration`, or `missing: e2e` (the boundary that `docs/test-authoring.md` selects) when the task requires a durable automated test that does not exist yet or must change; or `manual`. `scripts/validate_test_handoff.py` requires it. The calling workflow has the layer planner and writer write every `missing` case before `implementation-tester` runs (item 5 of `docs/test-planning-gate.md`);
- `requirement_or_risk`;
- `preconditions`;
- `test_data` and fake-data status;
- `steps` or execution intent concise enough for a tester to run, with a checkable outcome for each grouped variant;
- `expected_result`;
- `environment` dependencies;
- `related_failure` including exact error code/message when observed;
- `interaction` when another feature is involved;
- `source_evidence`;
- `status: remaining`.

### Cross-feature interaction matrix

Include only verified/material interactions:

| Feature A | Feature B | Shared contract/state | Required order/concurrency variants | Test IDs |
|---|---|---|---|---|

### Failure and error-code coverage

For each observed failure/error code, map it to the test IDs covering reproduction, corrected behavior, neighboring inputs, recovery, and regression.

### Environment and data requirements

List setup prerequisites, available fake data, new/adjusted data required, reset/cleanup requirements, and blocked environment variants.

### Excluded candidates

Summarize `already-verified` and `not-applicable` cases with evidence/reason. Keep this concise; the primary output is the remaining test set.

### Blocked required coverage

List blocked test IDs, exact blocker, and what evidence/capability would unblock them.

## `implementation_tester_handoff`

Return this logical object, using prose or structured data appropriate to the caller:

- `run_id` — exact mutation run ID;
- `target` — repository plus PR/branch/task identity;
- `current_change_identity` — current volatile head SHA or compared SHA range used for planning, with full SHAs; as an object, it names them in `head` and `range`, and the tester compares only those two fields, never a base or branch field it may also carry;
- `planner_status` — `ready`, `partial`, or `blocked`;
- `remaining_test_ids` — ordered IDs to execute;
- `cases` — complete remaining-case definitions;
- `environment_prerequisites` — verified setup required before execution;
- `data_prerequisites` — fake/mock/seed/reset requirements;
- `known_failures` — observed error codes/messages and mapped case IDs;
- `interaction_groups` — coupled cases that must be executed together or in sequence;
- `already_verified_summary` — cases omitted with current evidence;
- `blocked_cases` — required but currently unexecutable cases;
- `freshness_requirements` — target/environment/task identities the tester must revalidate before execution.

As structured data, write a known failure as `{"error", "case_ids"}`, an interaction group as `{"case_ids"}`, a blocked case as `{"id", "blocker"}`, and an already-verified case as `{"id", "evidence"}`. With the Agent Context checkout available, run its `scripts/validate_test_handoff.py <handoff.json>` on the handoff saved as JSON before returning it; it applies the tester's handoff checks. Judge the result by its `valid` and `errors` fields, not by the exit status: a well-formed handoff whose `planner_status` is `blocked` also exits 1.

Return this handoff for `implementation-tester`, which receives it through the `implementation-testing` route, and stop. Do not run the cases yourself, even when the tester cannot run in the current runtime.

## Completeness gate

Report `planner_status: ready` only when:

- every independently observable requirement has mapped coverage or an `excluded test type` exclusion;
- every materially changed shared contract has consumer coverage;
- every applicable boundary/error/state/interaction/data/environment pass has been evaluated;
- every observed failure/error code has explicit regression coverage or an `excluded test type` exclusion;
- every remaining case has executable prerequisites or is explicitly marked blocked;
- every remaining case meets the `Senior-engineer case bar`: a concrete oracle, the defect it would catch, and the requirements, risks, or usages it traces;
- no remaining or blocked case is of an excluded test type;
- no two remaining cases could be grouped under `Grouping and minimization`, no manoeuvre is repeated where a grouped case could perform it once, and every derived candidate is covered by a case, an exclusion, or a blocked case;
- already-verified exclusions have current evidence;
- missing evidence is either resolved or explicitly limits the completeness claim.

Use `partial` when planning can proceed but one or more material evidence dimensions remain unavailable. Use `blocked` when target identity, implementation plan, or essential requirements/change evidence are too incomplete to produce a reliable remaining-test set.
