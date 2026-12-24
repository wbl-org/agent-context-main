# `git worktree remove` empties the target of a junction on Windows

- Last verified: 2026-10-07
- Context: Git for Windows 2.50 removing a linked worktree that contains an NTFS junction, such as a `node_modules` shared with the main checkout
- Occurrences: 1
- Last occurred: 2026-10-07

## Problem
After `git worktree remove <path>` succeeds, a directory outside the removed worktree is suddenly empty. The usual victim is the main checkout's `node_modules` folder, so its tests and type checks fail until the dependencies are reinstalled. The worktree had a junction pointing to that directory.

## Cause
When Git for Windows deletes the worktree folder, it walks into the junction and deletes the files of its target before it removes the link. This happens with and without `--force`. The junction is usually ignored, like `node_modules/`, so Git's cleanliness check does not stop the removal.

## Solution
Before removing the worktree, delete each link by itself and leave its target alone:

1. List the links in PowerShell with `Get-ChildItem -LiteralPath <worktree> -Recurse -Force -Attributes ReparsePoint`. This lists nested junctions and does not enter them.
2. Delete each link whose target is outside the worktree, unless it is a symbolic link that `git ls-files -s` lists at its exact path with mode `120000` (never a junction, even one that replaced a tracked folder), with `cmd /c rmdir "<link>"` from PowerShell, or with `cmd //c rmdir "<link>"` from Git Bash.
3. Confirm the link is gone, then run `git worktree remove <path>`.

Never delete a link with a recursive command such as `rmdir /s`, `Remove-Item -Recurse`, or `rm -r`.

The shell-guard mod refuses a `git worktree remove` of a worktree that holds a link to a folder outside it, and its refusal lists the `rmdir` command of each such link. Run those commands, then the same removal again; the cleanup skill's `worktree_cleanup.py finish` deletes the links by itself.

Git Bash rewrites `/c` as a path, so `cmd /c rmdir …` there runs nothing and still exits 0.

## Validation
In a scratch repository with a worktree whose ignored `node_modules` was a junction to the main checkout's `node_modules`:
- Both `git worktree remove <path>` and `git worktree remove --force <path>` exited 0 and deleted the target's files.
- After `cmd /c rmdir "<link>"` from PowerShell, `git worktree remove <path>` left the target's files intact.

In Git Bash, `cmd /c rmdir "<link>"` started an interactive `cmd`, ran nothing, and exited 0. `cmd //c rmdir "<missing path>"` exited 2 with "file not found".

## Scope and limits
This applies to NTFS junctions in a worktree removed by Git for Windows (reverified 2026-12-22 with Git 2.45.1: `git worktree remove --force` emptied the target of an untracked junction; without `--force` Git refused the dirty worktree). Directory symbolic links need Developer Mode or elevation to create and were not tested. Without that privilege Git checks a tracked symbolic link (mode 120000) out as a plain file holding its target, which the removal deletes like any file; shell-guard does not count a tracked symbolic link. Do not delete links that point inside the worktree, such as the internal junctions of a pnpm `node_modules`, or tracked symbolic links: removing them is not needed and makes the worktree dirty.
