# Test Planning Guide

## Reading table

Read the purpose and execution order below first; load each module when its step applies. Complete all applicable passes and the completeness gate before returning the handoff.

| When | Reference |
| --- | --- |
| Required evidence | [planning-evidence.md](planning-evidence.md) |
| Coverage derivation passes | [coverage-derivation.md](coverage-derivation.md) |
| Excluded test types, candidate classification, grouping, ordering and case quality | [case-classification.md](case-classification.md) |
| Output structure, handoff and completeness gate | [planning-output.md](planning-output.md) |

## Purpose

Produce an evidence-based, auditable test plan that answers one question: **what remains to be tested for the current implementation change set before the task can be considered adequately validated?**

The plan is exhaustive only relative to the verified evidence available for the current target. Never convert missing evidence into assumed coverage.

## Execution order

Use **resolve -> inventory -> derive -> subtract -> group -> sequence -> hand off**.

1. Resolve the exact implementation run and current target.
2. Inventory authoritative requirements, changes, tests, failures, environment, and data.
3. Derive the full candidate test surface using the coverage passes below.
4. Subtract only cases proven already verified or not applicable, including candidates of an excluded test type.
5. Group the remaining candidates of the same nature into the fewest cases, as defined in `Grouping and minimization`.
6. Sequence the remaining cases by prerequisites, risk, and diagnostic value.
7. Return an explicit downstream execution handoff.
