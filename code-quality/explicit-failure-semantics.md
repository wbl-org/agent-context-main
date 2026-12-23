# Explicit failure semantics

- Category: reliability
- Last observed: 2026-11-12
- Observation count: 32
- Distinct review targets: 31
- Scope: cleanup, telemetry, remote calls, persistence, retries, and other operations where partial failure changes user-visible or durable behavior

## Principle
Make failure behavior explicit and consistent with the contract: required failures must propagate or surface, best-effort side effects must not break the primary operation, and failed cleanup or retry work must not be silently lost.

## Review signals
- Errors are swallowed and converted into apparently valid empty or zero data.
- A best-effort side effect can reject or roll back an otherwise successful primary action.
- Failed cleanup, deletion, retry, or reconciliation state exists only in memory and disappears across lifecycle boundaries.
- Partial remote failures are indistinguishable from successful no-data responses.
- A multi-statement data change has no transaction-abort setting or error handling, so a failure after the first statement leaves partial durable state.
- An empty `catch` or catch-all hides every failure, not only the expected one.
- An endpoint reports success (HTTP 200 or a success status object) when the work failed, or a client treats an error status as data.

## Preferred direction
Define which operations are required, optional, retryable, or compensating. Preserve enough state or error information to honor that contract and keep user-visible success separate from auxiliary failures when appropriate.

## Validation
Exercise success, required failure, partial failure, retry/cleanup, and lifecycle-boundary cases that are relevant to the changed behavior. Verify observability or propagated errors match the intended contract.

## Limits
Do not assume every auxiliary error must propagate or every error may be ignored. Determine the expected semantics from current repository, task, and product requirements.
