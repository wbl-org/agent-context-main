# Pre-push approval gate

The versioned [`git-hooks/pre-push`](git-hooks/pre-push) hook runs [`../scripts/review_approval.py`](../scripts/review_approval.py) and refuses a push when a commit it would add to the remote changes a path outside `logs/**` and has no recorded approval. A merge is judged by its first-parent diff and needs its own approval, unless it is a trivial merge ([below](#trivial-merges)).

## Steps

1. Run the author's checks of the [author pre-review gate](../docs/author-pre-review-gate.md), then fill the brief with `review_approval.py brief`. Supply the applicable bundle section paths and line ranges and affected contracts in `--context-file`; when those references cannot be verified, require full applicable coverage. The initial section references in the brief are not an exhaustive coverage list.
2. An approval comes from an independent reviewer, meaning a context that did not author the commit. Brief it with [`../templates/development/independent-review-brief.md`](../templates/development/independent-review-brief.md), which `review_approval.py brief` fills for every commit of a range that needs a review.
3. Record the reviewer's verdict (first line `VERDICT: APPROVE`) once for the whole reviewed range, which records every commit of it that needs a review, or for one exact commit:

```powershell
python scripts/review_approval.py brief --range origin/main..HEAD --objective "<what the change does>" --bundle <bundle.md> --fingerprint <sha256:...> --validation-file <check-results.txt> --context-file <scoped-context.txt> --output <brief.md>
python scripts/review_approval.py approve --range origin/main..HEAD --verdict-file <verdict.txt> --reviewer <name> [--review light]
python scripts/review_approval.py approve <commit> --verdict-file <verdict.txt> --reviewer <name> [--review light]
python scripts/review_approval.py status <commit>
```

4. Before pushing, check the push with [`../scripts/git_state.py --fetch --push-preflight`](../scripts/git_state.py) (repository checks). When the branch lease is acquired or renewed, carry its `AGENT_CONTEXT_SESSION_ID` in the push, as the lease check below requires.

For each commit the push adds, the gate prints its tier and how it is approved (by SHA, range verdict, reused key, or trivial merge). A refusal names each unapproved commit, its tier, the review it needs, and the `approve --range` command for the pushed range.

## Review tiers

The changed paths set each commit's review tier, which `brief --output` reports as `reviewTier`. A commit that changes only Markdown, `.pptx` presentations, `.svg` or `.png` images, or the generated indexes `common-problems/README.md` and `code-quality/README.md` is `light`: a checklist review or a cheaper reviewer model may approve it, recorded with `--review light`. The brief of a light range opens its context with that checklist: every path really is one of those, nothing contradicts or weakens a governing rule (review, permission and push rules above all), every referenced link, path, script and command exists, and no secret, personal data or company-internal content is added. Any other path (presentation generator code included), those files under `scripts/`, `setup/`, `.github/`, `claude-mods/` or `.agents/scheduled-tasks/`, and the permission, push and review rules and the Markdown that grants standing rights (`docs/permission-profiles.md`, `docs/permission-enforcement.md`, `docs/runtime-profiles/local-agent-baseline.md`, `docs/runtime-profiles/claude-app.md`, `docs/runtime-profiles/claude-local.md`, every `.agents/repository/*/context.md`, `docs/review-workflows.md`, `docs/delegation-context.md`, `docs/author-pre-review-gate.md`, `templates/development/independent-review-brief.md`) make it `full`: scripts, hooks, setup, workflows, routing, permissions and manifests keep the full review, and `approve --review light` refuses such a commit. All Markdown under `.agents/`, all repository instruction paths under `.agents/repository/`, all runtime profiles under `docs/runtime-profiles/`, and governing development, routing, workspace, delegation, testing, evidence publication and repository projection rule documents also require full review. Markdown registered in the instruction index is covered by these full-review rules, with regression coverage checking the registry against the classification. A record without a review level, as written before tiers existed, counts as full.

## What the gate refuses

- **A brief without proof.** `review_approval.py brief` refuses to run without the author's check results from the [author pre-review gate](../docs/author-pre-review-gate.md) (`--validation-file`) or, when no check ran, `--no-validation <reason>`.
- **A foreign lease.** The hook also checks [live branch lease ownership](../docs/runtime-profiles/local-agent-leases.md#push-gate-ownership) for changed GitHub destination refs before review evaluation and immediately before a successful exit. For acquired or renewed leases, the owning publisher supplies the same stable `AGENT_CONTEXT_SESSION_ID` in the Git invocation's environment; the check also requires the matching live holder process. This is local coordination, not a remote authorization guarantee.
- **An unsigned `main` head.** For a changed `refs/heads/main` destination at `wbl-org/agent-context` (including its registered former name), the hook also verifies the exact pushed head against the single local `agentcontext.allowedSignersFile` setting. Use an absolute path to an existing SSH allowed-signers file outside every worktree of the repository and the shared Git directory. Missing, repeated or unusable settings, unsigned heads, non-SSH signatures and signatures not accepted by that file refuse the push before review evaluation; `agentcontext.syncSignaturePolicy warn` does not waive the push check. Setup: signing main pushes.

  The gate pins an external `ssh-keygen` executable found on an absolute PATH entry, outside every worktree of the repository and the shared Git directory, ignoring Git's configured SSH program. The gate ignores a prunable worktree record only when its path is missing; existing prunable directories remain untrusted. If Git cannot otherwise establish the complete worktree inventory or resolve its directories, the gate refuses the push. Task branches, other repositories and unchanged refs retain their existing checks. This is still a local hook, not proof of server-side enforcement.
- **A rewritten ref.** The pre-push entry point also rejects non-fast-forward or unverifiable branch updates and replacements of existing non-branch refs, independent of how the command spelled the refspec. New refs (including tags), normal fast-forwards and unchanged refs remain eligible for the usual review checks. Deletion is distinct from replacement: a deletion adds no commits, so the ref-replacement check does not forbid it; the Agent Context main-head signature check above refuses deletion of that head, and native permission rules and remote protections still apply.
- **A malformed update.** Malformed pre-push update records are refused.
- **Untested code on `main`.** A main update that adds a commit changing code (`.py`, `.ts`, `.tsx`, `.js`, `.mjs`, `.cjs`, `.sh`, the root `requirements.txt`, `requirements-dev.txt`, `package.json` and `package-lock.json`, `setup/git-hooks/`; a merge that `git merge-tree --write-tree` reproduces exactly adds nothing of its own, any other two-parent merge is judged by what `git show --remerge-diff` shows it writing, an octopus merge by its first-parent diff) also needs a successful dispatched [`test-agent-context.yml`](../.github/workflows/test-agent-context.yml) run on the Linux runner, read through the GitHub CLI: on the pushed head, or, when that head is such a conflict-free merge whose second parent is already on main, on its first parent, dispatched with a `base` that precedes every added commit (or without one). Pull request runs do not count, since the API reports a pull request's current base, not the one the run tested. Without the CLI or such a run the push is refused with the dispatch command.

The gate cannot detect a force flag used for a fast-forward, and it does not replace native tool or server-side protections. The gate prevents accidental unreviewed pushes and is not a security boundary: never bypass it with `git push --no-verify`. It needs Python 3 in `PATH` and fails closed without it.

## How it works

### Activation and scope

Setup sets `core.hooksPath=setup/git-hooks` on the checkout when no hooks path is configured. It never overwrites an existing value; validation reports it as `overridden` with a warning. The repository checks run in CI (details).

Since `logs/**` moved to the [evidence repository](../docs/evidence-store.md), the `forbidden-paths` check refuses adding or editing `logs/**`, so the log-only exemption only covers earlier history.

### The brief

For a range of Agent Context, `review_approval.py brief` first scans the lines each commit adds, as the push preflight does, and refuses a credential or secret match with its commit, path, line and rule. It then proves the instruction bundle the reviewer will read: the fingerprint in its header, a complete file set, each section's SHA-256 and size, and the fingerprint recomputed from the sections. The brief then names the bundle files whose checkout copy differs and derives the changed-path inventory and size from the reviewed first-parent diffs. For a range in another repository, the command compares them with the Agent Context checkout that holds the script, and `--plan` names a file of that checkout.

When a range includes commits already on a remote default branch, use `brief --exclude-remote-defaults --output <brief.md>` to pin the filtered list in the saved brief. Use the same file and its SHA-256, printed as `briefSha256`, with `--brief-file <brief.md> --brief-sha256 <digest>` for both `approve` and `reconcile`. The gate writes reusable content keys for the reviewed commits. It writes a key for the whole range only when the brief covers the whole range.

### Reused approvals

Every approval also writes content keys under `agent-context-approvals/keys/`: the trees its change goes from and to, and the verbatim patch-id of that change (`git patch-id --verbatim`, which implies `--stable`, Git 2.39 or later; older Git writes no patch-id key), taken from a diff whose algorithm, prefixes and context are pinned so the clone's `diff.*` settings cannot change it; a range approval adds the keys of the whole range only when the review covers the whole range. A range approval writes all its records or none: a failed write puts back the records it replaced and removes those it created; keys are best effort, so a key that cannot be written only costs a later review. A commit without its own record is approved when a key of its change points at a valid approval of the same or a higher level, so rewording or amending a commit without changing it, rebasing it onto unrelated remote work, or squashing an approved range needs no new review. The gate writes such an approval as kind `content-reuse` naming the matched key and the source commit. Only reviewer approvals write keys; a trivial merge does not. The patch-id keeps whitespace and three lines of context, so any edit of the change or next to it needs a review.

### Trivial merges

A session that lost the race to another push merges the remote branch; that merge needs no new review when it is provably trivial. The gate accepts a two-parent merge without its own record when all of these hold: its first parent is approved (an earlier trivial merge included) or needs no approval; its second parent is already on the remote; the parents have a single merge base; `git merge-tree --write-tree` merges them without conflict into exactly the merge's tree; and the stable patch-id (`git patch-id --stable`) of the first parent's change from the merge base equals that of the merge's change from the second parent. The patch-id includes diff context, so a remote edit within three lines of the session's own lines, a resolved conflict, or a change added inside the merge still needs a review. The gate then writes an approval record of kind `trivial-merge` holding that evidence; `status` and `git_state.py` report such a merge as approved.

### Records

Records are stored in the clone's Git directory (`agent-context-approvals/<sha>.json`, content keys in `agent-context-approvals/keys/`), so they are neither versioned nor shared with other clones, and CI cannot check them.
