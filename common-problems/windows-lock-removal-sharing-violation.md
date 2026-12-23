# Removing a directory lock fails on Windows while another process reads its owner file

- Last verified: 2026-10-15
- Context: Python processes on Windows that coordinate through a lock directory holding an owner file; observed with Python 3.14 under parallel test load
- Occurrences: 1
- Last occurred: 2026-10-15

## Problem
A process that owns a lock directory finishes its work, then fails while releasing the lock:

```text
[WinError 32] The process cannot access the file because it is being used by another process: '...\locks\<name>.lock\owner.json'
```

Other processes waiting for the same lock poll the owner file, for example to compute the lock's age. The failure is intermittent and load-dependent: a concurrency test passes alone and fails once in tens of runs when other tests run in parallel. A command-line helper that reports errors on stderr and its result on stdout exits 1 with empty stdout, so a test that parses stdout as JSON shows only a `JSONDecodeError`.

A related failure is deduced but was not reproduced: a waiter that recreates the lock directory while the owner's deletion of it is still pending could receive `[WinError 5] Access is denied`. On a Windows 11 NTFS volume, which removes the name at once (POSIX delete semantics), deleting a directory another process holds open and recreating it both succeeded immediately, so this case can arise only where a deletion stays pending, such as on volumes without those semantics.

## Cause
Python's `open()` on Windows does not pass `FILE_SHARE_DELETE`, so while any process has the owner file open, deleting it (`os.unlink`, and therefore `shutil.rmtree` on the lock directory) fails with `ERROR_SHARING_VIOLATION` (32). The readers hold the file only for one small read, so the window is milliseconds wide and grows with machine load. POSIX systems allow the deletion, so the same code never fails there.

## Solution
Retry the lock removal for a short bounded time when the error is transient: an `OSError` whose `winerror` is 32. The fix also retries `winerror` 5 on the lock directory creation, as a guard for the deduced case above. Re-raise every other error unchanged, and the transient one once the bound (a few seconds, well below the callers' wait timeouts) has elapsed. In the test, report the subprocess exit code and stderr when its stdout is not JSON, so the next intermittent failure names its cause.

## Validation
- A harness that runs 12 concurrent invocations against one cache, with 6 CPU-bound processes in the background, failed 1 of 25 and 2 of 40 rounds with the error above before the retry, and 0 of 100 rounds after it.
- A separate process that held the owner file open for 0.4 s made the unretried removal fail with `winerror` 32; with the retry, the removal succeeded after about 0.4 s.
- Unit tests that make `shutil.rmtree` raise `winerror` 32 and the lock `mkdir` raise a simulated `winerror` 5 fail against the unretried code and pass with the retry; a `PermissionError` without those codes is still raised on the first attempt.

## Scope and limits
This applies to Windows file and directory locks whose owner file other processes read while polling. Retrying is safe for removal only when the remover has already verified that it owns the lock and no other process deletes it concurrently. Do not retry `winerror` 5 indefinitely: it is also a genuine access-denied error, so keep the bound short.
