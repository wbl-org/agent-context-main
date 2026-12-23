# Jira issue create rejects the Team field given by name

- Last verified: 2026-10-08
- Context: Jira Cloud issue creation through the Atlassian Rovo MCP `createJiraIssue` tool, setting the Atlassian Teams field (a `customfield_*` whose ID differs per site) in `additional_fields`
- Occurrences: 1
- Last occurred: 2026-10-08

## Problem
The create call fails with HTTP 400 and the field error `Cannot assign a non-existing team.` when the Team field is passed by its display name, for example `{"Team": "<team name>"}`, although the team exists and other issues of the project show it.

## Cause
The Atlassian Teams field stores the team ID, a UUID, not the team name, and the create tool does not resolve a team name to its ID. An issue reread through the connector shows the field's ID and value, which is the team's UUID.

## Solution
1. Before retrying, confirm with a JQL search that the rejected call created no issue.
2. Reread an existing issue of the same team with the custom fields included (`view: evidence` or `full`, or the field ID in `fields`) and take the Team field's ID and the team UUID from it.
3. Pass the field by ID with the UUID as a plain string: `{"customfield_<id>": "<team uuid>"}`.
4. Reread the created issue and check that the Team field shows the expected team.

## Validation
The name-based create returned HTTP 400 and the JQL search found no new issue. The retry with the field ID and the team UUID read from an existing issue created the issue, and its reread showed the expected team.

## Scope and limits
Applies to the Atlassian Teams field on Jira Cloud. The custom field ID and team UUIDs are site-specific; read them from the current site instead of reusing them. Single-select custom fields use a different value shape and are not covered here.
