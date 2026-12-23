# `copilot-local` runtime profile

Copilot setup under [`../../setup/copilot-local/`](../../setup/copilot-local/); shared local-agent baseline unless stated.

- Local Git when the VS Code workspace exposes it; editor diagnostics only when tools expose them. No other commit, push, or release exception.
- [`setup-copilot-agent-context.ps1`](../../setup/copilot-local/setup-copilot-agent-context.ps1) installs only the managed block in `.copilot\instructions\COPILOT.md.instructions.md` (new file: `applyTo: '**'`; restrictive existing activation fails closed, never broadened). Copilot uses `%USERPROFILE%\.agents\skills` where supported; no skill copy, no `.copilot` replacement.
