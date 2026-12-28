# Local-agent session leases

> Owner: `wbl-org/agent-context` shared local-agent workspace contract
> Scope: named leases that tell parallel local sessions who holds a branch, a pull request, a checkout, a Docker stack or an end-to-end run

Read this procedure before a step that pushes to a work branch, delivers on a pull request, uses or stops a Docker stack, or starts an end-to-end run that another local session of this machine may also use, and before changing it. It grants no permission: a lease only tells a session to stop before a write that another live session owns.

## Command

`python <Agent Context checkout>/scripts/session_lease.py`, by full path, works the same for Claude, Codex and Copilot sessions: the leases are JSON files under the machine-wide state directory of `scripts/machine_lock.py` (`%LOCALAPPDATA%\agent-context\leases`, `$XDG_CACHE_HOME/agent-context/leases` or `~/.cache/agent-context/leases`; `AGENT_CONTEXT_MACHINE_STATE` overrides it).

| Command | Effect | Statuses (exit 0) | Exit 1 |
|---|---|---|---|
| `acquire --kind <kind> --name <name> --session <id> [--note <text>] [--ttl <seconds>] [--pid <pid>]` | take the lease, or renew this session's own | `acquired` (with `replaced` when a dead holder's lease was taken over), `renewed` | `held` |
| `check --kind <kind> --name <name> --session <id>` | read only | `free` (with `deadHolder` when one is left), `own` | `held` |
| `release --kind <kind> --name <name> --session <id> [--force]` | remove this session's lease | `released`, `absent`, `not-held` (a dead holder's lease, left for `prune`) | `held` |
| `list [--kind <kind>] [--live] [--table]` | every lease with `live` and `state` | `listed` | — |
| `prune` | remove the leases whose holder is dead | `pruned` | — |
| `holder` | the process a lease taken here would name | `holder` | — |

Every command prints one JSON object (`list --table` a table); exit 2 means an invalid input or an unreadable lease, with status `error`. A `held` result names the holder's session, note, process, `acquiredAt` and `expiresAt`. Other scripts import the module and call `acquire`, `check`, `release`, `list_leases` and `prune`, which return the same objects.

## Names and sessions

| Kind | Name | Taken by |
|---|---|---|
| `branch` | `<owner>/<repository>:<branch>` | the session that commits to and pushes a work branch; also the mutex `wbl-org/agent-context:cleanup-merge`, which the `cleanup` skill holds from its `prepare` merge of idle Agent Context worktrees to the end of its `finish` |
| `pr` | `<owner>/<repository>#<number>` | the session that delivers or corrects an open pull request |
| `checkout` | the checkout's folder | a session that works in a checkout that is not its own worktree |
| `docker` | the compose project name | the session that starts, rebuilds or uses that stack |
| `e2e` | the compose project of the stack under test, else `<owner>/<repository>` | the session running an end-to-end run, for the run's duration |

