# Excluded test types, candidate classification, grouping, ordering and case quality

## Excluded test types

Never plan these types of tests, whatever the task, change, or evidence:

- **Monitoring tests**: checks of observability rather than behavior, such as alerts, dashboards, metrics, traces, health checks, uptime probes, log collection, or the content of logs written for operations.
- **Production tests**: any case run in or against the production environment or its live data, including post-deployment smoke checks, canary checks, and checks on the live site.
- **Developer-console checks**: any step or expected result that opens the browser's developer tools (Console, Network, or another panel) to read a request, a response, a status code, a payload, or a console message.
- **Test-server checks**: any case run in or against a shared deployed test or QA server, unless the case runs an end-to-end test that already exists in the dedicated end-to-end repository; such a case names that test as its execution layer. A local development server is not a test server.
- **Validated build steps**: any case, variant, or setup step, manual plan steps included, that builds, compiles, type-checks, lints, bundles, or packages the change when that step already passed against the current head, locally or in CI. Such a step is `already-verified`; the remaining cases start from the built application.
- **CI-only checks**: any case whose only execution layer or evidence is a GitHub Actions or other CI check result. CI never blocks, under the CI rule of Agent Context `.agents/preferences.md`, so a check is never required evidence; its state is reported as non-blocking information only.

When the same behavior can be checked another way, such as through the user interface, persisted data, an API client, or an automated test outside production and the test server, keep the candidate and check it that way. An observed error that appears in the developer console keeps its regression coverage through its visible effect on the interface, the data, or an API response read outside the developer tools. Otherwise, except for a validated build step, classify the candidate `not-applicable` with the reason `excluded test type` and the type, and list it among the excluded candidates. An observed error excluded this way appears only there, never in the failure and error-code coverage or in `known_failures`.

## Candidate classification

After deriving candidates, classify each independently.

### `remaining`

Use when the case is applicable and current evidence does not prove that exact scenario already passed on the current relevant head/environment/data state.

### `already-verified`

Use only when evidence proves:

- same behavior/contract;
- materially equivalent preconditions and data;
- current relevant implementation head;
- environment equivalence when environment affects behavior;
- assertions strong enough to establish the expected result.

Record the evidence briefly so the downstream tester knows why the case is omitted.

A build, compile, type-check, lint, bundle, or package step that already passed against the current head, locally or in CI, is always `already-verified` and never reappears in the plan, as `Excluded test types` defines.

### `blocked`

Use when a required case cannot currently be executed because of missing environment, data, credentials/permission, dependency, reproducibility, or another concrete prerequisite. A blocked case remains part of required coverage. Data, records or configuration that seeding can supply never block a case: it stays `remaining` with that seeding ("Missing test data: seed, then test" in `docs/test-authoring.md`).

### `not-applicable`

Use only when current requirements/change evidence proves the coverage dimension does not apply, or when the candidate is of an excluded test type and cannot be checked another way. State the reason.

## Grouping and minimization

Keep the number of remaining cases to the minimum. The goal is to avoid repeating the same manoeuvres while still covering every possible case. The coverage passes produce candidates, not cases: derive them exhaustively, then group the candidates of the same nature into as few cases as possible. Grouping removes duplicated manoeuvres, never coverage.

A manoeuvre is any setup or action a tester performs to reach the point under test: data preparation, sign-in, role switch, navigation, opening a form or record, filling fields, or calling a prerequisite endpoint. When several candidates would repeat the same manoeuvres, perform them once in one case and check each candidate from there. Within a case, never repeat a manoeuvre an earlier step already performed; chain the variants so that one variant's end state is the next one's starting point, adding only the steps that differ.

Candidates share a nature when they exercise the same feature or flow through the same execution layer with compatible setup and data, so that one session can run them one after another. Typical groups:

- the input partitions and boundary values of one field or parameter;
- the validation and error messages of one form, endpoint, or procedure;
- the role, permission, or visibility variants of one action;
- the steps of one state transition or lifecycle, including the reload that checks persistence;
- an observed failure's reproduction, corrected behavior, neighboring inputs, and regression check;
- the order variants of one feature interaction when they can run in sequence.

In a grouped case, give each grouped variant its own step or steps ending with a checkable outcome, so that a failure still points to the variant that failed. When a variant fails, the tester continues with the later variants whenever the state still allows it and reports any variant left unreached, so an early failure does not hide the rest of the coverage. A grouped case states its overall expected result, lists the candidates it covers, and takes the highest priority among them.

Keep candidates in separate cases only when:

- they need a different execution layer, environment, or runtime;
- their setup or data cannot be prepared for one session;
- one variant destroys or alters the state another variant needs and no step can restore it;
- one variant is blocked while another is executable: the blocked variant becomes its own case so the executable ones still run;
- an ordering, concurrency, or timing variant cannot run in the same execution as the others;
- the grouped case would no longer let a tester tell which variant failed.

Assign stable local IDs such as `TP-001`, `TP-002`, etc. to the grouped cases, the blocked cases, and the already-verified exclusions. IDs exist only for the current planner handoff unless later repository governance defines persisted test-plan identities.

## Senior-engineer case bar

Hold every remaining case to the standard an experienced test engineer would accept. The bar strengthens each case; it never adds cases that `Grouping and minimization` would merge, and the variants it calls for are grouped variants of one case.

1. **Concrete oracle.** The expected result states exact values, messages, ordering, counts, persisted data, or visible state, taken from the requirement or an independent source, never derived from what the implementation currently does. Reject `works`, `no error`, `saved`, `displays correctly`, and `as expected`.
2. **Complete assertion.** A case that changes data asserts the effect and its persistence after reload or requery, and checks the data or state that the action shares with another record, feature, or user for unintended change.
3. **Requirement depth.** Each independently observable requirement is checked by a nominal variant and, wherever the requirement admits them, a boundary variant and a rejection or failure variant, grouped in one case when they share a nature. A dimension that does not apply is a `not-applicable` candidate with its reason, listed among the excluded candidates.
4. **Can fail.** The case's evidence/risk field names the realistic defect it would catch (wrong boundary, missed consumer, lost update, stale cache, permission leak, partial write). When none can be named, strengthen the expected result until one can.
5. **Realistic data.** Required data covers the shapes that break code where they apply: empty, single, many, duplicates, legacy or migrated records, special characters, and differing roles or tenants. A shape the environment cannot produce is a data gap: that variant is `blocked` with the gap, never silently replaced by a trivial record.
6. **Traceability.** Each case lists the requirements, risks, `regression-finder` usages, and observed failures it covers. A requirement, risk, or usage with no case is a coverage gap reported in the plan, never omitted.
7. **Repeatability.** A case states its setup and cleanup and gives the same result on a second run. It relies on another case's end state only when `Grouping and minimization` chains them on purpose.
8. **Honest completeness.** The plan names each dimension left unverified for lack of evidence, data, or environment, as the `Completeness gate` requires.

## Ordering

Sequence remaining cases in this order unless dependencies require otherwise:

1. environment/data preflight cases that gate everything else;
2. exact defect reproduction and core acceptance happy path;
3. high-risk error/boundary/state-transition cases;
4. cross-feature and concurrency cases;
5. regression-neighborhood cases;
6. lower-risk variants and material non-functional cases.

Within a sequence, prefer diagnostic progression: a simpler failing case should run before a broader interaction that depends on it.
