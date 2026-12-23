#!/usr/bin/env python3
"""Read a pull request, GitHub issue or Jira URL once and print the owner skills its state calls for.

The state is read in one GitHub GraphQL call (conflicts, check runs of the head,
review threads, the verdict label or review decision) plus, when JIRA_BASE_URL,
JIRA_EMAIL and JIRA_API_TOKEN are set, the Jira issue and its comments (status,
latest test-evidence comment and the commits it names); a pull request of Agent
Context itself reads no Jira issue. The ordered steps come
from route ids of `.agents/routing.json`: conflicts, failing checks, review
follow-up, a fresh review, test evidence, the ready transition, then the
closing maintainer handoff and cleanup. `task-delivery-controller` is the entry
skill that runs them from this state.

`--prompt-hook` reads a Claude `UserPromptSubmit` hook input on stdin and does
nothing unless the prompt is exactly one such URL. The `target-router` mod of
`claude-mods/` runs it only for such a prompt, so any other prompt starts no
process; Codex and Copilot run the plain form from `task-delivery-controller`.
For a bare pull-request URL it checks the session leases of
`docs/runtime-profiles/local-agent-leases.md`:
when another live session holds the pull request or its branch, it blocks the
prompt and names the holder; otherwise it takes the pull request's lease for
this session and adds the state to the prompt's context. A target that a delegated delivery reserves (`delegation_guard.py`) or whose
reservation cannot be read is refused first, before any lease is checked or taken.

Usage:
  python scripts/route_target.py <url> [--json] [--session <id>] [--take-lease]
  python scripts/route_target.py --prompt-hook   (hook input JSON on stdin)

Exit status: 0 routed, 1 refused (another live session holds the target),
2 invalid URL or a failed read. The hook mode always exits 0.
"""

from __future__ import annotations

import json
import re
import sys

URL_PATTERNS = (
    ("pr", re.compile(r"^https?://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)(?:[/?#][^\s]*)?$", re.I)),
    ("issue", re.compile(r"^https?://github\.com/([\w.-]+)/([\w.-]+)/issues/(\d+)(?:[/?#][^\s]*)?$", re.I)),
    ("jira", re.compile(r"^https?://[\w.-]+(?:/jira)?/browse/([A-Z][A-Z0-9_]*-\d+)(?:[/?#][^\s]*)?$")),
    ("jira", re.compile(r"^https?://[\w.-]+/[^\s]*[?&]selectedIssue=([A-Z][A-Z0-9_]*-\d+)(?:[&#][^\s]*)?$")),
)
JIRA_KEY = re.compile(r"\b([A-Z][A-Z0-9_]*-\d+)\b")
EVIDENCE_HEADING = "h3. Playwright end-to-end results"
EVIDENCE_COMMIT = re.compile(r"@ \{\{([0-9a-f]{7,40})\}\}")
PASSING_CONCLUSIONS = {"SUCCESS", "NEUTRAL", "SKIPPED"}
ROLLUP_FAILING_STATES = {"FAILURE", "ERROR"}
ROLLUP_PENDING_STATES = {"PENDING", "EXPECTED"}
PENDING_STATES = {"PENDING", "EXPECTED", "QUEUED", "IN_PROGRESS", "WAITING", "REQUESTED"}
DEFAULT_BRANCHES = {"main", "master", "develop"}
HOOK_LEASE_TTL_SECONDS = 1800
CLOSING_SKILLS = (("agent-context-maintenance", None), (None, "cleanup"))
EXIT_OK, EXIT_REFUSED, EXIT_ERROR = 0, 1, 2

PULL_REQUEST_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      number title url state isDraft mergeable mergeStateStatus reviewDecision
      headRefName headRefOid baseRefName isCrossRepository
      labels(first: 50) { nodes { name } }
      reviewThreads(first: 100) { totalCount nodes { isResolved isOutdated } }
      commits(last: 1) { nodes { commit { oid statusCheckRollup { state contexts(first: 100) { nodes {
        __typename
        ... on CheckRun { name status conclusion }
        ... on StatusContext { context state }
      } } } } } }
    }
  }
}
"""

ISSUE_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      number title url state
      closedByPullRequestsReferences(first: 5, includeClosedPrs: false) { nodes { number url state } }
    }
  }
}
"""


