# `codex-local` runtime profile

Codex setup under [`../../setup/codex-local/`](../../setup/codex-local/); shared local-agent baseline unless stated.

- Other-repository publication: [`../../setup/codex-local/preferences/README.md`](../../setup/codex-local/preferences/README.md). GitHub integration is metadata only.
- Read [Codex setup procedures](local-agent-setup.md#codex) before installing, changing, or repairing Codex setup, native settings, or skill installations. Codex consumes `%USERPROFILE%\.agents\skills`; no `.codex` directory is synchronized.
- Before first skill use in every task, run the freshness, skill-tree, and `scripts/verify_codex_instructions.py` checks of [`../../setup/codex-local/AGENTS.fragment.md`](../../setup/codex-local/AGENTS.fragment.md) ([details](../../setup/codex-local/README.md#mandatory-task-start-skill-check)), repairing through shared setup; never reuse a previous task's check.

## Automatic archiving

Apply the [shared completion rules](local-agent-baseline.md#shared-local-agent-baseline). Archive automatically only after Codex confirms that the latest turn completed successfully and saved the final reply for the completed task. An idle chat, a progress update, or an interrupted turn is insufficient. Use a post-turn action that checks at execution that the completed turn is still the latest one and that the chat has no active turn or queued input. A resumed chat stays open.

`set_thread_archived` acts immediately. Never call it from the chat's own turn to finish a task. If the client offers only immediate archiving or cannot verify completion when it archives, keep the chat open.
