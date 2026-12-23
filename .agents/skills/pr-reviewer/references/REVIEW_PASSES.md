# Review Passes

Apply every pass that matches the requested range, changed paths, verified requirements, and surrounding contracts needed to evaluate the change.

## Complete review batch

1. Inventory all changed files, affected contracts, repository-required tests, task requirements, and material dependencies.
2. Track each file and applicable pass until it is inspected or has one verified residual limitation.
3. Continue after the first blocking issue. Collect every distinct actionable blocking and non-blocking finding in scope.
4. When a finding invalidates an earlier assumption, rerun affected files and passes.
5. Use targeted symbol, patch, base/current, caller, test, and contract reads when files are large or responses are truncated.
6. Identify each finding by changed path and line when available; otherwise name the exact symbol.
7. Do not approve while a material changed file, critical contract, persistence path, or repository-required test remains insufficiently inspected.

## Large-change mode

When the requested range contains at least 1,000 changed lines (`largeChangeMode` in the output of `pr_change_inventory.py inventory`):

- inventory the complete requested range and dependencies before judging individual files;
- run ordered passes for task coverage, per-file correctness, cross-file contracts, lifecycle and failure paths, tests, and final freshness;
- rerun affected passes when new evidence changes an assumption;
- prioritize completeness over brevity while deduplicating findings and avoiding speculative style noise.

## Review criteria

Classify verified findings across these areas:

- **Correctness and task fit:** broken behavior, incorrect assumptions, regressions, race conditions, incomplete requirements, or changes that do not solve the verified task.
- **Security and privacy:** authorization gaps, injection, secrets, unsafe parsing, data exposure, or unsafe file and network operations.
- **Error handling and resilience:** swallowed errors, missing rollback or cleanup, invalid null or empty handling, retry issues, or partial-failure defects.
- **Contracts and persistence:** incompatible callers, schema or API drift, lost durable state, migration gaps, cardinality errors, or lifecycle inconsistencies.
- **Performance when material:** avoidable full scans, unbounded work, repeated expensive operations, or regressions where performance is part of correctness or a verified requirement.
- **Maintainability:** misleading names, dead code, duplication, fragile coupling, or avoidable complexity that materially increases defect risk.
- **Repository compliance:** violations of current repository-defined localization, formatting, indentation, architecture, version, or test rules.

Style-only preferences are non-blocking. Broad whitespace or formatting churn may be blocking when it obscures the functional diff, creates merge risk, or violates explicit repository rules.

## Targeted technical passes

- **Cross-layer contracts:** trace changed props, callbacks, API fields, database parameters, configuration values, and identifiers from producers through adapters to consumers and persistence boundaries.
- **Asynchronous and state behavior:** inspect captured state, overlapping or out-of-order work, cancellation, empty responses, failure and `finally` paths, unmount, retries, and duplicate actions.
- **Lifecycle and persistence:** trace create, edit, delete, undo, redo, save, submit, reload, retry, rollback, cleanup, and idempotence when durable effects exist.
- **Validation and file handling:** inspect every relevant input path and treat client-controlled metadata as untrusted unless the repository contract states otherwise.
- **Database and high-volume data:** inspect keys, NULL behavior, result cardinality, grouping, date boundaries, retries, migrations, and newly broadened scans.
- **User-visible behavior:** compare changed rendering, messages, accessibility, localization, and interaction behavior against verified requirements and repository conventions.
- **Frontend string translation:** when the target repository has frontend localization (detect it from dependencies, configuration, translation resource files, or existing translation calls, never from a path embedded in this skill), check that every page the change adds, modifies or affects (a route, screen, dialog or other view that renders a changed file directly or through its route or import chain; a shared component affects every page that renders it) is fully translated: every user-visible string the page shows (labels, buttons, headings, placeholders, tooltips, messages, validation and error text, empty states, `aria-label`/`title`/`alt` text, dialog and toast text, and strings built from fragments), including strings that predate the change, goes through the repository's translation mechanism instead of a hardcoded literal. List the affected pages checked. Check that each key an affected page uses exists in every supported language and resource file the repository maintains, that renamed or removed keys leave no dangling usage, and that interpolation, plural, and formatting parameters match across languages. Raise each untranslated or missing-key string on an affected page as a blocking repository-compliance finding, whether or not the change introduced it, and state "no frontend localization detected" when none exists. Exempt strings the repository itself leaves untranslated (logs, identifiers, test fixtures, developer-only text).

## Regression analysis

For every review and re-review, check how the requested changes can break existing behavior, not only whether the new path works. Scale the pass to the actual impact; for a change with no runtime effect, inspect the affected workflow or contract and explain why runtime scenarios do not apply.

