#!/usr/bin/env python3
"""Check the lines a change adds against the mechanical code-authoring rules.

`code-quality/authoring-rules.md` makes tests and JSX strict no-comment zones,
bans Jira keys from source comments and TODO/FIXME/HACK markers from SQL,
requires the canonical header before every non-test stored procedure, and
requires a foreign key or a denormalization comment for every new `*_Key`
column. This script decides the parser-decidable part of those rules on the
lines added from `--base` to `--head`, or to the working tree and untracked
files when `--head` is omitted:

- `test-comment`: a comment on an added line of a test file;
- `test-docstring`: an added line of a statement that is only a string
  literal, such as a docstring, in a Python test file; a string that is
  assigned, passed, or returned is test data and passes;
- `jsx-comment`: a `{/* ... */}` comment node on an added line of a `.jsx` or
  `.tsx` file, unless its `{` opens a block or an object: it follows `)`,
  `=>`, `=`, `:`, `(`, `,`, `[`, `try`, `else`, `finally`, `do`, `catch`, or
  `return`;
- `todo-marker`: TODO, FIXME, or HACK in an added comment of a SQL or test
  file, or in such a string;
- `jira-key-in-comment`: a Jira key in an added comment or such a string;
- `sql-procedure-header`: a non-test procedure with an added line in its
  statement, body, or header, whose statement lacks the six-field header
  immediately before it (blank lines aside), has a field missing, empty, or
  out of order, or leaves a signature parameter out of `Parameters`;
- `key-column-without-foreign-key`: an added `*_Key` column of a permanent
  table that is not a primary key, has no foreign key in its `CREATE TABLE` or
  an `ALTER TABLE` of that table, and has no comment on or above it saying the
  denormalization is intentional;
- `test-wall-clock-wait`: a fixed wait in the code of an added line of a test
  file: `time.sleep`, a non-zero `asyncio.sleep`, `sleep(...)`, `delay(<n>)`
  or `wait(<n>)`, `waitForTimeout`, `cy.wait(<n>)`, a promise resolved by
  `setTimeout`, `Thread.Sleep`, `Task.Delay`, `Start-Sleep`, or shell
  `sleep <n>`;
- `test-polling-loop`: a `while` or `until` line of a test file that reads the
  clock (`time.monotonic()`, `Date.now()`, `DateTime.Now`, a `Stopwatch`,
  `Get-Date`, `$(date ...)`, `$SECONDS`);
- `test-retry-or-timeout`: a retry or per-test timeout option of a test file:
  `pytest.mark.flaky` or `timeout`, `@flaky` or `@retry`, `jest.retryTimes`,
  `jest.setTimeout`, `test.setTimeout`, `this.retries` or `this.timeout`, a
  `retries:` count or a `timeout:`, `timeoutMs:` or `retry:` option on a test
  call, written there or in a constant of the file, a `[Retry]` or `[Timeout]`
  attribute, or a `Timeout =` test attribute argument;
- `test-untracked-skip`: an unconditional skip of a test file whose line names
  no tracking issue (`#12`, `owner/repo#12`, an `/issues/12` URL, or a Jira
  key): `pytest.mark.skip`, `unittest.skip`, `@skip`, `xit`, `xtest`,
  `xdescribe`, `it.skip`, `test.skip`, `describe.skip` or `fixme` called with
  a title or nothing (a call whose first argument is a condition is a
  conditional skip and passes), `[Ignore]`, a `Skip =` test attribute
  argument, or Pester `-Skip` without a condition;
- `test-mock-std-stream`: a Python test file that replaces `sys.stdin`,
  `sys.stdout` or `sys.stderr` with a `Mock`, `MagicMock`, `AsyncMock`,
  `NonCallableMock`, `NonCallableMagicMock` or `create_autospec` result: as
  the value of `patch.object(sys, "<stream>", ...)`, `<x>.setattr(sys,
  "<stream>", ...)`, `<x>.setattr("[<module>.]sys.<stream>", ...)` or
  `patch("[<module>.]sys.<stream>", ...)`, as their `new=` argument or
  `new_callable` factory, through a name the same function assigns such a
  result to (or the module, when the function does not bind that name itself,
  as a parameter, assignment, `with ... as`, `for` target or the like), by the
  `MagicMock` such a patch makes without a value, or by assignment to
  `sys.<stream>`. A mock held in an attribute or bound by `with ... as` is
  not followed. A mock answers `fileno()` and `isatty()` with mocks, and on
  Linux Python 3.14 `argparse` passes `sys.stdout.fileno()` to `os.isatty`;
  use an `io.StringIO`, or an `io.TextIOWrapper` over an `io.BytesIO` for a
  `buffer`;
- `stale-bootstrap-block`: a generated shared bootstrap block of a client
  fragment under `setup/` that the change leaves unlike its source.

Comments are found by a per-language scanner that skips string literals, and
quoted scalars in YAML: JavaScript, TypeScript, and C#; Python; SQL;
PowerShell; shell and YAML. Other files are not checked. Python test files
are also parsed with `ast` for their string statements. A test file has a
`test`, `tests`, or `__tests__` directory in its path, a `spec` or `specs`
directory unless it is YAML, a C# test project directory such as
`Orders.Tests` or `Orders.UnitTests`, or a name like `test_*.py`,
`*_test.py`, `*.test.ts`, `*.spec.tsx`, `*Tests.cs`, or `*.Tests.ps1`. A SQL
procedure named `SetUp`, or `test` followed by a space, an underscore, a
digit, or an upper-case letter, in any case, follows the tSQLt conventions
and is a test procedure.

The four test timing rules read the line with its comments and string
literals blanked, so a command or a call quoted as test data passes; a skip's
issue reference may sit in its reason string. A JavaScript regular expression
literal is blanked too, but only between an opening bracket, punctuation such
as `=` or `,`, or a keyword such as `return`, and a closing bracket, punctuation
such as `.` or `,`, a comment or the end of the line. Elsewhere, as after `)`,
`}` or `+`, or before `+`, `<`, `as` or `in`, a literal that holds a quote or an
unbalanced bracket can hide a limit constant that a call over several lines
takes after it. So can a literal with a character class of over 200 characters
or after a comment of over 400, and type arguments of a test call that hold a
parenthesis or over 500 characters. In rare cases the closing slash of such a
literal and a later slash of its line read as another literal, which can hide
what follows.

Comments on nested functions, whether non-trivial code needs documentation,
TSDoc content, magic values, a polling loop that reads no clock, and a
conditional skip or expected failure that hides debt still need a reviewer:
they depend on structure or judgment this check does not decide. Lines of a shell heredoc
or of JSX text in a test file can read as comments; a procedure changed only
by deleted lines is not checked; a Python test file that does not parse has
no `test-docstring` finding; and a UTF-16 file is skipped as binary.

Usage:
  python scripts/check_authoring_rules.py --repository <checkout> --base origin/main
  python scripts/check_authoring_rules.py --repository <checkout> --base <sha> --head HEAD

Exit status: 0 without findings, 1 with findings, 2 on invalid arguments, an
unreadable file, or a Git failure.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
import warnings
from pathlib import Path, PurePosixPath

from scan_sensitive_content import ScanError, added_lines, decode_text, read_text, repository_top
from validate_commit_message import jira_keys
from script_helpers import run_bounded

LANGUAGES = {
    **dict.fromkeys((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts", ".cs"), "c"),
    ".py": "python",
    ".sql": "sql",
    **dict.fromkeys((".ps1", ".psm1"), "powershell"),
    **dict.fromkeys((".sh", ".bash"), "shell"),
    **dict.fromkeys((".yml", ".yaml"), "yaml"),
}
JSX_SUFFIXES = (".jsx", ".tsx")
TEST_DIRECTORIES = {"test", "tests", "__tests__"}
SPEC_DIRECTORIES = {"spec", "specs"}
TEST_PROJECT_DIRECTORY = re.compile(r"\.(?:unit|integration)?tests?$", re.I)
TEST_NAME = re.compile(r"^test_.+\.py$|_test\.py$|\.(?:test|spec)\.[cm]?[jt]sx?$|\.Tests\.ps1$", re.I)
TEST_CLASS_FILE = re.compile(r"(?:Tests?|Spec)\.cs$")
MARKER = re.compile(r"\b(?:TODO|FIXME|HACK)\b")
# C# raw strings close on as many quotes as they open with; verbatim strings span lines and double a quote instead of escaping it.
CSHARP_RAW_STRING = re.compile(r'\$*("{3,})')
CSHARP_VERBATIM_STRING = re.compile(r'(?:\$+@|@\$*)"')
PROCEDURE = re.compile(r"^[ \t]*(?:CREATE[ \t]+OR[ \t]+ALTER|CREATE|ALTER)[ \t]+PROC(?:EDURE)?[ \t]+(?P<name>[^\s(;]+)", re.I | re.M)
BATCH_END = re.compile(r"^[ \t]*GO[ \t]*$", re.I | re.M)
BODY_AS = re.compile(r"(?<![@\w])AS\b", re.I)
EXECUTE_AS = re.compile(r"\bEXEC(?:UTE)?\s*$", re.I)
PARAMETER_BEFORE = re.compile(r"@\w+\s*$")
TEST_PROCEDURE = re.compile(r"^(?i:test)(?:[\s_\dA-Z]|$)|^(?i:setup)$")
BLOCK_BEFORE_BRACE = re.compile(r"(?:[)=:(,\[]|=>|\b(?:try|else|finally|do|catch|return))\s*$")
HEADER_RULE = re.compile(r"^\s*--\s*={10,}\s*$")
HEADER_FIELDS = ("Purpose", "Parameters", "Returns", "Exceptions", "Dependencies", "Sentinel values")
FIELD_LINE = re.compile(r"^\s*--\s*(?P<field>" + "|".join(HEADER_FIELDS) + r"):\s*(?P<rest>.*)$")
CONTENT_LINE = re.compile(r"^\s*--\s?(?P<text>.*)$")
TABLE_NAME = r"(?P<name>(?:\[[^\]]+\]|[\w#@]+)(?:\s*\.\s*(?:\[[^\]]+\]|[\w#@]+))*)"
CREATE_TABLE = re.compile(r"\bCREATE\s+TABLE\s+" + TABLE_NAME + r"\s*\(", re.I)
ALTER_TABLE_ADD = re.compile(r"\bALTER\s+TABLE\s+" + TABLE_NAME + r"\s+ADD\s+(?!CONSTRAINT\b)", re.I)
ALTER_TABLE = re.compile(r"\bALTER\s+TABLE\s+" + TABLE_NAME, re.I)
STATEMENT_START = re.compile(r"\n[ \t]*(?:GO|ALTER|CREATE|INSERT|UPDATE|DELETE|MERGE|EXEC|EXECUTE|IF|BEGIN|END|DECLARE|SELECT|PRINT|SET|DROP)\b|;", re.I)
KEY_COLUMN = re.compile(r"^\[?(?P<column>\w+_Key)\]?\s+\[?\w")
NOT_A_COLUMN = re.compile(r"^(?:CONSTRAINT|PRIMARY|FOREIGN|UNIQUE|CHECK|INDEX|PERIOD)\b", re.I)
WAIT, POLL, RETRY, SKIP = "test-wall-clock-wait", "test-polling-loop", "test-retry-or-timeout", "test-untracked-skip"
MOCK_STREAM = "test-mock-std-stream"
STALE_BOOTSTRAP = "stale-bootstrap-block"
STD_STREAMS = {"stdin", "stdout", "stderr"}
MOCK_FACTORIES = {"Mock", "MagicMock", "AsyncMock", "NonCallableMock", "NonCallableMagicMock", "create_autospec"}
LIMIT_CONSTANT = re.compile(
    r"\b(?:const|let|var)\s+(\w+)\s*(?::[^={}\n]+)?=\s*\{(?:[^{}]|\{[^{}]*\})*?\b(?:timeout(?:Ms)?|retry)\s*:"
)
TEST_CALL = re.compile(r"\b(?:it|test|describe)(?:\.\w+)*\s*(?:<[^()]{0,500}>\s*)?\(")
NEXT_CALL = re.compile(r"\s*\(")
# The text before a JavaScript regular expression literal; elsewhere a slash is a division or closes a JSX tag.
BEFORE_REGEX = re.compile(r"(?:[(,=:\[&|?{;]|=>|(?<![\w)\]])!|(?<![.\w$])(?:return|typeof|case|throw|yield))\s*$")
REGEX_LITERAL = re.compile(r"/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n]){0,200}\]|[^/\\\[\n])+/[dgimsuvy]*(?=\s*(?:[,;.:?)\]}&|=!]|//|/\*|$))", re.M)
# Each dialect's timing patterns, matched against a code line whose comments and strings are blanked.
TIMING = {
    "python": (
        (WAIT, re.compile(r"(?<![\w.])(?<!def )(?:(?:time|asyncio)\.)?sleep\s*\((?!\s*0\s*\))")),
        (POLL, re.compile(r"^\s*while\b.*\b(?:time\.(?:time|monotonic|perf_counter)|datetime\.(?:now|utcnow))\s*\(")),
        (RETRY, re.compile(r"\bmark\.(?:flaky|timeout)\b|^\s*@(?:flaky|retry)\b")),
        (SKIP, re.compile(r"\bmark\.skip\b|\bunittest\.skip\b|^\s*@skip\b")),
    ),
    "js": (
        (
            WAIT,
            re.compile(
                r"\bwaitForTimeout\s*\(|\bcy\.wait\s*\(\s*\d|(?<![\w.])(?:sleep|delay|wait)\s*\(\s*\d"
                r"|\bnew\s+Promise\b.*\bsetTimeout\s*\("
            ),
        ),
        (POLL, re.compile(r"\bwhile\s*\(.*\b(?:Date|performance)\.now\s*\(")),
        (
            RETRY,
            re.compile(
                r"\bjest\.(?:retryTimes|setTimeout)\s*\(|\b(?:test|it|describe)\.setTimeout\s*\(|\bthis\.(?:retries|timeout)\s*\("
                r"|\bretries\s*:\s*\d|\b(?:it|test|describe)(?:\.\w+)*\s*\((?:[^(){}]*|.*[)}]\s*,\s*)\{(?:[^{}]|\{[^{}]*\})*?\b(?:timeout(?:Ms)?|retry)\s*:"
            ),
        ),
        (SKIP, re.compile(r"(?<![\w.])(?:x(?:it|test|describe)|(?:it|test|describe|context|suite)\.(?:skip|fixme))\s*\(")),
    ),
    "csharp": (
        (WAIT, re.compile(r"\bThread\.Sleep\s*\(|\bTask\.Delay\s*\(")),
        (POLL, re.compile(r"\bwhile\s*\(.*(?:\bDateTime(?:Offset)?\.(?:Utc)?Now\b|\bStopwatch\b|\.Elapsed\b)")),
        (
            RETRY,
            re.compile(r"\[\s*(?:\w+\.)*(?:Retry\w*|Timeout)\s*[(\],]|\[\s*(?:Fact|Theory|Test\w*)\b[^\]]*\bTimeout\s*="),
        ),
        (SKIP, re.compile(r"\[\s*(?:\w+\.)*Ignore\s*[(\],]|\[\s*(?:Fact|Theory|Test\w*)\b[^\]]*\bSkip\s*=")),
    ),
    "powershell": (
        (WAIT, re.compile(r"(?<![\w$-])(?<!function )(?<!mock )(?<!-commandname )(?:Start-Sleep|sleep)\b", re.I)),
        (POLL, re.compile(r"\b(?:while|until)\b.*(?:\bGet-Date\b|\[DateTime\]::(?:Utc)?Now|\bStopwatch\b|\.Elapsed\b)", re.I)),
        (SKIP, re.compile(r"\s-Skip\b(?!:)|\bSet-ItResult\s+-Skipped\b", re.I)),
    ),
    "shell": (
        (WAIT, re.compile(r"(?<![\w-])sleep\s+[\d.]")),
        (POLL, re.compile(r"\b(?:while|until)\b.*(?:\$\(\s*date\b|\$SECONDS\b)")),
    ),
}
ISSUE_REFERENCE = re.compile(r"(?:\b[\w.-]+/[\w.-]+)?(?<!&)#\d+\b|/issues/\d+\b")
# A name that says the wait is the case's subject (test files may not carry comments): `time.sleep(REAL_TIME_LEASE_TTL)`.
REAL_TIME_NAME = re.compile(r"\b(?:REAL_TIME_|real_time_|RealTime)\w+")
# A JavaScript skip whose first argument is a title, or none, skips unconditionally.
TITLE_OR_NOTHING = re.compile(r"\s*(?:['\"`]|\))")


class AuthoringError(RuntimeError):
    """A check that cannot run."""


class Scan:
    """The comments of one file, and its text with comments and strings blanked."""

    def __init__(self, text: str, language: str, csharp: bool = False):
        self.text = text
        self.csharp = csharp
        self.code = list(text)
        self.comments: dict[int, list[tuple[str, bool]]] = {}
        self.literal_end = 0
        self._scan(language)
        self.code = "".join(self.code)

    def _blank(self, start: int, end: int) -> None:
        for index in range(start, end):
            if self.code[index] != "\n":
                self.code[index] = " "

    def _comment(self, start: int, end: int, jsx: bool = False) -> int:
        line = self.text.count("\n", 0, start) + 1
        for offset, part in enumerate(self.text[start:end].split("\n")):
            self.comments.setdefault(line + offset, []).append((part, jsx))
        self._blank(start, end)
        return end

    def _string(self, start: int, end: int) -> int:
        self._blank(start, end)
        self.literal_end = end
        return end

    def _until(self, token: str, start: int) -> int:
        end = self.text.find(token, start)
        return len(self.text) if end < 0 else end + len(token)

    def _line_end(self, start: int) -> int:
        end = self.text.find("\n", start)
        return len(self.text) if end < 0 else end

    def _jsx_brace(self, index: int) -> bool:
        """Return whether the comment at `index` directly follows a `{` that does not open a block or an object."""
        index -= 1
        while index >= 0 and self.text[index] in " \t":
            index -= 1
        if index < 0 or self.text[index] != "{":
            return False
        return not BLOCK_BEFORE_BRACE.search(self.text[max(0, index - 80) : index])

    def _yaml_scalar_start(self, index: int) -> bool:
        """Return whether a quote at `index` starts a YAML scalar: first on its line, or after `:`, `-`, `?`, `[`, `{`, or `,`."""
        before = self.text[self.text.rfind("\n", 0, index) + 1 : index].rstrip(" \t")
        return not before or before.endswith((":", "-", "?", "[", "{", ","))

    def _quoted(self, start: int, quote: str, escape: str | None, multiline: bool) -> int:
        """Return the end of the literal opened at `start`; `escape` equal to `quote` means a doubled quote."""
        index = start + 1
        while index < len(self.text):
            character = self.text[index]
            if escape is not None and escape != quote and character == escape:
                index += 2
            elif character == quote and escape == quote and self.text.startswith(quote * 2, index):
                index += 2
            elif character == quote:
                return index + 1
            elif character == "\n" and not multiline:
                return index
            else:
                index += 1
        return len(self.text)

    def _regex(self, index: int) -> re.Match[str] | None:
        """Return the regular expression literal that the slash at `index` opens, if it opens one."""
        before = "".join(self.code[max(self.literal_end, index - 400) : index])
        return REGEX_LITERAL.match(self.text, index) if BEFORE_REGEX.search(before) else None

    def _scan(self, language: str) -> None:
        """Record each comment and blank comments and string literals, in one pass.

        A `#` starts a comment anywhere in Python and PowerShell, but only
        after whitespace in shell and YAML, where `$#` and `a#b` are not
        comments. A shebang line is skipped.
        """
        text, index = self.text, 0
        if text.startswith("#!"):
            index = self._line_end(0)
        while index < len(text):
            pair, character = text[index : index + 2], text[index]
            if language in ("c", "sql") and pair == "/*":
                index = self._comment(index, self._until("*/", index + 2), self._jsx_brace(index))
            elif (language == "c" and pair == "//") or (language == "sql" and pair == "--"):
                index = self._comment(index, self._line_end(index))
            elif language == "c" and character == "\\":
                index = self._string(index, min(index + 2, len(text)))
            elif language == "c" and character == "/" and (literal := self._regex(index)):
                index = self._string(index, literal.end())
            elif language == "powershell" and pair == "<#":
                index = self._comment(index, self._until("#>", index + 2))
            elif language == "powershell" and pair in ('@"', "@'") and text[index + 2 : index + 3] == "\n":
                index = self._string(index, self._until("\n" + pair[1] + "@", index + 2))
            elif character == "#" and (
                language in ("python", "powershell") or (language in ("shell", "yaml") and (index == 0 or text[index - 1] in " \t\n"))
            ):
                index = self._comment(index, self._line_end(index))
            elif language == "python" and character in "\"'" and text.startswith(character * 3, index):
                index = self._string(index, self._until(character * 3, index + 3))
            elif self.csharp and (raw := CSHARP_RAW_STRING.match(text, index)):
                index = self._string(index, self._until(raw[1], raw.end()))
            elif self.csharp and (verbatim := CSHARP_VERBATIM_STRING.match(text, index)):
                index = self._string(index, self._quoted(verbatim.end() - 1, '"', '"', True))
            elif language == "c" and character in "\"'`":
                index = self._string(index, self._quoted(index, character, "\\", character == "`"))
            elif language == "python" and character in "\"'":
                index = self._string(index, self._quoted(index, character, "\\", False))
            elif language == "sql" and character == "'":
                index = self._string(index, self._quoted(index, "'", "'", True))
            elif language == "powershell" and character in "\"'":
                index = self._string(index, self._quoted(index, character, "`" if character == '"' else "'", True))
            elif language == "shell" and character in "\"'":
                index = self._string(index, self._quoted(index, character, "\\" if character == '"' else None, True))
            elif language == "yaml" and character in "\"'" and self._yaml_scalar_start(index):
                index = self._string(index, self._quoted(index, character, "\\" if character == '"' else "'", True))
            else:
                index += 1


def is_test_path(path: str) -> bool:
    """Return whether `path` is a test file by its directories or its name."""
    parts = PurePosixPath(path).parts
    directories = [part.lower() for part in parts[:-1]]
    yaml = LANGUAGES.get(PurePosixPath(path).suffix.lower()) == "yaml"
    return (
        any(part in TEST_DIRECTORIES or TEST_PROJECT_DIRECTORY.search(part) for part in directories)
        or (not yaml and any(part in SPEC_DIRECTORIES for part in directories))
        or bool(TEST_NAME.search(parts[-1]) or TEST_CLASS_FILE.search(parts[-1]))
    )


def string_statements(text: str) -> dict[int, list[str]]:
    """Return the text on each line of each statement that is only a string literal.

    Such a statement, a docstring or a string left between statements,
    documents like a comment; a string that is assigned, passed, or returned
    is data. Each carriage return is read as a space, because the parser
    breaks lines on it and Git does not. A file that does not parse has none.
    """
    source = text.replace("\r", " ")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return {}
    lines: dict[int, list[str]] = {}
    for node in ast.walk(tree):
        value = node.value if isinstance(node, ast.Expr) else None
        if isinstance(value, ast.JoinedStr) or (isinstance(value, ast.Constant) and isinstance(value.value, str)):
            for offset, part in enumerate((ast.get_source_segment(source, node) or "").split("\n")):
                lines.setdefault(node.lineno + offset, []).append(part)
    return lines


def comment_findings(path: str, scan: Scan, added: set[int], test: bool, language: str, strings: dict[int, list[str]]) -> list[dict]:
    findings = []
    for number in sorted(added):
        rules: dict[str, str | None] = {}
        notes = [(comment, jsx, "test-comment") for comment, jsx in scan.comments.get(number, [])]
        notes += [(part, False, "test-docstring") for part in strings.get(number, [])]
        for comment, jsx, rule in notes:
            if test:
                rules.setdefault(rule, None)
            if jsx and path.endswith(JSX_SUFFIXES):
                rules.setdefault("jsx-comment", None)
            if (test or language == "sql") and MARKER.search(comment):
                rules.setdefault("todo-marker", None)
            keys = jira_keys(comment)
            if keys:
                rules["jira-key-in-comment"] = ", ".join(keys)
        findings += [finding(path, number, rule, detail) for rule, detail in rules.items()]
    return findings


def finding(path: str, line: int, rule: str, detail: str | None = None) -> dict:
    result: dict[str, object] = {"path": path, "line": line, "rule": rule}
    if detail:
        result["detail"] = detail
    return result


def header_problems(lines: list[str], statement: int) -> tuple[int, list[str], str]:
    """Return the first header line, the header problems, and the `Parameters` text of the procedure at `statement`."""
    index = statement - 2
    while index >= 0 and not lines[index].strip():
        index -= 1
    if index < 0 or not HEADER_RULE.match(lines[index]):
        return statement, ["no header immediately before the statement"], ""
    closing, index = index, index - 1
    while index >= 0 and not HEADER_RULE.match(lines[index]):
        index -= 1
    if index < 0:
        return statement, ["the header has no opening rule"], ""
    fields: list[tuple[str, list[str]]] = []
    for line in lines[index + 1 : closing]:
        match = FIELD_LINE.match(line)
        if match:
            fields.append((match["field"], [match["rest"].strip()]))
        elif fields:
            content = CONTENT_LINE.match(line)
            fields[-1][1].append(content["text"].strip() if content else line.strip())
    found = [name for name, _ in fields]
    problems = [f"missing {name}" for name in HEADER_FIELDS if name not in found]
    present = [name for name in HEADER_FIELDS if name in found]
    if [name for name in found if name in HEADER_FIELDS] != present:
        problems.append("fields out of the canonical order")
    for name, content in fields:
        text = " ".join(part for part in content if part)
        if not text or re.fullmatch(r"<[^>]*>(?:\s*<[^>]*>)*", text):
            problems.append(f"empty {name}")
    parameters = " ".join(" ".join(content) for name, content in fields if name == "Parameters")
    return index + 1, problems, parameters


def procedure_findings(path: str, scan: Scan, added: set[int]) -> list[dict]:
    """Return a finding for each changed non-test procedure whose header is missing or incomplete.

    A procedure runs from its statement to the next `GO` line, the next
    procedure statement, or the end of the file; it changed when an added line
    falls in it or in its header.
    """
    lines, code = scan.text.split("\n"), scan.code
    matches = list(PROCEDURE.finditer(code))
    findings = []
    for position, match in enumerate(matches):
        if TEST_PROCEDURE.search(match["name"].split(".")[-1].strip('[]"')):
            continue
        statement = code.count("\n", 0, match.start()) + 1
        limit = matches[position + 1].start() if position + 1 < len(matches) else len(code)
        batch_end = BATCH_END.search(code, match.end(), limit)
        end_offset = batch_end.start() if batch_end else limit
        end = code.count("\n", 0, max(end_offset - 1, match.start())) + 1
        first, problems, parameters = header_problems(lines, statement)
        if not any(first <= number <= end for number in added):
            continue
        body = signature_end(code, match.end(), end_offset)
        declared = re.findall(r"(?<![@\w])@\w+", code[match.end() : body]) if body is not None else []
        problems += [
            f"parameter {name} is not documented"
            for name in dict.fromkeys(declared)
            if not re.search(re.escape(name) + r"\b", parameters, re.I)
        ]
        if problems:
            findings.append(finding(path, statement, "sql-procedure-header", "; ".join(problems)))
    return findings


def signature_end(code: str, start: int, end: int) -> int | None:
    """Return where the body's `AS` starts.

    It is the first `AS` after the procedure name that neither follows a
    parameter name, as in `@Key AS INT`, nor belongs to `EXECUTE AS`.
    """
    for match in BODY_AS.finditer(code, start, end):
        before = code[max(start, match.start() - 140) : match.start()]
        if not EXECUTE_AS.search(before) and not PARAMETER_BEFORE.search(before):
            return match.start()
    return None


def _table(name: str) -> str:
    return name.split(".")[-1].strip().strip("[]").lower()


def _top_level_segments(code: str, start: int, end: int, opening: str = "(", closing: str = ")") -> list[tuple[int, str]]:
    segments, depth, segment_start = [], 0, start
    for index in range(start, end):
        character = code[index]
        if character in opening:
            depth += 1
        elif character in closing:
            depth -= 1
        elif character == "," and depth == 0:
            segments.append((segment_start, code[segment_start:index]))
            segment_start = index + 1
    segments.append((segment_start, code[segment_start:end]))
    return segments


def _closing_parenthesis(code: str, opening: int) -> int:
    depth = 0
    for index in range(opening, len(code)):
        if code[index] == "(":
            depth += 1
        elif code[index] == ")":
            depth -= 1
            if depth == 0:
                return index
    return len(code)


def key_column_findings(path: str, scan: Scan, added: set[int]) -> list[dict]:
    """Return a finding for each added `*_Key` column of a permanent table without a key or a reason.

    A table-level key counts when it is in the column's own `CREATE TABLE`
    or in an `ALTER TABLE` of the same table. A comment explains the column
    when it is on the column's line or fills the line above it.
    """
    code = scan.code
    code_lines = code.split("\n")
    blocks = []
    for match in CREATE_TABLE.finditer(code):
        opening = match.end() - 1
        blocks.append((match["name"], opening + 1, _closing_parenthesis(code, opening)))
    for match in ALTER_TABLE_ADD.finditer(code):
        stop = STATEMENT_START.search(code, match.end())
        blocks.append((match["name"], match.end(), stop.start() if stop else len(code)))
    alterations: dict[str, list[str]] = {}
    for match in ALTER_TABLE.finditer(code):
        stop = STATEMENT_START.search(code, match.end())
        alterations.setdefault(_table(match["name"]), []).append(code[match.end() : stop.start() if stop else len(code)])
    findings = []
    for name, start, end in blocks:
        if name.split(".")[-1].strip("[]").startswith(("#", "@")):
            continue
        for offset, segment in _top_level_segments(code, start, end):
            stripped = segment.lstrip()
            column = KEY_COLUMN.match(stripped)
            if not column or NOT_A_COLUMN.match(stripped):
                continue
            number = code.count("\n", 0, offset + len(segment) - len(stripped)) + 1
            if number not in added:
                continue
            key = re.escape(column["column"])
            if re.search(r"\bREFERENCES\b|\bPRIMARY\s+KEY\b|\bIDENTITY\b", stripped, re.I):
                continue
            scope = "\n".join([code[start:end], *alterations.get(_table(name), [])])
            if re.search(r"\b(?:FOREIGN|PRIMARY)\s+KEY\s*(?:\w+\s*)?\([^)]*\[?\b" + key + r"\b", scope, re.I):
                continue
            above = scan.comments.get(number - 1, []) if number > 1 and not code_lines[number - 2].strip() else []
            nearby = scan.comments.get(number, []) + above
            if any(re.search(r"denormali[sz]", comment, re.I) for comment, _ in nearby):
                continue
            findings.append(finding(path, number, "key-column-without-foreign-key", column["column"]))
    return findings


def limit_constant_findings(path: str, code: str, added: set[int]) -> list[dict]:
    """Return a finding for each JavaScript test call that takes a constant holding a timeout or retry option.

    The constant is an argument of the call after its title, or spread in an
    object that is one. The arguments of `test.each(rows)(...)` are those of its
    last call. The line of the constant decides whether it is added. A call on
    one line is also matched as text, because an unrecognized regular
    expression can hide where the call ends.
    """
    names = LIMIT_CONSTANT.findall(code)
    if not names:
        return []
    constant = f"({'|'.join(names)})"
    one_line = re.compile(
        rf"\b(?:it|test|describe)(?:\.\w+)*\s*\((?:[^(){{}}]*,\s*{constant}\s*[,)]|.*[)}}]\s*,\s*{constant}\s*\)\s*;?\s*$)"
    )
    found = {}
    for number, line in enumerate(code.split("\n"), 1):
        if number in added and (match := one_line.search(line)):
            found[number] = match[1] or match[2]
    limit = re.compile(rf"\s*(?:\{{(?:[^{{}}]|\{{[^{{}}]*\}})*?\.\.\.\s*)?{constant}\s*(?:[,}}]|$)")
    for call in TEST_CALL.finditer(code):
        opening = call.end() - 1
        closing = _closing_parenthesis(code, opening)
        while following := NEXT_CALL.match(code, closing + 1):
            opening = following.end() - 1
            closing = _closing_parenthesis(code, opening)
        for start, argument in _top_level_segments(code, opening + 1, closing, "([{", ")]}")[1:]:
            match = limit.match(argument)
            number = code.count("\n", 0, start + match.start(1)) + 1 if match else 0
            if number in added:
                found[number] = match[1]
    return [finding(path, number, RETRY, name) for number, name in found.items()]


def timing_findings(path: str, scan: Scan, added: set[int], dialect: str) -> list[dict]:
    """Return a finding for each fixed wait, clock-polling loop, retry or timeout option, and untracked skip on an added line.

    A skip passes when its line names a tracking issue or, in JavaScript, when
    its first argument is a condition rather than a title. A wait or polling loop
    passes when its line names a `REAL_TIME_*`, `real_time_*` or `RealTime*` value, the way to state that real time is the case's subject.
    """
    code_lines, text_lines = scan.code.split("\n"), scan.text.split("\n")
    findings = limit_constant_findings(path, scan.code, added) if dialect == "js" else []
    for number in sorted(added):
        if number > len(code_lines):
            continue
        code, text = code_lines[number - 1], text_lines[number - 1]
        for rule, pattern in TIMING.get(dialect, ()):
            match = pattern.search(code)
            if not match:
                continue
            if rule == SKIP and (
                ISSUE_REFERENCE.search(text, 0 if dialect == "powershell" else match.start())
                or jira_keys(text)
                or (dialect == "js" and not TITLE_OR_NOTHING.match(text, match.end()))
            ):
                continue
            if rule in (WAIT, POLL) and REAL_TIME_NAME.search(code):
                continue
            findings.append(finding(path, number, rule, match.group(0).strip()))
    return findings


def _callee(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else None


def _is_mock(node: ast.AST | None, mocked: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in mocked
    return isinstance(node, ast.Call) and _callee(node.func) in MOCK_FACTORIES


def _stream_patch(node: ast.AST) -> tuple[str, ast.AST | None, ast.AST | None] | None:
    """The stream, value and `new_callable` of a patch of `sys.<stream>`, else None."""
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Attribute) and target.attr in STD_STREAMS and _callee(target.value) == "sys":
                return target.attr, node.value, None
        return None
    if not isinstance(node, ast.Call):
        return None
    keywords = {keyword.arg: keyword.value for keyword in node.keywords if keyword.arg}
    arguments, function = node.args, node.func
    patch_object = isinstance(function, ast.Attribute) and function.attr == "object" and _callee(function.value) == "patch"
    if _callee(function) == "setattr" and arguments and isinstance(arguments[0], ast.Constant):
        if len(arguments) < 2 or not isinstance(arguments[0].value, str):
            return None
        prefix, _, stream = arguments[0].value.rpartition(".")
        if prefix != "sys" and not prefix.endswith(".sys"):
            return None
        rest = arguments[1:]
    elif patch_object or _callee(function) == "setattr":
        if len(arguments) < 2 or _callee(arguments[0]) != "sys" or not isinstance(arguments[1], ast.Constant):
            return None
        stream, rest = arguments[1].value, arguments[2:]
        if not patch_object and not rest:
            return None
    elif _callee(function) == "patch" and arguments and isinstance(arguments[0], ast.Constant):
        name, rest = arguments[0].value, arguments[1:]
        prefix, _, stream = name.rpartition(".") if isinstance(name, str) else ("", "", None)
        if prefix != "sys" and not prefix.endswith(".sys"):
            return None
    else:
        return None
    if stream not in STD_STREAMS:
        return None
    return stream, rest[0] if rest else keywords.get("new"), keywords.get("new_callable")


def std_stream_mock_findings(path: str, text: str, added: set[int]) -> list[dict]:
    """Return a finding for each patch or assignment on an added line that puts a mock in place of a standard stream."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text.replace("\r", " "))
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return []
    scopes: dict[ast.AST, ast.AST] = {}
    for scope in ast.walk(tree):
        if isinstance(scope, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for child in ast.walk(scope):
                if child is not scope:
                    scopes[child] = scope
    comprehension_names = {
        id(name)
        for comprehension in ast.walk(tree) if isinstance(comprehension, ast.comprehension)
        for name in ast.walk(comprehension.target)
    }
    mocked: dict[ast.AST, set[str]] = {}
    assigned: dict[ast.AST, set[str]] = {}
    declared_global: dict[ast.AST, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and id(node) not in comprehension_names:
            assigned.setdefault(scopes.get(node, tree), set()).add(node.id)
        elif isinstance(node, ast.Global):
            declared_global.setdefault(scopes.get(node, tree), set()).update(node.names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            arguments = node.args
            every = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs, arguments.vararg, arguments.kwarg]
            assigned.setdefault(node, set()).update(argument.arg for argument in every if argument is not None)
        if isinstance(node, ast.Assign) and _is_mock(node.value, set()):
            names = {target.id for target in node.targets if isinstance(target, ast.Name)}
            mocked.setdefault(scopes.get(node, tree), set()).update(names)

    def visible(scope: ast.AST) -> set[str]:
        """Mock names of `scope`, plus those of its enclosing scopes that `scope` does not bind itself."""
        own = mocked.get(scope, set())
        if scope is tree:
            return own
        declared = declared_global.get(scope, set())
        local = assigned.get(scope, set()) - declared
        enclosing = visible(scopes.get(scope, tree))
        return own | (enclosing - local) | (mocked.get(tree, set()) & declared)

    findings = []
    for node in ast.walk(tree):
        patched = _stream_patch(node)
        if patched is None or not added.intersection(range(node.lineno, (node.end_lineno or node.lineno) + 1)):
            continue
        stream, value, factory = patched
        if value is None:
            mock_value = factory is None or _callee(factory) in MOCK_FACTORIES
        else:
            mock_value = _is_mock(value, visible(scopes.get(node, tree)))
        if mock_value:
            findings.append(finding(path, node.lineno, MOCK_STREAM, f"sys.{stream}"))
    return findings


def check_file(path: str, text: str, added: set[int]) -> list[dict]:
    language = LANGUAGES.get(PurePosixPath(path).suffix.lower())
    if language is None:
        return []
    csharp = PurePosixPath(path).suffix.lower() == ".cs"
    scan = Scan(text.replace("\r\n", "\n").removeprefix("\ufeff"), language, csharp)
    test = is_test_path(path)
    strings = string_statements(scan.text) if test and language == "python" else {}
    findings = comment_findings(path, scan, added, test, language, strings)
    if test:
        findings += timing_findings(path, scan, added, ("csharp" if csharp else "js") if language == "c" else language)
    if test and language == "python":
        findings += std_stream_mock_findings(path, scan.text, added)
    if language == "sql" and not test:
        findings += procedure_findings(path, scan, added) + key_column_findings(path, scan, added)
    return sorted(findings, key=lambda item: (item["line"], item["rule"]))


def _file_text(root: Path, path: str, head: str | None) -> str | None:
    if head is None:
        return read_text(root / path)
    try:
        completed = run_bounded(["git", "-C", str(root), "show", f"{head}:{path}"], binary=True)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AuthoringError(f"git show {head}:{path} failed: {exc}") from exc
    if completed.returncode != 0:
        raise AuthoringError(f"git show {head}:{path} failed: {completed.stderr.decode('utf-8', 'replace').strip()}")
    return decode_text(completed.stdout)


def bootstrap_findings(root: Path, base: str, head: str | None) -> list[dict]:
    """A generated shared bootstrap block that the change leaves unlike its source, a deletion-only edit included."""
    if not (root / "setup/shared/bootstrap-common.md").is_file():
        return []
    revisions = [base, head] if head else [base]
    command = ["git", "-C", str(root), "diff", "--name-only", "--no-renames", "--no-relative", *revisions, "--", ":/setup"]
    try:
        changed = run_bounded(command, binary=True)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AuthoringError(f"git diff failed: {exc}") from exc
    if changed.returncode != 0:
        raise AuthoringError(f"git diff failed: {changed.stderr.decode('utf-8', 'replace').strip()}")
    if not changed.stdout.strip():
        return []
    import render_bootstrap_fragments as bootstrap

    paths = set(changed.stdout.decode("utf-8", "replace").splitlines())
    if paths.isdisjoint([bootstrap.COMMON, *(client[0] for client in bootstrap.CLIENTS)]):
        return []
    def present(path: str) -> str | None:
        """The file's text, or None when it does not exist; a file that exists and cannot be read fails the check."""
        if head is None:
            if not (root / path).is_file():
                return None
        else:
            try:
                listed = run_bounded(["git", "-C", str(root), "ls-tree", "--name-only", head, "--", path], binary=True)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise AuthoringError(f"git ls-tree {head} failed: {exc}") from exc
            if listed.returncode != 0:
                raise AuthoringError(f"git ls-tree {head} failed: {listed.stderr.decode('utf-8', 'replace').strip()}")
            if not listed.stdout.strip():
                return None
        try:
            text = _file_text(root, path, head)
        except ScanError as exc:
            raise AuthoringError(f"{path} cannot be read: {exc}") from exc
        if text is None:
            raise AuthoringError(f"{path} cannot be read: it is not text")
        return text

    common = present(bootstrap.COMMON)
    findings = []
    for relative, profile, python in bootstrap.CLIENTS:
        fragment = present(relative)
        if common is None or fragment is None:
            continue
        fragment = fragment.replace("\r\n", "\n")
        try:
            expected = bootstrap.expected_fragment(fragment, common.replace("\r\n", "\n"), profile, python)
        except ValueError as error:
            findings.append(finding(relative, 1, STALE_BOOTSTRAP, str(error)))
            continue
        if fragment != expected:
            detail = "run scripts/render_bootstrap_fragments.py --write after editing its source"
            findings.append(finding(relative, 1, STALE_BOOTSTRAP, detail))
    return findings


def check(root: Path, base: str, head: str | None = None) -> dict:
    """Return the findings on the lines added from `base` to `head`, or to the working tree."""
    try:
        if head is None:
            root = repository_top(root)
        added = added_lines(root, base, head)
    except ScanError as error:
        raise AuthoringError(str(error)) from error
    findings, checked = [], 0
    for path, lines in sorted(added.items()):
        if PurePosixPath(path).suffix.lower() not in LANGUAGES:
            continue
        text = _file_text(root, path, head)
        if text is None:
            continue
        checked += 1
        findings += check_file(path, text, {number for number, _ in lines})
    findings += bootstrap_findings(root, base, head)
    return {"base": base, "head": head, "checkedFiles": checked, "findings": findings, "valid": not findings}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository", default=".", help="Checkout of the changed repository")
    parser.add_argument("--base", required=True, help="Revision the change starts from")
    parser.add_argument("--head", help="Revision the change ends at; the working tree and untracked files when omitted")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = check(Path(args.repository), args.base, args.head)
    except (AuthoringError, ScanError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
