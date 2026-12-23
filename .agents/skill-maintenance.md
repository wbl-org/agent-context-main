# Skill maintenance and repository synchronization

Companion to [`README.md`](README.md). A mutation changing installed or mirrored skill sources, a skill manifest, or the skill-sync lock passes `--mode mutation --mode skill-maintenance`.

## External synchronization profiles

Profiles, boundaries and `sync_repository_content.py`: [`repository-projections.md`](../docs/repository-projections.md#external-synchronization-profiles); update the affected profile list in the same mutation that moves a synchronization boundary.

## Development-skill registry

Membership and classification: [`development-comment-policy.md`](development-comment-policy.md#development-skill-registry). `python scripts/register_skill.py <name>` declares a new mirrored skill in the manifest `skills` inventory (`--group development`: also in that group; `--eval-set`: an empty eval set; `--effort <level>`: its `skillEfforts` level when no route owns it), writes the lock, and runs `scripts/check_governance_registry.py` (the `governance` check of `scripts/run_checks.py`): group membership across manifests, each skill's `SKILL.md`, route owners, every instruction-index and repository-scope path, and lifecycle flags.

## Skill source layout

Root-manifest and protected-extension entries are the authoritative skill roots: `.agents/skills/<skill>` for general and cross-repository skills, `.agents/skills/repositories/<owner>__<repository>/<skill>` for repository-owned ones; container directories hold no `SKILL.md`. Grouping never changes names or discovery: setup exposes each entry at `<installed-skills-root>/<skill-name>`.

## Native skills and adapters

An application repository's skill owns its procedures; the Agent Context skill paired with it is a thin adapter, allowed duplication and never a copy. [Policy and setup classes](../setup/README.md#native-skills-and-adapters).

## Skill synchronization

Durable changes to an existing skill go through `skill-updater`. Synchronize every persisted `.agents/skills/**` change to the root manifest's repository and branch in the same mutation; discovery reads the root inventory plus every manifest matched by `skill_manifests`; a local-agent profile then installs it through local setup, others package one validated archive for import. Reopen saved files and verify content before reporting completion. A changed source, mirror or package is not an installed skill: report installation only after the installed copy is verified or the user imported the archive.

## Deterministic skill verification

- `.agents/skill-sync-lock.json` holds `sha256-tree-v1` digests and file counts of manifest-declared mirrors and refuses an undeclared skill directory. After the task's last validated mirror change, run `python scripts/verify_skill_sync.py --repository-root . --write-lock` once; never after intermediate edits. A Claude model for a skill goes in the `skillModels` mapping of `.agents/routing.json`, never in `SKILL.md`: setup projects it into the Claude-native copy.
- The `Check Agent Context` workflow runs `python scripts/run_checks.py` (`quick_validate.py`, the lock, `governance`) and `Test Agent Context` the skill-script and unit tests covering the change ([`../setup/README.md`](../setup/README.md#repository-checks)); their triggers and the rule that a local session runs neither are in the [local-agent baseline](../docs/runtime-profiles/local-agent-baseline.md).
- `--compare-root` and `--compare-ref` exit codes and output: [maintenance](../docs/agent-context-maintenance.md#skill-sync-verification-output).
