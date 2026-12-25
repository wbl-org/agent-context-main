from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import check_authoring_rules as checker
import render_bootstrap_fragments as bootstrap
from scripts.tests.support import git

HEADER = """-- ============================================================================
-- Purpose:
--   Lists the orders of one customer for the order page.
-- Parameters:
--   @CustomerKey INT - the customer whose orders are listed.
--   @Since DATE = NULL - the first order date; NULL lists every order.
-- Returns:
--   One row per order.
-- Exceptions:
--   None.
-- Dependencies:
--   dbo.Orders.
-- Sentinel values:
--   NULL @Since lists every order.
-- ============================================================================
"""
BODY = """CREATE OR ALTER PROCEDURE dbo.GetOrders
    @CustomerKey INT,
    @Since DATE = NULL
AS
BEGIN
    SET NOCOUNT ON;
    SELECT Order_Key FROM dbo.Orders WHERE Customer_Key = @CustomerKey;
END
GO
"""
TABLES = """CREATE TABLE dbo.Orders (
    Order_Key INT IDENTITY(1, 1) NOT NULL,
    Customer_Key INT NOT NULL,
    Region_Key INT NOT NULL, -- Denormalized on purpose: copied from the customer for reporting.
    Store_Key INT NULL,
    Channel_Key INT NULL REFERENCES dbo.Channel (Channel_Key),
    CONSTRAINT PK_Orders PRIMARY KEY CLUSTERED (Order_Key),
    CONSTRAINT FK_Orders_Customer FOREIGN KEY (Customer_Key) REFERENCES dbo.Customer (Customer_Key)
);
CREATE TABLE #Work (Store_Key INT NULL);
ALTER TABLE dbo.Orders ADD Promotion_Key INT NULL;
ALTER TABLE dbo.Orders ADD Coupon_Key INT NULL REFERENCES dbo.Coupon (Coupon_Key);
"""
DOCUMENTED_TESTS = '''"""Tests of the orders."""
import unittest


class OrderTests(unittest.TestCase):
    """Checks
    the totals."""

    def test_total(self):
        """Totals one order."""
        self.assertEqual(1, step("total"))


def step(name):
    """Return the text of the workflow step called `name`."""
    return 1
'''


def every_line(text: str) -> set[int]:
    return set(range(1, text.count("\n") + 2))


def rules(path: str, text: str, added: set[int] | None = None) -> list[tuple[int, str]]:
    return [(item["line"], item["rule"]) for item in checker.check_file(path, text, every_line(text) if added is None else added)]


def details(path: str, text: str, added: set[int] | None = None) -> list[str]:
    return [item.get("detail") for item in checker.check_file(path, text, every_line(text) if added is None else added)]


