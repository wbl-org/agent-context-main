# Agent Context versioning and releases

> Owner: `wbl-org/agent-context` release automation
> Scope: version numbers, release triggers, release notes, the release archive, and recovery for `wbl-org/agent-context`

Agent Context versions are Git tags named `vMAJOR.MINOR.PATCH`, each paired with a GitHub Release. The first release is `v1.0.0`; earlier history is folded into that baseline. [`.github/workflows/publish-agent-context-release.yml`](../.github/workflows/publish-agent-context-release.yml) publishes releases: [`scripts/agent_context_release.py`](../scripts/agent_context_release.py) owns every versioning decision, and [`scripts/publish_release.py`](../scripts/publish_release.py) creates and verifies the tag and the release through the GitHub API.

## When a release is published

The release workflow is held disabled: the rules below apply once it runs again.

- Every push to `main` publishes one release covering all unreleased commits up to the pushed head. Plans and logs live in the [evidence repository](evidence-store.md), so `main` receives no `logs/**` change; the workflow's `paths-ignore` still skips that path.
- Runs are serialized. A queued run whose head is already covered by a newer release publishes nothing (`superseded`).
- [`scripts/classify_changed_paths.py`](../scripts/classify_changed_paths.py) owns this path rule for the release planner and the pre-push review gate; `python scripts/classify_changed_paths.py --range <base>..<head>` reports `releaseRelevant` for the commits of a push, judged one commit at a time; it judges a merge by its first-parent diff, where the planner skips merges. A test keeps the workflow `paths-ignore` list equal to it.

## Version increment

The highest level among the unreleased release-relevant commits wins, within the minor-release budget below; merge commits are skipped because the commits they bring in are classified directly.

| Commit | Level | Example from `v1.4.2` |
|---|---|---|
| `type!: …` subject or `BREAKING CHANGE:` / `BREAKING-CHANGE:` footer line | major | `v2.0.0` |
| `feat: …` | minor | `v1.5.0` |
| any other type (`fix`, `docs`, `refactor`, `chore`, `ci`, `test`, …) or a non-conventional subject | patch | `v1.4.3` |

A **pull request merge** raises the floor to minor: when the unreleased first-parent history holds a release-relevant merge commit whose subject is GitHub's `Merge pull request #N …` (judged by its first-parent diff, like the release-relevance rule), a release that the table above would make a patch becomes a minor release (`v1.4.3` → `v1.5.0`). A breaking change stays major, and the minor-release budget below applies unchanged, so a pull request merge that would exceed it becomes the consolidating major release. A direct push, a squash commit, or a merge that is not a GitHub pull request merge keeps the table's level. The plan lists the qualifying merge SHAs under `pullRequestMerges`; the level of an already tagged head never changes on a rerun.

Commit subjects follow the Conventional Commit convention required by `.agents/preferences.md`. Mark a change that breaks existing consumers of Agent Context (renamed or removed contracts, scripts, paths, schemas, or required workflow steps) with `!` so that it receives a major version, and state in its `BREAKING CHANGE:` footer what consumers must do: the release notes print that text as the required action. A breaking change already merged without that mark is declared, before its first release, by a later release-relevant commit whose `BREAKING CHANGE:` footer names the unmarked commit and what consumers must do.

### Minor-release budget and consolidating major releases

Each major series (`vX.*`) holds a budget of 30 points of minor releases, so it reaches between 15 and 30 minor versions depending on what they change:

| Minor release | Cost |
|---|---|
| a `feat` commit of the release changes a structural component: Scripts, Workflows, Setup, Registries, or Claude mods, as `component_of` names them | 2 points |
| any other minor release (skills, documentation, templates, tests, …) | 1 point |

- The planner charges each `vX.m.0` tag of the latest series with the features it released since the release before it; a minor number without a tag, possible only in a repaired history, costs 1 point.
- The feature release whose cost would take the series above 30 points becomes `vX+1.0.0` instead of another minor release: a **consolidating major release**. It groups every commit of its push, contains no breaking change, and its notes recap the closed series.
- Patch releases never cost points and never consolidate: once the last minor release of a series is out, direct fixes keep flowing as `vX.m.1`, `vX.m.2`, … until the next feature or pull request merge (a pull request merge is a minor release, so it costs points and can consolidate).
- A breaking change is a major release whatever the budget, and starts a new budget.
- A rerun of a tagged head keeps the level its tag gives, also for releases tagged before the budget existed.
- The plan records the budget under `minorBudget` (`series`, `limit`, `used` before the release, `cost` of the release, `minorReleases`, `releases` of the series, `seriesBase`: the last release before the series) and the decision under `consolidation`. The budget stays in the plan: the release notes never mention it, its points, or the cost of a release.

