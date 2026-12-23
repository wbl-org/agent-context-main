# Duplicate detection against open Jira tasks

Use this reference for workflow step 3 of `jira-task-planner`: before drafting, search the open Jira tasks in detail and decide whether an existing task already covers the requested content.

## Search

Use only authorized read operations (`searchJiraIssuesUsingJql`, `getJiraIssue`, and Rovo `search` when available). Restrict every JQL query to open work with `statusCategory != Done`, order by `updated DESC`, and page through results up to about 50 candidates per query.

Derive the search terms from the request itself, not from a generic template:

- the core subject: the feature, screen, page, report, endpoint, procedure, job, or error message named, with French and English variants and common synonyms;
- distinctive identifiers: exact error text, file, table, procedure, route, setting, customer, or module names;
- the expected behavior or symptom, phrased as a user would title a ticket.

Run several complementary queries rather than one:

1. `project = <KEY> AND statusCategory != Done AND summary ~ "<term>"` for each core term.
2. `project = <KEY> AND statusCategory != Done AND text ~ "<term>"` to reach descriptions and comments.
3. `project = <KEY> AND statusCategory != Done AND component in (<components>)` or `labels in (<labels>)` when the request maps to known components or labels.
4. `statusCategory != Done AND text ~ "<distinctive identifier>"` without the project filter, for exact identifiers that could live in a sibling project.
5. Open children of a supplied parent or epic, and issues already linked to supplied PRs, issues, or tasks.
6. A Rovo `search` with a natural-language description of the request, when available, to catch differently worded tickets.

Escape quotes and reserved JQL characters in terms. If a query fails, correct it once; if Jira reads stay unavailable, record that the duplicate check could not run and do not mark the plan `ready`.

## Analysis

Shortlist candidates whose summary or matched text concerns the same subject, then reopen each shortlisted issue with `getJiraIssue` and read its summary, description, acceptance criteria, status, assignee, type, parent, and links. Compare it with the request on four points: same subject, same expected behavior or defect, overlapping scope or acceptance criteria, and same target (product area, customer, or repository).

Classify each reopened candidate:

- **Covers**: the existing task already requires all or nearly all of the requested content.
- **Partial overlap**: it covers part of the content, or the request extends or depends on it.
- **Related only**: same area, different outcome; mention it as a possible link, not a duplicate.

Do not decide from summary similarity alone, and do not dismiss a candidate because it uses different wording or another issue type.

## Confirmation

When at least one candidate is **Covers** or **Partial overlap**, stop before drafting and ask the user to confirm how to continue. This confirmation is required even when creation was already approved, including under the `trusted` permission profile or by a caller such as `task-delivery-controller`. Present, for each candidate:

- the key with its link, summary, issue type, status, assignee (or unassigned), and last update;
- the classification and the concrete overlap: which requested points it already covers and which it does not.

Offer the realistic choices: use the existing task (no new plan; route an update request to the responsible workflow), create a new task that is distinct (state the difference), or create a new task linked to the candidate (for example as a follow-up or sub-task).

If the user cannot be asked in this run, save the plan as `blocked` with the candidates under `Open questions/blockers`, and do not hand off.

## Recording

Record the result in the existing `task-creation-plan.md` fields; do not add a section or field:

- `Jira metadata/examples used`: the duplicate-check queries run (concise), the candidates reopened with their classification, or `duplicate check: no open covering task found`.
- `Open questions/blockers`: any unconfirmed **Covers** or **Partial overlap** candidate.
- `Parent/links`: the candidate key when the user chose a linked new task.
- `Description`: one sentence stating how the new task differs from a confirmed overlapping task.

Store keys and conclusions only, never copied issue text.
