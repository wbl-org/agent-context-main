---
name: skill-builder
description: Designs, creates, validates, and packages new reusable Agent Skills for ChatGPT, Claude, Codex, and GitHub Copilot, and turns an uploaded skill archive into a validated skill.zip. Use when the user asks what skills are, wants a new skill or its architecture, or uploads an archive to validate or install. Updates, repairs, or packaging of an existing Agent Context skill go to skill-updater.
---

# Skill Builder

## Purpose

Create portable Agent Skills for every supported runtime with a valid `SKILL.md`, accurate UI metadata, focused supporting resources, tested scripts, explicit safety boundaries, and one installable archive (the packager writes `skill.zip`; hand off `<skill-name>.zip` as below).

This skill is restricted to creation. Updates, repairs, simplification and troubleshooting of an existing skill, and every Git synchronization of one, are owned by `skill-updater`, which applies the criteria and validators defined here.

When the user asks conversational questions about skills, answer those questions before starting a build workflow. Explain that skills are reusable workflows, give relevant examples, mention the skill library at `/skills`, and ask a direct question only when the active permission profile permits one for an unresolved material choice or blocker; never ask for a go-ahead for an authorized task.

## Required research and audit order

For every creation task:

1. Read the user-provided material, bundled references, repository documentation, and applicable official product documentation.
2. Inspect the closest comparable installed skills when they can reveal established patterns, tool contracts, or packaging conventions. Inspect all installed skills only when the user explicitly requests a full audit.
3. Use authorized internal connectors such as GitHub or Jira when they can verify repository, task, branch, review, or company context.
4. Perform targeted public-web research after documentation review when validating the skill format, a current external API, a dependency, or another changing technical fact. Prefer official specifications and primary sources.
5. Never send proprietary code, private URLs, internal task data, credentials, customer data, screenshots, or private logs to public search. Generalize public queries to technical facts.
6. If required research is unavailable, disclose the limitation and do not claim it was completed.

Do not copy every observed pattern into every skill. Separate recurring workflow design from product-specific, repository-specific, and user-specific rules.

## Registration and publication

After generating a new Agent Context skill's `agents/openai.yaml` and before validation and registration, apply `skill-updater`'s validation and packaging rule for icon normalization by passing the new skill directory directly to `python .agents/skills/skill-updater/scripts/ensure_skill_icon.py <path/to/new-skill>` from the Agent Context checkout root. Pass the directory positionally because `--manifest` selects only registered skills. Verify that `assets/icon.svg` exists and both `interface.icon_small` / `interface.icon_large` references resolve to existing files before validating and registering. A new skill in Agent Context is declared with `scripts/register_skill.py <name>`, which adds the manifest entry and its options classify the skill and create the eval set; the skill-sync lock and its Git publication follow `.agents/skill-maintenance.md` and the local-agent baseline: local Git and the pre-push gate, never a remote write through the GitHub Contents API. `python scripts/verify_skill_sync.py --repository-root . --compare-ref origin/main --skill <name>` compares the skill with the pushed commit. A failed registration, write, reread or comparison is an incomplete creation.

Do not claim that a runtime copy (ChatGPT or claude.ai) is installed merely because the repository was updated; installation still requires the user to import the validated archive. Local agents that use the repository-managed setup consume the repository directly.

## Skill structure

Read [references/skill-structure.md](references/skill-structure.md) before initializing or restructuring a skill: it defines the package layout, required frontmatter, UI metadata and progressive loading rules. Keep the root `SKILL.md` compact and references focused.

## Reusable design patterns

Read `references/skill-design-patterns.md` before designing or substantially restructuring a skill. Select only the patterns justified by the task.

Consult:

- `references/workflows.md` for routing, transaction, verification, and failure-recovery workflows.
- `references/output-patterns.md` for explicit output contracts and evidence-based completion reporting.
- `references/sample-prompts.md` for concise creation and archive-intake prompts.
- `references/evaluation.md` for trigger and task evaluations of a new skill or a changed description.

## Uploaded ZIP intake

