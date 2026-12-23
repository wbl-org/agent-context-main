# GitHub Copilot Agent Context setup

This directory is the thin GitHub Copilot adapter for the shared setup contract in [`../README.md`](../README.md). It installs the shared `%USERPROFILE%\.agents\skills` surface and only the managed personal-instruction bootstrap Copilot still requires.

GitHub Copilot is an [optional, best-effort client](../README.md#entry-points): a setup installs it only when `-Clients` names it or an earlier setup recorded it.

## Install or update

From the repository root:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\setup\copilot-local\setup-copilot-agent-context.ps1
```

Default managed resources:

```text
%USERPROFILE%\agent-context
%USERPROFILE%\.agents\skills\<manifest skill>
%USERPROFILE%\.copilot\instructions\COPILOT.md.instructions.md
```

Setup changes only the client-qualified Agent Context block in the personal instruction file. A new file receives `applyTo: '**'` activation frontmatter; existing globally applicable frontmatter and unrelated instruction text are preserved. Restrictive or malformed existing `applyTo` metadata fails closed instead of being broadened. Native settings, extensions, caches, and every other `.copilot` file remain untouched; setup never synchronizes or replaces the complete `.copilot` directory.

[`copilot-instructions.md`](copilot-instructions.md) is the checked-in install source for the Copilot bootstrap's client-specific text. Its marked shared block is generated from [`../shared/bootstrap-common.md`](../shared/bootstrap-common.md) with [`../../scripts/render_bootstrap_fragments.py`](../../scripts/render_bootstrap_fragments.py), as [the adapter procedure](../README.md#native-instruction-adapters) describes. The fragment points Copilot to `%USERPROFILE%\.agents\skills` where supported and to the canonical scoped-instruction resolver, and carries the code-index rule (see the [benchmarks](https://github.com/wbl-org/agent-context-logs/blob/main/logs/Benchmarks/code-index/README.md)). There is no Copilot-specific skill copy and no Copilot-only preference file.

## Options

```powershell
# Repair from an already current clean checkout
.\setup\copilot-local\setup-copilot-agent-context.ps1 `
  -SkipRepositoryUpdate

# Use installer-managed mirrors instead of junctions
.\setup\copilot-local\setup-copilot-agent-context.ps1 `
  -SkillInstallMode Mirror

# Back up unknown conflicting shared skill names before replacement
.\setup\copilot-local\setup-copilot-agent-context.ps1 `
  -ReplaceExistingSkills

# Repair repository and skills without changing personal instructions
.\setup\copilot-local\setup-copilot-agent-context.ps1 `
  -SkipClientInstructions
```

The shared installer requires an expected-origin, clean, selected-branch checkout and permits only fast-forward updates, under the non-destructive rule of [Repository safety](../README.md#repository-safety).

## Verification

The wrapper reports the exact repository commit and installed skill count after setup. Run the deterministic validator directly for JSON output:

```powershell
.\setup\validate-local-agent-setup.ps1 -Clients Copilot
```

Success requires every manifest skill on the shared surface to resolve to current `.agents\skills` content and the managed personal-instruction block to equal the checked-in Copilot bootstrap.