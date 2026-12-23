# Windows PowerShell cannot find Get-FileHash after inheriting Core modules

- Last verified: 2026-10-25
- Context: Python check runners launched from PowerShell Core on Windows and spawning Windows PowerShell
- Occurrences: 1
- Last occurred: 2026-10-25

## Problem
Windows PowerShell reports that `Get-FileHash` is not recognized, although its native `Microsoft.PowerShell.Utility` module is installed. Setup digest tests and PowerShell installation scripts fail before completing their checks.

## Cause
The child inherits `PSModulePath` with PowerShell Core module directories before the native Windows PowerShell modules. Preparing the environment only in the outer publication wrapper leaves direct calls to the check runner exposed to the same failure.

## Solution
Reuse `scripts/local_checks.py`'s `child_environment()` for both Python test subprocesses and direct PowerShell test subprocesses. It puts the installed native Windows PowerShell module directory first, removes duplicate native entries and Git-hook overrides, and preserves other environment values without changing the calling process. `scripts/run_checks.py` applies it at both boundaries, so direct execution and the publication wrapper behave consistently. Do not change the machine-wide module path or weaken the failed assertions.

## Validation
Subprocess regression tests confirm that unit tests receive the prepared module path, that direct PowerShell checks receive the same environment, and that the caller remains unchanged. A real Windows PowerShell process resolves `Get-FileHash` with this preparation.

## Scope and limits
This repairs inherited module precedence when the native modules are installed. It does not install missing modules or change execution permissions. Non-Windows hosts keep their existing module paths.
