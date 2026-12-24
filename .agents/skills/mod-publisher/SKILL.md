---
name: mod-publisher
description: "Publishes, versions, installs or updates Claude Code mods/plugins through Agent Context, and creates a mod's own GitHub repository with its release workflow. Use for its marketplace, existing published mods and mod releases; new hooks belong to plugin-authoring and Agent Skills to skill-builder or skill-updater."
compatibility: Requires Git, Python 3.11+, and the Claude Code CLI (claude on PATH, CLAUDE_CLI, or the CLI bundled with the Windows desktop app). Publication follows the Agent Context mutation lifecycle of the active runtime profile.
---

# Mod Publisher

## Purpose

`plugin-authoring` is bundled with Claude Code and writes a mod in the session's mods folder, `~/.claude/dev-mods/<session>/<mod>/`, where it hot-reloads. That folder belongs to one session. This skill moves a finished mod into Agent Context, the versioned home of the user's mods, and installs it from there:

- `.claude-plugin/marketplace.json` at the repository root makes Agent Context the `agent-context` marketplace;
- each mod lives in `claude-mods/<mod>/`, listed with `"source": "./claude-mods/<mod>"`, unless it is external;
- an external mod lives in its own GitHub repository, listed with `"source": {"source": "github", "repo": "<owner>/<repo>"}`. It is changed, tested, and released in that repository, by the release workflow `release-workflow` writes: `stage` and `edit` refuse it and name the repository;
- the `agent-context` entry, with `"source": "./"`, is the skills plugin for teammates: the root `.claude-plugin/plugin.json` lists every folder that holds skills under `skills`. It is not a mod: `stage` and `edit` refuse it, `check` requires its `skills` to cover every skill folder, and `install` reports it `skipped`, or `duplicate` when it is installed, since the setup already provides those skills (team install: `claude-mods/README.md`);
- the main checkout is registered as a folder marketplace, so Claude Code reads each installed mod that is not external from `claude-mods/<mod>/` in that checkout. A commit that reaches the checkout reaches the mods after `/reload-plugins`, with no reinstall.

`scripts/claude_mods.py` does the deterministic parts and prints one JSON report per command (exit 0 success, 1 problem or refusal, 2 tool failure):

| Command | Effect |
| --- | --- |
| `stage <mod-folder>` | Replaces `claude-mods/<name>/` with the mod, without the engine-written `tsconfig.json` and `.claude-plugin/types/`, nor `.git`, `.hg`, `.svn`, `.env`, `.envrc`, `.env.*`, `node_modules` and `__pycache__`. Copies into a hidden sibling folder and swaps it in only after a complete copy, so a failure keeps the old mod. Refuses a symbolic link or junction, before entering it. Adds or updates the marketplace entry. Refuses an external mod. |
| `check [--mod <name>] [--skip-cli]` | Checks that the marketplace and `claude-mods/` agree and that no generated file would be published. Runs `claude plugin validate` on the repository and `claude plugin test` on each mod with tests, and lists the mods without a test file under `untested`. An entry whose `source` is `{"source": "github", "repo": "<owner>/<repo>"}` is a mod published from its own repository: `check` lists it under `external` and requires that it has no `claude-mods/<mod>/` folder. |
| `install [--checkout <folder>] [--dry-run] [--repoint]` | Registers the main checkout (the first `git worktree list` entry) and installs each listed mod at the user scope. Leaves current ones alone; a current external mod reports `external` and its GitHub `source` instead of `readFrom`. A mod read from another folder than the checkout's `claude-mods/<mod>`, or an installed copy at another version than the checkout's `plugin.json`, is `stale` with its `reason` and an `updateWith` command, which `install` never runs. `--repoint` moves an `agent-context` marketplace that points elsewhere. |
| `edit <mod> --to <mods-folder>` | Copies a published mod into a session's mods folder. Never overwrites an existing copy. Refuses an external mod. |
| `release-workflow <mod-repository> [--repo <owner>/<repo>] [--cli-version <x.y.z>]` | Writes `.github/workflows/release.yml` (from `assets/release-workflow.yml`) into the checkout of an external mod's repository. On a push to `main` that changes the `version` of `.claude-plugin/plugin.json`, or a manual run, it runs `claude plugin validate .` and `claude plugin test .`, then creates the tag `v<version>` and its GitHub Release, unless that tag exists. The repository comes from `--repo`, else the `origin` GitHub remote. Reports `unchanged` for an identical workflow and refuses to replace another one. |

