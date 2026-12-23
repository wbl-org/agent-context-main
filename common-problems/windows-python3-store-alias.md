# `python3` opens the Microsoft Store alias on Windows

- Last verified: 2026-09-29
- Context: Windows 11 with Python installed from python.org and the default App Execution Aliases, commands run from Git Bash (including agent Bash tools)
- Occurrences: 1
- Last occurred: 2026-09-29

## Problem
A command that calls `python3` fails with exit code 49 and a localized message saying Python was not found and should be installed from the Microsoft Store, although `python` works in the same shell.

## Cause
The python.org installer provides `python.exe` and the `py` launcher but no `python3.exe`. The only `python3` on `PATH` is the App Execution Alias stub in `%LOCALAPPDATA%\Microsoft\WindowsApps`, which opens the Store instead of running an interpreter.

## Solution
Call `python` or `py -3` (or a virtual environment's `Scripts\python.exe`) instead of `python3` in commands, scripts, and shebang-dependent invocations on Windows. Optionally turn off the `python3.exe` alias under Settings > Apps > Advanced app settings > App execution aliases so the failure becomes an ordinary "command not found".

## Validation
In Git Bash, `which -a python3` listed only `.../WindowsApps/python3`, and `python3 --version` exited 49 with the Store message; `python --version` and `py -3 --version` both printed the installed Python version.

## Scope and limits
Applies to Windows installations without a real `python3.exe` on `PATH`. Linux, macOS, WSL, and Windows installs that ship `python3.exe` are unaffected.
