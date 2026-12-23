# Changed-file ESLint check

## 17. Changed-file ESLint check

Run ESLint, when the tested repository provides it, on only the files the task changed. The check belongs to the tester: it never adds, replaces, or proves a planner case, and its result goes in the ledger's `eslint` object, not in a case entry.

### Already verified

Before running it, look for an ESLint run that already passed against the current head, locally in this mutation run or in CI, and covered every lintable file the task changed, such as a repository-wide lint job. When one exists, record the status `already-verified` with that run's identity as evidence and do not run ESLint again, as the boundaries of `SKILL.md` require.

### Running it

From a verified local checkout of the tested repository, run the skill's bundled script:

```bash
python scripts/eslint_changed_files.py --repository <checkout> --base <base branch or commit of the task>
```

- The changed files are those between the merge base of `--base` and the working tree, plus untracked files Git does not ignore, without deleted files. Add `--committed-only` when the working tree holds changes that are not part of the tested change identity, or pass the exact files with repeated `--file` instead of `--base`. ESLint always reads a file's working-tree content, so a listed file must have no uncommitted edit outside the tested change identity.
- Only files with a JavaScript or TypeScript extension (and `.vue`) are linted; `--extension` replaces that list.
- ESLint is available for a file when an ESLint configuration sits in its directory or an ancestor inside the repository and `node_modules/eslint` is installed there or higher. The script runs the repository's own ESLint from each configuration directory, never with `--fix`, and never installs anything; install no dependency to make it available. When a legacy (eslintrc) configuration directory has no `.eslintignore` of its own and its `package.json` holds no `eslintIgnore`, the script rewrites the patterns of the nearest ancestor `.eslintignore` inside the repository for that directory and passes them with `--ignore-path`, so files the repository ignores stay ignored; the run's `ignorePath` names that file.
- A changed path that resolves outside the repository, such as a link, is skipped with the reason `outside`, whether it came from `--base` or `--file`.

### Recording the result

Record the script's `status` and concise evidence in the ledger's `eslint` object: the ESLint version and directories, the linted file count, the error, formatting error, pre-existing error, and warning counts, the skipped files with their reasons, and the errors and formatting findings themselves, not the raw output. Record the status the script printed, as it is.

| Status | Meaning | Effect on the verdict |
|---|---|---|
| `passed` | no error on a line the task changed; warnings and pre-existing errors are only reported | none |
| `already-verified` | an earlier passing run at the current head covers the files | none, with its evidence |
| `formatting-only` | the only errors on lines the task changed are formatting findings | none, with its evidence; report the findings as non-blocking |
| `failed` | at least one error on a line the task changed that is not a formatting finding | `failed`, classified `lint` (section 9) |
| `error` | ESLint started but did not complete, such as on a configuration error | at most `partial`, with the cause |
| `not-available` | no configuration, ESLint install, or Node.js for any changed lintable file, or no local executor | none; report the skipped files and why |
| `no-files` | no changed lintable file, or ESLint ignores every one | none |

Report every skipped file with its reason, including under `passed`, where some changed files may still have gone unlinted for lack of a configuration or an ESLint install. With `--base`, an error counts only when its line is added or modified since the merge base, its file is untracked or its changed lines cannot be read from the diff, or ESLint gives it no line; any other error is pre-existing (`preExistingErrors`, `preExistingErrorCount`): report its count as non-blocking evidence, never as a failure. With `--file`, every error of a listed file counts. Name each counted error in the `lint` handoff so the implementation owner can decide.

A formatting finding is a counted error whose rule is in the script's `FORMATTING_RULES`, the only list of those rules, which the result repeats as `formattingRules`. Agent Context `.agents/preferences.md` forbids every formatting-only change, so no permitted correction clears such a finding: the script lists it in `formattingErrors` and counts it in `formattingErrorCount`, never in `errors`. Report each one, or their count per rule and file when they are many, as a non-blocking finding in `eslint_result` and in the final report; never route it, never ask for a reformat or a `--fix` run, and never include it in a `lint` handoff. `compute_test_verdict.py` names the status under `nonBlocking`. When a later source change reaches the files after the run, the result is stale like any other evidence (section 12).
