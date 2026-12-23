# Review Follow-Up Guide

This guide routes review follow-up work. The skill owns feedback collection and classification; specialized skills own fresh review, implementation, CI repair, tests, planning, workspace preparation, and publication.

## Reading table

| Module | Covers | Read |
|---|---|---|
| `workflow-and-modes.md` | mode selection, delegation, and failure handling | always, first |
| `target-and-context.md` | exact target, repository evidence, issue context, freshness, and delegation handoff | always |
| `thread-aware-review-context.md` | complete comments, reviews, threads, replies, and feedback snapshots | always, before collecting feedback |
| `feedback-and-scope.md` | ledger construction, classification, comparison with later commits, default fix scope, and routing | always, before classifying or delegating |
| `output-and-safety.md` | mode-specific output, mutation boundaries, and completion checks | always, before reporting |

## Operational sequence

Use **resolve -> collect -> classify -> delegate or report -> verify**:

1. Resolve the exact PR, branch, issue, requested range, and prior feedback source.
2. Collect complete thread-aware review context and current repository evidence.
3. Classify each distinct item against the current code and later commits.
4. Delegate the complete unresolved batch or return the requested read-only result.
5. Recheck the target head and feedback snapshot before final output.

## Core boundary

Do not duplicate another skill's detailed workflow. Pass verified targets, feedback items, affected paths or symbols, severity, evidence, and current status to the specialized skill that owns the next action.
