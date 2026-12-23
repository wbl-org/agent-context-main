# Source priority and target defaults

Routing: [`routing.json`](../.agents/routing.json); route-specific rules: [route rules](route-rules.md); modes: [workflows](development-workflows.md).

## Source priority

Newest, most specific applicable source first:

1. The user's explicit current request.
2. Current docs and instructions at the exact validated revision of the selected repository or resource.
3. The most specific installed skill and its current guide.
4. Active client instructions (`CLAUDE.md`, `AGENTS.md`, or equivalent) not already covered by repository instructions.
5. Global user custom instructions.
6. Minimal durable memory.
7. Prior conversations, plans, reports, logs, historical summaries.

The active [permission profile](permission-profiles.md) independently governs authorized effects. Never merge unresolved conflicts: follow the higher source; report material unresolvable ones. Revalidate live evidence for the exact target; stored approvals, classifications, versions, branch mappings, test results, and conclusions are not current.

## Target defaults

Every route applies these; [route rules](route-rules.md) list only their deltas.

- An explicit repository, pull request, branch, tag, commit, Jira task, issue, review comment, file, screenshot, error, reproduction step, or acceptance criterion in the request is authoritative: validate that exact target, never a newer-looking one.
- Without an application repository, use only the protected repository-scope default, never recent activity.
- Revalidate historical plans, memory, reviews, diagnoses, CI results, and logs.
- Target-specific details stay under `logs/Development/` of the evidence repository, not in memory or an application repository.

## Ownership boundaries

[Route rules](route-rules.md): only route-specific principles, thresholds, exceptions, mutation boundaries no other document or skill owns. Skills own workflows (name, never copy); repository conventions stay in its docs or its repository scope under [`.agents/repository/`](../.agents/repository/); plans, ledgers, validation, CI, run records under `logs/Development/`.

## Memory boundaries

Durable memory is delta-only: cross-project preferences in [preferences.md](../.agents/preferences.md), repository defaults in [scopes](../.agents/repository/), mirror and skill discovery in [manifest.yaml](../.agents/manifest.yaml). Never store PR numbers, Jira keys, branches, SHAs, completed work, old review outcomes, superseded test rules, CI state, temporary paths, raw comments, screenshots, connector payloads, proprietary source, or long summaries. Replace or remove obsolete facts.
