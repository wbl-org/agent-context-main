#!/usr/bin/env python3
"""Validate, count, and seed a review feedback ledger.

A feedback ledger has the shape of `templates/development/feedback-ledger.json`
and lists the deduplicated review requirements of one target. Its items use one
status vocabulary, and each status counts one way:

| Classification      | Status                                      | Counted as     |
|---------------------|---------------------------------------------|----------------|
| Resolved            | `verified`                                  | resolved       |
| Still open          | `open`, or `outdated-but-applicable`        | unresolved     |
| Partially resolved  | `partially-resolved`                        | unresolved     |
| Needs clarification | `needs-clarification`                       | unresolved     |
| Blocked             | `blocked`                                   | unresolved     |
| Invalid or outdated | `not-applicable`                            | not applicable |
| Duplicate           | `duplicate`                                 | excluded       |

`implemented` (the fix exists) and `resolved-by-reviewer` (the reviewer
resolved the thread) are transitional: the current code is not verified yet,
so they cannot be counted. An item of `informational` severity is excluded.

Commands:
- `validate LEDGER [--draft]` checks the template's fields, unique IDs, the
  status and severity vocabularies, full 40-character head SHAs, ISO-8601
  timestamps, and related items that exist; a `duplicate` must name an item
  that is not itself a duplicate. `--draft` also accepts the empty
  `requirement`, `severity`, `status`, `statusReason`, and `lastVerifiedHead`
  of items, and the empty `snapshotId` and `lastUpdatedRunId` of the ledger,
  that `seed` leaves.
- `counts LEDGER [--inventory FILE]` prints the review-follow-up line
  (`AI review entries: … · feedback: resolved N · unresolved M`, with the raw
  count from a `review_inventory.py` report) and the pr-reviewer line
  (`**Review threads**: N resolved - M unresolved - K not applicable`).
- `seed --context FILE [--ledger FILE] [--run-id ID] [--output FILE]` adds a
  draft item for each unresolved review thread and each non-empty comment or
  review body of a `fetch-review-context.py` report that the ledger does not
  already hold by ID or source URL. It skips review requests that
  `review_inventory.py` classifies as triggers, and names them under
  `skippedTriggers` (on stderr without `--output`). Existing items are kept
  unchanged; the agent fills in the drafts.

Exit status: 0 when valid; 1 when the ledger has errors, or `counts` finds a
transitional item; 2 when a file cannot be read or an argument is invalid.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from review_inventory import is_trigger

RESOLVED = ("verified",)
UNRESOLVED = ("open", "outdated-but-applicable", "partially-resolved", "needs-clarification", "blocked")
NOT_APPLICABLE = ("not-applicable",)
DUPLICATE = "duplicate"
TRANSITIONAL = ("implemented", "resolved-by-reviewer")
STATUSES = (*RESOLVED, *UNRESOLVED, *NOT_APPLICABLE, DUPLICATE, *TRANSITIONAL)
SEVERITIES = ("blocking", "non-blocking", "question", "informational")
FIELDS = (
    "id",
    "source",
    "sourceUrl",
    "requirement",
    "severity",
    "status",
    "path",
    "symbol",
    "firstSeenHead",
    "lastVerifiedHead",
    "sourceUpdatedAt",
    "relatedCommits",
    "validationEvidence",
    "relatedItems",
    "statusReason",
)
DRAFT_FIELDS = ("requirement", "severity", "status", "statusReason", "lastVerifiedHead")
TEXT_FIELDS = ("requirement", "statusReason")
LIST_FIELDS = ("relatedCommits", "validationEvidence", "relatedItems")
COMMIT = re.compile(r"[0-9a-f]{40}")


class LedgerError(ValueError):
    """A file cannot be read or has the wrong shape."""


def error(item: str | None, field: str | None, message: str) -> dict:
    result = {"message": message}
    if item is not None:
        result["item"] = item
    if field is not None:
        result["field"] = field
    return result


def _timestamp(value: str) -> bool:
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return "T" in value


def check_item(item: dict, index: int, draft: bool) -> list[dict]:
    """Return the errors of one item, other than those that depend on the other items."""
    name = item.get("id") if isinstance(item.get("id"), str) and item.get("id") else f"#{index + 1}"
    errors = [error(name, field, "is missing") for field in FIELDS if field not in item]

    def present(field: str) -> bool:
        return field in item and not (draft and field in DRAFT_FIELDS and item[field] is None)

    if not isinstance(item.get("id"), str) or not item.get("id", "").strip():
        errors.append(error(name, "id", "is not a non-empty string"))
    if not isinstance(item.get("source"), str) or not item.get("source", "").strip():
        errors.append(error(name, "source", "is not a non-empty string"))
    for field in TEXT_FIELDS:
        if present(field) and (not isinstance(item[field], str) or not item[field].strip()):
            errors.append(error(name, field, "is not a non-empty string"))
    if present("severity") and item["severity"] not in SEVERITIES:
        errors.append(error(name, "severity", f"is not one of {', '.join(SEVERITIES)}"))
    if present("status") and item["status"] not in STATUSES:
        errors.append(error(name, "status", f"is not one of {', '.join(STATUSES)}"))
    for field in ("firstSeenHead", "lastVerifiedHead"):
        if present(field) and not (isinstance(item[field], str) and COMMIT.fullmatch(item[field])):
            errors.append(error(name, field, "is not a full 40-character commit SHA"))
    if item.get("sourceUrl") is not None and not (isinstance(item["sourceUrl"], str) and item["sourceUrl"].startswith("https://")):
        errors.append(error(name, "sourceUrl", "is neither null nor an https URL"))
    for field in ("path", "symbol"):
        if item.get(field) is not None and not isinstance(item[field], str):
            errors.append(error(name, field, "is neither null nor a string"))
    if item.get("sourceUpdatedAt") is not None and not (isinstance(item["sourceUpdatedAt"], str) and _timestamp(item["sourceUpdatedAt"])):
        errors.append(error(name, "sourceUpdatedAt", "is neither null nor an ISO-8601 timestamp"))
    for field in LIST_FIELDS:
        if field in item and not (isinstance(item[field], list) and all(isinstance(value, str) and value for value in item[field])):
            errors.append(error(name, field, "is not a list of non-empty strings"))
    return errors


def validate_ledger(ledger: object, draft: bool = False) -> list[dict]:
    """Return every error of `ledger`; an empty list means it is valid."""
    if not isinstance(ledger, dict):
        return [error(None, None, "the ledger is not a JSON object")]
    errors = []
    if ledger.get("schemaVersion") != 1:
        errors.append(error(None, "schemaVersion", "is not 1"))
    for field in ("snapshotId", "lastUpdatedRunId"):
        value = ledger.get(field)
        if not (isinstance(value, str) and value.strip()) and not (draft and value is None):
            errors.append(error(None, field, "is not a non-empty string"))
    items = ledger.get("items")
    if not isinstance(items, list):
        return errors + [error(None, "items", "is not a list")]
    by_id: dict[str, dict] = {}
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            errors.append(error(f"#{index + 1}", None, "is not an object"))
            continue
        errors += check_item(item, index, draft)
        identifier = item.get("id")
        if isinstance(identifier, str) and identifier:
            if identifier in by_id:
                errors.append(error(identifier, "id", "is repeated"))
            by_id.setdefault(identifier, item)
    for identifier, item in by_id.items():
        related = [value for value in item.get("relatedItems") if isinstance(value, str)] if isinstance(item.get("relatedItems"), list) else []
        for other in related:
            if other not in by_id:
                errors.append(error(identifier, "relatedItems", f"names {other}, which is not in the ledger"))
            elif other == identifier:
                errors.append(error(identifier, "relatedItems", "names the item itself"))
        if item.get("status") == DUPLICATE and not any(
            other in by_id and other != identifier and by_id[other].get("status") != DUPLICATE for other in related
        ):
            errors.append(error(identifier, "relatedItems", "a duplicate must name the item that survives, which is not a duplicate"))
    return errors


def counts(ledger: dict) -> dict:
    """Return the resolved, unresolved, and not-applicable totals and the transitional items."""
    totals = {"resolved": 0, "unresolved": 0, "notApplicable": 0}
    excluded = {"duplicate": 0, "informational": 0}
    transitional = []
    for item in ledger["items"]:
        status = item["status"]
        if status == DUPLICATE:
            excluded["duplicate"] += 1
        elif item["severity"] == "informational":
            excluded["informational"] += 1
        elif status in TRANSITIONAL:
            transitional.append({"item": item["id"], "status": status})
        elif status in RESOLVED:
            totals["resolved"] += 1
        elif status in UNRESOLVED:
            totals["unresolved"] += 1
        else:
            totals["notApplicable"] += 1
    return {"counts": totals, "excluded": excluded, "transitional": transitional}


def count_lines(totals: dict, inventory: dict | None) -> dict:
    feedback = f"feedback: resolved {totals['resolved']} · unresolved {totals['unresolved']}"
    return {
        "reviewFollowUp": f"{inventory['text']} · {feedback}" if inventory else feedback,
        "prReviewer": (
            f"**Review threads**: {totals['resolved']} resolved - {totals['unresolved']} unresolved"
            f" - {totals['notApplicable']} not applicable"
        ),
    }


def _latest(values: list) -> str | None:
    stamps = [value for value in values if isinstance(value, str) and value]
    return max(stamps) if stamps else None


def feedback_sources(context: object) -> tuple[list[dict], list[str]]:
    """Return the draft source fields of each unresolved thread and each non-empty body of `context`, and the skipped triggers."""
    if not isinstance(context, dict) or not isinstance(context.get("pull_request"), dict):
        raise LedgerError("the context has no pull_request; pass the JSON that fetch-review-context.py prints")
    sources, triggers = [], []
    for key, source, stamp in (
        ("conversation_comments", "github-conversation-comment", ("updatedAt", "createdAt")),
        ("reviews", "github-review", ("submittedAt",)),
    ):
        items = context.get(key)
        if not isinstance(items, list):
            raise LedgerError(f"the context has no {key} list")
        for item in items:
            if not isinstance(item, dict):
                raise LedgerError(f"an entry of {key} is not an object")
            body = str(item.get("body") or "")
            if not body.strip():
                continue
            if is_trigger(body):
                reference = item.get("id") or item.get("url")
                if not isinstance(reference, str):
                    raise LedgerError(f"a {source} review request has no ID or URL")
                triggers.append(reference)
                continue
            sources.append(
                {
                    "id": item.get("id"),
                    "source": source,
                    "sourceUrl": item.get("url"),
                    "path": None,
                    "sourceUpdatedAt": _latest([item.get(field) for field in stamp]),
                }
            )
    threads = context.get("review_threads")
    if not isinstance(threads, list):
        raise LedgerError("the context has no review_threads list")
    for thread in threads:
        if not isinstance(thread, dict):
            raise LedgerError("a review thread is not an object")
        if thread.get("isResolved"):
            continue
        comments = thread.get("comments")
        comments = comments.get("nodes") if isinstance(comments, dict) else None
        if not isinstance(comments, list) or not all(isinstance(comment, dict) for comment in comments):
            raise LedgerError(f"review thread {thread.get('id')} has no list of comment objects")
        sources.append(
            {
                "id": thread.get("id"),
                "source": "github-review-thread",
                "sourceUrl": comments[0].get("url") if comments else None,
                "path": thread.get("path"),
                "sourceUpdatedAt": _latest([comment.get("updatedAt") or comment.get("createdAt") for comment in comments]),
            }
        )
    missing = [source["source"] for source in sources if not source["id"]]
    if missing:
        raise LedgerError(f"a {missing[0]} has no ID")
    return sources, triggers


def seed(context: dict, ledger: dict | None = None, run_id: str | None = None) -> tuple[dict, list[str], list[str]]:
    """Return the ledger with a draft item for each new feedback source, the added IDs, and the skipped triggers."""
    ledger = json.loads(json.dumps(ledger)) if ledger else {"schemaVersion": 1, "snapshotId": None, "lastUpdatedRunId": None, "items": []}
    if not isinstance(ledger.get("items"), list):
        raise LedgerError("the ledger has no items list")
    known = {value for item in ledger["items"] if isinstance(item, dict) for value in (item.get("id"), item.get("sourceUrl")) if value}
    sources, triggers = feedback_sources(context)
    head = context["pull_request"].get("head_sha")
    added = []
    for source in sources:
        if source["id"] in known or (source["sourceUrl"] and source["sourceUrl"] in known):
            continue
        ledger["items"].append(
            {
                "id": source["id"],
                "source": source["source"],
                "sourceUrl": source["sourceUrl"],
                "requirement": None,
                "severity": None,
                "status": None,
                "path": source["path"],
                "symbol": None,
                "firstSeenHead": head,
                "lastVerifiedHead": None,
                "sourceUpdatedAt": source["sourceUpdatedAt"],
                "relatedCommits": [],
                "validationEvidence": [],
                "relatedItems": [],
                "statusReason": None,
            }
        )
        known.add(source["id"])
        added.append(source["id"])
    fingerprint = (context.get("feedback_snapshot") or {}).get("feedback_fingerprint")
    if fingerprint:
        ledger["snapshotId"] = fingerprint
    if run_id:
        ledger["lastUpdatedRunId"] = run_id
    return ledger, added, triggers


def load_json(path: str) -> object:
    try:
        return json.loads(Path(path).read_bytes().decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as problem:
        raise LedgerError(f"cannot read {path}: {problem}") from problem


def run_validate(args) -> tuple[dict, int]:
    errors = validate_ledger(load_json(args.ledger), args.draft)
    return {"ledger": args.ledger, "draft": args.draft, "errors": errors, "valid": not errors}, 0 if not errors else 1


def run_counts(args) -> tuple[dict, int]:
    ledger = load_json(args.ledger)
    errors = validate_ledger(ledger)
    if errors:
        return {"ledger": args.ledger, "errors": errors, "valid": False}, 1
    inventory = load_json(args.inventory) if args.inventory else None
    if inventory is not None and not (isinstance(inventory, dict) and isinstance(inventory.get("text"), str)):
        raise LedgerError(f"{args.inventory} is not a review_inventory.py report")
    report = {"ledger": args.ledger, **counts(ledger)}
    report["lines"] = count_lines(report["counts"], inventory)
    report["valid"] = not report["transitional"]
    return report, 0 if report["valid"] else 1


def run_seed(args) -> tuple[dict, int]:
    context = load_json(args.context)
    ledger = load_json(args.ledger) if args.ledger else None
    if ledger is not None and not isinstance(ledger, dict):
        raise LedgerError(f"{args.ledger} is not a ledger object")
    result, added, triggers = seed(context, ledger, args.run_id)
    if not args.output:
        if triggers:
            print(f"seed: skipped {len(triggers)} review request(s): {', '.join(triggers)}", file=sys.stderr)
        return result, 0
    try:
        Path(args.output).write_bytes((json.dumps(result, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    except OSError as problem:
        raise LedgerError(f"cannot write {args.output}: {problem}") from problem
    return {"output": args.output, "added": added, "skippedTriggers": triggers, "items": len(result["items"])}, 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate", help="Check a ledger")
    validate.add_argument("ledger")
    validate.add_argument("--draft", action="store_true", help="Accept the empty fields that seed leaves")
    validate.set_defaults(run=run_validate)
    count = commands.add_parser("counts", help="Print the feedback totals and report lines")
    count.add_argument("ledger")
    count.add_argument("--inventory", help="review_inventory.py report for the raw AI review count")
    count.set_defaults(run=run_counts)
    seeding = commands.add_parser("seed", help="Add draft items for new feedback")
    seeding.add_argument("--context", required=True, help="JSON printed by fetch-review-context.py")
    seeding.add_argument("--ledger", help="Existing ledger to extend")
    seeding.add_argument("--run-id", help="Run ID to record as lastUpdatedRunId")
    seeding.add_argument("--output", help="Write the ledger here and print a summary instead")
    seeding.set_defaults(run=run_seed)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report, status = args.run(args)
    except LedgerError as problem:
        print(str(problem), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
