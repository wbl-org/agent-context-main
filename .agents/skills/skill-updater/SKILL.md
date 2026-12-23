---
name: skill-updater
description: Updates, validates, packages, repairs, and Git-synchronizes existing Agent Skills across runtimes. Use to modify, simplify, rename, standardize, or troubleshoot skills, to check one against skill-builder requirements, to turn a durable workflow rule into a skill change, or when an installed skill errs. Cross-cutting changes with routing, docs or scripts are led by agent-context-maintainer.
compatibility: Requires a writable filesystem and Python 3 with PyYAML. Git mirror synchronization requires authenticated repository access.
---

# Skill Updater

## Source of truth

Read `references/SKILL_UPDATER_GUIDE.md` first and follow its reading table. The routed reference files together are authoritative over chat summaries, temporary patches, or general editing habits.

## Routing

- With no explicit skill, group, failure, or maintenance target, do not assume every skill is authorized: limit the work to the skills the current task changed, and ask which skill to update when none is named (the permission profile of Agent Context `docs/permission-profiles.md` decides whether the question may be asked; under `trusted`, stop and report the missing target). A **full-sync** of every skill declared by the manifest needs an explicit request for a full synchronization (bulk mode).
- Use **single-skill mode** when one existing skill is explicitly targeted.
- Use **bulk multi-skill mode** when the user explicitly requests at least two named skills, an unambiguous group, or a full synchronization. Complete the authorized set in one run and hand off each added or modified skill as **Update essentials** defines (archive or local installation).
- Use **failure-recovery mode** when an installed skill causes an error or unintended interruption.
- Use **guide-maintenance mode** when the durable skill-updating process itself must change. Edit the most relevant reference module rather than expanding `SKILL.md`.

When one change spans routing, docs or scripts and skills, `agent-context-maintainer` leads it and hands the skill edits to this skill.

## Execution spine

Use **resolve -> read -> act -> verify -> report**:

1. Resolve the exact target skill, writable source, permitted scope, and required Git mirror.
2. Read the target, the routed guidance, the current skill-builder criteria, relevant repository instructions, and current official specifications.
3. Apply the smallest complete saved change.
4. Reopen, diff-check, normalize the canonical icon, validate, Git-synchronize when required, then package and inspect one archive per added or modified skill, or install locally and verify the installed copies.
5. Report the resulting skill-state counts and the per-skill archive handoff using the exact output contract.

## Update essentials

- Resolve the real writable source before editing. A resource view, generated patch, temporary copy, or chat response is not a persisted update.
- Discover repository-owned `.agents/manifest.yaml` files locally and through authorized repository connectors. Do not conclude that synchronization is optional merely because no manifest exists beside the installed skill.
- Capture a pre-edit baseline, write the smallest complete change, reopen every changed file from the saved source, inspect the saved diff, and validate only after post-save verification succeeds.
- Apply the reusable criteria in `references/skill-builder-compliance.md` without copying unrelated skill-builder behavior into the target.
- When a repository manifest declares required synchronization, persist the complete verified skill through the repository's Git workflow: local-agent profiles follow the Agent Context local-agent baseline (`docs/runtime-profiles/local-agent-baseline.md`) and the pre-push gate, which own commit, push, rereading and archiving.
- Before editing, read the target skill and relevant documentation, use authorized internal connectors as needed, then perform targeted public-web research using current official or primary sources when format, APIs, dependencies, or other changing facts matter. Never send proprietary or non-public information to the public web.
- Keep reusable workflow rules in the skill. Keep project facts in project documentation or memory, user-wide preferences in global memory, and repository-owned conventions in the repository.
- Before validation, ensure every targeted skill contains the canonical `assets/icon.svg`; when it is missing, add the canonical SVG, add missing `interface.icon_small` and `interface.icon_large` references to `assets/icon.svg`, and persist that repair to every required Agent Context mirror in the same run.
- When a local agent installs skills through the repository-managed setup, run that setup and verify the installed copies instead of returning an archive, as defined in `references/validation-and-packaging.md`. For ChatGPT or claude.ai import, package each added or modified skill as its own validated `<skill-name>.zip` and return those archives; never group them in one archive.
- When the change answers a learning-loop cluster, follow Agent Context `docs/learning-loop.md` and end its commit message with the `Learning-Loop-Cluster: <cluster id>` trailer.
- For multiple requested skills, process the full authorized set in one run. Do not pause for per-skill save/install confirmation.
- When a full-sync is requested explicitly, the complete current manifest inventory is authorized; include every managed skill and do not apply inferred-group exclusions.
- Outside an explicit full-sync, exclude `yeet` from broad inferred development-skill updates unless the user explicitly names it.
- If the skill or a delegated skill fails, repair the durable root cause through this workflow and resume the original task from the last safe checkpoint when possible.

## Self-mirror

For this skill, the mirror is `.agents/skills/skill-updater` in `wbl-org/agent-context` on `main`, as `.agents/manifest.yaml` declares; the baseline and the pre-push gate own its persistence.

## Non-negotiable limits

- Do not claim a skill was updated, saved, verified, validated, synchronized, packaged, repaired, or installed unless the corresponding state was observed.
- Do not convert temporary task details into permanent skill rules without a durable reusable need.
- Do not stop at a proposed patch when the user requested an actual update and a writable source is available.
- Do not perform a remote write without resolving the repository, branch, path, current head or blob state, and mutation scope first.
- Use the completion format and quality gates in `references/output-and-safety.md`.
