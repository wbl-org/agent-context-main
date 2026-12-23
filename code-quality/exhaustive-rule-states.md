# Decision rules that cover every state

- Category: quality
- Last observed: 2026-11-12
- Observation count: 32
- Distinct review targets: 13
- Scope: workflow instructions, routing rules, gates, state machines, and verdict or precedence logic in code or prose

## Principle
A rule that decides what happens next must give one result for every reachable combination of its inputs and must not contradict the rules it sits beside. Gaps and conflicts found one combination per review round are the most expensive kind of finding.

## Review signals
- A new or changed rule names some states or outcomes but not their combinations (mixed results, missing evidence, pending or stale inputs, an unchanged head after a correction).
- Two rules apply to the same situation with different results, or a new rule silently overrides an older one.
- A condition was added to a rule that other rules rely on being unconditional.
- Precedence between sources of the same decision is implicit.
- A falsy test (`||`, truthiness) treats a valid zero, empty string or empty array as missing, where a nullish check was meant.
- A date or time rule has no case for a midnight, shift-end or time-zone boundary.

## Preferred direction
Before writing the rule, tabulate its inputs and their values, give each row one result, and name the precedence when several sources decide. Search for every rule that decides the same situation and align or link them. Keep the table in the plan or the review brief so the reviewer checks rows, not prose.

## Validation
Each table row maps to a sentence of the rule or a test; conflicting rules are found by searching the decided situation's terms; evaluations exercise the rows that changed.

## Limits
Unreachable combinations need no result once their impossibility is shown. Keep the table out of the instruction text when the budget does not allow it.
