# A trailing check command marks a successful agent shell call as failed

- Last verified: 2026-10-29
- Context: agent shell tools (Git Bash or Windows PowerShell 5.1) that report a call as failed from the exit code of its last command
- Occurrences: 1
- Last occurred: 2026-10-29

## Problem
A call chains its main work with a quick check at the end, such as `ls <optional path>`, `grep <pattern> <file>`, `git config --get <unset key>`, or reading a file that may not exist. The main work succeeds and prints its output, but the call is reported as an error with exit code 1 or 2, and the agent reruns or splits the command to find out what failed.

## Cause
The shell's exit status is that of the last command, and a pipeline's is that of its last command (without `pipefail`). `ls` of a missing path exits 2, `grep` without a match exits 1, and `git config --get` of an unset key exits 1, even though the result was expected and harmless. In PowerShell, the call is marked failed when its last statement is a cmdlet error such as `Get-ChildItem` of a missing path, or when its last native command exited non-zero, even if cmdlets ran after it.

## Solution
Put a check whose failure is an acceptable answer in its own call, or end it with `|| true` (Bash) so its result is read from the output, not the exit code. When the main command's exit code matters, print it explicitly before the checks (`echo "exit=$?"` in Bash, `"exit=$LASTEXITCODE"` after a native command in PowerShell) or run it last. Test for a path with `test -e <path> && echo present || echo absent` in Bash, or `Test-Path <path>` in PowerShell, rather than `ls` or `Get-ChildItem`.

## Validation
In Git Bash, `ls /nonexistent` exited 2, `grep <pattern> /dev/null` exited 1, and `git config --get <unset key>` exited 1; `ls /nonexistent || true` exited 0. In the Claude Code PowerShell tool, a call ending with `git config --get <unset key>` or `Get-ChildItem <missing path>` was reported failed with exit code 1 after its first command printed; a call ending with `Test-Path <missing path>` printed `False` and succeeded. `git config --get <unset key>; Write-Output after` was still reported failed, while `Get-ChildItem <missing path>; Write-Output after` succeeded.

## Scope and limits
Do not add `|| true` to a command whose failure must stop the work, such as a test run or a push.
