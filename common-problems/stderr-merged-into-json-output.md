# JSON reader fails when standard error is merged into its input

- Last verified: 2026-10-28
- Context: shell commands that pipe or redirect a JSON-printing script into a JSON reader, such as `script.py 2>&1 | python -c "json.load(sys.stdin)"`
- Occurrences: 1
- Last occurred: 2026-10-28

## Problem
The reader fails with `JSONDecodeError: Expecting value: line 1 column 1 (char 0)` although the script printed valid JSON and succeeded.

## Cause
`2>&1` (or `*>` in PowerShell) sends the script's warnings, progress lines, or traceback into the same stream, ahead of or between the JSON text.

## Solution
Give the reader standard output only: drop `2>&1`, or send standard error to a file (`2> err.txt`) and read it separately when needed. Use the script's own output option when it has one. To read a few keys of a command's JSON without a quoted `python -c` one-liner, run `python scripts/ac.py json --key a.b -- <command>` from the Agent Context checkout: it keeps standard error apart and prints the keys only.

## Validation
A script that printed one warning to standard error and one JSON object to standard output failed with `Expecting value: line 1 column 1 (char 0)` when piped with `2>&1` into `json.load`; with `2>/dev/null` the same pipeline loaded the object and exited 0.

## Scope and limits
Applies to any reader that expects pure JSON, including `jq`.
