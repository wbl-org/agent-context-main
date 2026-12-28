# Claude Code mods

Each folder here is one Claude Code mod: a plugin with a hooks module, written with Claude Code's built-in `plugin-authoring` skill. `../.claude-plugin/marketplace.json` lists every mod and makes this repository the `agent-context` marketplace. Each entry's `source` is the mod's folder, `./claude-mods/<mod>`, except for a mod that moved to its own GitHub repository: its entry names that repository instead.

Where an organization seats a managed plugin that continues an event past the `user` tier (`next.to`), every mod hook on that event is skipped; the managed `cc-plugin-sec-default` does so for `classic.SessionStart`, `classic.Stop` and `skill.prompt`. Behavior that must run on a classic event therefore belongs in a Claude settings hook that setup manages, which runs beneath that plugin: the `Stop` hook of [`../setup/claude-local/settings.fragment.json`](../setup/claude-local/settings.fragment.json) runs `finisher_check.py` when the checkout has it (formerly the `finisher` mod), the `PreCompact` hook runs [`compaction_brief.py`](../scripts/compaction_brief.py) `save` and the SessionStart sync hook gives that brief back after a compaction, and prints shell-guard's lesson. `skill.prompt` has no settings-hook equivalent, so a mod reads the skill from the Skill `tool.call` or a typed command's `prompt.submit` instead.

| Mod | What it does |
| --- | --- |
| [`ac-health`](ac-health/) | `/ac-health` opens a pane with the Agent Context health: the skill-sync status, whether GitHub Actions jobs start and which workflows are disabled, how far `main` is ahead of the latest release, the instruction budget, the gate processes running on the machine, the live session leases, the mods Claude Code does not load as published, the age of the last full check, the out-of-date repository contexts, the open follow-ups, how often each shell-guard rule fired, and the delivery scorecard of the last 30 days. Read-only. |
| [`agent-model-guard`](agent-model-guard/) | Refuses an Agent tool call that names no `model` or no `effort`, so a subagent never silently inherits the session's model: the Subagents rule of the Claude `CLAUDE.md`, enforced. A fork and a subagent type whose definition fixes both (`bounded-roles:reviewer` and `bounded-roles:tester`) pass, and any failure of the guard lets the call run. |
| [`bounded-roles`](bounded-roles/) | Provides the bounded review and test agents, `bounded-roles:reviewer` and `bounded-roles:tester`, with a fixed tool list and turn limit, refuses any substitute definition, and marks the report of an unfinished run `INCOMPLETE`. |
| [`script-launcher`](script-launcher/) | Lists the important scripts of the session's project (dev servers, tasks, deploys) as buttons in a pane and as `/run <name>`. Each script runs in its own Terminal tab, in the session's folder, and a script that is not curated in the catalog asks for a confirmation first. |
| [`shell-guard`](shell-guard/) | Guards Bash and PowerShell commands against the shell pitfalls documented in [`common-problems/`](../common-problems/): runs the corrected command when the fix keeps its meaning, otherwise refuses it with the entry and the fix, and writes the most frequent pitfalls to `~/.agents/shell-guard.lesson.txt`, which the Agent Context SessionStart settings hook gives each new session and the mod appends to each new subagent's prompt, and its counts per pitfall to `~/.agents/shell-guard.counts.json` for `ac-health`. A `# shell-guard: allow` comment lets one command through. |
| `target-router` | Routes a prompt that is only a pull request, GitHub issue or Jira URL: [`route_target.py`](../scripts/route_target.py) reads the target's state once and adds the ordered owner skills to the prompt, or the prompt is refused when another live session holds that pull request. Any other prompt passes with no process started. |

## ac-health

