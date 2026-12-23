# Context and scope

## Resolve the exact target

Use the inherited verified context under [test specialty ownership](test-authoring.md). Specialty planning is distinct from the existing implementation plan required for mutations.

Confirm the repository and the user's most specific target: branch, tag, commit, pull request, path, test file, failure, or working-tree change. Do not replace an explicit target with a newer-looking one.

For edit modes:

1. Use the exact verified workspace supplied by the parent workflow, or the configured checkout once its identity, branch and HEAD are verified.
2. Use the current implementation plan supplied by the parent workflow, or invoke `implementation-planner` when no plan covers the requested test work.
3. Keep workspace selection and plan persistence inside those specialized skills; do not reproduce their protocols here.

Review mode does not require creating or refreshing an implementation plan.

## Read repository evidence

Before designing tests, inspect the applicable:

- root and path-scoped agent instructions;
- README, architecture, API, schema, acceptance, and module documentation;
- package manifests, lockfiles, workspace files, test scripts, runner configuration, setup files, and coverage configuration;
- production code contracts, callers, types, schemas, side effects, and error behavior relevant to the scope;
- nearby tests, fixtures, factories, helpers, mocks, test data, snapshots, golden files, and custom assertions.

Deeper path-scoped instructions override broader repository conventions. When documentation is missing, stale, or contradictory, use current code, tests, task evidence, and history to identify the strongest supported contract, then report any remaining uncertainty.

## Resolve change scope

### Named path

Start from the named path. Inspect callers and collaborators only as far as necessary to verify the requested behavior.

### Latest modification of a path

Resolve the most recent commit that touched the path and cover only behavior changed by that commit unless broader scope is requested. With the Agent Context checkout available, its `scripts/pr_change_inventory.py scope --path <path> --repository <workspace>` returns that commit and its changed files.

### Last commit

Use the current target ref's most recent commit literally. Do not substitute a commit by a preferred author. `pr_change_inventory.py scope --last-commit --ref <ref>` returns it with its changed files.

### Pull request

Use the current base, head, relevant diff, and commit range. Account for prior test feedback without repeating resolved items. `pr_change_inventory.py inventory --repo <owner/repo> --pr <number>` lists the changed files with their status and line counts.

### Working tree

Include staged or unstaged changes only when the request or parent workflow explicitly places them in scope.

### Unspecified scope

Choose the narrowest behavior directly implied by the request and state the assumption.

## Inspect test infrastructure

Determine:

- package manager and supported runtimes;
- existing unit, integration, component, browser, SQL, contract, or end-to-end frameworks;
- naming and placement rules;
- setup, teardown, fixture, transaction, browser, service, and database prerequisites;
- repository commands for one test, the affected area, and broader validation;
- policies for snapshots, golden files, generated fixtures, recordings, and test data.

Do not infer a command or framework convention when the repository provides its own wrapper or configuration.

### Database-backed test isolation

Before deploying or running database-backed tests in a multi-checkout or multi-service environment:

- resolve the exact database target from the current workspace's documented configuration, local port mapping, and live service metadata;
- confirm the selected host, port, database, and service belong to the verified workspace instead of trusting a stale shared configuration file;
- follow the repository's documented deployment-before-test order when the test runner executes tests without refreshing changed database objects;
- prefer the narrowest supported database test class or procedure, and inspect the persisted test results when the runner's process exit code does not represent individual test failures;
- keep credentials out of commands, logs, reports, fixtures, and durable skill content.

## External facts

Use current official documentation or primary sources when an external behavior is uncertain or version-sensitive. Keep public queries generic and exclude proprietary code, private URLs, issue text, branch names, logs, screenshots, customer data, credentials, and other non-public information.