class RouteError(Exception):
    """An invalid URL or a failed read; exit status 2."""


def parse_target(text: str) -> dict | None:
    """The target a prompt names when it is exactly one supported URL, else None."""
    url = (text or "").strip()
    if url.startswith("<") and url.endswith(">"):
        url = url[1:-1].strip()
    if not url or any(character.isspace() for character in url):
        return None
    for kind, pattern in URL_PATTERNS:
        match = pattern.match(url)
        if not match:
            continue
        if kind == "jira":
            return {"kind": "jira", "key": match.group(1), "url": url}
        return {"kind": kind, "owner": match.group(1), "repo": match.group(2), "number": int(match.group(3)), "url": url}
    return None


def repository_root():
    from pathlib import Path

    return Path(__file__).resolve().parents[1]


def load_routes(root=None) -> dict[str, str]:
    """Route id to owner skill, from `.agents/routing.json`."""
    path = (root or repository_root()) / ".agents" / "routing.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RouteError(f"cannot read {path}: {error}") from error
    return {route["id"]: route["ownerSkill"] for route in data.get("routes", []) if "id" in route and "ownerSkill" in route}


def run_gh(arguments: list[str]) -> tuple[int, str, str]:
    import subprocess

    from github_api import ApiError, gh_process

    try:
        completed = gh_process(arguments, text=True, timeout=30)
    except ApiError:
        return 127, "", "gh is not installed"
    except subprocess.TimeoutExpired:
        return 124, "", "gh timed out after 30 s"
    return completed.returncode, completed.stdout, completed.stderr


def graphql(query: str, target: dict, runner=run_gh) -> dict:
    code, stdout, stderr = runner([
        "api", "graphql", "-f", f"query={query}", "-f", f"owner={target['owner']}",
        "-f", f"name={target['repo']}", "-F", f"number={target['number']}",
    ])
    if code != 0:
        raise RouteError(f"gh api graphql failed ({code}): {(stderr or stdout).strip()[:300]}")
    try:
        data = json.loads(stdout)
    except ValueError as error:
        raise RouteError(f"gh api graphql returned no JSON: {error}") from error
    if data.get("errors"):
        raise RouteError(f"gh api graphql: {data['errors'][0].get('message', data['errors'][0])}")
    repository = (data.get("data") or {}).get("repository")
    if not repository:
        raise RouteError(f"repository {target['owner']}/{target['repo']} not found")
    return repository


def pull_request_state(node: dict) -> dict:
    """The routing facts of a GraphQL pull-request node."""
    labels = {item["name"].lower() for item in (node.get("labels") or {}).get("nodes") or [] if item}
    thread_data = node.get("reviewThreads") or {}
    threads = [thread for thread in thread_data.get("nodes") or [] if thread and not thread.get("isResolved")]
    unresolved = sum(1 for thread in threads if not thread.get("isOutdated"))
    outdated = len(threads) - unresolved
    unread = max(0, (thread_data.get("totalCount") or 0) - len(thread_data.get("nodes") or []))
    commits = (node.get("commits") or {}).get("nodes") or []
    rollup = ((commits[0] or {}).get("commit") or {}).get("statusCheckRollup") if commits else None
    failing, pending = [], []
    for context in ((rollup or {}).get("contexts") or {}).get("nodes") or []:
        if not context:
            continue
        if context.get("__typename") == "CheckRun":
            name, status, conclusion = context.get("name"), (context.get("status") or "").upper(), (context.get("conclusion") or "").upper()
            if status != "COMPLETED" or not conclusion:
                pending.append(name)
            elif conclusion not in PASSING_CONCLUSIONS:
                failing.append(name)
        else:
            name, state = context.get("context"), (context.get("state") or "").upper()
            if state in PENDING_STATES:
                pending.append(name)
            elif state not in PASSING_CONCLUSIONS:
                failing.append(name)
    rollup_state = ((rollup or {}).get("state") or "").upper()
    if rollup_state in ROLLUP_FAILING_STATES and not failing:
        failing.append(f"status check rollup {rollup_state} (failing check not among the first 100 contexts)")
    elif rollup_state in ROLLUP_PENDING_STATES and not pending and not failing:
        pending.append(f"status check rollup {rollup_state} (pending check not among the first 100 contexts)")
    decision = (node.get("reviewDecision") or "").upper()
    if "request-changes" in labels or decision == "CHANGES_REQUESTED":
        verdict = "request-changes"
    elif "approved" in labels or decision == "APPROVED":
        verdict = "approved"
    else:
        verdict = "none"
    title, branch = node.get("title") or "", node.get("headRefName") or ""
    keys = JIRA_KEY.findall(f"{title} {branch}")
    return {
        "number": node.get("number"),
        "title": title,
        "url": node.get("url"),
        "state": (node.get("state") or "").upper(),
        "draft": bool(node.get("isDraft")),
        "mergeable": (node.get("mergeable") or "UNKNOWN").upper(),
        "mergeStateStatus": (node.get("mergeStateStatus") or "").upper(),
        "conflicts": (node.get("mergeable") or "").upper() == "CONFLICTING",
        "head": node.get("headRefOid"),
        "headBranch": branch,
        "baseBranch": node.get("baseRefName"),
        "failingChecks": sorted(filter(None, failing)),
        "pendingChecks": sorted(filter(None, pending)),
        "crossRepository": bool(node.get("isCrossRepository")),
        "unresolvedThreads": unresolved,
        "outdatedUnresolvedThreads": outdated,
        "unreadThreads": unread,
        "verdict": verdict,
        "jiraKeys": list(dict.fromkeys(keys)),
        "jiraKey": keys[0] if keys else None,
    }


