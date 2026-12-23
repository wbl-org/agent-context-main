# Antigravity Agent Context setup

This directory is the thin Google Antigravity adapter for the shared setup contract in [`../README.md`](../README.md). It installs the shared `%USERPROFILE%\.agents\skills` surface, merges one managed bootstrap block into `%USERPROFILE%\.gemini\config\GEMINI.md`, and registers the shared skills directory in `%USERPROFILE%\.gemini\config\skills.json`.

Antigravity is an [optional, best-effort client](../README.md#entry-points): a setup installs it only when `-Clients` names it or an earlier setup recorded it.

## Install or update

From the repository root:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\setup\antigravity-local\setup-antigravity-agent-context.ps1
```

Default managed resources:

```text
%USERPROFILE%\agent-context
%USERPROFILE%\.agents\skills\<manifest skill>
%USERPROFILE%\.gemini\config\GEMINI.md
%USERPROFILE%\.gemini\config\skills.json
```

Setup changes only the client-qualified Agent Context block in `GEMINI.md` and adds or verifies the shared skills entry in `skills.json`. Unrelated rule text, existing `skills.json` `entries` and `inherits`, plugins, caches, MCP configs, and every other `.gemini` file remain untouched; setup never replaces or relocates `~/.gemini/config`.

[`GEMINI.fragment.md`](GEMINI.fragment.md) is the checked-in install source for the Antigravity bootstrap's client-specific text. Its marked shared block is generated from [`../shared/bootstrap-common.md`](../shared/bootstrap-common.md) with [`../../scripts/render_bootstrap_fragments.py`](../../scripts/render_bootstrap_fragments.py), as [the adapter procedure](../README.md#native-instruction-adapters) describes. The fragment points Antigravity to `%USERPROFILE%\.agents\skills` and the canonical scoped-instruction resolver (`--runtime-profile antigravity-local`), and carries the code-index rule (see the [benchmarks](https://github.com/wbl-org/agent-context-logs/blob/main/logs/Benchmarks/code-index/README.md)). There is no Antigravity-specific skill copy.

## Options

```powershell
# Repair from an already current clean checkout
.\setup\antigravity-local\setup-antigravity-agent-context.ps1 `
  -SkipRepositoryUpdate

# Use installer-managed mirrors instead of junctions
.\setup\antigravity-local\setup-antigravity-agent-context.ps1 `
  -SkillInstallMode Mirror

# Back up unknown conflicting shared skill names before replacement
.\setup\antigravity-local\setup-antigravity-agent-context.ps1 `
  -ReplaceExistingSkills

# Repair repository and skills without changing GEMINI.md
.\setup\antigravity-local\setup-antigravity-agent-context.ps1 `
  -SkipClientInstructions
```

The shared installer requires an expected-origin, clean, selected-branch checkout and permits only fast-forward updates, under the non-destructive rule of [Repository safety](../README.md#repository-safety).

## Verification

The wrapper reports the exact repository commit and installed skill count after setup. Run the deterministic validator directly for JSON output:

```powershell
.\setup\validate-local-agent-setup.ps1 -Clients Antigravity
```

Success requires every manifest skill on the shared surface to resolve to current `.agents\skills` content, the managed `GEMINI.md` block to equal the checked-in Antigravity bootstrap, and `skills.json` to register the shared skills directory.
