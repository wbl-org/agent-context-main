# Validation and current-head recheck

## Before delegated implementation

Choose the narrowest reproduction command from the failing workflow, repository documentation, package scripts, and tool configuration. Include it in the handoff to the delegated implementation skill.

Do not invent a generic command when the repository defines an exact one. Match the job's package manager, working directory, runtime, matrix entry, shell, and flags as closely as available evidence permits.

## Delegated validation

The implementation skill owns test creation, local execution, diff inspection, commits, and publication. Provide it with:

- current-head SHA and affected checks;
- redacted actionable log evidence;
- suspected paths or configuration;
- the failing command and environment details;
- CI-specific acceptance conditions.

When the task is primarily test creation or repair, use the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root. Do not duplicate repository-wide test policies in this skill.

## Recheck after changes

After delegated repository work:

1. Fetch the current PR head SHA.
2. Confirm whether the delegated commit is the current head or an ancestor of it.
3. Re-list checks for the current head with the bundled script, passing `--expected-head` with the head from step 1 so a head that moves meanwhile is reported, or with `gh pr checks <pr>`.
4. Distinguish a new run from an old success on another SHA.
5. If checks are queued or in progress, report `pending`.
6. If no run was triggered, report `not rerun` rather than claiming the fix is verified.
7. If failures remain, update the failure ledger and route only newly verified repository work.

Do not rerun or cancel workflows, approve deployments, or mutate repository settings unless the user explicitly requests that exact action.
