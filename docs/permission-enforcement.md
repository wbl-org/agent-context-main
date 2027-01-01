# Native permission enforcement

How setup enforces the permission profiles natively, moved from that document and loaded when installing, changing, diagnosing or relying on native permission settings.

## Native enforcement

Setup applies native settings when sync is enabled ([details](runtime-profiles/local-agent-setup.md#native-permission-enforcement)); never bypass other client or organization restrictions.

- **Every profile:** Claude installs `neverAuthorized` denies for Bash and PowerShell alongside the MCP denies in its fragment. Codex installs literal token-prefix forbids in both profiles and renders no `exact` entry or entry with a wildcard token, such as the bare `npx tsc` and `node *node_modules/typescript/bin/tsc` type check denies. These rules approximate effects: full paths, wrappers, aliases, reordered arguments, wildcards and exact-token constraints can exceed native coverage. Claude repository selectors can overmatch quoted text. A `*` of a Claude rule also spans `&&`, so the `git commit -n` deny matches a later command's `-n` (`git commit -m x && grep -n y f`): run that command on its own or give it the long option (`grep --line-number`). The rule stays this broad: a narrower one would miss some `git commit -n` forms, which only a Claude hook could then refuse. Classify the effect regardless.
- **`ask`:** Claude prompts for dangerous command patterns, including supported global options and reordered flags. Codex prompts on supported prefixes, using explicit broader `codexPrefixes` for gaps. Exact duplicate forbids take precedence, as do narrower forbids that overlap a broader prompt. Prefix matches can prompt for harmless variants.
- **`trusted`:** Claude uses `bypassPermissions` with `ask: []`; its command and MCP denies still apply. Codex uses `approval_policy = "never"` and retains literal forbids. Rule 3 and protected-repository authorization remain instruction-level requirements.

### Install only Codex permissions

[Procedure](runtime-profiles/local-agent-setup.md#install-only-codex-permissions).
