#!/usr/bin/env python3
"""Fetch complete GitHub PR review context, including paginated review threads.

Usage:
  python scripts/fetch-review-context.py
  python scripts/fetch-review-context.py --repo OWNER/REPO --pr 123
  python scripts/fetch-review-context.py --pr https://github.com/OWNER/REPO/pull/123
  python scripts/fetch-review-context.py --pr <url> --until-stable --snapshot-only
  python scripts/fetch-review-context.py --object <node-id>

`--until-stable` fetches again until two consecutive feedback snapshots match
and exits 3 when they still differ after `--attempts` fetches. `--object`
reads one conversation comment, review, or review comment by its node ID and
fails unless GitHub returns that same ID.

Exit status: 0 on success, 1 when GitHub cannot be read or an object does not
match, 2 on invalid arguments, 3 when the feedback changed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

# The skill carries a generated copy of the canonical bounded runner.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_context_command_helpers import run_captured  # noqa: E402


PR_QUERY = """
query(
  $owner: String!,
  $repo: String!,
  $number: Int!,
  $commentsCursor: String,
  $reviewsCursor: String,
  $threadsCursor: String
) {
  viewer { login }
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      number
      url
      title
      state
      headRefName
      baseRefName
      headRefOid
      comments(first: 100, after: $commentsCursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          url
          body
          createdAt
          updatedAt
          author { login }
        }
      }
      reviews(first: 100, after: $reviewsCursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          url
          state
          body
          submittedAt
          author { login }
        }
      }
      reviewThreads(first: 100, after: $threadsCursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          isResolved
          isOutdated
          path
          line
          diffSide
          startLine
          startDiffSide
          originalLine
          originalStartLine
          resolvedBy { login }
          comments(first: 100) {
            pageInfo { hasNextPage endCursor }
            nodes {
              id
              url
              body
              createdAt
              updatedAt
              author { login }
              replyTo { id }
            }
          }
        }
      }
    }
  }
}
"""

THREAD_COMMENTS_QUERY = """
query($threadId: ID!, $cursor: String) {
  node(id: $threadId) {
    ... on PullRequestReviewThread {
      comments(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          url
          body
          createdAt
          updatedAt
          author { login }
          replyTo { id }
        }
      }
    }
  }
}
"""

OBJECT_QUERY = """
query($id: ID!) {
  node(id: $id) {
    __typename
    id
    ... on IssueComment {
      url
      body
      createdAt
      updatedAt
      author { login }
    }
    ... on PullRequestReview {
      url
      body
      state
      submittedAt
      createdAt
      updatedAt
      author { login }
    }
    ... on PullRequestReviewComment {
      url
      body
      createdAt
      updatedAt
      path
      line
      originalLine
      author { login }
      replyTo { id }
    }
  }
}
"""

OBJECT_TYPES = ("IssueComment", "PullRequestReview", "PullRequestReviewComment")
PULL_REQUEST_URL = re.compile(r"https://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)(?:[/?#]\S*)?")


class GitHubCliError(RuntimeError):
    """Raised when a GitHub CLI command cannot complete."""


def run(command: list[str]) -> str:
    try:
        result = run_captured(
            command, capture_output=True, encoding="utf-8", errors="replace", check=False, timeout=120
        )
    except subprocess.TimeoutExpired as error:
        raise GitHubCliError(f"GitHub CLI command timed out after {error.timeout} seconds") from error
    if result.returncode == 0:
        return result.stdout

    stderr = result.stderr.strip()
    lower = stderr.lower()
    if "rate limit" in lower:
        reason = "GitHub API rate limit reached"
    elif "authentication" in lower or "not logged" in lower or "auth login" in lower:
        reason = "GitHub CLI authentication failed; run `gh auth login`"
    elif "resource not accessible" in lower or "permission" in lower or "forbidden" in lower:
        reason = "GitHub GraphQL permission denied"
    else:
        reason = "GitHub CLI command failed"

    raise GitHubCliError(f"{reason}: {' '.join(command)}\n{stderr}")


def run_json(command: list[str]) -> dict[str, Any]:
    output = run(command)
    try:
        payload = json.loads(output)
    except json.JSONDecodeError as error:
        raise GitHubCliError(f"GitHub CLI returned invalid JSON: {error}\n{output}") from error
    if payload.get("errors"):
        raise GitHubCliError(f"GitHub GraphQL errors:\n{json.dumps(payload['errors'], indent=2)}")
    return payload


def _actor_login(value: Any) -> str | None:
    if isinstance(value, dict):
        login = value.get("login")
        return str(login) if login is not None else None
    return None


def _body_hash(value: Any) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def _stable_comment(comment: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": comment.get("id"),
        "url": comment.get("url"),
        "author": _actor_login(comment.get("author")),
        "createdAt": comment.get("createdAt"),
        "updatedAt": comment.get("updatedAt"),
        "replyTo": (comment.get("replyTo") or {}).get("id"),
        "bodySha256": _body_hash(comment.get("body")),
    }


def _stable_review(review: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": review.get("id"),
        "url": review.get("url"),
        "author": _actor_login(review.get("author")),
        "state": review.get("state"),
        "submittedAt": review.get("submittedAt"),
        "bodySha256": _body_hash(review.get("body")),
    }


def _stable_thread(thread: dict[str, Any]) -> dict[str, Any]:
    comments = [
        _stable_comment(comment)
        for comment in (thread.get("comments") or {}).get("nodes", [])
    ]
    comments.sort(key=lambda item: (str(item.get("id") or ""), str(item.get("url") or "")))
    return {
        "id": thread.get("id"),
        "isResolved": thread.get("isResolved"),
        "isOutdated": thread.get("isOutdated"),
        "path": thread.get("path"),
        "line": thread.get("line"),
        "diffSide": thread.get("diffSide"),
        "startLine": thread.get("startLine"),
        "startDiffSide": thread.get("startDiffSide"),
        "originalLine": thread.get("originalLine"),
        "originalStartLine": thread.get("originalStartLine"),
        "resolvedBy": _actor_login(thread.get("resolvedBy")),
        "comments": comments,
    }


def _latest_item(items: list[dict[str, Any]], *timestamp_fields: str) -> dict[str, Any] | None:
    if not items:
        return None

    def timestamp(item: dict[str, Any]) -> str:
        for field in timestamp_fields:
            value = item.get(field)
            if value:
                return str(value)
        return ""

    item = max(items, key=lambda value: (timestamp(value), str(value.get("id") or "")))
    return {
        key: item.get(key)
        for key in ("id", "url", "createdAt", "updatedAt", "submittedAt")
        if item.get(key) is not None
    }


def build_feedback_snapshot(context: dict[str, Any]) -> dict[str, Any]:
    conversation_comments = [
        _stable_comment(comment) for comment in context.get("conversation_comments", [])
    ]
    conversation_comments.sort(
        key=lambda item: (str(item.get("id") or ""), str(item.get("url") or ""))
    )

    reviews = [_stable_review(review) for review in context.get("reviews", [])]
    reviews.sort(key=lambda item: (str(item.get("id") or ""), str(item.get("url") or "")))

    review_threads = [
        _stable_thread(thread) for thread in context.get("review_threads", [])
    ]
    review_threads.sort(key=lambda item: str(item.get("id") or ""))

    thread_comments = [
        comment
        for thread in review_threads
        for comment in thread.get("comments", [])
    ]

    evidence = {
        "conversation_comments": conversation_comments,
        "reviews": reviews,
        "review_threads": review_threads,
    }
    canonical = json.dumps(
        evidence,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    pull_request = context.get("pull_request") or {}
    return {
        "schema_version": 1,
        "head_sha": pull_request.get("head_sha"),
        "feedback_fingerprint": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "counts": {
            "conversation_comments": len(conversation_comments),
            "reviews": len(reviews),
            "review_threads": len(review_threads),
            "review_thread_comments": len(thread_comments),
        },
        "latest": {
            "conversation_comment": _latest_item(
                conversation_comments, "updatedAt", "createdAt"
            ),
            "review": _latest_item(reviews, "submittedAt"),
            "review_thread_comment": _latest_item(
                thread_comments, "updatedAt", "createdAt"
            ),
        },
    }


def write_snapshot(path: str, snapshot: dict[str, Any]) -> None:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def load_snapshot(path: str) -> dict[str, Any]:
    source = Path(path).expanduser().resolve()
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or "feedback_fingerprint" not in payload:
        raise ValueError(f"Invalid feedback snapshot: {source}")
    return payload


def compare_feedback_snapshots(
    baseline: dict[str, Any],
    current: dict[str, Any],
) -> dict[str, Any]:
    return {
        "stable": baseline.get("feedback_fingerprint")
        == current.get("feedback_fingerprint"),
        "head_changed": baseline.get("head_sha") != current.get("head_sha"),
        "baseline": baseline,
        "current": current,
    }


def ensure_authenticated() -> None:
    run(["gh", "auth", "status"])


def graphql(query: str, variables: dict[str, str | int | None]) -> dict[str, Any]:
    command = ["gh", "api", "graphql", "-f", f"query={query}"]
    for key, value in variables.items():
        if value is not None:
            # `-F` would read a string starting with `@` as a file and turn a numeric string into a number.
            command.extend(["-F" if isinstance(value, int) else "-f", f"{key}={value}"])
    return run_json(command)


def resolve_current_pr() -> tuple[str, str, int]:
    payload = run_json(["gh", "pr", "view", "--json", "number,url"])
    url = payload["url"].rstrip("/")
    parts = url.split("/")
    if len(parts) < 7 or parts[-2] != "pull":
        raise GitHubCliError(f"Cannot parse repository from pull request URL: {url}")
    owner = parts[-4]
    repo = parts[-3]
    return owner, repo, int(payload["number"])


def parse_repo(value: str) -> tuple[str, str]:
    parts = value.split("/", 1)
    if len(parts) != 2 or not all(parts):
        raise ValueError("--repo must use OWNER/REPO format")
    return parts[0], parts[1]


def resolve_target(repo: str | None, pr: str | None) -> tuple[str, str, int] | None:
    """Return the owner, repository, and number that `--repo` and `--pr` name.

    `--pr` is a number, which needs `--repo`, or a pull-request URL, which
    names its repository; a `--repo` that names another repository is an
    error. Neither option means the current branch's pull request (None).
    """
    if pr is None:
        if repo:
            raise ValueError("--repo needs --pr")
        return None
    match = PULL_REQUEST_URL.fullmatch(pr.strip())
    if match:
        owner, name, number = match[1], match[2], int(match[3])
        if repo and repo.lower() != f"{owner}/{name}".lower():
            raise ValueError(f"--repo {repo} does not match the pull-request URL")
        return owner, name, number
    if not pr.strip().isdigit():
        raise ValueError("--pr must be a pull-request number or URL")
    if not repo:
        raise ValueError("--pr with a number needs --repo")
    owner, name = parse_repo(repo)
    return owner, name, int(pr.strip())


def fetch_object(node_id: str) -> dict[str, Any]:
    """Read one comment, review, or review comment and verify its identity."""
    payload = graphql(OBJECT_QUERY, {"id": node_id})
    node = (payload.get("data") or {}).get("node")
    if node is None:
        raise GitHubCliError(f"No GitHub object has the ID {node_id}")
    if node.get("__typename") not in OBJECT_TYPES:
        raise GitHubCliError(f"{node_id} is a {node.get('__typename')}, not a comment or review")
    if node.get("id") != node_id:
        raise GitHubCliError(f"GitHub returned {node.get('id')} for {node_id}")
    result = {
        "type": node["__typename"],
        "id": node["id"],
        "url": node.get("url"),
        "author": _actor_login(node.get("author")),
    }
    for field in ("state", "path", "line", "originalLine", "createdAt", "updatedAt", "submittedAt"):
        if field in node:
            result[field] = node[field]
    if "replyTo" in node:
        result["replyTo"] = (node.get("replyTo") or {}).get("id")
    result["body"] = node.get("body")
    return result


def fetch_until_stable(
    owner: str, repo: str, number: int, attempts: int, interval: float
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fetch until two consecutive feedback snapshots match, at most `attempts` times."""
    result = fetch_review_context(owner, repo, number)
    snapshot = build_feedback_snapshot(result)
    for attempt in range(2, attempts + 1):
        if interval:
            time.sleep(interval)
        current = fetch_review_context(owner, repo, number)
        current_snapshot = build_feedback_snapshot(current)
        stable = current_snapshot["feedback_fingerprint"] == snapshot["feedback_fingerprint"]
        result, snapshot = current, current_snapshot
        if stable:
            return result, {"stable": True, "attempts": attempt}
    return result, {"stable": False, "attempts": attempts}


