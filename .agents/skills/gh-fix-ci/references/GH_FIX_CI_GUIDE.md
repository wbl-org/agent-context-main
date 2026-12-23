# GitHub Actions CI Fix Guide

This guide routes GitHub Actions diagnosis and fix coordination.

## Reading table

| Module | Covers | Read |
|---|---|---|
| `workflow-and-routing.md` | modes, ownership boundaries, delegation, and failure recovery | always, first |
| `target-and-context.md` | authentication, exact target resolution, repository context, and freshness | always |
| `checks-and-logs.md` | complete failure discovery, log collection, classification, and redaction | always |
| `validation-and-recheck.md` | reproduction-command selection for the failure ledger and the handoff, delegated validation, and current-head CI rechecking | always; apply the recheck section after a change |
| `output-and-safety.md` | output formats, mutation boundaries, and completion checks | always, before reporting |

## Core purpose

Use this skill for pull-request checks that run in GitHub Actions. It diagnoses every current in-scope failure, identifies the responsible layer, routes repository work to the specialized implementation skill, and verifies the resulting CI evidence against the current PR head.

Use the GitHub app for PR and repository context. Use `gh` or equivalent Actions API access for checks and logs.
