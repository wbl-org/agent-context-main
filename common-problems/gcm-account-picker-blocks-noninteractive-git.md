# Git Credential Manager account picker blocks a non-interactive Git command

- Last verified: 2026-10-30
- Context: Git for Windows (2.45.1) with Git Credential Manager (GCM 2.5.0) holding several github.com accounts, Git commands run from an agent shell, Git LFS (3.5.1) `pre-push` hook
- Occurrences: 1
- Last occurred: 2026-10-30

## Problem
A Git command started by an agent never finishes, or fails with "could not read Username" or exit code 128:
- a `git push` stays blocked in the repository's Git LFS `pre-push` hook while a `git-credential-manager get` process waits;
- a fetch run with `GCM_INTERACTIVE=never` from a bare cache, which lacks the repository-local `credential.username` of a configured checkout, exits 128.

Other commands on the same repository, such as `git ls-remote`, may still work with the same account.

## Cause
With more than one github.com account stored, GCM chooses one only when the credential request names a username. Otherwise it opens an account picker that nobody can answer from an agent shell, or fails at once under `GCM_INTERACTIVE=never`.

A `credential.https://github.com/<owner>.username` setting supplies that username only to requests whose URL includes that owner path:
- Git's own remote helper sends the repository URL and gets the owner mapping.
- The credential request of the Git LFS `pre-push` hook got no username: once its picker was stopped, git-lfs reported that no credentials were found for the repository URL.
- A request with no owner mapping and no other username source, such as a repository-local `credential.username` or a username in the remote URL, gets the picker.

## Solution
1. Find the request that lacks a username: run the failing command with `GCM_TRACE=<file>`, with `GCM_TRACE_SECRETS` unset, and look for the `username=` and `account=` lines. Delete the trace file once read.
2. For an owner with no mapping, add `git config --global credential.https://github.com/<owner>.username <account>`. This changes a global credential setting: run it only as the active permission profile allows.
3. For a request that does not carry the owner path, such as the Git LFS `pre-push` hook, name the account for that one command:
   `GCM_INTERACTIVE=never git -c credential.https://github.com.username=<account> push -u origin <branch>`.
   `<account>` must be the account of that repository's owner: command-line settings are read last, so this value also replaces the owner mapping for Git's own request. Do not make a github.com-wide username global when several accounts are in use: it would authenticate every other owner's repositories with that account.
4. Run agent Git commands that may authenticate with `GCM_INTERACTIVE=never`, so a missing username fails at once instead of waiting on a picker.

## Validation
- A `git push` whose LFS hook had waited on `git-credential-manager get` for more than five minutes pushed the new branch at once when rerun with the one-shot username and `GCM_INTERACTIVE=never`.
- `git ls-remote` on the same repository with `GCM_TRACE` showed `username=<account>` from the owner mapping and found the stored credential without a prompt.
- After the owner mapping was added for a repository with none, the non-interactive fetch that had exited 128 succeeded.

## Scope and limits
Applies to GCM with several github.com accounts; with one stored account GCM does not prompt. `credential.useHttpPath` was not tried. The one-shot `-c` setting reaches the hooks the command runs, because Git passes it to the Git processes they start.