Pass `--repository-root <worktree>` before the command, and `--claude <path>` when the report says the CLI is missing. For example: `python <skill>/scripts/claude_mods.py --repository-root <worktree> --claude <claude.exe> check`.

## Modes

- **Publish a new or changed mod.** Agent Context files change, so the full mutation lifecycle applies (steps below).
- **Stage without publishing.** When the user only asks to add a mod to a repository, run `stage`, then `check`, and report both, including `untested`. Do not commit. Report the cleanup that publication would need (step 4) and the type check result, but change no file in the session copy unless the user agrees.
  - For Agent Context, first follow publish steps 1 and 2: the lifecycle, the plan, and a temporary worktree detached at `origin/main`. Never stage into the main checkout, since the installed mods load from it. Report which worktree holds the unpublished copy.
- **Install on a machine.** Run `install` alone, then the `updateWith` command of each `stale` mod when the user asked to install or update the mods. Both change only the Claude Code configuration and no repository file.
- **Edit a published mod.** Run `edit` into the session's mods folder, change the mod with `plugin-authoring`, then publish it.
- **Create an external mod.** When a mod gets its own GitHub repository, it is created with its release workflow:
  - the repository root holds the mod, finished as publish step 1 requires, and a `.claude-plugin/marketplace.json` listing it with `"source": "./"`; the `version` of `plugin.json` is `MAJOR.MINOR.PATCH[-PRERELEASE]`;
  - run `release-workflow <checkout>` before the first push, and commit the workflow with the mod;
  - commit and push through the target repository's publication owner (`yeet`), not the Agent Context lifecycle;
  - list it in the Agent Context marketplace only when the user asks, with `"source": {"source": "github", "repo": "<owner>/<repo>"}`, through the publish workflow.
  An existing external mod without `.github/workflows/release.yml` gets it the same way.
- **Release an external mod.** Raise the `version` of its `plugin.json` and push to `main`: the workflow tags and releases it. Never create the tag or the release by hand; a manual run of the workflow releases the current version while its tag is missing.

## Publish workflow

1. **Resolve the mod.** Confirm the source folder and the mod's `name` in `.claude-plugin/plugin.json`: lowercase kebab-case, and unique among the mods listed in the marketplace. The mod must already be finished the way `plugin-authoring` requires: `claude plugin validate` passes, at least one `*.test.ts` or `*.test.tsx` covers the behavior asked for and `claude plugin test` passes, and the type check is clean. Fix it in its own folder first, where it hot-reloads. A mod that `check` lists under `untested` can be staged, but not published.
2. **Enter the lifecycle.** For Agent Context this means:
   - resolve the scope (project `Skills`, route `mod-publication`);
   - apply the Agent Context-only Jira exception;
   - create a temporary worktree detached at `origin/main`, never the shared checkout;
   - save the run-scoped plan and publish it with `evidence_store.py publish` before the first source write.
3. **Stage.** `python <skill>/scripts/claude_mods.py --repository-root <worktree> stage <mod-folder>`. Review the copied `files` list. The `version` of `plugin.json` is the mod's version; raise it for a behavior change to a published mod.
4. **Clean the published copy.** Agent Context applies `code-quality/authoring-rules.md` to mods too:
   - no comments or TSDoc in test files, and no comments in rendered JSX or on nested functions;
   - TSDoc on exported and non-obvious declarations;
   - no secrets, real absolute user paths, or real ticket keys in fixtures.
   Make these fixes in the session copy as well, so both stay identical.