For an uploaded skill archive, follow [references/archive-intake.md](references/archive-intake.md) before any creation workflow; inspect, validate and repackage only a single complete skill.

## Creation workflow

### 1. Resolve the request

Clarify expected input, expected output, required connectors, mutation permissions, and important limitations only when the request and existing context do not already answer them. Do not repeat questions whose answers are available.

Gather concrete usage examples for the new skill.

### 2. Audit and select patterns

Identify the smallest relevant set of recurring patterns from comparable skills. Explicitly separate:

- reusable workflow rules;
- tool or connector contracts;
- project or repository conventions;
- user-wide preferences;
- temporary task details.

Keep only reusable rules in the skill.

### 3. Plan resources and boundaries

Define:

- accepted inputs and target-resolution rules;
- expected outputs and completion evidence;
- read-only versus mutating operations;
- approval gates for destructive or permanent actions;
- capability and dependency checks;
- validation and failure-recovery behavior;
- the smallest useful set of instructions, scripts, references, and assets.

### 4. Initialize new skills

Run:

```bash
scripts/init_skill.py <skill-name> --path <output-directory>
```

The initializer creates only `SKILL.md` and `agents/openai.yaml` by default. Add optional resource directories with `--with-scripts`, `--with-references`, or `--with-assets` only when already justified.

### 5. Implement and test

Write concise imperative instructions. Prefer the recurring sequence **resolve → read → act → verify → report** when it fits. State capabilities and limitations explicitly for tool-backed skills. Preserve transaction identifiers, branch heads, file SHAs, or similar state when later operations depend on them.

Remove obsolete, duplicated, conflicting, or placeholder content. Run every added or modified script. When several scripts are nearly identical, test a representative set and explain the coverage.

Create the new skill's eval set and run the behavioral evaluation in `references/evaluation.md` before packaging.

### 6. Reopen and verify

After writing:

1. Reopen every changed file from the real saved source.
2. Compare against a pre-edit baseline.
3. Confirm only intended files and lines changed.
4. Confirm local references, metadata paths, and routing remain coherent.
5. Confirm superseded rules and generated placeholders are absent.

Do not validate or package a proposed patch or unverified temporary copy.

### 7. Validate and package

Run:

```bash
scripts/quick_validate.py <path/to/skill-folder>
```

It also warns about a Markdown file in `references/` that neither `SKILL.md` nor a reference it names points to. `--json` prints each skill's errors and warnings, and `--manifest <repository>/.agents/manifest.yaml` validates every skill that manifest and its extensions declare.

When the Agent Skills reference validator is available (the `skills-ref` Python package, which provides the `agentskills` command), also run:

```bash
agentskills validate <path/to/skill-folder>
```

Treat an unavailable `agentskills` command as a reported validation limitation rather than silently installing a new dependency. Then package with:

```bash
scripts/package_skill.py <path/to/skill-folder> [output-directory] [--repository <trusted-checkout>]
```

The package must:

- be named exactly `skill.zip`;
- contain exactly one complete skill directory;
- include `SKILL.md`, ChatGPT metadata (`agents/openai.yaml`, ignored by other runtimes), and every required resource;
- exclude caches, bytecode, temporary files, backups, and unrelated skills;
- remain at or below 25 MB;
- match the verified source and any required Git mirror.

Inspect the archive and compare extracted contents with the verified source.

### 8. Deliver honestly

For a ChatGPT or claude.ai import, hand off the inspected `skill.zip` renamed `<skill-name>.zip`, matching `skill-updater`, or, when the repository-managed local setup installs the skill, the verified installation instead. Distinguish between a source edit, repository commit, validated archive, behavior evaluated with recorded evidence, archive offered for installation, skill installed by the local setup and verified, and skill actually installed by the user. Report partial completion and exact blockers without implying success.

## Failure and later changes

A failure of a created skill, a bundled script or a delegated workflow, and every later change to the skill, go to `skill-updater`. Do not classify denied permission, explicit cancellation, unavailable external systems, missing credentials, or platform limits as skill defects unless the skill handled them incorrectly.
