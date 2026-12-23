# Fixes reach existing installs

- Category: reliability
- Last observed: 2026-11-12
- Observation count: 4
- Distinct review targets: 4
- Scope: seed, default, schema and configuration changes shipped through scripts that new and already deployed environments both run

## Principle
A correction to seeded data, a default or a schema is complete only when environments that already hold the old state receive it. A script that acts only when the row or object is absent fixes new installations and leaves every existing one unchanged.

## Review signals
- A fix lives only in an insert guarded by "if not exists", a create-if-missing step or a first-run default.
- A required script change forces existing environments through an expensive or destructive migration loop on every run.
- The change description says the fix works, with evidence from a fresh database only.

## Preferred direction
Pair the seed or default change with an idempotent update, backfill or migration for existing state, state the upgrade path, and keep re-runs cheap and safe.

## Validation
Run the script against a database holding the old state and against a fresh one, and compare both results; run it twice.

## Limits
A change that is meant to apply only to new installations says so. Customer-modified values may need to be preserved, which the update must respect. A changed type or precision that readers still treat the old way belongs to [Complete propagation of a changed rule or contract](complete-change-propagation.md).
