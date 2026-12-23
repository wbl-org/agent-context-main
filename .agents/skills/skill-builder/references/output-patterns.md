# Output Patterns

Use these patterns when a skill needs consistent, predictable output.

## Contents

- Output contract
- Strict template
- Flexible template
- Evidence-based completion
- Partial completion
- Input/output examples

## Output contract

Define the output before implementation:

```markdown
## Output contract

Return:
- the resolved target;
- the completed result or artifact;
- validation evidence;
- any unsupported or incomplete items;
- the next required user action only when one exists.
```

Also state whether output is returned in chat, written to a connector, saved to a repository, or packaged as a file.

## Strict template

Use for machine-readable or compliance-sensitive output:

```markdown
## Report structure

Always use this exact structure:

# [Analysis title]

## Executive summary
[One-paragraph overview]

## Findings
- [Finding with evidence]

## Validation
- [Check performed and result]

## Blockers
- [Exact incomplete item, or "None"]
```

## Flexible template

Use when adaptation improves quality:

```markdown
## Report structure

Use this default structure, adapting sections to the evidence:

# [Title]
## Summary
## Findings
## Recommendations
## Validation and limitations
```

## Evidence-based completion

For mutating or artifact-producing skills, require status language tied to observed evidence:

```markdown
Report separately:
- source edited;
- remote state written;
- saved result reread;
- tests or rendering completed;
- package created and inspected;
- installation still pending.
```

Never treat a successful API response, command exit, or generated file as sufficient when a reread, diff, render, or test can verify the result.

## Partial completion

When some work is blocked:

```markdown
## Completed
- [Verified completed item]

## Remaining blockers
- [Exact target]: [specific blocker and attempted safe methods]

## Validation
- [Checks run]
- [Checks unavailable and why]
```

Do not hide completed independent work, and do not describe proposed changes as persisted changes.

## Input/output examples

Use examples when format or behavior is not obvious:

```markdown
**Input**
Create tasks from these meeting notes: "Alex will update the deployment guide."

**Output**
- Summary: Update the deployment guide
- Assignee: Alex
- Source context: Meeting notes
- Write status: Draft only until approved
```

Examples should demonstrate the contract, not add unrelated policy.
