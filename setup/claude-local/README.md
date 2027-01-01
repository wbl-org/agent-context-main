# Claude Agent Context setup

This directory is the thin Claude adapter for the shared setup contract in `../README.md`. It installs the shared `%USERPROFILE%\.agents\skills` surface and merges one managed bootstrap into the native Claude instruction file without replacing or relocating `.claude`. Client-owned settings stay untouched except for the opt-in managed session hook and portable settings keys.

## Install or update

From the repository root:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\setup\claude-local\setup-claude-agent-context.ps1
```

Default managed resources:

```text
%USERPROFILE%\agent-context
%USERPROFILE%\.agents\skills\<manifest skill>
%USERPROFILE%\.claude\CLAUDE.md
```

Setup changes only the client-qualified Agent Context block in `CLAUDE.md`. It preserves unrelated instruction text, native settings, projects, plugins, caches, history, and other `.claude` files except the two managed agent definitions described below. [`CLAUDE.fragment.md`](CLAUDE.fragment.md) is the checked-in install source for that block's Claude-specific text. Its marked shared block is generated from [`../shared/bootstrap-common.md`](../shared/bootstrap-common.md) with [`../../scripts/render_bootstrap_fragments.py`](../../scripts/render_bootstrap_fragments.py), as the adapter procedure describes. The fragment installs shared skills and the canonical scoped-instruction resolver, routing of development requests through `.agents/routing.json` to the owner skill (unprefixed repository-backed skills over `anthropic-skills:*` copies), and the code-index rule, which supersedes the conflicting rules that the `codegraph` and `graphify` installers write into `CLAUDE.md` (see the [benchmarks](https://github.com/wbl-org/agent-context-logs/blob/main/logs/Benchmarks/code-index/README.md)). No Claude-only preference file is currently required.

The bootstrap requests one fingerprinted instruction bundle. With `--brief`, the resolver saves its complete JSON beside the bundle and prints that path as `resolution`, so the file and on-demand lists stay out of the session context; use `--known <that path>` for later resolutions in the same execution only after reading its files; read the returned delta bundle. On-demand references remain mandatory when their triggers apply.

Recommended complete Claude installation (the runtime does not scan `%USERPROFILE%\.agents\skills`):

```powershell
.\setup\claude-local\setup-claude-agent-context.ps1 `
  -ClaudeNativeSkills Enable `
  -ClaudeSessionSync Enable
