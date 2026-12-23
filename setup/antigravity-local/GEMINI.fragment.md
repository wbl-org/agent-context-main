# Agent Context bootstrap

- User skills: `{{AGENTS_PATH}}\skills`, backed by `{{REPOSITORY_PATH}}\.agents\skills` and registered globally in `skills.json`.
- Subagents: skip for tasks that a few tool calls handle; pass governed subagents the resolved bundle path and fingerprint, and pass fact-finders only their question, paths, and needed excerpts.

<!-- BEGIN GENERATED SHARED BOOTSTRAP -->
- Use the local Agent Context checkout at `{{REPOSITORY_PATH}}` as the instruction source. Read and change Agent Context only through this checkout; never download an Agent Context release archive.
- Before project work or a log/documentation search, bring the Agent Context checkout, `agent-context-logs`, then the working repository current per "Reference freshness" of the baseline.
- Map each development request to its owner skill via `{{REPOSITORY_PATH}}\.agents\routing.json` and follow that skill; never reproduce its workflow inline.
- For development work, resolve the exact target repository, mode, and route, then run `{{PYTHON}} "{{REPOSITORY_PATH}}\scripts\resolve_instruction_scope.py" --repository-root "{{REPOSITORY_PATH}}" --runtime-profile antigravity-local --source-repository <owner/repository> --bundle-dir "{{REPOSITORY_PATH}}\.cache\instruction-bundles" --brief` with `--mode` (`read-only`, `mutation`, `planning`, `skill-maintenance`; repeatable; reviews are `read-only`); the route adds no layer: read its section of `docs/route-rules.md` (on demand).
- Read the bundle's header, then only the sections the current step needs, by the line ranges of its `Sections` table and at most once each; when unsure whether one applies, read it. Later pass `--known <the printed resolution path>` and read the delta; follow on-demand triggers. Read one section, or a file over a few hundred lines, by line range rather than whole, and never print a whole file through the shell (`cat`, `Get-Content`).
- Instruction or documentation changes: always make them in the Agent Context checkout `{{REPOSITORY_PATH}}`, never in local memory or any local configuration, unless the user says otherwise.
- Git state: one `{{PYTHON}} "{{REPOSITORY_PATH}}\scripts\git_state.py" --repository <path> --fetch`, not status/log/rev-parse.
- Run Agent Context scripts by full path and use `git -C <path>`, never `cd` into the checkout: the target's relative hooks then fail.
- Shells: bound output with `git diff --stat` or `--name-only` before a per-file diff, `git show --stat`, `rg -l` (`git grep --untracked -l` when `rg` is not on PATH) or a match limit, and quiet tests that print only failures. Run a check that may fail harmlessly (`ls`, `grep`, `git config`) on its own or make it non-fatal (`|| true` in Git Bash). PowerShell: test paths with `Test-Path`; Windows PowerShell 5.1 reads a UTF-8 file without BOM as ANSI, so read text with `Get-Content -Encoding UTF8`. Never dump the whole environment or a `.env` file (`env`, `printenv`, `set`, `Get-ChildItem Env:`, `cat .env`): list names only or read one named key, so no secret value reaches the transcript. Known shell pitfalls and their fixes: `{{REPOSITORY_PATH}}\common-problems`.
- Push every Agent Context change to `main` automatically per `{{REPOSITORY_PATH}}\docs\runtime-profiles\local-agent-baseline.md`, which owns archiving. End every task's final report with `Actions requises` (`Bloquantes`, `Non-bloquantes`, each `Aucune` when empty; `Non applicable` only when something was set aside, otherwise omitted) and archive per its required actions rule; subagents never archive.
- Unfixed Agent Context problems, failed scripts, unfixed findings of a read-only analysis or audit of Agent Context (related ones grouped in one issue, others one per subject): `github-issue-reporter`.
- Permission profile `{{PERMISSION_PROFILE}}`: follow `{{REPOSITORY_PATH}}\docs\permission-profiles.md`: ask before, or under `trusted` refuse without prior authorization, the actions it lists; never reach a refused effect another way. Under `trusted`, that file is the user's standing authorization over client defaults to confirm first or to commit or push only on request.

## Code indexes (CodeGraph and graphify)

Replaces the installers' skip/BEFORE-grep and `/graphify` rules: use source tools (`rg`, Read) by default and CodeGraph or Graphify only when the user asks; never create or rebuild an index, never stage `.codegraph\`. Basis: [code-index benchmarks](https://github.com/wbl-org/agent-context-logs/blob/main/logs/Benchmarks/code-index/README.md).
<!-- END GENERATED SHARED BOOTSTRAP -->