JIRA_TOKEN_CREDENTIAL = "agent-context/JIRA_API_TOKEN"


def stored_secret(target: str) -> str:
    """The secret of a generic Windows Credential Manager entry, or an empty string; never raises, empty elsewhere."""
    import sys

    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        class Credential(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
            ]

        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(Credential))]
        advapi32.CredReadW.restype = wintypes.BOOL
        advapi32.CredFree.argtypes = [ctypes.c_void_p]
        pointer = ctypes.POINTER(Credential)()
        if not advapi32.CredReadW(target, 1, 0, ctypes.byref(pointer)):
            return ""
        try:
            size = pointer.contents.CredentialBlobSize
            return bytes(pointer.contents.CredentialBlob[:size]).decode("utf-16-le").strip()
        finally:
            advapi32.CredFree(pointer)
    except (OSError, ValueError, AttributeError):
        return ""


def default_environ():
    """The process environment; a token that setup keeps in the Credential Manager is read on demand, never exported."""
    import os

    environ = dict(os.environ)
    if not environ.get("JIRA_API_TOKEN"):
        secret = stored_secret(JIRA_TOKEN_CREDENTIAL)
        if secret:
            environ["JIRA_API_TOKEN"] = secret
    return environ


def jira_request(path: str, environ=None):
    import base64
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        """A redirect would resend the credential to another host: fail with the 3xx instead."""

        def redirect_request(self, *_arguments):
            return None

    environ = default_environ() if environ is None else environ
    base = (environ.get("JIRA_BASE_URL") or "").rstrip("/")
    if not base.lower().startswith("https://"):
        raise ValueError("JIRA_BASE_URL must start with https://")
    email, secret = environ.get("JIRA_EMAIL") or "", environ.get("JIRA_API_TOKEN") or ""
    credential = base64.b64encode(f"{email}:{secret}".encode()).decode()
    request = urllib.request.Request(f"{base}{path}", headers={"Authorization": f"Basic {credential}", "Accept": "application/json"})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def read_jira(key: str | None, environ=None, fetch=jira_request) -> dict:
    """Status and latest test-evidence commits of the issue, or `unavailable` with the reason."""
    import urllib.parse

    environ = default_environ() if environ is None else environ
    if not key:
        return {"status": "none"}
    missing = [name for name in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN") if not environ.get(name)]
    if missing:
        return {"status": "unavailable", "key": key, "reason": f"{', '.join(missing)} not set"}
    quoted = urllib.parse.quote(key)
    try:
        issue = fetch(f"/rest/api/2/issue/{quoted}?fields=status,summary", environ)
        comments = fetch(f"/rest/api/2/issue/{quoted}/comment?orderBy=-created&maxResults=100", environ)
        candidates = [
            comment for comment in (comments or {}).get("comments") or []
            if isinstance(comment, dict) and isinstance(comment.get("body"), str)
            and comment["body"].lstrip().startswith(EVIDENCE_HEADING)
        ]
        # Only the evidence the configured account published counts: anyone can paste the heading.
        own_account = (fetch("/rest/api/2/myself", environ) or {}).get("accountId") if candidates else None
    except Exception as error:  # noqa: BLE001 - any transport or HTTP failure is reported, never raised
        failure = {"status": "unavailable", "key": key, "reason": f"Jira read failed: {error}"[:300]}
        if isinstance(getattr(error, "code", None), int):
            failure["httpStatus"] = error.code
        return failure
    status = ((issue.get("fields") or {}).get("status") or {})
    evidence = None
    for comment in candidates:
        if own_account and (comment.get("author") or {}).get("accountId") == own_account:
            body = comment["body"]
            evidence = {"id": str(comment.get("id")), "created": comment.get("created"), "commits": EVIDENCE_COMMIT.findall(body)}
            break
    return {
        "status": "read",
        "key": key,
        "issueStatus": status.get("name"),
        "statusCategory": ((status.get("statusCategory") or {}).get("key") or "").lower(),
        "evidence": evidence,
    }


def read_first_jira(keys: list[str], environ=None, fetch=jira_request) -> dict:
    """The first candidate key that reads as a Jira issue; a title can hold look-alikes such as `UTF-8`.

    Only a 404 moves on to the next key. Any other failure (missing variables,
    another HTTP status, a timeout or connection error) would fail for every
    key, so it is returned at once; after only 404s, the first one is returned.
    """
    first = read_jira(None, environ, fetch)
    for key in keys:
        jira = read_jira(key, environ, fetch)
        if jira["status"] == "read" or jira.get("httpStatus") != 404:
            return jira
        if first["status"] == "none":
            first = jira
    return first


def evidence_state(jira: dict, head: str | None) -> str:
    """`current`, `stale`, `missing`, or `unknown` when Jira was not read or the head is unknown."""
    if jira.get("status") != "read" or not head:
        return "unknown"
    evidence = jira.get("evidence")
    if not evidence:
        return "missing"
    return "current" if any(head.lower().startswith(commit.lower()) for commit in evidence["commits"]) else "stale"


def quoted(value) -> str:
    """Free text a pull request author controls (branch or check name), quoted so it reads as data."""
    return json.dumps(str(value), ensure_ascii=False)


def plan_steps(target: dict, state: dict, jira: dict, routes: dict[str, str], skills_root=None) -> dict:
    """The entry skill, the ordered steps, the closing skills, and notes for the target's state."""
    from repository_identity import AGENT_CONTEXT_REPOSITORY, same_repository

    notes: list[str] = []
    steps: list[dict] = []

    def step(route_id: str, reason: str, blocking: bool = True) -> None:
        if route_id not in routes:
            raise RouteError(f"route {route_id!r} is missing from .agents/routing.json")
        steps.append({"routeId": route_id, "ownerSkill": routes[route_id], "reason": reason, "blocking": blocking})

    closing = []
    for route_id, skill in CLOSING_SKILLS:
        if route_id is not None:
            if route_id not in routes:
                raise RouteError(f"route {route_id!r} is missing from .agents/routing.json")
            closing.append({"routeId": route_id, "ownerSkill": routes[route_id]})
        elif ((skills_root or repository_root() / ".agents" / "skills") / skill / "SKILL.md").is_file():
            closing.append({"routeId": None, "ownerSkill": skill})
    entry = {"routeId": "task-delivery", "ownerSkill": routes.get("task-delivery")}
    done = jira.get("statusCategory") == "done"

    if target["kind"] == "pr":
        if state["state"] in {"MERGED", "CLOSED"}:
            notes.append(f"The pull request is {state['state'].lower()}: nothing to deliver.")
            return {"entry": None, "steps": [], "closing": [], "notes": notes}
        if state["conflicts"]:
            step("general-implementation", f"merge {quoted(state['baseBranch'])} into {quoted(state['headBranch'])} and resolve the conflicts (merge, never rebase)")
        elif state["mergeable"] == "UNKNOWN":
            notes.append("GitHub has not computed mergeability yet: conflicts unknown.")
        if state["failingChecks"]:
            step("ci-repair", "failing checks: " + ", ".join(map(quoted, state["failingChecks"])), blocking=False)
        if state["pendingChecks"]:
            notes.append("Pending checks (never awaited): " + ", ".join(map(quoted, state["pendingChecks"])))
        if state["unresolvedThreads"] or state["verdict"] == "request-changes":
            reasons = []
            if state["unresolvedThreads"]:
                reasons.append(f"{state['unresolvedThreads']} unresolved review thread(s)")
            if state["verdict"] == "request-changes":
                reasons.append("verdict request-changes")
            step("review-follow-up", ", ".join(reasons))
        if state.get("outdatedUnresolvedThreads"):
            notes.append(f"{state['outdatedUnresolvedThreads']} outdated review thread(s) still unresolved: not counted, "
                         "but a rule that requires resolved conversations still blocks on them.")
        if state.get("unreadThreads"):
            notes.append(f"{state['unreadThreads']} review thread(s) beyond the first 100 were not read.")
        if state["verdict"] != "approved" or any(item["blocking"] for item in steps):
            step("review-planning", "plan the review of the head that the steps above leave")
            step("fresh-review", "no approved verdict at the final head yet")
        else:
            notes.append("The approved verdict is a label or review decision: confirm it covers the current head.")
        evidence = evidence_state(jira, state["head"])
        if same_repository(f"{target['owner']}/{target['repo']}", AGENT_CONTEXT_REPOSITORY):
            notes.append("Agent Context target: its publication rule replaces the evidence and ready stages.")
        elif evidence in {"missing", "stale"}:
            commits = ", ".join((jira.get("evidence") or {}).get("commits") or []) or "none"
            step("test-evidence-publication", f"test evidence {evidence}: published at {commits}, head {str(state['head'])[:10]}")
        elif evidence == "unknown" and state["jiraKey"]:
            key = jira.get("key") or state["jiraKey"]
            notes.append(f"Test evidence of {key} not verified: {jira.get('reason', 'Jira not read')}.")
        if state["draft"] and not same_repository(f"{target['owner']}/{target['repo']}", AGENT_CONTEXT_REPOSITORY):
            step("repository-publication", "mark the pull request ready once the review approves and the required tests pass")
    elif target["kind"] == "issue":
        if state["state"] == "CLOSED":
            notes.append("The issue is closed: nothing to deliver.")
            return {"entry": None, "steps": [], "closing": [], "notes": notes}
        for linked in state.get("linkedPullRequests", []):
            notes.append(f"Linked open pull request {linked['url']}: route that URL to continue its delivery.")
        notes.append("No pull request state to route: task-delivery-controller starts at intake.")
    else:
        if done:
            notes.append(f"{target['key']} is {jira.get('issueStatus')}: nothing to deliver.")
            return {"entry": None, "steps": [], "closing": [], "notes": notes}
        if jira.get("status") != "read":
            notes.append(f"Jira not read: {jira.get('reason')}.")
        notes.append("No pull request state to route: task-delivery-controller starts at intake and finds the pull request.")
    return {"entry": entry, "steps": steps, "closing": closing, "notes": notes}


def lease_names(target: dict, state: dict) -> list[tuple[str, str]]:
    if target["kind"] != "pr":
        return []
    repository = f"{target['owner']}/{target['repo']}"
    names = [("pr", f"{repository}#{target['number']}")]
    branch = state.get("headBranch")
    # A fork's branch is not a branch of this repository: only the pull request names it.
    if branch and not state.get("crossRepository") and branch.lower() not in DEFAULT_BRANCHES and branch != state.get("baseBranch"):
        names.append(("branch", f"{repository}:{branch}"))
    return names


def lease_module():
    import importlib.util

    path = repository_root() / "scripts" / "session_lease.py"
    spec = importlib.util.spec_from_file_location("session_lease", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules.setdefault("session_lease", module)
    spec.loader.exec_module(module)
    return module


def guard_module():
    import importlib.util

    path = repository_root() / "scripts" / "delegation_guard.py"
    spec = importlib.util.spec_from_file_location("route_target_delegation_guard", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def reservation_aliases(target: dict, state: dict, guard=None) -> list[str]:
    """Every alias a delegated delivery's reservation could name for this target: its pull request, branch, issue and Jira keys."""
    guard = guard or guard_module()
    if target["kind"] == "jira":
        return guard.build_aliases("", jira=target["key"])
    repository = f"{target['owner']}/{target['repo']}"
    if target["kind"] == "pr":
        branch = None if state.get("crossRepository") else state.get("headBranch")
        keys = list(state.get("jiraKeys") or []) + ([state["jiraKey"]] if state.get("jiraKey") else [])
        return guard.build_aliases(repository, pr=target["number"], branch=branch, jira=keys)
    aliases = guard.build_aliases(repository, issue=target["number"])
    for item in state.get("linkedPullRequests") or []:
        aliases += guard.build_aliases(repository, pr=item.get("number")) if item.get("number") else []
    return list(dict.fromkeys(aliases))


def reservation_status(target: dict, state: dict, session: str | None, *, run_id: str | None = None, root=None) -> dict:
    """`free`, `own`, `reserved` or `uncertain`: a delegated delivery's reservation by any alias of the target, read before a lease."""
    try:
        guard = guard_module()
        return guard.check_entry(reservation_aliases(target, state, guard), run_id=run_id, session=session, root=root)
    except Exception as error:  # noqa: BLE001 - an unreadable reservation store never proves absence
        return {"status": "uncertain", "reason": f"reservation check failed: {error}"[:300]}


def _refused_lease(kind: str, result: dict) -> dict:
    """The `held` or `reserved` answer of a lease call, as `check_leases` reports it."""
    if result["status"] == "reserved":
        return {"status": "reserved", "kind": kind, "name": result["name"], "reason": result.get("reason"),
                "reservation": result.get("reservation")}
    holder = result["holder"]
    return {"status": "held", "kind": kind, "name": result["name"], "holder": {
        key: holder.get(key) for key in ("session", "note", "process", "pid", "acquiredAt", "expiresAt")
    }}


def check_leases(target: dict, state: dict, session: str, take: bool, *, leases=None, root=None) -> dict:
    """`free`, `own`, `held` (with the holder) or `reserved` over the target's leases; `take` acquires the pull request's.

    `reserved`: a delegated delivery reserved the target after `reservation_status` read it; no lease was written.
    """
    names = lease_names(target, state)
    if not names:
        return {"status": "none"}
    leases = leases or lease_module()
    own = False
    for kind, name in names:
        result = leases.check(kind, name, session, root=root)
        if result["status"] in ("held", "reserved"):
            return _refused_lease(kind, result)
        own = own or (result["status"] == "own" and kind == "pr")
    if take and not own:
        kind, name = names[0]
        result = leases.acquire(kind, name, session, ttl=HOOK_LEASE_TTL_SECONDS, note="route_target", root=root)
        if result["status"] in ("held", "reserved"):
            return _refused_lease(kind, result)
        return {"status": "taken", "kind": kind, "name": result["name"], "session": session, "ttlSeconds": HOOK_LEASE_TTL_SECONDS}
    return {"status": "own" if own else "free", "session": session}


def route(target: dict, *, session: str | None = None, take_lease: bool = False, runner=run_gh,
          environ=None, fetch=jira_request, leases=None, lease_root=None, root=None) -> dict:
    """Read the target once and return its state, leases and steps."""
    routes = load_routes(root)
    if target["kind"] == "pr":
        node = graphql(PULL_REQUEST_QUERY, target, runner).get("pullRequest")
        if not node:
            raise RouteError(f"pull request {target['owner']}/{target['repo']}#{target['number']} not found")
        state = pull_request_state(node)
        from repository_identity import AGENT_CONTEXT_REPOSITORY, same_repository

        if same_repository(f"{target['owner']}/{target['repo']}", AGENT_CONTEXT_REPOSITORY):
            # Its publication rule replaces the evidence stage (`plan_steps`): no Jira read.
            jira = read_jira(None, environ, fetch)
        else:
            jira = read_first_jira(state["jiraKeys"], environ, fetch)
        if jira.get("status") == "read":
            state["jiraKey"] = jira["key"]
    elif target["kind"] == "issue":
        node = graphql(ISSUE_QUERY, target, runner).get("issue")
        if not node:
            raise RouteError(f"issue {target['owner']}/{target['repo']}#{target['number']} not found")
        linked = [item for item in ((node.get("closedByPullRequestsReferences") or {}).get("nodes") or []) if item and item.get("state") == "OPEN"]
        state = {"number": node.get("number"), "title": node.get("title"), "url": node.get("url"),
                 "state": (node.get("state") or "").upper(), "linkedPullRequests": linked}
        jira = read_jira(None, environ, fetch)
    else:
        state = {}
        jira = read_jira(target["key"], environ, fetch)
    result = {"target": target, "state": state, "jira": jira}
    result.update(plan_steps(target, state, jira, routes, None if root is None else root / ".agents" / "skills"))
    result["reservation"] = reservation_status(target, state, session, root=lease_root)
    if result["reservation"]["status"] in ("reserved", "uncertain"):
        # A delegated delivery owns the target: take and renew no lease, whatever the lease files say.
        result["lease"] = {"status": "not-checked", "reason": "reserved"}
    elif session and result["entry"] is not None:
        try:
            result["lease"] = check_leases(target, state, session, take_lease, leases=leases, root=lease_root)
        except Exception as error:  # noqa: BLE001 - an unreadable lease is reported with the state, never raised
            result["lease"] = {"status": "error", "reason": str(error)[:300]}
        if result["lease"]["status"] == "reserved":
            # Reserved since the read above: refuse as for a reservation seen there; an unreadable one is `uncertain`.
            lease = result["lease"]
            result["reservation"] = {"status": "reserved" if lease["reservation"] else "uncertain",
                                     "reason": lease["reason"], "reservation": lease["reservation"]}
            result["lease"] = {"status": "not-checked", "reason": "reserved"}
    else:
        result["lease"] = {"status": "not-checked"}
    return result


def describe_target(result: dict) -> str:
    target, state = result["target"], result["state"]
    if target["kind"] == "jira":
        return f"Jira issue {target['key']}"
    label = "pull request" if target["kind"] == "pr" else "issue"
    text = f"{label} {target['owner']}/{target['repo']}#{target['number']}"
    if target["kind"] == "pr":
        flags = [state["state"].lower()] + (["draft"] if state.get("draft") else [])
        text += f" ({', '.join(flags)}), head {str(state.get('head'))[:10]} on {quoted(state.get('headBranch'))} → {quoted(state.get('baseBranch'))}"
    elif state.get("state"):
        text += f" ({state['state'].lower()})"
    return text


def format_text(result: dict) -> str:
    lines = [f"route_target: {describe_target(result)}"]
    state, jira = result["state"], result["jira"]
    if result["target"]["kind"] == "pr":
        lines.append(
            "State: conflicts {}; failing checks {}; unresolved review threads {}; review verdict {}; test evidence {}.".format(
                "yes" if state["conflicts"] else ("unknown" if state["mergeable"] == "UNKNOWN" else "no"),
                ", ".join(map(quoted, state["failingChecks"])) or "none",
                state["unresolvedThreads"],
                state["verdict"],
                evidence_state(jira, state["head"]),
            )
        )
    if jira.get("status") == "read":
        lines.append(f"Jira {jira['key']}: {jira.get('issueStatus')}.")
    lease = result.get("lease") or {}
    reservation = result.get("reservation") or {}
    if reservation.get("status") == "reserved":
        held = reservation.get("reservation") or {}
        lines.append(f"REFUSED: a delegated delivery reserves this target (run {held.get('runId')}, state {held.get('state')}, "
                     f"owner {held.get('ownerKind')}): it is RUNNING there; no lease is taken and nothing is written here.")
    elif reservation.get("status") == "uncertain":
        lines.append(f"REFUSED: the delegation reservation of this target cannot be read ({reservation.get('reason')}); "
                     "absence is not proven, so no lease is taken.")
    if lease.get("status") == "held":
        holder = lease["holder"]
        lines.append(f"REFUSED: {lease['kind']} lease {lease['name']} is held by live session {holder.get('session')} "
                     f"(note {holder.get('note')!r}, since {holder.get('acquiredAt')}).")
    elif lease.get("status") == "taken":
        lines.append(f"Lease: took {lease['kind']} {lease['name']} for session {lease['session']} ({lease['ttlSeconds']} s); "
                     f"pass --session {lease['session']} to session_lease.py so the delivery renews it.")
    elif lease.get("status") == "error":
        lines.append(f"Lease: not checked ({lease['reason']}); check it with session_lease.py before the first write.")
    elif lease.get("status") in {"free", "own"}:
        lines.append(f"Lease: {lease['status']}.")
    if result["steps"]:
        lines.append("Ordered owner skills:")
        for index, item in enumerate(result["steps"], 1):
            suffix = " (non-blocking)" if not item["blocking"] else ""
            lines.append(f"{index}. {item['ownerSkill']} [{item['routeId']}]: {item['reason']}{suffix}")
    if result["closing"]:
        lines.append("Closing: " + ", then ".join(item["ownerSkill"] for item in result["closing"]) + ".")
    for note in result["notes"]:
        lines.append(f"Note: {note}")
    if result["entry"] and lease.get("status") != "held" and reservation.get("status") not in ("reserved", "uncertain"):
        lines.append(f"Entry: {result['entry']['ownerSkill']} runs these steps from this state, in order.")
    return "\n".join(lines)


def hook(stdin_text: str, **options) -> dict | None:
    """The hook's JSON output for a bare target URL, else None (no output)."""
    try:
        data = json.loads(stdin_text or "{}")
    except ValueError:
        return None
    target = parse_target(data.get("prompt") if isinstance(data, dict) else None)
    if target is None:
        return None
    session = str(data.get("session_id") or "").strip() or None
    try:
        result = route(target, session=session, take_lease=bool(session), **options)
    except Exception as error:  # noqa: BLE001 - a hook never fails the prompt
        context = f"route_target could not read {target['url']}: {error}. Route it by hand."
        return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}}
    text = format_text(result)
    if (result.get("reservation") or {}).get("status") in ("reserved", "uncertain"):
        return {"decision": "block", "reason": text + "\nA delegated delivery owns this target: wait for its notification, or recover it from its delivery plan."}
    if result["lease"].get("status") == "held":
        return {"decision": "block", "reason": text + "\nAnother live session is delivering this target: continue there, or wait for its release."}
    context = (
        "The prompt is only a target URL. Its state, read once by scripts/route_target.py:\n" + text +
        ("\nInvoke the entry skill on this target and start from this state." if result["entry"] else "")
    )
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}}


