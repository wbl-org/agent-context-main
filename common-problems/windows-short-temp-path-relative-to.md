# Path.relative_to fails between a resolved path and a Windows 8.3 short root

- Last verified: 2026-09-25
- Context: Python `pathlib` code on Windows that relativizes resolved paths against a caller-supplied root; observed in `scripts/tests/test_repository_maintenance.py` with Python 3.14 when TMP/TEMP use the 8.3 short form
- Occurrences: 1
- Last occurred: 2026-09-25

## Problem
A function receives a repository or workspace root, builds derived paths with `.resolve()` (or from a resolved subdirectory), then calls `derived.relative_to(root)` with the root exactly as the caller passed it. It raises:

```text
ValueError: 'C:\Users\<long-name>\AppData\Local\Temp\tmpXXXX\...' is not in the subpath of 'C:\Users\<SHORT~1>\AppData\Local\Temp\tmpXXXX'
```

It surfaces in tests because `tempfile.TemporaryDirectory()` returns TMP/TEMP verbatim, and Windows profiles often set them to an 8.3 short path such as `C:\Users\ABCDEF~1\AppData\Local\Temp`. The same tests pass on a machine or shell whose TMP/TEMP use the long form, so the failure looks environmental. CLI entry points that resolve `--repository-root` first hide the problem.

## Cause
`Path.resolve()` returns the canonical long path. For example, Python 3.14 on Windows expands 8.3 components and normalizes `..`. `Path.relative_to` is a purely lexical comparison. Mixing one resolved operand with an unresolved alias of the same directory, such as an 8.3 short name, a `..` segment or a directory junction, makes the containment check fail even though both name the same location. The defect is in the function that mixes the two forms, not in the caller's choice of spelling.

## Solution
Inside the function, relativize against the same canonical form as the derived paths: resolve the root once (`resolved_root = root.resolve()`) and use it for every `relative_to` whose other operand is resolved. When the operands come from different sources, resolve both. Leave comparisons whose two operands already share one form unchanged, and keep resolving in the CLI as before. Do not work around the problem by resolving the temporary directory in the tests. That hides the defect from every other caller that passes an alias.

For a regression test that does not depend on how TMP/TEMP is spelled, call the function with a valid non-canonical root such as `repo / "sub" / ".."` and assert the same repository-relative result as with `repo.resolve()`. On Windows it fails against the unfixed code even with a long-form TMP/TEMP.

## Validation
- With the default short TMP/TEMP, `python -m unittest scripts/tests/test_repository_maintenance.py` went from 3 `ValueError` errors to all tests passing after a log-scanning helper (in a script since moved out of this repository) and `git_clean_inventories` (`scripts/verify_skill_sync.py`) relativized against the resolved root. It also passed with a long-form TMP/TEMP.
- The new `..` alias regression tests failed with the same `ValueError` against the unfixed scripts under a long-form TEMP and passed with the fix.
- A directory-junction alias root produced the same lock and retention plan as the canonical root with the fix, and raised the same `ValueError` without it.
- `python scripts/verify_skill_sync.py --repository-root <8.3 short alias of the checkout>` produced output identical to `--repository-root .`, and the retention `--plan` output was byte-identical to the unfixed script's.

## Scope and limits
This applies to any `pathlib` containment or relativization check that mixes resolved and caller-supplied paths. It was verified on Windows with 8.3 names, `..` segments and directory junctions. Other link types and operating systems were not exercised. Resolving follows links. Where a link must be rejected rather than followed, as with the reparse-point checks in `verify_skill_sync.py`, keep the rejection logic separate from the canonicalization.
