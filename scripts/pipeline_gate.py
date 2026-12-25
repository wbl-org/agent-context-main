#!/usr/bin/env python3
"""Check that a mutation run record carries the evidence of every pipeline gate.

`dev_run.py publish` runs this check on each run record it publishes. A record
is in scope when its `repositoryStatus` is `repository-complete` and it lists
at least one commit in `commitsCreated`; any other record passes. In scope,
each gate needs its evidence:

- regression: a `validation` line naming `regression-finder` whose last verdict
  is `NONE` or `INCOMPLETE` (`FOUND` alone means an unfixed regression), or
  `regression-finder: exempt (<reason>)` for a change with no executable consumer;
- review: `sourceSnapshot.reviewIdentity` or a review `validation` line that
  approves, not one that requests changes or withholds the approval;
- tests: a `validation` line that reports a test or check run with a passing
  result (a pass word, `exit 0`, an all-passed count such as `9/9`, or no
  error) and no explicit failure (`FAIL`, `<n> failed`, `exit code <n>`,
  `status: failed` or `error`), inside a regression or review line a
  `;`-separated part that does so, or `tests: exempt (<reason>)`, which earlier
  records also write `tests: not applicable, <reason>`.

A `limitations` line `pipeline gate <regression|review|tests> waived: <reason>`
satisfies that gate and keeps the reason in the record.

Usage:
  python scripts/pipeline_gate.py <run-record> [<run-record> ...]

Exit status: 0 when every record passes, 1 when one misses a gate, 2 when a
record cannot be read.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

GATES = ("regression", "review", "tests")
REGRESSION_RE = re.compile(r"regression[- ]finder", re.IGNORECASE)
# A bare verdict counts only in capitals, so prose such as "none of the callers" is no verdict;
# after `REGRESSION:` the scoped (?i:) group accepts any case.
VERDICT_RE = re.compile(r"\b(?:NONE|INCOMPLETE|FOUND)\b|(?i:\bregression\s*:\s*(?:none|incomplete|found)\b)")
APPROVE_RE = re.compile(r"\bapprov(?:e|ed|al)\b", re.IGNORECASE)
NEGATED_APPROVAL_RE = re.compile(
    r"\b(?:not\s+|un|dis|no\s+longer\s+|no\s+|cannot\s+|can't\s+|can\s+not\s+|unable\s+to\s+|won't\s+|will\s+not\s+)approv\w*"
    r"|\bapprov\w*\s+(?:is\s+|was\s+|has\s+been\s+)?(?:not\s+(?:needed|required|given|granted)"
    r"|pending|withheld|withdrawn|revoked|rescinded|refused|denied|requested)\b"
    r"|\b(?:pending|awaiting)\s+approv\w*",
    re.IGNORECASE,
)
REQUEST_CHANGES_RE = re.compile(
    r"\b(?:request(?:s|ed)?[_ -]changes|changes[_ -](?:were\s+|was\s+)?requested)\b", re.IGNORECASE
)
# A word that places what follows it after what precedes it, as in "approved, then requested changes".
SEQUENCE_RE = re.compile(r"\b(?:then|later|afterwards?|subsequently|but)\b", re.IGNORECASE)
# A request for changes that the entry negates: "no changes requested", "REQUEST_CHANGES: none".
NO_REQUEST_BEFORE_RE = re.compile(
    r"(?:\b(?:no|zero|without)|(?<![\d.,-])\b0)\s+(?:(?:one|any|further|outstanding|open|more)\s+(?:or\s+)?){0,2}$",
    re.IGNORECASE,
)
NO_REQUEST_AFTER_RE = re.compile(r"\s*[:=]\s*(?:none|0)\b", re.IGNORECASE)
REVIEW_RE = re.compile(r"review|\bverdict\b", re.IGNORECASE)
NOT_RUN_RE = re.compile(
    r"\bnot[- ](?:run|executed)\b|\bno\s+tests?\s+(?:were\s+)?(?:run|executed)\b"
    r"|(?:^|[:=—-]\s*)(?:(?:pending|tbd|todo)\s*(?:\([^)]*\))?|exempt)\s*\.?\s*$"
    r"|\bexempt\s*\(\s*(?:<[^)]*|reason\s*)?\)"
    # A bare pending note that ends the entry, as in "tests: passed (pending)", leaves its result pending.
    r"|\(\s*(?:pending|tbd|todo)\s*\)\s*\.?\s*$",
    re.IGNORECASE,
)
TEST_RE = re.compile(
    r"\b(tests?|unittest|pytest|vitest|jest|playwright|e2e|tsc|typecheck|dotnet|npm|build|validate|lint|ruff|tsqlt"
    r"|implementation-tester|TP-\d+)\b|(?-i:\btest_\w+)|(?<!-)\bchecks?\b|_checks?\b",
    re.IGNORECASE,
)
PASSED_RE = re.compile(r"\b(pass|passed|ok|green|success|valid)\b", re.IGNORECASE)
# The result a test entry must state: a pass word that is not negated or counted as zero, a zero exit code, an
# all-passed count such as "9/9", or no error, failure or violation.
PASS_COUNT_OR_WORD = (
    r"(?<!\bnot )(?<!n't )(?<!\bnever )(?<!\b0 )(?<!\b0 tests )(?<!-)"
    r"\b(?:pass(?:ed|es|ing)?|ok|green|success(?:ful(?:ly)?)?|succeed(?:ed|s)?|valid"
    r"|(?<!:)clean(?=\s*(?:$|[.;,·()])))\b(?!\s*[:=]?\s*0(?:\.0+)?(?!\w|\.\d))"
    r"|\bpassed\s*[:=]?\s*[1-9]|(?<![\w./])[1-9]\d*\s+pass(?:ed|ing)?\b"
    r"|\b(?P<count>[1-9]\d*)/(?P=count)\b"
)
ZERO_EXIT = r"\bexit(?:s|ed)?(?:\s+with)?(?:[ _-]?(?:code|status))?\s*[:=]?\s*0(?!\w|\.\d)"
ZERO_EXIT_RE = re.compile(ZERO_EXIT, re.IGNORECASE)
# With a zero pass count, only a pass word or a non-zero count states a pass: no error count does.
ZERO_PASS_SIGNAL_RE = re.compile(PASS_COUNT_OR_WORD, re.IGNORECASE)
PASS_SIGNAL_RE = re.compile(
    PASS_COUNT_OR_WORD
    + r"|"
    + ZERO_EXIT
    + r"|\b(?:0|zero|no)\s+(?:\w+\s+)?(?:errors?|failures?|violations?|problems?|mismatch(?:es)?)\b|\b0\s+failed\b"
    r"|\b(?:errors?|failures?|failed)\s*[:=]?\s*(?:0(?!\w|\.\d)|\[\s*\])",
    re.IGNORECASE,
)
# The explicit failure forms, besides the failure words and counts below. Prose around a failure is not interpreted: a
# failure told in other words is missed, rather than a pass refused for the failure it describes.
# A `status`, `result`, exit code or `fail` count of an object entry that is a failure.
FAILURE_VALUE_RE = re.compile(
    r"\bstatus:\s*(?:fail(?:s|ed|ure)?|errors?|errored|skipped)\s*(?:\(|\.(?!\w)|[;·]|$)|\bstatus:\s*(?:[1-9]\d*\s+fails?|fail\s+[1-9]\d*)\s*(?:\(|\.(?!\w)|[,;·]|$)|(?:^|·\s)(?:exit_?(?:code|status):\s-?|fail:\s)[1-9]",
    re.IGNORECASE,
)
# A failure or an error as a whole value ("npm test: FAIL"), a runner's capital FAIL other than a zero count or a
# "PASS/FAIL" header, and a non-zero exit code ("exit 1", "exited with code 1"). They are the entry's result unless its
# status says it passed, as in "invalid values exit 1 · status: passed".
FAILURE_TEXT_RE = re.compile(
    r"[:=·]\s*(?:fail(?:s|ed|ure)?|errors?|errored)\s*(?:\(|\.(?!\w)|[;·]|$)"
    r"|(?-i:(?<![\w/-])(?<!\b0 )(?<!\bno )FAIL\b(?![/-])(?!\s*[:=]\s*0\b))"
    r"|\bexit(?:ed)?(?:\s+with)?(?:[ _-]?(?:code|status))?(?:\s*[:=]\s*|\s+)-?[1-9]\d*\b",
    re.IGNORECASE,
)
# The text before the first `status` or `result` value of an entry that has a passed one, which decides over that text;
# each of these values can still report a failure, in any order.
PASSED_STATUS_RE = re.compile(
    r"^(?=.*·\s*status:\s*(?:pass(?:ed)?|success|succeeded|ok)\b).*?·\s*(?=status:\s)", re.IGNORECASE | re.DOTALL
)
# A runner's "10 pass, 2 fail", "2 fail, 10 pass", "pass 10, fail 2" or "# fail 2", each capturing its fail count; the
# last one of the entry is its result.
RUNNER_COUNT_RE = re.compile(
    r"\b\d+\s+pass(?:ed)?[\s,;·(]*(?:\d+\s+(?:skip(?:ped)?|todo)[\s,;·]*)*\b(\d+)\s+fail\b"
    r"|\b(\d+)\s+fail\s*[,;·]?\s*\d+\s+pass(?:ed)?\b"
    r"|\bpass(?:ed)?:?\s+\d+[\s,;·ℹ]*fail:?\s+(\d+)\b"
    r"|#\s*fail\s+(\d+)\b",
    re.IGNORECASE,
)
# "21/22 passed" or "passed 21/22": some did not pass, unless the rest were skipped. A shard, attempt, step or Node version number is
# no count, so a real count written right after one of those words is missed, and a count from before the fix is history.
# A date without its year after "passed" ("passed 12/25") reads as a count and refuses the entry: write the full date.
SKIP_COUNTS = r"((?:[\s,;(]+(?:\d+\s+(?:skip(?:ped)?|todo)\b|skip(?:ped)?\s*[:=]?\s*\d+\b))*)"
PARTIAL_PASS_RE = re.compile(
    r"(?<![\w./-])(?<!shard )(?<!attempt )(?<!step )(?<!node )(\d+)/(\d+)\s+(?:tests?\s+)?pass(?:ed|ing)?\b"
    r"(?!\s+before\s+the\s+(?:fix|change|correction))" + SKIP_COUNTS
    + r"|\bpass(?:ed)?\s*[:=]?\s+(\d+)/(\d+)\b(?!/\d)(?!\s+before\s+the\s+(?:fix|change|correction))" + SKIP_COUNTS,
    re.IGNORECASE,
)
# "0/4 ok" or "0 of 4 passed": nothing ran, whatever the skips account for.
ZERO_RATIO_RE = re.compile(
    r"(?<![\w./-])(?<!shard )(?<!attempt )(?<!step )(?<!node )0(?:/|\s+of\s+)[1-9]\d*\s+(?:tests?\s+)?"
    r"(?:pass(?:ed|es|ing)?|ok|green|succeeded|successful)\b(?!\s+before\s+the\s+(?:fix|change|correction))",
    re.IGNORECASE,
)
# The `skipped: 1` or `todo: 1` of an object entry.
SKIP_FIELD_RE = re.compile(r"(?:^|·\s)(?:skipped|todo):\s*\d+(?=\s*(?:·|$))", re.IGNORECASE)
SKIP_MENTION_RE = re.compile(r"(?:(\d+)\s+)?\b(skip(?:ped)?|todo)\b(?(1)|\s*[:=]?\s*(\d+))", re.IGNORECASE)
FAILED_RE = re.compile(r"\b(failed|skipped)\b", re.IGNORECASE)
# A zero count of them is no failure and no skipped run: "0 failed", "skipped: 0".
ZERO_COUNT_RE = re.compile(
    r"(?<![\w./])0\s+(?:failed|skipped)\b|\b(?:failed|skipped)\s*[:=]?\s*0(?![\w/]|\.\d)", re.IGNORECASE
)
FAILURE_WORD_RE = re.compile(r"\b(?:failed|failures?|failing)\b", re.IGNORECASE)
NO_FAILURE_RE = re.compile(
    r"\b(?:no|0|zero|without|not|never)\s+(?:\w+\s+)?(?:failed|failures?|failing)\b"
    r"|\b(?:failed|failures?|failing|errors)\s*[:=]\s*0\b",
    re.IGNORECASE,
)
# A failure the entry places before the fix or reports fixed, such as "the target test failed before the fix",
# "earlier failures were fixed" or "the failing-case tests were added", is history, not the result of this check.
PAST_FAILURE_RE = re.compile(
    r"\b(?:failed|failing|failures?)\b(?:\s+\w+){0,2}?\s+before\s+the\s+(?:fix|change|correction)\b"
    r"|\b(?:failures?|failing\s+\w+)\s+(?:were|was|are|is|have\s+been|has\s+been)\s+(?:now\s+)?(?:fixed|resolved)\b"
    r"|\bfailing-case\b",
    re.IGNORECASE,
)
# The counts given in parentheses for such a failure: "failed before the fix (24 pass, 2 fail)".
PAST_COUNT_RE = re.compile(rf"(?:{PAST_FAILURE_RE.pattern})\s*\([^)]*\)", re.IGNORECASE)
FIXED_RE = re.compile(r"\bfixed\b", re.IGNORECASE)
NEGATED_FIXED_RE = re.compile(
    r"\b(?:not|never|isn't|wasn't|aren't|weren't|hasn't|haven't|no\s+longer|yet\s+to\s+be|to\s+be)\s+(?:yet\s+|been\s+)?fixed\b",
    re.IGNORECASE,
)
FAILURE_COUNT_RE = re.compile(
    r"\b[1-9]\d*\s+(?:failed|failures?|errors?)\b|\b(?:failed|failures|errors)\s*[:=]\s*[1-9]", re.IGNORECASE
)
EXEMPT_RE = re.compile(r"\bexempt\b\s*\(\s*(?!reason\s*\))[^\s<)][^)]*\)", re.IGNORECASE)
TESTS_EXEMPT_RE = re.compile(
    r"(?:^|·)\s*tests?\s*:\s*(?:exempt\b\s*\(\s*(?!reason\s*\))[^\s<)][^)]*\)"
    r"|not\s+applicable\b\s*(?:\(\s*(?!reason\s*\))[^\s<)][^)]*\)|[,;:—-]\s*(?!reason\b)[^\s<]))",
    re.IGNORECASE,
)
# "0 passed, 0 failed" ran nothing: with a zero pass count, a zero count of failures is no pass.
ZERO_PASS_RE = re.compile(
    # "errors 0 passing" counts errors; "0 failed 0 passed" counts passes.
    r"(?<![\w./])(?<!(?<!\d )errors )(?<!(?<!\d )failures )(?<!(?<!\d )failed )0\s+(?:tests?\s+)?pass(?:ed|ing)?\b"
    # "passed: 0 errors" counts errors.
    r"|\bpass(?:ed|ing)?\s*[:=]?\s*0(?:\.0+)?(?![\w/]|\.\d)(?!\s+(?:\w+\s+)?(?:errors?|failures?|violations?|problems?|warnings?|mismatch(?:es)?)\b)",
    re.IGNORECASE,
)
EXIT_KEY_RE = re.compile(r"exit_?(?:code|status)", re.IGNORECASE)
WAIVER_RE = re.compile(r"pipeline gate (regression|review|tests) waived\s*:\s*[^\s<]", re.IGNORECASE)
SEGMENT_RE = re.compile(r"\s*[;|]\s*")
# The `passed: 0` or `approved: 0` of an object entry is a count of none, not a pass or an approval.
ZERO_ENTRY_RE = re.compile(
    r"(?:^|·\s)(?:pass(?:ed)?|ok|green|success|valid|approv(?:ed?|al)):\s0(?:\.0+)?(?![\w/]|\.\d)", re.IGNORECASE
)

FIXES = {
    "regression": "add a validation line `regression-finder <range>: REGRESSION: NONE` (or INCOMPLETE), "
    "or `regression-finder: exempt (<why no executable consumer>)`",
    "review": "set sourceSnapshot.reviewIdentity to the reviewer and its `VERDICT: APPROVE`, "
    "or add a validation line with the approving verdict",
    "tests": "add a validation line with the test or check command run and its result, "
    "or `tests: exempt (<reason>)`",
}


def _text(item: object) -> str | None:
    """One validation entry as text: a string, or the values of an object such as `{command, exitCode, status, details}`
    joined by ` · `: its numbers and exit code first as `<key>: <value>`, then its strings, its `status` and `result` last as
    `status: <value>`, since only an entry's final value can say the check is pending."""
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        values = [(key, value) for key, value in item.items() if isinstance(value, str) and value.strip()]
        parts = [
            f"{key}: {value}"
            for key, value in item.items()
            if (isinstance(value, (int, float)) and not isinstance(value, bool))
            or (isinstance(value, str) and value.strip() and EXIT_KEY_RE.fullmatch(str(key)))
        ]
        parts += [value for key, value in values if key not in ("status", "result") and not EXIT_KEY_RE.fullmatch(str(key))]
        parts += [f"status: {value}" for key, value in values if key in ("status", "result")]
        return " · ".join(parts) or None
    return None


