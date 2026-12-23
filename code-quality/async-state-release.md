# Async state release and stale responses

- Category: reliability
- Last observed: 2026-11-12
- Observation count: 9
- Distinct review targets: 9
- Scope: user interfaces, hooks, components and clients that start asynchronous work and keep loading, busy, lock, disabled or saved state around it

## Principle
State raised for an asynchronous operation must be released on every way the operation ends (success, failure, early return, cancellation, unmount), and a response that no longer belongs to the current request or owner must not overwrite newer state.

## Review signals
- A loading or busy flag set to true before a branch that can return early, throw or skip the call, with no reset in a `finally` or equivalent.
- A second request can start while the first is in flight, or a late response from an earlier request lands after a newer one.
- A reset, saved or clean marker is applied before the call succeeds, or an interrupted operation leaves a persisted marker that blocks the retry.
- A component that owns an in-flight request is cleaned up or reset by another owner, and the request later overwrites that reset.
- Cleanup on unmount or page hide drops work that belongs to a save still in progress.

## Preferred direction
Release state in one place that every path reaches, mark the state as pending only around the awaited call, tag each request with an identity or cancellation signal and ignore results from superseded ones, and persist completion markers only after success.

## Validation
Tests for the failure, early-return and unmount paths, for two overlapping requests that resolve out of order, and for an interrupted operation followed by a retry.

## Limits
Reentrant updates of derived values are covered by [Reentrant and idempotent state updates](reentrant-idempotent-state-updates.md). A flag that cannot be reached by an early path, or work that cannot overlap by construction, needs no guard once that is shown.
