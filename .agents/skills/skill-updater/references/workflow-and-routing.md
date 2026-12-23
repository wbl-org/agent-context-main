# Workflow and routing

## Contents

- Default execution spine
- Modes
- Instruction priority
- Capability preflight
- Required research sequence
- Ambiguity resolution
- Scope boundaries
- Development-skill exclusions

## Default execution spine

Use **resolve -> read -> act -> verify -> report** for every mode.

1. Resolve the exact target, source, scope, capabilities, and mirrors.
2. Read authoritative instructions, current state, and required references.
3. Act with the smallest complete supported change.
4. Verify local source, diff, validation, remote mirror, and the archive or local installation using direct evidence.
5. Report observed states, limitations, and the next required user action.

## Modes

### Full-sync mode

Use only when the user explicitly requests a full synchronization of the manifest inventory. An invocation without an explicit skill, group, failure, guide-maintenance target, or other narrowing parameter is not a full-sync request: limit the work to the skills the current task changed, or ask which skill to update when the permission profile allows the question, otherwise stop and report the missing target.

1. Resolve the complete current skill inventory from the owning Agent Context `.agents/manifest.yaml`.
2. Treat every current manifest skill as explicitly authorized for inspection, required repair, validation, synchronization, and packaging.
3. Compare the full inventory with the available installed/runtime baseline when one exists, and classify each skill as added, modified, removed, or already up to date.
4. Apply only required durable changes; do not create artificial edits in skills that already satisfy the verified source and current criteria.
5. Normalize missing canonical icons, verify and validate every current skill, and synchronize every changed required mirror.
6. For ChatGPT or claude.ai import, package one complete validated `<skill-name>.zip` per added or modified manifest skill, never grouped in one archive.
7. Return only the non-zero status-count lines and the per-skill download lines defined by `output-and-safety.md`.

The complete manifest inventory is explicit scope in this mode. Development-skill exclusions that exist only for broad inferred groups do not remove any managed skill from the default full synchronization.

### Single-skill mode

Use when the request targets one existing skill.

1. Read the complete entrypoint and every affected resource.
2. Resolve and verify the real writable source and every required mirror.
3. Audit the skill against `skill-builder-compliance.md`.
4. Apply, persist, reread, diff-check, validate, and synchronize the smallest complete update, then package it unless local-agent installation applies.
5. For ChatGPT or claude.ai import, return the verified skill as its own `<skill-name>.zip`; otherwise complete the local-agent installation defined in `validation-and-packaging.md`.

### Bulk multi-skill mode

Use when the user explicitly requests changes to at least two named skills, an unambiguous group, or a complete synchronization.

1. Identify the complete authorized set and the current Agent Context manifest inventory.
2. Capture one baseline for the whole set and classify skills as added, modified, removed, or already up to date.
3. Apply all authorized skill changes in one run; do not impose a one-skill-per-turn gate.
4. Normalize missing canonical icons before validation and persist those repairs with the other skill changes.
5. Verify, validate, and synchronize every changed skill before packaging.
6. For ChatGPT or claude.ai import, package one complete validated `<skill-name>.zip` per added or modified Agent Context skill, never grouped in one archive.
7. For repository-managed local-agent installation, install the full changed set and verify every changed installed surface.
8. Report only the non-zero status-count lines and the per-skill download lines when archives are produced.

Treat the explicit multi-skill request as authorization for the full ordered set. Do not ask for repeated authorization or save/install confirmation between skills.

### Failure-recovery mode

Use when an installed skill or delegated skill causes an error or stops a task without explicit user cancellation. Follow `failure-recovery.md`.

### Guide-maintenance mode

Use when the user changes the durable skill-updating process.

- Edit the most relevant reference module.
- Change `SKILL_UPDATER_GUIDE.md` only when the reading table, routing, or a cross-module invariant changes.
- Remove conflicting wording across all affected modules.
- Keep `SKILL.md` compact.

## Instruction priority

Apply information in this order:

1. The user's explicit current request and exact target skill.
2. This guide and its routed modules.
3. The target skill's saved entrypoint and referenced resources.
4. The current mirrored `skill-builder` criteria and repository-owned manifest.
5. Relevant project, repository, connector, or official documentation.
6. Conversation context and memories when they do not conflict with verified sources.
7. General skill-design knowledge.

Explain material conflicts briefly and follow the highest-priority verified instruction.

## Capability preflight

Before action, verify:

- the target skill and real writable source;
- filesystem write access and required runtimes or dependencies;
- the repository connector, authentication, repository, branch, path, and supported write method;
- current branch heads, blob SHAs, or other concurrency state;
- whether the operation is read-only, locally mutating, remotely visible, destructive, or scope-expanding.

An explicit full-sync request authorizes the complete current Agent Context manifest inventory. An explicit request to update one or more skills authorizes the smallest complete local edits for the full named or unambiguous set, required icon normalization, mirror synchronization, validation, and one final archive per added or modified skill. Neither form authorizes unrelated repositories or unmanaged skills outside the resolved scope.

## Required research sequence

Complete this sequence before editing any target skill:

1. Read the target skill entrypoint, every affected resource, the repository manifest, the current relevant `skill-builder` criteria, and relevant project or repository documentation.
2. Use GitHub, Jira, and other authorized internal connectors whenever they can identify or verify relevant tasks, repositories, branches, reviews, requirements, manifests, mirrors, or company context.
3. Perform targeted public-web research after documentation review when validating the skill format, current product behavior, an external API, a dependency, or another changing technical fact. Prefer current official documentation, specifications, upstream repositories, release notes, and primary issue trackers.
4. Never place proprietary code, private URLs, internal branch names, non-public task content, private logs, screenshots, customer data, credentials, or other non-public information in a public query.
5. Record enough source context to support the update and cite public sources in the completion report when they materially informed the change.
6. If required research is unavailable, disclose the limitation and do not claim it was completed.

## Ambiguity resolution

Before editing:

- search the current conversation and relevant memories;
- read the target skill, affected resources, manifests, and repository documentation;
- inspect the current skill-builder criteria;
- use connected applications for authoritative internal context and target discovery;
- complete the required public research when changing facts matter;
- ask only a short blocking question after available sources remain insufficient.

Do not ask again for information already present in the conversation or accessible sources.

## Scope boundaries

- Put reusable behavior, triggers, validation rules, and repeatable workflows in the skill.
- Keep project-specific facts in project memory or project documentation.
- Keep user-wide preferences in global memory.
- Keep repository-owned conventions in repository documentation when that is their source of truth.
- Do not infer multi-skill authorization merely because another skill could optionally benefit. A full synchronization is never inferred from a no-parameter invocation; it needs the explicit request defined above.

## Development-skill exclusions

Outside an explicit full-sync, for broad inferred requests to update development skills, exclude `yeet` unless the user explicitly names it in the current request. Do not read, edit, package, recommend, or offer an excluded skill as part of an inferred group. In an explicit full-sync, include it when it is present in the current manifest because the complete manifest inventory is the explicitly authorized scope.
