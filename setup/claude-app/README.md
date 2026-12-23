# Claude app Agent Context adapter

Thin adapter for the [`claude-app`](../../docs/runtime-profiles/claude-app.md) profile, which owns every rule. Nothing is installed. It is an [optional, best-effort client](../README.md#entry-points).

Paste into the Claude app project instructions:

```text
This project is the Claude app workspace for Agent Context (wbl-org/agent-context), the governance and evidence repository for development agents working on the organization's repositories.

- Runtime profile: claude-app (docs/runtime-profiles/claude-app.md, lifecycle mode local-agent-handoff). Adapter: setup/claude-app/README.md.
- Attach and clone wbl-org/agent-context at the start of development work. For each task, resolve the exact target repository, mode and project, then read every file returned by scripts/resolve_instruction_scope.py with --runtime-profile claude-app.
- Read and change Agent Context only through the session clone; never download an Agent Context release archive (the attached agent-context-<tag>.zip or "Source code (zip)"), which only ChatGPT obtains.
- Route intent through .agents/routing.json to the owner skill. If it is not installed, say so instead of improvising.
- .agents/preferences.md, .agents/development-comment-policy.md and docs/source-priority.md are mandatory and take precedence where more specific.
- The repository, live GitHub, Jira, source code, tests and CI are authoritative; revalidate stored conclusions before relying on them.
- Never store plans or run records in project knowledge or memory; the privacy and retention rules are in docs/development-workflows.md section 12.
```

In the session clone root, `python3 setup/claude-app/bootstrap.py --source-repository <owner/repository> --mode <read-only|planning|mutation|skill-maintenance>` sets `core.hooksPath` to `setup/git-hooks` unless a scope sets it (another effective value: exit 1, unchanged), resolves with `--runtime-profile claude-app` into one bundle under `.cache/instruction-bundles`, and prints the fingerprint and bundle path. Read every returned path; keep the fingerprint for the run record. Manually: `python3 scripts/resolve_instruction_scope.py --repository-root . --runtime-profile claude-app --source-repository <owner/repository> --mode <mode>`, and `git config core.hooksPath setup/git-hooks` before the first push. Record and check the reviewer's verdict with `python3 scripts/review_approval.py approve <commit> --verdict-file <verdict.txt> --reviewer <name>` and `python3 scripts/review_approval.py status <commit>`.
