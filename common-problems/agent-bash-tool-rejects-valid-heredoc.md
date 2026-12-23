# Agent Bash tool rejects a valid heredoc with an unexpected EOF

- Last verified: 2026-10-28
- Context: Claude Code Bash tool on Windows (Git Bash) writing a file or feeding a script through a long quoted heredoc (`cat > file <<'EOF'`, `python - <<'PYEOF'`)
- Occurrences: 1
- Last occurred: 2026-10-28

## Problem
A call that writes a long file or Python script through a quoted heredoc fails before running anything, with `/usr/bin/bash: -c: line <n>: unexpected EOF while looking for matching` and a quote character. The reported line lies inside the heredoc body, which holds quotes or apostrophes (TypeScript, Python triple quotes, Markdown tables). The agent then has to rewrite the file another way.

## Cause
The command is valid Bash: `bash -n` accepts the same text saved to a file. The failure is in how the agent tool hands a long multi-line command to Bash, not in Bash syntax; the exact mechanism is not verified. Short heredocs, including ones with apostrophes, run normally, so the failure looks random.

## Solution
Write file content with the agent's Write tool (or Edit for a change), then run it with a short command: `python <script>`, `node <script>`, or a command that reads the file. Keep heredocs to a few lines without quotes in the body. For text with characters that a command line mangles, also write it to a file instead of passing it inline.

## Validation
Three commands that failed this way (a 111-line Python heredoc, a 186-line pair of TypeScript heredocs, and a 104-line Markdown heredoc) all passed `bash -n`; in each session, writing the same content with the Write tool and running it succeeded on the next call.

## Scope and limits
Applies to agent shell tools that forward the command text to Bash. A command that `bash -n` itself rejects is a real quoting error: fix the quoting, for example a PowerShell backtick escape inside a Bash double-quoted string.
