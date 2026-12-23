# Git Bash rewrites `<ref>:<path>` Git arguments into Windows paths

- Last verified: 2026-12-07
- Context: Git for Windows Bash (MSYS2 runtime), including the agent `Bash` tool on Windows; Git commands that take a `<ref>:<path>` object name such as `git show` or `git cat-file`
- Occurrences: 2
- Last occurred: 2026-12-07

## Problem
`git show origin/main:.agents/README.md` run from Git Bash fails although the file exists on that ref:

```text
fatal: ambiguous argument 'origin\main;.agents\README.md': unknown revision or path not in the working tree.
```

The same command with a path whose first component has no leading dot, such as `origin/main:docs/releases.md`, may work, so the failure looks path-specific.

## Cause
Before starting a native Windows program such as `git.exe`, the MSYS2 runtime converts arguments that look like POSIX path lists. `origin/main:.agents/README.md` matches a colon-separated list of two paths, so it becomes `origin\main;.agents\README.md`, which Git cannot resolve.

## Solution
Disable the conversion for that command: `MSYS_NO_PATHCONV=1 git show origin/main:.agents/README.md` (or `export MSYS_NO_PATHCONV=1;` before it). PowerShell does not convert arguments and needs nothing.

## Validation
- 2026-12-07: in an Agent Context worktree, `git show origin/main:.agents/README.md` failed with the error above and `MSYS_NO_PATHCONV=1 git show origin/main:.agents/README.md` printed the file.

## Scope and limits
Applies to native programs started from an MSYS2-based shell. Other arguments that look like POSIX paths (`/c/...`, `--opt=/x`) are converted too; a POSIX program from the MSYS2 runtime itself is not affected. Setting the variable for a whole session also stops conversions that some commands rely on, so prefer it per command.