def write_stdout(text: str) -> None:
    sys.stdout.buffer.write((text + "\n").encode("utf-8"))
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["--prompt-hook"]:
        try:
            output = hook(sys.stdin.buffer.read().decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001 - a hook never fails the prompt
            return EXIT_OK
        if output is not None:
            write_stdout(json.dumps(output, ensure_ascii=False))
        return EXIT_OK
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("url", help="pull request, GitHub issue or Jira URL")
    parser.add_argument("--json", action="store_true", help="print the JSON result")
    parser.add_argument("--session", help="session id whose leases are checked")
    parser.add_argument("--take-lease", action="store_true", help="take the pull request's lease for --session")
    arguments = parser.parse_args(argv)
    target = parse_target(arguments.url)
    if target is None:
        write_stdout(json.dumps({"status": "error", "error": f"not a pull request, issue or Jira URL: {arguments.url}"}))
        return EXIT_ERROR
    if arguments.take_lease and not arguments.session:
        parser.error("--take-lease needs --session")
    try:
        result = route(target, session=arguments.session, take_lease=arguments.take_lease)
    except Exception as error:  # noqa: BLE001 - reported as an error result
        write_stdout(json.dumps({"status": "error", "error": str(error)}))
        return EXIT_ERROR
    write_stdout(json.dumps(result, indent=2, ensure_ascii=False) if arguments.json else format_text(result))
    refused = result["lease"].get("status") == "held" or (result.get("reservation") or {}).get("status") in ("reserved", "uncertain")
    return EXIT_REFUSED if refused else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
