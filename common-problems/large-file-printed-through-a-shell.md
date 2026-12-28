# A large file printed through a shell stays in the context

- Last verified: 2026-12-28
- Context: Claude Code agents reading files with `cat`, `type`, `Get-Content` or `sed -n` through the Bash or PowerShell tool
- Occurrences: 1
- Last occurred: 2026-11-06

## Problem
A large print stays in the conversation and is read again on every later call of the session, so it costs far more than its first read. A `cat` or `sed -n` call that returns over 2000 tokens is common across sessions.

## Cause
An agent reaches for the shell to look at a file, without knowing its size. The instruction not to do so did not change this behavior: the share of these commands stayed stable.

## Solution
Use Read with the absolute `file_path`, the desired `offset` and an explicit `limit` of 60 lines, fewer for wide lines, and continue at the next offset the same way only as needed. A Read without `limit` that would pass the page budget returns its first page, with a note to the model that it is partial and where to continue. For targeted searches, use a filter with bounded output. To scan a whole file, pipe it through a filter or give the question to a subagent, which returns only its conclusion. The `shell-guard` mod refuses a print of 8000 bytes or more and `sed -n` ranges over 150 lines. It lets through a smaller print, since a refusal costs a whole extra turn; add `# shell-guard: allow` when the whole file is really needed.

## Validation
A transcript analysis counted each tool result by command.

## Scope and limits
The mod sees only the command, so it misses a print inside a script, a path computed by the shell, and a `cd` it cannot follow. The Read tool has the same context cost for the lines it returns; the saving comes from returning fewer lines. For an implicit text Read of a file of at least 8000 bytes, shell-guard checks a bounded page against the same byte and line budgets only after an explicit native `allow` permission decision and, when more remains, runs the Read with that page as its `limit`, through the normal permission checks, and states the next `offset` and `limit`. A single oversized line or a prefix scan exceeding 8 MiB is refused with targeted filter or subagent advice instead. Other permission decisions go to the native tool without inspecting the file. Explicit limits, specialized PDF/image/notebook reads and failed lookups remain unchanged. The byte budget is not an exact token count.
