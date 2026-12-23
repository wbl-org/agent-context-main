# Claude Code blocks a foreground sleep in an agent shell call

- Last verified: 2026-11-23
- Context: Claude Code agents waiting for a build, a server, a background task or a file through the Bash tool
- Occurrences: 1
- Last occurred: 2026-11-23

## Problem
A shell call that starts with `sleep N`, or chains a `sleep` before a poll such as `sleep 30 && cat log` or `sleep 10; tail -5 out.txt`, fails before it runs with a `Blocked: sleep N followed by: ...` tool error that points to Monitor. The agent reads the message, then retries another way, so each block costs a whole tool round trip. The weekly correction miner tracks these blocks under the cluster `error:blocked sleep or poll`.

## Cause
Claude Code refuses a foreground `sleep` in the agent Bash tool by itself: a background command notifies the agent when it ends, so a timed wait only wastes the turn. Agents still reach for `sleep` first, from habit.

## Solution
Wait without `sleep` from the first command:
- for a command that runs long, start it with the shell tool's `run_in_background` and continue; the session is notified when it exits, so never poll its output file;
- to wait for a condition, such as a file appearing, a port answering or a log line, use a background Bash until-loop for a single completion notification; for a stream of events, use Monitor with `command`, `description`, and `timeout_ms`, for example `{"command":"tail -f app.log | grep --line-buffered ERROR","description":"Watch errors","timeout_ms":300000}`;
- for a short delay that a later step really needs, make the command itself wait for the condition it needs instead of a fixed time.

The `shell-guard` mod names this pitfall in its session-start lesson, so agents see it before their first command. It adds no refusal of its own, since that would only replace one refusal with another.

## Validation
The client's block message and the Bash tool description both name `run_in_background` and Monitor as the supported ways to wait; commands started that way ran without the block in the sessions that hit it.

## Scope and limits
Verified for the Claude Code Bash tool. Its PowerShell tool only discourages an unneeded `Start-Sleep`, and the miner's `sleep` class counts both, so a `Start-Sleep` there may not be blocked; the same waits still apply. A `sleep` inside a script that the command runs is not seen by the block. Other agent clients may not block `sleep`; the advice still saves their turns.
