# Target and context

## Resolve the exact target

- Respect the user's exact repository, Jira key, issue, pull request, branch, file, specification, screenshot, reproduction, or acceptance criterion.
- Do not replace an explicit target with a newer-looking branch, PR, task, or recent activity result.
- When no repository is supplied, use only a default declared by the active protected repository scope. If no such default is available, resolve the target from task evidence or ask one concise blocking question.
- Use authorized GitHub and Atlassian connectors to verify task identity, current branch or PR head, base, acceptance criteria, linked requirements, and update timestamps.
- Ask a concise blocking question only after repository, task, connector, and documentation evidence cannot resolve a decision that would materially change implementation.

## Obtain the verified repository context

Repository preparation is an input to this skill, not a workflow it owns.

- Accept the caller's matching verified context with repository identity, target ref, current source SHA, context kind, mutability flags, declared `repository_file_read_source`, instructions, and blockers.
- Otherwise verify the configured checkout as `docs/runtime-profiles/local-agent-workspace.md` requires and use only that context.
- Follow the declared repository-file source, the verified local checkout. Report unavailable local-only tests, builds, generators, dependency operations, history, or commands instead of creating another checkout.
- Do not clone, fetch, switch, reset, clean, stash, create worktrees, select reuse candidates, or repair an invalid checkout in this skill.
- If the context becomes stale, blocked, inaccessible, or no longer matches the target, stop implementation and verify the checkout again.

## Obtain the implementation plan

- Read the matching persisted plan supplied by the caller or invoke `implementation-planner` with the verified contexts.
- Revalidate the plan according to the current `wbl-org/agent-context/docs/development-workflows.md` protocol, whose plan and invalidation rules are in sections 3 and 4 of `docs/development-mutation-protocol.md`, rather than a duplicated checklist here.
- Refresh the plan when it is absent, inaccessible, stale, contradictory, blocked for required work, incomplete, or no longer covers the requested scope.
- Treat the plan as guidance for its recorded snapshot. It never overrides newer user instructions, repository documentation, task acceptance criteria, current source, tests, CI, or runtime evidence.

## Read current task evidence

Read only the evidence needed for the requested implementation through capabilities actually provided by the verified context:

1. applicable repository instructions and documentation through the declared repository-file source;
2. current source, callers, contracts, tests, configuration, migrations, and supported history relevant to the planned scope;
3. verified Jira and GitHub task evidence;
4. connected company knowledge when internal product or operational context is materially relevant;
5. current official public documentation when an external API, dependency, platform behavior, standard, or security fact could affect correctness.

Never send proprietary code, private URLs, internal task text, screenshots, logs, branch names, credentials, customer data, or other non-public details to public search.

## Freshness

Capture the current target head and task-source identity before editing. Recheck them before final completion when GitHub, Jira, CI, or other live sources could have changed. Reconcile newer evidence instead of overwriting or ignoring it.
