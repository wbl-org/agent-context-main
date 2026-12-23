# Output and safety

## Output contract

For a ChatGPT or claude.ai archive handoff, output only the following lines, in this order, and omit any status line whose count is zero:

```text
- <count> skills ajoutés
- <count> skills modifiés
- <count> skills supprimés
- <count> skills à jour

Télécharger <skill-name>.zip
```

Write one download line per added or modified skill, sorted by skill name, and make each one a link to that skill's verified archive. Do not add headings, explanations, validation details, caveats, or closing prose around this format.

Classify skills against the resolved Agent Context baseline and target runtime state:

- **ajoutés** — managed skills present in the current Agent Context manifest but absent from the compared installation/baseline;
- **modifiés** — managed skills whose functional content changed or that received an automatic canonical-icon repair;
- **supprimés** — previously managed skills intentionally removed from the current Agent Context inventory;
- **à jour** — current managed skills whose content required no change.

For repository-managed local-agent installation where no archive is requested, use the same non-zero status lines, omit the download line, and name the archives that the skills-upload refresh repackaged for ChatGPT import, if any.

## Honest status language

Do not use completed language such as updated, saved, verified, validated, synchronized, packaged, repaired, or installed unless the corresponding operation actually succeeded and was observed.

Distinguish clearly between:

- a proposed edit;
- a persisted local source edit;
- a reread and diff-verified local edit;
- a remote Git mirror commit;
- a remote mirror reread and exact comparison;
- a validated skill;
- a behavior evaluation with recorded evidence;
- a packaged and inspected archive;
- an archive offered for installation;
- a skill actually installed by the user;
- a local-agent installation verified against the mirror.

## Completion gates

Before delivery, confirm that:

- the actual writable source was used;
- filesystem, runtime, dependency, connector, authentication, target, and mutation capabilities were checked;
- the owning `.agents/manifest.yaml` was discovered locally or through authorized repositories rather than assumed absent;
- the current relevant `skill-builder` criteria were read, or an explicit access limitation was reported;
- a pre-edit baseline and current remote concurrency state exist;
- required changes produced a real saved difference;
- every changed file was reopened from the saved source;
- superseded, conflicting, placeholder, cache, backup, and generated content was removed;
- only intended files and lines changed;
- the skill remains focused and triggerable;
- required frontmatter, UI metadata, and comprehension anchors are valid;
- every reference and asset exists and is directly reachable;
- useful existing behavior was preserved;
- target and relevant repository documentation were read before editing;
- authorized internal connectors were used when needed for target, manifest, mirror, or company context;
- targeted current official public research was completed when changing external facts mattered;
- no proprietary or non-public information was sent to public sources;
- no temporary task detail became a permanent rule without justification;
- no unused generated file, symlink, cache, bytecode, or temporary artifact remains;
- every added or modified script was tested, including a negative validation case when validator or packager code changed;
- validation passed against the saved source using the bundled validator;
- when the description changed, the behavioral evaluation ran and its results were recorded;
- every required Git mirror write was serialized or atomic, committed without overwriting concurrent changes, reopened, inventory-compared with the writable source, and associated with a verified final commit SHA and branch head;
- when archives are handed off, each one is named `<skill-name>.zip`, contains exactly that one validated skill, and matches its source and mirror inventories, and no grouped archive is produced;
- when archives are handed off, every handoff link points to an existing file in the active artifact filesystem;
- at most one archive per added or modified skill is returned, and none under local-agent installation;
- under local-agent installation, every changed skill matches the mirror on every installed surface;
- broad development-skill updates excluded `yeet` unless explicitly named;
- the archive-mode final response contains only the non-zero status lines and the per-skill download lines.

If any gate fails, correct the source or report the exact blocker. Do not overstate completion.