def fetch_remaining_thread_comments(thread: dict[str, Any]) -> None:
    comments = thread["comments"]
    page_info = comments["pageInfo"]
    cursor = page_info["endCursor"] if page_info["hasNextPage"] else None

    while cursor:
        payload = graphql(
            THREAD_COMMENTS_QUERY,
            {"threadId": thread["id"], "cursor": cursor},
        )
        page = payload["data"]["node"]["comments"]
        comments["nodes"].extend(page.get("nodes") or [])
        cursor = page["pageInfo"]["endCursor"] if page["pageInfo"]["hasNextPage"] else None

    comments.pop("pageInfo", None)


def fetch_review_context(owner: str, repo: str, number: int) -> dict[str, Any]:
    conversation_comments: list[dict[str, Any]] = []
    reviews: list[dict[str, Any]] = []
    review_threads: list[dict[str, Any]] = []
    comments_cursor: str | None = None
    reviews_cursor: str | None = None
    threads_cursor: str | None = None
    comments_done = False
    reviews_done = False
    threads_done = False
    pr_meta: dict[str, Any] | None = None

    while not (comments_done and reviews_done and threads_done):
        payload = graphql(
            PR_QUERY,
            {
                "owner": owner,
                "repo": repo,
                "number": number,
                "commentsCursor": comments_cursor,
                "reviewsCursor": reviews_cursor,
                "threadsCursor": threads_cursor,
            },
        )
        repository = payload.get("data", {}).get("repository")
        pr = repository.get("pullRequest") if repository else None
        if pr is None:
            raise GitHubCliError(f"Pull request not found: {owner}/{repo}#{number}")

        if pr_meta is None:
            pr_meta = {
                "owner": owner,
                "repo": repo,
                "number": pr["number"],
                "url": pr["url"],
                "title": pr["title"],
                "state": pr["state"],
                "head_ref": pr["headRefName"],
                "base_ref": pr["baseRefName"],
                "head_sha": pr["headRefOid"],
                "viewer": ((payload.get("data") or {}).get("viewer") or {}).get("login"),
            }

        if not comments_done:
            comments_page = pr["comments"]
            conversation_comments.extend(comments_page.get("nodes") or [])
            comments_done = not comments_page["pageInfo"]["hasNextPage"]
            comments_cursor = (
                comments_page["pageInfo"]["endCursor"] if not comments_done else None
            )

        if not reviews_done:
            reviews_page = pr["reviews"]
            reviews.extend(reviews_page.get("nodes") or [])
            reviews_done = not reviews_page["pageInfo"]["hasNextPage"]
            reviews_cursor = reviews_page["pageInfo"]["endCursor"] if not reviews_done else None

        if not threads_done:
            threads_page = pr["reviewThreads"]
            review_threads.extend(threads_page.get("nodes") or [])
            threads_done = not threads_page["pageInfo"]["hasNextPage"]
            threads_cursor = threads_page["pageInfo"]["endCursor"] if not threads_done else None

    for thread in review_threads:
        fetch_remaining_thread_comments(thread)

    assert pr_meta is not None
    return {
        "pull_request": pr_meta,
        "conversation_comments": conversation_comments,
        "reviews": reviews,
        "review_threads": review_threads,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--repo", help="Repository in OWNER/REPO format")
    parser.add_argument("--pr", help="Pull request number, or its URL")
    parser.add_argument("--compact", action="store_true", help="Emit compact JSON")
    parser.add_argument(
        "--snapshot-only",
        action="store_true",
        help="Emit only the compact feedback snapshot",
    )
    parser.add_argument(
        "--snapshot-out",
        help="Write the feedback snapshot to this path",
    )
    parser.add_argument(
        "--verify-snapshot",
        help="Compare current feedback with a saved snapshot; exit 3 when it changed",
    )
    parser.add_argument(
        "--until-stable",
        action="store_true",
        help="Fetch again until two consecutive snapshots match; exit 3 when they never do",
    )
    parser.add_argument(
        "--attempts", type=int, default=3, help="Most fetches for --until-stable (default 3)"
    )
    parser.add_argument(
        "--interval", type=float, default=0.0, help="Seconds between --until-stable fetches"
    )
    parser.add_argument(
        "--object", metavar="NODE_ID", help="Read one comment, review, or review comment"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.attempts < 2 or args.interval < 0:
        print("--attempts must be at least 2 and --interval not negative", file=sys.stderr)
        return 2
    if args.object and any(
        (args.repo, args.pr, args.snapshot_only, args.snapshot_out, args.verify_snapshot, args.until_stable)
    ):
        print("--object takes no option other than --compact", file=sys.stderr)
        return 2

    if args.snapshot_out and args.verify_snapshot:
        output_path = Path(args.snapshot_out).expanduser().resolve()
        baseline_path = Path(args.verify_snapshot).expanduser().resolve()
        if output_path == baseline_path:
            print(
                "--snapshot-out and --verify-snapshot must use different paths",
                file=sys.stderr,
            )
            return 2

    try:
        target = resolve_target(args.repo, args.pr)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2

    indent = None if args.compact else 2
    stability: dict[str, Any] | None = None
    try:
        ensure_authenticated()
        if args.object:
            print(json.dumps(fetch_object(args.object), indent=indent, sort_keys=False))
            return 0
        owner, repo, number = target or resolve_current_pr()
        if args.until_stable:
            result, stability = fetch_until_stable(owner, repo, number, args.attempts, args.interval)
        else:
            result = fetch_review_context(owner, repo, number)
        snapshot = build_feedback_snapshot(result)
        result["feedback_snapshot"] = snapshot
        if stability is not None:
            result["stability"] = stability

        if args.snapshot_out:
            write_snapshot(args.snapshot_out, snapshot)

        if args.verify_snapshot:
            baseline = load_snapshot(args.verify_snapshot)
            comparison = compare_feedback_snapshots(baseline, snapshot)
            if stability is not None:
                comparison["stability"] = stability
            print(json.dumps(comparison, indent=2, sort_keys=False))
            unchanged = comparison["stable"] and not comparison["head_changed"]
            return 0 if unchanged and (stability or {"stable": True})["stable"] else 3
    except (
        GitHubCliError,
        ValueError,
        KeyError,
        TypeError,
        OSError,
        json.JSONDecodeError,
    ) as error:
        print(str(error), file=sys.stderr)
        return 1

    payload = snapshot if args.snapshot_only else result
    if args.snapshot_only and stability is not None:
        payload = {**snapshot, "stability": stability}
    print(json.dumps(payload, indent=indent, sort_keys=False))
    return 0 if stability is None or stability["stable"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