```

## Bounded review and test workers

Claude setup installs `ac-reviewer.md` and `ac-tester.md` from [`agents/`](agents/) into `<ClaudeHome>/agents`, independently of native skill discovery or the disabled skills plugin. Session sync reconciles missing or stale managed definitions; validation checks their exact installed content. Setup preserves unrelated agents and refuses to replace a conflicting or locally edited definition. The setup Python environment needs PyYAML to inspect agent identities. Setup and validation recursively reject duplicate reserved frontmatter names (including differently named files); ambiguous frontmatter or linked agent paths are rejected rather than guessed. Session sync stops on such a file too, by design: it cannot rule out a same-name definition, so it reports the conflict instead of skipping the file. Move conflicting files aside before retrying. The PowerShell and Python setups, the session sync and `validate-local-agent-setup.ps1` all install and check the same bytes (`agent_context_setup.py claude-agents preflight|install|check|sync`); validation fails while either definition is missing, stale or conflicting. Restart the session if definitions changed after discovery. Do not modify project agents automatically.

### Effective identity before dispatch

No supported record binds a session to the definition and turn limit of a file-installed agent (checked on Claude Code 2.1.355). So the installed `ac-reviewer` and `ac-tester` files are **never dispatched**, for real work or as a probe. Dispatch uses the types the [`bounded-roles` mod](../../claude-mods/README.md#bounded-roles) defines in the session itself, `bounded-roles:reviewer` and `bounded-roles:tester`: the mod refuses a definition it does not provide, a resume, a teammate, a workflow or a remote run, and marks an unfinished run `INCOMPLETE`. When those types are not listed (mod not installed or not loaded), independent reviews keep the item-6 subagent of [`review-workflows.md`](../../docs/review-workflows.md#review-independence-and-context-separation); never launch a file-installed role in their place.

Verified live on 2.1.355 with the mod: a shadowing `--agents` definition and `ac-reviewer` were refused, a review stopped at its turn limit (then 20) was delivered as `INCOMPLETE` and could not be resumed, the reviewer had only Read, Glob and Grep, and the tester ran the one approved command.

- **File checks**: `python <checkout>/setup/agent_context_setup.py verify-claude-agents --project-path <active-project-root> --claude-home <actual-Claude-home> [--add-dir <dir>]...` checks installed bytes and rejects same-name definitions in the managed, project/ancestor and added-directory scopes that files can reveal.
- **Optional diagnostics**: `--probe-role ac-reviewer --probe-role ac-tester --session-id <current Claude session id>` checks recorded runs of the file roles. It never authorizes their dispatch: `dispatchAllowed` stays false and `dispatchBlocker` says why.

### Bounded review handoff

When `bounded-roles:reviewer` is listed, a Claude parent delegates the independent assessment of `pr-reviewer` to it this way; otherwise this handoff does not apply and independent reviews use the item-6 subagent.

- The parent invokes `pr-reviewer`, resolves live target, exact base/head, applicable instructions, neutral review plan, task requirements, earlier feedback and test evidence; it materializes the complete bounded diff and any required evidence in read-only artifacts outside tracked files. Include the applicable review passes and verdict rubric. No author conclusions, proposed verdict or conversation in the brief.
- Dispatch `bounded-roles:reviewer` without `name`; never resume it. The fresh worker reads the artifacts and relevant source at the reviewed snapshot, evaluates every required pass, and returns the independent verdict, scorecard, findings, coverage and missing evidence. It cannot invoke the skill, shell, GitHub or Jira.
- The parent gathers missing evidence on request without suggesting findings, checks freshness before accepting the result and before publication, and starts a fresh worker if the head or material inputs changed. A missing, partial, turn-limited or stale result is incomplete, not approval; obtain a complete independent result or report blocked. When a range cannot be split into parts that each fit one bounded run, review it whole with a fresh item-6 subagent.
- **Large ranges.** One worker reviews the whole range first, since one verdict on the whole change catches problems between files. Only when that run comes back `INCOMPLETE` at its turn limit does the parent split the range:
  - it groups the files so that every file of the range is in exactly one group;
  - it sends each group to a fresh worker with the whole range's brief and diff. The brief names that worker's group and the places where the group meets the others (calls, inputs and outputs, documented contracts), and states that the worker's verdict covers only that scope.

  For `review_approval.py approve`, which takes one verdict file, the parent writes a combined file:
  - It names the reviewed base..head and every commit of the range.
  - For each group, it lists the files and that worker's verdict and findings, unchanged. Blocking findings from any run on this head stay in the file, including those in the partial output of an `INCOMPLETE` report.
  - Its first line is `VERDICT: APPROVE` only when every group returned `VERDICT: APPROVE` on the current head, the groups cover every file of the range, and no run on this head listed a blocking finding. Otherwise its first line is `VERDICT: REQUEST_CHANGES`, and `approve` refuses it.
  - Only a group that returned `INCOMPLETE` or nothing may go to a fresh worker on a narrower group.
  - A `REQUEST_CHANGES` blocks until the change is fixed and reviewed again on the new head. Another worker on the same head never replaces it.

  An `INCOMPLETE` report never counts as an approval, alone or combined. Preserve the worker's verdict and findings unchanged; the parent performs the skill's publication, labels and reporting, without substituting its own assessment.
- For the Agent Context pre-push gate, the parent saves the [independent brief](../../templates/development/independent-review-brief.md) with `--output` outside the checkout, whose listed patch files are the diff artifact (each commit, the combined diff of each merge, the whole change), materializes neutral check outputs, obtains any additional checks requested by the reviewer, and records the complete independent verdict only after checking the range is unchanged. Full-tier review uses the session's model. Never record approval for partial or missing evidence; the fallback above for a range that cannot be split applies here too. Other runtimes and unrestricted independent contexts retain their existing workflow.

`bounded-roles:reviewer` has Read, Glob and Grep, with a hard limit of 50 turns. The limit was measured on 252 complete reviews by unbounded local subagents: 73% finished within 20 model steps, 91% within 50, with a 90th percentile of 46. `bounded-roles:tester` adds Bash for the parent's approved existing test commands (30 turns). Both default to Sonnet and medium effort. Bash can modify files, so the tester is not a filesystem sandbox: permission rules and the test-only contract still apply. The parent provides the exact review diff artifact or test workspace and commands, checks partial results and owns fixes and publication. Do not resume a worker whose report starts with `INCOMPLETE:`. See [Claude subagents](https://code.claude.com/docs/en/sub-agents).

## Skill catalog and tool discovery

Claude loads skill names/descriptions before the full instructions. Keep descriptions concise while preserving trigger intent and scope boundaries; load procedural references only when their workflow needs them. Setting `disable-model-invocation` hides a skill from automatic selection, so it is not a general catalog optimization. Side-effect skills keep model invocation too, because delegated workflows and scheduled tasks call them through the Skill tool (decision 11). See the [official skill invocation rules](https://code.claude.com/docs/en/skills#control-who-invokes-a-skill).

MCP tool search and skill metadata are separate surfaces. Tool-search defaults/fallbacks depend on the active Claude version, model and gateway; denying `ToolSearch` loads MCP tools upfront. Consult the [current MCP documentation](https://code.claude.com/docs/en/mcp#scale-with-mcp-tool-search) before changing a native control. The [phase E assessment](https://github.com/wbl-org/agent-context-logs/blob/main/logs/Audits/instruction-context-budget/phase-e-assessment.md) changes no catalog budget, invocation visibility or server configuration; existing native/repository-scoped discovery bridges retain their installation choices.

## Cache reuse and task boundaries

Use the shared [native cache and task-boundary guidance](../../docs/runtime-context-reuse.md) to choose relevant continuations or native compaction and to separate ordinary input, cache reads/writes, cost and plan usage. Native commands and counters depend on the installed version; API cache options are not native settings. This documentation preserves existing synchronization choices and establishes no measured saving.

## Native Claude skill discovery

Do not create a second independently maintained skill copy. For Claude Code on Windows, use the native discovery bridge because the client does not scan `%USERPROFILE%\.agents\skills`. Enable it explicitly:

```powershell
.\setup\claude-local\setup-claude-agent-context.ps1 `
  -ClaudeNativeSkills Enable
```

