# Handoff, freshness, executor assignment and preflight

## Contents

- [1. Handoff validation](#1-handoff-validation)
- [2. Freshness gate](#2-freshness-gate)
- [3. Executor assignment](#3-executor-assignment)
- [4. Capability preflight](#4-capability-preflight)
- [Executor split: control-plane details](#executor-split-control-plane-details)

## 1. Handoff validation

Require the logical fields defined by `test-planner`:

- `run_id`;
- `target`;
- `current_change_identity`;
- `planner_status` (`ready`, `partial`, or `blocked`);
- `remaining_test_ids`;
- `cases`;
- `environment_prerequisites`;
- `data_prerequisites`;
- `known_failures`;
- `interaction_groups`;
- `already_verified_summary`;
- `blocked_cases`;
- `freshness_requirements`.

Before execution:

1. confirm each `remaining_test_id` maps to exactly one case definition;
2. reject duplicate case IDs;
3. preserve planner ordering unless a verified dependency requires a more constrained order;
4. confirm interaction groups refer only to known case IDs;
5. confirm each case includes an expected result, preconditions, execution layer, environment dependencies, and required data status, and keep its `covers` list of grouped variants when the planner grouped several candidates into it;
6. retain planner-blocked cases in coverage accounting even when they are not in `remaining_test_ids`;
7. retain already-verified evidence separately and revalidate only the freshness identities the planner marked as required.

With the Agent Context checkout available and the handoff in JSON, run its `scripts/validate_test_handoff.py <handoff.json> --current-identity <full current head SHA or compared range of full SHAs>`. It applies checks 1, 2, 4, and 5, counts the blocked and already-verified cases, and reports a handoff planned for another change identity as stale (section 2). It refuses an abbreviated SHA and a branch or ref name as the current identity, because a name can point at another commit.

Do not repair an incomplete handoff by inventing missing coverage. Return `blocked` when essential target/case identity is missing. Return `partial` only when the supplied handoff is intentionally partial but still supports meaningful independent execution.

## 2. Freshness gate

Revalidate all identities named by `freshness_requirements` before the first execution group. Typical requirements include:

- repository/branch/PR head;
- exact change set or compared range;
- current task/Jira acceptance criteria when mutable;
- implementation-plan identity;
- runtime/dependency/service state;
- fake/mock/seed/reset data state;
- database/configuration identity when behavior depends on it.

### Material source movement

If the implementation, durable test source, workflow, configuration, database migration source, or another behavior-affecting input changed after planning:

- stop new case execution;
- preserve any evidence already collected as historical evidence only;
- return `tester_status: blocked` with `next_required_owner: test-planner`;
- require a new planner handoff for the new change identity.

Do not decide that a source change is harmless merely because the same test still passes. Coverage belongs to the planner for the current change set.

### Non-material evidence movement

A CI rerun, log timestamp, or transient environment restart does not necessarily invalidate coverage if the underlying tested implementation and required preconditions remain materially equivalent. Record the refreshed evidence identity rather than forcing a re-plan solely for timestamp movement.

## 3. Executor assignment

Assign the narrowest executor that can directly observe the required behavior.

### Local-agent profiles (`chatgpt-local`, `codex-local`, `claude-local`, `copilot-local`, `claude-app`)

Use for cases requiring local execution, including:

- repository-native test commands;
- build/lint/typecheck commands;
- local API/service runtime;
- SQL/database assertions;
- local filesystem/process/environment behavior;
- browser automation available only inside the local repo/runtime;
- test-data setup/reset/cleanup requiring local code or database access.

A local-agent executor must report the exact executed command/action, relevant runtime/environment identity, observed result, and cleanup state. Do not accept a prose claim of success without execution evidence.

For a target whose context names a dedicated end-to-end repository, a case observable in the application web UI runs through an end-to-end test of that repository, as section 15 defines.

### `external-manual`

Use only for a genuinely unavailable capability such as specific hardware, credentials, remote customer environment, physical device, or UI interaction that neither the active runtime's tools nor a verified local agent can perform. Record the case as blocked until actual evidence arrives.

## 4. Capability preflight

For every execution group verify:

- executor exists and is authorized;
- target workspace matches the planner target;
- required services/dependencies are available;
- database or test environment matches the case's assumptions;
- permissions/roles are adequate for the case but do not exceed requested scope;
- required fake/mock/seed data exists or can be created safely;
- reset/cleanup procedure is known before mutating temporary state;
- destructive, externally visible, or irreversible actions are not performed without the authorization required by the governing workflow.

When preflight fails, mark only dependent cases blocked and continue independent safe cases when useful. Missing data, records or configuration that seeding can supply are not a preflight failure: create them under section 5 or route the durable seeding as "Missing test data: seed, then test" of `docs/test-authoring.md` in the verified Agent Context root requires.

## Executor split: control-plane details

### Metadata and remote evidence

Use the local agent's authorized integrations for the items below; repository and documentation content comes from the verified local checkout.

- target, task, PR, branch, and change-identity freshness checks;
- Jira/GitHub/CI evidence available through authorized connectors;
- remote status/check/log evidence and externally observable validation supported by available tools.

Use browser/manual execution only when the active environment actually exposes the required interaction capability and the observed result can be recorded.

### Local-agent execution

Use a verified local agent (Codex, Claude, or GitHub Copilot) or another verified local runtime for:

- repository-native unit, integration, component, SQL, API, build, lint, type, or command-line tests;
- local application/service startup and runtime checks;
- local database/schema/procedure validation;
- filesystem, process, dependency, OS, browser-driver, or environment-specific checks;
- temporary fake/mock/seed/test-data setup and deterministic reset/cleanup;
- reproductions that require the local source workspace or local runtime state.

Local-agent execution delegated as an executor supplies evidence; it does not own planner coverage decisions or the final cross-case verdict.

### Dedicated end-to-end repository execution

When the target repository's context (`.agents/repository/<repo>/context.md`) names a dedicated end-to-end repository for the tested target, execute every case whose expected result is observable in the application web UI through an end-to-end test of that repository: reuse an existing test that asserts it, otherwise have `e2e-test-writer` write one there against the supplied cases and expected results, using `e2e-test-planner` only if that contract needs completion or amendment, then run it against the deployed test server and against the local application, as the guide's section 15 defines. Other cases keep their usual executors.

### External/manual execution

Use only when a required case genuinely depends on hardware, credentials, device/browser access, environment, or human interaction unavailable to the active runtime and every verified local agent. Keep the case blocked until evidence is actually supplied. Missing test data, records or configuration are never such a dependency: "Missing test data: seed, then test" of `docs/test-authoring.md` in the verified Agent Context root applies.
