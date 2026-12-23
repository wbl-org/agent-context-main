# Skill Builder Compliance

Audit every target against the smallest applicable set of current `skill-builder` criteria and the Agent Skills specification. This is a quality gate, not permission to broaden the target skill.

## Resolve the current criteria

1. Read the repository manifest that owns the target mirror.
2. When the manifest lists `skill-builder`, read its current mirrored `SKILL.md` and the relevant one-level-deep references before a substantial update or restructuring.
3. Prefer the current repository copy over remembered criteria. If it is unavailable, use this module as the fallback and disclose the limitation.
4. Check current official OpenAI Skills guidance and the Agent Skills specification when format, installation, portability, or supported metadata may have changed.
5. Never send private repository content, internal URLs, tasks, logs, credentials, customer data, or proprietary code to public search.

## Required audit

Confirm that the updated skill has:

- exactly one root `SKILL.md` with YAML frontmatter and non-empty Markdown instructions;
- a `name` using lowercase letters, digits, and single hyphens, at most 64 characters, exactly matching the directory name, without the reserved words `anthropic` or `claude`;
- a non-empty `description`, at most 1024 characters and without angle brackets, that states both capability and concrete trigger conditions;
- only supported optional frontmatter fields, with `compatibility` used only for real environment requirements and metadata keys and values represented as strings;
- `agents/openai.yaml` for ChatGPT-facing packages, including `interface.display_name`, accurate optional descriptions, `interface.icon_small` and `interface.icon_large` pointing to the canonical `assets/icon.svg`, and that SVG present in the skill;
- a compact `SKILL.md` control plane, preferably below 500 lines, with detailed one-level-deep references loaded only when needed;
- explicit accepted inputs, target-resolution rules, expected outputs, operational basis, important limitations, mutation boundaries, and final quality checks;
- at least one representative usage example only when behavior or output is not obvious;
- the recurring execution sequence **resolve -> read -> act -> verify -> report** when it fits;
- the smallest complete change, with no unrelated cleanup, placeholders, duplicate invariants, caches, backups, symlinks, or generated artifacts;
- scripts only when deterministic or fragile operations justify them, with every added or modified script tested;
- a behavioral evaluation that follows `skill-builder`'s `references/evaluation.md` against the eval set in `.agents/skill-evals/<skill-name>/`, created or updated as needed: required when the update changes the description, optional when it changes behavior materially, and reported as `not-run`, never as passed, when an optional evaluation is skipped;
- evidence-based completion language that distinguishes proposed, locally saved, remotely synchronized, validated, packaged, offered-for-installation, and installed states.

## Capability and mutation boundaries

Before a write:

- verify the writable filesystem, required runtime, validator dependencies, repository connector, authentication, repository, branch, path, and supported mutation operation;
- preserve current branch heads, blob SHAs, transaction identifiers, or equivalent concurrency state;
- separate read-only discovery from permanent writes;
- treat the user's explicit update request as approval for the described local edit, required mirror synchronization, validation, and packaging, but not for unrelated repositories or skills;
- stop with the exact limitation when a required capability is unavailable instead of fabricating a workaround.

Before validation, repair a missing canonical `assets/icon.svg` using the updater's canonical icon and add missing OpenAI icon references, then include that repair in the required Git mirror synchronization.

After a write, reread and compare the actual result. Tool success alone is not verification.
