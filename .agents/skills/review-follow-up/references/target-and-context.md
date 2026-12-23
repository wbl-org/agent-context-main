# Target and Context Validation

## Resolve the exact target

Respect the most specific target supplied by the user:

- PR URL or number;
- branch or commit range;
- issue or task key;
- exact comment, review, thread, file, line, screenshot, or acceptance criterion.

Do not replace an explicit target with a newer-looking PR, branch, issue, or activity result.

When the target is incomplete:

1. Use the current project and conversation context.
2. Correlate exact issue keys, PR titles, branch names, commit messages, authors, and distinctive feature terms through authorized GitHub and issue-tracker search.
3. Select a target only when the evidence reliably identifies it.
4. Ask one concise question only when materially different targets remain plausible.

## Required target snapshot

Capture, when available:

- repository and PR or branch;
- PR head SHA, base branch, and requested comparison range;
- prior review or comment URL and its timestamp or reviewed SHA;
- issue key, status, acceptance criteria, and updated timestamp;
- related defects or requirements that directly affect the feedback;
- current changed paths and symbols relevant to the ledger.

Treat prior conclusions as valid only for the snapshot they evaluated.

## Evidence order

Use the most specific current sources:

1. the user's current request;
2. current repository instructions, documentation, code, tests, configuration, contracts, and history on the target branch;
3. verified issue or task requirements and attachments;
4. complete GitHub review context;
5. connected company knowledge when the feedback depends on internal terminology or process;
6. current official or primary public sources only when changing external technical facts materially affect classification.

Do not impose a mandatory wiki or public-web search when repository and review evidence already establish the answer. When external research is necessary, keep public queries generic and never disclose non-public code, URLs, branch names, issue text, logs, screenshots, credentials, customer data, or internal details.

## Repository documentation

Read branch-local `README*`, `AGENTS.md`, `CLAUDE.md`, `.codex/**`, `.claude/**`, module documentation, and nearby design or test guidance only when relevant to the feedback or affected paths. Prefer current branch-local files over uploaded copies unless the user explicitly marks an upload as newer or overriding.

## Freshness

- Re-read the target head before final classification.
- Re-read issue timestamps when requirements may have changed.
- Use the feedback freshness gate from `thread-aware-review-context.md` before claiming complete coverage.
- If the target head changes, inspect the new commits and reclassify affected items.
- If the issue or feedback changes, update the ledger before reporting or delegating work.

## Delegation handoff

Provide delegated skills with:

- exact repository, branch or PR, and head SHA;
- user-approved scope;
- each distinct feedback item with severity, status, source URL, path or symbol, and required behavior;
- verified issue or acceptance context;
- known dependencies and validation expectations;
- any unresolved ambiguity or access limitation.

The delegated implementation skill owns workspace validation, implementation planning, code changes, tests, commits, and publication routing. This skill must not duplicate those procedures.