`/ac-health` opens the Agent Context health pane and runs `python scripts/agent_context_health.py --json` once; ↻ runs it again. The script runs from the checkout that `~/.agents/agent-context.setup-state.json` records, or from the nearest folder at or above the session's that holds it when that folder is a Git worktree of the recorded checkout, so a worktree uses its own version; another clone above the session never runs. Without a recorded checkout holding the script, nothing runs. Each row is one check, `✓` ok, `!` warning, `✗` error, `?` not checked, with the details to look at: why a check failed or could not run, the sync errors, why GitHub refused to start the jobs, the running gate processes, the failed steps and log of a last full check in error, each repository context with errors or warnings and the age of its snapshot, the open follow-ups, the shell-guard rules that fired most, most frequent first, the skills with the most runs in the delivery scorecard (`python scripts/delivery_scorecard.py`), each mod that is not loaded as published with the command that fixes it, and the live session leases. The script reads GitHub with `gh api` GET calls and the evidence store through a read-only synchronization, and writes nothing; other tools read the same `--json` output. Follow-ups are the `followUps` and `closesFollowUps` of the run records, listed by `python scripts/development_followups.py`.

## bounded-roles

Claude Code tells a session neither which file defined an agent nor its turn limit, so the `ac-reviewer` and `ac-tester` files setup installs cannot be trusted to be what runs. The mod defines both roles itself (`$.agent.register`), from the same text as those files (a test compares them):

| Type | Tools | Turns |
| --- | --- | --- |
| `bounded-roles:reviewer` | Read, Glob, Grep | 50 |
| `bounded-roles:tester` | Read, Glob, Grep, Bash | 30 |

