# Task Resolution Guide

## Reading table

| Module | Covers | Read |
|---|---|---|
| `target-and-context.md` | target resolution, workspace and plan contracts, and authoritative task context | always, first |
| `implementation-and-commits.md` | implementation scope, specialist delegation, validation, and change boundaries | always, before the first edit |
| `output-and-safety.md` | completion evidence, output format, and safety checks | always, before reporting |

## Responsibility

Use this guide for general repository implementation tasks that do not belong to a narrower specialist. Apply the global source-priority rules rather than maintaining another competing hierarchy here.

Route defects to `bug-fixer`, review-feedback work to `review-follow-up`, CI failures to `gh-fix-ci`, dedicated test work to the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root, advisory reviews to `pr-reviewer`, and commit or publication requests to `yeet`.

A verified workspace and current persisted implementation plan are mandatory before application-file edits. Take the workspace from the caller or the verified configured checkout and the plan from `implementation-planner`; do not reproduce their rules in this guide.
