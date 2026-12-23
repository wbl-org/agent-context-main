# Dedicated E2E execution and evidence publication

## 15. Dedicated end-to-end repository execution

Apply this section when the target repository's context (`.agents/repository/<repo>/context.md`) names a dedicated end-to-end repository for the tested target. It changes how the selected cases are executed, never the planner's case surface.

### Case selection

Select every remaining case, and every variant of a grouped case, whose expected result is observable in the application web UI. A case proven through SQL, the backend alone, or the mobile application (its directory is named in that context) keeps the executors of section 3. A grouped case with variants of both kinds keeps one ledger entry, each variant proven by its own executor.

### The end-to-end test

1. Read the README of the dedicated end-to-end repository in a verified local checkout of that repository.
2. For each selected case, reuse an existing test of that repository that asserts the case's expected result under its preconditions. Otherwise invoke `e2e-test-writer` with the current case IDs, preconditions, expected results and every grouped variant. Use `e2e-test-planner` only if that specification is incomplete or needs an explicit amendment; preserve the independent tester handoff. One test may cover several selected cases when it asserts each expected result. Reuse verified workspace/plan evidence and the repository's conventions under `docs/test-authoring.md` in the verified Agent Context root; obtain the existing workspace or mutation-plan owner only if required evidence is absent. The repository's automatic test-planning exception applies to that write.
3. The test changes no source of the tested target, so the planner handoff stays current: the rules of sections 5 and 10 that require a fresh handoff after a durable mutation do not apply to it.
4. Publish the test through `yeet`, on a task branch with a draft pull request, when the user asks for it, when the active runtime profile records a standing publication authorization for the dedicated end-to-end repository, or because a new or changed test must follow "E2E tests: publish, review, then run" in `docs/test-authoring.md`, whose order a task's request for it authorizes. Otherwise leave it uncommitted in that checkout, because publication of repositories other than `wbl-org/agent-context` stays delegated. Name its checkout path, branch, files, and pull request when one exists in the result.

### The two runs

Run only the tests that cover the selected cases, with the target-selection commands the README documents, against both targets. A test that this task created or changed waits for the approval step of "E2E tests: publish, review, then run" in `docs/test-authoring.md`: until the controller or the user reports that approval, return its cases `blocked` with that cause instead of running it:

- **the deployed test server**, the repository's default deployed target. This run is the one exception to the condition of the shared-test-server limit that the end-to-end test already exists: a test written under this section may run against the deployed test server once it is in the dedicated end-to-end repository.
- **local**, the local application serving the tested change identity. A local development server is not a test server. Starting it may build the current head; that build is an execution prerequisite, never a test result.

Follow the README's test-account and concurrency constraints for both runs. For each run, record the target, the build it serves, and the test results. Establish the build the deployed test server serves from verified evidence; when no evidence establishes it, treat the deployed test server as not serving the tested change.

### Attribution and outcome

- A run proves a case only when its target serves the tested change identity. When the deployed test server serves another build, its result is environment evidence recorded in `environment_results`, neither a pass nor a `product-defect` for the tested change.
- A selected case passes when at least one run serves the tested change and every run that serves it passes. When neither target serves the tested change, the case is `blocked` with that cause.
- A failure in a run that serves the tested change follows section 9. A failure caused by the test itself, such as a wrong selector, wait, or test account, is `test-infrastructure`: return the test to `e2e-test-writer` against the preserved case contract, then repeat both runs. This repair does not require a fresh planner handoff either.
- In the ledger entry, `execution` names the test and both runs, `environment_identity` names each target and the build it serves, and `variant_results` keeps one result per covered variant.

## 16. Evidence publication

Hand the test-evidence Jira comment to `test-evidence-publisher` after the final verdict of section 11 and the final freshness check of section 12, whatever the verdict's status, when the user asked for it, or under `trusted` when the task changed end-to-end tests and Jira is reachable (`test-evidence-publisher`'s "Automatic invocation"). Cases left `blocked` for want of the approval of "E2E tests: publish, review, then run" in `docs/test-authoring.md` defer that hand-off until the approved run. That request or rule already authorizes the comment: never ask the user before the hand-off or the post. Pass the final `implementation_test_result`, the tested change identity, the Jira issue, the end-to-end tests to run, and, for the application, the e2e checkout and the local run of section 15. That skill posts the Jira evidence comment with its screenshots and videos (or publishes nothing for unchanged results, or replaces its own latest evidence comment), reporting only the end-to-end results of that single local run: no `before` or deployed-server run, no verdict line, and no other planner case. Report the link it returns, or the comment text it returns when the runtime profile does not allow posting.

Inside a `task-delivery-controller` delivery, never hand off, even when the request asked for the comment: return the result, and the controller's `evidence` stage invokes `test-evidence-publisher` once at the final head, so the issue never gets a comment for an intermediate head.