This creates one junction or installer-managed mirror per selected global skill under `%USERPROFILE%\.claude\skills` (always mirrors while a route effort is projected; see below). Every entry still points to or is reconciled from the same repository `.agents\skills` source.

- `Unchanged` is the default. It does not create a bridge, but keeps a previously enabled managed bridge current.
- `Enable` installs and reconciles the bridge.
- `Disable` removes exact managed links and unchanged managed mirrors. Modified or ambiguous entries are backed up or preserved.

Unknown Claude-native skill names are not touched. A name conflict blocks setup unless `-ReplaceExistingSkills` explicitly authorizes a backup, kept outside the skill root in `<ClaudeHome>\.agent-context-skill-backups`, before replacement.

### Route effort

Each route in [`../../.agents/routing.json`](../../.agents/routing.json) declares a `claudeEffort` for its owner, and the registry also defines `skillEfforts` for every non-route skill, including repository-scoped skills. Setup writes the selected value as an `effort` frontmatter key into the Claude-native copy of each skill, so Claude Code uses that effort while the skill is active. `skillModels` gives some skills a model alias (`haiku`, `sonnet` or `opus`; today `opus` for `task-delivery-controller`, `bug-fixer` and `task-resolver`), which setup writes as a `model` key right after the effort line; Claude Code and the model-router mod then use that model while the skill is active. The session model setting does not change. The whole native surface then uses installer-managed mirrors, which setup and the session sync refresh, so enable `-ClaudeSessionSync` to keep them current. To return to plain copies and let `/effort` decide:

