# Formatting and diff hygiene

- Category: maintainability
- Last observed: 2026-11-12
- Observation count: 21
- Distinct review targets: 20
- Scope: source, tests, SQL, configuration, and documentation changes where unrelated formatting can obscure the functional diff

## Principle
Preserve existing repository formatting and file-ending conventions outside the lines that genuinely need to change, so review attention stays on behavior and intentional edits.

## Review signals
- Unchanged lines are reindented, reordered, or reformatted without a requirement.
- A changed file loses its expected trailing newline or other stable file-ending convention.
- Mechanical cleanup expands the diff enough to hide the actual functional change.
- Generated files, temporary files, build output or files unrelated to the task are added to the change.
- Whitespace-only edits or reordered unrelated lines appear next to the functional change.

## Preferred direction
Limit edits to the smallest necessary region and follow the repository's current formatter, generated-file, whitespace, and line-ending rules. Separate intentional cleanup from functional changes when the repository workflow permits it.

## Validation
Compare the final diff with the verified baseline and confirm unchanged regions are stable, required file endings are preserved, and no generated or formatting-only churn was introduced unintentionally.

## Limits
Repository-required formatters or generated-file updates may legitimately change broad regions. Current repository instructions take precedence over this heuristic.
