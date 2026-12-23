# Thread-Aware Review Context

Use this reference whenever a follow-up depends on GitHub review comments, unresolved feedback, inline locations, or thread resolution state.

## Source selection

Use the GitHub connector for PR metadata, changed files, commits, and ordinary conversation comments. A flat comment list is not a complete representation of review feedback.

Require a thread-aware source that exposes GitHub `reviewThreads` or equivalent data when any of these affect classification:

- resolved state;
- outdated state;
- replies inside an inline thread;
- current and original file or line anchors;
- resolver identity or comment updates.

Use `scripts/fetch-review-context.py` when an authenticated GitHub CLI is available. An equivalent connector or GraphQL query is acceptable only when it returns the same fields with complete pagination.

## AI reviewer coverage

For every review follow-up, explicitly inventory review feedback authored by **Claude, ChatGPT, Codex, and GitHub Copilot**. Check all review surfaces: PR conversation comments, submitted reviews, inline review threads, and thread replies. Do not stop after finding one reviewer, one account, or one surface.

Identify the reviewer from the GitHub author metadata and surrounding review attribution available in the current context. Preserve the observed login, app, or bot identity as evidence, but do not hard-code one username per product because account aliases can vary. When an item appears to come from Claude, ChatGPT, Codex, or GitHub Copilot but attribution cannot be verified, retain it with an explicit attribution limitation instead of silently omitting it.

This coverage is additive: continue collecting all other relevant human or automated review feedback required by the user's scope.

## Raw review-entry accounting

Before deduplicating feedback, count substantive Claude, ChatGPT, Codex, and GitHub Copilot review entries from the complete collected context. Count each unique GitHub review object once by stable object ID or canonical URL. A substantive entry is a top-level review summary, submitted review body, inline review comment, or thread reply that contains review findings, status, validation, or actionable feedback.

Exclude empty review containers, review-trigger prompts such as `@claude Review this PR`, administrative-only events, reactions, and duplicated representations of the same GitHub object. A single review summary that lists several findings is one raw review entry; its findings may later become several deduplicated ledger items. Inline comments are separate raw entries when they are separate GitHub review comments.

Record raw counts before clustering by root cause. Keep reviewer attribution evidence from author metadata, GitHub App metadata, and explicit body markers. When a ChatGPT/Codex connector is identifiable but the specific product cannot be verified, count the entry in the raw total with an attribution limitation instead of guessing ChatGPT versus Codex.

With the Agent Context checkout available, run its `scripts/review_inventory.py --context <fetch-review-context.py output>`. It lists one entry per GitHub object with its reviewer, counts the excluded objects by reason, and prints the `AI review entries: …` text. Read the listed entries: pass `--exclude <id>` for one that is administrative only, and `--alias LOGIN=REVIEWER` for a reviewer login the script does not know. Its docstring gives the attribution rules.

After raw accounting, deduplicate actionable requirements into the feedback ledger by requirement or root cause. Use that deduplicated ledger, not the raw entry count, for resolved and unresolved status totals.

## Collection workflow

1. Resolve the exact repository and PR.
2. Read PR metadata and patch context.
3. Collect all top-level comments, reviews, review threads, and thread replies.
4. Paginate every collection.
5. Capture PR number, URL, head SHA, head branch, base branch, comment and review URLs, timestamps, thread IDs, resolved and outdated state, anchors, resolver, and every reply.
6. Build a compact feedback fingerprint from stable identifiers, timestamps, state, anchors, and body hashes.
7. Cluster actionable feedback by root cause while preserving distinct requirements.

## Exact-object verification gate

Treat multi-object lists, search results, and aggregate connector responses as discovery indexes, not authoritative evidence for the body of one specific feedback object.

Before classifying, delegating, or reporting any current or unresolved comment, submitted review, inline thread root, or reply:

1. Reopen the exact GitHub object by its stable object ID or canonical URL. `python scripts/fetch-review-context.py --object <node-id>` returns the comment, review, or review comment with its type, ID, URL, author, timestamps, and body, and exits 1 unless GitHub returns that same ID. An equivalent thread-aware source is acceptable only when it returns that single object's stable identity and body together.
2. Verify that the returned ID or canonical URL matches the selected feedback object, then capture its exact body plus author and created or updated timestamp when available.
3. Extract the requested behavior only from that verified object. Never associate a body from an adjacent aggregate entry, list position, neighboring result, prior object, or remembered review text.
4. If the exact read is unavailable, mismatched, truncated, or ambiguous, retry through an identity-preserving source. If identity and body still cannot be verified together, keep the item evidence-limited and do not classify it from aggregate neighboring content.

This gate is mandatory before final classification of current or unresolved feedback, even when the object ID was already discovered correctly in a complete aggregate collection.

## Freshness gate

Treat the first collection as provisional.

1. Before delegation or final classification, save a complete feedback snapshot.
2. After delegated writes, or immediately before read-only final output, fetch the complete context again.
3. If comments, reviews, replies, or thread state changed, update the ledger and reclassify affected items.
4. Repeat until two consecutive complete snapshots match.

A final PR-head check does not replace feedback comparison. Truncated output is incomplete evidence.

With an authenticated GitHub CLI:

```bash
python scripts/fetch-review-context.py --repo OWNER/REPO --pr 123 \
  --snapshot-out /tmp/review-feedback.json > /tmp/review-context.json

python scripts/fetch-review-context.py --repo OWNER/REPO --pr 123 \
  --verify-snapshot /tmp/review-feedback.json --snapshot-only

python scripts/fetch-review-context.py --pr https://github.com/OWNER/REPO/pull/123 \
  --until-stable --interval 30 > /tmp/review-context.json
```

`--pr` takes a number with `--repo`, or the pull-request URL alone. `--until-stable` fetches again, at most `--attempts` times (default 3), until two consecutive snapshots match, and records the outcome under `stability`. Exit code `3` means the feedback snapshot or the pull-request head changed, or never matched under `--until-stable`. `--snapshot-out` still saves the last snapshot on exit 3, so compare it again before relying on it.

## Classification safeguards

- An unresolved actionable thread belongs in the ledger by default.
- A resolved thread does not prove that current code satisfies the request.
- An outdated or moved anchor does not erase the underlying behavior request.
- Flat comments may contain actionable checklists, but cannot establish thread resolution state.
- Do not claim complete coverage when pagination, replies, thread state, or anchors could not be verified.

## Authentication and failure handling

Before using the bundled script, run `gh auth status`. Distinguish missing scope, authentication failure, GraphQL permission failure, rate limiting, unavailable CLI, and malformed responses. Continue with partial top-level context only when useful, and state exactly which thread fields remain unverified.
