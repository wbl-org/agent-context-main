# Set-based and searchable data access

- Category: performance
- Last observed: 2026-11-12
- Observation count: 7
- Distinct review targets: 6
- Scope: database queries and data-processing paths that repeatedly recompute aggregates, use correlated work per row, or prevent efficient index use

## Principle
Prefer set-based computation and searchable predicates/contracts when they reduce repeated work and preserve the same semantics.

## Review signals
- Per-row correlated subqueries recompute the same class of aggregate across a result set.
- Type conversion or function wrapping on a filtered/indexed column prevents efficient predicate use.
- Daily, grouped, or summary metrics are repeatedly recalculated instead of precomputed once for the relevant set.
- Row-by-row lookup-then-insert, `WHILE` parsing or cursor loops where one set statement gives the same result.
- A leading-wildcard `LIKE` or a scalar function called per row in a predicate, join or select list.

## Preferred direction
Use repository-compatible set-based aggregates, precomputed intermediate results, correctly typed contracts, and index-friendly predicates when they measurably simplify or reduce repeated work without changing correctness.

## Validation
Compare result correctness for representative and boundary data, inspect the resulting query shape or execution evidence when available, and verify the optimization does not change null, grouping, ordering, or failure semantics.

## Limits
Do not rewrite a clear, bounded query solely for style. Require current evidence that the changed path performs repeated or non-searchable work and that the alternative preserves repository-specific semantics.
