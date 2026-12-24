# Independent review brief

Send this brief unchanged as the whole prompt to a fresh reviewing context, without the author's conversation or conclusions. For the bounded Claude worker, when `bounded-roles:reviewer` is listed, save the brief with `--output`, whose Patches section lists the diff files it writes, and append only neutral evidence paths under the [bounded handoff](../../setup/claude-local/README.md#bounded-review-handoff); the parent executes shell checks and collects requested additional evidence. The worker must not execute the shell examples below, and missing material evidence blocks approval. It supplies identities and source pointers for the independent pre-push approval. Pass the [author pre-review gate](../../docs/author-pre-review-gate.md) first.

`python scripts/review_approval.py brief --base <commit before the range> --objective <text> --bundle <path> --fingerprint <sha256:…> --validation-file <check results> --context-file <scoped context>` fills the part below the line after checking the bundle; it requires either `--validation-file`, a file holding the gate's check results, or `--no-validation <reason>` when no check ran. The command derives the changed paths and size from the reviewed first-parent diffs and lists initial bundle section references. Supply `--context-file` with the applicable bundle paths and line ranges, affected contracts and any further required coverage; when that scope cannot be established, state the uncertainty and retain full applicable coverage. Add `--plan` and `--output` as needed; with `--output`, it writes the patch files of the range into `<brief name>.patches` next to the brief, outside the checkout or in a folder Git ignores, replacing the patch files it wrote there earlier, and lists them under Patches. Run it from the checkout of the range; when that range is in another repository, the command compares the bundle with the Agent Context checkout that holds the script, and `--plan` names a file of that checkout. A plan of the evidence repository is named relative to `--logs-root <snapshot root>`, and the brief writes its absolute path. To fill it by hand, replace every `${…}` value below the line with what the command would write, and delete lines that do not apply.

---

You are an independent reviewer. Review read-only and return a verdict.

## Target

- Repository: `${repository}`, checkout or worktree `${checkout}`
- Range: `${range}`. Review each commit below against its first parent:
${commits}
- Run-scoped plan: `${plan}`
- Objective: ${objective}

## Review scope

${scope}

## Patches

${patches}

## Instructions to read

- Require fingerprint `${fingerprint}` in the header of `${bundle}`. Missing/mismatched: stop and report; do not resolve again. Start with the bundle section references in Review scope and Additional context. The initial references are not exhaustive; check applicable rules and on-demand triggers, and widen whenever scope is uncertain. With no verified scoped context, read the governing bundle as needed to establish full applicable coverage. Never narrow the required review tier.
- ${bundle_status}
- Never print instruction files through the shell.
- Read other sources only for the diff or rules being checked.

## Additional context

${context}

## Author-reported validation

Claims only. Rerun what your verdict relies on; batch independent checks. For the bounded Claude worker, request these checks from the parent and examine the returned outputs instead:

${validation}

## Rules

- No edits, staging, commits, pushes, deletions, approval recording, or GitHub/Jira comment mutations. The author records approval.
- Read the diffs from the files under Patches; with a shell, use bounded output: `git show --stat <SHA>`, `git show <SHA> -- <path>` and file ranges; never concatenate files in one shell command.

## Output

First line: exactly `VERDICT: APPROVE` or `VERDICT: REQUEST_CHANGES`, covering every listed commit. Blockers: `path:line`, violated rule/behavior, smallest fix; for each, search the range for the same class of defect and list every instance, so one round finds them all. Then actionable non-blocking notes and actual validation/evidence references. Retain all failures and uncertainty; reference detailed artifacts. After the verdict, echo the exact reviewed base..head range and head SHA. Return a bounded coverage report (or a verifiable, readable artifact reference) listing the reviewed commits and inspected changed paths/statuses (including deletions and both rename endpoints), affected contracts, applicable bundle sections/rules and review passes, plan requirements and dispositions of prior unresolved findings where applicable. Explicitly list residual omissions or `none`; mark genuinely inapplicable categories as such. Approve only with no blocking finding and complete applicable coverage; the author must verify the report against the brief before recording approval or pushing. A missing, unreadable, partial or stale report is not approval.