- **Provenance**: the engine names the plugin that provides each spawned type. A same-named definition from `--agents`, a file or another plugin is refused.
- **Limits**: a resume, which would start a new turn count, a teammate, which has none, and a workflow or remote run, whose report the engine never shows the mod, are refused.
- **Incomplete runs**: a report cut at the turn limit, failed, stopped or empty starts with `INCOMPLETE:`, so it is never a review verdict.
- `ac-reviewer` and `ac-tester` are refused with the bound type to use.
- **Reviewer limit**: the limit was set from measured reviews, so that one reviewer fits most full-tier ranges. A range that still hits it is split as the [large-range rule](../setup/claude-local/README.md#bounded-review-handoff) says.

Both default to Sonnet at medium effort, so [`agent-model-guard`](#agent-model-guard) asks for neither; the parent's `model` argument overrides the model. The tester's Bash can modify files, so it is not a filesystem sandbox: permission rules still apply. Without the mod, the two types do not exist and reviews use the item-6 subagent of [`docs/review-workflows.md`](../docs/review-workflows.md). The mod's hooks run in the user tier: a managed plugin that skips them also leaves the types unregistered.

**Install alone:** `claude plugin install bounded-roles@agent-context --scope user`, once the `agent-context` marketplace points at the checkout (`claude_mods.py install --dry-run` of [`mod-publisher`](../.agents/skills/mod-publisher/SKILL.md) reports it `current`); `install` itself would add every other planned mod too. The Claude sessions that T3 Code runs load user-scope plugins, so this install covers them. The types register when a session starts: a session already open at the install was observed to list them after it resumed, and a new session lists them at start. A new T3 Code Claude session on 2026-12-23 listed both types with the tools above; the reviewer had no shell or write tool, the tester stopped after 30 tool calls with an `INCOMPLETE:` report, and a remote run was refused (#304).

## agent-model-guard

A `tool.call` hook on the Agent tool (the call that starts a subagent; Claude Code's `PreToolUse` on `Agent`). The rule "always pass `model` and `effort`" lived only as text in the Claude `CLAUDE.md`, and a subagent started without a model runs on the session's, the most expensive one.

- A call without a non-blank `model` or `effort` is refused. The refusal names what is missing and the sizing rule, and the model retries the same call with them.
- A fork (`subagent_type: "fork"`) passes: it runs on the parent's model and effort by design.
- A subagent type whose definition fixes a setting needs not name it, and an explicit `model` would even override the definition. The guard reads `<session folder>/.claude/agents/<type>.md`, then `~/.claude/agents/<type>.md`, and counts the frontmatter's `model` (except `inherit`) and `effort`. An unreadable definition and a definition without the setting need the argument; a definition is found only under the file name `<type>.md` in those two folders, not by its frontmatter `name` or in a subfolder.
- For a type a mod registers (`$.agent.register`), the guard reads the definition as it is registered. `bounded-roles:reviewer` and `bounded-roles:tester` fix both, so they pass without arguments. When the call relied on that definition and the spawn is of another type or from another provider, the spawn is refused. Any other `<plugin>:<agent>` type needs both arguments: the guard has not read the definition of a plugin's `agents/*.md` file, or of a type registered before the guard itself was reloaded. Which types may run is not this mod's to decide: `bounded-roles` refuses `ac-reviewer` and `ac-tester`.
- The guard never blocks for its own error: a hook that fails lets the call run. A definition it cannot look up or read counts as none, so the call then needs both arguments. Subagents a mod starts with `$.agent.spawn` raise `agent.spawn`, not this call, and are not judged.
- `task-delivery-controller`'s subagents already name both, as the global rule says, so its delegation is unchanged.

## script-launcher

A button above the prompt, `▶ Scripts`, opens the Scripts pane. `/run` opens it too and lists the scripts in the transcript, and `/run <name>` starts one. The pane never opens by itself, except to ask for a confirmation the model's `run` tool needs. While a script runs, the button shows `● <name>`.

The pane lists the scripts of the session's checkout in three groups: Required setup (a step the person runs once per machine, shown first), Servers (long-running) and Tasks (one-shot). A script's ▶ button starts it, Stop stops it while it runs, and ⧉ copies the command with its folder. The folded All scripts section adds what the catalog does not list, with a filter: the `package.json` scripts, the `.ps1` and `.cmd` files at the root and in `scripts/`, the Python scripts of `scripts/` that have an `if __name__ == "__main__":` entry point (not the `test_*.py` modules), run as `python scripts/<file>.py`, and the `.ps1` files of `setup/` and its subfolders. A file that a catalog entry already runs, even with arguments, is not listed again.

Where the scripts come from:
- the catalog of the repository, in this mod: [`script-launcher/catalog/<owner>__<repo>.json`](script-launcher/catalog/), named after the lower-case GitHub `owner/repo` of the checkout's `origin`;
- the repository's own `.claude/scripts.json`, when it has one. Its entry replaces the catalog entry of the same name and always asks for confirmation. The pane shows the command of a repository entry, not its description.

Both files have the same format:

```json
{
  "scripts": [
    { "name": "dev", "command": "npm run dev", "kind": "server", "description": "Development servers" },
    { "name": "reset-dev", "command": "powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/reset-dev.ps1", "cwd": "example-app", "kind": "task", "confirm": true }
  ]
}
```

- `command`: one line of printable ASCII, typed into PowerShell. The Terminal tool refuses variable reads, pipes, parentheses, backticks, and comments: put anything longer in a script file.
- `cwd`: optional, relative to the checkout root.
- `kind`: `required` (a one-time setup step, shown first), `server`, or `task` (the default).
- `confirm: true`: for a deploy, an installer, a database script, or a reset. The pane then asks Run or Cancel before it starts the script. Every discovered script and every entry of `.claude/scripts.json` asks too, whatever it says: only the curated catalog can skip the confirmation.

A catalog of this mod can also set rules for the scripts discovery finds, next to its `scripts` list:

```json
"discovered": {
  "hide": ["scripts/publish_*.py"],
  "confirm": ["scripts/upstream_projection_contribution.py"]
}
```

Each pattern is matched against the discovered name, such as `scripts/tool.py` or the bare `package.json` script name `lint`, ignoring case: `*` and `?` stay within one folder, and `**` crosses folders. A hidden script is left out of the pane, `/run`, and the model's tools, and cannot be started by name. A script that matches `confirm` asks Run or Cancel before it starts. `hide` wins when both match. The repository's `.claude/scripts.json` cannot set these rules. The Agent Context catalog hides the scripts that only its workflows and hooks run.

Each script runs in a Terminal tab named after it, in the session's own folder. In a worktree, that is the worktree's root, never the main checkout, so per-worktree ports stay apart. Starting a script again closes its previous idle tab, and a script still running is not started twice. Without the desktop app's Terminal tool, the button copies the command with its folder instead.

The model reads the same list through the mod's `catalog` tool and can start a script through its `run` tool. A script with `confirm`, and any script that is not in the curated catalog, still waits for your Run in the pane: the `run` tool refuses it.

When another command already holds `/run` in a session, such as a skill named `run`, the mod registers `/scripts` instead, and the slash commands above become `/scripts` and `/scripts <name>`. When both names are taken, it registers no slash command: the button, the pane, and the model's tools remain.

## shell-guard

A `tool.call` hook reads each Bash and PowerShell command before it runs and checks it against the pitfalls of [`common-problems/`](../common-problems/).

- When every pitfall found has a fix that keeps the command's meaning (the `python3` alias, stderr merged into a JSON reader, Python output without `PYTHONIOENCODING`), the corrected command runs in its place and a toast names the entries.
- Otherwise the command is refused. The refusal names the entry and gives the corrected command, or the next Write/Read tool arguments when a shell rewrite would change meaning. The model runs the fix itself.
- An implicit text Read first checks the native tool permission decision and inspects file metadata only when the decision is already `allow`; other decisions and permission-check failures go to the native Read unchanged. For files of at least 8000 bytes, a bounded probe computes a page of at most 150 lines within an 8000-byte budget (including an allowance for line numbering). When more remains, the Read runs with that page as its `limit`, through the normal permission checks, and a note after the result tells the model that it is partial and gives the next `offset` and `limit`; a failed or denied Read gets no note. A single oversized line is refused with targeted recovery advice. The lesson teaches an explicit `limit` of 60 lines (`FIRST_READ_LINES`), fewer for wide lines, so that following it reads a chosen range. Prefix scans are capped at 8 MiB per call; beyond that cap the guard gives targeted recovery rather than scanning further or forwarding an unbounded Read. No offsets are cached. An explicit limit, `allow_large`, specialized PDF/image/notebook reads, and failed lookups pass unchanged. The note is written for the model: a script or mod that calls Read itself may get the page without it, so it must pass a `limit`. The byte budget is conservative, not an exact token count.
- The mod counts each entry that fires in its store. At session start it adds the most frequent entries to the context, so the model avoids them before its first command; `SEED`, `NOTICES` and `LESSON_SIZE` in `shell-guard/hooks/teach.ts` define the seeded counts, the notices and the number of entries.
- Its store is private to the mod, so at session start and after each counted finding it also writes the counts, without the seeds, to `~/.agents/shell-guard.counts.json`. `scripts/agent_context_health.py` reads that file into its `shellGuard` section, which `ac-health` shows.
- Claude Code's own background limit cannot be relied on to end the processes: on Windows with 2.1.355, a command reported as stopped at its limit could keep running, with or without this mod. The mod runs each background Bash command, the main session's and every subagent's, as `timeout -k 30 7200 bash -c '<command>'`, after any fix above: GNU `timeout`, which Git Bash ships, stops it and every process it started after 120 minutes. A command with its own `timeout` is capped too, and the shorter limit wins; a command already in the cap's own form with a limit from 1 to the configured one runs unchanged, so that a call re-issued after an auto mode refusal is the input that was reviewed. `SHELL_GUARD_BACKGROUND_TIMEOUT_S`, a positive whole number of seconds, changes the limit. Outside Windows the cap applies only where `timeout --version` succeeds. Permission rules do not look inside `bash -c`, so a `tool.check` hook also judges a capped command as the command it runs and keeps the stricter verdict: a deny rule on the inner command, such as the `neverAuthorized` force-push and `--no-verify` rules, still refuses it, a PreToolUse hook's deny or ask is never loosened, an allow rule on the inner command replaces only the engine's own ask about the opaque form, never an ask from a rule, hook, plugin or setting, and a check that fails refuses it. The inner `bash -c` is a new shell: it keeps exported variables but not the functions and aliases of the session's shell snapshot. A long-running server started in the background, such as an E2E dev server, stops after 120 minutes unless the variable is raised. A process that detaches itself (`nohup ... &`, `setsid`, `docker run -d`) escapes the cap.
- A background PowerShell command is refused, since Windows has no equivalent of GNU `timeout`: the refusal tells the model to run it through the Bash tool, which caps it, or in the foreground, where Claude Code stops it after at most 10 minutes.

The comment `# shell-guard: allow` lets one command through the pitfall checks unchanged, never past the background cap, and a guard that fails lets the command run.

| Pitfall | Applies | Entry |
| --- | --- | --- |
| `python3`, the Microsoft Store alias | Windows, without a real `python3` | `windows-python3-store-alias.md` |
| A file of 8000 bytes or more printed whole by `cat`, `type` or `Get-Content`, or `sed -n` ranges over 150 lines, alone in its pipeline and not redirected; an unreadable size lets the command run | everywhere `python` runs | `large-file-printed-through-a-shell.md` |
| `2>&1`, `\|&`, `&>` or `*>` sending stderr into output that a JSON reader parses (`jq`, `ConvertFrom-Json`, `json.load`, `JSON.parse`) or into a `.json` file | everywhere | `stderr-merged-into-json-output.md` |
| A Bash heredoc whose body is longer than 20 lines (advice only) | Windows | `agent-bash-tool-rejects-valid-heredoc.md` |
| Python output piped, redirected, or captured without `PYTHONIOENCODING` or `PYTHONUTF8` | Windows | `python-piped-output-cp1252.md` |
| The whole environment (`env`, `printenv`, `set`, `export -p`, `declare -x`, `Get-ChildItem Env:`) or a `.env` file printed into the context, alone or through `sort`, `head`, `Format-Table` and similar pass-through filters; names only, one named key, a captured or redirected dump and `.env.example`-style templates run | everywhere | `environment-dump-leaks-secrets.md` |
| `git worktree remove` of a worktree that holds a junction or symbolic link to a folder outside it, such as a `node_modules` that `scripts/link_worktree_dependencies.py` linked (refused with the `cmd //c rmdir` or `cmd /c rmdir` command of each folder link, then the removal to rerun; a walk that fails lets it run, and a walk that stops at its 7 s limit refuses with the links found so far and says the list may be incomplete, or lets it run when it found none; a worktree named by its folder name from the main checkout, or named by a relative path after a folder change it cannot follow (`cd`, `Set-Location`, `pushd`, `popd` and their aliases are followed), is not recognized) | Windows | `git-worktree-remove-follows-junction.md` |
| A foreground `sleep`, or a `sleep` followed by a poll (notice only: the client already refuses it, so the guard has no rule) | the Claude Code Bash tool | `claude-code-foreground-sleep-blocked.md` |

The hook reads the command's structure, so text in quotes, comments, and heredoc bodies never triggers a rule, and the marker counts only in a line comment. The `python3` rule refuses only when `where.exe` finds no `python3` outside `WindowsApps`, and the heredoc rule applies on Windows only, where its entry applies. At session start on Windows, the mod sets `PYTHONIOENCODING=utf-8` for the session's tools when it is unset, so the last rule fires when `PYTHONIOENCODING` is unset, empty or another encoding (for example after a mid-session `/reload-plugins`) and `PYTHONUTF8` is not `1`.

## target-router

A `prompt.submit` hook routes a prompt that is only a pull request, GitHub issue or Jira URL, blank space or angle brackets around it allowed.

- Any other prompt, a slash command, a hidden prompt, a message from another session or a scheduled task, and a plugin's prompt not sent as the person's words pass on with no process started: the test is a regular expression in the mod.
- For a bare URL it runs `python scripts/route_target.py --prompt-hook` with the prompt and the session id on its standard input, from the checkout that `~/.agents/agent-context.setup-state.json` records, or from a verified Git worktree of it that holds the script; without a recorded checkout nothing runs, and a clone opened in a session never overrides it.
- The script reads the target's state once (conflicts, failing checks, unresolved review threads, the review verdict, the Jira status and whether the latest test evidence names the head) and adds it to the prompt as context, with the ordered owner skills from [`../.agents/routing.json`](../.agents/routing.json). `task-delivery-controller` starts from that state.
- For a pull request, it takes the pull request's session lease for 30 minutes. When another live session holds that lease or the branch's, the prompt is dropped and the reason names the holder; see [`../docs/runtime-profiles/local-agent-leases.md`](../docs/runtime-profiles/local-agent-leases.md).
- A failed or slow script (60 seconds) passes the prompt on unchanged.

Codex and Copilot have no such hook: `task-delivery-controller` runs `python scripts/route_target.py <url>` itself.

## Install

Run this once per machine, from any checkout or worktree of this repository:

```powershell
python .agents/skills/mod-publisher/scripts/claude_mods.py install
```

The command registers the main checkout as a folder marketplace and installs each listed mod at the user scope. Claude Code then reads every installed mod from this folder in that checkout, except an external mod, which it installs from the GitHub repository its entry names. A commit that reaches the checkout reaches the mods after `/reload-plugins` in an open session, or in any new session. A mod added to the marketplace later needs `install` again.

The Claude local setup already registers the same marketplace and enables `shell-guard` through its [settings fragment](../setup/claude-local/README.md#portable-settings), so a machine with the setup loads that mod without `install`.

A machine without the checkout can install a frozen copy from GitHub in a terminal session: `/plugin install <mod> --marketplace wbl-org/agent-context`.

`install` leaves the `agent-context` skills plugin alone and reports it as `skipped`: a machine with the setup already has those skills, and the plugin would list each one twice.

## Plugin-only install

The marketplace also lists `agent-context`, a plugin whose source is the repository root: its `../.claude-plugin/plugin.json` exposes every skill of [`../.agents/skills/`](../.agents/skills/) and of each `repositories/<owner>__<repository>/` folder as `agent-context:<skill>`. Installing it adds only those skills, without the local setup. `wbl-org/agent-context` is private, so each user must be a collaborator of `wbl-org/agent-context` with Git credentials for GitHub (`gh auth login`, or a credential helper) before adding it:

```text
/plugin marketplace add wbl-org/agent-context
/plugin install agent-context@agent-context
```

Add any mod the same way, for example `/plugin install script-launcher@agent-context`. Background updates of a private marketplace need `GITHUB_TOKEN` (or `GH_TOKEN`) in the environment; otherwise `/plugin marketplace update agent-context` updates it by hand. `plugin.json` sets no `version`, so each commit of `main` is a new version of the plugin. Its skill descriptions add about 6,500 tokens to every session (`claude plugin details agent-context`).

A project's `.claude/settings.json` can preconfigure the marketplace, so Claude Code offers it to everyone who trusts that folder:

```json
{
  "extraKnownMarketplaces": {
    "agent-context": { "source": { "source": "github", "repo": "wbl-org/agent-context" } }
  },
  "enabledPlugins": { "agent-context@agent-context": true }
}
```

The plugin contains the skills only. The governed development workflows still read the Agent Context checkout through the bootstrap that the local setup writes (routing, instruction resolver, evidence store, permission profiles), so without that checkout only the self-contained skills work, such as the design, research, and test-planning ones, but not the mutation lifecycle. Never combine the plugin with that setup on one machine. Each new `repositories/<owner>__<repository>/` folder must be added to the `skills` list of `plugin.json`: `claude_mods.py check` fails until it is.

## Publish or change a mod

Use the [`mod-publisher`](../.agents/skills/mod-publisher/SKILL.md) skill. It covers:
- staging a mod from a session's mods folder;
- the checks (`claude plugin validate`, `claude plugin test`, the type check);
- publishing through the Agent Context lifecycle;
- copying a published mod back into a session's mods folder to edit it.

To see whether this machine loads the published mods, run `/ac-health` (its Claude Code mods row) or `claude_mods.py install --dry-run`. The version folder under `~/.claude/plugins/cache` is not evidence: when the marketplace is the local checkout, Claude Code reads each mod from `claude-mods/<mod>` there and `claude plugin list --json` shows it as `readFromFolder` with its `folderVersion`, whatever older version the cache keeps.

An external mod, one listed with a GitHub repository as its source, is changed and tested in its own repository: `stage` and `edit` refuse it.

Generated files are never published: Claude Code writes `tsconfig.json` and `.claude-plugin/types/` into a mod it loads from a watched folder, and [`../.gitignore`](../.gitignore) ignores them here.
