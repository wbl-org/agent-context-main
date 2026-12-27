# Codex Agent Context setup

This directory is the thin Codex adapter for the shared setup contract in `../README.md`. The wrapper delegates repository preparation, manifest validation, migration, skill installation, reconciliation, and verification to the shared setup module.

## Install or update

From the repository root:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\setup\codex-local\setup-codex-agent-context.ps1
```

Default managed resources:

```text
%USERPROFILE%\agent-context
%USERPROFILE%\.agents\skills\<manifest skill>
%CODEX_HOME%\AGENTS.md
%CODEX_HOME%\config.toml   (portable keys and the hook trust entry)
%CODEX_HOME%\hooks.json    (managed Stop hook only)
```

When `CODEX_HOME` is unset, `%USERPROFILE%\.codex` is used. Setup changes only the Agent Context managed block in `AGENTS.md`; it does not replace or relocate `.codex`, and in `config.toml` it merges only the portable keys described below, unless you pass `-CodexConfigSync Disable` or `Unchanged`. Sessions, caches, extensions, `AGENTS.override.md`, and unrelated instructions are never touched. An existing `AGENTS.override.md` is reported because Codex gives it precedence, but setup never edits it.

[`AGENTS.fragment.md`](AGENTS.fragment.md) is the checked-in install source for the native Codex bootstrap's client-specific text. Its marked shared block is generated from [`../shared/bootstrap-common.md`](../shared/bootstrap-common.md) with [`../../scripts/render_bootstrap_fragments.py`](../../scripts/render_bootstrap_fragments.py), as the adapter procedure describes. The fragment points Codex to `%USERPROFILE%\.agents\skills` plus the canonical scoped-instruction resolver, and carries the code-index rule (see the [benchmarks](https://github.com/wbl-org/agent-context-logs/blob/main/logs/Benchmarks/code-index/README.md)). [`preferences/README.md`](preferences/README.md) remains the sole client-specific publication override.

## Skill catalog and tool discovery

Codex first sees each skill's name and description; it reads the complete `SKILL.md` when the skill is selected. Keep descriptions focused on capability, trigger intent and neighboring owners, with procedural detail in the body. The native catalog can shorten descriptions to fit its budget; lowering `skills.max_context_tokens` is not a substitute for concise, distinguishable descriptions. See the [official skills documentation](https://learn.chatgpt.com/docs/build-skills) and [configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference).

Keep the selected manifest inventory and required owners discoverable; opt in to repository-scoped skills only when needed. Native skill enablement and MCP `enabled_tools`/`disabled_tools` change availability; assess required consumers before using them. The [phase E assessment](https://github.com/wbl-org/agent-context-logs/blob/main/logs/Audits/instruction-context-budget/phase-e-assessment.md) records matched catalog measurements and trigger evaluation. That batch changes no native budget, invocation policy or server configuration.

## Cache reuse and task boundaries

Use the shared [native cache and task-boundary guidance](../../docs/runtime-context-reuse.md) for stable reusable context, relevant continuations, compaction tradeoffs and provider-specific accounting. Codex owns native request assembly; API cache options are not native settings. This documentation changes no bootstrap or portable configuration and establishes no measured token or subscription saving.

## Mandatory task-start skill check

The bootstrap requests one fingerprinted instruction bundle with `--brief`, which prints the path of the saved resolution JSON; read the bundle's header and only the sections each step needs. Pass that path as `--known <the printed resolution path>` for later resolutions in the same execution and read the returned delta bundle. On-demand references remain mandatory when their triggers apply.

The managed bootstrap requires a fresh check at the start of every task that uses a manifest-declared Agent Context skill, including read-only tasks, before the skill is read or relied on. From the configured checkout:

```powershell
python scripts/git_state.py --repository . --fetch
python scripts/verify_skill_sync.py --repository-root . --compare-root "$HOME\.agents\skills" --installed-selection --summary
```

Use the installation's actual agents path when it differs from this default. Require a successful fetch, the configured branch and upstream, a valid skill lock and `comparisonStatus: match`. The lock alone does not prove remote freshness. Resolve the freshly fetched upstream to one full commit SHA and compare against that same identity:

```powershell
$taskUpstreamSha = git rev-parse '@{upstream}'
git diff --exit-code $taskUpstreamSha -- .agents/manifest.yaml .agents/skill-sync-lock.json ':(glob).agents/repository/*/manifest.yaml' setup/codex-local/AGENTS.fragment.md
python scripts/verify_skill_sync.py --repository-root . --compare-ref $taskUpstreamSha --summary
```

The diff must exit zero and the ref comparison must report `comparisonStatus: match`. This checks the fetched skill inventory, lock, complete skill trees and Codex instruction fragment, including files added or removed upstream. When these checks and the installed comparison pass, continue even if unrelated files are dirty or the branch is ahead, behind or divergent because of log or documentation commits. Those states alone do not require setup, publication, or waiting for another session. A previous task's check does not count; repeat when the checkout or installed surface changes.

`--summary` keeps the verification metadata and `comparisonSkillCount`, omits only clean matching entries from `comparison`, and adds `comparisonSummary` counts (`matched`, `drift`, `missing`, `omittedMatches`). Matches with UI or runtime-ignored differences remain fully visible, as do every drift and missing entry. Exit codes and verification work are unchanged. Omit the flag for the existing full stdout format; add `--comparison-report <private-path.json>` to save the complete report even while stdout is summarized. Without a comparison, the flag leaves the lock verification output unchanged.

Also verify the installed Codex native block before relying on it:

```powershell
python scripts/verify_codex_instructions.py --repository-root . --agents-path "$HOME\.agents"
```

Require `status: match` and exit 0. Exit 2 reports a missing, malformed or stale managed block; exit 1 reports unreadable inputs. The command reuses the shared setup comparison without requiring the setup-state commit or other clients to be current. It selects `--codex-home` when explicit, otherwise the active `CODEX_HOME`, then the installation's recorded Codex adapter home, then the native default. Pass the actual agents path. It preserves all files and reports an existing nonempty `AGENTS.override.md` as a warning because Codex may load that file instead. Skills matching alone never prove that native instructions are current.

Repair actual skill-source or installation drift with the existing tolerant setup, then repeat the fetch and all comparisons:

```powershell
.\setup\setup-local-agents.ps1 -Clients Codex -AllowUnrelatedLocalChanges -NoPause
```

For a customized installation, pass `-RepositoryUrl` from the verified checkout's `origin` and reuse its branch, repository path, agents path and native homes recorded in `<AgentsPath>\agent-context.setup-state.json` rather than reverting to defaults. Tolerant setup keeps protected installation inputs clean, preserves unrelated work, and permits only fast-forward updates. Its warning on a failed fetch or refused update does not prove current remote skills: the successful fetch and comparisons above remain required. Never regenerate the lock to hide drift. If verification or repair cannot complete, report the exact affected inputs and stop only work requiring unverified skills; continue independent authorized work. Read manifest-declared skills from the verified shared surface. System and third-party plugin skills remain outside this setup.

## Portable config

`-CodexConfigSync Enable` merges the keys in [`config.fragment.toml`](config.fragment.toml) into `<CodexHome>\config.toml`:

```powershell
.\setup\codex-local\setup-codex-agent-context.ps1 `
  -CodexConfigSync Enable
```

