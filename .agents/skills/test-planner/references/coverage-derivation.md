# Coverage derivation passes

## Contents

- Coverage derivation passes
- 1. Requirement and acceptance pass
- 2. Changed-contract pass
- 3. Input partition and boundary pass
- 4. Negative, validation, and error pass
- 5. State-transition and lifecycle pass
- 6. Cross-feature interaction pass
- 7. Permission, identity, tenant, and visibility pass
- 8. Persistence, caching, and synchronization pass
- 9. Concurrency and repeated-action pass
- 10. Regression-neighborhood pass
- 11. Environment-specific pass
- 12. Fake-data adequacy pass
- 13. Non-functional pass

## Coverage derivation passes

Run every applicable pass. Mark a pass `not-applicable` only with a short reason tied to current evidence.

### 1. Requirement and acceptance pass

Create at least one candidate for every independently observable requirement or acceptance criterion. Split compound requirements when they can fail independently.

Include:

- nominal success behavior;
- required user-visible/API/DB outcome;
- persistence after refresh/reload/requery when relevant;
- explicit formatting, ordering, calculation, conversion, validation, or error behavior.

### 2. Changed-contract pass

For each changed public or shared contract, test:

- changed producer behavior;
- each materially affected consumer class;
- backward/forward compatibility where mixed states can exist;
- serialization/deserialization or schema conversions;
- default/fallback behavior when the new field/state is absent.

Examples of contracts include component props, shared hooks, API request/response fields, DB columns/procedures, event payloads, file formats, route state, and configuration keys.

### 3. Input partition and boundary pass

Partition inputs by behavior rather than enumerating arbitrary values. Include applicable boundaries such as:

- empty, null, missing, zero, one, minimum, maximum, just-below, just-above;
- whitespace, Unicode/special characters, case, duplicates, long values;
- start/end dates, equal dates, timezone/daylight transitions, invalid date ordering;
- file type/size/encoding variants;
- numeric rounding/precision/overflow/negative values;
- collection sizes including none, one, many, and pagination/virtualization boundaries.

### 4. Negative, validation, and error pass

Derive cases for every meaningful rejection or failure path:

- invalid input and malformed payloads;
- missing required data or permissions;
- unavailable dependency/service/database/file;
- timeout/retry/cancellation;
- duplicate/conflicting operation;
- partial failure and rollback/cleanup;
- stale data/version/concurrency conflict.

For each observed error code/message, add explicit cases for:

1. the exact reproduction that produced it;
2. the expected corrected behavior;
3. nearest neighboring inputs/states likely to share the same root cause;
4. recovery/retry behavior after the error;
5. a regression assertion that the error does not reappear in the fixed path;
6. any legitimate path where the same code/message is still expected.

### 5. State-transition and lifecycle pass

When behavior depends on state, test meaningful transitions rather than only steady states:

- create -> edit -> save -> reload;
- enable -> disable -> re-enable;
- add -> remove -> add again;
- open -> close/cancel -> reopen;
- undo/redo or back/forward when applicable;
- draft -> submitted -> approved/rejected;
- offline/error -> recovered;
- first load -> cached load -> refresh;
- migration from legacy state to new state.

Include repeated operations when idempotency or duplicate effects matter.

### 6. Cross-feature interaction pass

Build an interaction inventory from shared state, contracts, UI space, APIs, DB rows, events, permissions, or workflows touched by more than one feature.

For each interaction:

1. identify features A and B and the shared resource/state;
2. identify order-sensitive sequences (`A -> B`, `B -> A`) when behavior can differ;
3. include simultaneous/concurrent interaction when shared mutable state can race;
4. include persistence/refresh between the two actions when relevant;
5. include cancellation/error in one feature followed by use of the other;
6. include permission/role differences when one feature changes access to the other.

Do not blindly generate every pair of unrelated features. Include interactions with a verified shared contract or plausible regression path in the changed area.

### 7. Permission, identity, tenant, and visibility pass

When access control or scoped data exists, cover applicable variants:

- permitted vs forbidden role;
- owner vs non-owner;
- tenant/organization/entity boundaries;
- anonymous/expired session;
- feature-flag enabled/disabled;
- hidden/readonly/disabled UI state;
- backend rejection even when UI prevents the action.

### 8. Persistence, caching, and synchronization pass

When data persists or is cached/synchronized, cover:

- save then reload/requery;
- cache hit vs cache miss;
- stale cache invalidation;
- multiple clients/tabs/sessions;
- optimistic update success and rollback;
- server/client ordering;
- offline or delayed response where applicable;
- database transaction/commit visibility;
- timezone/clock effects on persisted timestamps.

### 9. Concurrency and repeated-action pass

Use when duplicate actions or parallel actors can affect correctness:

- double click/double submit;
- rapid repeated edit/save;
- two users/tabs editing the same entity;
- same API request retried;
- background refresh during foreground mutation;
- duplicate event/webhook/message delivery.

### 10. Regression-neighborhood pass

Identify neighboring behavior most likely to regress because it shares:

- the same component/helper/store;
- the same API/procedure/query;
- the same data model or conversion path;
- the same route/navigation state;
- the same formatter/validator;
- the same upload/download/serialization flow.

Prefer high-signal neighboring cases over broad smoke testing unrelated to the change.

### 11. Environment-specific pass

Only when current evidence shows environment sensitivity, cover variants such as:

- local vs CI/prod-like build mode, never the production environment itself, nor the test server outside an existing test of a dedicated end-to-end repository;
- browser or OS behavior relevant to files/clipboard/keyboard/media;
- database version/settings/collation/timezone;
- Node/runtime/dependency version differences;
- network latency/disconnect or external service availability;
- filesystem path/permissions or Windows/Linux differences.

If only one environment is available, identify which environment-dependent cases remain blocked rather than assuming equivalence.

### 12. Fake-data adequacy pass

For every candidate, map required data dimensions:

- entity lifecycle/state;
- permission/role;
- relationship/cardinality;
- date/time range;
- boundary values;
- malformed/legacy/missing fields;
- volume/scale if behavior changes with size;
- concurrent actors;
- error-inducing dependency state.

Classify each requirement as:

- `available` — verified data already exists and can be reset/reused;
- `create` — new fake/mock/seed data must be added for the test;
- `adjust` — existing fake data must be changed to represent the needed state;
- `external` — cannot be represented locally without a real dependency;
- `blocked` — no safe way to produce the required state in the current environment, after the seeding of "Missing test data: seed, then test" in `docs/test-authoring.md` proved impossible; name what was tried.

Fake data is test infrastructure, not proof. A case remains unverified until executed with assertions against the expected behavior.

### 13. Non-functional pass

Include only when the task or change surface makes it material:

- performance/large-volume behavior;
- accessibility/keyboard/focus semantics;
- security/privacy boundaries;
- localization/timezone/number formatting;
- resilience/retry/recovery;
- compatibility with supported clients/versions.

Do not add generic non-functional cases with no relationship to the change.
