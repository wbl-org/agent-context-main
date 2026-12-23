# Node exits natively while reporting an HTTP failure on Windows

- Last verified: 2026-10-21
- Context: Node command-line tools on Windows that use fetch and terminate immediately after an HTTP request fails
- Occurrences: 1
- Last occurred: 2026-10-21

## Problem
A subprocess reports native exit status 3221226505 instead of its expected error code 1 after a disconnected request or an HTTP server error. The failure can be intermittent when the same command is exercised repeatedly.

## Cause
The error helper called `process.exit(1)` after asynchronous HTTP work. That forces synchronous termination while I/O may still be pending. The observed failure disappeared when that boundary allowed the event loop to finish; the exact native implementation fault was not established.

## Solution
For the asynchronous operation's error path, print the diagnostic, set `process.exitCode = 1`, and return from the operation. Every caller must stop its control flow explicitly; merely setting the exit code could otherwise allow a later upload, retry or success write.

Persist uncertain remote-request state before sending the request and retain it on an unconfirmed failure. A later invocation can reconcile it before retrying. See the [Node process exit documentation](https://nodejs.org/api/process.html#processexitcode).

## Validation
The complete subprocess suite passed after the change, including disconnected requests, HTTP server errors, refused requests, successful retries and failed reconciliation lookups. The lookup regressions checked that only the failed GET was sent and that the pending journal was unchanged.

## Scope and limits
Verified with Node 25 on Windows. This addresses a reproduced asynchronous error boundary, not every native Node exit. Normal termination requires outstanding work to finish or release its resources; do not replace forced exits blindly or let the failed operation continue.
