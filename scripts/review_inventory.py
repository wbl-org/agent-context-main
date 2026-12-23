#!/usr/bin/env python3
"""Count the raw AI review entries of one pull request.

`review-follow-up` reports `AI review entries: <raw>` before it deduplicates
feedback: the substantive Claude, ChatGPT, Codex, and GitHub Copilot entries on
every review surface. This script reads the JSON that the review-follow-up
`fetch-review-context.py` prints and keeps one entry per GitHub object among the
conversation comments, submitted reviews, and review-thread comments.

An entry's reviewer comes from its author login, compared without case and
without a `[bot]` suffix:

- `claude` is Claude, `chatgpt-codex-connector` is Codex, and
  `copilot-pull-request-reviewer` is Copilot;
- `--alias LOGIN=REVIEWER` adds a login, where REVIEWER is Claude, ChatGPT,
  Codex, or Copilot;
- a body that starts with `<!-- chatgpt-advisory-review -->` is ChatGPT only
  when its author is the account that fetched the context (its
  `pull_request.viewer`, the account `pr-reviewer` posts advisory comments
  from) or a `--alias LOGIN=ChatGPT` login;
- any other login, even one that names a product such as `codex-bot`, is
  `other-author`: logins are never matched by substring.

Excluded objects are counted by reason:
- `duplicate`: an ID already listed;
- `excluded`: an ID passed with `--exclude`, for an entry the agent read as
  administrative only;
- `empty`: a blank body, such as an empty review container;
- `trigger`: a review request such as `@claude Review this PR.`, whose words
  after the mention all belong to a short review-request vocabulary;
- `other-author`: a human or another tool.

Whether an AI entry is substantive stays the agent's call; `--exclude` removes
one, and an `--exclude` value that names no object is listed under
`unusedExcludes`. The output lists the IDs, URLs, and authors of the entries
and, under `excludedEntries`, of each excluded object with its reason, never
bodies.

Usage:
  python scripts/review_inventory.py --context review-context.json
  python scripts/review_inventory.py --context review-context.json --exclude IC_1 --alias my-claude=Claude

Exit status: 0 when counted, 2 when the context cannot be read or an argument
is invalid.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REVIEWERS = ("Claude", "ChatGPT", "Codex", "Copilot")
LOGINS = {
    "claude": "Claude",
    "chatgpt-codex-connector": "Codex",
    "copilot-pull-request-reviewer": "Copilot",
}
CHATGPT_MARKER = "<!-- chatgpt-advisory-review -->"
MENTION = re.compile(r"@(?:claude|codex|copilot|chatgpt|coderabbitai)\b", re.IGNORECASE)
REQUEST_WORDS = frozenset({"review", "re-review", "rereview", "check", "look"})
TRIGGER_WORDS = REQUEST_WORDS | {
    "please", "full", "this", "the", "pr", "pull", "request", "again", "do", "a", "an", "of", "code", "changes", "new", "another", "now",
}
# Any script's letters and digits make a word, so a request in another language is feedback, never a bare mention.
WORD = re.compile(r"[^\W_]+(?:-[^\W_]+)*")
REASONS = ("duplicate", "excluded", "empty", "trigger", "other-author")
SURFACES = (
    ("conversation_comments", "conversation-comment"),
    ("reviews", "review"),
)


class InventoryError(ValueError):
    """The review context cannot be read."""


def login_of(item: dict) -> str | None:
    author = item.get("author")
    login = author.get("login") if isinstance(author, dict) else None
    return str(login) if login else None


def normalized(login: str | None) -> str:
    login = (login or "").strip().lower()
    return login[: -len("[bot]")] if login.endswith("[bot]") else login


def is_trigger(body: str) -> bool:
    """A review request such as `@claude Review this PR.`, with nothing else.

    The body starts with a reviewer mention, and every other word belongs to a
    short review-request vocabulary that includes `review`, `check`, or `look`;
    a bare mention also counts. Any other word, such as a path, a line, or a
    fix, makes the body feedback.
    """
    text = body.strip()
    if not MENTION.match(text):
        return False
    words = WORD.findall(MENTION.sub(" ", text).lower())
    return all(word in TRIGGER_WORDS for word in words) and (not words or any(word in REQUEST_WORDS for word in words))


def reviewer_of(item: dict, aliases: dict[str, str], viewer: str = "") -> str | None:
    body = str(item.get("body") or "")
    login = normalized(login_of(item))
    if body.lstrip().startswith(CHATGPT_MARKER) and login and (login == viewer or aliases.get(login) == "ChatGPT"):
        return "ChatGPT"
    return aliases.get(login) or LOGINS.get(login)


def objects(context: dict):
    """Yield (surface, object) for every object on the three review surfaces."""
    if not isinstance(context, dict) or not isinstance(context.get("pull_request"), dict):
        raise InventoryError("the context has no pull_request; pass the JSON that fetch-review-context.py prints")
    for key, surface in SURFACES:
        items = context.get(key)
        if not isinstance(items, list):
            raise InventoryError(f"the context has no {key} list")
        for item in items:
            yield surface, item
    threads = context.get("review_threads")
    if not isinstance(threads, list):
        raise InventoryError("the context has no review_threads list")
    for thread in threads:
        comments = thread.get("comments") if isinstance(thread, dict) else None
        nodes = comments.get("nodes") if isinstance(comments, dict) else None
        if not isinstance(nodes, list):
            raise InventoryError(f"review thread {thread.get('id') if isinstance(thread, dict) else thread!r} has no comments list")
        for item in nodes:
            yield "review-thread-comment", item


def inventory(context: dict, exclude: set[str] = frozenset(), aliases: dict[str, str] | None = None) -> dict:
    """Return the raw AI review entries of `context`, with the excluded objects counted by reason."""
    aliases = {normalized(login): reviewer for login, reviewer in (aliases or {}).items()}
    pull_request = context.get("pull_request") if isinstance(context, dict) else None
    viewer = normalized(pull_request.get("viewer")) if isinstance(pull_request, dict) else ""
    entries, excluded_entries, seen, used = [], [], set(), set()
    excluded = dict.fromkeys(REASONS, 0)
    for surface, item in objects(context):
        if not isinstance(item, dict):
            raise InventoryError(f"a {surface} is not an object")
        key = item.get("id") or item.get("url")
        if not key:
            raise InventoryError(f"a {surface} has neither an ID nor a URL")
        body = str(item.get("body") or "")
        named = exclude & {item.get("id"), item.get("url")}
        used |= named
        if key in seen:
            reason = "duplicate"
        elif named:
            reason = "excluded"
        elif not body.strip():
            reason = "empty"
        elif is_trigger(body):
            reason = "trigger"
        else:
            reason = None
        seen.add(key)
        reviewer = None if reason else reviewer_of(item, aliases, viewer)
        entry = {"id": item.get("id"), "url": item.get("url"), "surface": surface, "author": login_of(item)}
        if reason or reviewer is None:
            excluded[reason or "other-author"] += 1
            excluded_entries.append({**entry, "reason": reason or "other-author"})
            continue
        entries.append({**entry, "reviewer": reviewer})
    by_reviewer = {name: sum(entry["reviewer"] == name for entry in entries) for name in REVIEWERS}
    pull_request = context["pull_request"]
    return {
        "pullRequest": {"url": pull_request.get("url"), "headSha": pull_request.get("head_sha")},
        "total": len(entries),
        "byReviewer": by_reviewer,
        "excluded": excluded,
        "unusedExcludes": sorted(exclude - used),
        "entries": entries,
        "excludedEntries": excluded_entries,
        "text": summary(len(entries), by_reviewer),
    }


def summary(total: int, by_reviewer: dict[str, int]) -> str:
    """Return `AI review entries: N (Claude a · …)`, leaving out zero subtotals."""
    parts = [f"{name} {count}" for name, count in by_reviewer.items() if count]
    return f"AI review entries: {total}" + (f" ({' · '.join(parts)})" if parts else "")


def alias_argument(value: str) -> tuple[str, str]:
    login, separator, reviewer = value.partition("=")
    match = [name for name in REVIEWERS if name.lower() == reviewer.strip().lower()]
    if not separator or not login.strip() or not match:
        raise argparse.ArgumentTypeError(f"expected LOGIN=REVIEWER with REVIEWER one of {', '.join(REVIEWERS)}")
    return login.strip(), match[0]


def load_json(path: str) -> object:
    try:
        return json.loads(Path(path).read_bytes().decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InventoryError(f"cannot read {path}: {error}") from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--context", required=True, help="JSON printed by fetch-review-context.py")
    parser.add_argument("--exclude", action="append", default=[], metavar="ID", help="Object ID or URL to leave out; repeatable")
    parser.add_argument("--alias", action="append", default=[], type=alias_argument, metavar="LOGIN=REVIEWER", help="Attribute a login to a reviewer; repeatable")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = inventory(load_json(args.context), set(args.exclude), dict(args.alias))
    except InventoryError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
