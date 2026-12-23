# Code-authoring rules

Mandatory for agent-authored changes in every repository, unlike [`README.md`](README.md) heuristics; before a review, pass the [author pre-review gate](../docs/author-pre-review-gate.md).

`python scripts/check_authoring_rules.py --repository <target checkout> --base <base>` (Agent Context checkout) checks lines added since `<base>`, committed or not, and exits 1 with JSON findings for test and JSX comments, Python test docstrings and bare string statements (`test-docstring`), Jira keys, markers, SQL headers, `*_Key` foreign keys, the [test timing](#test-timing) patterns it can recognize in test files, and a mock in place of a standard stream in a Python test (`test-mock-std-stream`); read for the rest. `run_checks.py --base` runs it as the `authoring-rules` check, which CI runs for an Agent Context change.

## Code comments and documentation

- Every comment or documentation requirement of the validated target-repository instructions is mandatory, whatever its label (`Warning`, `SHOULD`, `MUST`, `Prefer`, `Avoid`...).
- Non-trivial new or changed production code gets concise comments or API docs for intent, business rules, constraints, edge cases, compatibility, non-obvious decisions, sentinels and public contracts unless self-explanatory; never restate syntax. Keep correct comments; no unrelated sweeps.
- Never put a Jira key in a source comment ([`../.agents/preferences.md`](../.agents/preferences.md)).
- **Tests are a strict no-comment zone.** No comments, TSDoc/JSDoc, markers or commented-out code or tests; use names and structure. If a tool demands a suppression comment, restructure or report the blocker.
- **JSX is a strict no-comment zone.** No `{/* ... */}` or other comment in rendered JSX; explain in surrounding logic or extract components.
- **Nested functions are a strict no-comment zone.** No comment of any kind on a function declared inside a function, method or callback; document the enclosing callable or extract it.
- These zones override all other rules (no TSDoc on test helpers or nested functions, no SQL header on test procedures).
- Frontend TS/JS: valid TSDoc is mandatory on exported APIs, complex functions and non-obvious logic, not on trivial or obvious local helpers; TSDoc syntax warnings in new or changed docs are failures.
- Every new or changed non-test stored procedure has this header right before its definitive `ALTER PROCEDURE`, `CREATE PROCEDURE` or `CREATE OR ALTER PROCEDURE`, per the repository deployment pattern; fill every field (`None` only when truly inapplicable) and explain every `NULL`, `0`, empty, negative or other sentinel.

```sql
-- ============================================================================
-- Purpose:
--   <What it does and its business reason.>
-- Parameters:
--   @Name <type, default> - <meaning, range/sentinels> (each, or None)
-- Returns:
--   <Result sets, output parameters, return code, or None.>
-- Exceptions:
--   <Guards, THROW/errors, or None.>
-- Dependencies:
--   <Tables, views, procedures, functions, settings, or None.>
-- Sentinel values:
--   <NULL/0/empty/negative/special meanings, or None.>
-- ============================================================================
```

- A new `*_Key` column referencing a table needs a foreign key, or a comment stating the intentional denormalization and why.
- Make a non-testable new or significantly changed procedure testable first; comment only a verified unavoidable limit, with its reason.
- No unexplained SQL magic values: use named locals/constants, documenting unclear meaning or source.
- No `TODO`, `FIXME` or `HACK` in SQL or commented-out tests; track work in the authorized task system.

## Test timing

A durable test decides its outcome from events it controls, never from elapsed time, so it passes or fails the same way on a loaded machine.

- No wall-clock wait: no sleep, fixed delay or timed wait (`time.sleep`, `setTimeout` in a promise, `waitForTimeout`, `Thread.Sleep`, `Task.Delay`, `Start-Sleep`, `sleep <n>`). Wait on the event itself (an awaited promise, a returned process, an observable UI state, the browser runner's auto-waiting assertions), or control time with the framework's fake clock and drain pending work.
- No polling loop that rereads a condition until a deadline; await the condition's own signal or drive the clock.
- No per-test timeout or retry option (`pytest.mark.flaky`, `pytest.mark.timeout`, `jest.retryTimes`, `test.setTimeout`, `retries`, `[Retry]`, `[Timeout]`): a test that needs one is flaky; fix its cause. The repository's global runner configuration stays as it is.
- A skipped, `fixme` or expected-to-fail test names its tracking issue in its reason; a skip conditioned on the platform or a missing tool states that condition instead.
- A real-time wait that the behavior under test requires (a timeout contract, a process deadline) keeps the shortest bound that proves it and is the case's subject, not a workaround. Name its duration or deadline `REAL_TIME_<WHAT>` (`real_time_<what>`, `RealTime<What>`), such as `time.sleep(REAL_TIME_LEASE_TTL)`: test files carry no comments, and `check_authoring_rules.py` accepts a wait or polling loop whose line names such a value.

## Test doubles

- A Python test never puts a `Mock`, `MagicMock`, `AsyncMock` or `create_autospec` result in place of `sys.stdin`, `sys.stdout` or `sys.stderr`, a bare `patch("sys.stdout")` or `patch("<module>.sys.stdout")` and a `monkeypatch.setattr(sys, "stdout", ...)` included: a mock answers `fileno()` with a mock, which `os.isatty` refuses on Linux (Python 3.14 `argparse` asks). Use `io.StringIO`, or `io.TextIOWrapper(io.BytesIO(), encoding="utf-8")` for code that writes `sys.stdout.buffer` (`test-mock-std-stream`).

## Frontend

User-visible text and production TS, TSX or JS: [frontend authoring rules](frontend-authoring-rules.md).
