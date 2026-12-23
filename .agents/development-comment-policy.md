# Development comment publication policy

## Mandatory registry preflight

In every mode, before a development specialist acts, read [`.agents/manifest.yaml`](manifest.yaml) and the resolver's active-repository manifests, at the verified revision, and find its exact name in the full `skill_groups.development.members` set (never from `skills`, routing, catalogs, memory, or prior runs). Reread per fingerprint; recheck per new specialist. Unresolvable: fail closed (no such specialist, no comment mutation).

## Strict prohibition

Development skills never create, edit, reply to, or delete GitHub comments (any kind, review bodies included) or Jira comments, nor delegate it. Reading is allowed; drafts go in chat on request. It overrides any publish step (report in chat; not incomplete). A task-level request is no exception; only a change to this policy is. Exceptions: the three below.

## Test-evidence Jira comment exception

`test-evidence-publisher` may create one Jira comment, or replace one, when:

- the runtime profile's Jira mutation capability names it;
- the user, `implementation-tester` in a user-started chain, the `evidence` stage of a user-started `task-delivery-controller` delivery without intake opt-out, or a `trusted` task changing e2e tests invoked it for the task, without a preview or no-publication request; that authorizes run, comment, and attachments, and it never asks;
- it is on the Jira issue the tested change implements (no final verdict needed);
- it reports one local-stack end-to-end run only: no `before` run, comparison, verdict, other planner case, unexecuted test, or link but to the issue's evidence attachments; a run whose tests got the same results as the issue's last published evidence comment publishes nothing;
- it attaches the screenshots and videos (optionally scanned result reports) that section 3 of its guide requires, one video for the whole run; after the comment is confirmed it deletes only the evidence-bundle attachments (bundle-id names) that this evidence name's own completed earlier publications recorded, that its own account uploaded, that the new comment does not carry and that no comment other than this name's own evidence comments shows (an older same-name evidence comment then shows broken images), never another author's, an unrecorded or an unprefixed attachment;
- it holds no credential, customer data, raw log, trace, HTML report, or capture showing either.

A run with different results replaces the issue's most recent comment when that comment is an end-to-end evidence comment that the same account posted; otherwise it posts a new comment. Never GitHub, another skill or issue, another comment, a reply, a comment deletion, or any attachment deletion beyond the one above. Only it posts (Jira integration or its bundled script); the tester and controller delegate.

## Developer-precheck pull-request comment exception

The repository-scoped pre-QA precheck skill may create one top-level PR conversation comment when:

- the PR is the verified one of the reviewed change, in the repository whose gate reads the precheck;
- no preview, read-only run, or no publication was requested;
- it carries the handoff, its QA-readiness line, and exactly one result marker with the full evaluated head SHA, per the repository's precheck source;
- it holds no credential, connection string, environment or configuration value, or customer data.

Create-only; never Jira, reviews, inline comments, another PR or skill, or edit/reply/delete; the skill posts it itself (verified checkout's GitHub CLI or connector).

## Fix-summary comment exception

`jira-fix-summary` may create one Jira comment and one top-level PR conversation comment, or edit its own earlier one of each, when:

- the runtime profile's Jira mutation capability names it;
- the user invoked it for the task, without a preview or no-publication request;
- the Jira issue is the one the fix implements and the PR is the verified one of that fix;
- the Jira comment follows its template (issue, steps to reproduce, before-fix video, solution, files changed, branch, pull request, tests, after-fix videos) with facts only from the diff, the session's test output and the recordings, and the PR comment holds only its marker, the Jira comment link and the head commit (that link is the one Jira key a PR comment may carry);
- it holds no credential, connection string, server or database name, environment or configuration value, customer data, raw log, or capture showing one.

The Jira comment proceeds under every profile once invoked; the PR comment is `external-publication`, which proceeds under `trusted` and asks under `ask`.

It uploads the media its comment embeds; never another author's or skill's comment, a reply, a deletion of a comment or attachment, a review, an inline comment, a transition, or a field. Only it posts (Jira integration and the verified checkout's GitHub CLI or connector).

## Development-skill registry

The root manifest owns generic membership and extension discovery; repository manifests own theirs. Only explicit listing counts; each name appears once in `skills`. `pr-reviewer` is not one (own contracts); never add it or route its comments through one. A skill added or repurposed for development work joins the group in the same change.

Code comments: [authoring rules](../code-quality/authoring-rules.md). Other mutations: their owners.
