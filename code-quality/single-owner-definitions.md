# Single owner for shared definitions

- Category: maintainability
- Last observed: 2026-08-11
- Observation count: 2
- Distinct review targets: 1
- Scope: schemas, tables, indexes, configuration, contracts, constants, and other definitions that should have one canonical owner

## Principle
Keep a shared definition in one canonical location and have setup, migration, or consumer paths reference that owner instead of duplicating the definition in multiple places.

## Review signals
- The same table, index, schema, configuration shape, or contract is independently declared in more than one maintained location.
- A setup path copies a canonical definition and can drift from the authoritative script or module.
- Future changes would require synchronized edits to several duplicated owners.

## Preferred direction
Identify the repository-defined canonical owner, keep the full definition there, and make other paths invoke, import, or depend on it through the repository's supported mechanism.

## Validation
Search the affected scope for duplicate definitions, verify the canonical path is the only authoritative owner, and confirm setup/deployment still creates or exposes the required object or contract.

## Limits
Intentional generated copies, compatibility shims, or versioned migrations may duplicate structure by design. Follow current repository ownership and migration rules before reporting a finding.