def run(*arguments: str) -> tuple[int, dict | None, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = checker.main(list(arguments))
        except SystemExit as exit:
            code = exit.code
    output = stdout.getvalue()
    return code, json.loads(output) if output else None, stderr.getvalue()


class CommentRuleTests(unittest.TestCase):
    def test_comments_in_test_files(self):
        cases = {
            "tests/test_orders.py": "value = 1  # explains\n",
            "scripts/test_orders.py": "value = 1  # explains\n",
            "src/orders.test.ts": "const value = 1; // explains\n",
            "src/__tests__/Orders.tsx": "const value = 1; /* explains */\n",
            "Orders.Tests.ps1": "$value = 1 # explains\n",
            "OrderServiceTests.cs": "var value = 1; // explains\n",
            "src/Orders.UnitTests/Builders/OrderBuilder.cs": "var value = 1; // explains\n",
            "spec/orders.js": "const value = 1; // explains\n",
        }
        for path, text in cases.items():
            with self.subTest(path):
                self.assertEqual([(1, "test-comment")], rules(path, text))

    def test_strings_are_not_comments(self):
        cases = {
            "tests/test_orders.py": 's = "a # b"\nt = """\n# heading\n"""\n',
            "tests/orders.test.ts": r"""const url = "http://example.invalid";
const pattern = /https?:\/\//;
const text = `a
// b`;
""",
            "tests/Orders.Tests.ps1": '$text = @"\n# heading\n"@\n$other = "a # b"\n',
            "tests/test_run.sh": 'echo "a # b"\n',
            "tests/test_count.sh": 'echo $# a#b\n',
            "tests/test_shebang.py": "#!/usr/bin/env python3\nvalue = 1\n",
            "tests/fixture.yml": "title: \"Issue # 5\"\nitems: ['a # b', \"c # d\"]\n- 'e # f'\n",
        }
        for path, text in cases.items():
            with self.subTest(path):
                self.assertEqual([], rules(path, text))

    def test_a_regular_expression_hides_no_comment(self):
        cases = {
            "const quote = /'/;\nconst a = 1; // explains\n": 2,
            "const slash = /[//]/; // explains\n": 1,
            "const half = total! / 2; // explains / again\n": 1,
            "const half = (a + b) / 2; // explains / again\n": 1,
            "const half = i++ / 2; // explains / again\n": 1,
            "const half = 'a' / 2; // explains / again\n": 1,
            "const half = a[0] / 2; // explains / again\n": 1,
            "const half = `4`! / 2; // explains / again\n": 1,
            "if (x) /a+/.test(`dir/file`);\n// explains\n": 2,
            "if (x) /a?/.test(`dir/file`);\n// explains\n": 2,
            "if (x) /a?/.test(s); // explains\n": 1,
            "const text = <p>Use: / {/* explains */}</p>;\n": 1,
        }
        for text, line in cases.items():
            with self.subTest(text):
                self.assertEqual([(line, "test-comment")], rules("tests/orders.test.ts", text))
        after_comments = "const all = [\n  /'a%/, // one\n  /'b%/, // two\n];\n"
        self.assertEqual([(2, "test-comment"), (3, "test-comment")], rules("tests/orders.test.ts", after_comments))

    def test_csharp_verbatim_and_raw_strings_are_not_comments(self):
        cases = {
            "verbatim ending in a backslash": ('var path = @"C:\\dir\\"; // explains\n', [(1, "test-comment")]),
            "multi-line verbatim": ('var text = @"first\n// not a comment ""quoted""\n";\n', []),
            "interpolated verbatim": ('var text = $@"{a}\n// not a comment";\nvar more = @$"\n// nor this";\n', []),
            "raw": ('var json = """\n    // not a comment "" \n    """;\n', []),
            "interpolated raw": ('var json = $$""""\n    // not a comment """\n    """";\n', []),
            "after a raw string": ('var x = """a"""; // explains\n', [(1, "test-comment")]),
        }
        for name, (text, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(expected, rules("tests/OrderTests.cs", text))
        self.assertEqual([(2, "test-comment")], rules("tests/orders.test.ts", 'const a = @"x";\n// explains\n'))

    def test_yaml_specifications_are_not_tests(self):
        self.assertEqual([], rules("docs/specs/api.yaml", "# The public API.\nopenapi: 3.1.0\n"))

    def test_production_comments_are_allowed(self):
        self.assertEqual([], rules("src/orders.ts", "// Keeps the legacy order of the columns.\nexport const value = 1;\n"))

    def test_jsx_comment_nodes(self):
        text = "/** Renders the orders. */\nexport function Orders() {\n  return (\n    <div>\n      {/* hidden */}\n    </div>\n  );\n}\n"
        self.assertEqual([(5, "jsx-comment")], rules("src/Orders.tsx", text))
        self.assertEqual([], rules("src/orders.ts", "const value = {/* not jsx */};\n"))
        self.assertEqual([(1, "jsx-comment")], rules("src/Total.tsx", "const total = <p>Total {/* hidden */}</p>;\n"))
        blocks = "try { load(); } catch {/* ignore */}\nconst noop = () => {/* nothing */};\nif (ready) {/* skip */}\nconst empty = {/* none */};\n"
        self.assertEqual([], rules("src/Orders.tsx", blocks))

    def test_markers_in_sql_and_tests(self):
        self.assertEqual([(1, "todo-marker")], rules("db/orders.sql", "-- TODO: index this\nSELECT 1;\n"))
        self.assertEqual([], rules("src/orders.ts", "// TODO: later\n"))
        self.assertEqual([(1, "test-comment"), (1, "todo-marker")], rules("tests/test_orders.py", "# FIXME\n"))

    def test_jira_keys_in_comments(self):
        text = "// Fixes PROJ-123.\nconst key = 'PROJ-456';\n"
        self.assertEqual([(1, "jira-key-in-comment")], rules("src/orders.ts", text))
        self.assertEqual(["PROJ-123"], details("src/orders.ts", text))
        self.assertEqual([(1, "jira-key-in-comment")], rules("deploy.yml", "name: build # PROJ-7\nurl: http://example.invalid/#PROJ-8\n"))
        self.assertEqual([(2, "jira-key-in-comment")], rules("db/orders.sql", "SELECT 'PROJ-1';\n/* PROJ-2 */\n"))
        self.assertEqual([], rules("src/orders.ts", "// Reads UTF-8 text and checks its SHA-256 digest.\n"))
        self.assertEqual([], rules("src/orders.ts", "// Escapes output against CWE-79 and follows SQL-92.\n"))
        yaml = "name: 'Release # PROJ-12'\nnote: it's # PROJ-3\n"
        self.assertEqual([(2, "jira-key-in-comment")], rules("deploy.yml", yaml))

    def test_only_added_lines_are_checked(self):
        self.assertEqual([(2, "test-comment")], rules("tests/test_orders.py", "a = 1  # old\nb = 2  # new\n", {2}))

    def test_other_files_are_not_checked(self):
        self.assertEqual([], rules("docs/notes.md", "<!-- PROJ-1 -->\n"))


class TestDocstringTests(unittest.TestCase):
    def test_docstrings_in_python_test_files(self):
        expected = [(line, "test-docstring") for line in (1, 6, 7, 10, 15)]
        for path in ("scripts/tests/test_orders.py", ".agents/skills/github/scripts/test_orders.py", "tests/helpers.py"):
            with self.subTest(path):
                self.assertEqual(expected, rules(path, DOCUMENTED_TESTS))

    def test_bare_string_statements_in_python_test_files(self):
        text = (
            'LIMIT = 3\n"""The largest order."""\n\n\ndef test_limit():\n    value = LIMIT\n'
            '    """Checks\n    the limit."""\n    f"""{value} orders"""\n    "implicit" "concatenation"\n'
        )
        self.assertEqual([(line, "test-docstring") for line in (2, 7, 8, 9, 10)], rules("tests/test_limits.py", text))

    def test_string_data_in_python_test_files(self):
        text = (
            'PLAN = """\n# Plan\nPROJ-9\n"""\nrender("""\nline\n""", title="""TODO""")\n\n\n'
            'def body():\n    return """\n    text\n    """\n\n\n'
            'ITEMS = ["""a""", f"""{PLAN}"""]\nvalue = """x""".strip()\nassert value, """message"""\n'
        )
        self.assertEqual([], rules("scripts/tests/test_plans.py", text))

    def test_string_statements_outside_python_test_files(self):
        self.assertEqual([], rules("scripts/orders.py", DOCUMENTED_TESTS))
        self.assertEqual([], rules("scripts/orders.py", 'def total():\n    """TODO: cover PROJ-12."""\n'))
        self.assertEqual([], rules("tests/orders.test.ts", '"use strict";\nexport const value = 1;\n'))

    def test_markers_and_jira_keys_in_test_docstrings(self):
        text = 'def test_total():\n    """TODO: cover PROJ-12."""\n'
        self.assertEqual([(2, "jira-key-in-comment"), (2, "test-docstring"), (2, "todo-marker")], rules("tests/test_orders.py", text))
        self.assertEqual(["PROJ-12", None, None], details("tests/test_orders.py", text))

    def test_only_added_docstring_lines_are_checked(self):
        text = 'def test_total():\n    """Checks\n    the total."""\n'
        self.assertEqual([(3, "test-docstring")], rules("tests/test_orders.py", text, {3}))
        self.assertEqual([], rules("tests/test_orders.py", text, {1}))

    def test_unparsable_file_keeps_its_comment_findings(self):
        text = 'def test_total(:\n    """Checks the total."""  # note\n'
        self.assertEqual([(2, "test-comment")], rules("tests/test_orders.py", text))
        nested = 'def test_total():\n    """Checks the total."""  # note\n    assert ' + "-" * 10000 + "1\n"
        self.assertEqual([(2, "test-comment")], rules("tests/test_orders.py", nested))

    def test_carriage_returns_keep_git_line_numbers(self):
        text = 'value = 1  # a\rb\n\n\ndef test_total():\n    """Checks the total."""\n'
        self.assertEqual([(1, "test-comment"), (5, "test-docstring")], rules("tests/test_orders.py", text))

    def test_parser_warnings_are_silent(self):
        text = 'PATTERN = "\\d+"\n\n\ndef test_pattern():\n    """Matches digits."""\n'
        for action in ("always", "error"):
            with self.subTest(action):
                stderr = io.StringIO()
                with warnings.catch_warnings(), contextlib.redirect_stderr(stderr):
                    warnings.simplefilter(action)
                    found = rules("tests/test_patterns.py", text)
                self.assertEqual(([(5, "test-docstring")], ""), (found, stderr.getvalue()))


class ProcedureHeaderTests(unittest.TestCase):
    def test_complete_header_passes(self):
        self.assertEqual([], rules("db/GetOrders.sql", HEADER + BODY))

    def test_byte_order_mark_before_the_header(self):
        self.assertEqual([], rules("db/GetOrders.sql", "\ufeff" + HEADER + BODY))
        self.assertEqual([(1, "sql-procedure-header")], rules("db/GetOrders.sql", "\ufeff" + BODY))

    def test_signature_ends_at_the_body_as(self):
        header = HEADER.replace("--   @Since DATE = NULL - the first order date; NULL lists every order.\n", "")
        body = (
            "CREATE PROCEDURE dbo.GetOrders @CustomerKey INT WITH EXECUTE AS OWNER\n"
            "AS SET NOCOUNT ON;\nDECLARE @Since DATE;\nWITH Recent AS\n    (SELECT 1 AS Order_Key)\nSELECT @Since = NULL FROM Recent;\nGO\n"
        )
        self.assertEqual([], rules("db/GetOrders.sql", header + body))
        undocumented = header.replace("--   @CustomerKey INT - the customer whose orders are listed.\n", "--   None.\n")
        self.assertEqual(["parameter @CustomerKey is not documented"], details("db/GetOrders.sql", undocumented + body))
        typed = BODY.replace("@CustomerKey INT", "@CustomerKey AS INT").replace("@Since DATE", "@Since AS DATE")
        self.assertEqual([], rules("db/GetOrders.sql", HEADER + typed))
        self.assertEqual(["parameter @Since is not documented"], details("db/GetOrders.sql", header + typed))

    def test_missing_header(self):
        text = "SET ANSI_NULLS ON\nGO\n" + BODY
        self.assertEqual([(3, "sql-procedure-header")], rules("db/GetOrders.sql", text))
        self.assertEqual(
            ["no header immediately before the statement; parameter @CustomerKey is not documented; parameter @Since is not documented"],
            details("db/GetOrders.sql", text),
        )

    def test_incomplete_header(self):
        header = HEADER.replace("-- Returns:\n--   One row per order.\n", "")
        header = header.replace("--   None.\n", "--   <Guard clauses, THROW/error behavior, or None.>\n")
        header = header.replace("--   @Since DATE = NULL - the first order date; NULL lists every order.\n", "")
        self.assertEqual(
            ["missing Returns; empty Exceptions; parameter @Since is not documented"],
            details("db/GetOrders.sql", header + BODY),
        )

    def test_fields_out_of_order(self):
        header = HEADER.replace("-- Returns:\n--   One row per order.\n-- Exceptions:\n--   None.\n", "-- Exceptions:\n--   None.\n-- Returns:\n--   One row per order.\n")
        self.assertEqual(["fields out of the canonical order"], details("db/GetOrders.sql", header + BODY))

    def test_only_changed_procedures_are_checked(self):
        text = "CREATE PROCEDURE dbo.Old\nAS\nSELECT 1;\nGO\n" + HEADER + BODY
        second = set(range(5, text.count("\n") + 1))
        self.assertEqual([], rules("db/procedures.sql", text, second))
        self.assertEqual([(1, "sql-procedure-header")], rules("db/procedures.sql", text, {3}))

    def test_header_edit_counts_as_a_change(self):
        text = HEADER.replace("--   dbo.Orders.\n", "--\n") + BODY
        self.assertEqual([(16, "sql-procedure-header")], rules("db/GetOrders.sql", text, {12}))
        self.assertEqual(["empty Dependencies"], details("db/GetOrders.sql", text, {12}))

    def test_test_procedures_and_files_are_skipped(self):
        self.assertEqual([], rules("db/OrderTests.sql", "CREATE PROCEDURE [OrderTests].[test lists orders]\nAS\nSELECT 1;\n"))
        tsqlt = "CREATE PROCEDURE [OrderTests].[SetUp]\nAS\nSELECT 1;\nGO\nCREATE PROCEDURE [OrderTests].[Test totals]\nAS\nSELECT 1;\n"
        self.assertEqual([], rules("db/OrderTests.sql", tsqlt))
        named = "CREATE PROCEDURE [OrderTests].[testTotals]\nAS\nSELECT 1;\nGO\nCREATE PROCEDURE OrderTests.test_2_orders\nAS\nSELECT 1;\n"
        self.assertEqual([], rules("db/OrderTests.sql", named))
        self.assertEqual([(1, "sql-procedure-header")], rules("db/Testimonials.sql", "CREATE PROCEDURE dbo.TestimonialsGet\nAS\nSELECT 1;\n"))
        self.assertEqual([], rules("db/tests/GetOrders.sql", BODY))

    def test_statements_in_strings_and_comments_are_ignored(self):
        text = "EXEC('\nCREATE PROCEDURE dbo.Stub AS SELECT 1\n');\n-- CREATE PROCEDURE dbo.Old\n/*\nALTER PROCEDURE dbo.Older\n*/\n"
        self.assertEqual([], rules("db/stub.sql", text))


class KeyColumnTests(unittest.TestCase):
    def test_new_key_columns_need_a_foreign_key_or_a_reason(self):
        findings = checker.check_file("db/orders.sql", TABLES, every_line(TABLES))
        self.assertEqual(
            [(5, "Store_Key"), (11, "Promotion_Key")],
            [(item["line"], item["detail"]) for item in findings if item["rule"] == "key-column-without-foreign-key"],
        )

    def test_table_level_keys_count_only_for_their_table(self):
        text = (
            "CREATE TABLE dbo.Customer (\n    Customer_Key INT NOT NULL,\n    CONSTRAINT PK_Customer PRIMARY KEY (Customer_Key)\n);\n"
            "CREATE TABLE dbo.Visit (\n    Visit_Id INT NOT NULL,\n    Customer_Key INT NOT NULL\n);\n"
        )
        self.assertEqual([(7, "key-column-without-foreign-key")], rules("db/visits.sql", text))
        text += "ALTER TABLE [dbo].[Visit] WITH CHECK ADD CONSTRAINT FK_Visit_Customer\n    FOREIGN KEY (Customer_Key) REFERENCES dbo.Customer (Customer_Key);\n"
        self.assertEqual([], rules("db/visits.sql", text))

    def test_comment_above_the_column_explains_it(self):
        text = TABLES.replace("    Store_Key INT NULL,\n", "    -- Denormalized: the store is copied for the nightly export.\n    Store_Key INT NULL,\n")
        self.assertEqual([(12, "key-column-without-foreign-key")], rules("db/orders.sql", text))

    def test_existing_columns_and_test_files_are_not_checked(self):
        self.assertEqual([], rules("db/orders.sql", TABLES, {2, 3}))
        self.assertEqual([(4, "test-comment")], rules("db/tests/orders.sql", TABLES))


class TimingRuleTests(unittest.TestCase):
    def assert_rule(self, rule: str, cases: dict[str, str]):
        for path, text in cases.items():
            with self.subTest(path=path, text=text):
                self.assertEqual([(1, rule)], rules(path, text))

    def test_fixed_waits(self):
        self.assert_rule(
            "test-wall-clock-wait",
            {
                "tests/test_a.py": "time.sleep(0.5)\n",
                "tests/test_b.py": "await asyncio.sleep(1)\n",
                "tests/test_c.py": "sleep(2)\n",
                "src/a.test.ts": "await new Promise((resolve) => setTimeout(resolve, 50));\n",
                "src/b.spec.ts": "await page.waitForTimeout(500);\n",
                "src/c.test.ts": "await sleep(100);\n",
                "cypress/e2e/specs/d.js": "cy.wait(1000);\n",
                "OrderTests.cs": "Thread.Sleep(100);\n",
                "PollTests.cs": "await Task.Delay(50);\n",
                "Orders.Tests.ps1": "Start-Sleep -Milliseconds 200\n",
                "tests/run.sh": "sleep 2\n",
            },
        )

    def test_clock_polling_loops(self):
        self.assert_rule(
            "test-polling-loop",
            {
                "tests/test_a.py": "while time.monotonic() < deadline:\n",
                "src/a.test.ts": "while (Date.now() < end) {\n",
                "OrderTests.cs": "while (stopwatch.Elapsed < limit) {\n",
                "Orders.Tests.ps1": "while ((Get-Date) -lt $end) {\n",
                "tests/run.sh": "until [ $SECONDS -gt 30 ]; do\n",
            },
        )

    def test_retries_and_per_test_timeouts(self):
        self.assert_rule(
            "test-retry-or-timeout",
            {
                "tests/test_a.py": "@pytest.mark.flaky(reruns=3)\n",
                "tests/test_b.py": "@pytest.mark.timeout(30)\n",
                "src/a.test.ts": "jest.retryTimes(2);\n",
                "src/b.spec.ts": "test.setTimeout(60000);\n",
                "src/c.test.ts": "it('loads', { timeout: 100 }, async () => {\n",
                "src/e.test.ts": "test('x', async () => { await a(); }, { timeout: 5000 });\n",
                "src/f.test.js": "it('a', function(done){}, {retry:2})\n",
                "src/g.spec.ts": "it('a', async ({ page }) => {}, { timeout: 5 });\n",
                "src/h.spec.ts": "test('a', { annotation: { type: 'x' }, timeout: 100 }, async () => {});\n",
                "src/d.spec.ts": "test.describe.configure({ retries: 2 });\n",
                "tests/pane.test.tsx": "test('a', { timeoutMs: 30_000 }, async ($, on) => {\n",
                "OrderTests.cs": "[Retry(3)]\n",
                "PollTests.cs": "[Fact(Timeout = 1000)]\n",
            },
        )

    def test_a_limit_passed_to_a_test_through_a_constant(self):
        constants = {
            "const SLOW = { timeoutMs: 30_000 }\n": "test('a', SLOW, async ($, on) => {\n",
            "const SLOW: Options = { retry: 2 };\n": "it.only('a', SLOW, () => {\n",
            "const SLOW = {\n  tags: ['slow'],\n  timeout: 9,\n}\n": "test('a', async () => { await a(); }, SLOW);\n",
        }
        for constant, call in constants.items():
            with self.subTest(constant=constant, call=call):
                line = constant.count("\n") + 1
                self.assertEqual([(line, "test-retry-or-timeout")], rules("src/a.test.ts", constant + call))

    def test_a_limit_constant_is_found_wherever_the_test_call_takes_it(self):
        constant = "const SLOW = { timeoutMs: 30_000 }\n"
        calls = {
            "test('a', async () => {\n  await run(/\\(/);\n}, SLOW)\n": 4,
            "test(\n  'a',\n  SLOW,\n  async () => {},\n)\n": 4,
            "test('a', { ...SLOW }, async () => {\n})\n": 2,
            "test('a', { tags: ['x', 'y'], ...SLOW, only: true }, async () => {\n})\n": 2,
            "test.each([[1, 2], [3, 4]])('a', SLOW, async () => {\n})\n": 2,
            "test.each`\n  a\n  ${1}\n`('a', async () => {\n}, SLOW)\n": 6,
            "describe('a', () => {\n  it('b', async () => {\n    await run();\n  }, SLOW)\n})\n": 5,
            "test('a', async t => {\n  await t.test('b', SLOW, async () => {})\n})\n": 3,
            "test('a', async () => { await run(/[(]/) }, SLOW)\n": 2,
            "test('a', async () => { await run(/[)]/) }, SLOW)\n": 2,
            "test('a', async () => {\n  expect(x).toMatch(/f([^)]*)/)\n}, SLOW)\n": 4,
            "test('a', async () => { const open = /[{/]/g }, SLOW)\n": 2,
            "test('a', () => { return /[(]/.test(x) }, SLOW)\n": 2,
            "test('a', () => { x = y + /\\)/.source }, SLOW)\n": 2,
            "test('a', () => { x.split(/ [(]/) }, SLOW)\n": 2,
            "test('a', () => r([<A b='1' />, 2], n / 2), SLOW)\n": 2,
            "test('a', () => {\n  return /\\(/.test(x)\n}, SLOW)\n": 4,
            "test('a', () => {\n  x.replace(/'/g, y)\n}, SLOW)\n": 4,
            "test('a', () => {\n  return /[(]/.test(x)\n}, SLOW)\n": 4,
            "test('a', () => {\n  x.split(/>[(]/)\n}, SLOW)\n": 4,
            "it.each<Row>(rows)('a', SLOW, () => {})\n": 2,
            "test('a', { rows: [[1], [2]] }, async () => { await run(a / b, c / d) }, SLOW)\n": 2,
        }
        for call, line in calls.items():
            with self.subTest(call=call):
                self.assertEqual([(line, "test-retry-or-timeout")], rules("src/a.test.ts", constant + call))
                self.assertEqual([], rules("src/a.test.ts", constant + call, {1}))

    def test_a_limit_constant_of_an_ordinary_call_is_not_timing(self):
        constant = "const LIMIT = { timeoutMs: 100 }\n"
        bodies = (
            "await waitFor(() => {\n    ready()\n  }, LIMIT)",
            "await load(\n    url(),\n    LIMIT,\n  )",
            "await load(url, { ...LIMIT })",
            "const all = [first, LIMIT, last]",
            "const all = { first, LIMIT, last }",
        )
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual([], rules("src/a.test.ts", f"{constant}test('a', async () => {{\n  {body}\n}})\n"))

    def test_unconditional_skips_need_an_issue(self):
        self.assert_rule(
            "test-untracked-skip",
            {
                "tests/test_a.py": "@pytest.mark.skip(reason='slow')\n",
                "tests/test_b.py": "@unittest.skip('broken')\n",
                "src/a.test.ts": "it.skip('loads the page', () => {\n",
                "src/b.test.ts": "xit('loads', () => {\n",
                "src/c.spec.ts": "test.skip();\n",
                "OrderTests.cs": "[Ignore(\"broken\")]\n",
                "PollTests.cs": "[Fact(Skip = \"broken\")]\n",
                "Orders.Tests.ps1": "It 'loads' -Skip {\n",
            },
        )

    def test_tracked_and_conditional_skips_pass(self):
        cases = {
            "tests/test_a.py": "@pytest.mark.skip(reason='wbl-org/agent-context#12')\n",
            "tests/test_b.py": "@unittest.skipIf(os.name == 'nt', 'POSIX only')\n",
            "tests/test_c.py": "@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX only')\n",
            "src/a.test.ts": "it.skip('loads the page, see #12', () => {\n",
            "src/b.spec.ts": "test.skip(browserName === 'webkit', 'not supported');\n",
            "PollTests.cs": "[Fact(Skip = \"https://github.com/o/r/issues/7\")]\n",
            "Orders.Tests.ps1": "It 'loads' -Skip:$IsLinux {\n",
            "Pages.Tests.ps1": "It 'loads, see #12' -Skip {\n",
        }
        for path, text in cases.items():
            with self.subTest(path=path):
                self.assertEqual([], rules(path, text))

    def test_quoted_waits_and_non_test_files_pass(self):
        cases = {
            "tests/test_a.py": "command = 'time.sleep(1)'\nreal_sleep = time.sleep\nawait asyncio.sleep(0)\n",
            "src/a.test.ts": "const script = 'sleep 5';\nawait vi.advanceTimersByTimeAsync(5000);\n",
            "scripts/poll.py": "time.sleep(1)\n",
            "src/poll.ts": "await sleep(100);\n",
            "tests/test_b.py": "def sleep(self, seconds):\n    async def sleep(seconds):\n",
            "Orders.Tests.ps1": "function sleep { }\nMock Start-Sleep { }\nMock -CommandName Start-Sleep { }\n",
        }
        for path, text in cases.items():
            with self.subTest(path=path):
                self.assertEqual([], rules(path, text))

    def test_options_of_inner_calls_and_variables_are_not_timing(self):
        cases = {
            "src/a.test.ts": "it('loads', async () => { await load({ timeout: 100 }); });\n",
            "src/b.test.ts": "const LIMIT = { timeoutMs: 100 };\nit('loads', async () => { await load(LIMIT); });\n",
            "src/c.test.ts": "const RUN = { cwd: '/' };\nconst LIMIT = { timeoutMs: 100 };\ntest('a', RUN, async () => {\n",
            "src/e.test.ts": "const LIMIT = { timeoutMs: 100 };\nit('loads', async () => { await load(url(), LIMIT); });\n",
            "src/d.test.ts": "it('loads', async () => { await load(url, { timeoutMs: 100 }); });\n",
            "Orders.Tests.ps1": "$sleep = 5\n",
        }
        for path, text in cases.items():
            with self.subTest(path=path):
                self.assertEqual([], rules(path, text))

    def test_an_unrelated_number_sign_is_not_an_issue_reference(self):
        self.assertEqual([(1, "test-untracked-skip")], rules("src/a.test.ts", "const c = '#123'; it.skip('x', () => {\n"))
        self.assertEqual([(1, "test-untracked-skip")], rules("src/b.test.ts", "it.skip('color &#123', () => {\n"))

    def test_a_reasoned_real_time_wait_passes(self):
        cases = {
            "tests/test_a.py": "time.sleep(REAL_TIME_LEASE_TTL)\n",
            "tests/test_b.py": "time.sleep(real_time_deadline)\n",
            "src/a.test.ts": "await sleep(RealTimeDebounce);\n",
            "OrderTests.cs": "Thread.Sleep(REAL_TIME_EXPIRY);\n",
        }
        for path, text in cases.items():
            with self.subTest(path=path):
                self.assertEqual([], rules(path, text))
        self.assertEqual([(1, "test-wall-clock-wait")], rules("tests/test_c.py", "time.sleep(REAL_TIME_)\n"))

    def test_only_added_lines_are_checked(self):
        self.assertEqual([(2, "test-wall-clock-wait")], rules("tests/test_a.py", "time.sleep(1)\ntime.sleep(2)\n", {2}))

    def test_the_finding_names_the_matched_code(self):
        self.assertEqual(["time.sleep("], details("tests/test_a.py", "time.sleep(1)\n"))


class MockStreamRuleTests(unittest.TestCase):
    def test_a_mock_in_place_of_a_standard_stream_is_found(self):
        cases = {
            'with mock.patch.object(sys, "stdout", mock.Mock(buffer=b)):\n    pass\n': "sys.stdout",
            'with patch("sys.stdin") as stdin:\n    pass\n': "sys.stdin",
            'with mock.patch.object(sys, "stderr"):\n    pass\n': "sys.stderr",
            'with mock.patch("sys.stdout", new=MagicMock()):\n    pass\n': "sys.stdout",
            'with mock.patch("sys.stdout", new_callable=mock.MagicMock):\n    pass\n': "sys.stdout",
            "sys.stdin = NonCallableMock()\n": "sys.stdin",
            'out = mock.Mock()\nwith mock.patch.object(sys, "stdout", out):\n    pass\n': "sys.stdout",
            'with mock.patch.object(sys, "stdout", mock.create_autospec(io.TextIOWrapper)):\n    pass\n': "sys.stdout",
            'with mock.patch("tool.sys.stdin"):\n    pass\n': "sys.stdin",
            'def test_a(monkeypatch):\n    monkeypatch.setattr(sys, "stdout", Mock())\n': "sys.stdout",
            'setattr(sys, "stderr", mock.AsyncMock())\n': "sys.stderr",
            'def test_a():\n    out = Mock()\n    with mock.patch.object(sys, "stdout", out):\n        pass\n': "sys.stdout",
            'OUT = Mock()\n\n\ndef test_a():\n    with mock.patch.object(sys, "stdout", OUT):\n        pass\n': "sys.stdout",
            'def test_a(monkeypatch):\n    monkeypatch.setattr("tool.sys.stdin", Mock())\n': "sys.stdin",
            'OUT = Mock()\n\n\ndef test_a():\n    names = [OUT for OUT in range(2)]\n    with mock.patch.object(sys, "stdout", OUT):\n        pass\n': "sys.stdout",
            'OUT = Mock()\n\n\ndef test_a():\n    global OUT\n    with mock.patch.object(sys, "stdout", OUT):\n        pass\n': "sys.stdout",
            'def test_a():\n    out = Mock()\n    patch_it = lambda: mock.patch.object(sys, "stdout", out)\n': "sys.stdout",
            'def test_a():\n    out = Mock()\n\n    def inner():\n        with mock.patch.object(sys, "stdout", out):\n            pass\n': "sys.stdout",
            'OUT = Mock()\n\n\ndef test_a():\n    OUT = io.StringIO()\n\n    def inner():\n        global OUT\n        with mock.patch.object(sys, "stdout", OUT):\n            pass\n': "sys.stdout",
        }
        for text, stream in cases.items():
            with self.subTest(text=text):
                self.assertEqual(["test-mock-std-stream"], [rule for _, rule in rules("tests/test_a.py", text)])
                self.assertEqual([stream], details("tests/test_a.py", text))

    def test_a_real_stream_or_another_patch_passes(self):
        cases = [
            'with mock.patch.object(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):\n    pass\n',
            'with mock.patch("sys.stdin", io.StringIO("{}")):\n    pass\n',
            'with mock.patch("sys.stdout", new_callable=io.StringIO):\n    pass\n',
            'with mock.patch.object(sys, "argv", mock.Mock()):\n    pass\n',
            'with mock.patch("sys.exit"):\n    pass\n',
            'with mock.patch.object(helper, "stdout", mock.Mock()):\n    pass\n',
            "sys.stdout = io.StringIO()\n",
            'with mock.patch("tool.stdout"):\n    pass\n',
            'def test_a(monkeypatch):\n    monkeypatch.setattr(sys, "stdout", io.StringIO())\n',
            'def test_a():\n    out = Mock()\n\n\ndef test_b():\n    out = io.StringIO()\n'
            '    with mock.patch.object(sys, "stdout", out):\n        pass\n',
            'OUT = Mock()\n\n\ndef test_a():\n    OUT = io.StringIO()\n    with mock.patch.object(sys, "stdout", OUT):\n        pass\n',
            'def test_a(monkeypatch):\n    monkeypatch.setattr("tool.stdout", Mock())\n',
            'OUT = Mock()\n\n\ndef test_a(OUT):\n    with mock.patch.object(sys, "stdout", OUT):\n        pass\n',
            'OUT = Mock()\n\n\ndef test_a():\n    with open("f") as OUT:\n        with mock.patch.object(sys, "stdout", OUT):\n            pass\n',
            'OUT = Mock()\n\n\ndef test_a():\n    OUT: io.StringIO = io.StringIO()\n    with mock.patch.object(sys, "stdout", OUT):\n        pass\n',
            'OUT = Mock()\n\n\ndef test_a():\n    patch_it = lambda OUT: mock.patch.object(sys, "stdout", OUT)\n',
            'OUT = Mock()\n\n\ndef test_a():\n    for OUT in streams:\n        with mock.patch.object(sys, "stdout", OUT):\n            pass\n',
            'OUT = Mock()\n\n\ndef test_a():\n    OUT = io.StringIO()\n    patch_it = lambda: mock.patch.object(sys, "stdout", OUT)\n',
            'def test_a():\n    out = Mock()\n\n    def inner(out):\n        with mock.patch.object(sys, "stdout", out):\n            pass\n',
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual([], rules("tests/test_a.py", text))

    def test_only_test_files_and_added_lines_are_checked(self):
        text = 'with patch("sys.stdin"):\n    pass\nwith patch("sys.stdout"):\n    pass\n'
        self.assertEqual([], rules("scripts/tool.py", text))
        self.assertEqual([(3, "test-mock-std-stream")], rules("tests/test_a.py", text, {3}))
        self.assertEqual([], rules("tests/test_a.py", "with patch(\n", {1}))


class RepositoryTests(unittest.TestCase):
    def test_the_checker_and_its_tests_follow_the_rules(self):
        for path in (Path(checker.__file__), Path(__file__)):
            relative = path.resolve().relative_to(ROOT).as_posix()
            text = path.read_text(encoding="utf-8")
            with self.subTest(relative):
                self.assertEqual([], checker.check_file(relative, text, every_line(text)))

    def test_no_python_test_puts_a_mock_in_place_of_a_standard_stream(self):
        found, paths = {}, []
        for folder, folders, files in os.walk(ROOT):
            folders[:] = [name for name in folders if name not in {".git", ".cache", "node_modules", "__pycache__"}]
            paths += [Path(folder, name) for name in files if name.startswith("test_") and name.endswith(".py")]
        self.assertTrue(paths)
        for path in paths:
            text = path.read_text(encoding="utf-8")
            lines = [item["line"] for item in checker.std_stream_mock_findings(path.as_posix(), text, every_line(text))]
            if lines:
                found[path.relative_to(ROOT).as_posix()] = lines
        self.assertEqual({}, found)


class BootstrapBlockTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        git(self.root, "init", "--quiet")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
            git(self.root, "config", key, value)
        for relative in (bootstrap.COMMON, *(client[0] for client in bootstrap.CLIENTS)):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((ROOT / relative).read_bytes().replace(b"\r\n", b"\n"))
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "-m", "feat: base")
        self.base = git(self.root, "rev-parse", "HEAD")
        self.fragment = bootstrap.CLIENTS[0][0]

    def findings(self) -> list[tuple[str, str]]:
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "--allow-empty", "-m", "docs: change")
        report = checker.check(self.root, self.base, "HEAD")
        return [(item["path"], item["rule"]) for item in report["findings"]]

    def rewrite(self, relative: str, old: str, new: str) -> None:
        path = self.root / relative
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8", newline="\n")

    def test_a_hand_edit_of_a_generated_block_is_refused_even_when_it_only_deletes(self):
        text = (self.root / self.fragment).read_text(encoding="utf-8")
        line = text.split(bootstrap.BEGIN + "\n", 1)[1].split("\n", 1)[0]
        self.rewrite(self.fragment, line + "\n", "")
        self.assertEqual([(self.fragment, "stale-bootstrap-block")], self.findings())

    def test_a_fragment_that_exists_and_cannot_be_read_fails_the_check(self):
        self.rewrite(self.fragment, bootstrap.BEGIN, "A local line.\n\n" + bootstrap.BEGIN)
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "-m", "docs: change")
        failure = checker.AuthoringError("git show failed: timed out")
        with mock.patch.object(checker, "_file_text", side_effect=failure), self.assertRaises(checker.AuthoringError):
            checker.bootstrap_findings(self.root, self.base, "HEAD")

    def test_a_fragment_that_is_not_text_fails_the_check(self):
        (self.root / self.fragment).write_bytes(b"\x00\x01binary")
        with self.assertRaises(checker.AuthoringError):
            checker.bootstrap_findings(self.root, self.base, None)

    def test_a_change_outside_the_block_is_accepted(self):
        self.rewrite(self.fragment, bootstrap.BEGIN, "A local line.\n\n" + bootstrap.BEGIN)
        self.assertEqual([], self.findings())


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        git(self.root, "init", "--quiet")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
            git(self.root, "config", key, value)
        self.write("src/orders.ts", "export const value = 1;\n")
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "-m", "feat: base")
        self.base = git(self.root, "rev-parse", "HEAD")

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_working_tree_and_head(self):
        self.write("tests/test_orders.py", "value = 1  # note\n")
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "-m", "test: add orders")
        self.write("tests/test_more.py", "other = 2\nmore = 3  # note\n")
        code, report, _ = run("--repository", str(self.root), "--base", self.base)
        self.assertEqual(1, code)
        self.assertEqual(
            [("tests/test_more.py", 2, "test-comment"), ("tests/test_orders.py", 1, "test-comment")],
            [(item["path"], item["line"], item["rule"]) for item in report["findings"]],
        )
        code, report, _ = run("--repository", str(self.root), "--base", self.base, "--head", "HEAD")
        self.assertEqual((1, 1), (code, report["checkedFiles"]))
        self.assertEqual(["tests/test_orders.py"], [item["path"] for item in report["findings"]])

    def test_a_subdirectory_checkout_checks_the_whole_working_tree(self):
        self.write("tests/test_orders.py", "value = 1  # note\n")
        self.write("src/tool.py", "value = 2\n")
        for setting in ("true", "false"):
            with self.subTest(diff_relative=setting):
                git(self.root, "config", "diff.relative", setting)
                code, report, _ = run("--repository", str(self.root / "src"), "--base", self.base)
                self.assertEqual((1, 2), (code, report["checkedFiles"]))
                self.assertEqual([("tests/test_orders.py", 1, "test-comment")], [(item["path"], item["line"], item["rule"]) for item in report["findings"]])

    def test_a_commit_range_of_a_bare_repository_is_checked(self):
        self.write("tests/test_orders.py", "value = 1  # note\n")
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "-m", "test: add orders")
        bare = self.root / "bare.git"
        git(self.root, "clone", "--quiet", "--bare", str(self.root), str(bare))
        code, report, _ = run("--repository", str(bare), "--base", self.base, "--head", "HEAD")
        self.assertEqual(1, code)
        self.assertEqual([("tests/test_orders.py", 1, "test-comment")], [(item["path"], item["line"], item["rule"]) for item in report["findings"]])

    def test_a_committed_utf16_file_is_checked_like_the_working_tree(self):
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_wide.py").write_bytes("value = 1  # note\n".encode("utf-16"))
        (self.root / "tests" / "test_clean_wide.py").write_bytes("value = 1\n".encode("utf-16"))
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "-m", "test: add wide files")
        for arguments in ((), ("--head", "HEAD")):
            with self.subTest(arguments=arguments):
                code, report, _ = run("--repository", str(self.root), "--base", self.base, *arguments)
                self.assertEqual((1, 2), (code, report["checkedFiles"]))
                self.assertEqual([("tests/test_wide.py", 1, "test-comment")], [(item["path"], item["line"], item["rule"]) for item in report["findings"]])

    def test_committed_docstring_exits_1(self):
        self.write("scripts/tests/test_orders.py", 'def test_total():\n    """Checks the total."""\n    assert True\n')
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "-m", "test: add orders")
        code, report, _ = run("--repository", str(self.root), "--base", self.base, "--head", "HEAD")
        self.assertEqual(1, code)
        self.assertEqual([{"path": "scripts/tests/test_orders.py", "line": 2, "rule": "test-docstring"}], report["findings"])

    def test_clean_change_exits_0(self):
        self.write("src/orders.ts", "export const value = 2;\n")
        code, report, _ = run("--repository", str(self.root), "--base", self.base)
        self.assertEqual(0, code)
        self.assertEqual({"base": self.base, "head": None, "checkedFiles": 1, "findings": [], "valid": True}, report)

    def test_invalid_input_exits_2(self):
        self.assertEqual(2, run("--repository", str(self.root), "--base", "missing-revision")[0])
        self.assertEqual(2, run("--repository", str(self.root))[0])
        self.assertEqual(2, run("--repository", str(self.root / "missing"), "--base", "HEAD")[0])


if __name__ == "__main__":
    unittest.main()
