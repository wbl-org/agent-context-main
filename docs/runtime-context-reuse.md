# Native cache reuse and task boundaries

Apply the native-client and [delegation](delegation-context.md) contracts. This guidance introduces no transport and does not authorize automatic chat creation, clearing or compaction. Behavior depends on the client, model and gateway.

## Keep useful content stable

OpenAI describes Codex preserving ordered instructions and tool definitions, then appending new context. This supports stable reusable prefixes; it does not guarantee a hit in this desktop session. [Official Codex caching discussion](https://developers.openai.com/cookbook/examples/prompt_caching_201).

For Agent Context, retain useful versioned instructions as written. Keep run heads, timestamps, test results and other volatile evidence in their existing run/handoff locations rather than continually inserting them into reusable instructions. Use the scoped resolver and its fingerprinted bundle; after actually reading a resolution in the current execution, use its `--known` delta for later resolutions. File reuse avoids redundant reads; it is not proof of provider caching.

Refresh changed instructions and source evidence whenever required. A matching prefix or a continued chat never replaces task-start fetches, skill/native verification, permissions, or on-demand reads. Do not pad a prompt, retain irrelevant history, suppress required tools, or postpone a needed correction to preserve cache eligibility.

## Choose boundaries by the work

These choices apply the existing lifecycle; they add no automatic session policy.

| Situation | Appropriate boundary |
|---|---|
| Same objective, relevant prior investigation or failed attempt | Continue the task with the next concrete delta and required freshness checks. Reuse an eligible worker only under the delegation contract. |
| Same objective, history too noisy or close to its context limit | Use the client's supported compaction when useful. Preserve objective, constraints/authorizations, exact target, plan/run paths, current evidence, failures and next checks; revalidate anything stale. |
| User switches to unrelated work | A separate task can avoid carrying irrelevant context. Before leaving active work, preserve its required checkpoint and unpublished changes. A new chat still performs its own startup checks. |
| Independent review or blind evaluation | Use the required fresh independent context and bounded role brief, even when author-context reuse might be cheaper. |
| Idle session or uncertain cache lifetime | Resume for useful work when needed; send no keepalive or prewarming traffic merely to keep a cache warm. |

Claude Code documents automatic caching and compaction. On supported versions, `/clear` starts fresh for unrelated work, `/resume` returns to a saved session, and `/compact` can preserve a chosen focus. These are user choices; preserve the required checkpoint first. [Claude Code context guidance](https://code.claude.com/docs/en/costs#manage-context-proactively).

Compaction can change a reusable prefix and has its own request cost. Judge the whole task's relevant context, correctness and measured consumption; a lower cache-hit ratio alone is not a regression. [OpenAI compaction and caching](https://developers.openai.com/api/docs/guides/prompt-caching#compaction-can-reduce-cache-reuse), [Claude Code context management](https://code.claude.com/docs/en/how-claude-code-works#when-context-fills-up).

## Distinguish native controls from API controls

Native clients assemble requests and manage their cache behavior. Provider API cache keys, breakpoints, retention options and connection transports are not portable native flags. Keep existing bootstrap, model, reasoning effort, tool availability, native configuration and synchronization choices unless the task authorizes changing them.

Any future transport needs explicit approval and its own owner, supported model/API contract, privacy/retention decision, consumption budget and failure tests. A cache miss caused by a necessary model/tool/instruction change is acceptable; do not weaken the task to avoid it. Eligibility, lifetime and pricing vary by model and provider. [OpenAI cache semantics](https://developers.openai.com/api/docs/guides/prompt-caching), [Claude cache semantics](https://platform.claude.com/docs/en/build-with-claude/prompt-caching).

## Account for input once

Preserve provider fields and their response-family meaning before normalization. The following mappings concern the documented APIs, not an assertion that a native client exposes every field.

| Response family | Logical input including cache | Cache categories |
|---|---|---|
| OpenAI Responses | `input_tokens` already includes reads and writes | `input_tokens_details.cached_tokens` is reads; `cache_write_tokens`, when exposed, is writes. Do not add either to input again. |
| Claude Messages | `input_tokens + cache_read_input_tokens + cache_creation_input_tokens` | Ordinary input, reads and writes are separate. Count creation lifetime details instead of, never in addition to, their creation total. |

Sources: [OpenAI input accounting](https://developers.openai.com/api/docs/guides/prompt-caching#monitor-cache-performance), [Claude input accounting](https://platform.claude.com/docs/en/build-with-claude/prompt-caching#tracking-cache-performance).

Synthetic example, not a measurement: OpenAI input of 12,000 with 4,000 reads and 7,000 writes leaves 1,000 ordinary input; logical input remains 12,000. Claude ordinary input of 1,000 plus 4,000 reads and 7,000 writes also totals 12,000. With 500 output tokens, either example totals 12,500 logical input/output tokens.

Keep output separate; do not add a reasoning subcount again when its response family includes it in output. Missing counters are unknown, not zero. Aggregate parent, child, retries, failed/abandoned calls and compaction once; do not sum repeated cumulative snapshots or both session totals and their child turns. The existing [Claude benchmark parser](https://github.com/wbl-org/agent-context-logs/blob/main/logs/Benchmarks/code-index/bench.py) requires complete native counters. That owner is reused, not replaced by this guide. [OpenAI usage semantics](https://developers.openai.com/api/docs/guides/agents-api/observability).

## Keep cost and subscription usage separate

Report logical input/output, cache reads, writes (with lifetime breakdown when available), latency, quality and monetary cost separately. Apply the actual provider/model/contract rates to disjoint categories; cache writes can have a different price. Unknown categories or rates prevent an exact cost calculation. A cache-hit percentage is not a percentage of total task savings.

Native usage displays are version-dependent. Claude Code's current documentation uses `/usage`; its main-conversation cache statistics exclude subagents, and its local dollar estimate is not an invoice or a subscriber's plan allowance. Use the provider's authoritative billing/plan surface for those questions. API token rates cannot establish how much Codex or Claude subscription capacity remains. [Claude Code usage reporting](https://code.claude.com/docs/en/costs#track-your-costs).

Claim no measured cache-hit, token, latency, billing or subscription improvement without a real trial. Before comparing savings, require an explicit execution budget, matched task boundaries, full attempt accounting, independent semantic checks and a successful `measure_instruction_budget.py --require-fit` preflight. The [offline benchmark tools](https://github.com/wbl-org/agent-context-logs/blob/main/logs/Benchmarks/agent-token-overhead/README.md) import evidence through `prepare`, `blind` and `compare`; they cannot launch agents.
