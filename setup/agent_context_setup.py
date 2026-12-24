#!/usr/bin/env python3
"""Install, validate, or sync the Agent Context local setup with the Python setup core.

`install` prepares the checkout, installs the shared skills under
`<agents>/skills` and, when enabled, the Claude-native skills under
`<claude-home>/skills`, the client instruction blocks, the Claude session hook,
and the native config fragments, records the setup state, and prints the
validation result as JSON. `validate` prints the same JSON without changing
anything. Both exit with 1 when the result is not `passed` or setup stops with an
error.

`sync` is the Claude SessionStart hook: it keeps the installed skills current,
prints the hook JSON only when the session should be told (or with `--always`),
and always exits with 0.

PowerShell setup uses the same Antigravity discovery manifest handler.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

# The Codex config sync parses TOML with tomllib, which Python 3.11 added.
if sys.version_info < (3, 11):
    sys.exit(
        "Agent Context setup requires Python 3.11 or later (it imports tomllib); "
        f"this is Python {'.'.join(str(part) for part in sys.version_info[:3])}."
    )

# The package directory shares this script's name, so it must come first on the
# path; no bytecode is written into the checkout, which setup requires clean.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "shared"))

from agent_context_setup import claude_agents, next_playwright  # noqa: E402
from agent_context_setup.claude_agents import verify_for_project, verify_probe  # noqa: E402
from agent_context_setup.adapters import check_antigravity_skills_config, install_antigravity_skills_config  # noqa: E402
from agent_context_setup.install import (  # noqa: E402
    CLIENTS,
    DEFAULT_CLIENTS,
    TOGGLES,
    InstallOptions,
    check_managed_roots,
    check_options,
    default_clients,
    run_install,
)
from agent_context_setup.paths import SetupError, default_paths, normalize  # noqa: E402
from agent_context_setup.repository import DEFAULT_REPOSITORY_URL  # noqa: E402
from agent_context_setup.session_sync import (  # noqa: E402
    LOCK_FILE,
    SyncLock,
    failure_result,
    hook_payload,
    read_shell_guard_lesson,
    run_sync,
)
from agent_context_setup.validate import validate_setup  # noqa: E402

CHECKOUT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# A session sync holds the lock for seconds; a manual install waits for it.
INSTALL_LOCK_TIMEOUT_SECONDS = 120


def _locked_install(options: InstallOptions, timeout_seconds: float) -> dict[str, object]:
    # `run_sync` holds this lock while it calls `run_install`, and the file lock is
    # not re-entrant, so the install command takes it here and not in `run_install`.
    # Taking the lock creates the agents root and its lock file, so contradictory
    # options and roots that overlap the checkout or are links are refused first.
    check_options(options)
    check_managed_roots(options)
    agents_path = normalize(options.agents_path)
    lock = SyncLock(os.path.join(agents_path, LOCK_FILE), timeout_seconds)
    if not lock.acquire():
        raise SetupError(
            f"Another Agent Context skill sync or setup is still running for {agents_path}. "
            "Wait for it to finish, then run setup again."
        )
    try:
        return run_install(options)
    finally:
        lock.release()


def _clients(values: list[str]) -> list[str]:
    requested = [part.strip() for value in values for part in value.split(",") if part.strip()]
    known = {client.casefold(): client for client in CLIENTS}
    unknown = [value for value in requested if value.casefold() not in known]
    if unknown:
        raise argparse.ArgumentTypeError(f"unknown client(s): {', '.join(unknown)}; choose from {', '.join(CLIENTS)}")
    return [known[value.casefold()] for value in requested]


def _lock_timeout(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid float value: '{value}'") from None
    if not 0 <= seconds <= 3600:
        raise argparse.ArgumentTypeError("must be between 0 and 3600")
    return seconds


def _fetch_interval(value: str) -> int:
    try:
        minutes = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid int value: '{value}'") from None
    if not 0 <= minutes <= 1440:
        raise argparse.ArgumentTypeError("must be between 0 and 1440")
    return minutes


def _add_path_options(parser: argparse.ArgumentParser, defaults: dict[str, str], homes: tuple[str, ...]) -> None:
    parser.add_argument("--repository-path", default=defaults["repository"], help="Agent Context checkout (default: %(default)s)")
    parser.add_argument("--agents-path", default=defaults["agents"], help="shared agents root (default: %(default)s)")
    for home in homes:
        parser.add_argument(f"--{home}-home", default=defaults[home], help=f"{home.capitalize()} home (default: %(default)s)")
    parser.add_argument(
        "--allow-unrelated-local-changes",
        action="store_true",
        help="tolerate local changes outside the protected installation inputs",
    )


def build_parser() -> argparse.ArgumentParser:
    defaults = default_paths()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    install = commands.add_parser("install", help="install the skill surfaces and validate them")
    install.add_argument(
        "--clients",
        nargs="+",
        metavar="CLIENT",
        help=(
            f"clients to set up among {', '.join(CLIENTS)}, separated by spaces or commas "
            f"(default: {' '.join(DEFAULT_CLIENTS)}, plus any other client an earlier setup recorded)"
        ),
    )
    install.add_argument("--repository-url", default=DEFAULT_REPOSITORY_URL, help="origin URL (default: %(default)s)")
    install.add_argument("--branch", default="main", help="branch to install from (default: %(default)s)")
    _add_path_options(install, defaults, ("codex", "claude", "copilot", "antigravity"))
    install.add_argument("--git-user-name", default="WBLD4A", help="checkout user.name (default: %(default)s)")
    for option in (
        "--claude-native-skills",
        "--claude-session-sync",
        "--claude-skill-effort",
        "--claude-settings-sync",
        "--codex-config-sync",
    ):
        install.add_argument(option, type=str.lower, choices=TOGGLES, default="unchanged", help="default: %(default)s")
    install.add_argument(
        "--claude-repository-checkouts",
        action="append",
        metavar="PATH",
        help=(
            "application checkout that receives its repository-scoped Claude skills; repeat it or separate paths "
            "with ';'. The list is recorded and replaces the previous one; an empty value clears it"
        ),
    )
    install.add_argument(
        "--replace-existing-skills",
        action="store_true",
        help="back up unproven entries at managed skill names before replacing them",
    )
    install.add_argument("--skip-repository-update", action="store_true", help="install the checkout without fetching")
    install.add_argument(
        "--skip-client-instructions",
        action="store_true",
        help="leave the client instruction files and their recorded state unchanged",
    )
    install.add_argument(
        "--lock-timeout-seconds",
        type=_lock_timeout,
        default=INSTALL_LOCK_TIMEOUT_SECONDS,
        help="seconds to wait for a running skill sync or setup of this installation (default: %(default)s)",
    )

    validate = commands.add_parser("validate", help="validate the installation without changing it")
    _add_path_options(validate, defaults, ("codex", "claude", "copilot", "antigravity"))
    validate.add_argument(
        "--clients",
        nargs="*",
        metavar="CLIENT",
        help="client instruction blocks to check (default: those the setup state records)",
    )

    sync = commands.add_parser("sync", help="keep the installed skills current (the Claude SessionStart hook)")
    sync.add_argument("--repository-url", default=DEFAULT_REPOSITORY_URL, help="origin URL (default: %(default)s)")
    sync.add_argument("--branch", default="main", help="branch to follow (default: %(default)s)")
    sync.add_argument("--repository-path", default=CHECKOUT, help="Agent Context checkout (default: the checkout of this script)")
    sync.add_argument("--agents-path", default=defaults["agents"], help="shared agents root (default: %(default)s)")
    sync.add_argument("--claude-home", default=defaults["claude"], help="Claude home (default: %(default)s)")
    sync.add_argument(
        "--fetch-interval-minutes",
        type=_fetch_interval,
        default=10,
        help="minimum minutes between fetch attempts, 0 to always fetch (default: %(default)s)",
    )
    sync.add_argument("--skip-claude-ai-report", action="store_true", help="skip the claude.ai skill copy comparison")
    sync.add_argument("--skip-skills-upload", action="store_true", help="skip packaging the skill archives in .agents/skills-upload")
    sync.add_argument("--always", action="store_true", help="print the hook JSON even when nothing is notable")

    roles = commands.add_parser("verify-claude-agents", help="check the installed agent files and project overrides")
    roles.add_argument("--repository-path", default=CHECKOUT)
    roles.add_argument("--claude-home", default=os.environ.get("CLAUDE_CONFIG_DIR") or defaults["claude"])
    roles.add_argument("--project-path", required=True)
    roles.add_argument("--add-dir", action="append", default=[], help="directory added to the session (--add-dir); repeatable")
    roles.add_argument("--probe-role", action="append", default=[], choices=("ac-reviewer", "ac-tester"),
                       help="inspect observed settings in a recorded probe run for this role; repeatable")
    roles.add_argument("--session-id", help="Claude session id that holds the probe run")
    roles.add_argument("--transcripts-root", help="Claude projects folder (default <claude-home>/projects)")

    managed = commands.add_parser("claude-agents", help="preflight, install, check or sync the managed Claude agents")
    managed.add_argument("action", choices=("preflight", "install", "check", "sync"))
    managed.add_argument("--repository-path", default=CHECKOUT)
    managed.add_argument("--claude-home", default=os.environ.get("CLAUDE_CONFIG_DIR") or defaults["claude"])

    playwright = commands.add_parser("next-playwright", help="install or check the Playwright of the Next handoff script")
    playwright.add_argument("action", choices=("install", "check"))
    playwright.add_argument("--repository-path", default=CHECKOUT)
    playwright.add_argument("--agents-path", default=defaults["agents"])
    playwright.add_argument("--npm", help="npm command to run (default: npm on PATH)")
    playwright.add_argument("--no-npm", action="store_true", help="only report a missing install (session-start sync)")

    discovery = commands.add_parser("antigravity-skills", help="manage Antigravity's shared skills discovery entry")
    discovery.add_argument("action", choices=("preflight", "install", "validate"))
    discovery.add_argument("--agents-path", default=defaults["agents"])
    discovery.add_argument("--antigravity-home", default=defaults["antigravity"])
    return parser


def _write_stdout(text: str) -> None:
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        buffer.write(text.encode("utf-8"))
        buffer.flush()
    else:
        sys.stdout.write(text)
        sys.stdout.flush()


def _hook_input() -> tuple[str, str | None]:
    """The SessionStart hook input and its source, or ("", None) when absent or unreadable."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return "", None
        raw = sys.stdin.read()
        parsed = json.loads(raw) if raw.strip() else {}
        source = parsed.get("source") if isinstance(parsed, dict) else None
        return raw, source if isinstance(source, str) else None
    except Exception:  # noqa: BLE001
        return "", None


