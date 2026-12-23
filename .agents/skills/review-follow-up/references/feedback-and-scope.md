# Feedback and Scope Analysis

## Build the ledger

Collect complete review context through `thread-aware-review-context.md`. Include:

- actionable top-level review or conversation comments;
- reviews and review summaries;
- review threads with all replies, resolved state, outdated state, and anchors;
- unresolved checklist items;
- user instructions in the current conversation;
- verified issue requirements, acceptance criteria, and directly relevant related defects;
- commits made after the feedback.

Cluster duplicates by root cause while preserving every distinct requested behavior. Keep the ledger provisional until the final feedback freshness gate succeeds.

For each item record:

- source type and direct URL or stable identifier;
- path, line, or exact symbol when available;
- severity: blocking, non-blocking, question, or informational;
- requested behavior;
- reviewed snapshot or commit range;
- current status;
- concise evidence for the classification;
- delegated owner when implementation is needed.

## Classification

Use these statuses:

- **Resolved**: current code and evidence satisfy the requested behavior without leaving the original issue reproducible.
- **Still open**: current code does not satisfy the request or misses a required case.
- **Partially resolved**: some required behavior is fixed, but a material gap remains.
- **Invalid or outdated**: later verified context disproves the request, removes its target, or makes it inapplicable.
- **Duplicate**: another item covers the same root cause and required fix.
- **Needs clarification**: available repository, issue, review, and user context cannot determine a safe expected behavior.
- **Blocked**: the required next action is known but cannot proceed because of a verified permission, environment, dependency, or platform limitation.

A persisted feedback ledger records each classification as the status that `docs/review-workflows.md` section 5, "Feedback ledger", maps it to:

| Classification | Ledger status |
|---|---|
| Resolved | `verified` |
| Still open | `open`, or `outdated-but-applicable` when the anchor moved |
| Partially resolved | `partially-resolved` |
| Needs clarification | `needs-clarification` |
| Blocked | `blocked` |
| Invalid or outdated | `not-applicable` |
| Duplicate | `duplicate`, with `relatedItems` naming the surviving item |

`implemented` and `resolved-by-reviewer` are transitional; reclassify them before reporting. The Agent Context `scripts/feedback_ledger.py seed --context <fetch output> --ledger <ledger>` adds a draft item for each new feedback source, and `validate` checks the ledger.

A GitHub-resolved thread is reviewer-state evidence, not proof that the code is correct. An outdated anchor does not erase the underlying requirement. A top-level reviewer verdict such as `Approved` or `No blocking items` is also metadata only; it does not resolve actionable non-blocking findings contained in that review. Re-evaluate every requested behavior against the current code.

## Compare with later commits

For each actionable item:

1. read the original request in context;
2. identify the exact expected behavior;
3. inspect commits after the feedback;
4. inspect the final current code and relevant tests or contracts;
5. verify the root cause, not merely file activity;
6. classify from current evidence;
7. avoid repeating resolved feedback.

When a later PR head is not an ancestor of the prior local or review snapshot, do not treat a raw commit comparison as the current PR diff. Re-resolve the live PR metadata and complete changed-file list at the target head; classify feedback against those paths and the current source, and mark an absent target invalid or outdated unless the same behavior gap is still demonstrated elsewhere.

When the target repository has frontend localization, also check every page that the follow-up commits and the fixes you route add, modify or affect, in full and including strings that predate the change, against the translation rule in `code-quality/frontend-authoring-rules.md` (Frontend string translation); an untranslated string or a key missing from a maintained language on such a page is an open blocking item, and its fix is routed like any other.

## Default fix scope

In fix follow-up mode, include every applicable still-open blocking and non-blocking item in one implementation batch. Do not defer suggestions, cleanup, style, or SHOULD-level items solely because they are non-blocking.

Exclude an item only with verified evidence that it is:

- resolved;
- duplicate;
- invalid or outdated;
- outside the user-approved scope;
- unsafe;
- contradictory to the user's current instruction, verified requirements, or repository rules;
- blocked by a concrete capability limit.

## Route implementation

Route each still-open item to the specialized owner:

- defect, regression, runtime error, or incorrect behavior -> `bug-fixer`;
- requested implementation, refactor, migration, configuration, or documentation change -> `task-resolver`;
- GitHub Actions or check failure -> `gh-fix-ci` only when the user asks to repair CI; otherwise report it with its evidence as a non-blocking item under the CI rule of `.agents/preferences.md`;
- test-only creation, repair, or coverage work -> the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root.

When several owners are required, preserve one ledger and complete all delegated work before the final follow-up classification. The implementation skill decides workspace, plan, edit, validation, commit, and publication details according to its own current instructions.
