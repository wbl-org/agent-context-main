# Required evidence

## Required evidence

Collect the smallest complete set of evidence needed for the current target.

### Implementation intent

- exact run-scoped implementation plan;
- stable acceptance criteria and planned validation;
- implementation specialist output describing files/symbols/behavior actually changed;
- current target head or equivalent volatile change identity.

If the implementation plan no longer matches the implemented change set materially, stop and route plan revalidation before claiming test completeness.

### Task and product requirements

Use the current Jira issue or other authoritative task source when applicable:

- description and acceptance criteria;
- reproduction steps and expected behavior;
- comments or linked requirements that materially affect behavior;
- attachments only when they contain requirement or reproduction evidence needed for testing.

Keep task requirements distinct from implementation assumptions.

### Current code/change surface

Inspect enough current repository evidence to identify:

- files, symbols, routes, APIs, stored procedures, schemas, components, workflows, and configuration changed;
- callers and downstream consumers materially affected by changed contracts;
- shared state, caching, persistence, serialization, events, permissions, feature flags, and background behavior touched by the change;
- existing tests close to the changed behavior and their actual covered inputs/assertions.

Do not inspect unrelated repository areas merely to inflate coverage.

### Prior test and failure evidence

Collect only verified evidence from the current implementation head/environment:

- manual or automated tests already run;
- exact observed failures and error codes/messages when available;
- failed reproduction steps, unexpected UI/API/DB states, screenshots or logs summarized without persisting sensitive raw data;
- CI/check results relevant to the current head;
- tests that passed but cover only part of a broader scenario.

A prior passing test removes a candidate only when its setup, data, environment, and assertions materially cover that candidate.

### Runtime/environment evidence

When the implementation was tested or will be tested locally, capture the actual verified runtime context, such as:

- runtime profile (`chatgpt-local`, `codex-local`, `claude-local`, `copilot-local`, or `claude-app`);
- operating system/browser/device when behavior depends on it;
- service processes, ports, environment variables, feature flags, build mode, locale/timezone, or authentication mode that affect behavior;
- database instance/version/schema/data state and reset/seed procedure when database behavior matters;
- external services, mocks, containers, filesystem permissions, network constraints, or other dependencies actually present.

For local-agent work (ChatGPT local, Codex, Claude, or GitHub Copilot), use the environment reported by the current run/checkpoint. Do not assume that repository defaults equal the running environment.

### Fake/mock/seed data evidence

Inventory data intentionally created for validation:

- fake entities/factories/users/orders/files/events/etc.;
- seeds, fixtures, mocks, stubs, sample files, or SQL setup scripts;
- field/value combinations represented;
- relationships, permissions, lifecycle states, and time ranges represented;
- reset/cleanup behavior.

Record gaps when the current fake data cannot exercise a required case, and plan the seeding that closes each one ("Missing test data: seed, then test" of `docs/test-authoring.md` in the verified Agent Context root).
