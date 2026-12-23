# Dumping the environment or a .env file leaks secrets into the transcript

- Last verified: 2026-12-20
- Context: Claude Code agents running `env`, `printenv`, `set`, `Get-ChildItem Env:` or `cat .env` through the Bash or PowerShell tool in a project whose environment holds API or master keys
- Occurrences: 1
- Last occurred: 2026-12-20

## Problem
A bare `env` (or `printenv`, `set`, `export -p`, `declare -x`, `Get-ChildItem Env:`, `cat .env`) prints every variable value into the session transcript, secrets included. A bare `env` during a configuration task can print complete secret values, which then have to be rotated.

## Cause
An agent lists the environment to find one variable and prints all values, because no rule told it to list names only.

## Solution
List variable names only (`env | cut -d= -f1`, `Get-ChildItem Env: | Select-Object Name`), read one named key (`printenv NAME`, `$env:NAME`), and check a `.env` file by key names (`cut -d= -f1 .env`). Never print values of secret-looking variables. The `shell-guard` mod refuses a whole dump, alone or piped into a pass-through filter such as `sort` or `head`; a name filter, a single key, a captured or redirected dump, and a template such as `.env.example` run. Add `# shell-guard: allow` only when the values are truly needed. A secret that reached a transcript must be rotated, with its dependents checked first (a key that encrypts stored data cannot simply be replaced).

## Validation
The rule tests in `claude-mods/shell-guard/tests/rules.test.ts` cover each refused and each allowed form for Bash and PowerShell, and `register.test.ts` checks that a bare `env` is refused before it runs and counted.

## Scope and limits
The mod sees only the command: a dump inside a script, a computed path, or a dumping tool such as `docker inspect` or `git config --list` is not caught. It refuses only a dump whose output reaches the context. Known misses: `head .env`, `less .env`, `cat .env*`, `cat .envrc`, `sudo env`, `nohup env`, `command env`, `env -u HOME`, `cmd /c set`, `Get-Item Env:*`, `[Environment]::GetEnvironmentVariables()`, `Get-ChildItem Env: | Select-Object *`, `declare` alone, `set | grep PATH`, `Get-ChildItem Env: | Select-Object -First 5`; a name-only filter on a group such as `( env ) | cut -d= -f1` is refused although it prints names only; a Format-Table stage with a scriptblock, parenthesized, escaped or colon-bound argument such as `-Width (10)` or `-AutoSize:$true` is refused even when it prints names only, because such an argument can show values; a dump piped into any command outside the pass-through list (`grep`, `sed`, `awk`, `ConvertTo-Json`, `Format-Wide`, ...) is not caught; `.env.test` and other live-looking `.env.*` files are treated as secrets, while `.env.example`, `.sample`, `.template`, `.dist`, `.defaults` and `.d.ts` are templates.