5. **Check.** Run `python <skill>/scripts/claude_mods.py --repository-root <worktree> check` until it reports `ok` with an empty `untested`.
   - Type-check each changed mod as `plugin-authoring` describes for a mod where nothing is laid: a `tsconfig.json` kept outside the repository, starting from the one in the header of the engine's `claude-code.d.ts` types file, whose `include` names that file and the mod's `hooks`, `types`, and `tests`.
   - Run it with TypeScript 5: `tsc` on `PATH` when present, otherwise `npx -y -p typescript@5 tsc -p <tsconfig.json>`. Do not search other projects for a compiler.
   - Then apply the Agent Context author pre-review gate (`docs/author-pre-review-gate.md`), which runs only the checks that local setup requires; Check Agent Context and Test Agent Context run the repository checks after the push.
6. **Publish.** Commit with a Conventional Commit message, without a Jira key. Obtain the independent review approval that every Agent Context commit requires. Merge `origin/main` if it moved (never rebase), then push `HEAD:refs/heads/main`. Never use `--no-verify`.
7. **Install and verify.**
   - Run `install --dry-run`, then `install`, from any checkout; it always targets the main checkout.
   - When it refuses because the main checkout does not hold the marketplace yet, report the checkout's `head` and stop. Never merge, reset, or stash in the shared checkout to make it current; the Claude session sync fast-forwards it when it can.
   - Run the `updateWith` command of each mod that `install` reports `stale`, then `install --dry-run` again: every mod should be `current`.
   - Confirm with `claude plugin list` that the mod is `Read from:` the checkout's `claude-mods/<mod>`. An external mod is installed from its GitHub repository instead, and `install` reports that `source`. Tell the user to run `/reload-plugins` in open sessions.
8. **Retire the session copy.**
   - Two copies of one mod in a session both run their hooks. Once the installed copy is verified identical to the session copy, move the session copy out of the mods folder, for example into the scratchpad. Do not delete it.
   - If a copy was disabled during an edit, run `claude plugin enable <mod>@agent-context`.
9. **Finish the lifecycle.** Write the run record with the commands, the check reports, and the installed state. Hand off through `agent-context-maintainer`.

## Edit workflow

1. Run `python <skill>/scripts/claude_mods.py --repository-root <checkout> edit <mod> --to <session mods folder>`. The session mods folder is the one `plugin-authoring` names.
2. While that copy loads, disable the installed one: `claude plugin disable <mod>@agent-context`. This setting is user-wide: tell the user that other sessions lose the mod until it is published again.
3. Change the mod with `plugin-authoring`, then follow the publish workflow from step 1.

## Boundaries

- `install` only adds the marketplace and installs mods; it never updates one.
  - When `agent-context` already points elsewhere (another clone, a removed worktree, the GitHub repository), the report names it as `previous`. Every installed mod would then load from the checkout, so rerun with `--repoint` only when the user asked to install from this checkout or agrees once told the previous source. Re-pointing keeps the installed mods and their data, and the report's `undo` command restores the previous source.
  - Every report leaves out the credentials of a URL, which can hold a token; an SSH URL keeps its user name. When the previous source carried some, the report says so under `credentials`: tell the user to revoke them and to register that source again only without them, signing in with `gh auth login` or a Git credential helper. Never read, print, or copy such a URL from `claude plugin marketplace list`, `~/.claude/plugins/known_marketplaces.json`, or `extraKnownMarketplaces` in `~/.claude/settings.json`, and change that settings file only with the user's approval.
  - Never run `claude plugin marketplace remove agent-context`: it uninstalls every mod of the marketplace and deletes their saved options, secrets, and data.
  - Never register a temporary worktree.
  - Never uninstall a mod the marketplace stopped listing. The report names it under `unlisted`; the user decides.
- The `/plugin install <mod> --marketplace wbl-org/agent-context` line installs a frozen copy from GitHub. It is for a machine without the checkout. On a machine with the checkout, prefer `install`.
- This skill never edits the bundled `plugin-authoring` skill, the claude.ai skill copies, or the local setup. The Claude setup registers the marketplace and enables only `shell-guard`, so run `install` once per machine for the other mods.

## Report

State, with evidence:
- the mod and version published, the commit pushed, and the review approval;
- each `check` result, with the CLI runs and the type check;
- the `install` report: the checkout and head, the marketplace state, each mod's state, and the `updateWith` commands run or left to the user, never a URL's credentials;
- whether `/reload-plugins` is still needed.

Keep a mod that is staged but unpublished, published but not installed, and installed and verified as separate states.