- The repository part of a `branch` or `pr` name and a checkout path are compared without case; a branch name keeps its case.
- Never lease a default branch (`main`, `master`, `develop` or the repository's own): sessions publish to it by merging, under the baseline and the pre-push gate.
- `--session` is the session's stable id: in Claude, its CLI session id (the UUID in its scratchpad path) or its `local_` id; in Codex or Copilot, any id unique to the session, such as `codex-<thread id>`. Subagents of a session use the session's id.
- A prompt that is only a pull request URL takes that pull request's `pr` lease for 30 minutes before any work, note `route_target`, through [`route_target.py`](../../scripts/route_target.py) (the `target-router` mod in Claude, `--session <id> --take-lease` elsewhere), and is refused when another live session holds the `pr` or `branch` lease. The delivery renews it under the same session id (rule 2).

The task-delivery-controller's capability-gated unattended protocol requires a shared target reservation that survives ordinary lease release and expiry. `delegation_guard.py` implements it locally: a reserved branch or pull request answers `reserved` (exit 1) from `session_lease.py acquire` and `check`, `route_target.py` and `dev_run.py new`, and the push gate refuses any pusher that is not the reservation's owner (`AGENT_CONTEXT_SESSION_ID` with `AGENT_CONTEXT_RUN_ID`; `acquire` and `check` take `--run-id`). An unreadable reservation refuses too. Delegation remains disabled, so long deliveries stay foreground, until `delegation_guard.py enable` records a verified scheduler. Do not share a delegation-enabled target domain with an incompatible entry path. See the delegation protocol for the separate reservation lifecycle, including terminal cleanup after verified fencing.

## Push-gate ownership

The Agent Context local pre-push gate checks the actual GitHub destination branch in each ref update, including new branches and deletions, before looking up review approvals and again immediately before a successful hook exit. A free or expired lease does not block a push; an existing live lease requires both the owning session ID and its live holder process. When pushing a leased branch, the owning agent must set the environment variable `AGENT_CONTEXT_SESSION_ID` for the Git invocation to the same stable ID used to acquire the lease. A different process, a missing or different session ID, an unreadable or malformed lease, or an open Claude session whose original holder process ended refuses the push. The same session must renew its lease from its current process before retrying. Do not set another session's ID or override its lease.

For every acquired or renewed branch lease, carry the same session ID through each Git invocation that pushes it and through the `git_state.py --push-preflight` run before it, which replays the gate's lease check, not just through the lease command; a delegated run carries its `AGENT_CONTEXT_RUN_ID` the same way. In a POSIX shell (including Git Bash), use `AGENT_CONTEXT_SESSION_ID="$session_id"` before `git push ...` or Yeet's guarded push. In PowerShell, save the previous process environment value, set `$env:AGENT_CONTEXT_SESSION_ID` to the session ID, invoke Git, preserve Git's exit status, and restore the previous value in `finally` (remove it if it was absent). In a native client launching Git directly, supply the variable only in the child process environment. These rules apply to Claude, Codex and Copilot; never persist the value in user or machine settings. A renewed lease uses the same session ID, and each retry must carry it.

The check uses the push URL, not the name of the remote or the local branch. It applies to GitHub HTTPS and SSH destinations recognized by the hook; non-GitHub destinations, tags and unchanged refs are outside this check. Default branches are still not leased. This is local coordination, not a server-side authorization boundary: it cannot protect pushes performed without the installed hook or via a GitHub API. The final recheck narrows but cannot eliminate the race between reading the leases and the remote accepting the push; the hook does not reserve the refs until the remote update completes.

The Git-driven integration fixture in `scripts/tests/test_push_lease_gate.py` exercises the installed hook with real Git ref updates, child-process environment, lease acquisition and renewal, and a distinct live holder, using a local bare repository in place of the SSH transport. It does not exercise Claude desktop's `claude.exe` launcher/session store, Codex or Copilot's native Git invocation, PowerShell environment restoration, or a real GitHub transport. Those client/platform boundaries require separate native-client validation.

## Holder liveness

A lease names its holder's long-lived process: the nearest ancestor of the command that is not a shell, a wrapper such as `timeout`, or a Python launcher, normally the agent client (in Claude desktop, the session's own `claude.exe`); `holder` shows it, and `--pid` names another one. A Claude Code background command on Windows runs behind Git Bash's `timeout`, whose chain ends at a parent that no longer runs; when only shells and wrappers lie below that cut, the holder is the `claude` process that `CLAUDE_PID` names, so a lease taken in the foreground and a push run in the background name the same holder. That holder comes from the environment, so a process that copies both `AGENT_CONTEXT_SESSION_ID` and `CLAUDE_PID` from another session passes the push gate: leases coordinate cooperating local sessions and are no security boundary. The holder is dead, and the lease free, when:

- the lease expired: `--ttl` seconds after its last `acquire`, eight hours by default, `0` for none; or
- its process no longer runs, or its PID now names a process started later, and the Claude desktop session store holds no open (not archived) session with that id.

## Rules

1. **Before the write, take or check.** Take the lease that the table names before the first write it covers; a session that only pushes checks the `branch` lease. On `held`, do not perform the write: report the holder (session, note, since) and wait for its release, choose another resource, or stop with the status the owner skill gives a blocker. Never retry under another session id, delete or edit a lease file, or reach the refused effect another way.
2. **Renew a long task.** Acquire again at each phase change, so a task longer than the TTL keeps its lease.
3. **Release at the end.** Release every lease the session took when its task reaches a terminal status, an early stop and a failure included, and before archiving the session; a lease taken only for one step is released right after it. A dead session's leases free themselves.
4. **Force only on the user's word.** `release --force` removes another session's live lease; use it only when the user names that lease in this conversation, and report the holder it removed.
5. **Report the table.** `list --table` shows every lease; the `ac-health` mod shows the live ones.
6. **Side sessions hold their own.** A side session takes and releases its leases under its own session id; the session that started it never takes, releases or forces one for it. Before starting side sessions, `list --live` shows what other live sessions hold, and a task whose resource is held waits for its holder. For delivery sessions, `delivery_sessions.py` (a source-repository command, not in the public projection) reads these leases and the delivery plans without writing either: `list --fetch` groups by state (`Needs you` first) the deliveries that hold a lease or started within `--since-days` (3 by default), `slots` gives how many more sessions to start now (the machine cap, a batch of about five shrinking as the weekly quota nears a 10% reserve, `--max-sessions`, less every live session holding a `branch` or `pr` lease; at most the machine cap less every running agent session, with or without a lease, the caller's included; at most the sessions the available memory fits, at 4 GiB each; none while the home folder's disk is under 10 GiB; and at most the worktree places left under the worktree cap of the `--checkout` repository, the Agent Context checkout by default; without `--sessions` a worktree a running session holds still takes a place, and with it so does a free one a new session could reuse, so the count errs on the low side; exit 1 when none), the weekly used share coming from `--weekly-used <percent>`, else `AGENT_CONTEXT_WEEKLY_USED`, else the value that the status line recorder [`weekly_quota.py`](../../scripts/weekly_quota.py), off by the user's decision (#625), saved within the hour (unknown otherwise: full batch), and `resume <run ID>` prints the plan and latest handoff a new session resumes from. A lease the starting session took itself, such as the `pr` lease the `target-router` mod takes for a bare pull request URL, is released with `release` before the side session that delivers that target starts.