```powershell
.\setup\claude-local\setup-claude-agent-context.ps1 `
  -ClaudeSkillEffort Disable
```

`Enable` restores the projection; `Unchanged` (the default) keeps the last explicit choice and enables it on first use.

### Repository skills

Skills declared for one application repository (`.agents/skills/repositories/<owner>__<repository>/`) need not appear in every session. Name the checkouts of that repository and setup installs those skills only there, as installer-managed mirrors in `<checkout>\.claude\skills` hidden by the checkout's `.git\info\exclude`:

```powershell
.\setup\claude-local\setup-claude-agent-context.ps1 `
  -ClaudeRepositoryCheckouts 'C:\src\App;D:\work\App'
```

The list is recorded, so later runs and the session sync keep it; pass `''` to clear it (`';'` under `powershell -File` or from `cmd`). A linked worktree is skipped with a warning, since it shares the exclude file of its main work tree. A skill whose name the checkout already tracks stays in `%USERPROFILE%\.claude\skills` only if its exact repository scope is explicitly opted in through local `agentcontext.globalSkillScope`; otherwise it is omitted from global discovery. Desktop worktree sessions see the mirrors through the main checkout; a CLI session inside a linked worktree does not. The full rules are in `../README.md`.

After enablement, every shared setup run keeps this managed surface current even when another wrapper selects only Codex or Copilot. The subset controls client instruction changes; it does not allow a previously enabled manifest-backed skill surface to drift.

## Automatic session sync

`-ClaudeSessionSync Enable` adds one managed SessionStart hook to `<ClaudeHome>\settings.json`, running [`sync-claude-skills.ps1`](sync-claude-skills.ps1) on session startup, resume and compaction with this installation's repository URL, branch, agents path, and Claude home. The hook attempts a fetch at most every 10 minutes and fast-forwards the checkout. It reconciles the shared and Claude-native surfaces only when an installed input changed; log- or doc-only commits just update the recorded commit. It then compares the claude.ai copies. Unrelated local changes in the checkout do not block it; changes to skill sources, manifests, the routing registry, the Claude fragment, or an enabled settings fragment do. While an enabled Codex config lags a changed Codex fragment, a sync that reconciles updates the Claude surfaces and warns to rerun setup for Codex until a setup run that selects Codex applies the fragment (details). Its result is in `%USERPROFILE%\.agents\agent-context.skill-sync-report.json`, and Claude is told only about changes, blocks, and new findings. It neither reports nor starts the repository checks, which the Check and Test Agent Context workflows run on every push (details). On compaction and resume, it also adds the delivery resume line of [`scripts/delivery_resume_hook.py`](../../scripts/delivery_resume_hook.py); a compaction skips the sync and adds the brief that the fragment's `PreCompact` hook ([`compaction_brief.py`](../../scripts/compaction_brief.py) `save`) saved for that session. `Disable` removes only the managed hook entry. The shared contract is in `../README.md`.

Run the sync manually at any time:

```powershell
.\setup\claude-local\sync-claude-skills.ps1 -Always
```

The bootstrap fragment makes Claude repair installed skills that are not current instead of only reporting them: when the report is `blocked`, or the session pushed a change to skills, a manifest, the routing registry, or a Claude fragment, Claude runs the setup and validator below before relying on an affected skill, and tells the user the cause when setup still fails. Outdated claude.ai copies stay reported to the user.

A rerun of the Claude or Codex setup is never a user action: the `Stop` hook (`finisher_check.py`, when the checkout has it) launches those setups itself, detached, when the turn may end, each followed by its validator, for a recorded client whose installed inputs changed since its last successful setup (a failed setup stays due: the hook launches it again after 30 minutes, or at once for a newer commit; when the machine cannot start Git or the setup, the hook launches nothing, says so in a message and tries again at the next end of turn), logging each launch to its own `agent-context-finisher\setups-<UTC time>-<id>.log` in the system temp folder. On Windows the hook creates the process through WMI, outside the client's job, so the setup outlives the session; when WMI cannot create it, the setup starts as a child process of the hook, and the log's `Setup launch started` line says `outside the session job: False`. A log without a `Setup launch ended` line belongs to a launch that still runs or that something ended. So a final report lists such a rerun under `Non applicable`.

