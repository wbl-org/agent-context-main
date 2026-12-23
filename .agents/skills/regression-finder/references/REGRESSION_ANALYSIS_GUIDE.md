# Regression analysis guide

## Contents

1. Change inventory
2. Usage search
3. Usage analysis
4. Verdict rules
5. Report template
6. Subagent brief

## 1. Change inventory

List every changed unit of the diff: function, method, class, component, hook, module export, constant, type, HTTP route or handler, message or event, SQL table, column, view, procedure or function, migration, configuration key, environment variable, feature flag, CLI argument, script output format, file path, CSS class, translation key, skill name, section anchor, or instruction rule that agents follow. A moved or renamed unit counts as one removal and one addition.

For each unit, record the behavior delta against the base. Check each dimension and keep only those that changed:

- signature: parameters, order, optionality, defaults, types, generics, overloads;
- result: return type and shape, nullability, units, sort order, empty-result behavior;
- errors: thrown types, error codes, messages that callers match, validation strictness;
- side effects: writes, events emitted, caching, logging that a test or tool parses, global state;
- timing: sync to async, ordering, retries, timeouts, transactions, locking, concurrency;
- data: schema, serialization names, stored formats, migrations and their reversibility, seed data;
- access: permissions, roles, authentication, visibility, exported or public surface;
- environment: configuration keys, default values, file paths, dependency versions, platform behavior;
- text contracts: output that scripts, tests, or agents parse; rule wording that other instructions cite.

A unit whose delta is empty after this check is unchanged; say so and skip its search.

## 2. Usage search

Search the whole repository at the analyzed head, not only the diff. Use one exact `rg` per name, then the indirect forms (CodeGraph only when the user asks for it):

| Unit kind | Also search |
|---|---|
| Function, method, class | overrides and subclasses, interface implementations, callbacks passed by reference, reflection, dependency-injection registration, mocks and spies in tests |
| Export, module, file path | re-exports, barrel files, dynamic imports, string paths in configuration, build and bundler entries |
| HTTP route, API contract | client calls, generated clients, OpenAPI or schema files, end-to-end tests, other repositories that the repository context names as consumers |
| SQL object | procedures, views, triggers, ORM mappings, raw SQL strings, migrations, reports, tSQLt tests, seed scripts |
| Configuration, flag, environment variable | every reader, default files, deployment and installer files, CI workflows, documentation that users follow |
| Event, message, queue | publishers and subscribers, serialized payload names, handlers in other services |
| CSS class, translation key, UI text | templates, selectors in end-to-end tests, snapshots |
| Script, CLI flag, output format | callers in scripts, workflows, hooks, tests, and skills that run or parse it |
| Skill, section anchor, instruction rule | `routing.json`, manifests, other skills and docs that name or link it, tests that pin its text, setup scripts that install it |

Record every search with its query and hit count. A search that could not run, such as an inaccessible consumer repository, is a coverage limit, never a clean result.

## 3. Usage analysis

Read each usage in its surrounding code, enough to know which inputs reach the changed unit and what the usage does with the result. For each usage:

- trace the values it passes against the new signature and validation;
- trace what it does with the new result, errors, and side effects;
- check the tests that exercise it: do they still assert the old behavior, and would they now fail or pass for the wrong reason;
- for a removed or renamed unit, confirm the usage was migrated or no longer exists;
- for a data change, check existing stored data and the migration path in both directions.

Classify it:

- `safe`: the usage behaves as before, or as the task requires, with the reason;
- `regression`: the usage breaks or changes in a way the task does not require, with the observable failure;
- `needs-test`: reading cannot settle it, but a named test case can;
- `unverified`: the usage could not be read or reached, with the cause.

When several `safe` classifications rest on one fact, such as what a library call does or when a cleanup runs, name that fact in their reason and cite the line that proves it, in the dependency's source at its pinned version when it lives there. When only a run can settle it and no existing test does, classify those usages `needs-test` with that fact as the case.

A targeted existing test may be run read-only to confirm a classification. Never edit or add files to make it pass.

## 4. Verdict rules

- `FOUND`: at least one `regression`.
- `INCOMPLETE`: no `regression`, but at least one `unverified` usage whose unit has a non-empty delta.
- `NONE`: every usage is `safe` or `needs-test`.

Intended behavior changes that the task requires are not regressions; cite the requirement. A usage that depends on the old behavior while the task requires the new one is a `regression` unless the change also migrated it.

## 5. Report template

```text
REGRESSION: NONE | FOUND | INCOMPLETE
Target: <owner/repository> base <ref> head <12 chars or working tree>; context <subagent | cli-session | same>

Changed units
| Unit | Kind | Behavior delta |

Usages
| Unit | Usage path:line | Classification | Reason |

Regressions
- <usage path:line> breaks because <changed path:line> <delta>; observable failure: <...>; correction direction: <...>

Regression cases
- <usage path:line>: <case to verify>

Searches and limits
- <query>: <hits>; <limit or none>
```

## 6. Subagent brief

> You are a fresh regression analyst. You did not author the change below.
>
> - Target: `<owner/repository>` in `<checkout path>`, base `<ref>`, head `<full SHA>`, or the working tree of that checkout with these uncommitted paths: `<paths>`.
> - Task source: `<Jira key, issue, or the request verbatim>`. Implementation plan: `<path>`.
> - Instructions: read `<bundle path>` once, or only the excerpts that the caller's subagent rules name. Its header must show `<fingerprint>`; stop on a mismatch.
>
> Run `regression-finder`. Do not edit, stage, commit, or push anything, do not publish comments, and do not start another agent.
>
> Return its report, first line exactly `REGRESSION: NONE`, `REGRESSION: FOUND`, or `REGRESSION: INCOMPLETE`.
