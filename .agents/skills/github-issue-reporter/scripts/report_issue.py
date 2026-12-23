"""File an Agent Context problem as a GitHub issue, once.

The `github-issue-reporter` skill reports a problem that an agent finds in
`wbl-org/agent-context`, `wbl-org/agent-context-logs` or
`wbl-org/agent-context-ui` and does not fix in its current task. This script is
its only writer, and it is create-only: it never comments on, edits, closes or
deletes an issue, and it never deletes a label.

Commands:

- `labels` prints the standard label catalog as JSON.
- `ensure-labels --repository <owner/name>` creates the catalog labels that are
  missing and refreshes the color and description of those that exist.
- `report --repository <owner/name> --type <Bug|Task|Feature> --area <area>
  --priority <high|medium|low> --title <title> --body-file <file> --key <key>
  [--user-input]` files one issue unless an open issue already holds the same
  fingerprint. `--user-input` adds the `user-input` label for an issue that a
  person must finish (a decision, a credential, an approval, an external
  action); the issue fixers never take a labelled issue.

The fingerprint is the first 16 hexadecimal digits of the SHA-256 of the
repository and the normalized `--key` (for example the script path and the
error signature). The issue body ends with a footer that holds it, and the
duplicate search looks for it in the bodies of open and closed issues, those
the search finds and the most recent ones, which the search index may not hold yet:

- an open issue holding it: nothing is filed, status `duplicate` with its URL;
- only closed issues holding it: a new issue is filed that names the most
  recent one as a possible regression;
- none: a new issue is filed.

Before any GitHub call the body is scanned with the Agent Context
`scripts/scan_sensitive_content.py` (`--agent-context`, default
`$AGENT_CONTEXT_REPOSITORY`, then `$AGENT_CONTEXT_PATH`, else `~/agent-context`); a finding
refuses the report (exit 3) and a missing scanner fails it (exit 1). The script needs the GitHub CLI
authenticated with write access; it files the issue through `gh api`, which sets the type on every version.

Every command prints one JSON object. Exit codes: 0 done (created, duplicate,
dry run, labels ensured), 1 GitHub failure, 2 invalid arguments, 3 refused.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

# The skill carries a generated copy of the canonical bounded runner.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_context_command_helpers import run_captured  # noqa: E402


REPOSITORIES = (
    "wbl-org/agent-context",
    "wbl-org/agent-context-logs",
    "wbl-org/agent-context-ui",
)
# Old names of the reportable repositories (`.agents/repository-aliases.json`).
ALIASES = {
    "wbld4a/agent-context": "wbl-org/agent-context",
    "wbld4a/agent-context-logs": "wbl-org/agent-context-logs",
    "wbld4a/agent-context-ui": "wbl-org/agent-context-ui",
}
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
# The search index lags behind new issues; the most recent ones are also listed directly.
RECENT_ISSUES = 50
ISSUE_TYPES = ("Bug", "Task", "Feature")
AREAS = {
    "scripts": "Scripts and their command-line behavior",
    "skills": "Agent Skills, their references and bundled scripts",
    "instructions": "Docs, routing, preferences and other agent instructions",
    "setup": "Local-agent setup, sync and native settings",
    "ci": "GitHub Actions, git hooks and repository checks",
    "evidence": "Plans, run records and the evidence store",
    "ui": "The Agent Context user interface",
    "mods": "Claude Code mods and the marketplace",
}
PRIORITIES = {
    "high": ("b60205", "Blocks a workflow, loses data or exposes a secret"),
    "medium": ("fbca04", "Wrong behavior with a workaround"),
    "low": ("0e8a16", "Cosmetic, wording or minor inefficiency"),
}
SOURCE_LABEL = ("source:agent", "5319e7", "Filed automatically by an agent")
TRIAGE_LABEL = ("status:needs-triage", "d4c5f9", "Not reviewed by a person yet")
USER_INPUT_LABEL = ("user-input", "e99695", "A person must finish this issue; the issue fixer skips it")
AREA_COLOR = "1d76db"
MAX_BODY = 20000
MAX_TITLE = 120
MIN_TITLE = 10
FOOTER_TITLE = "Agent report"
FINGERPRINT_LINE = "Fingerprint: `{}`"

GH = "gh"


class ReportError(Exception):
    def __init__(self, status: str, message: str, code: int) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def catalog() -> list[dict[str, str]]:
    labels = [
        {"name": f"area:{name}", "color": AREA_COLOR, "description": text}
        for name, text in AREAS.items()
    ]
    labels += [
        {"name": f"priority:{name}", "color": color, "description": text}
        for name, (color, text) in PRIORITIES.items()
    ]
    for name, color, text in (SOURCE_LABEL, TRIAGE_LABEL, USER_INPUT_LABEL):
        labels.append({"name": name, "color": color, "description": text})
    return labels


def normalize_repository(value: str) -> str:
    repository = ALIASES.get(value.strip().lower(), value.strip().lower())
    if repository not in REPOSITORIES:
        raise ReportError("refused", f"repository {value!r} is not one of {', '.join(REPOSITORIES)}", 3)
    return repository


def fingerprint(repository: str, key: str) -> str:
    normalized = " ".join(key.split()).lower()
    if not normalized:
        raise ReportError("invalid", "--key must not be empty", 2)
    return hashlib.sha256(f"{repository}\n{normalized}".encode("utf-8")).hexdigest()[:16]


def run_gh(arguments: list[str]) -> str:
    try:
        completed = run_captured(
            [GH, *arguments], capture_output=True, text=True, encoding="utf-8", check=False, timeout=120
        )
    except subprocess.TimeoutExpired as error:
        raise ReportError("failed", f"GitHub CLI timed out; verify the operation before retrying: {error}", 1) from error
    except FileNotFoundError as error:
        raise ReportError("failed", f"GitHub CLI not found: {error}", 1) from error
    if completed.returncode != 0:
        lines = (completed.stderr.strip() or completed.stdout.strip()).splitlines()
        detail = " ".join(lines[-3:])
        diagnostic = f"exit code {completed.returncode}"
        if any(character.isalnum() for character in detail):
            diagnostic += f": {detail}"
        raise ReportError("failed", f"gh {arguments[0]} {arguments[1]} failed: {diagnostic}", 1)
    return completed.stdout


def ensure_labels(repository: str, names: list[str] | None = None) -> list[str]:
    wanted = [label for label in catalog() if names is None or label["name"] in names]
    for label in wanted:
        run_gh([
            "label", "create", label["name"], "--repo", repository,
            "--color", label["color"], "--description", label["description"], "--force",
        ])
    return [label["name"] for label in wanted]


def load_scanner(agent_context: Path):
    path = agent_context / "scripts" / "scan_sensitive_content.py"
    if not path.is_file():
        raise ReportError("failed", f"sensitive-content scanner not found at {path}; pass --agent-context", 1)
    # The scanner imports its siblings (`script_helpers`) by name, as it does when run from its folder.
    # Those siblings leave `sys.modules` afterwards, so they never shadow a same-named module here.
    folder, loaded = str(path.resolve().parent), set(sys.modules)
    sys.path.insert(0, folder)
    try:
        spec = importlib.util.spec_from_file_location("scan_sensitive_content", path)
        module = importlib.util.module_from_spec(spec)
        sys.dont_write_bytecode = True
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(folder)
        for name in set(sys.modules) - loaded:
            source = getattr(sys.modules[name], "__file__", None)
            if source and Path(source).resolve().parent == path.parent.resolve():
                del sys.modules[name]
    return module


def check_body(text: str, title: str, agent_context: Path, run_id: str | None = None) -> None:
    scanner = load_scanner(agent_context)
    lines = [(0, title)] + ([(0, run_id)] if run_id else []) + scanner.numbered_lines(text)
    findings = scanner.scan_lines("issue", lines)
    if findings:
        rules = sorted({str(finding.get("rule")) for finding in findings})
        raise ReportError("refused", f"the issue holds sensitive content ({', '.join(rules)}); redact it", 3)


def find_matches(repository: str, value: str) -> list[dict]:
    fields = ["--json", "number,state,url,title,body"]
    searched = run_gh([
        "issue", "list", "--repo", repository, "--state", "all", "--search", f"{value} in:body",
        *fields, "--limit", "20",
    ])
    recent = run_gh(["issue", "list", "--repo", repository, "--state", "all", *fields, "--limit", str(RECENT_ISSUES)])
    issues = {issue["number"]: issue for output in (searched, recent) for issue in json.loads(output or "[]")}
    return [issue for issue in issues.values() if value in (issue.get("body") or "")]


def build_body(body: str, value: str, regression: dict | None, run_id: str | None) -> str:
    footer = ["", "---", f"**{FOOTER_TITLE}**", "", FINGERPRINT_LINE.format(value)]
    if run_id:
        footer.append(f"Run: `{run_id}`")
    if regression:
        footer.append(f"Possible regression of #{regression['number']} (closed).")
    return body.rstrip() + "\n" + "\n".join(footer) + "\n"


def report(args: argparse.Namespace) -> dict:
    repository = normalize_repository(args.repository)
    if args.type not in ISSUE_TYPES:
        raise ReportError("invalid", f"--type must be one of {', '.join(ISSUE_TYPES)}", 2)
    if args.area not in AREAS:
        raise ReportError("invalid", f"--area must be one of {', '.join(AREAS)}", 2)
    if args.priority not in PRIORITIES:
        raise ReportError("invalid", f"--priority must be one of {', '.join(PRIORITIES)}", 2)
    title = " ".join(args.title.split())
    if not MIN_TITLE <= len(title) <= MAX_TITLE:
        raise ReportError("invalid", f"--title must hold {MIN_TITLE} to {MAX_TITLE} characters", 2)
    try:
        body = Path(args.body_file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ReportError("invalid", f"cannot read --body-file: {error}", 2) from error
    if not body.strip():
        raise ReportError("invalid", "--body-file is empty", 2)
    if len(body) > MAX_BODY:
        raise ReportError("invalid", f"--body-file exceeds {MAX_BODY} characters; keep only the needed excerpt", 2)
    if args.run_id is not None and not RUN_ID.fullmatch(args.run_id):
        raise ReportError("invalid", "--run-id must hold 1 to 128 letters, digits, '.', '_' or '-'", 2)
    value = fingerprint(repository, args.key)
    check_body(body, title, Path(args.agent_context), args.run_id)

    matches = find_matches(repository, value)
    open_match = next((issue for issue in matches if issue.get("state", "").upper() == "OPEN"), None)
    if open_match:
        return {"status": "duplicate", "repository": repository, "fingerprint": value,
                "number": open_match["number"], "url": open_match["url"]}
    closed = sorted(matches, key=lambda issue: issue["number"], reverse=True)
    regression = closed[0] if closed else None
    labels = [f"area:{args.area}", f"priority:{args.priority}", SOURCE_LABEL[0], TRIAGE_LABEL[0]]
    if args.user_input:
        labels.append(USER_INPUT_LABEL[0])
    final_body = build_body(body, value, regression, args.run_id)
    result = {"repository": repository, "fingerprint": value, "type": args.type, "labels": labels,
              "title": title, "regressionOf": regression["number"] if regression else None}
    if args.dry_run:
        return {"status": "dry-run", **result, "body": final_body}

    ensure_labels(repository, labels)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as handle:
        handle.write(final_body)
        body_path = handle.name
    try:
        # The REST call sets the issue type on every GitHub CLI version; `gh issue create --type` needs a recent one.
        output = run_gh([
            "api", "--method", "POST", f"repos/{repository}/issues", "--jq", ".html_url",
            "-f", f"title={title}", "-F", f"body=@{body_path}", "-f", f"type={args.type}",
            *(part for label in labels for part in ("-f", f"labels[]={label}")),
        ])
    finally:
        os.unlink(body_path)
    url = output.strip().splitlines()[-1] if output.strip() else ""
    number = re.search(r"/issues/(\d+)$", url)
    return {"status": "created", **result, "url": url, "number": int(number.group(1)) if number else None}


def default_agent_context() -> str:
    configured = os.environ.get("AGENT_CONTEXT_REPOSITORY") or os.environ.get("AGENT_CONTEXT_PATH")
    if configured:
        return configured
    return str(Path.home() / "agent-context")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("labels", help="Print the standard label catalog")
    ensure = commands.add_parser("ensure-labels", help="Create or refresh the catalog labels")
    ensure.add_argument("--repository", required=True)
    ensure.add_argument("--dry-run", action="store_true")
    filing = commands.add_parser("report", help="File one deduplicated issue")
    filing.add_argument("--repository", required=True)
    filing.add_argument("--type", required=True, help="Bug, Task or Feature")
    filing.add_argument("--area", required=True, help=", ".join(AREAS))
    filing.add_argument("--priority", required=True, help=", ".join(PRIORITIES))
    filing.add_argument("--title", required=True)
    filing.add_argument("--body-file", required=True)
    filing.add_argument("--key", required=True, help="Stable problem key, such as the script path and error signature")
    filing.add_argument("--user-input", action="store_true",
                        help="Add the user-input label: a person must finish the issue, so the issue fixer skips it")
    filing.add_argument("--run-id", help="Agent Context run ID of the reporting task")
    filing.add_argument("--agent-context", default=default_agent_context(), help="Agent Context checkout holding the scanner")
    filing.add_argument("--dry-run", action="store_true", help="Check and search, but create nothing")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return 2 if error.code else 0
    try:
        if args.command == "labels":
            result = {"status": "ok", "labels": catalog()}
        elif args.command == "ensure-labels":
            repository = normalize_repository(args.repository)
            names = [label["name"] for label in catalog()] if args.dry_run else ensure_labels(repository)
            result = {"status": "dry-run" if args.dry_run else "ensured", "repository": repository, "labels": names}
        else:
            result = report(args)
    except ReportError as error:
        print(json.dumps({"status": error.status, "error": str(error)}))
        return error.code
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
