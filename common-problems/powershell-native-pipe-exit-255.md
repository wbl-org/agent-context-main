# Native command piped into `Select-Object -First` reports exit 255 in Windows PowerShell

- Last verified: 2026-09-29
- Context: Windows PowerShell 5.1 running native executables such as `git`, including agent PowerShell tools that report the last exit code
- Occurrences: 1
- Last occurred: 2026-09-29

## Problem
A pipeline such as `git log --oneline | Select-Object -First 1` prints the expected lines but the command is reported as failed with exit code 255; `$LASTEXITCODE` is `-1`. Agents then treat a successful read as an error and retry it.

## Cause
`Select-Object -First N` stops the pipeline once it has N objects. PowerShell then stops the still-running native process, which leaves `$LASTEXITCODE` at `-1`; the tool reports that value as 255.

## Solution
Limit the output inside the native command (`git log -n 5`, `git diff --stat`, `--max-count`), or capture the complete output first and truncate the variable: `$out = git diff --stat; $out | Select-Object -First 20`. Indexing a captured array (`(git log --oneline -50)[0]`) also keeps the exit code.

## Validation
`git log --oneline -50 | Select-Object -First 1` and `git --no-pager diff HEAD~40 --stat | Out-String -Stream | Select-Object -First 1` both left `$LASTEXITCODE` at `-1`; `(git log --oneline -50)[0]` and `$o = git --no-pager diff HEAD~40 --stat; $o | Select-Object -First 1` left it at `0` with the same visible output.

## Scope and limits
Observed with Windows PowerShell 5.1. Only the reported exit status is wrong; the command itself ran. A command that genuinely fails still needs its own error handling.
