<h1 align="center">Agent Context</h1>

<p align="center">
  Shared skills, instructions, and governance for AI development agents: Claude Code, Codex, GitHub Copilot, and ChatGPT.
</p>

<p align="center">
  <img alt="Versioning: SemVer" src="https://img.shields.io/badge/versioning-SemVer-blue">
  <img alt="Platform: Windows" src="https://img.shields.io/badge/platform-Windows-0078D6">
  <img alt="PowerShell 5.1+" src="https://img.shields.io/badge/PowerShell-5.1%2B-5391FE">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB">
  <img alt="Clients: Claude, Codex, Copilot, ChatGPT" src="https://img.shields.io/badge/clients-Claude%20%7C%20Codex%20%7C%20Copilot%20%7C%20ChatGPT-6E56CF">
  <img alt="Repository: private" src="https://img.shields.io/badge/repository-private-lightgrey">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#usage">Usage</a> ·
  <a href="#documentation">Documentation</a>
</p>

---

## Table of contents

- [Overview](#overview)
- [Prerequisites](#prerequisites)
- [Quick start](#quick-start)
- [Usage](#usage)
- [Repository layout](#repository-layout)
- [Contributing](#contributing)
- [Documentation](#documentation)

## Overview

Agent Context is the single source of truth for how development agents work for the organization:

- **One skill library, every client.** [`.agents/skills`](.agents/skills/) is installed once for Claude Code, Codex, and GitHub Copilot through `%USERPROFILE%\.agents\skills`; ChatGPT with local access reads the same checkout.
- **Request routing.** [`.agents/routing.json`](.agents/routing.json) sends each kind of request (bug fix, review, CI repair, test planning, publication…) to the skill that owns it.
- **Scoped instructions.** [`scripts/resolve_instruction_scope.py`](scripts/resolve_instruction_scope.py) gives each agent only the instructions for its repository, mode, project, and runtime, with a fingerprint of the exact bytes it read.
- **Governed publication.** A pre-push gate requires an independent review approval before any push to `main`, and CI runs the repository checks and a secret scan on every push to main and on demand for a pull request ([trigger](docs/runtime-profiles/local-agent-baseline.md)); each push to `main` publishes a versioned GitHub Release.
- **Separate evidence.** Plans and run records go to the private evidence repository [`wbl-org/agent-context-logs`](https://github.com/wbl-org/agent-context-logs), never to application repositories.
- **Claude Code mods.** Panes, hooks, and commands for Claude Code, published from [`claude-mods/`](claude-mods/README.md).

## Prerequisites

| Requirement | Notes |
|---|---|
| Windows 10 or 11 | The installer targets Windows PowerShell 5.1 or later. |
| [Git](https://git-scm.com/downloads) | With Git Credential Manager or another credential helper for GitHub. |
| [Python 3.11](https://www.python.org/downloads/) or later in `PATH` | Required by the installer, the validator, and every check. |
| Access to `wbl-org/agent-context` | The repository is private: ask the maintainer to add you as a collaborator. |
| At least one client | [Claude Code](https://claude.com/claude-code) or Codex, installed by default; GitHub Copilot and Antigravity are opt-in and best effort. |

## Quick start

**1. Clone the repository** into the default location, `%USERPROFILE%\agent-context`:

```powershell
git clone https://github.com/wbl-org/agent-context.git "$HOME\agent-context"
cd "$HOME\agent-context"
```

> [!NOTE]
> Windows blocks local PowerShell scripts by default. If a `.ps1` step below fails with *running scripts is disabled on this system*, allow scripts for the current PowerShell window only, then run the step again:
>
> ```powershell
> Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
> ```
>
> This setting ends when the window closes and changes no machine or user setting.

**2. Set the required environment variables** (once per machine). The script asks for each value and stores it as a Windows user variable, never in a file:

```powershell
.\setup\required\set-user-environment.ps1
```

**3. Install the skills** for Claude Code and Codex, or only the clients you use:

```powershell
# Claude Code and Codex (and any optional client already set up)
.\setup\setup-local-agents.ps1

# Add an optional client
.\setup\setup-local-agents.ps1 -Clients Claude,Codex,Copilot

# Only Claude Code
.\setup\setup-local-agents.ps1 -Clients Claude
```

**4. Verify the installation:**

```powershell
.\setup\validate-local-agent-setup.ps1
```

A passing result reports the installed commit and the same number of installed and manifest skills. Restart your clients so they load the new skills and environment variables.

> [!TIP]
> Re-run step 3 at any time to update: setup fast-forwards a clean checkout and reconciles the installed skills. It never resets, stashes, or discards local changes. All options are in [`setup/README.md`](setup/README.md#common-options).

**Optional: install the Claude Code mods** (once per machine):

```powershell
python .agents/skills/mod-publisher/scripts/claude_mods.py install
```

To use only the skills in Claude Code, without the setup and its governed workflows, see the [plugin-only install](claude-mods/README.md#plugin-only-install); never combine it with the setup on the same machine.

## Usage

Once installed, ask your agent in plain language. The bootstrap that setup writes into each client's instruction file makes the agent look up the owner skill in the routing registry and follow it. Examples:

| Request | Owner skill |
|---|---|
| "Review pull request #123" | `pr-reviewer` |
| "Fix this regression" | `bug-fixer` |
| "Why is CI failing on my PR?" | `gh-fix-ci` |
| "Plan the tests for this change" | `test-planner` |
| "Deliver this Jira task to a ready PR" | `task-delivery-controller` |
| "Commit and open a pull request" | `yeet` |

You can also call a skill directly by name, for example `/pr-reviewer` in Claude Code. The full list is in [`.agents/routing.json`](.agents/routing.json) and [`.agents/manifest.yaml`](.agents/manifest.yaml).

## Repository layout

```text
agent-context/
├── .agents/            Skills, routing, instruction index, manifests, permissions
├── .claude-plugin/     Claude Code plugin marketplace
├── .github/            Workflows, Dependabot, and issue templates
├── claude-mods/        Claude Code mods
├── code-quality/       Review heuristics and mandatory authoring rules
├── common-problems/    Verified solutions to recurring technical problems
├── docs/               Workflows, runtime profiles, protocols, and references
├── scripts/            Resolver, checks, publication, and evidence tooling
├── setup/              Local installer, client adapters, and Git hooks
└── templates/          Plan, run record, and review templates
```

The [code-index and token-overhead benchmarks](https://github.com/wbl-org/agent-context-logs/tree/main/logs/Benchmarks) live in the private evidence repository.

## Contributing

Every change follows the mutation lifecycle of [`docs/development-workflows.md`](docs/development-workflows.md) and reaches `main` only through the setup-managed pre-push gate, with an independent review approval of each pushed commit; never bypass it with `--no-verify`. Commit subjects follow [Conventional Commits](https://www.conventionalcommits.org/), which also select the next release number.

```powershell
# Install the test dependencies once per machine
python -m pip install --user -r requirements-dev.txt

# Before a push: branch currency, gate, approvals, credential shapes
python scripts/git_state.py --repository . --fetch --push-preflight
```

Check Agent Context and Test Agent Context run the repository checks and tests on every push to `main` and on demand for a pull request ([trigger](docs/runtime-profiles/local-agent-baseline.md)); agent sessions run only the [checks that local setup requires](docs/runtime-profiles/local-agent-baseline.md).

The checks, the gate, releases, and projections are described in the [repository reference](docs/repository-reference.md), and every script and workflow in the [catalogue](docs/scripts-and-workflows.md). The privacy and retention rules for everything stored here are in [section 12 of the development workflows](docs/development-workflows.md#12-privacy-and-retention).

## Documentation

| Topic | Document |
|---|---|
| Installation and setup options | [`setup/README.md`](setup/README.md) |
| Repository rules: checks, releases, projections, layout | [`docs/repository-reference.md`](docs/repository-reference.md) |
| Development run-state protocol, privacy and retention | [`docs/development-workflows.md`](docs/development-workflows.md) |
| Mutation lifecycle | [`docs/mutation-lifecycle.md`](docs/mutation-lifecycle.md) |
| Reviews and review plans | [`docs/review-workflows.md`](docs/review-workflows.md) |
| Runtime profiles | [`docs/runtime-profiles.md`](docs/runtime-profiles.md) |
| Permission profiles | [`docs/permission-profiles.md`](docs/permission-profiles.md) |
| Plans and logs storage | [`docs/evidence-store.md`](docs/evidence-store.md) |
| Releases and the release archive | [`docs/releases.md`](docs/releases.md) |
| Derived repository projections | [`docs/repository-projections.md`](docs/repository-projections.md) |
| Scripts and workflows catalogue | [`docs/scripts-and-workflows.md`](docs/scripts-and-workflows.md) |
| Agent Context maintenance | [`docs/agent-context-maintenance.md`](docs/agent-context-maintenance.md) |
| Test authoring | [`docs/test-authoring.md`](docs/test-authoring.md) |
| Delegation context for subagents | [`docs/delegation-context.md`](docs/delegation-context.md) |
| Runtime context reuse | [`docs/runtime-context-reuse.md`](docs/runtime-context-reuse.md) |
| Learning loop and end-of-task retro | [`docs/learning-loop.md`](docs/learning-loop.md) |
| Local setup review | [`docs/setup-review.md`](docs/setup-review.md) |
| Self-hosted runner | [`docs/self-hosted-runner.md`](docs/self-hosted-runner.md) |
| Source priority, target defaults and route rules | [`docs/source-priority.md`](docs/source-priority.md), [`docs/route-rules.md`](docs/route-rules.md) |
| Claude Code mods | [`claude-mods/README.md`](claude-mods/README.md) |
| Known technical problems | [`common-problems/README.md`](common-problems/README.md) |
| Code-quality heuristics and authoring rules | [`code-quality/README.md`](code-quality/README.md) |
