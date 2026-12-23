# Failure recovery

Treat a skill-caused error or unintended workflow interruption as a maintenance trigger rather than a reason to abandon the original task.

## Diagnose responsibility

Identify:

- the failed step;
- the responsible skill, delegated skill, script, instruction, or tool assumption;
- the root cause;
- the last verified safe checkpoint;
- whether the failure is durable and preventable through a skill change.

Do not classify explicit user cancellation, denied permission, unavailable external systems, safety restrictions, missing credentials, or irrecoverable platform limits as skill defects unless the skill handled them incorrectly.

## Repair the durable cause

- Apply the smallest durable correction that prevents recurrence.
- Do not merely retry, suppress the error, or document a workaround when the skill itself can be repaired.
- Preserve the original task authorization and scope.
- Save, reopen, diff-check, validate, and package the repaired skill when an install handoff is required.
- If the responsible skill has no writable source, report the exact blocker and do not claim recurrence prevention was implemented.

## Resume the interrupted task

After the repair is verified:

- Resume from the last safe checkpoint when the task remains authorized and safe.
- Revalidate assumptions that may have changed during the interruption.
- Do not repeat destructive or already completed actions without evidence that repetition is safe.