1. **Establish the behavior to preserve.** Compare the correct review base with the current head and read current requirements, documentation, callers, and tests. Separate intentional changes from existing guarantees that must remain valid. Historical behavior is evidence, not authority over a corrected requirement.
2. **Trace the impact beyond the diff.** Follow changed shared functions, components, APIs, schemas, defaults, configuration, and dependencies to their producers and consumers, including unchanged callers and alternate entry points. Inspect only behavior causally reachable from the requested change; do not turn this pass into an unrelated repository audit.
3. **Select concrete regression scenarios.** For each material affected behavior, identify the precondition, triggering action or sequence, expected observable result, and evidence needed. Select applicable cases from the prompts below; omit categories with no causal relevance and explain a material exclusion.
4. **Verify at the affected boundary.** Inspect tests and execution evidence for both the intended new behavior and the preserved behavior. When feasible, compare base and head with the same inputs and isolated data; otherwise use a precise code/contract trace or record what remains unverified. A test that bypasses the real changed caller, event, adapter, or persistence boundary does not prove that boundary. A build or a green suite alone does not establish coverage of a named scenario. Source inspection does not replace required execution evidence, including the end-to-end gate below.
5. **Use the regression-finder report as input.** When the change's evidence holds a `regression-finder` report, read it before tracing: confirm at the reviewed head each usage it classifies, follow its `unverified` usages and search limits, and check that its regression cases reached test planning or targeted validation. A report of another head, or none for an executable change, is an evidence limit to record, not a finding by itself. Its verdict never replaces this pass or the review verdict.
6. **Recheck after corrections.** A re-review inspects the correction and its interactions with previously covered behavior. In a bounded re-review (`docs/review-workflows.md`, Advisory review plans), read only the commits since the last reviewed head, the consumers of what they change, the earlier findings, and the End-to-end evidence field of earlier reviews' coverage reports; widen to the full range when these reads show the commits reach behavior they do not contain. Reuse earlier evidence only when intervening changes cannot materially affect that behavior, and retain the tested/reviewed identity with the evidence outside the stable review plan.

Use these scenario prompts only when the changed behavior can reach them:

| Interaction | Behaviors to inspect |
|---|---|
| Inputs and compatibility | Existing and new records, omitted/default/null/empty values, boundaries, older payloads or configurations, and supported callers |
| State and user journeys | Alternate entry points, roles or feature flags, create/edit/delete, navigate back, cancel, save/reload, and sequences that reuse existing state |
| Async and repeated actions | Duplicate submission, retries, overlapping or out-of-order responses, cancellation, unmount, and stale cached state |
| Failure and durable effects | Partial failure, rollback, cleanup, authorization denial, persistence, and absence of unintended writes or lost data |
| Presentation and scale | Existing rendering and interactions, localization/accessibility, supported viewports, ordering/filtering, date boundaries, and materially different data volumes |

Report a regression finding only with a concrete triggering condition, the expected and actual behavior, impact, and a current-head reproduction or code/contract trace showing how the requested change causes it. An untested hypothesis is not a confirmed bug. Apply the existing test-review, end-to-end evidence, severity, and residual-inspection gates to missing evidence; this pass neither makes every optional test mandatory nor excuses a material unverified contract.

## Test review

- Determine mandatory tests and approved frameworks from the current repository documentation, configuration, package version, and changed area. Do not apply a path/version matrix embedded in this skill.
- Missing or insufficient tests are blocking only when current repository rules, explicit user requirements, or verified risk make them mandatory; end-to-end run evidence follows "End-to-end test evidence" below.
- Regardless of whether new tests are required, treat an included failing, incorrect, brittle, or requirement-contradicting test as a correctness finding.
- Derive useful cases from changed behavior, including the original reproduction and relevant empty, null, default, failure, concurrent, repeated, and boundary conditions.
- For changes outside mandatory-test rules, suggest additional coverage as non-blocking when it would materially reduce regression risk.

## End-to-end test evidence

- Classify the task's complete change, the cumulative pull-request or branch range, even when the requested range is narrower. It is an application change when it alters what the application displays, such as rendering, layout, styles, text, or assets, or how it behaves, such as user flows, business rules, API responses, data effects, or runtime configuration. A range that mixes such a change with infrastructure work is an application change, and so is a change whose application impact cannot be ruled out.
- It is infrastructure-only when nothing in it reaches the running application: CI workflows, build or packaging configuration, tooling or developer scripts, documentation, or test-only changes. Such a change needs no end-to-end evidence; state the exemption and its basis in the coverage report's End-to-end evidence field.
- The review plan fixes the end-to-end evidence set: record one representative journey for each materially changed application behavior, combining paths that participate in the same behavior. The unit is the behavior, not the number of changed files, components, routes, or implementation paths. Do not add journeys merely because a behavior has several changed paths. The plan's set is the minimum, never a reason to skip evidence: when a changed application behavior has no planned journey (the plan omits the table, is a legacy plan, or there is no plan), apply this gate to one representative journey for that behavior and report the gap in the coverage report. Preserve the named set across bounded re-reviews: retain every journey from the plan and from earlier reviews' coverage reports. When later commits within the existing objective introduce a distinct application behavior, add one representative journey for it and record it in this review's coverage report in the End-to-end evidence field; this review does not edit the plan, and the later bounded re-review takes the plan's journeys plus those recorded additions. If the objective or scope changes, start a fresh review plan. If a legacy plan has no explicit journey set, establish it in a fresh review plan before treating later reviews as bounded.
- For each planned, fallback or added journey, require a passing end-to-end run that exercises its named visual or behavioral result at the reviewed head, or at an earlier head whose later commits hold no application change. Evidence may be reported in the pull-request body or comments, a CI end-to-end job, the test-evidence Jira comment or Artifact, the `implementation-tester` results handed in the review request or recorded for the task under Agent Context `logs/Development/`, or a linked run report, screenshot, or video. A documented manual run in the running application also counts when it names the steps, observed results, and tested head. Unit or integration results, a build status, or a statement without run results, such as "tested manually", is not end-to-end evidence.
- Missing evidence for a planned, fallback or added journey, a failed run, a run on a head whose later commits hold an application change, or a run that does not exercise the named result is a `🟠 Major` finding. Anchor it at the changed path for the uncovered behavior and name the missing journey/result. A failed or pending CI job is not a failed run: it only supplies no evidence, so judge the other sources.
- When the review request states that the end-to-end runs are `deferred until approval` under "E2E tests: publish, review, then run" in Agent Context `docs/test-authoring.md`, their absence is not a finding: review the end-to-end test code statically, and state in the final chat response that the approval is conditional on those runs.
