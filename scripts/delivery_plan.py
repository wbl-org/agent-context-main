#!/usr/bin/env python3
"""Record the ledger rows of a task-delivery-controller delivery plan and close it.

Applies sections 4, 10, and 12 of
`.agents/skills/task-delivery-controller/references/delivery-loop.md` to the
`delivery-plan.md` of a run, through the evidence store that
`.agents/evidence-store.json` configures (`docs/evidence-store.md`):

- `record` synchronizes the plan's directory afresh, appends each `--row` as
  the next numbered Stage ledger row with the current UTC time, writes each
  `--state` value in backticks on its Session state line, copies a `--handoff`
  file next to the plan as `handoff-<phase>.md`, validates the plan with
  `validate_plan.py`, and publishes the plan and the handoff in one
  publication only when the plan is valid. Recorded rows are never edited or
  renumbered. A `close` row and a terminal session status belong to `close`.
- `close` synchronizes the whole target directory, writes `--run-record` at
  `<target>/runs/<run-id>.json`, and applies the rows, states, and handoff as
  `record` does; they must end with a `close` row and set a terminal session
  status. It then runs the checks of `dev_run.py validate`, the finalization
  gates that `dev_run.py publish` runs on a record not yet published (the
  pipeline gates and the compact-receipt check of its commits), and
  `validate_local_handoff.py`, and publishes the plan, the record, and the
  handoff in one publication only when every check passes. When the record is
  already published, `--run-record` is optional and, when given, must hold the
  same JSON: `close` then checks the published record and publishes only the
  plan and the handoff. A published record never changes; a metrics fix goes
  to `dev_run.py metrics --correction`. The handoff check inspects
  `--repository-root`, else the working directory's checkout when it is a
  worktree of this repository, else this script's checkout, as
  `dev_run.py publish` does; for a run of another repository it inspects
  `--target-root`, else the working directory's checkout when one of
  its remotes names that repository, and fails without one, with `--base` a commit of it;
  the evidence store is always read from `--repository-root`, else this
  script's checkout.

Before any synchronization, both refuse an unknown stage, a context other than
`controller`, `subagent`, `cli-session`, or `user-session`, an unknown state
field or value, and a full 40-character commit SHA in the new plan or handoff
text. Neither edits a plan whose session status is already terminal.
`--dry-run` runs every check and publishes nothing. The JSON report keeps the
receipt and snapshot paths, so a candidate that a check or the publication
refused stays inspectable in its snapshot. It shows at most `INVENTORY_LIMIT`
paths of each inventory list of the handoff check and counts the others in
`omittedPaths`; `validate_local_handoff.py` prints them all.

Usage:
  python scripts/delivery_plan.py record --plan logs/Development/<owner>__<repository>/<target>/plans/<run-id>/delivery-plan.md --row "review|pr-reviewer|subagent|Approved at 1a2b3c4d5e6f|<advisory comment link>" --state "Current stage=review"
  python scripts/delivery_plan.py record --plan <plan> --row "test|implementation-tester|controller|passed|<verdict>" --state current-stage=test --handoff test=<local handoff file>
  python scripts/delivery_plan.py close --plan <plan> [--run-record <local run record>] --row "close|agent-context-maintainer|controller|<outcome>|<evidence>" --state "Session status=SUCCESS" [--base <commit>] [--target-root <checkout>] [--dry-run]

Exit status: 0 when every check passed and the publication succeeded, or a dry
run passed; 1 when a check failed, the plan is already closed, or the run
record is already published with other content; 2 on invalid arguments or unreadable inputs,
without an evidence-store configuration, or when the synchronization or the
publication is blocked.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from dev_run import FINGERPRINT_PATTERN, DevRunError, handoff_checkout, load_index, run_gate_errors, target_checkout, validate_file
from evidence_store import EvidenceError, EvidenceStore, configured_store, logical_path, safe_file
from project_development_state import RUN_ID_RE
from resolve_lifecycle_mode import LifecycleError
from validate_commit_message import message_errors
from validate_local_handoff import HandoffError
from validate_local_handoff import validate as validate_handoff
from validate_plan import (
    CELL_SEPARATOR,
    FIELD_PATTERN,
    HEADING_PATTERN,
    LEDGER_STAGES,
    SESSION_STATUSES,
    SHA_PATTERN,
    PlanError,
    code_value,
    fields,
    sections,
    table_rows,
)
from validate_plan import validate as validate_plan

CHECKOUT = Path(__file__).resolve().parents[1]
PLAN_NAME = "delivery-plan.md"
LEDGER_SECTION = "Stage ledger"
STATE_SECTION = "Session state"
ROW_FIELDS = ("stage", "owner", "context", "outcome", "evidence")
# The Context column of the ledger (section 4 of the delivery loop).
LEDGER_CONTEXTS = ("controller", "subagent", "cli-session", "user-session")
# The phases of section 12 of the delivery loop, each with its `handoff-<phase>.md`.
HANDOFF_PHASES = ("plan", "implement", "test", "review")
STATE_FIELDS = (
    "Session status",
    "Current stage",
    "Correction cycles used",
    "Review iterations started",
    "Pull request",
    "Instruction fingerprint",
    "Waiting for",
)
STATE_KEYS = {field.casefold(): field for field in STATE_FIELDS}
COUNT_FIELDS = ("Correction cycles used", "Review iterations started")
TERMINAL_STATUSES = tuple(status for status in SESSION_STATUSES if status != "RUNNING")
FIXED_WAITS = ("nothing", "external review session", "user decision", "coordinator merge turn")
# A handoff to a new session, or another session's Docker stack, named by the compose project whose `docker` lease
# that session holds: the delivery resumes once that lease is released or the selector allows its start.
WAIT_PATTERN = re.compile(rf"new session from handoff (?:{'|'.join(HANDOFF_PHASES)})|docker stack [a-z0-9][a-z0-9_-]*")
COUNT_PATTERN = re.compile(r"[0-9]+")
KEY_SEPARATORS = re.compile(r"[\s_-]+")
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# A client that cuts a long command output leaves no JSON that `finisher_check.py` can read as the close receipt.
INVENTORY_LIMIT = 20


class DeliveryPlanError(RuntimeError):
    """An invalid argument, an unreadable input, or a blocked evidence operation (exit 2)."""


class DeliveryPlanRefusal(DeliveryPlanError):
    """A request that the evidence state forbids, such as editing a closed plan (exit 1)."""


@dataclass(frozen=True)
class Request:
    """One `record` or `close` request whose arguments were all checked before any synchronization.

    `handoff` holds the phase and the bytes of the phase handoff file, and
    `run_record` the bytes of the local run record that `close` publishes.
    """

    command: str
    plan: PurePosixPath
    run_id: str
    rows: tuple[dict[str, str], ...]
    state: dict[str, str]
    handoff: tuple[str, bytes] | None
    recorded_at: str
    message: str
    dry_run: bool
    run_record: bytes | None = None

    @property
    def target(self) -> PurePosixPath:
        """The target directory that holds `plans/<run-id>/` and `runs/`."""
        return self.plan.parents[2]


def unquote(value: str) -> str:
    """`value` without surrounding whitespace and without one pair of enclosing backticks."""
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] == "`":
        text = text[1:-1].strip()
    return text


def check_text(value: str, name: str) -> None:
    """Refuse new plan text, such as a ledger cell or a state value, that is empty, spans lines, or holds a full commit SHA.

    A line ends at every boundary that `str.splitlines` honours, such as
    U+2028 or a form feed, not only at a newline: `validate_plan.py` reads
    fields and table rows with it, so such a character would split the row or
    the field. `name` is how the error message names the value.
    """
    if not value.strip():
        raise DeliveryPlanError(f"{name} is empty")
    if value.splitlines() != [value]:
        boundary = next(character for character in value if len(f"a{character}b".splitlines()) > 1)
        raise DeliveryPlanError(f"{name} must fit on one line, without a line break or a line separator: it holds U+{ord(boundary):04X}")
    if SHA_PATTERN.search(value):
        raise DeliveryPlanError(
            f"{name} holds a full 40-character commit SHA; record a 12-character abbreviation, since full SHAs belong in the run record"
        )


def plan_location(value: str) -> tuple[PurePosixPath, str]:
    """The logical delivery-plan path of the `--plan` argument and the run ID that names its directory.

    The path is used literally and never decoded, so a percent-encoded branch
    directory such as `branches/feature%2Fx` keeps its `%2F`.
    """
    try:
        plan = PurePosixPath(logical_path(value))
    except EvidenceError as error:
        raise DeliveryPlanError(f"--plan must be a logical evidence path with forward slashes: {error}") from error
    run_id = plan.parent.name
    if (
        plan.parts[:2] != ("logs", "Development")
        or len(plan.parts) < 7
        or plan.name != PLAN_NAME
        or plan.parent.parent.name != "plans"
        or not RUN_ID_RE.fullmatch(run_id)
    ):
        raise DeliveryPlanError(f"--plan must be logs/Development/<owner>__<repository>/<target>/plans/<run-id>/{PLAN_NAME}: {value}")
    return plan, run_id


def parse_row(value: str) -> dict[str, str]:
    """Split a `--row` argument into the cells that a ledger row records before its time, by name.

    The cells are the stage, owner, context, outcome, and evidence, separated
    by an unescaped `|` as in the Markdown table, so `\\|` keeps a literal pipe
    inside a cell. The stage and the context lose any enclosing backticks and
    must be values that the ledger knows: the stages of `validate_plan.py` and
    the four contexts of section 4.
    """
    cells = CELL_SEPARATOR.split(value)
    if len(cells) != len(ROW_FIELDS):
        raise DeliveryPlanError(f"a row needs the {len(ROW_FIELDS)} fields <stage>|<owner>|<context>|<outcome>|<evidence>: {value!r}")
    row = {}
    for name, cell in zip(ROW_FIELDS, cells):
        check_text(cell, f"the row's {name}")
        row[name] = cell.strip()
    for name, known in (("stage", LEDGER_STAGES), ("context", LEDGER_CONTEXTS)):
        row[name] = unquote(row[name])
        if row[name] not in known:
            raise DeliveryPlanError(f"unknown ledger {name} {row[name]!r}; known: {', '.join(known)}")
    return row


def state_field(key: str) -> str:
    """The Session state field that `key` names, as written in the plan or in kebab or snake case."""
    normalized = " ".join(KEY_SEPARATORS.split(key.strip())).casefold()
    if normalized not in STATE_KEYS:
        raise DeliveryPlanError(f"unknown session-state field {key!r}; known fields: {', '.join(STATE_FIELDS)}")
    return STATE_KEYS[normalized]


def state_value_error(field: str, value: str) -> str | None:
    """Why `value` cannot be the value of the Session state `field`, or None when it can.

    The closed value sets come from `validate_plan.py` and section 4 of the
    delivery loop; the pull request takes any one-line text, such as `#12`.
    """
    if field == "Session status" and value not in SESSION_STATUSES:
        return f"the session status must be one of {', '.join(SESSION_STATUSES)}"
    if field == "Current stage" and value not in LEDGER_STAGES:
        return f"the current stage must be one of {', '.join(LEDGER_STAGES)}"
    if field in COUNT_FIELDS and not COUNT_PATTERN.fullmatch(value):
        return f"{field} must be a non-negative integer"
    if field == "Instruction fingerprint" and not FINGERPRINT_PATTERN.fullmatch(value):
        return "the instruction fingerprint must be sha256:<64 lowercase hexadecimal digits>"
    if field == "Waiting for" and value not in FIXED_WAITS and not WAIT_PATTERN.fullmatch(value):
        return "Waiting for must be nothing, external review session, user decision, coordinator merge turn, new session from handoff <phase>, or docker stack <compose project>"
    return None


def parse_state(values: list[str]) -> dict[str, str]:
    """Map each `--state <field>=<value>` argument to its Session state field and its checked value.

    A field may appear only once; values lose any enclosing backticks, which
    `set_state` writes back.
    """
    state: dict[str, str] = {}
    for item in values:
        key, separator, raw = item.partition("=")
        if not separator:
            raise DeliveryPlanError(f"a state value needs <field>=<value>: {item!r}")
        field = state_field(key)
        if field in state:
            raise DeliveryPlanError(f"the session-state field {field} is given twice")
        value = unquote(raw)
        check_text(value, f"the {field} value")
        if "`" in value:
            raise DeliveryPlanError(f"the {field} value cannot hold a backtick: {value!r}")
        error = state_value_error(field, value)
        if error:
            raise DeliveryPlanError(f"{error}: {value!r}")
        state[field] = value
    return state


def parse_handoff(value: str) -> tuple[str, bytes]:
    """The phase and the exact bytes of the file of a `--handoff <phase>=<local file>` argument.

    The file must be non-empty UTF-8 text without a full commit SHA, like the
    delivery plan it is published with (section 12 of the delivery loop).
    """
    phase, separator, location = value.partition("=")
    phase = phase.strip()
    if not separator or phase not in HANDOFF_PHASES:
        raise DeliveryPlanError(f"--handoff needs <phase>=<file> with a phase among {', '.join(HANDOFF_PHASES)}: {value!r}")
    path = Path(location.strip())
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise DeliveryPlanError(f"cannot read the handoff file {path} as UTF-8 text: {error}") from error
    if not text.strip():
        raise DeliveryPlanError(f"the handoff file {path} is empty")
    if SHA_PATTERN.search(text):
        raise DeliveryPlanError(f"the handoff file {path} holds a full 40-character commit SHA; record 12-character abbreviations")
    return phase, raw


def recorded_at(value: str | None, now: datetime | None = None) -> str:
    """The `Recorded at` time of the new rows, as `YYYY-MM-DDTHH:MM:SSZ` in UTC.

    `value`, the `--recorded-at` override, must be an ISO-8601 time with a
    timezone; without it, the time is `now`, else the current time.
    """
    if value is None:
        moment = now or datetime.now(timezone.utc)
    else:
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            moment = None
        if moment is None or moment.tzinfo is None:
            raise DeliveryPlanError(f"--recorded-at must be an ISO-8601 time with a timezone: {value!r}")
    return moment.astimezone(timezone.utc).strftime(TIME_FORMAT)


def read_run_record(path: Path, run_id: str) -> bytes:
    """The exact bytes of the local run record of `run_id`, checked to be a JSON object of that run."""
    try:
        raw = path.read_bytes()
        record = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as error:
        raise DeliveryPlanError(f"cannot read the run record {path}: {error}") from error
    if not isinstance(record, dict):
        raise DeliveryPlanError(f"the run record {path} is not a JSON object")
    if record.get("runId") != run_id:
        raise DeliveryPlanError(f"the run record {path} belongs to run {record.get('runId')!r}, not to the delivery plan's run {run_id}")
    return raw


def build_request(args: argparse.Namespace) -> Request:
    """The checked request of the parsed command line, built before any evidence is synchronized.

    `record` needs something to record and never closes: it refuses a `close`
    row and a terminal session status. `close` needs exactly one `close` row,
    given last, a terminal session status, and a run record of the plan's run.
    """
    plan, run_id = plan_location(args.plan)
    rows = tuple(parse_row(value) for value in args.rows)
    state = parse_state(args.states)
    handoff = parse_handoff(args.handoff) if args.handoff is not None else None
    stages = [row["stage"] for row in rows]
    status = state.get("Session status")
    run_record = None
    if args.command == "record":
        if not rows and not state and handoff is None:
            raise DeliveryPlanError("nothing to record: give at least one --row, --state, or --handoff")
        if "close" in stages or status in TERMINAL_STATUSES:
            raise DeliveryPlanError("record never closes a delivery: give the close row and the terminal session status to the close command")
        default = f"docs(logs): record delivery stages {', '.join(dict.fromkeys(stages))}" if stages else "docs(logs): update a delivery plan"
    else:
        if not stages or stages[-1] != "close" or "close" in stages[:-1]:
            raise DeliveryPlanError("close needs exactly one close row, given as the last --row")
        if status not in TERMINAL_STATUSES:
            raise DeliveryPlanError(f'close needs --state "Session status=<status>" with a terminal status: {", ".join(TERMINAL_STATUSES)}')
        run_record = read_run_record(Path(args.run_record), run_id) if args.run_record is not None else None
        default = "docs(logs): close a delivery and save its run record"
    message = args.message if args.message is not None else default
    errors = message_errors(message)
    if errors:
        raise DeliveryPlanError(f"invalid commit message: {'; '.join(errors)}")
    return Request(
        command=args.command,
        plan=plan,
        run_id=run_id,
        rows=rows,
        state=state,
        handoff=handoff,
        recorded_at=recorded_at(args.recorded_at),
        message=message,
        dry_run=args.dry_run,
        run_record=run_record,
    )


def split_lines(text: str) -> list[str]:
    """`text` as lines that keep their own `\\n` or `\\r\\n` ending, so that joining them restores `text`."""
    parts = text.split("\n")
    lines = [part + "\n" for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def section_span(lines: list[str], heading: str) -> tuple[int, int]:
    """The line range `[start, end)` of the body of the one `## <heading>` section of `lines`."""
    headings = []
    for index, line in enumerate(lines):
        match = HEADING_PATTERN.fullmatch(line.rstrip("\r\n"))
        if match:
            headings.append((index, match.group(1)))
    found = [position for position, (_, name) in enumerate(headings) if name == heading]
    if len(found) != 1:
        raise DeliveryPlanError(f"the delivery plan must hold exactly one ## {heading} section")
    position = found[0]
    end = headings[position + 1][0] if position + 1 < len(headings) else len(lines)
    return headings[position][0] + 1, end


def append_rows(text: str, rows: tuple[dict[str, str], ...], recorded: str) -> tuple[str, list[int]]:
    """Append `rows`, from `parse_row`, after the last line of the Stage ledger table of the plan `text`.

    The new rows are numbered from the count of recorded rows plus one, carry
    the `recorded` time, and use the table's line ending. No recorded line
    changes, so a row is never edited or renumbered; a broken numbering is left
    for `validate_plan.py` to refuse. Returns the new text and the numbers of
    the appended rows.
    """
    if not rows:
        return text, []
    lines = split_lines(text)
    start, end = section_span(lines, LEDGER_SECTION)
    first = next((index for index in range(start, end) if lines[index].lstrip().startswith("|")), None)
    if first is None:
        raise DeliveryPlanError("the Stage ledger section holds no table")
    last = first
    while last + 1 < end and lines[last + 1].lstrip().startswith("|"):
        last += 1
    if last == first:
        raise DeliveryPlanError("the Stage ledger table lacks its separator row")
    number = len(table_rows("".join(lines[start:end]))) + 1
    ending = "\r\n" if lines[first].endswith("\r\n") else "\n"
    if not lines[last].endswith("\n"):
        lines[last] += ending
    numbers = list(range(number, number + len(rows)))
    new_lines = []
    for position, row in zip(numbers, rows):
        cells = [str(position), *(row[name] for name in ROW_FIELDS), recorded]
        new_lines.append("| " + " | ".join(cells) + " |" + ending)
    lines[last + 1 : last + 1] = new_lines
    return "".join(lines), numbers


def set_state(text: str, state: dict[str, str]) -> str:
    """Write each value of `state`, from `parse_state`, in backticks on its `- <field>:` line of the Session state section.

    Only those lines of the plan `text` change. A field must appear exactly
    once in the section, read as `validate_plan.py` reads fields.
    """
    if not state:
        return text
    lines = split_lines(text)
    start, end = section_span(lines, STATE_SECTION)
    for field, value in state.items():
        indexes = []
        for index in range(start, end):
            match = FIELD_PATTERN.fullmatch(lines[index].rstrip("\r\n"))
            if match and match.group(1).strip() == field:
                indexes.append(index)
        if len(indexes) != 1:
            raise DeliveryPlanError(f"the Session state section must hold exactly one {field} line")
        line = lines[indexes[0]]
        lines[indexes[0]] = f"- {field}: `{value}`" + line[len(line.rstrip("\r\n")) :]
    return "".join(lines)


def session_status(text: str) -> str:
    """The Session status of a delivery plan as `validate_plan.py` reads it, or an empty string."""
    body = sections(text.replace("\r\n", "\n")).get(STATE_SECTION, "")
    return code_value(fields(body).get("Session status", ""))


def load_plan(snapshot: Path, request: Request, head: str) -> tuple[Path, str]:
    """The synchronized delivery plan and its text.

    A missing plan is an input error: the intake publishes it first. A plan
    whose session status is terminal is refused, since a terminal status never
    reopens and a rerun of `close` must not add a second close row.
    """
    path = safe_file(snapshot, request.plan.as_posix())
    if not path.is_file():
        raise DeliveryPlanError(
            f"no delivery plan at {request.plan} on evidence head {head}; the intake publishes it first, through the receipt of dev_run.py new"
        )
    text = path.read_bytes().decode("utf-8")
    status = session_status(text)
    if status in TERMINAL_STATUSES:
        raise DeliveryPlanRefusal(
            f"the delivery plan {request.plan} is closed with session status {status} on evidence head {head}; "
            f"a terminal status never reopens, so continue in a new delivery whose intake names run {request.run_id}"
        )
    return path, text


def edit_plan(text: str, request: Request) -> tuple[str, list[int]]:
    """Apply the rows, then the session-state values, of `request` to the plan text."""
    text, numbers = append_rows(text, request.rows, request.recorded_at)
    return set_state(text, request.state), numbers


def write_candidates(snapshot: Path, request: Request, plan_file: Path, text: str) -> list[str]:
    """Write the edited plan and the phase handoff into the snapshot, and return their logical paths to publish together."""
    plan_file.write_bytes(text.encode("utf-8"))
    paths = [request.plan.as_posix()]
    if request.handoff is not None:
        phase, raw = request.handoff
        logical = (request.plan.parent / f"handoff-{phase}.md").as_posix()
        safe_file(snapshot, logical).write_bytes(raw)
        paths.append(logical)
    return paths


def new_report(request: Request, evidence: dict) -> dict[str, object]:
    """The report fields known once the evidence is synchronized: identities, edits, receipt, and snapshot."""
    handoff = None
    if request.handoff is not None:
        phase = request.handoff[0]
        handoff = {"phase": phase, "path": (request.plan.parent / f"handoff-{phase}.md").as_posix()}
    return {
        "command": request.command,
        "runId": request.run_id,
        "planPath": request.plan.as_posix(),
        "targetDirectory": request.target.as_posix(),
        "recordedAt": request.recorded_at,
        "appendedRows": [],
        "appendedStages": [row["stage"] for row in request.rows],
        "state": request.state,
        "phaseHandoff": handoff,
        "evidence": {key: evidence[key] for key in ("repository", "head", "target", "root", "receipt")},
    }


def plan_check(path: Path) -> dict[str, object]:
    """The `validate_plan.py` result of the edited delivery plan."""
    result = validate_plan(path)
    return {"valid": result["valid"], "errors": result["errors"]}


def bounded_inventory(result: dict[str, object]) -> dict[str, object]:
    """`result` with each inventory list cut to `INVENTORY_LIMIT` paths, and the number left out of each cut list."""
    inventory = result["inventory"]
    omitted = {key: len(paths) - INVENTORY_LIMIT for key, paths in inventory.items() if len(paths) > INVENTORY_LIMIT}
    if not omitted:
        return result
    shown = {key: paths[:INVENTORY_LIMIT] for key, paths in inventory.items()}
    return {**result, "inventory": {**shown, "omittedPaths": omitted}}


def handoff_check(
    root: Path,
    record_file: Path,
    base: str,
    includes: list[str],
    allow_unrelated: bool,
    projection_dir: str | None,
    target_root: str | None = None,
) -> dict[str, object]:
    """The `validate_local_handoff.py` result of the run record in the snapshot.

    A run of another repository is checked in its checkout: `target_root`, else
    the working directory's when one of its remotes names that repository
    (`dev_run.target_checkout`); none of them fails the check.

    The state projection goes to `projection_dir`, or else to a temporary
    directory removed once the check is done; the result then names no output
    path, since that file no longer exists. An error that stops the
    validation, such as a base that does not resolve, fails the check with its
    message instead of ending the command.
    """
    try:
        target = target_checkout([record_file], target_root, command="close")
        if projection_dir:
            return bounded_inventory(
                validate_handoff(root, record_file, base, includes, allow_unrelated, Path(projection_dir), target_root=target)
            )
        with tempfile.TemporaryDirectory(prefix="delivery-plan-projection-", ignore_cleanup_errors=True) as temporary:
            result = validate_handoff(root, record_file, base, includes, allow_unrelated, Path(temporary), target_root=target)
    except (HandoffError, DevRunError, LifecycleError, OSError, ValueError) as error:
        return {"valid": False, "errors": [str(error)]}
    if isinstance(result.get("stateProjection"), dict):
        result["stateProjection"]["outputPath"] = None
    return bounded_inventory(result)


def finish(store: EvidenceStore, evidence: dict, request: Request, report: dict, checks: dict, paths: list[str]) -> tuple[dict, int]:
    """Publish `paths` in one publication when every check passed, and return the completed report and the exit status.

    A failed check or a dry run publishes nothing. A refused publication keeps
    the candidate in its snapshot and reports the publisher's reason.
    """
    valid = all(check["valid"] for check in checks.values())
    report.update(checks=checks, valid=valid)
    if not valid:
        report["publication"] = {"status": "not-attempted", "paths": paths}
        return report, 1
    if request.dry_run:
        report["publication"] = {"status": "dry-run", "paths": paths}
        return report, 0
    try:
        result = store.publish(Path(evidence["receipt"]), paths, request.message, run_id=request.run_id)
    except (EvidenceError, OSError, ValueError) as error:
        report["publication"] = {"status": "blocked", "paths": paths, "error": str(error)}
        return report, 2
    report["publication"] = {**result, "paths": paths}
    return report, 0


def record(request: Request, store: EvidenceStore) -> tuple[dict, int]:
    """Run `record`: one synchronization of the plan directory, the edit, the plan check, and one publication."""
    evidence = store.sync(request.plan.parent.as_posix())
    snapshot = Path(evidence["root"])
    plan_file, text = load_plan(snapshot, request, evidence["head"])
    report = new_report(request, evidence)
    text, report["appendedRows"] = edit_plan(text, request)
    paths = write_candidates(snapshot, request, plan_file, text)
    return finish(store, evidence, request, report, {"deliveryPlan": plan_check(plan_file)}, paths)


def close(
    request: Request,
    store: EvidenceStore,
    root: Path,
    base: str,
    projection_dir: str | None,
    allow_unrelated: bool,
    target_root: str | None = None,
) -> tuple[dict, int]:
    """Run `close`: one synchronization of the target, the run record, the edit, every check, and one publication.

    The local handoff check reads the record inside the snapshot, includes the
    plan and the handoff, and writes the state projection outside the checkout
    and the snapshot: to `projection_dir`, or to a temporary directory that it
    removes afterwards (`handoff_check`).
    """
    index = load_index(root)
    evidence = store.sync(request.target.as_posix())
    snapshot = Path(evidence["root"])
    plan_file, text = load_plan(snapshot, request, evidence["head"])
    record_path = (request.target / "runs" / f"{request.run_id}.json").as_posix()
    record_file = safe_file(snapshot, record_path)
    published = record_file.exists()
    if published and request.run_record is not None and not same_record(record_file.read_bytes(), request.run_record):
        raise DeliveryPlanRefusal(
            f"the run record {record_path} is already published on evidence head {evidence['head']} with other content;"
            ' run records are immutable: correct its metrics with `dev_run.py metrics --correction "<reason>"`'
        )
    if not published and request.run_record is None:
        raise DeliveryPlanError(f"the run record {record_path} is not published yet: give it with --run-record")
    report = new_report(request, evidence)
    text, report["appendedRows"] = edit_plan(text, request)
    includes = write_candidates(snapshot, request, plan_file, text)
    if not published:
        record_file.parent.mkdir(parents=True, exist_ok=True)
        record_file.write_bytes(request.run_record)
    report.update(runRecordPath=record_path, runRecordAlreadyPublished=published, projectionDir=projection_dir)
    run_check = validate_file(record_file, index)
    if run_check["valid"] and not published:
        run_check["errors"] = run_gate_errors(json.loads(record_file.read_text(encoding="utf-8")), record_file, root)
        run_check["valid"] = not run_check["errors"]
    checks = {
        "deliveryPlan": plan_check(plan_file),
        "runRecord": {"valid": run_check["valid"], "errors": run_check["errors"]},
        "localHandoff": handoff_check(root, record_file, base, includes, allow_unrelated, projection_dir, target_root),
    }
    return finish(store, evidence, request, report, checks, includes if published else [*includes, record_path])


def same_record(published: bytes, given: bytes) -> bool:
    """Whether two run records hold the same JSON, whatever their whitespace or line endings."""
    try:
        return json.loads(published.decode("utf-8")) == json.loads(given.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return published == given


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    record_command = commands.add_parser("record", help="Append ledger rows, update the session state, or add a phase handoff, then publish")
    close_command = commands.add_parser("close", help="Save the run record, append the close row, run every check, then publish")
    for command in (record_command, close_command):
        command.add_argument("--plan", required=True, metavar="PATH", help="Logical path logs/Development/.../plans/<run-id>/delivery-plan.md")
        command.add_argument(
            "--row",
            dest="rows",
            action="append",
            default=[],
            metavar="ROW",
            help='Ledger row "<stage>|<owner>|<context>|<outcome>|<evidence>", repeatable and appended in order',
        )
        command.add_argument(
            "--state",
            dest="states",
            action="append",
            default=[],
            metavar="FIELD=VALUE",
            help="Session state value, the field named as in the plan or in kebab case; repeatable",
        )
        command.add_argument("--handoff", metavar="PHASE=FILE", help="Phase handoff file, published as handoff-<phase>.md next to the plan")
        command.add_argument("--recorded-at", metavar="TIME", help="ISO-8601 time with a timezone for the new rows; defaults to the current UTC time")
        command.add_argument("--message", metavar="SUBJECT", help="Evidence commit subject; defaults to a docs(logs) subject")
        command.add_argument("--dry-run", action="store_true", help="Run every check and publish nothing")
        command.add_argument(
            "--repository-root",
            metavar="DIR",
            help="Agent Context checkout; defaults to this script's, and for the close handoff check to the working directory's worktree",
        )
    close_command.add_argument(
        "--run-record",
        metavar="FILE",
        help="Local run record of the plan's run, saved as runs/<run-id>.json; optional once that record is published",
    )
    close_command.add_argument(
        "--base", default="HEAD", metavar="COMMIT",
        help="Commit the run started from, for the local handoff check: of Agent Context, or of the target checkout for a run of another repository",
    )
    close_command.add_argument(
        "--target-root", metavar="DIR",
        help="Checkout of the run's target repository when it is not Agent Context; defaults to the working directory's when one of its remotes names it",
    )
    close_command.add_argument(
        "--projection-dir", metavar="DIR", help="Directory outside the checkout that keeps the derived state projection; else a removed temporary one"
    )
    close_command.add_argument("--allow-unrelated", action="store_true", help="List unrelated changed paths of the checkout without failing")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run one subcommand and map its outcome to the exit status that the module docstring defines.

    Errors before a report exists, and refusals, go to stderr; every report,
    including a failed check or a blocked publication, goes to stdout as JSON.
    """
    args = build_parser().parse_args(argv)
    root = Path(args.repository_root) if args.repository_root else CHECKOUT
    try:
        request = build_request(args)
        store = configured_store(root)
        if store is None:
            raise DeliveryPlanError(f"no evidence-store configuration under {root}; delivery plans are published only to the configured evidence store")
        if request.command == "record":
            report, code = record(request, store)
        else:
            handoff_root = handoff_checkout(args.repository_root)
            report, code = close(request, store, handoff_root, args.base, args.projection_dir, args.allow_unrelated, args.target_root)
    except DeliveryPlanRefusal as error:
        print(str(error), file=sys.stderr)
        return 1
    except (
        DeliveryPlanError,
        EvidenceError,
        DevRunError,
        PlanError,
        OSError,
        ValueError,
        KeyError,
        subprocess.SubprocessError,
        tarfile.TarError,
    ) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
