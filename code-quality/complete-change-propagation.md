# Complete propagation of a changed rule or contract

- Category: maintainability
- Last observed: 2026-11-12
- Observation count: 30
- Distinct review targets: 18
- Scope: instructions, skills, references, READMEs, setup documentation, evaluation tasks, mirrors, and code consumers that restate or depend on a rule, term, path, flag, or contract that the change renames, moves, or redefines

## Principle
A change to a rule, term, or contract is complete only when every place that restates, links, tests, or depends on it says the same thing. One stale copy reintroduces the old behavior for whoever reads it.

## Review signals
- The diff edits a rule's owner file but no other file that names the rule, its old wording, or its old path.
- A README, setup guide, skill reference, or mod README still describes the earlier behavior.
- An evaluation task or fixture still expects the earlier behavior.
- A rename leaves the old identifier in links, anchors, scripts, or tests.
- A column type, precision or scale widens in one object while procedures, casts, formatting and screens that read it keep the old assumption.
- A user-visible string or resource key is added in one language or resource file but not in every maintained one.
- A generated or built artifact that the deployable package contains (a built frontend bundle, a staged output folder) is not rebuilt or restaged after the source changed.

## Preferred direction
Before review, search the whole repository for the old term, the old wording's key phrase, the old path or anchor, and each consumer the owner file names; update each copy or replace it with a link to the single owner. Rerun the evaluations and tests that encode the rule.

## Validation
The search for the old term returns only intended history; link and coverage checks pass; affected evaluations and tests pass on the new rule.

## Limits
Historical records, changelogs, and immutable logs keep the old wording by design. A deliberate transition period may keep both terms when the change says so.