def _lines(value: object) -> list[str]:
    return [text for text in map(_text, value) if text] if isinstance(value, list) else []


def _failed_count(line: str) -> bool:
    """Whether the last runner summary of the entry, other than one from before the fix, counts a failure."""
    counts = RUNNER_COUNT_RE.findall(PAST_COUNT_RE.sub(" ", line))
    return bool(counts) and any(int(count or 0) for count in counts[-1])


def _excused(mentions: str) -> int:
    """The tests that these mentions excuse: the largest skip count plus the largest todo count, so that one said twice
    counts once."""
    largest = {}
    for before, kind, after in SKIP_MENTION_RE.findall(mentions):
        kind = kind[:4].lower()
        largest[kind] = max(largest.get(kind, 0), int(before or after))
    return sum(largest.values())


def _partial_pass(line: str) -> bool:
    current = PAST_COUNT_RE.sub(" ", line)
    if ZERO_RATIO_RE.search(current):
        return True
    counts = PARTIAL_PASS_RE.findall(current)
    # The skip field of an object entry belongs to its count only when the entry has one count.
    field = " ".join(match[0] for match in SKIP_FIELD_RE.finditer(line)) if len(counts) == 1 else ""
    # Skips excuse the rest only of a run where something passed: with none, nothing ran.
    return any(
        not int(passed or other) or int(passed or other) + _excused(f"{skipped or other_skipped} {field}") < int(total or other_total)
        for passed, total, skipped, other, other_total, other_skipped in counts
    )


