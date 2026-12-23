# Test design and implementation

## Define the behavior delta

Before writing assertions, establish:

- the verified contract;
- the exact changed, missing, or failing behavior;
- the regression risk;
- the observable outcome that proves correctness;
- the smallest reliable test layer.

Prefer externally observable behavior over private implementation details. A test must fail when the behavior is broken and still pass after a refactoring that keeps it; rewrite one that fails either condition. Take expected values from the contract, never from the code under test, and give every absence assertion a positive counterpart that proves the event can be detected.

## Select focused cases

Choose only cases justified by the scope. Consider, when applicable:

- normal behavior;
- empty, null, zero, missing, default, minimum, and maximum states;
- invalid input and expected errors;
- partial failure and recovery;
- duplicate, repeated, concurrent, delayed, or out-of-order operations;
- permissions and feature-state boundaries;
- serialization, locale, timezone, precision, encoding, and ordering;
- the original reproduction and one nearby non-regression case.

Do not generate a generic edge-case matrix without contract evidence.

## Follow repository-native patterns

- Use the existing runner, assertion library, folders, naming, setup, fixtures, factories, helpers, mocks, snapshots, and commands.
- Extend a nearby test file when it remains coherent; create a new file only when repository organization or isolation supports it.
- Reuse shared helpers when they improve clarity; do not add abstractions for one trivial case.
- Use descriptive test names and the repository's preferred arrange-act-assert structure.
- Keep each test focused without fragmenting one behavior into artificial micro-tests.

## Determinism and isolation

- Control time, randomness, network, filesystem, browser, database, process, and global state through established repository mechanisms.
- Reset mocks, fake timers, transactions, fixtures, temporary files, and shared state reliably.
- Avoid real sleeps, arbitrary waits, retry loops, order dependence, and shared mutable state.
- For asynchronous behavior, wait for observable conditions or use framework-native synchronization.
- Keep manual profiling and diagnostic traces outside committed tests unless repository rules explicitly require them.

## Mocks, fixtures, and snapshots

- Mock only unstable, external, slow, privileged, or intentionally isolated boundaries.
- Prefer realistic collaborators or existing fakes over deep implementation mocks.
- Assert interactions only when the interaction is part of the contract.
- Use snapshots or golden files only when the repository accepts them and the output is stable, reviewable, and semantically useful.
- Keep scenario-relevant fixture values obvious and minimal.
- Write a credential-shaped fixture value, such as the password of a URL, as a recognized placeholder like `%PASSWORD%`, or build it at run time. A literal one is refused by the sensitive-content scan, which reads every commit, so a later commit that replaces it does not clear it.

## Repair tests

1. Reproduce the failure with the narrowest repository command when feasible.
2. Verify the expected behavior from repository documentation and task evidence.
3. Classify the cause: test defect, stale fixture, environmental dependency, race, leak, order dependence, framework change, invalid expectation, or production defect.
4. Repair test-owned causes without weakening the verified contract.
5. Route production defects or missing production seams to `bug-fixer` or `task-resolver` with the reproduction, affected paths, and required test evidence.

Never skip the test, swallow the failure, add arbitrary waits, or increase a timeout without evidence that timing is the actual contract.

## Production boundary

Do not modify production source from a writer. When reliable testing requires a production seam or the test reveals a product defect:

- preserve the failing or proposed regression case when it can be added safely;
- document the exact production limitation;
- route the production change to `bug-fixer` or `task-resolver`;
- resume test completion only after the delegated change is available in the verified workspace.

## Review criteria

For test reviews, evaluate:

- alignment with the verified contract and requested behavior;
- missing high-risk cases;
- assertions that cannot fail for the intended regression;
- brittleness from private details, incidental markup, unstable ordering, or broad snapshots;
- over-mocking, unrealistic fixtures, state leakage, timing races, and order dependence;
- redundant or low-value cases;
- framework, naming, placement, and helper consistency;
- whether documented repository commands actually execute the tests.

Order findings by impact and distinguish correctness defects from optional maintainability improvements.