def _resume_context(raw: str, repository_path: str) -> str | None:
    """The delivery resume line of scripts/delivery_resume_hook.py for this hook input, or None."""
    try:
        import importlib.util

        from pathlib import Path

        script = Path(normalize(repository_path)) / "scripts" / "delivery_resume_hook.py"
        spec = importlib.util.spec_from_file_location("delivery_resume_hook", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        hook_input = json.loads(raw)
        leases = module._session_lease().list_leases()
        return module.resume_context(hook_input, leases, module.default_logs_root())
    except (Exception, SystemExit):  # noqa: BLE001
        return None


def _compaction_brief(raw: str, repository_path: str, agents_path: str) -> str | None:
    """The brief scripts/compaction_brief.py saved before this compaction, or None."""
    try:
        import importlib.util

        from pathlib import Path

        script = Path(normalize(repository_path)) / "scripts" / "compaction_brief.py"
        spec = importlib.util.spec_from_file_location("compaction_brief", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.restore_context(json.loads(raw), Path(normalize(agents_path)))
    except (Exception, SystemExit):  # noqa: BLE001
        return None


def _sync(arguments: argparse.Namespace) -> int:
    # The hook must never fail the session: every problem becomes a message, stdout
    # carries only the hook JSON, and the exit code is always 0. After a compaction
    # or a native resume, the hook input selects the running delivery this session
    # resumes (scripts/delivery_resume_hook.py) and a compaction also restores the brief
    # scripts/compaction_brief.py saved; a compaction skips the skill sync.
    raw, source = _hook_input()
    resume = _resume_context(raw, arguments.repository_path) if source in ("compact", "resume") else None
    brief = _compaction_brief(raw, arguments.repository_path, arguments.agents_path) if source == "compact" else None
    resume = "\n".join(part for part in (resume, brief) if part) or None
    if source == "compact":
        result: dict = {"status": "skipped", "notify": False}
    else:
        result = _run_sync(arguments)
    # Like sync-claude-skills.ps1: the shell-guard lesson is printed at every start,
    # alone and without a message when the sync has nothing notable.
    try:
        lesson = read_shell_guard_lesson(normalize(arguments.agents_path))
    except Exception:  # noqa: BLE001
        lesson = None
    notify = bool(result.get("notify")) or arguments.always
    if notify or lesson or resume:
        payload = hook_payload(result, lesson, notify)
        if resume:
            output = payload.setdefault("hookSpecificOutput", {"hookEventName": "SessionStart"})
            existing = output.get("additionalContext") or ""
            output["additionalContext"] = resume + ("\n" + existing if existing else "")
        _write_stdout(json.dumps(payload, separators=(",", ":")))
    return 0


def _run_sync(arguments: argparse.Namespace) -> dict:
    try:
        return run_sync(
            repository_url=arguments.repository_url,
            branch=arguments.branch,
            repository_path=arguments.repository_path,
            agents_path=arguments.agents_path,
            claude_home=arguments.claude_home,
            fetch_interval_minutes=arguments.fetch_interval_minutes,
            skip_claude_ai_report=arguments.skip_claude_ai_report,
            skip_skills_upload=arguments.skip_skills_upload,
            always_report=arguments.always,
        )
    except Exception as exc:  # noqa: BLE001
        return failure_result(arguments.agents_path, exc)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    if arguments.command == "sync":
        return _sync(arguments)
    try:
        if arguments.command == "verify-claude-agents":
            if arguments.probe_role and not arguments.session_id:
                parser.error("argument --probe-role requires --session-id")
            repository, claude_home = normalize(arguments.repository_path), normalize(arguments.claude_home)
            verify_for_project(repository, claude_home, normalize(arguments.project_path),
                               tuple(normalize(path) for path in arguments.add_dir))
            observations = [verify_probe(repository, claude_home, role, arguments.session_id,
                                         normalize(arguments.transcripts_root) if arguments.transcripts_root else None)
                            for role in dict.fromkeys(arguments.probe_role)]
            # No supported runtime record binds the current session to the selected definition
            # and its actual turn limit. Passing diagnostics must never authorize dispatch.
            result = {"status": "passed", "dispatchAllowed": False,
                      "dispatchBlocker": "Effective Claude definition provenance and turn limits are unavailable "
                                        "for file-installed roles; use the bounded-roles mod types.",
                      "observations": observations}
        elif arguments.command == "claude-agents":
            result = claude_agents.action(arguments.action, normalize(arguments.repository_path),
                                          normalize(arguments.claude_home))
        elif arguments.command == "next-playwright":
            result = next_playwright.action(arguments.action, normalize(arguments.repository_path),
                                            normalize(arguments.agents_path), arguments.npm, not arguments.no_npm)
        elif arguments.command == "antigravity-skills":
            home = normalize(arguments.antigravity_home)
            agents = normalize(arguments.agents_path)
            if arguments.action == "validate":
                problem = check_antigravity_skills_config(home, agents)
                if problem is not None:
                    raise SetupError(problem)
            else:
                install_antigravity_skills_config(home, agents, preflight_only=arguments.action == "preflight")
            result = {"status": "passed"}
        elif arguments.command == "install":
            try:
                clients = default_clients(arguments.agents_path) if arguments.clients is None else _clients(arguments.clients)
            except argparse.ArgumentTypeError as exc:
                parser.error(f"argument --clients: {exc}")
            result = _locked_install(
                InstallOptions(
                    clients=clients,
                    repository_url=arguments.repository_url,
                    branch=arguments.branch,
                    repository_path=arguments.repository_path,
                    agents_path=arguments.agents_path,
                    codex_home=arguments.codex_home,
                    claude_home=arguments.claude_home,
                    copilot_home=arguments.copilot_home,
                    antigravity_home=arguments.antigravity_home,
                    git_user_name=arguments.git_user_name,
                    claude_native_skills=arguments.claude_native_skills,
                    claude_session_sync=arguments.claude_session_sync,
                    claude_skill_effort=arguments.claude_skill_effort,
                    claude_settings_sync=arguments.claude_settings_sync,
                    codex_config_sync=arguments.codex_config_sync,
                    claude_repository_checkouts=arguments.claude_repository_checkouts,
                    replace_existing_skills=arguments.replace_existing_skills,
                    skip_repository_update=arguments.skip_repository_update,
                    skip_client_instructions=arguments.skip_client_instructions,
                    allow_unrelated_local_changes=arguments.allow_unrelated_local_changes,
                ),
                arguments.lock_timeout_seconds,
            )
        else:
            clients = None
            if arguments.clients is not None:
                try:
                    clients = _clients(arguments.clients)
                except argparse.ArgumentTypeError as exc:
                    parser.error(f"argument --clients: {exc}")
            result = validate_setup(
                arguments.repository_path,
                arguments.agents_path,
                arguments.claude_home,
                allow_unrelated_local_changes=arguments.allow_unrelated_local_changes,
                codex_home=arguments.codex_home,
                copilot_home=arguments.copilot_home,
                antigravity_home=arguments.antigravity_home,
                clients=clients,
            )
    except (SetupError, OSError) as exc:
        # A redirected stream uses the locale encoding, which may not hold every path.
        reconfigure = getattr(sys.stderr, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")
        print(f"Agent Context setup failed: {exc}", file=sys.stderr)
        return 1
    # ASCII escapes keep the JSON lossless whatever the output encoding.
    print(json.dumps(result, indent=2))
    return 0 if result.get("status") == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
