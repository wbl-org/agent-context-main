# Sample Prompts

Use these concise prompts to start skill work.

## New workflow skill

```text
Create a skill that turns meeting notes into reviewable Jira task drafts. Inputs are pasted notes or a Confluence page. Extract assignee, action, context, and due date when present. Show the proposed tasks before creating anything, require approval for the write, and verify the created issues afterward.
```

## Repository workspace skill

```text
Create a skill that prepares an isolated repository workspace for a task. Accept a repository URL plus an optional Jira task, PR, or branch. Reuse a suitable clean checkout when possible; otherwise clone or create a worktree, read repository instructions, validate the target branch, and return the verified path without modifying application files.
```

## Artifact skill

```text
Create a skill that generates a monthly operating review from a retained presentation template. Preserve the template design, populate only supported sections from supplied data, render every slide, inspect for overflow and overlap, iterate until clean, and return the final presentation.
```

## Connector-backed edit skill

```text
Create a skill that edits an existing design through a transaction-based connector. Resolve the design, state supported and unsupported operations, preview the exact changes, require approval before committing, and reread the saved design after commit.
```

## Uploaded archive validation

```text
Validate this uploaded skill archive. Confirm it contains exactly one skill, inspect its instructions and scripts, report validation errors without packaging on failure, and return exactly skill.zip only when the saved source passes validation.
```
