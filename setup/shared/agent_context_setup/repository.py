"""Agent Context checkout preparation: clone, identity, clean tree, fetch, fast-forward.

Strict mode stops on every obstacle. Sync mode (`allow_unrelated_local_changes`)
tolerates changes outside the protected installation inputs and turns each
update obstacle into a warning when the checkout is known coherent; an interrupted
mutation with an uncertain result stops installation;
it never resets, stashes, rebases, or rewrites anything. Git always runs without
an interactive prompt.
"""

from __future__ import annotations

import base64
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from .manifest import is_bytecode_cache
from .paths import (
    IS_WINDOWS,
    SetupError,
    assert_not_link,
    find_entry,
    is_link,
    normalize,
    remove_tree,
)


DEFAULT_REPOSITORY_URL = "https://github.com/wbl-org/agent-context.git"
PUSH_GATE_PATH = "setup/git-hooks"
# The key GitHub signs its own commits with, from https://github.com/web-flow.gpg. When GitHub replaces it, its merges
# warn again until this file and the fingerprint (also in AgentContext.Setup.psm1) are updated.
GITHUB_KEY_FILE = Path(__file__).resolve().parents[1] / "github-web-flow.asc"
GITHUB_KEY_FINGERPRINT = "968479A1AFF927E37D1A566BB5690EEEBB952194"
# Git verifies every listed commit, at about 60 ms each, and the session-start hook has a deadline.
PENDING_COMMIT_LIMIT = 100
BASE_PROTECTED_PATHSPECS = (
    ".agents/skills",
    ".agents/manifest.yaml",
    ".agents/routing.json",
    ".agents/permissions.json",
    ".agents/scheduled-tasks",
    "setup/claude-local/agents",
    ":(glob).agents/repository/*/manifest.yaml",
    # Python writes bytecode caches next to a skill script that a test or tool
    # imports; they are regenerated, never skill content, and committed
    # bytecode is rejected by the skills check. The ignored-file guard also
    # exempts generated caches, but refuses other ignored skill content.
    ":(exclude,glob).agents/skills/**/__pycache__/**",
    ":(exclude,glob).agents/skills/**/*.py[co]",
)
INSTRUCTION_FRAGMENTS = {
    "Codex": "setup/codex-local/AGENTS.fragment.md",
    "Claude": "setup/claude-local/CLAUDE.fragment.md",
    "Copilot": "setup/copilot-local/copilot-instructions.md",
    "Antigravity": "setup/antigravity-local/GEMINI.fragment.md",
}
CONFIG_FRAGMENTS = {
    "Codex": ("setup/codex-local/config.fragment.toml", "setup/codex-local/hooks.fragment.json"),
    "Claude": ("setup/claude-local/settings.fragment.json",),
}
_SSH_CONFIGURED: dict[str, bool] = {}


class SetupCommandTimeout(SetupError):
    """A command timed out and its process tree was terminated."""

# Setup can be launched with only setup/shared on sys.path. Load the helper
# from the installer checkout, not the checkout being installed or PATH.
_helper_path = Path(__file__).resolve().parents[3] / "scripts" / "script_helpers.py"
_helper_spec = importlib.util.spec_from_file_location("_setup_script_helpers", _helper_path)
_helpers = importlib.util.module_from_spec(_helper_spec)
_helper_spec.loader.exec_module(_helpers)
run_bounded = _helpers.run_bounded
GIT_TIMEOUT_SECONDS = _helpers.GIT_TIMEOUT_SECONDS
# Before Git 2.47.1, a command that starts the filesystem monitor can wait for it forever (git/git 51907f8fee).
FSMONITOR_GIT = (2, 47, 1)
FSMONITOR_PLATFORM = sys.platform in ("win32", "darwin")
GIT = ("git", "-c", "core.fsmonitor=false")


def require_git() -> None:
    if shutil.which("git") is None:
        raise SetupError("Git is required but was not found in PATH. Install Git, restart the shell, and rerun setup.")


def _ssh_command_configured(repository_path: str | None) -> bool:
    key = repository_path or ""
    if key not in _SSH_CONFIGURED:
        arguments = ["git"]
        if repository_path and os.path.isdir(repository_path):
            arguments += ["-C", repository_path]
        arguments += ["config", "--get", "core.sshCommand"]
        completed = run_bounded(arguments, stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT_SECONDS)
        _SSH_CONFIGURED[key] = completed.returncode == 0
    return _SSH_CONFIGURED[key]


