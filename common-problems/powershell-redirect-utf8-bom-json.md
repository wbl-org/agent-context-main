# JSON written through a PowerShell redirection fails to load

- Last verified: 2026-10-28
- Context: Windows PowerShell 5.1, plain or inside an agent PowerShell tool, redirecting a command's JSON output to a file read back by Python
- Occurrences: 1
- Last occurred: 2026-10-28

## Problem
`python script.py > out.json` followed by `json.load(open("out.json", encoding="utf-8"))` fails: with `Unexpected UTF-8 BOM (decode using utf-8-sig)` when the agent PowerShell tool ran the redirection, or with `UnicodeDecodeError` when plain Windows PowerShell 5.1 ran it.

## Cause
The bytes depend on the host's `Out-File` default, which `>` uses. Plain Windows PowerShell 5.1 writes UTF-16LE with a `FF FE` byte order mark. The Claude Code PowerShell tool sets `$PSDefaultParameterValues['Out-File:Encoding'] = 'utf8'`, so `>` and `Out-File -Encoding utf8` there write UTF-8 with an `EF BB BF` byte order mark. Python's `utf-8` codec accepts neither.

## Solution
Avoid the redirection: let the script write its output file itself (an `--output` option or `open(..., "w", encoding="utf-8")`), or pipe the command straight into the reader. When a file written by PowerShell must be read, decode it by its byte order mark: `utf-8-sig` for `EF BB BF`, `utf-16` for `FF FE`.

## Validation
A script printing one JSON object was redirected with `>` in the Claude Code PowerShell tool: the file started with `EF BB BF`, failed as `utf-8`, and loaded as `utf-8-sig`. The same redirection under `powershell -NoProfile` started with `FF FE`, failed as `utf-8` and `utf-8-sig`, and loaded as `utf-16`.

## Scope and limits
PowerShell 7 writes UTF-8 without a byte order mark by default.
