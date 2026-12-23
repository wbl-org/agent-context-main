# Skill Updater Guide

This file is the index and reading table for the Skill Updater skill. The referenced files together are the authoritative workflow.

## Reading table

| Module | Covers | Read |
|---|---|---|
| `workflow-and-routing.md` | modes, execution spine, instruction priority, ambiguity resolution, research, and capability preflight | always, first |
| `source-and-persistence.md` | writable-source resolution, manifest discovery, baselines, writing, Git synchronization, rereading, and saved-state verification | always |
| `skill-builder-compliance.md` | reusable skill-builder and Agent Skills quality criteria, including behavioral evaluation, that every update must audit | always |
| `content-and-structure.md` | durable-content boundaries, compact skill structure, frontmatter, UI metadata, references, scripts, assets, and comprehension anchors | always |
| `failure-recovery.md` | failure-driven maintenance, root-cause repair, and resuming interrupted work | in failure-recovery mode |
| `validation-and-packaging.md` | deterministic validation, script testing, archive creation and inspection, mirror comparison, install handoff, and local-agent installation | always |
| `output-and-safety.md` | required reporting, honest state language, completion gates, and quality checklist | always, before reporting |

## Core purpose

Maintain existing Agent Skills for ChatGPT, Claude, Codex, and GitHub Copilot without confusing reusable workflow rules with project memory, repository documentation, user preferences, or temporary task context.

A full synchronization of every skill declared by the current Agent Context manifest needs an explicit request; without an explicit skill, group, failure, or maintenance target, limit the work to the skills the task changed or ask which skill to update. Apply only required changes, validate and synchronize the complete inventory, then return one validated `<skill-name>.zip` per added or modified skill, never grouped in one archive, when ChatGPT or claude.ai import is targeted.

An update is complete only after the changed files are written to the real writable source, reopened from that source, compared with the pre-edit state, validated against the current skill-builder criteria, synchronized to every required Git mirror, and either packaged and inspected or, under local-agent installation, installed and verified against the mirror.