def _states_a_pass(line: str) -> bool:
    """Whether the entry states a passing result."""
    if ZERO_PASS_RE.search(ZERO_EXIT_RE.sub(" ", line)):
        return bool(ZERO_PASS_SIGNAL_RE.search(ZERO_COUNT_RE.sub(" ", line)))
    return bool(PASS_SIGNAL_RE.search(line))


def _did_not_pass(line: str) -> bool:
    """Whether the entry reports a check that did not run or failed, not one whose output merely lists failures."""
    undecided = PASSED_STATUS_RE.sub("", line)
    return bool(
        NOT_RUN_RE.search(line)
        or FAILURE_COUNT_RE.search(line)
        or _partial_pass(line)
        or FAILURE_WORD_RE.search(NO_FAILURE_RE.sub(" ", PAST_FAILURE_RE.sub(" ", line)))
        or (FAILED_RE.search(ZERO_COUNT_RE.sub(" ", line)) and not PASSED_RE.search(line))
        or FAILURE_VALUE_RE.search(line)
        or FAILURE_TEXT_RE.search(undecided)
        or any(_failed_count(value) for value in re.split(r"·\s*status:", undecided))
    )


def _segments(line: str) -> list[str]:
    return [segment for segment in SEGMENT_RE.split(line) if segment]


