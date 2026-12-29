# Validation and packaging

## Contents

- Normalize the canonical icon
- Validate the saved source
- Test bundled scripts
- Package individual skills
- Package one archive per manifest skill
- Save/install handoff
- Local-agent installation

## Normalize the canonical icon

Before validation or packaging, run:

```bash
PYTHONDONTWRITEBYTECODE=1 python scripts/ensure_skill_icon.py --manifest <repository>/.agents/manifest.yaml
```

For a targeted update, pass one or more skill directories instead. The normalizer must:

- create `assets/icon.svg` from the updater's canonical icon when it is missing;
- add missing `interface.icon_small` and `interface.icon_large` entries pointing to `assets/icon.svg`;
- leave an existing skill-specific icon file intact;
- report which skills changed;
- treat every repair as a normal skill modification that must be synchronized back to Agent Context before packaging.

## Validate the saved source

Run validation only after post-save rereading and diff verification succeed.

From the skill-updater source, run:

```bash
PYTHONDONTWRITEBYTECODE=1 python scripts/quick_validate.py <path-to-skill>
```

Use `python` (or `py -3`) on Windows; `python3` there can open the Microsoft Store alias instead of Python. Where `python` is not Python 3, use `python3`. Add `--json` for the errors and warnings as JSON, or pass `--manifest <repository>/.agents/manifest.yaml` instead of a path to validate every skill a manifest declares.

The validator must check that:

- the directory contains exactly one root `SKILL.md` entrypoint;
- YAML frontmatter is valid and contains supported fields with valid name, description, compatibility, and metadata values;
- the directory name and skill name match;
- the description accurately states scope and trigger conditions;
- `agents/openai.yaml` exists for ChatGPT-facing packages and referenced icons exist;
- all directly referenced local files exist and stay inside the skill directory;
- reference files remain one level deep;
- every reference longer than 100 lines starts with a `## Contents` list of its sections (reported as a warning);
- every Markdown file in `references/` is reached from `SKILL.md` or from a reference it names (reported as a warning);
- symlinks, caches, bytecode, temporary files, backups, and unresolved placeholders are absent;
- the Markdown body is non-empty and the entrypoint remains reasonably compact.

Also verify manually that:

- the guide's reading table is coherent;
- when the description changed, the behavioral evaluation from `skill-builder`'s evaluation reference ran against the skill's eval set and its results were recorded;
- accepted inputs, outputs, operational basis, boundaries, failure behavior, and completion evidence are clear;
- added or modified scripts pass targeted tests;
- the complete saved skill preserves its intended behavior;
- every required Git mirror file and inventory matches the verified writable source and the final mirror commit SHA is confirmed.

Use current official or bundled validation tooling. When the `skills-ref` package is installed, also run `agentskills validate <path-to-skill>`, and report it as `not-run` when the command is unavailable. Validation must run against the saved source, not a proposed patch or temporary reconstruction.

## Test bundled scripts

When `scripts/quick_validate.py` or `scripts/package_skill.py` changes:

1. run the validator against the current skill;
2. run a negative fixture that proves a malformed or incomplete skill is rejected;
3. package the current skill to a temporary output directory;
4. inspect the archive and compare extracted hashes with the source;
5. confirm no `__pycache__` or other generated artifact remains in the source;
6. keep both scripts identical to the `skill-builder` copies, changing both in the same update; the repository validator tests fail when the copies differ.

## Package individual skills

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 python scripts/package_skill.py <path-to-skill> <output-directory>
```

In a trusted checkout, add `--repository <checkout>` (`package_skills.py` takes it too): the bytecode caches that its Git ignores are then left out of the archive instead of refused.

The packager must:

1. revalidate the verified source;
2. package the complete skill directory, not only changed files;
3. write the archive as `skill.zip` in the output directory, which skill-updater hands to the user renamed `<skill-name>.zip`; `package_skills.py` below writes `<skill-name>.zip` directly, in `.agents/skills-upload` for the Claude session sync;
4. keep the archive at or below 25 MB;
5. include exactly one root skill directory, exactly one `SKILL.md`, `agents/openai.yaml`, and every required resource;
6. exclude unrelated skills, symlinks, caches, bytecode, temporary files, backups, and generated artifacts;
7. inspect the archive after creation;
8. extract it to a temporary directory and compare file inventories and SHA-256 hashes with the verified source;
9. when Git synchronization applies, confirm the archive matches both the verified writable source and the verified mirror contents.

## Package one archive per manifest skill

For ChatGPT or claude.ai import, run:

```bash
PYTHONDONTWRITEBYTECODE=1 python scripts/package_skills.py \
  --manifest <repository>/.agents/manifest.yaml \
  --output-directory <output-directory>
```

The packager keeps one installable `<skill-name>.zip` per current manifest skill in the output directory and nothing else of its own: no grouped archive, manifest, or index. An archive that already matches its skill source is kept; every other skill is validated and packaged with the individual packager, which inspects the archive before it replaces the previous one. It deletes the single-skill archive of a skill the manifest no longer declares and the staging files an interrupted run left behind, and leaves every other file untouched. It prints a JSON summary of the packaged, current, failed, removed, and kept archives and exits with status 1 when a skill failed.

In a local Agent Context checkout, the Claude session sync runs this packager into the checkout's `.agents/skills-upload` folder, which Git ignores, at session start; a skill update committed later in the session is refreshed there by local-agent installation below.

## Save/install handoff

Apply this section unless local-agent installation below applies.

- Return one `<skill-name>.zip` handoff per added or modified skill, and no grouped archive.
- Ensure every linked file exists in the active artifact filesystem before presenting it.
- Do not claim the skills are installed or saved to the user's Skill library until the user completes the UI import action.
- Do not pause between skills in a multi-skill run. Package once after the full authorized set is synchronized and validated.
- Skip packaging only when the user explicitly requests instructions, a proposed patch, or no actual update, or when local-agent installation applies.

## Local-agent installation

When the active runtime is a local-agent profile whose installed skills come from the repository-managed setup, install the update instead of returning an archive:

1. Finish the Git mirror synchronization first; the setup installs only committed content from the persistent checkout.
2. Run the repository setup script from that checkout. It fast-forwards only: when the checkout is dirty in installed inputs, ahead, or divergent, report the blocker instead of resetting, stashing, merging, or rebasing. Use its narrower unrelated-changes option only when every dirty path is outside the installed inputs.
3. Verify every changed skill on every installed surface with `python scripts/verify_skill_sync.py --repository-root <checkout> --compare-root <installed-skills-root> --skill <skill-name>`, adding the runtime profile option the script offers for that client. Only a `match` result counts as installed.
4. Refresh the persistent checkout's `.agents/skills-upload` archives, unless an earlier step of this run already did so, or the session-sync report (`<agents path>/agent-context.skill-sync-report.json`) has `head` equal to the setup commit of step 2 and `skillsUpload.status` `current` or `packaged`: `python setup/claude-local/claude_skill_sync.py skills-upload --repository-root <checkout> --output-dir <checkout>/.agents/skills-upload`. The packager keeps the archives that still match. The command exits 0 even when packaging fails (non-zero only when the helper itself errors), so read the summary's `status`: `failed` or `unavailable` is a warning to report with its `error` and any `failed` entries, not an installation failure.
5. Return no skill archive unless the user asks for one or an import into ChatGPT or claude.ai is the target.
6. Report the setup commit, its errors and warnings, each surface's comparison result, and the repackaged upload archives the user can import in ChatGPT. Bulk multi-skill mode completes the full authorized set in the same run.
