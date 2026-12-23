# Claude Code subprocess sandbox cannot start on a hardened runner, and the job stays green

- Last verified: 2026-12-02
- Context: Claude Code 2.1.x run by `anthropics/claude-code-action` with `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`, on a self-hosted Linux runner (Ubuntu 24.04, bubblewrap 0.9) whose systemd service sets `ProtectKernelTunables=yes`
- Occurrences: 1
- Last occurred: 2026-12-02

## Problem

An agent job ends with success after a few turns and a few seconds of agent time, and did none of its work. Every Bash call of the agent returned one of these errors, which the job log does not show because the action hides the agent's output:

- `Sandbox is required but failed to initialize: Sandbox dependencies not available: socat not installed`
- `bwrap: cannot open /proc/sys/user/max_user_namespaces: Read-only file system`

The agent then reports that it has no shell and stops, and the action still exits with success.

## Cause

With the subprocess environment scrub on, Claude Code runs each Bash command in a bubblewrap sandbox and refuses to run it outside. The sandbox needs `socat` as well as `bwrap`. It also starts bubblewrap with `--disable-userns`, which writes the limit of the user namespace it creates under `/proc/sys/user`; `ProtectKernelTunables=yes` makes all of `/proc/sys` read-only for the service, so that write fails. A plain `bwrap ... true` test without `--unshare-user --disable-userns` passes and hides the second cause.

## Solution

1. Install `socat` next to `bubblewrap` on the runner host.
2. Keep `ProtectKernelTunables=yes` and add `ReadWritePaths=-/proc/sys/user` to the runner service, then reload systemd and restart the service.
3. Before the agent step, fail the job when a tool is missing or when `bwrap --ro-bind / / --dev /dev --unshare-pid --unshare-user --proc /proc --disable-userns true` fails, so the outage is red and names its cause.

To read what the agent saw when the log hides it, copy `$RUNNER_TEMP/claude-execution-output.json` on the runner host before the job ends, or read the session file under the job's `HOME/.claude/projects/` while it runs.

## Validation

In a transient systemd unit with the service's properties, the bubblewrap command above exits 1 with the read-only error, and exits 0 once `ReadWritePaths=-/proc/sys/user` is added. With the exception, writing `/proc/sys/kernel/sysrq` still fails with `Read-only file system`, and the unprivileged runner account still gets `Permission denied` on the host's `max_user_namespaces`. After both corrections, the agent's Bash calls return output and the task runs to its end.

## Scope and limits

Applies when the scrub is on; with it off, Claude Code uses no sandbox and needs neither tool. The check covers the user and PID namespaces and `/proc`, not the sandbox's network setup. A host that restricts unprivileged user namespaces another way, such as an AppArmor policy, fails the same check for a different reason and needs its own correction.
