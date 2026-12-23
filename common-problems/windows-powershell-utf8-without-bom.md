# Windows PowerShell 5.1 misreads UTF-8 files without a BOM

- Last verified: 2026-12-23
- Context: Windows PowerShell 5.1 (`powershell.exe`), a shell Codex on Windows may use and the shell of scripts started with `powershell -File`, reading repository text files saved as UTF-8 without a byte order mark
- Occurrences: 1
- Last occurred: 2026-12-23

## Problem
`Get-Content AGENTS.md` shows each accented character as two wrong ones: `Problème réglé` reads as `ProblÃ¨me rÃ©glÃ©`. An agent then quotes, compares or writes back corrupted French text.

## Cause
Without a BOM, Windows PowerShell 5.1 decodes a file with the system ANSI code page (cp1252 on English or French Windows), so each two-byte UTF-8 character becomes two characters. PowerShell 7 (`pwsh`) reads UTF-8 by default and is not affected.

## Solution
Pass the encoding on every read: `Get-Content -Encoding UTF8 <file>` (add `-Raw` for the whole text), and `Select-String -Encoding UTF8` for a search. Edit files with the client's patch or edit tool rather than writing back text read without it. Where the shell is configurable, `pwsh` avoids the problem.

## Validation
For a file holding `Problème réglé` without a BOM, `powershell.exe -NoProfile -Command "[int[]][char[]](Get-Content f.txt) -join ','"` returned `195,168` for `è`; the same command with `-Encoding UTF8` returned `232`.

## Scope and limits
`Set-Content -Encoding UTF8` in Windows PowerShell 5.1 writes a BOM, which changes a BOM-less file; prefer the edit tool for writes.
