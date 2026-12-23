# Piped Python output fails or garbles non-ASCII characters on Windows

- Last verified: 2026-10-28
- Context: Python 3.12 on Windows run from Git Bash or an agent shell tool with its output piped (`| head`, `| cat`) or redirected to a file
- Occurrences: 1
- Last occurred: 2026-10-28

## Problem
`python script.py | head` stops with `UnicodeEncodeError: 'charmap' codec can't encode character ...` when the output holds a character outside cp1252, such as `⏎` or an emoji; accented French text such as `é` prints as `�`. The same script prints correctly to an interactive console.

## Cause
When standard output is not a console, Python encodes it with the Windows ANSI code page (cp1252 on English or French Windows), not UTF-8.

## Solution
Run Python in UTF-8 mode for that command: prefix it with `PYTHONIOENCODING=utf-8` in Bash, set `$env:PYTHONIOENCODING = 'utf-8'` in PowerShell, or pass `python -X utf8`. A script that writes a report should write the file itself with `encoding="utf-8"` rather than rely on a redirected stdout.

## Validation
`python -c "print('⏎')" | cat` failed with `UnicodeEncodeError` and exit code 1; the same command with `PYTHONIOENCODING=utf-8` or with `-X utf8` printed `⏎` and exited 0.

## Scope and limits
Applies to Python before UTF-8 mode becomes the default (3.14 and earlier). Setting `PYTHONUTF8=1` as a user environment variable makes it permanent but also changes the default encoding of `open()` for every Python program.
