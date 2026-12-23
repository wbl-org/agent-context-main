# Target and context

## Authentication and tools

- Confirm `gh` availability and run `gh auth status` when local CLI access is used.
- Request `gh auth login` only when missing local CLI authentication is the blocker.
- Never ask the user to paste a token or secret into chat.
- Use the GitHub app for PR metadata and repository context; use `gh` or equivalent Actions API access for checks and logs.

## Resolve the exact target

Preserve an explicitly supplied repository, PR URL or number, branch, commit, workflow, job, or check.

When no PR is supplied and a validated checkout exists, resolve the current branch PR with:

```text
gh pr view --json number,url,headRefName,headRefOid,baseRefName
```

Before local commands, confirm the repository root with `git rev-parse --show-toplevel`. If several targets remain plausible, stop before routing a repository change and report the exact ambiguity.

## Capture the live snapshot

Record:

- repository and PR identity;
- base branch, head branch, and current PR head SHA;
- local HEAD and worktree state when available;
- check names, details URLs, run IDs, job IDs, conclusions, and run head SHAs;
- workflow file, event, matrix entry, and failing step when available;
- changed files related to the failure;
- package manager, lockfiles, runtime versions, and repository commands used by the failing job.

## Detect stale or incomplete evidence

- Compare every run head SHA with the current PR head SHA.
- Mark older runs as stale and do not route a code fix solely from stale evidence.
- Distinguish queued, in-progress, completed, cancelled, superseded, and unavailable-log states.
- Re-fetch the PR head and checks before routing a fix after a long investigation.
- Re-fetch them again after delegated changes and before final reporting.

## Read repository context

Read the relevant current branch-local material:

- root repository instructions and documentation;
- the failing workflow and any called reusable workflow or local Action;
- package scripts, tool configuration, lockfiles, and runtime version files;
- affected source, tests, generated files, and recent commits;
- repository-defined validation commands.

Do not impose a package manager, runtime, test policy, commit convention, localization rule, or project-specific workflow that is not supported by the current repository documentation.

## Permissions and environmental limits

Separate repository defects from missing permissions, protected secrets, unavailable services, quotas, runner failures, network failures, and unsupported external providers. Do not modify secrets, variables, environments, branch protection, or repository settings as a shortcut.
