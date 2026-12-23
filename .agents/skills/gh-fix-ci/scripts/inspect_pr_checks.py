#!/usr/bin/env python3
"""Inspect the checks of a GitHub pull request and extract failure snippets.

Lists every check of the pull request and classifies it as failing, pending,
passing, or skipped, by its state, conclusion, or bucket; a state it does not
recognize counts as pending, as gh files it, so it never passes. For each failing
check that points to a GitHub Actions run, reads the run's metadata, names the
failed jobs and steps, marks the run stale when its head differs from the pull
request head, reports the job's check-run annotations, and extracts a failure
snippet from the log of that job, never from another job of the run.

With `--expected-head`, also reports whether the pull request head is still
the given commit, for a recheck after a delegated change.

Exit status: 0 when a check passed, none fails or waits, and the head is the
expected one; 1 when a check fails or waits, no check passed (none is
reported or every one was skipped, so nothing is verified), or the head
moved; 2 when the inspection cannot run (no Git repository, no authenticated
`gh`, no pull request, unreadable checks). A failing check is an
investigation result, not a script error.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from shutil import which
from typing import Any, Iterable, Sequence

# The skill carries a generated copy of the canonical bounded runner.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_context_command_helpers import run_captured  # noqa: E402


FAILURE_CONCLUSIONS = {
    "failure",
    "cancelled",
    "timed_out",
    "action_required",
    "startup_failure",
}

FAILURE_STATES = {
    "failure",
    "error",
    "cancelled",
    "timed_out",
    "action_required",
    "startup_failure",
}

FAILURE_BUCKETS = {"fail", "cancel"}

PENDING_STATES = {"pending", "queued", "in_progress", "waiting", "requested", "expected"}
PENDING_BUCKETS = {"pending"}
SKIPPED_STATES = {"skipped", "neutral"}
SKIPPED_BUCKETS = {"skipping"}
PASSING_STATES = {"success"}
PASSING_BUCKETS = {"pass"}

CHECK_FIELDS = ["name", "state", "bucket", "link", "workflow", "startedAt", "completedAt"]
FALLBACK_FIELDS = ["name", "state", "conclusion", "bucket", "link", "detailsUrl", "workflow", "startedAt", "completedAt"]
ACCEPTED_CHECK_EXIT_CODES = {0, 1, 8}
NO_CHECKS_MARKER = "no checks reported"
# An abbreviated SHA is accepted, but not one so short that it matches most heads.
EXPECTED_HEAD = re.compile(r"[0-9a-fA-F]{7,40}")
PR_SELECTOR = re.compile(r"[0-9]+|https://github\.com/[^/\s]+/[^/\s]+/pull/[0-9]+(?:[/?#]\S*)?|[^-\s][^\s]*")

FAILURE_MARKERS = (
    "error",
    "fail",
    "failed",
    "traceback",
    "exception",
    "assert",
    "panic",
    "fatal",
    "timeout",
    "segmentation fault",
)

DEFAULT_MAX_LINES = 160
DEFAULT_CONTEXT_LINES = 30
PENDING_LOG_MARKERS = (
    "still in progress",
    "log will be available when it is complete",
)


class GhResult:
    def __init__(self, returncode: int, stdout: str, stderr: str):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class InspectionError(RuntimeError):
    """The inspection cannot run."""


def run_gh_command(args: Sequence[str], cwd: Path) -> GhResult:
    try:
        process = run_captured(
            ["gh", *args],
            cwd=cwd,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired as error:
        raise InspectionError(f"GitHub CLI timed out: {error}") from error
    return GhResult(process.returncode, process.stdout, process.stderr)


def run_gh_command_raw(args: Sequence[str], cwd: Path) -> tuple[int, bytes, str]:
    try:
        process = run_captured(
            ["gh", *args],
            cwd=cwd,
            capture_output=True,
            # Downloading a full workflow log may take longer than a metadata probe.
            timeout=300,
        )
    except subprocess.TimeoutExpired as error:
        raise InspectionError(f"GitHub CLI log download timed out: {error}") from error
    stderr = process.stderr.decode(errors="replace")
    return process.returncode, process.stdout, stderr


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Inspect GitHub PR checks, fetch GitHub Actions logs of the failing ones, and "
            "extract a failure snippet."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--repo", default=".", help="Path inside the target Git repository.")
    parser.add_argument(
        "--pr", default=None, help="PR number or URL (defaults to current branch PR)."
    )
    parser.add_argument(
        "--expected-head",
        default=None,
        help="Commit SHA, or an abbreviation of at least 7 characters, that the PR head must still be; a different head exits 1.",
    )
    parser.add_argument("--max-lines", type=int, default=DEFAULT_MAX_LINES)
    parser.add_argument("--context", type=int, default=DEFAULT_CONTEXT_LINES)
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of text output.")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        report = inspect(args)
    except InspectionError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        render_report(report)

    counts = report["counts"]
    ready = counts["passing"] > 0 and not counts["failing"] and not counts["pending"]
    return 0 if ready and report["headMatchesExpected"] is not False else 1


def inspect(args: argparse.Namespace) -> dict[str, Any]:
    if args.expected_head is not None and not EXPECTED_HEAD.fullmatch(args.expected_head):
        raise InspectionError("--expected-head must be a commit SHA of 7 to 40 hexadecimal characters.")
    if args.pr is not None and not PR_SELECTOR.fullmatch(args.pr):
        raise InspectionError("--pr must be a pull request number, a GitHub pull request URL or a branch name that does not start with '-'.")
    repo_root = find_git_root(Path(args.repo))
    if repo_root is None:
        raise InspectionError("not inside a Git repository.")
    ensure_gh_available(repo_root)
    pull_request = resolve_pr(args.pr, repo_root)
    repo = repo_from_url(pull_request.get("url"))
    checks = fetch_checks(pull_request["number"], repo_root, repo)

    head = pull_request.get("headRefOid") or None
    classes: dict[str, list[dict[str, Any]]] = {"failing": [], "pending": [], "passing": [], "skipped": []}
    for check in checks:
        classes[classify(check)].append(check)

    results = [
        analyze_check(
            check,
            repo_root=repo_root,
            max_lines=max(1, args.max_lines),
            context=max(1, args.context),
            pr_head=head,
            repo=repo,
        )
        for check in classes["failing"]
    ]
    expected = args.expected_head
    return {
        "pr": pull_request["number"],
        "url": pull_request.get("url"),
        "repository": repo,
        "head": head,
        "expectedHead": expected,
        "headMatchesExpected": None if not expected else bool(head) and head.lower().startswith(expected.lower()),
        "counts": {name: len(items) for name, items in classes.items()},
        "pending": [summarize(check) for check in classes["pending"]],
        "results": results,
    }


def find_git_root(start: Path) -> Path | None:
    try:
        result = run_captured(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=start,
            text=True,
            # Git prints the path in UTF-8, whatever the console code page.
            encoding="utf-8",
            capture_output=True,
            timeout=120,
        )
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return Path(result.stdout.strip())


def ensure_gh_available(repo_root: Path) -> None:
    if which("gh") is None:
        raise InspectionError("gh is not installed or not on PATH.")
    result = run_gh_command(["auth", "status"], cwd=repo_root)
    if result.returncode != 0:
        message = (result.stderr or result.stdout or "").strip()
        raise InspectionError(message or "gh not authenticated.")


def resolve_pr(pr_value: str | None, repo_root: Path) -> dict[str, Any]:
    command = ["pr", "view", *([pr_value] if pr_value else []), "--json", "number,headRefOid,url"]
    result = run_gh_command(command, cwd=repo_root)
    if result.returncode != 0:
        message = (result.stderr or result.stdout or "").strip()
        raise InspectionError(message or "unable to resolve PR.")
    try:
        data = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as error:
        raise InspectionError("unable to parse PR JSON.") from error
    if not isinstance(data, dict) or not data.get("number"):
        raise InspectionError("no PR number found.")
    return {**data, "number": str(data["number"])}


def repo_from_url(url: Any) -> str | None:
    """The repository holding the pull request, from its URL, as `gh -R` takes it.

    That is `owner/name`, prefixed with the host when it is not github.com.
    """
    match = re.match(r"https://([^/]+)/([^/]+/[^/]+)/pull/\d+", str(url or ""))
    if not match:
        return None
    host, slug = match.groups()
    return slug if host.lower() == "github.com" else f"{host}/{slug}"


def repo_option(repo: str | None) -> list[str]:
    return ["-R", repo] if repo else []


def fetch_checks(pr_value: str, repo_root: Path, repo: str | None = None) -> list[dict[str, Any]]:
    result = run_gh_command(
        ["pr", "checks", pr_value, "--json", ",".join(CHECK_FIELDS), *repo_option(repo)],
        cwd=repo_root,
    )
    data = parse_checks(result)
    if data is None:
        message = "\n".join(filter(None, [result.stderr, result.stdout])).strip()
        if NO_CHECKS_MARKER in message.lower():
            return []
        available_fields = parse_available_fields(message)
        if not available_fields:
            raise InspectionError(message or "gh pr checks failed.")
        selected_fields = [field for field in FALLBACK_FIELDS if field in available_fields]
        if "name" not in selected_fields:
            raise InspectionError("no usable fields available for gh pr checks.")
        result = run_gh_command(
            ["pr", "checks", pr_value, "--json", ",".join(selected_fields), *repo_option(repo)],
            cwd=repo_root,
        )
        data = parse_checks(result)
        if data is None:
            message = "\n".join(filter(None, [result.stderr, result.stdout])).strip()
            if NO_CHECKS_MARKER in message.lower():
                return []
            raise InspectionError(message or "gh pr checks failed.")
    return data


def parse_checks(result: GhResult) -> list[dict[str, Any]] | None:
    """The check list gh printed, which it may do with exit status 1 or 8 when checks fail or wait."""
    if result.returncode not in ACCEPTED_CHECK_EXIT_CODES:
        return None
    text = (result.stdout or "").strip()
    if not text and result.returncode == 0:
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        return None
    return data


def classify(check: dict[str, Any]) -> str:
    if is_failing(check):
        return "failing"
    state = normalize_field(check.get("state") or check.get("status"))
    bucket = normalize_field(check.get("bucket"))
    if state in PENDING_STATES or bucket in PENDING_BUCKETS:
        return "pending"
    conclusion = normalize_field(check.get("conclusion"))
    if state in SKIPPED_STATES or conclusion in SKIPPED_STATES or bucket in SKIPPED_BUCKETS:
        return "skipped"
    if state in PASSING_STATES or conclusion in PASSING_STATES or bucket in PASSING_BUCKETS:
        return "passing"
    return "pending"


def is_failing(check: dict[str, Any]) -> bool:
    conclusion = normalize_field(check.get("conclusion"))
    if conclusion in FAILURE_CONCLUSIONS:
        return True
    state = normalize_field(check.get("state") or check.get("status"))
    if state in FAILURE_STATES:
        return True
    bucket = normalize_field(check.get("bucket"))
    return bucket in FAILURE_BUCKETS


def summarize(check: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": check.get("name", ""),
        "state": check.get("state") or check.get("status") or check.get("bucket") or "",
        "workflow": check.get("workflow", ""),
        "detailsUrl": check.get("link") or check.get("detailsUrl") or "",
    }


def analyze_check(
    check: dict[str, Any],
    repo_root: Path,
    max_lines: int,
    context: int,
    pr_head: str | None = None,
    repo: str | None = None,
) -> dict[str, Any]:
    url = check.get("detailsUrl") or check.get("link") or ""
    run_id = extract_run_id(url)
    job_id = extract_job_id(url)
    base: dict[str, Any] = {
        "name": check.get("name", ""),
        "detailsUrl": url,
        "runId": run_id,
        "jobId": job_id,
    }

    if run_id is None:
        base["status"] = "external"
        base["note"] = "No GitHub Actions run id detected in detailsUrl."
        return base

    metadata, metadata_error = fetch_run_metadata(run_id, repo_root, repo)
    if metadata_error:
        # Without the run's head, staleness and failed jobs are unknown, not absent.
        base["runMetadataError"] = metadata_error
    if metadata:
        jobs = metadata.pop("jobs", None)
        base["runHeadSha"] = metadata.get("headSha")
        base["stale"] = bool(pr_head and metadata.get("headSha") and metadata["headSha"] != pr_head)
        base["failedJobs"] = failed_jobs(jobs, job_id)
    if job_id:
        annotations, annotations_error = fetch_annotations(job_id, repo_root, repo)
        base["annotations"] = annotations
        if annotations_error:
            base["annotationsError"] = annotations_error
    log_text, log_error, log_status = fetch_check_log(
        run_id=run_id,
        job_id=job_id,
        repo_root=repo_root,
        repo=repo,
    )

    if log_status == "pending":
        base["status"] = "log_pending"
        base["note"] = log_error or "Logs are not available yet."
        if metadata:
            base["run"] = metadata
        return base

    if log_error:
        base["status"] = "log_unavailable"
        base["error"] = log_error
        if metadata:
            base["run"] = metadata
        return base

    snippet = extract_failure_snippet(log_text, max_lines=max_lines, context=context)
    base["status"] = "ok"
    base["run"] = metadata or {}
    base["logSnippet"] = snippet
    base["logTail"] = tail_lines(log_text, max_lines)
    return base


def failed_jobs(jobs: Any, job_id: str | None) -> list[dict[str, Any]]:
    """The failed jobs of the run (only the check's own job when its ID is known) and their failed steps."""
    if not isinstance(jobs, list):
        return []
    failed = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        if job_id and str(job.get("databaseId")) != job_id:
            continue
        if normalize_field(job.get("conclusion")) not in FAILURE_CONCLUSIONS:
            continue
        steps = [
            step.get("name", "")
            for step in job.get("steps") or []
            if isinstance(step, dict) and normalize_field(step.get("conclusion")) in FAILURE_CONCLUSIONS
        ]
        failed.append({"name": job.get("name", ""), "id": job.get("databaseId"), "failedSteps": steps})
    return failed


def extract_run_id(url: str) -> str | None:
    if not url:
        return None
    for pattern in (r"/actions/runs/(\d+)", r"/runs/(\d+)"):
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    return None


def extract_job_id(url: str) -> str | None:
    if not url:
        return None
    match = re.search(r"/actions/runs/\d+/job/(\d+)", url)
    if match:
        return match.group(1)
    match = re.search(r"/job/(\d+)", url)
    if match:
        return match.group(1)
    return None


def fetch_run_metadata(run_id: str, repo_root: Path, repo: str | None = None) -> tuple[dict[str, Any] | None, str]:
    """The run's metadata, or None and the reason it could not be read."""
    fields = [
        "conclusion",
        "status",
        "workflowName",
        "name",
        "event",
        "headBranch",
        "headSha",
        "url",
        "jobs",
    ]
    # An older gh may not know the jobs field; the run's head still marks it stale.
    for selected in (fields, fields[:-1]):
        result = run_gh_command(["run", "view", run_id, "--json", ",".join(selected), *repo_option(repo)], cwd=repo_root)
        if result.returncode == 0:
            break
    else:
        detail = (result.stderr or result.stdout or "").strip()
        return None, f"gh run view {run_id} failed: {detail or f'exit {result.returncode}'}"
    try:
        data = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as error:
        return None, f"gh run view {run_id} returned invalid JSON: {error}"
    if not isinstance(data, dict):
        return None, f"gh run view {run_id} returned {type(data).__name__}, not an object"
    return data, ""


def fetch_check_log(
    run_id: str,
    job_id: str | None,
    repo_root: Path,
    repo: str | None = None,
) -> tuple[str, str, str]:
    log_text, log_error = fetch_scoped_log(run_id, job_id, repo_root, repo)
    if not log_error:
        return log_text, "", "ok"

    if is_log_pending_message(log_error) and job_id:
        job_log, job_error = fetch_job_log(job_id, repo_root, repo)
        if job_log:
            return job_log, "", "ok"
        if job_error and is_log_pending_message(job_error):
            return "", job_error, "pending"
        if job_error:
            return "", job_error, "error"
        return "", log_error, "pending"

    if is_log_pending_message(log_error):
        return "", log_error, "pending"

    return "", log_error, "error"


def fetch_scoped_log(
    run_id: str,
    job_id: str | None,
    repo_root: Path,
    repo: str | None = None,
) -> tuple[str, str]:
    """The failed-step log of the check's job, or of the run's failed jobs when no job is known.

    The whole-run log concatenates every job, so its end can belong to a job that
    succeeded. gh prints no failed-step log for a job without a step it counts as
    failed, such as a cancelled one; the same scope's full log then replaces it.
    """
    scope = ["run", "view", run_id, *(["--job", job_id] if job_id else [])]
    result = run_gh_command([*scope, "--log-failed", *repo_option(repo)], cwd=repo_root)
    if result.returncode == 0 and not result.stdout.strip():
        result = run_gh_command([*scope, "--log", *repo_option(repo)], cwd=repo_root)
    if result.returncode != 0:
        error = (result.stderr or result.stdout or "").strip()
        return "", error or "gh run view failed"
    return result.stdout, ""


# In order: OSC, DCS and other string sequences with their text, CSI sequences, short escapes, a lone ESC.
TERMINAL_ESCAPE = re.compile(
    rb"\x1b(?:[\]PX^_][^\x07\x1b\r\n]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[ -/]*[0-~])?"
)


def repo_api_target(repo: str | None, repo_root: Path) -> tuple[list[str], str] | None:
    """The `gh api` host option and the REST path prefix of the repository, or None when it is unknown."""
    repo_slug = repo or fetch_repo_slug(repo_root)
    if not repo_slug:
        return None
    *host, owner, name = repo_slug.split("/")
    return (["--hostname", host[0]] if host else []), f"/repos/{owner}/{name}"


def fetch_job_log(job_id: str, repo_root: Path, repo: str | None = None) -> tuple[str, str]:
    target = repo_api_target(repo, repo_root)
    if not target:
        return "", "Error: unable to resolve repository name for job logs."
    hostname, prefix = target
    args = ["api", *hostname, f"{prefix}/actions/jobs/{job_id}/logs"]
    returncode, stdout_bytes, stderr = run_gh_command_raw(args, cwd=repo_root)
    # Recent gh refuses a response with terminal escapes and names this flag; older gh does not know the flag.
    if returncode != 0 and "--allow-escape-sequences" in stderr:
        returncode, stdout_bytes, stderr = run_gh_command_raw([*args, "--allow-escape-sequences"], cwd=repo_root)
        stdout_bytes = TERMINAL_ESCAPE.sub(b"", stdout_bytes)
    if returncode != 0:
        message = (stderr or stdout_bytes.decode(errors="replace")).strip()
        return "", message or "gh api job logs failed"
    if is_zip_payload(stdout_bytes):
        return "", "Job logs returned a zip archive; unable to parse."
    return stdout_bytes.decode(errors="replace"), ""


def json_documents(text: str) -> list[Any]:
    """The JSON documents in `text`: `gh api --paginate` merges the pages of a list into one, or prints one per page."""
    decoder = json.JSONDecoder()
    documents: list[Any] = []
    index = len(text) - len(text.lstrip())
    while index < len(text):
        document, index = decoder.raw_decode(text, index)
        documents.append(document)
        index += len(text[index:]) - len(text[index:].lstrip())
    return documents


def fetch_annotations(job_id: str, repo_root: Path, repo: str | None = None) -> tuple[list[dict[str, Any]], str]:
    """Every annotation of the job's check run, whose ID is the job's, and the read error if any.

    An annotation can hold the only statement of the cause, such as a self-hosted
    runner that lost communication with the server.
    """
    target = repo_api_target(repo, repo_root)
    if not target:
        return [], "Unable to resolve repository name for annotations."
    hostname, prefix = target
    result = run_gh_command(["api", *hostname, "--paginate", f"{prefix}/check-runs/{job_id}/annotations?per_page=100"], cwd=repo_root)
    if result.returncode != 0:
        return [], (result.stderr or result.stdout or "").strip() or "gh api annotations failed"
    try:
        pages = json_documents(result.stdout or "")
    except json.JSONDecodeError:
        return [], "Unable to parse annotations JSON."
    if not all(isinstance(page, list) for page in pages):
        return [], "Unexpected annotations payload."
    data = [item for page in pages for item in page]
    return [
        {
            "level": item.get("annotation_level", ""),
            "path": item.get("path", ""),
            "line": item.get("start_line"),
            "title": item.get("title", ""),
            "message": item.get("message", ""),
        }
        for item in data
        if isinstance(item, dict)
    ], ""


def fetch_repo_slug(repo_root: Path) -> str | None:
    result = run_gh_command(["repo", "view", "--json", "nameWithOwner"], cwd=repo_root)
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        return None
    name_with_owner = data.get("nameWithOwner")
    if not name_with_owner:
        return None
    return str(name_with_owner)


def normalize_field(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip().lower()


def parse_available_fields(message: str) -> list[str]:
    if "Available fields:" not in message:
        return []
    fields: list[str] = []
    collecting = False
    for line in message.splitlines():
        if "Available fields:" in line:
            collecting = True
            continue
        if not collecting:
            continue
        field = line.strip()
        if not field:
            continue
        fields.append(field)
    return fields


def is_log_pending_message(message: str) -> bool:
    lowered = message.lower()
    return any(marker in lowered for marker in PENDING_LOG_MARKERS)


def is_zip_payload(payload: bytes) -> bool:
    return payload.startswith(b"PK")


def extract_failure_snippet(log_text: str, max_lines: int, context: int) -> str:
    lines = log_text.splitlines()
    if not lines:
        return ""

    marker_index = find_failure_index(lines)
    if marker_index is None:
        return "\n".join(lines[-max_lines:])

    start = max(0, marker_index - context)
    end = min(len(lines), marker_index + context)
    window = lines[start:end]
    if len(window) > max_lines:
        window = window[-max_lines:]
    return "\n".join(window)


def find_failure_index(lines: Sequence[str]) -> int | None:
    for idx in range(len(lines) - 1, -1, -1):
        lowered = lines[idx].lower()
        if any(marker in lowered for marker in FAILURE_MARKERS):
            return idx
    return None


def tail_lines(text: str, max_lines: int) -> str:
    if max_lines <= 0:
        return ""
    lines = text.splitlines()
    return "\n".join(lines[-max_lines:])


def render_report(report: dict[str, Any]) -> None:
    counts = report["counts"]
    print(
        f"PR #{report['pr']} at {(report['head'] or 'unknown head')[:12]}: "
        f"{counts['failing']} failing, {counts['pending']} pending, "
        f"{counts['passing']} passing, {counts['skipped']} skipped."
    )
    if not any(counts.values()):
        print("No check is reported for the PR head: nothing ran, so nothing is verified.")
    elif counts["skipped"] == sum(counts.values()):
        print("Every check was skipped: nothing ran, so nothing is verified.")
    if report["headMatchesExpected"] is False:
        print(f"The PR head is no longer the expected commit {report['expectedHead']}.")
    for check in report["pending"]:
        print(f"Pending: {check['name']} ({check['state']})")
    if report["results"]:
        render_results(report["pr"], report["results"])


def render_results(pr_number: str, results: Iterable[dict[str, Any]]) -> None:
    results_list = list(results)
    print(f"PR #{pr_number}: {len(results_list)} failing checks analyzed.")
    for result in results_list:
        print("-" * 60)
        print(f"Check: {result.get('name', '')}")
        if result.get("detailsUrl"):
            print(f"Details: {result['detailsUrl']}")
        run_id = result.get("runId")
        if run_id:
            print(f"Run ID: {run_id}")
        job_id = result.get("jobId")
        if job_id:
            print(f"Job ID: {job_id}")
        status = result.get("status", "unknown")
        print(f"Status: {status}")
        if result.get("stale"):
            print("Stale: the run is for another commit than the PR head.")
        if result.get("runMetadataError"):
            print(f"Error fetching run metadata (staleness and failed jobs unknown): {result['runMetadataError']}")
        for job in result.get("failedJobs") or []:
            steps = ", ".join(job["failedSteps"]) or "no failed step reported"
            print(f"Failed job: {job['name']} (steps: {steps})")
        for annotation in result.get("annotations") or []:
            print(f"Annotation ({annotation['level']}) {annotation['path']}: {annotation['message']}")
        if result.get("annotationsError"):
            print(f"Error fetching annotations: {result['annotationsError']}")

        run_meta = result.get("run", {})
        if run_meta:
            branch = run_meta.get("headBranch", "")
            sha = (run_meta.get("headSha") or "")[:12]
            workflow = run_meta.get("workflowName") or run_meta.get("name") or ""
            conclusion = run_meta.get("conclusion") or run_meta.get("status") or ""
            print(f"Workflow: {workflow} ({conclusion})")
            if branch or sha:
                print(f"Branch/SHA: {branch} {sha}")
            if run_meta.get("url"):
                print(f"Run URL: {run_meta['url']}")

        if result.get("note"):
            print(f"Note: {result['note']}")

        if result.get("error"):
            print(f"Error fetching logs: {result['error']}")
            continue

        snippet = result.get("logSnippet") or ""
        if snippet:
            print("Failure snippet:")
            print(indent_block(snippet, prefix="  "))
        else:
            print("No snippet available.")
    print("-" * 60)


def indent_block(text: str, prefix: str = "  ") -> str:
    return "\n".join(f"{prefix}{line}" for line in text.splitlines())


if __name__ == "__main__":
    raise SystemExit(main())