```powershell
.\setup\claude-local\setup-claude-agent-context.ps1 -AllowUnrelatedLocalChanges -NoPause
.\setup\validate-local-agent-setup.ps1 -Clients Claude -AllowUnrelatedLocalChanges
```

## Portable settings

`-ClaudeSettingsSync Enable`, the default of this script and of `setup-local-agents.ps1` when it selects Claude, merges the keys in [`settings.fragment.json`](settings.fragment.json) into `<ClaudeHome>\settings.json` without moving or replacing `.claude`:

```powershell
.\setup\claude-local\setup-claude-agent-context.ps1
```

The fragment also cuts what every session loads: it turns off the `agent-context` skills plugin, whose `agent-context:*` listing duplicates the skills setup installs under their bare names, denies the `codegraph` MCP server, whose `codegraph` shell command stays available, and caps a shell result at 16000 characters through `BASH_MAX_OUTPUT_LENGTH`. Its auto-compact window of 300000 tokens is also set through `CLAUDE_CODE_AUTO_COMPACT_WINDOW`, which outranks every saved value: `/autocompact` and the `/config` "Auto-compact window" row save a per-model `modelSettings.<model>.autoCompactWindow`, which wins over the top-level `autoCompactWindow` in the same file ([settings reference](https://code.claude.com/docs/en/settings-reference)), so the top-level key alone never applied once those were saved; the weekly local drift check reports such per-model keys as `settings-shadowed`, and its run removes them to keep one source, which changes no behavior while the variable is set. The `deniedMcpServers` entries for `computer-use` and `claude-in-chrome` act on CLI sessions, and the desktop app still offered its own two tool sets; `permissions.deny` therefore also lists `mcp__computer-use`, `mcp__claude-in-chrome` and `mcp__codegraph`, which a deny rule enforces on every client and which wins over an `allow` rule of an installed settings file (`mcp__codegraph__*`). `permissions.deny` is owned as a whole, so a deny rule added by hand to that array is replaced.

The fragment also registers the checkout as the `agent-context` folder marketplace (`extraKnownMarketplaces`, the entry that [`claude_mods.py install`](../../claude-mods/README.md#install) writes too) and enables its `shell-guard` mod, which Claude Code then loads from `claude-mods/shell-guard` at its next start. A marketplace of that name registered from another source, or holding keys the fragment does not declare (such as `autoUpdate`), is replaced whole, and the mod turned off by hand is turned back on unless the whole settings sync is off (`-ClaudeSettingsSync Disable`). The other mods still need `install`, and again after `Disable`, which also removes the unchanged marketplace entry.

It also enables the experimental agent teams of the Claude Code CLI through `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS` (when to use them); while they are enabled, a subagent given a `name` becomes a teammate. The fragment's `teammateMode` `auto` (the default is `in-process`) opens teammates in split panes inside tmux; on Windows, [`install-agent-teams-prereqs.ps1`](install-agent-teams-prereqs.ps1) installs MSYS2 tmux (with pacman, MSYS2 itself being a prerequisite) and, when missing, the native CLI (Anthropic's remote installer, run only when `-ClaudeInstallerSha256` matches the script you read, else the script prints its hash; it may add `%USERPROFILE%\.local\bin` to the user PATH), `-CheckOnly` only reports, and it prints the command that starts the CLI inside tmux. While the settings sync is enabled, validation warns on Windows when either is missing; teammates still run in-process then. Signing in to the CLI stays with the user.

Its `hooks.PreCompact` entry runs [`compaction_brief.py`](../../scripts/compaction_brief.py) `save` before every compaction (30 s limit, always exit 0, so a compaction is never blocked). Its `hooks.PreToolUse` entry runs `plan_guard.py`, when the checkout has it (the public projection does not), before every edit and shell call and refuses a source edit, a `git commit` or a `git push` of a governed mutation run that has no implementation plan yet; any error lets the call proceed (details).

Only the keys in the fragment are managed, and the repository value wins. Objects merge recursively, while scalars, arrays (such as `deniedMcpServers`) and each `extraKnownMarketplaces` entry are owned as a whole. Every other setting, hook, and permission stays user-owned, and the file's BOM, newline style, indent, and key order are preserved. The file is backed up only when its bytes change, and invalid JSON stops setup before any change.

- `Enable` is the default. It merges the fragment.
- `Unchanged` keeps the recorded choice. An enabled fragment stays current on every run that selects Claude, including any session sync that reconciles the Claude surfaces, such as after the fragment changes.
- `Disable` removes the managed keys that still hold the value setup recorded for them. A value you changed since is kept and reported as a warning. Because the default is `Enable`, a later run without the switch turns the sync back on; pass `-ClaudeSettingsSync Disable` or `Unchanged` on every run to keep it off.

Add only portable, declarative settings to the fragment: no secrets, tokens, absolute user paths, or machine-specific values. It must not manage `hooks.SessionStart`, which `-ClaudeSessionSync` owns. `{{repositoryPath}}`, `{{agentsPath}}`, and `{{claudeHome}}` are resolved from the installer parameters. Validation reports `claudeSettingsSyncEnabled` and fails when a managed key drifted or no longer matches the fragment. The shared contract is in `../README.md`.

## Next handoff Playwright

Every setup run that selects Claude installs `playwright-core` at the exact version pinned in [`next_playwright.py`](../shared/agent_context_setup/next_playwright.py) into `<AgentsPath>\<skill>\playwright`, with `npm install --ignore-scripts`, when exactly one skill of the checkout ships `scripts/next-task.mjs` (`<skill>` is that skill's folder name); with none the step is skipped, with several setup warns and installs nothing. A rerun with that version already there runs no npm, and the session-start sync never runs it (its hook time limit leaves no room for a download): it only warns until a setup run installs the package. A setup run gives npm 180 seconds: a timed-out npm is stopped with its child processes, and setup warns and goes on; Ctrl+C stops the same tree and ends setup. `next-task.mjs` finds the package there without `NEXT_PLAYWRIGHT_MODULE`, after a Playwright of its own folder, the working folder or the global npm folder, and drives the Chrome or Edge already installed, so no browser is downloaded; it moves on to the next browser only when one is not installed, never after another launch failure such as a profile in use. A missing npm or a failed install is a warning, and setup goes on.

Validation warns when that Playwright is missing (a `playwright`, `@playwright/test` or `playwright-core` package in the global npm folder, or the folder `NEXT_PLAYWRIGHT_MODULE` names, also satisfies it, since `next-task.mjs` loads those too) or when the Next sign-in profile (`<AgentsPath>\<skill>\profile`, or `NEXT_PROFILE_DIR`) is missing or empty. Setup never opens the sign-in: run `node scripts/next-task.mjs login` once yourself from the skill folder. The script looks only under `~\.agents`, so an installation with another `-AgentsPath` must set `NEXT_PLAYWRIGHT_MODULE` and `NEXT_PROFILE_DIR`.

## Scheduled tasks

The recurring Claude desktop scheduled tasks that work on a repository are versioned in that repository under `.agents/scheduled-tasks/<id>/`; [`../../.agents/scheduled-tasks/README.md`](../../.agents/scheduled-tasks/README.md) defines the format and lists the Agent Context tasks. Every setup run that selects Claude, and every session sync, installs the tasks of the Agent Context checkout and of each checkout recorded with `-ClaudeRepositoryCheckouts`, whether or not the native skill bridge is enabled. A directory without `task.json` is a prompt that only a hosted workflow runs: it is never installed, and one installed earlier is removed like a task no longer declared:

```powershell
.\setup\claude-local\setup-claude-agent-context.ps1 `
  -ClaudeRepositoryCheckouts 'C:\src\agent-context-ui;C:\src\example-e2e'
```

- Setup renders each prompt into `<ClaudeHome>\scheduled-tasks\<id>\SKILL.md`, the file the desktop app reads at each run, and records it in `%USERPROFILE%\.agents\agent-context.scheduled-tasks.json`. The repository wins: a prompt that differs is replaced, after a `SKILL.md.backup-<UTC timestamp>` when setup did not write it (a task created by hand under the same id, or a local edit). A task no longer declared loses its prompt while setup still owns it unchanged; a prompt edited since is kept with a warning.
- The desktop app keeps the schedule, folder, worktree choice, and enabled state outside `SKILL.md` and changes them only through its form or its `scheduled-tasks` MCP tools ([official documentation](https://code.claude.com/docs/en/desktop-scheduled-tasks#manage-scheduled-tasks)), so setup never writes them. A task whose definition changed since its last confirmed registration stays pending: the session sync tells Claude, at every session start, to register or update it with those tools (cron, enabled state, folder, worktree, prompt) and then to confirm, or to pause a retired task, until it is confirmed. The app refuses to create a task whose folder already exists and only updates the tasks it lists, so a task that setup installed but the app does not list is registered after `claude_scheduled_tasks.py release --agents-path <agents> --task <id>`: it moves setup's folder, backups included, to `<agents>\agent-context.scheduled-task-releases\<id>-<UTC timestamp>` and prints the description, cron, state, and prompt to create the task with; the next sync restores the exact prompt without a backup. The tools cannot set the folder or the worktree choice: the user sets them in the task's **Edit** form. A change to the prompt alone needs no new registration: the app reads the installed `SKILL.md` at the next run. A session started by a scheduled task run, or one without these tools, leaves the registration to an interactive desktop session and does not report it as open work. An application checkout whose `origin` cannot be read keeps its installed tasks unchanged until it can.
- Confirm a registration, a deliberate skip on this machine, or a retirement with:

```powershell
python .\setup\claude-local\claude_scheduled_tasks.py confirm --agents-path "$HOME\.agents" --task <id> --outcome registered
```

  `--outcome skipped` stops the reminder for a task the user does not want here until its definition changes; `--outcome retired` closes the reminder for a task no longer declared.
- An invalid definition in the Agent Context checkout stops setup before any change; one in an application checkout is a warning that skips only that task, and its installed prompt stays. A task whose `repository` is not its checkout's `origin` (a fork, a mirror, or a copy) is skipped with a warning in every checkout. A task id declared twice is refused: an error when the Agent Context checkout declares one of the copies, else a warning. A Git failure while reading a checkout's `origin` is retried once and its message is reported; when it repeats on the Agent Context checkout, the session sync only warns and keeps the installed tasks, while setup stops. A missing `origin` there is always an error.
- Validation (`claudeScheduledTasks`) fails when an installed prompt is missing or differs from its definition, or when the ownership record is stale, and lists the pending registrations without failing on them.

[`claude_scheduled_tasks.py`](claude_scheduled_tasks.py) implements this for the PowerShell setup, its validator, and the session sync; the Python setup core imports the same module.

## claude.ai copies

Skills uploaded to claude.ai sync into the desktop app as `anthropic-skills:<name>`. No official API updates them, so the sync writes one upload-ready archive per outdated copy that is still turned on to `%USERPROFILE%\.agents\claude-ai-upload\<skill>.zip`. Upload those archives in claude.ai (Settings > Capabilities > Skills), or turn the copies off there; the next session then removes the archives. Enabled repository-scoped copies are reported as requiring manual disablement or removal, never packaged. Skills absent from claude.ai or turned off there are not packaged, because the native bridge already provides them and a duplicate only enlarges the skill listing of every session. [`claude_skill_sync.py`](claude_skill_sync.py) owns this comparison and the settings-hook merge:

```powershell
python .\setup\claude-local\claude_skill_sync.py claude-ai-report `
  --repository-root . `
  --output-dir "$HOME\.agents\claude-ai-upload"
```

## Skill archives

Per-skill archives remain an explicit installable export format for ChatGPT skill imports. They are not an instruction source for a local agent, which uses the verified checkout and installed skill mirror.

- After a sync without errors, the session sync keeps one `<skill>.zip` per selected global skill (core plus exact local `agentcontext.globalSkillScope` opt-ins) current in the checkout's `.agents\skills-upload` folder, which Git ignores. skill-updater's `package_skills.py` keeps every archive that still matches its skill, validates and repackages the others, and deletes the archive of a skill no longer selected unless that file is in use, along with the staging files an interrupted run left behind; it never touches other files in the folder.
- A session start never waits for this step: the sync starts the packaging as a detached process, bounded at 600 seconds, and the next session sync reads its summary from `%USERPROFILE%\.agents\agent-context.skills-upload-result.json`, reports it as `skillsUpload` in the sync report, and removes it.
- The summary names the commit it was packaged for (`head`): `skillsUpload.status` is `current` or `packaged` only when that is the commit the sync records. The summary must also match the current selected catalog; otherwise it is `started`. Revoking an opt-in reconciles obsolete archives on the next packaging run; unreadable or locked candidates are preserved and reported for retry. Do not import a candidate that could not be inspected or removed. Removing local ZIP archives does not remove previously imported ChatGPT skills: review and manually remove scoped copies imported under the former full-manifest default or after revoking an explicit opt-in.
- Only the packagings the session sync starts exclude each other, through a lock beside the result file: a second one ends `running` without doing anything. A run you start yourself takes no lock and can work at the same time as a background one: each archive is still replaced whole, and a packaging that fails because of it is retried by the next session.
- Repackaged archives are reported as an action, so the next session tells you which ones to import in ChatGPT. A failed packaging is a warning that never blocks the sync: the next session retries it, and until another summary arrives the following syncs keep that warning and record its error as `skillsUpload.lastError`, so an unchanged failure is announced once. After a timeout, the archives already written stay.
- `-SkipSkillsUpload` (or `--skip-skills-upload` for `agent_context_setup.py sync`) turns this step off.

The same step runs on its own, as the Script Launcher `skills:export` task does, with:

```powershell
python .\setup\claude-local\claude_skill_sync.py skills-upload `
  --repository-root . `
  --output-dir .\.agents\skills-upload `
  --timeout 0 `
  --fail-on-error
```

Without `--timeout`, packaging stops after 90 seconds, which can leave an empty or mostly stale folder partly packaged; `--timeout <seconds>` sets another limit and `0` removes it. The command prints its JSON summary and exits 0 whatever its `status`; `--result-file <path>`, which the session sync passes, also writes the summary to that file, with the commit `--head <sha>` names; `--fail-on-error` makes it exit 1 when the `status` is `failed` or `unavailable`.

## Other options

```powershell
# Repair from an already current clean checkout
.\setup\claude-local\setup-claude-agent-context.ps1 `
  -SkipRepositoryUpdate

# Install managed mirrors on filesystems without junction support
.\setup\claude-local\setup-claude-agent-context.ps1 `
  -SkillInstallMode Mirror

# Repair skills without changing CLAUDE.md
.\setup\claude-local\setup-claude-agent-context.ps1 `
  -SkipClientInstructions

# Install or repair while unrelated checkout paths (logs, plans, docs) have local changes
.\setup\claude-local\setup-claude-agent-context.ps1 `
  -AllowUnrelatedLocalChanges
```

The shared installer requires an expected-origin, clean, selected-branch checkout and permits only fast-forward updates. The session sync relaxes only the clean-tree rule, to the protected installation inputs. It never replaces the native directory, and it keeps the non-destructive rule of Repository safety.

## Verification

The wrapper reports the exact repository commit and shared installed-skill count. Run the deterministic validator directly when machine-readable evidence is needed:

```powershell
.\setup\validate-local-agent-setup.ps1 -Clients Claude
```

When the native bridge is enabled, validation checks it separately without inflating the top-level shared `installedSkillCount`. When the session sync is enabled, validation also requires the exact managed hook in `settings.json` (`claudeSessionSyncEnabled`), and when the settings fragment is enabled it requires every managed key at its fragment value (`claudeSettingsSyncEnabled`).
