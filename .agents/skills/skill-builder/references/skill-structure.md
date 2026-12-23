# Skill structure and metadata

## Skill structure

Use this default layout:

```text
skill-name/
├── SKILL.md
├── agents/
│   └── openai.yaml
├── scripts/       # optional
├── references/    # optional
└── assets/        # optional
```

Keep `SKILL.md` as the compact control plane. Put detailed guidance in focused one-level-deep files under `references/`, and start any reference longer than 100 lines with a `## Contents` list of its sections so a partial read still shows its full scope. Add scripts only for deterministic or fragile repeated operations. Add assets only when the skill consumes them or uses them in output. Do not generate placeholder resources that the final skill does not need.

### Frontmatter

Require:

- `name`: lowercase hyphen-case, 1-64 characters, exactly matching the directory name, and free of the reserved words `anthropic` and `claude`.
- `description`: a non-empty explanation, at most 1024 characters and preferably at most 400, of what the skill does and the concrete situations that should trigger it, without angle brackets (`<`, `>`). Every catalog loads it: keep the owned intents and the neighbors that win the near misses, and cut the rest.

Save `SKILL.md` as UTF-8 without a byte-order mark.

Use optional open-standard fields only when useful:

- `license`
- `compatibility` for real environment or dependency requirements
- `metadata` with string keys and values
- `allowed-tools` only when the target client supports it

Keep trigger conditions in the description because the body is loaded only after selection.

### UI metadata

Create `agents/openai.yaml` for ChatGPT-facing packages with a readable `interface.display_name`.

- Keep `interface.short_description` between 25 and 64 characters when present.
- Quote string values. Keep optional `icon_small`, `icon_large`, `brand_color`, and `default_prompt` consistent with the skill's scope; referenced icon paths must stay inside the skill and exist.
- When `interface.default_prompt` is present, make it a short example prompt that explicitly mentions the skill as `$skill-name`.
- Use `dependencies.tools` only for real tool dependencies. Current OpenAI metadata supports MCP dependency entries with `type`, `value`, `description`, and optional transport/URL details.
- Preserve supported product policy metadata such as `policy.allow_implicit_invocation` and product lists when the target package uses them, but do not make optional policy fields mandatory.
- Treat `agents/openai.yaml` as product-specific metadata separate from the portable `SKILL.md` frontmatter.

### Progressive loading

- Keep `SKILL.md` below roughly 500 lines and preferably below 5,000 tokens.
- Keep every reference reachable from `SKILL.md` directly or through one main guide that `SKILL.md` names; that guide says when to read each module and never routes to another guide.
- Avoid nested reference chains and duplicated invariants.
- Load optional references only when the current mode or task needs them.