def _approves(line: str) -> bool:
    """Whether the entry names an approval that it does not negate, withhold, or leave pending.

    Any such approval counts, wherever it stands: "approved; approval was revoked" and "APPROVE; unapproved drafts
    earlier" read alike, and refusing the first would refuse the second. A request for changes withdraws the last
    approval only when a sequencing word places it after that approval ("approved at first, then requested changes"),
    and the entry does not negate it ("then no changes requested", "REQUEST_CHANGES: none"); any other mention of a
    request, such as "reviews 1-12 REQUEST_CHANGES, each fixed", is history. A sequenced request withdraws the
    approval even when the entry says it was fixed: reading "fixed" safely would need its negations too, so such an
    entry restates the approval after the fix instead ("then REQUEST_CHANGES, fixed, then APPROVE")."""
    text = NEGATED_APPROVAL_RE.sub(lambda match: " " * len(match.group(0)), ZERO_ENTRY_RE.sub(" ", line))
    approvals = [match.end() for match in APPROVE_RE.finditer(text)]
    if not approvals:
        return False

    def withdraws(match: re.Match) -> bool:
        if match.start() < approvals[-1] or NO_REQUEST_AFTER_RE.match(text, match.end()):
            return False
        if NO_REQUEST_BEFORE_RE.search(text[max(0, match.start() - 80) : match.start()]):
            return False
        return bool(SEQUENCE_RE.search(text, approvals[-1], match.start()))

    return not any(withdraws(match) for match in REQUEST_CHANGES_RE.finditer(text))