## Release notes and storage

The release notes follow common release-note practice (breaking changes first with the action they require, specific lines rather than "various fixes", upgrade steps, a link to the full changelog):

1. **Summary**: why the release has its level (major with breaking changes, consolidating major, minor, or patch) and the number of changes by kind.
2. **Breaking changes**, each followed by its `Action required:` from the `BREAKING CHANGE:` footer, then **Features**, **Fixes**, **Documentation**, and **Other changes**. A line shows the commit description led by its scope (and its type in the breaking and other sections) and links the commit; the number of log-only commits excluded before the move to the evidence repository follows.
3. **Changed components**: by kind (skills, mods, scripts, workflows, setup, documentation, and the others that `COMPONENT_KINDS` of `scripts/agent_context_release.py` orders), the components that the release adds, modifies, or removes since the previous release, outside `logs/**`.
4. **Consolidated series**, for a consolidating major release only: the releases and minor releases of the closed series and the comparison over the whole series.
5. **Upgrade**: the breaking-change reminder, whether local agents must rerun their setup (when skills, Claude mods, setup, or registries change), and the attached archive.
6. The source commit and the comparison with the previous release.

No version file, changelog, or bot commit is written to `main`; tags and GitHub Releases are the only version record. The derived repository `wbl-org/agent-context-main` carries no version of its own: it mirrors each source release under the same tag ("Derived repository releases" in [`repository-projections.md`](repository-projections.md#derived-repository-releases)).

## Release archive

Every release carries the asset `agent-context-<tag>.zip` (for example `agent-context-v2.9.0.zip`), the published Agent Context snapshot. The planner builds it with `git archive` of the tagged commit (`--archive-output`), so it holds the repository under the single top-level directory `agent-context-<tag>/`, without the roots that `.gitattributes` marks `export-ignore`, and its ZIP comment is the full commit SHA. Release archives do not expire.

Development run records and plans live in `wbl-org/agent-context-logs`, not in the archive. Local agents (Codex, Claude, Copilot) never download the archive; they read Agent Context from their local checkout.

`publish_release.py publish` creates the release as a draft, uploads the archive, checks the stored size (and the SHA-256 digest when GitHub returns one) against the planned archive, and only then publishes the release, so a published release always carries its archive. The release step and the verification step (`publish_release.py verify`) fail when the archive is missing or not fully uploaded.

## Recovery

- Run the workflow manually (`workflow_dispatch`, optionally with `expected_sha`) to release the current `main` head when a push-triggered run failed. The next push also catches up automatically because every release covers all commits since the previous tag.
- A rerun for a head that already has its tag reuses that tag and only creates a missing GitHub Release; it resumes a draft left by a failed run by replacing the draft's archive and publishing it. A published release is never edited, except that one without its uploaded archive (published before archives were attached, or after an interrupted archive upload) gains the missing archive. If the repository enables immutable releases, GitHub refuses that addition and the run fails.
- A run that fails after creating the tag leaves the tag, and possibly a draft release, for that version. A later push releases a higher version that compares against this tag, so publish or delete the stranded draft by hand; the workflow never picks it up again once `main` has moved on.
- A latest release that is unrelated to the `main` history fails closed; resolve it manually instead of retagging.
- **Fold new commits into the latest published release** (procedure the user chose on 2026-09-30), only when the user's own message asks to put them into that release, naming it: that request is the prior authorization its `history-rewrite-delete` steps need (deleting the release and its tag). The workflow never edits a release, and a plain push would publish the next version. While nothing is pushed yet and that release is still the latest: preview with the local tag removed (`git tag -d <tag>`, restore with `git update-ref refs/tags/<tag> <tag object>`) and confirm the preview plans the same tag; save `gh release view <tag> --json tagName,name,body,targetCommitish,assets,publishedAt,isDraft,isPrerelease` to the scratchpad; confirm `origin/main` is unchanged and `review_approval.py check-push` passes; then `gh release delete <tag> --cleanup-tag --yes`, push `main`, and verify the republished release with `verify_release_outcome.py`. When a newer release was published meanwhile, ask the user instead (a normal push publishing the next version, deleting nothing, is the usual answer).

Preview the next release locally without creating anything:

```bash
python scripts/agent_context_release.py --repository-root . --target HEAD
```

Verify the release outcome of a pushed head:

```bash
python scripts/verify_release_outcome.py --head origin/main --fetch
```

It reports:
- `released`: a tag points to the head;
- `covered`: a newer release includes the head;
- `not-required`: nothing release-relevant changed since the latest release (only `logs/**`, which `main` no longer receives);
- `missing`: a release is due but not tagged yet.

It always checks with `gh` that the release is published and not a draft; `--offline` skips only that check and reports `publication: not-checked`.
