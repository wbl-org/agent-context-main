# Repository projections

> Owner: `wbl-org/agent-context` agent configuration
> Scope: publication and releases of the derived repository `wbl-org/agent-context-main`, and upstreaming of its contributions
> Resolved in: no bundle inline; every bundle lists it under `Load on demand` with a stage-7 trigger

Companion to [`../.agents/skill-maintenance.md`](../.agents/skill-maintenance.md), which keeps the synchronization profiles and their bootstrap script.

## Derived repository projection publication

Repository publication is a separate mechanism. [`../scripts/publish_repository_projection.py`](../scripts/publish_repository_projection.py) never writes into an existing filesystem destination. It builds a complete Git tree directly from the blobs and modes of one exact source commit, using that commit's ordered profile rules, then publishes only this canonical mapping:

- `wbl-org/agent-context-main` <- `public`

`wbl-org/agent-context-main` is the public version of Agent Context, licensed Apache-2.0 (`LICENSE`). The owner decided on 2026-12-21 that it is meant to be publicly readable; on 2026-12-22 its GitHub visibility was still `private`. Only the owner changes that setting, after the already published commits, tags, release archives and any rescue refs pass the [check for prior exposure](#core-distribution-and-optional-extensions) under the current denylist: opening the repository exposes all of them and cannot be undone.

Its `public` profile is projection-only (not a `sync_repository_content.py` profile) and keeps company and personal data out in four ways:

- **Path rules:** `../.agents/public-paths.txt`, same syntax as the synchronization profiles; unlike `company-internal`, skills and mods stay eligible.
- **Content denylist:** `../.agents/public-denylist.txt` holds case-insensitive regular expressions, read from the same source commit as the rules. Every eligible file whose path or text matches one is dropped, its text read as UTF-8 and as every reading of the sensitive-content scan, so UTF-16 and UTF-32 text too; a match inside one skill (`.agents/skills/<name>/`), skill evaluation (`.agents/skill-evals/<name>/`) or mod (`claude-mods/<name>/`) drops that whole directory, whatever the case of its path. A shared document must therefore stay generic: an organization-specific fact belongs in the repository context (`.agents/repository/<repo>/`), which is never published. The publication payload lists every excluded path (`excludedPaths`). The upstream script refuses a contribution to any excluded path or to any file of a withheld skill, skill evaluation, or mod directory. The text is also matched with the seams of adjacent string literals removed (`"a" + "b"`, `"a" "b"`, `"a" + f"b"`, `"a"f"b"`, across a line break or a continuation), so a term a file assembles from parts is dropped as the one term it spells. A short term is written as an identifier pattern (with the neighbouring characters each pattern excludes, so that, for example, a hash that contains it is not dropped), not as a bare word, so it is usually denied where a separator such as `_`, `-` or a space sets it apart (`Name_Setup`, a ticket slug); prefer a full term without separator when one exists; a ticket key pattern denies only the spellings it writes, so write it with an optional dash when both forms must go. Registry pruning and the commit message and author checks match the plain text only. Source tests that need an organization term use invented ones with their own fixture denylist, never the real file; the real file is checked by `scripts/tests/test_public_denylist_rules.py`, which is not published. Add a term to the denylist before it can appear in source.
- **Pruned registries:** `.agents/instruction-index.json`, `.agents/manifest.yaml`, `.agents/permissions.json`, `.agents/repository-aliases.json`, `.agents/routing.json` and `setup/required/environment.json` are exempt from the file-level denylist and are published pruned instead (`PROFILE_PRUNED_REGISTRIES`). A JSON key, string value, or whole list element, and a YAML list item with its nested lines (inner items judged first), is removed when it matches the denylist or names a withheld skill (a value or path segment equal, whatever its case, to the directory name of a source skill that is not published). A pruned JSON registry is rewritten with two-space indentation. A registry that still matches after pruning is withheld. The payload lists pruned registries as `rewrittenPaths`, and the upstream script refuses contributions to them.
- **Links to withheld paths:** in every published Markdown file, a relative inline link or image whose target is a file or directory the profile does not publish is replaced by its text, so the public tree has no broken relative link; links inside fenced or inline code, absolute URLs, anchors and links that leave the repository are kept. A file whose text matches the denylist once its links are removed is withheld. The payload lists each rewritten file in `rewrittenPaths`, so a contribution to it is refused and lands in the source instead. Source files keep their links.
- **Filtered replay:** the profile replays source commits (see below), and every replayed tree goes through the same content exclusions, registry pruning and link reduction as the published snapshot, so no intermediate commit holds a withheld file. Each commit keeps its source message, author name and dates; `../.agents/public-author-emails.txt` (`<source e-mail> <public e-mail>` per line, read from the requested source commit, never published) maps the author e-mail to a GitHub noreply address, and an unmapped e-mail is kept only when it is a GitHub noreply address. A message, author name, or e-mail that matches the denylist falls back to the fixed message `chore(projection): publish public from <source-sha>`, the publisher name, or the publisher e-mail (`actions@users.noreply.github.com`).

The target repository is generated and read-only. The publisher replays the source history instead of merging the target. The owner kept this replay over one snapshot per release on 2026-12-21 (issue #410); reconsider it once publication resumes, with the failure data of the new runner:

- The target's current `main` commit supplies only the parent of the next projection commit; its files are never merged, rebased or copied into the desired snapshot.
- If the expected tree already matches, publication is a verified no-op.
- Otherwise the publisher finds the newest projection commit among the target head's ancestors and the source commit that commit names. When that commit is an ancestor of the requested commit, every commit of `rev-list --reverse --topo-order <previous>..<requested>` is applied in a private index started from the previous projection, under the requested commit's rules, and the tip is pushed without force.
- Each commit applies only its own change against its first parent, limited to the included paths: a merge brings in only what its first parent lacked, and a session branch that merged `main` does not appear to revert published work. A commit that changes no projected path is omitted.
- Each replayed commit keeps its source message, author name, e-mail and date (filtered, above), takes the source committer date and keeps the publisher committer identity; the publication workflow therefore checks out the full source history.
- The requested commit closes the chain with the exact snapshot tree whenever the replayed tree differs from it. Otherwise the last replayed commit already carries that tree and names the requested commit in a `Projection-Snapshot: <source-sha>` trailer, so the next publication starts from it. Only the last commit of a chain is guaranteed exact; intermediate trees are not in general the projection of their own source commit.
- Without a usable previous source commit (a first publication, a commit missing from the source history, or one that is not an ancestor of the requested commit), the chain is one commit for the requested commit; a target without a branch receives a root commit carrying that commit's message and author.
- The JSON payload lists the source commits that produced target commits as `projectedSources`.
- A stale-parent rejection causes a refetch and a rebuilt chain on the new parent.
- Every successful or no-op result is followed by an exact target tree, path inventory and exclusion check, so newly excluded or manually added files cannot survive on the target `main`.

Manual content is flagged before it leaves the published tree; the projection commit keeps the replaced head as its parent, so manual commits stay in the target history while their content disappears from the tree.

- A projection commit has one parent (none for a root commit), the publisher committer identity, and a message that ends with the trailers `Projection-Source: <source-sha>` and `Projection-Profile: <profile>`, optionally followed by `Projection-Snapshot: <source-sha>`, joined to a final trailer block of the source message when there is one. The exact message `chore(projection): publish <profile> from <source-sha>` is also recognised. Any other target head is foreign.
- Before an attempt replaces a foreign head, the publisher pushes that head without force to `refs/heads/rescue/<head-sha>` on the target and reads the ref back; a rejection or mismatch stops the attempt before `main` changes. A no-op attempt rescues nothing, but refs rescued earlier in the same run are still reported.
- The result lists every rescued ref (`rescuedRefs`) and the command still exits `0`: it names each ref on stderr and, under GitHub Actions, as a warning annotation and a job-summary entry; an unwritable job summary is reported on stderr without failing the run. A later failure names the refs already preserved.
- The rule guards against accidental direct pushes and is not a security boundary against a forged commit.
- Rescued commits are upstreamed into this source repository like a derived-repository pull request; the derived repository never merges them. The publisher never deletes rescue branches: delete one on the target once its content is upstreamed or deliberately discarded.

[`../scripts/upstream_projection_contribution.py`](../scripts/upstream_projection_contribution.py) upstreams one open derived pull request (`--pull-request <n>`) or one rescued head (`--rescue-ref <sha>`) into this source repository, run from the local checkout:

```powershell
python scripts/upstream_projection_contribution.py `
  --derived-repository wbl-org/agent-context-main `
  --pull-request 7
```

It needs Git 2.40 or later.

- It fetches the contribution, without writing `FETCH_HEAD`, into temporary `refs/upstream-work/*` refs removed in every outcome; a pull request whose head moved after its metadata was read is refused.
- The base is the merge base with the derived `main` for a pull request, so merged newer projections drop out. For a rescued head it is the newest projection commit among the head's ancestors, so a `git pull` that merged a newer projection is handled too.
- The base must be a genuine projection commit whose tree equals the recomputed projection of the source commit its message records (the snapshot trailer's commit when present, otherwise the source trailer's); that source commit must be available locally. A replayed commit inside a chain can carry a tree that differs from its own source commit's projection, and such a base is refused.
- The net diff from base to head becomes one commit on that source commit, built in a private index from the contribution's blobs and modes. The script refuses an empty diff, submodule entries, and paths the profile excludes at that source commit, whatever their case.
- Sensitive paths, whatever their case, additionally require `--allow-sensitive`; `UPSTREAM_SENSITIVE_PREFIXES` and `UPSTREAM_SENSITIVE_PATHS` in [`../scripts/classify_changed_paths.py`](../scripts/classify_changed_paths.py) define them.
- The subject is the pull-request title read through `gh`, which must be a Conventional Commit subject without a Jira key; `--subject` overrides it and is required for a rescued head.
- Author and committer come from the local Git configuration; every other author of a non-projection contribution commit gets a `Co-authored-by` trailer, and `Upstream-From`, `Upstream-Head` and `Upstream-Base` trailers record the provenance.
- A closed pull request, or an existing `refs/upstream/<derived-repository-name>/<pr-n|rescue-sha>` ref, is refused.

The commit is stored only at that `refs/upstream/...` ref: the worktree, the index, and every branch stay untouched, and nothing is pushed or commented on. Before the ref is created, an in-memory merge against the local `main` (or `--landing-branch`) reports whether it applies cleanly or which paths conflict. Land it with `git cherry-pick <ref>`, then follow the normal review and push lifecycle, and delete the ref afterwards. The next projection publishes the change to the derived repository, where the contributor's pull request is closed by hand.

The source workflow [`.github/workflows/publish-derived-repositories.yml`](../.github/workflows/publish-derived-repositories.yml) runs on manual dispatch and on pushes to `main` that change a path outside `logs/Development/**`, `logs/PR_Reviewer/**` and `docs/audits/**` (a README anywhere always counts). Job-level concurrency serializes runs per target repository. Authentication comes from a GitHub App installed in the `wbl-org` organization on the derived repository with `contents: write` and `workflows: write`, configured through source-repository secrets `PROJECTION_APP_ID` and `PROJECTION_APP_PRIVATE_KEY`. Each copied source-only workflow also checks that `github.repository` is exactly `wbl-org/agent-context`, so projection pushes cannot recursively publish releases or republish the derived repository.

## Derived repository releases

`wbl-org/agent-context-main` mirrors every source release: the same `vX.Y.Z` tag, on the derived commit that carries the exact projection of the source tag's commit, with a GitHub Release whose asset `agent-context-main-vX.Y.Z.zip` is the `git archive` of that commit under the single top-level directory `agent-context-main-vX.Y.Z/`, its ZIP comment the derived commit SHA. The derived repository has no versioning of its own.

[`.github/workflows/publish-derived-repository-releases.yml`](../.github/workflows/publish-derived-repository-releases.yml) runs in the source repository after each successful run of the source release workflow or of the projection workflow, whichever finishes last, and on manual dispatch with an optional `tag`. Runs are serialized without cancelling one in progress, authenticate with the projection GitHub App (`contents: write`), and use [`../scripts/publish_projection_release.py`](../scripts/publish_projection_release.py), which reuses the projection rules and [`../scripts/publish_release.py`](../scripts/publish_release.py):

- Without `--tag`, it takes the three highest source version tags; each is mirrored oldest first.
- It recomputes the projected tree of the tag's commit and takes the newest first-parent projection commit of the derived `main` with that tree. Tree equality also matches a source commit whose projection was a no-op or was replayed inside a later chain.
- A tag without such a commit is `pending`: the next projection run publishes it. A tag named with `--tag` fails instead.
- A tag whose commit has no rule file for the profile is `predates`: it was never projected under that profile and is skipped without failing the run.
- A derived tag already on a projection commit with that tree keeps its release, or gains a missing release or archive; a derived tag on another commit fails and is never moved.
- A failed tag is reported and the run fails at the end, after the other tags were mirrored.
- The release is marked latest only when its tag is the highest version tag of the derived repository.

Source releases older than the first projection have no matching derived commit and are never mirrored.

## Core distribution and optional extensions

The source checkout is the private governance and maintenance distribution, not a minimal installer package. The public projection is the generic distribution boundary; neither the private release archive nor the `repository-content` synchronization profile is a public export. Keep the following inventory when changing any of these boundaries:

| Component | Consumers and installation boundary | Distribution |
| --- | --- | --- |
| General skills, shared instructions, setup adapters and supporting scripts | Root skill manifest, instruction resolver, local setup and repository checks | Source, private archive and eligible public projection |
| `.agents/repository/` and `.agents/skills/repositories/` | Repository scope resolver, extension manifests, skill lock and setup. Scope instructions are selected by repository identity; private setup installs core skills and explicitly opted-in repository scopes in the shared catalog. Claude-native setup places repository skills in matching configured checkouts; global fallback requires the same explicit opt-in. | Private source and archive; explicitly excluded from public projection and company-internal sync |
| Self-hosted runner setup and administration documentation | Maintainers explicitly provisioning or maintaining self-hosted CI; not the local-agent installer. CI runner labels and workflow dependencies remain unchanged. | Optional private infrastructure; excluded from public projection |
| `docs/audits/instruction-context-budget/` | Fixed baseline and dispositions inputs of the instruction rule ledger and repository checks | Retain both tracked inputs in private source and archive; excluded by audit path rules in public and synchronization profiles |
| `scripts/agent_token_experiment.py` | Explicit offline experiment commands and their unit tests; no model execution or installer requirement | Optional reproducibility tooling, retained in source and eligible public projection |
| Historical reports and benchmark outputs | Maintainer evidence, not installation inputs | Private evidence store when no validator depends on the files; keep reproducible fixtures and immutable ledger inputs in source |

The private archive follows the tagged tree and its export attributes, not the public path rules. The `repository-content` profile still carries project extensions and infrastructure; the `company-internal` profile omits skill descendants and repository context but is not a sanitized public projection. Historical instruction assessment reports have already moved to the evidence store; see instruction context budget. Do not move its fixed baseline or dispositions, change the private source manifest inventory, or remove CI fixtures merely to reduce package size. The local installation selection preserves the complete source manifest, lock and routing while validating the selected shared and native surfaces.

Before moving a component, compare the source tree, both synchronization profiles, the private archive and the public projection inventories. Confirm registry pruning for withheld skills, the unchanged core skill inventory, scope and setup parity, and the checks that consume any retained fixture. Do not publish private evidence, credentials or proprietary source through a public path; use the explicit path exclusions and content denylist together. No additional repository is required for this logical separation.

The new public path exclusion protects newly generated snapshots and replayed trees, but does not redact commits already published under earlier rules. Publication retains the previous target head as a parent, and the release publisher does not move existing tags; existing release archives may also retain the old contents. Check historical commits, tags, release archives and any rescue refs separately for prior exposure. Treat confirmed exposure as a privacy incident requiring a separate response, not as resolved by a clean current tree.

## External synchronization profiles

- `.agents/company-internal-paths.txt`: canonical exclusions for external project repositories; repository-relative globs, one per line; excludes `.cache/**`. Files directly under `.agents/skills/` stay eligible; descendants of skill subdirectories do not.
- `.agents/repository-content-sync-paths.txt` (`repository-content` profile): all tracked content except development and review logs, audits, and `.cache/**`. Patterns exclude, `!` re-includes, last match wins; `README` and `README.*` stay at every depth of other excluded trees; no cache file is re-included; no development-log exception.
- [`sync_repository_content.py`](../scripts/sync_repository_content.py) `<destination> --profile repository-content|company-internal` clones `wbl-org/agent-context` `main` (`--repository <git-url-or-local-path>`, `--ref <branch-or-tag>`; `--repository-root <local-path>` alias) into private staging, applies the profile to the full tracked file set, and accepts only a missing or empty destination (non-empty: rejected unchanged). It leaves only selected tracked files; on failure it cleans its own paths, keeps an absent or empty destination, and never overwrites concurrently appearing content.