def _verdicts(line: str) -> list[str]:
    return [match.group(0).split(":")[-1].strip().upper() for match in VERDICT_RE.finditer(line)]


def in_scope(record: dict) -> bool:
    """Whether the record closes a mutation that created commits."""
    commits = record.get("commitsCreated")
    return record.get("repositoryStatus") == "repository-complete" and isinstance(commits, list) and bool(commits)


def regression_passed(lines: list[str]) -> bool:
    for line in reversed([line for line in lines if REGRESSION_RE.search(line)]):
        if EXEMPT_RE.search(line):
            return True
        verdicts = _verdicts(line)
        if verdicts:
            return verdicts[-1] != "FOUND" or bool(FIXED_RE.search(NEGATED_FIXED_RE.sub(" ", line)))
        if PASSED_RE.search(ZERO_ENTRY_RE.sub(" ", line)) and not _did_not_pass(line):
            return True
    return False


def review_passed(record: dict, lines: list[str]) -> bool:
    snapshot = record.get("sourceSnapshot")
    identity = snapshot.get("reviewIdentity") if isinstance(snapshot, dict) else None
    if isinstance(identity, str) and _approves(identity):
        return True
    return any(REVIEW_RE.search(line) and _approves(line) for line in lines)


def tests_passed(lines: list[str]) -> bool:
    """A test or check run that states a passing result and no failure; inside a regression or review line, only a part
    that does so. An entry that names a test without its result, such as `tests: pytest`, is no evidence."""
    for line in lines:
        if TESTS_EXEMPT_RE.search(line):
            return True
        if not (REGRESSION_RE.search(line) or (REVIEW_RE.search(line) and _approves(line))):
            if TEST_RE.search(line) and _states_a_pass(line) and not _did_not_pass(line):
                return True
            continue
        for segment in _segments(line):
            if REGRESSION_RE.search(segment) or APPROVE_RE.search(segment) or REVIEW_RE.search(segment):
                continue
            if TEST_RE.search(segment) and _states_a_pass(segment) and not _did_not_pass(segment):
                return True
    return False


def gate_errors(record: object) -> list[str]:
    """The missing gates of a run record, each with the line that would satisfy it."""
    if not isinstance(record, dict) or not in_scope(record):
        return []
    lines = _lines(record.get("validation"))
    waived = {match.group(1).lower() for line in _lines(record.get("limitations")) for match in [WAIVER_RE.search(line)] if match}
    passed = {
        "regression": regression_passed(lines),
        "review": review_passed(record, lines),
        "tests": tests_passed(lines),
    }
    return [
        f"pipeline gate {gate} has no evidence: {FIXES[gate]}; "
        f"or a limitations line `pipeline gate {gate} waived: <reason>`"
        for gate in GATES
        if not passed[gate] and gate not in waived
    ]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("records", nargs="+", help="Run record files")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    results, status = [], 0
    for value in args.records:
        path = Path(value)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            print(f"cannot read {path}: {error}", file=sys.stderr)
            return 2
        errors = gate_errors(record)
        results.append({"path": path.as_posix(), "inScope": isinstance(record, dict) and in_scope(record), "errors": errors})
        if errors:
            status = 1
    print(json.dumps(results, indent=2))
    return status


if __name__ == "__main__":
    sys.exit(main())