Only the keys in the fragment are managed, and the repository value wins. Each managed line ends with `# agent-context:managed`. Everything else stays as it is: the machine-specific `notify` key, the `[projects.*]` trust entries Codex writes, comments, ordering, BOM, and newline style. The first run adopts an unmarked line that already has the fragment's value and replaces a line with a different value; in both cases the marker replaces the line's trailing comment. Missing keys are inserted into their own table, and missing tables are appended at the end of the file. The file is backed up only when its bytes change. Invalid TOML, a duplicate key, a stray or malformed marker, or an edit that would change any other value stops setup before any change.

The portable subagent default uses `medium` reasoning effort; select a higher effort explicitly when the task needs it. This default reaches native configuration only when portable synchronization is enabled.

- `Enable` is the setup scripts' default when they select Codex. `Unchanged` keeps an already enabled fragment current.
- `Enable` merges the fragment.
- `Disable` removes the managed key lines and markers, under the Codex config rules of the shared contract.

### Stop hook

The same switch installs the `Stop` hook of [`hooks.fragment.json`](hooks.fragment.json) in `<CodexHome>\hooks.json`. The hook runs `finisher_check.py` at the end of each Codex turn, as the Claude `Stop` hook does, through [`run_optional_hook.py`](../../scripts/run_optional_hook.py): a checkout without the finisher check, such as the public projection, ends the turn. The check reads the Codex rollout through `codex_transcript.py`. A turn whose rollout is missing, unreadable or of an unknown format always ends (`--client codex`), and so does a subagent's turn.