def _git_environment(repository_path: str | None) -> dict[str, str]:
    environment = dict(os.environ)
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment["GCM_INTERACTIVE"] = "never"
    if (
        "GIT_SSH_COMMAND" not in environment
        and "GIT_SSH" not in environment
        and not _ssh_command_configured(repository_path)
    ):
        environment["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
    return environment


def git_result(
    arguments: list[str], repository_path: str | None = None, *, advisory_timeout: bool = False,
    environment: dict[str, str] | None = None,
) -> tuple[int, list[str]]:
    """Run Git with merged output; only explicitly advisory updates may time out without raising."""
    try:
        completed = run_bounded(
            [*GIT, *arguments],
            stdin=subprocess.DEVNULL,
            env={**_git_environment(repository_path), **(environment or {})},
            merge_output=True,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except FileNotFoundError:
        raise SetupError("Git is required but was not found in PATH. Install Git, restart the shell, and rerun setup.") from None
    except subprocess.TimeoutExpired as exc:
        detail = f"Git command timed out after {exc.timeout} seconds."
        if advisory_timeout:
            return 124, [detail]
        # In particular a timed-out configuration/signature probe must not be
        # interpreted as an absent setting or allow an unverified fast-forward.
        raise SetupCommandTimeout(detail) from exc
    except OSError as exc:
        raise SetupError(f"Git command failed: {exc}") from exc
    return completed.returncode, completed.stdout.splitlines()


def git(arguments: list[str], repository_path: str | None = None) -> list[str]:
    """Run Git and return its output lines; raise on a non-zero exit."""
    code, output = git_result(arguments, repository_path)
    if code != 0:
        details = "\n".join(output) if output else f"git exited with code {code}."
        raise SetupError(without_url_user_info(f"Git command failed: git {' '.join(arguments)}\n{details}"))
    return output


def _first(lines: list[str]) -> str:
    return lines[0].strip() if lines else ""


def _msys_path(path: str) -> str | None:
    """`path` in the `/c/...` form of Git for Windows' MSYS programs, None when it has no drive letter."""
    match = re.match(r"([A-Za-z]):[\\/]", path)
    return f"/{match[1].lower()}/" + path[3:].replace("\\", "/") if match else None


def _unverified_pending_commit(path: str, commit: str, signers: str) -> str | None:
    """The newest commit to fast-forward to that neither an allowed signer nor a GitHub merge accounts for.

    An allowed signature covers the history under it. A merge that GitHub signed covers only itself and what it
    merges, so the walk goes on to its first parent, down to the local HEAD: a direct push hidden under a later
    merge is still found. The signature is verified in a temporary keyring that holds only GitHub's key, since the
    key ID in an unverified signature can be forged. Any failure of the check, a gap in the listed commits, or
    more than PENDING_COMMIT_LIMIT of them without an allowed signature returns `commit`.
    """
    try:
        armored = GITHUB_KEY_FILE.read_text(encoding="ascii").split("\n\n", 1)[1]
        key = base64.b64decode(armored.split("\n=", 1)[0])
        with tempfile.TemporaryDirectory(prefix="agent-context-keyring-", ignore_cleanup_errors=True) as home:
            # gpg reads this legacy keyring file directly, so no import has to start a GnuPG daemon.
            (Path(home) / "pubring.gpg").write_bytes(key)

            def signatures(gnupg_home: str) -> tuple[int, list[list[str]]]:
                code, output = git_result(
                    ["-C", path, "-c", f"gpg.ssh.allowedSignersFile={signers}", "log", "--first-parent",
                     f"--max-count={PENDING_COMMIT_LIMIT}", "--no-show-signature", "--no-color", "--format=%H|%G?|%GP|%GF|%P", f"HEAD..{commit}"],
                    path, advisory_timeout=True, environment={"GNUPGHOME": gnupg_home},
                )
                return code, [line.split("|") for line in output if re.fullmatch(r"[0-9a-f]{40,64}\|\w\|[^|]*\|[^|]*\|[0-9a-f ]*", line)]

            def unchecked(listed: list[list[str]]) -> int:
                return sum(line[1] == "E" for line in listed)

            code, pending = signatures(home)
            # Git for Windows' own gpg takes a drive letter for a relative path and finds no key there, while a native
            # Gpg4win needs that form: try the other one only when a signature could not be checked, and keep it only
            # when it checks more of them.
            msys_home = _msys_path(home)
            if msys_home and unchecked(pending):
                retry_code, retried = signatures(msys_home)
                if retry_code == 0 and unchecked(retried) < unchecked(pending):
                    code, pending = retry_code, retried
    except (OSError, ValueError, IndexError):
        return commit
    if code != 0 or not pending:
        return commit
    expected = commit
    for pending_commit, status, primary_fingerprint, fingerprint, parents in pending:
        if pending_commit != expected:
            return commit
        if status == "G" and fingerprint.startswith("SHA256:"):
            return None
        if status not in ("G", "U") or primary_fingerprint != GITHUB_KEY_FINGERPRINT or len(parents.split()) < 2:
            return pending_commit
        expected = parents.split()[0]
    code, _ = git_result(["-C", path, "merge-base", "--is-ancestor", expected, "HEAD"], path, advisory_timeout=True)
    return None if code == 0 else commit


def fetched_head_signed(path: str, commit: str, sync_mode: bool = False) -> tuple[bool, str, bool] | None:
    """Optional trust anchor of the fast-forward; same rule as Test-FetchedHeadSigned in AgentContext.Setup.psm1.

    The git setting agentcontext.allowedSignersFile of the checkout names an SSH allowed-signers file kept
    outside the checkout. Once it is set, the fetched head must carry a valid signature of one of those keys
    (the signature covers the whole history under it; an OpenPGP or X.509 signature never counts), unless sync mode explicitly opts into advisory
    verification through the checkout's local config; advisory verification also accepts the merges that GitHub
    signed itself. Returns None when no signers file is configured,
    else (verified, detail, advisory). A missing signers file is never advisory.
    """
    code, output = git_result(["-C", path, "config", "--get", "agentcontext.allowedSignersFile"], path)
    file = next((line.strip() for line in output if line.strip()), "") if code == 0 else ""
    if not file:
        return None
    if not os.path.isfile(file):
        return False, f"the allowed signers file '{file}' does not exist", False
    ssh_trust = ["-C", path, "-c", "gpg.format=ssh", "-c", f"gpg.ssh.allowedSignersFile={file}"]
    code, _ = git_result([*ssh_trust, "verify-commit", commit], path)
    signature = []
    if code == 0:
        # Git picks the verifier from the signature itself, so verify-commit also accepts any key of the user's
        # GnuPG keyring; only an SSH signature has a SHA256: fingerprint.
        _, signature = git_result([*ssh_trust, "log", "-1", "--no-show-signature", "--no-color", "--format=%G?|%GF", commit], path)
    if not any(line.startswith("G|SHA256:") for line in signature):
        advisory = False
        if sync_mode:
            policy_code, policy = git_result(
                ["-C", path, "config", "--local", "--get-all", "agentcontext.syncSignaturePolicy"], path
            )
            advisory = policy_code == 0 and policy == ["warn"]
        if advisory:
            unverified = _unverified_pending_commit(path, commit, file)
            if unverified is None:
                return True, "", False
            commit = unverified
        return False, f"commit {commit[:12]} has no valid signature of an allowed signer", advisory
    return True, "", False


def _is_rooted(value: str) -> bool:
    if value.startswith("/"):
        return True
    if IS_WINDOWS:
        return value.startswith("\\") or bool(re.match(r"^[A-Za-z]:", value))
    return False


# GitHub transferred WBLD4A/agent-context to wbl-org/agent-context on 2026-11-03.
# Setup state and installed-skill markers keep the identity they recorded, so the
# new location resolves to it.
REPOSITORY_IDENTITY_ALIASES = {"github.com/wbl-org/agent-context": "github.com/wbld4a/agent-context"}


def without_url_user_info(text: str) -> str:
    """Return `text` without the user name or token of any URL in it, such as a clone URL or Git's echo of it.

    The user information runs to the last `@` before the next `/` on its line, quotes and
    spaces included; a password must percent-encode a `/`, as Git rejects a URL whose user
    information holds one.
    """
    return re.sub(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/\r\n]*@", r"\1", text)


def remote_identity(remote_url: str) -> str:
    """Return the lowercase `host/owner/repository` or local-path identity of a remote."""
    trimmed = remote_url.strip().rstrip("/")
    if trimmed.lower().startswith("file://"):
        try:
            parsed = urllib.parse.urlparse(trimmed)
            local = urllib.request.url2pathname(parsed.path)
            if parsed.netloc and parsed.netloc.lower() != "localhost":
                local = "//" + parsed.netloc + parsed.path
            return normalize(local).lower()
        except (ValueError, OSError):
            return trimmed.lower()
    if _is_rooted(trimmed):
        return normalize(trimmed).lower()
    match = re.match(r"^(?:https?|ssh)://(?:[^@/]+@)?(?P<host>[^/:]+)(?::\d+)?/(?P<path>.+)$", trimmed)
    if not match:
        match = re.match(r"^(?:[^@/:]+@)?(?P<host>[^:]+):(?P<path>.+)$", trimmed)
    if match:
        host = match.group("host").lower()
        path = match.group("path").strip("/").replace("\\", "/")
        if path.lower().endswith(".git"):
            path = path[:-4]
        identity = f"{host}/{path.lower()}"
        return REPOSITORY_IDENTITY_ALIASES.get(identity, identity)
    return trimmed.lower()


def repository_head(repository_path: str) -> str:
    head = _first(git(["-C", repository_path, "rev-parse", "HEAD"], repository_path)).lower()
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise SetupError(f"Git did not return a full 40-character commit SHA for '{repository_path}'. Received: {head}")
    return head


def repository_changes(repository_path: str, pathspecs: list[str] | tuple[str, ...] = ()) -> list[str]:
    arguments = ["-C", repository_path, "status", "--porcelain=v1", "--untracked-files=all"]
    if pathspecs:
        arguments += ["--", *pathspecs]
    return [line for line in git(arguments, repository_path) if line.strip()]


def repository_clean(repository_path: str, pathspecs: list[str] | tuple[str, ...] = ()) -> bool:
    return not repository_changes(repository_path, pathspecs)


def protected_pathspecs(fragment_clients: list[str] = (), config_clients: list[str] = ()) -> list[str]:
    """Return the installation inputs that must stay commit-identified in sync mode."""
    pathspecs = list(BASE_PROTECTED_PATHSPECS)
    for client in sorted(set(fragment_clients)):
        if client in INSTRUCTION_FRAGMENTS:
            pathspecs.append(INSTRUCTION_FRAGMENTS[client])
    for client in sorted(set(config_clients)):
        if client in CONFIG_FRAGMENTS:
            pathspecs.extend(CONFIG_FRAGMENTS[client])
    return pathspecs


def protected_inputs_unchanged(repository_path: str, from_commit: str, to_commit: str, pathspecs: list[str]) -> bool:
    code, _ = git_result(["-C", repository_path, "diff", "--quiet", from_commit, to_commit, "--", *pathspecs], repository_path)
    return code == 0


def assert_protected_sources_clean(repository_path: str, pathspecs: list[str], context: str) -> None:
    changes = repository_changes(repository_path, pathspecs)
    if changes:
        sample = "; ".join(change.strip() for change in changes[:5])
        raise SetupError(
            f"Protected Agent Context installation inputs have local changes ({len(changes)}); {context} "
            f"Commit or otherwise resolve them without reset, stash, or discard: {sample}"
        )


def push_gate_state(repository_path: str) -> dict[str, str]:
    """Return the pre-push approval gate status: unavailable, unset, active, or overridden.

    A hooks path other than ``setup/git-hooks``, such as its absolute form, is
    active when its ``pre-push`` is byte-identical to the versioned one, as in
    ``scripts/git_state.py``.
    """
    versioned = os.path.join(repository_path, "setup", "git-hooks", "pre-push")
    if not os.path.isfile(versioned):
        return {"status": "unavailable", "managed": PUSH_GATE_PATH, "current": ""}
    code, output = git_result(["-C", repository_path, "config", "--get", "core.hooksPath"], repository_path)
    value = _first(output) if code == 0 else ""
    if not value:
        status = "unset"
    elif value == PUSH_GATE_PATH or _same_file_bytes(os.path.join(repository_path, value, "pre-push"), versioned):
        status = "active"
    else:
        status = "overridden"
    return {"status": status, "managed": PUSH_GATE_PATH, "current": value}


def _same_file_bytes(candidate: str, reference: str) -> bool:
    if not os.path.isfile(candidate):
        return False
    with open(candidate, "rb") as left, open(reference, "rb") as right:
        return left.read() == right.read()


def enable_push_gate(repository_path: str) -> str | None:
    """Set core.hooksPath when unset; report, never overwrite, a hooks path the user chose."""
    gate = push_gate_state(repository_path)
    if gate["status"] == "unset":
        git(["-C", repository_path, "config", "core.hooksPath", gate["managed"]], repository_path)
        return None
    if gate["status"] == "overridden":
        return (
            f"core.hooksPath is '{gate['current']}', so the Agent Context pre-push approval gate "
            f"in {gate['managed']} is not active."
        )
    return None


def set_git_config(repository_path: str, name: str, value: str) -> None:
    code, output = git_result(["-C", repository_path, "config", "--local", "--get", name], repository_path)
    if code == 0 and output and output[0] == value:
        return
    git(["-C", repository_path, "config", name, value], repository_path)


def git_version() -> tuple[int, int, int] | None:
    """The installed Git version, or None when Git does not print a readable one."""
    code, output = git_result(["version"])
    match = re.match(r"git version (\d+)\.(\d+)(?:\.(\d+))?", _first(output)) if code == 0 else None
    return (int(match[1]), int(match[2]), int(match[3] or 0)) if match else None


def fsmonitor_is_safe(version: tuple[int, int, int] | None) -> bool:
    return version is not None and version >= FSMONITOR_GIT


def fsmonitor_warning() -> str | None:
    """Say that Git is too old for the filesystem monitor, where Git has a built-in one."""
    if not FSMONITOR_PLATFORM:
        return None
    version = git_version()
    if fsmonitor_is_safe(version):
        return None
    found = "The Git version could not be read" if version is None else f"Git {'.'.join(map(str, version))} is too old"
    return (
        f"{found}: before Git {'.'.join(map(str, FSMONITOR_GIT))}, its filesystem monitor can hang Git commands forever, so setup turns "
        "core.fsmonitor off in the checkout. Update Git (Windows: winget upgrade Git.Git), then rerun setup."
    )


def assert_no_ignored_skill_files(repository_path: str) -> None:
    # Read literal pathnames, not Git's quoted display form or normalized lines.
    # Keep stderr separate: it is diagnostic text, never a pathname.
    arguments = [*GIT, "-C", repository_path, "ls-files", "-z", "--others",
                 "--ignored", "--exclude-standard", "--", ".agents/skills"]
    try:
        completed = run_bounded(
            arguments, stdin=subprocess.DEVNULL, env=_git_environment(repository_path),
            timeout=GIT_TIMEOUT_SECONDS, binary=True,
        )
    except FileNotFoundError:
        raise SetupError("Git is required but was not found in PATH. Install Git, restart the shell, and rerun setup.") from None
    except subprocess.TimeoutExpired as exc:
        raise SetupCommandTimeout(f"Git command timed out after {exc.timeout} seconds.") from exc
    except OSError as exc:
        raise SetupError(f"Git command failed: {exc}") from exc
    if completed.returncode != 0:
        raise SetupError(f"Git command failed: git ls-files\n{os.fsdecode(completed.stderr)}")
    ignored = []
    for raw in completed.stdout.split(b"\0"):
        if raw:
            path = os.fsdecode(raw)
            if not is_bytecode_cache(path):
                ignored.append(repr(path))
    if ignored:
        raise SetupError(
            "Ignored files exist under the managed skill source and cannot be installed as "
            f"commit-identified content: {', '.join(ignored)}"
        )


def merge_checkout_changes(path: str) -> list[str]:
    """Inspect all checkout changes, not only protected installation inputs."""
    return git(["--no-optional-locks", "-C", path, "-c", "core.untrackedCache=false",
                "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"], path)


def reconcile_merge_timeout(path: str, branch: str, before: str, target: str,
                            before_changes: list[str]) -> str:
    """Only resume from a verified clean old or new checkout; never repair it implicitly."""
    message = "Fast-forward timed out; checkout state cannot be verified; installation was stopped."
    try:
        actual = repository_head(path)
        actual_branch = _first(git(["-C", path, "branch", "--show-current"], path))
        changes = merge_checkout_changes(path)
        # An interrupted write can leave a lock or operation marker even when status is clean.
        markers = ("index.lock", "HEAD.lock", f"refs/heads/{branch}.lock", "MERGE_HEAD",
                   "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")
        pending = False
        for marker in markers:
            marker_path = _first(git(["-C", path, "rev-parse", "--path-format=absolute", "--git-path", marker], path))
            if not marker_path or not os.path.isabs(marker_path) or os.path.lexists(marker_path):
                pending = True
                break
    except SetupError as error:
        # Do not let the outer advisory verification-timeout handler swallow this.
        raise SetupError(message) from error
    if before_changes or changes or pending or actual_branch != branch or actual not in (before, target):
        raise SetupError(message + " Preserve local changes and inspect the checkout before retrying.")
    if actual == target:
        return "Fast-forward timed out, but the target commit and clean checkout were verified; installed skills follow the updated commit."
    return "Fast-forward timed out before advancing HEAD; the original clean checkout was verified; installed skills follow the local commit."


def prepare_repository(
    path: str,
    url: str,
    branch: str,
    git_user_name: str,
    skip_update: bool = False,
    allow_unrelated_local_changes: bool = False,
    protected: list[str] | None = None,
    no_clone: bool = False,
) -> dict[str, object]:
    """Clone or verify the checkout, then fetch and fast-forward it when safe."""
    protected = list(protected or [])
    if allow_unrelated_local_changes and not protected:
        raise SetupError("-AllowUnrelatedLocalChanges requires the protected installation pathspecs.")
    assert_not_link(path, "Repository path")
    existing = find_entry(path)
    if existing is None and no_clone:
        raise SetupError(f"The Agent Context checkout is missing: {path}. Run the local-agent setup to clone it.")
    if existing is None:
        if branch.startswith("-"):
            raise SetupError(f"The branch name must not start with '-': {branch}")
        parent = os.path.dirname(path)
        os.makedirs(parent, exist_ok=True)
        staging = os.path.join(parent, f".agent-context-clone-{uuid.uuid4().hex}")
        try:
            git(["clone", "--branch", branch, "--single-branch", "--", url, staging])
            if find_entry(path) is not None:
                raise SetupError(f"Repository destination appeared during clone: {path}")
            os.rename(staging, path)
        finally:
            if os.path.isdir(staging) and not is_link(staging):
                remove_tree(staging)
    elif not os.path.isdir(existing):
        raise SetupError(f"RepositoryPath exists but is not a directory: {path}")
    assert_not_link(path, "Repository path")

    inside = _first(git(["-C", path, "rev-parse", "--is-inside-work-tree"], path))
    if inside != "true":
        raise SetupError(f"RepositoryPath is not a Git working tree: {path}")
    origin = _first(git(["-C", path, "remote", "get-url", "origin"], path))
    if not origin:
        raise SetupError(f"The checkout has no origin remote: {path}")
    actual_identity = remote_identity(origin)
    if actual_identity.lower() != remote_identity(url).lower():
        raise SetupError(
            "The checkout origin does not match the expected repository. "
            f"Expected: {without_url_user_info(url)}. Current origin: {without_url_user_info(origin)}"
        )

    set_git_config(path, "core.longpaths", "true")
    set_git_config(path, "core.fsmonitor", "true" if fsmonitor_is_safe(git_version()) else "false")
    set_git_config(path, "core.untrackedCache", "true")
    if git_user_name.strip():
        set_git_config(path, "user.name", git_user_name)

    if allow_unrelated_local_changes:
        assert_protected_sources_clean(path, protected, "setup will not fetch, update, or install from them.")
    elif not repository_clean(path):
        raise SetupError(
            "The repository has local changes. Setup will not fetch, update, or install from a dirty checkout. "
            "Commit or otherwise resolve the local changes without reset, stash, or discard, then rerun."
        )

    current_branch = _first(git(["-C", path, "branch", "--show-current"], path))
    if not current_branch:
        raise SetupError(f"The repository is in detached HEAD state. Check out '{branch}' explicitly, then rerun.")
    if current_branch != branch:
        raise SetupError(f"The repository is on branch '{current_branch}', not '{branch}'. Switch branches explicitly, then rerun.")

    warnings: list[str] = []
    previous_head = repository_head(path)
    fetched = False
    # FETCH_HEAD is shared by every fetch of the checkout, so a concurrent one
    # can empty it before it is read; the explicit tracking ref is updated
    # atomically, whatever remote.origin.fetch maps.
    tracking_ref = f"refs/remotes/origin/{branch}"
    if not skip_update:
        fetch_arguments = ["-C", path, "fetch", "--prune", "origin", f"+refs/heads/{branch}:{tracking_ref}"]
        if allow_unrelated_local_changes:
            # Sync mode runs at session start: abort a stalled HTTP transfer
            # instead of holding the session until the hook timeout.
            code, _ = git_result(["-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=10", *fetch_arguments], path, advisory_timeout=True)
            fetched = code == 0
            if not fetched:
                warnings.append(f"Fetching origin/{branch} failed; installed skills follow the local commit.")
        else:
            git(fetch_arguments, path)
            fetched = True
    try:
        if fetched:
            head = repository_head(path)
            remote_head = _first(git(["-C", path, "rev-parse", "--verify", f"{tracking_ref}^{{commit}}"], path)).lower()
            if not re.fullmatch(r"[0-9a-f]{40}", remote_head):
                raise SetupError(f"Unable to resolve the fetched origin/{branch} commit to a full SHA.")
            if head != remote_head:
                forward, _ = git_result(["-C", path, "merge-base", "--is-ancestor", head, remote_head], path)
                if forward not in (0, 1):
                    raise SetupError(f"Unable to verify ancestry of origin/{branch}.")
                signed = fetched_head_signed(path, remote_head, allow_unrelated_local_changes) if forward == 0 else None
                if signed is not None and not signed[0] and not signed[2]:
                    if not allow_unrelated_local_changes:
                        raise SetupError(f"Setup will not fast-forward '{branch}' to an unverified origin/{branch}: {signed[1]}.")
                    warnings.append(
                        f"Fast-forwarding '{branch}' to origin/{branch} was refused: {signed[1]}; "
                        "installed skills follow the local commit."
                    )
                elif forward == 0:
                    if signed is not None and signed[2]:
                        warnings.append(
                            f"Signature verification of origin/{branch} failed: {signed[1]}; "
                            "continuing the fast-forward attempt under agentcontext.syncSignaturePolicy=warn."
                        )
                    if allow_unrelated_local_changes:
                        before_changes = merge_checkout_changes(path)
                        try:
                            code, output = git_result(["-C", path, "merge", "--ff-only", remote_head], path)
                        except SetupCommandTimeout:
                            warnings.append(reconcile_merge_timeout(path, branch, head, remote_head, before_changes))
                        else:
                            if code != 0:
                                detail = " ".join([line for line in output if line.strip()][:2]).strip()
                                warnings.append(
                                    f"Fast-forwarding '{branch}' to origin/{branch} was refused by Git ({detail}); "
                                    "installed skills follow the local commit."
                                )
                    else:
                        git(["-C", path, "merge", "--ff-only", remote_head], path)
                else:
                    ahead, _ = git_result(["-C", path, "merge-base", "--is-ancestor", remote_head, head], path)
                    if ahead not in (0, 1):
                        raise SetupError(f"Unable to verify ancestry of the local '{branch}' branch.")
                    if ahead == 0:
                        if not allow_unrelated_local_changes:
                            raise SetupError(
                                f"The local '{branch}' branch is ahead of origin/{branch}. Setup will not publish, reset, or rewrite it."
                            )
                        warnings.append(f"The local '{branch}' branch is ahead of origin/{branch}; installed skills follow the local commit.")
                    elif not allow_unrelated_local_changes:
                        raise SetupError(
                            f"The local '{branch}' branch has diverged from origin/{branch}. "
                            "Setup will not merge, reset, rebase, or rewrite history."
                        )
                    else:
                        warnings.append(f"The local '{branch}' branch has diverged from origin/{branch}; installed skills follow the local commit.")
    except SetupCommandTimeout as error:
        if not allow_unrelated_local_changes:
            raise
        warnings.append(
            f"Verification of origin/{branch} timed out; fast-forward refused ({error}); "
            "installed skills follow the local commit."
        )

    if allow_unrelated_local_changes:
        assert_protected_sources_clean(path, protected, "they changed during preparation, so installation was stopped.")
    elif not repository_clean(path):
        raise SetupError("The repository became dirty during preparation; installation was stopped.")
    # Everything recorded so far comes from the fetch/fast-forward step; callers
    # that throttle fetches carry these forward instead of dropping them.
    fetch_warnings = list(warnings)
    gate_warning = enable_push_gate(path)
    if gate_warning is not None:
        warnings.append(gate_warning)
    return {
        "identity": actual_identity,
        "head": repository_head(path),
        "previousHead": previous_head,
        "fetched": fetched,
        "fetchAttempted": not skip_update,
        "fetchWarnings": fetch_warnings,
        "warnings": warnings,
    }
