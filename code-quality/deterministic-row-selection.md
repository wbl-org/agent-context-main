# Deterministic row selection

- Category: reliability
- Last observed: 2026-11-12
- Observation count: 5
- Distinct review targets: 5
- Scope: queries, procedures and data-access code that pick one row, the first row or a limited number of rows from a set that can hold several

## Principle
Selecting the first or top rows of a set is only defined when the order is defined. State a unique ordering, or prove that the set holds at most one row, so the result does not depend on the plan or the physical layout.

## Review signals
- `TOP (n)`, `LIMIT`, `FIRST`, `OUTER APPLY` with a top row, or a first-element read of an unordered collection, with no ordering or with an ordering that has ties.
- A lookup keyed on a column that is not unique, a nullable discriminator, or a duplicate key that input data can repeat.
- A comment or reviewer reply that justifies the query only by today's data ("only one row in practice").

## Preferred direction
Order by the business rule that picks the row and add a unique tie-break column, or constrain the data with a unique key and say so. Prefer the explicit order even where the data is unique today, so a later duplicate gives a defined answer.

## Validation
A test with two candidate rows that tie on the ordering column and expects the documented row; a check that the unique constraint holds when the code relies on it.

## Limits
A selection from a set proven unique by a key, or an existence test where any row is acceptable, needs no ordering. Confirm the key against the current schema rather than assuming it.