The handler whose `statusMessage` is `Agent Context finisher check` is the managed entry. Setup and `Disable` change only that handler and keep every other hook. A `hooks.json` that holds more than that handler is backed up before it is rewritten. When the file is not valid JSON, setup skips only the hook with a warning, validation does not report the missing hook, and `Disable` stops before any change. Validation fails when the managed handler drifted.

Codex skips a new or changed hook until it is trusted. Setup records that trust itself through the `hooks/list` and `config/batchWrite` methods of [`codex app-server`](https://learn.chatgpt.com/docs/app-server.md), for the managed hook of this file only: it must come from `<CodexHome>\hooks.json`, carry the Agent Context status message and match a fragment event and command. Only when `codex` is not on `PATH` or refuses does setup warn you to trust it through `/hooks`. The recorded hash covers the hook definition, not the script it runs from the checkout.

Add only portable, declarative settings to the fragment: no secrets, tokens, absolute user paths, `notify`, or `[projects.*]` entries. `{{repositoryPath}}`, `{{agentsPath}}`, and `{{codexHome}}` are resolved from the installer parameters. The Claude session sync does not write `config.toml`; until a Codex setup run applies a changed fragment, it warns to rerun setup for Codex, as the shared contract in `../README.md` describes. Validation reports `codexConfigSyncEnabled` and fails when a managed key drifted or no longer matches the fragment, unless it names its clients without Codex, which only warns.

## Compatibility options

The existing entry point and options remain available:

```powershell
# Install from another checkout location
.\setup\codex-local\setup-codex-agent-context.ps1 `
  -RepositoryPath 'D:\AgentData\agent-context'

# Repair from an already current clean checkout
.\setup\codex-local\setup-codex-agent-context.ps1 `
  -SkipRepositoryUpdate

# Do not modify AGENTS.md
.\setup\codex-local\setup-codex-agent-context.ps1 `
  -SkipGlobalInstructions

# Back up unknown conflicting skill names before replacement
.\setup\codex-local\setup-codex-agent-context.ps1 `
  -ReplaceExistingSkills

# Force installer-managed mirrors instead of junctions
.\setup\codex-local\setup-codex-agent-context.ps1 `
  -SkillInstallMode Mirror
```

Strict setup requires an expected-origin, clean, selected-branch checkout. Codex freshness recovery uses `-AllowUnrelatedLocalChanges`, requiring clean protected installation inputs while preserving unrelated changes. Both modes permit only fast-forward updates and never reset, stash, discard, clean, rebase, force, publish, or rewrite history.

## Verification

The wrapper reports the exact repository commit and installed skill count after setup. Run the shared read-only validator directly for machine-readable evidence:

```powershell
.\setup\validate-local-agent-setup.ps1 -Clients Codex
```

Success requires every manifest-declared skill under `%USERPROFILE%\.agents\skills` to target or mirror the current `.agents\skills` source and expose an identical `SKILL.md`.
