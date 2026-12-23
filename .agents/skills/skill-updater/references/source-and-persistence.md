# Source and persistence

## Resolve the writable source

Before editing, locate the actual writable source directory for the target skill.

- Confirm that it contains the current `SKILL.md` and referenced files.
- Distinguish the installed source from read-only resource views, caches, exports, temporary copies, generated archives, and similarly named directories.
- Do not assume a resource URI is writable.
- Verify filesystem permissions and required runtime dependencies before mutation.
- If no writable source exists, report the exact blocker and do not present intended text as a completed update.

## Discover required Git mirrors

Do not limit manifest discovery to the installed skill directory.

1. Check the target source and its owning workspace or repository for `.agents/manifest.yaml`.
2. Use authorized Git connectors to inspect known or accessible repository manifests when the local source is an installed copy without repository metadata.
3. Match the exact target skill name in the manifest and read its repository, branch, root, path, synchronization requirement, and verification rules.
4. Prefer exact configured locations over broad repository searches.
5. If multiple manifests claim the same skill, resolve ownership from repository instructions and current source history; do not write to all candidates blindly.
6. If a manifest cannot be inspected, disclose the limitation and do not claim mirror synchronization was unnecessary.

For `skill-updater`, inspect `wbl-org/agent-context/.agents/manifest.yaml` on `main` and synchronize `.agents/skills/skill-updater` when it remains the declared target.

## Capture a baseline

Before the first write:

- record checksums, a version-control snapshot, or an equivalent complete baseline for the files that may change;
- preserve a recoverable copy when restructuring several files;
- record the current remote branch head and existing target file or tree state when Git synchronization is required;
- ensure a no-op, stale-head update, or wrong-path write cannot be mistaken for success.

## Write the complete local change

- Apply the smallest complete change that satisfies the durable request and skill-builder audit.
- Write every changed file to the resolved source.
- Do not stop at a patch proposal or replacement text when the user requested an actual update and writing is possible.
- When an exact replacement is appropriate, verify the anchor against the current saved source first.
- Prefer structural or line-based edits when formatting may vary.
- After an anchor mismatch, inspect current content and correct the operation instead of repeating the same brittle command.
- Quote literal shell patterns containing backticks, dollar signs, parentheses, brackets, globs, or other metacharacters. Prefer fixed-string matching when verifying literal text.

## Synchronize the required Git mirror

When a repository-owned manifest declares `sync.required: true` for the target skill:

1. Read the configured repository, branch, root, skill path, and synchronization policy before writing.
2. Treat the verified writable source as the editing source of truth and the Git mirror as a mandatory persisted copy.
3. Compare the complete local and remote skill inventories. Add new files, replace changed files, and remove stale mirrored files so the directories match exactly.
4. Preserve the current branch head and blob or tree state. Serialize writes to a shared repository and path.
5. In an Agent Context checkout, after the last validated skill change and before the commit, run `python scripts/verify_skill_sync.py --repository-root . --write-lock` once and commit `.agents/skill-sync-lock.json` with the skill files. Run it again, and commit the lock, after a later skill correction or after a merge that brings other skill changes or a lock conflict. Never push a skill change whose lock `python scripts/verify_skill_sync.py --repository-root .` refuses.
6. Prefer one atomic commit for the complete skill through local Git and the pre-push gate; a remote write through a contents API is not a persistence path of the local-agent profiles.
7. Never force-update a branch or overwrite concurrent changes blindly.
8. Use a concise commit message scoped to the skill. Use the authenticated user's configured commit identity when the tool supports it.
9. Update the manifest or skill index only when the repository uses it and the actual skill inventory or status changed.
10. Reopen every mirrored file, compare hashes or exact contents with the verified local source, confirm no stale remote file remains, and verify the final commit SHA and branch head. In an Agent Context checkout, `python scripts/verify_skill_sync.py --repository-root . --compare-ref origin/main --skill <name>` does this comparison against the pushed commit; add `--source-root <dir>` when the verified source lives outside the checkout.
11. Treat any required write, reread, comparison, inventory, or commit-verification failure as an incomplete update.

Do not claim that a runtime copy (ChatGPT or claude.ai) is installed merely because the Git mirror was updated; installation still requires importing the validated archive.

## Reopen and verify saved state

After every local write:

1. Reopen every changed file from the writable source.
2. Confirm requested wording and structure are present.
3. Confirm superseded, conflicting, placeholder, cache, and backup content is absent.
4. Compare the saved state against the baseline.
5. Inspect the actual diff or equivalent comparison and verify that only intended files and lines changed.
6. Confirm local references, metadata paths, scripts, and routing remain coherent.

A comparison tool returning a difference status is not necessarily a command failure. Normalize expected nonzero statuses or use a comparison method that reports differences without failing the workflow.

If a write or saved-state check fails, diagnose the path or operation, correct it, and repeat the write-and-verify cycle. Do not validate, synchronize, or package until local saved-state verification succeeds.
