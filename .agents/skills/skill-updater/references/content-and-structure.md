# Content and structure

## Preserve the target skill's purpose

- Keep the existing scope and useful behavior unless the user's request requires a scope change.
- Add only durable, reusable instructions that improve future executions.
- Remove obsolete, duplicated, contradictory, placeholder, or superseded rules.
- Do not copy project-specific assumptions into a generic skill.
- Keep each skill independently scoped in multi-skill work.
- Apply skill-builder patterns selectively; do not turn every skill into the same oversized workflow.

## Use a compact routed structure

For substantial skills, prefer this structure:

- `SKILL.md` as a concise control plane and router;
- one main guide in `references/` that says when to read each module;
- one-level-deep reference modules grouped by responsibility;
- `scripts/` only for deterministic or fragile repeated operations;
- `assets/` for required UI assets, including the canonical `assets/icon.svg`;
- `agents/openai.yaml` for ChatGPT-facing metadata.

Keep `SKILL.md` preferably below 500 lines and below roughly 5,000 tokens. Do not create nested reference chains. Start any reference longer than 100 lines with a `## Contents` list of its sections. Every supporting reference should be directly discoverable from `SKILL.md` or the main guide. Load optional references only when the current mode needs them.

## Frontmatter

Require YAML frontmatter at the start of `SKILL.md`, saved as UTF-8 without a byte-order mark.

- `name` must be 1-64 characters, lowercase hyphen-case with no leading, trailing, or consecutive hyphens, exactly match the directory name, and not contain the reserved words `anthropic` or `claude`.
- `description` must be non-empty, at most 1024 characters, free of angle brackets (`<`, `>`), and state both what the skill does and concrete situations that trigger it.
- Allow only `license`, `compatibility`, `metadata`, and `allowed-tools` as optional standard fields unless a current target client documents another field.
- Use `compatibility` only for real environment, package, network, or host requirements and keep it at most 500 characters.
- Keep metadata keys and values as strings.
- Use `allowed-tools` only when the target client supports it.

Keep trigger conditions in the description because the body is loaded only after selection.

## UI metadata

For ChatGPT-facing packages, require `agents/openai.yaml` with a readable `interface.display_name`.

- Keep `short_description`, default prompts, product policies, and other supported metadata consistent with the current skill scope.
- Require `assets/icon.svg` for every managed skill. If it is missing during an update, copy the canonical updater icon into the skill automatically.
- Require `interface.icon_small` and `interface.icon_large` to reference `assets/icon.svg`; add either field automatically when missing.
- Persist automatic icon repairs to the Agent Context mirror before packaging.
- Ensure every referenced icon or asset exists inside the skill.
- Do not add unsupported UI fields merely because another client uses them.

## Comprehension anchors

A user or agent should be able to determine:

- accepted inputs and exact target-resolution rules;
- expected outputs and where they are written or returned;
- operational basis, tools, connectors, or scripts used;
- read-only versus mutating behavior, approval scope, important limitations, and failure behavior;
- final validation and completion evidence;
- at least one representative usage example when behavior or output is not obvious.

Keep examples concise and demonstrative; do not use them to add unrelated policy.

## Resource decisions

Add a resource only when it materially improves clarity, repeatability, reliability, safety, or context efficiency.

- Move large workflow details into references rather than growing `SKILL.md`.
- Prefer an existing module over creating a near-duplicate file.
- Add scripts when a deterministic operation is fragile or repeatedly reimplemented.
- Test every added or modified script directly.
- Remove unused generated files, empty example directories, symlinks, caches, bytecode, backups, and temporary artifacts before packaging.

## Editing quality

- Write concise imperative instructions.
- Prefer the recurring sequence **resolve -> read -> act -> verify -> report**.
- Keep responsibilities separated between modules.
- Avoid duplicating the same invariant in several files unless a short summary in `SKILL.md` is necessary for safe routing.
- State capability and mutation boundaries explicitly for tool-backed skills.
- Preserve transaction IDs, branch heads, blob SHAs, and other state required by later operations.
- Preserve mandatory behavior while simplifying wording and navigation.
