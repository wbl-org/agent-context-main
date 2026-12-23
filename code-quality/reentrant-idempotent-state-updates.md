# Reentrant and idempotent state updates

- Category: quality
- Last observed: 2026-08-10
- Observation count: 2
- Distinct review targets: 1
- Scope: UI state, linked fields, derived values, event handlers, caches, cascades, and asynchronous updates that may receive repeated equivalent inputs

## Principle
Repeated equivalent input must preserve the intended observable behavior while loop suppression, caching, or idempotency guards prevent only genuinely redundant or recursive work.

## Review signals
- A cache or equality guard skips required recalculation, lookup, notification, or downstream propagation when the same value is selected again.
- A loop-prevention flag is scoped too broadly and suppresses a valid downstream cascade.
- Reapplying the same effective value re-enters formatting or derived-state logic and creates recursion or duplicate effects.
- Event handling is correct only for the first occurrence of a value or action.

## Preferred direction
Separate value equality from event semantics, scope recursion guards to the originating update, and make state transitions idempotent where repeated application should be harmless while still allowing required downstream effects.

## Validation
Exercise first application, repeated equivalent input, downstream cascades, prefilled or restored state, and loop-prevention paths relevant to the changed contract.

## Limits
Do not assume every repeated input must trigger work. Verify the intended event and state semantics from the current feature contract before treating equality suppression as a defect.
