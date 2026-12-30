from __future__ import annotations

import codecs
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import scan_sensitive_content as scanner
from scripts.tests.support import git

VALUE = "a1B2c3D4" + "e5F6g7H8"
BODY = "a1B2c3D4" * 12
CAPITALIZED = "YOUR_PERSONAL_ACCESS_TOKEN_GOES_HERE"
LETTERS = "abcdefghijklmnopqrstuvwxyz" * 2
DISCORD_HOOK_PATH = "https://discord.com/api/webhooks/123456789012345678/"
PROVIDER_PREFIXES = ("gsk_", "xai-", "pplx-", "r8_", "hf_", "api_org_")
PRIVATE_KEY_BEGIN = "-----BEGIN " + "RSA PRIVATE KEY-----"
PRIVATE_KEY_END = "-----END " + "RSA PRIVATE KEY-----"
SAMPLES = {
    "private-key": PRIVATE_KEY_BEGIN,
    "github-token": "token ghp_" + "a1B2c3D4" * 5,
    "aws-access-key": "key AKIA" + "ABCDEFGH" + "IJKLMNOP",
    "slack-token": "xox" + "b-1234567890-abcdef",
    "provider-api-key": "OPENAI sk-" + "a1B2c3D4" * 5,
    "atlassian-token": "ATATT" + "3xFfGF0a" * 5,
    "google-api-key": "AIza" + "Sy" + "a1B2c3D4e5" * 3 + "abc",
    "jwt": "eyJ" + "hbGciOiJI" + ".eyJ" + "zdWIiOiIx" + ".SflKxwRJSM",
    "authorization-header": "Authorization: Bearer " + VALUE,
    "url-credentials": "https://deploy:" + "s3cr3tPass" + "@example.invalid/repo",
    "connection-string-password": "Server=db;User Id=app;Password=" + "Hunter2x" + ";",
    "signed-url": "https://bucket.example.invalid/f?X-Amz-Signature=" + VALUE + "a7b8",
    "cli-credential": "mysql --password=" + VALUE + " db",
    "secret-assignment": "export API_TOKEN=" + VALUE,
}
CLEAN = (
    "password=<password>",
    "TOKEN=${TOKEN}",
    'API_KEY: "****"',
    "Authorization: Bearer <token>",
    "postgres://user:changeme@db.example.invalid/app",
    "Password=example;",
    "TOKEN_RE = re.compile(r'x')",
    "TOKEN = os.environ.get('GITHUB_TOKEN')",
    "SECRET_NAMES = ['a1', 'b2']",
    'PASSWORD_FIELD = "password"',
    "token = abc12345678",
    "API_TOKEN=short1",
    "Password=%DB_PASSWORD%;",
    "SECRET_ROTATION_DATE=2026-09-29",
    "PWD=/home/runner/work;",
    "$env:API_TOKEN = $secret",
    "$env:API_TOKEN = (Get-Secret)",
    "$env:API_TOKEN = Get-Token1($vault)",
    "$env:API_TOKEN = '<token>'",
    "$env:API_TOKEN = 'short1'",
    "$env:API_TOKEN = 'nodigitshere'",
    "$env:API_TOKEN -eq 'a1b2c3d4e5'",
    "$env:PATH = 'tools1/bin2/run3'",
    "setx API_TOKEN %API_TOKEN%",
    "[Environment]::SetEnvironmentVariable('API_TOKEN', $value, 'User')",
    "glpat-" + "x" * 20,
    "ABIA" + "X" * 16,
    "ABSK" + "x" * 60,
    *(prefix + "x" * 40 for prefix in PROVIDER_PREFIXES),
    "sk_test_" + "x" * 24,
    "npm_" + "0" * 36,
    "AGE-SECRET-KEY-1" + "Q" * 58,
    "https://hooks.slack.com/services/T00000000/B00000000/" + "X" * 24,
    "glpat-your-personal-access-token",
    "xapp-your-app-level-token",
    "hvs.your-vault-token-goes-here",
    "A3-XXXXXX-XXXXXX-XXXXX-XXXXX-XXXXX-XXXXX",
    "https://xxxxx.webhook.office.com/webhookb2/xxxxx@xxxxx/IncomingWebhook/xxxxx/xxxxx",
    "hf_tokenizer_name",
    "sk_live_short1",
    "xoxc-" + "configuration_2",
    "glpat-" + "personal_access_token_name=1",
    "xapp-1-" + "X" * 30,
    "pypi-AgEIcHlwaS5vcmc" + "x" * 60,
    "ops_eyJ" + "x" * 100,
    "ATCTT" + "x" * 40,
    "dckr_pat_" + "your-docker-hub-access-token",
    "GOCSPX-" + "x" * 28,
    "ya29." + "your-google-oauth-access-token",
    "SG." + "x" * 22 + "." + "x" * 43,
    DISCORD_HOOK_PATH + "x" * 68,
    "abcdefghijklmn.atlasv1." + "x" * 60,
    BODY[:3] + "8Q~" + BODY[:40],
    *("glpat-" + letters + "1" + LETTERS[:8] for letters in (LETTERS[:33], LETTERS[:33].upper())),
    *(prefix + CAPITALIZED for prefix in ("ATCTT", "ATBB", "glpat-", "GR1348941", "dckr_pat_", "GOCSPX-", "ya29.", "hvs.", "abcdefghijklmn.atlasv1.")),
    *(
        prefix + CAPITALIZED.replace("_", "-")
        for prefix in ("xoxc-", "xapp-1-", DISCORD_HOOK_PATH, "https://contoso.webhook.office.com/webhookb2/")
    ),
)
PERCENT_ENCODED = {
    "signed-url": "https://account.blob.example.invalid/c/f?sv=2024-01-01&sig=" + "a1B2c3D4e5F6g7H8" + "%2B" + "i9J0" + "%3D",
    "url-credentials": "https://deploy:" + "p%40ss" + "w0rd" + "@example.invalid/repo",
}
PUNCTUATED = {
    "url-credentials": tuple("https://deploy:" + password + "@example.invalid/repo" for password in ("Pa$" + "sw0rd9", "s3*cr" + "3t", "ab[1" + "]cd", "x<9" + "y{z")),
    "connection-string-password": tuple("Server=db;Password=" + password + ";" for password in ("Hun$" + "ter2", "Hu*n" + "ter2", "Hu[n" + "]ter2", "Hun>" + "ter}2", "Hu<n" + "t>er2", "Hu{n" + "t}er2", "Hun$" + "{t}er2")),
}
TEMPLATES = (
    "https://deploy:<password>@example.invalid/repo",
    "https://deploy:${DEPLOY_PASSWORD}@example.invalid/repo",
    "https://deploy:$DEPLOY_PASSWORD@example.invalid/repo",
    "https://deploy:$(get-password)@example.invalid/repo",
    "https://deploy:{{password}}@example.invalid/repo",
    "https://deploy:[password]@example.invalid/repo",
    "https://deploy:ab****@example.invalid/repo",
    "Server=db;Password=$env:DB_PASSWORD;",
    "Server=db;Password={0};",
    "Server=db;Password='$1';",
)
POWERSHELL = (
    "$env:API_TOKEN = '" + VALUE + "'",
    '$env:API_TOKEN="' + VALUE + '"',
    "$env:API_TOKEN = " + VALUE,
    "${env:API_TOKEN} = '" + VALUE + "'",
    "$Env:Api_Token = '" + VALUE + "'",
    "setx API_TOKEN " + VALUE,
    'setx.exe /M API_TOKEN "' + VALUE + '"',
    "SETX api_token '" + VALUE + "' /M",
    "[Environment]::SetEnvironmentVariable('API_TOKEN', '" + VALUE + "', 'User')",
    '[System.Environment]::SetEnvironmentVariable("API_TOKEN", "' + VALUE + '")',
    'Environment.SetEnvironmentVariable("API_TOKEN", "' + VALUE + '");',
)
SLACK_HOOK_PATH = "https://hooks.slack.com/services/T" + BODY[:8].upper() + "/B" + BODY[8:16].upper() + "/"
GUID = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
BECH32 = "QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L" * 2
PROVIDER_SAMPLES = (
    ("aws-access-key", "ABIA" + BODY[:16].upper()),
    ("aws-access-key", "ACCA" + BODY[:16].upper()),
    ("aws-access-key", "ABSK" + BODY[:64]),
    ("slack-token", "xoxc-" + BODY[:40]),
    ("slack-token", "xapp-1-" + BODY[:30]),
    *(("provider-api-key", prefix + BODY[:52]) for prefix in PROVIDER_PREFIXES),
    ("atlassian-token", "ATCTT" + BODY[:40]),
    ("atlassian-token", "ATBB" + BODY[:32]),
    *(("gitlab-token", f"gl{kind}-" + BODY[:24]) for kind in ("pat", "dt", "rt", "ptt", "cbt", "ft", "imt", "soat", "ffct", "oas", "agent")),
    ("gitlab-token", "GR1348941" + BODY[:20]),
    *(("gitlab-token", "glpat-" + letters + "1" + LETTERS[:8]) for letters in (LETTERS[:32], LETTERS[:32].upper())),
    ("npm-token", "npm_" + BODY[:36]),
    ("pypi-token", "pypi-AgEIcHlwaS5vcmc" + BODY[:60]),
    ("pypi-token", "pypi-AgENdGVzdC5weXBpLm9yZw" + BODY[:60]),
    ("docker-token", "dckr_pat_" + BODY[:27]),
    ("docker-token", "dckr_oat_" + BODY[:32]),
    ("google-oauth-token", "GOCSPX-" + BODY[:28]),
    ("google-oauth-token", "ya29." + BODY[:60]),
    ("azure-client-secret", BODY[:3] + "8Q~" + BODY[:34]),
    ("azure-client-secret", "The secret is " + BODY[:3] + "8Q~" + BODY[:34] + "."),
    ("stripe-key", "sk_live_" + BODY[:24]),
    ("stripe-key", "rk_test_" + BODY[:24]),
    ("stripe-key", "whsec_" + BODY[:32]),
    ("sendgrid-key", "SG." + BODY[:22] + "." + BODY[:43]),
    *(("hashicorp-token", prefix + BODY[:90]) for prefix in ("hvs.", "hvb.", "hvr.")),
    ("hashicorp-token", BODY[:14] + ".atlasv1." + BODY[:67]),
    ("onepassword-token", "ops_eyJ" + BODY * 2),
    ("onepassword-token", "A3-" + "-".join(("A1B2C3", "D4A1B2", "C3D4A", "1B2C3", "D4A1B", "2C3D4"))),
    ("onepassword-token", "A3-" + "-".join(("A1B2C3", "D4A1B2C3D4A", "1B2C3", "D4A1B", "2C3D4"))),
    ("age-secret-key", "AGE-SECRET-KEY-1" + BECH32[:58]),
    ("webhook-url", SLACK_HOOK_PATH + BODY[:24]),
    ("webhook-url", f"https://contoso.webhook.office.com/webhookb2/{GUID}@{GUID}/IncomingWebhook/" + BODY[:32] + f"/{GUID}"),
    ("webhook-url", DISCORD_HOOK_PATH + BODY[:68]),
)
STRUCTURED_ASSIGNMENTS = (
    '{"password": "' + VALUE + '"}',
    '  "db_password" : "' + VALUE + '",',
    "client_secret: " + VALUE,
    "  clientSecret: '" + VALUE + "'",
    "run it with DB_PASSWORD=" + VALUE + " today",
    "Server=db;AccountKey=" + VALUE + "==;",
    "x-api-key: " + VALUE,
    'curl -H "X-Api-Key: ' + VALUE + '" example.invalid',
    "password = " + VALUE,
    "client_secret = " + VALUE,
    "aws_secret_access_key = " + VALUE,
    'api_key = "' + VALUE + '"',
    '{"access_token": "' + VALUE + '"}',
    '{"refresh_token":"' + VALUE + '"}',
    "id_token: " + VALUE,
    "oauthAccessToken = " + VALUE,
    "//registry.npmjs.org/:_authToken=" + VALUE,
    "_auth=" + VALUE,
    "//registry.example.invalid/:_password=" + VALUE,
    "--password: " + VALUE,
    "  .client_secret: " + VALUE,
    ".AccountKey=" + VALUE,
    "-Dspring.datasource.password=" + VALUE,
)
STRUCTURED_CLEAN = (
    '{"password": "<password>"}',
    '"password": "short1"',
    '"password": "' + "x" * 12 + '"',
    "client_secret: ${CLIENT_SECRET}",
    "x-api-key: <key>",
    "AccountKey=<key>;",
    "AccountKey=%STORAGE_KEY%;",
    "secret_name: my-secret-" + "v1234",
    "password_hash: " + VALUE,
    "token = abc12345678",
    "run it with DB_PASSWORD=$DB_PASSWORD today",
    "password = <password>",
    "password = $" + "{DB_PASSWORD}",
    "password = get_password1()",
    "valid_token = " + VALUE,
    "next_page_token = " + VALUE,
    "basic_auth = " + VALUE,
    ":_authToken=$" + "{NPM_TOKEN}",
)
ESCAPED_QUOTES = (
    ("secret-assignment", '"body": "{\\"password\\": \\"' + VALUE + '\\"}"'),
    ("secret-assignment", '"body": "{\\"access_token\\":\\"' + VALUE + '\\"}"'),
    ("secret-assignment", '"{\\\\\\"client_secret\\\\\\": \\\\\\"' + VALUE + '\\\\\\"}"'),
    ("secret-assignment", 'bash -c "export API_TOKEN=\\"' + VALUE + '\\""'),
    ("secret-assignment", '"[Environment]::SetEnvironmentVariable(\\"API_TOKEN\\", \\"' + VALUE + '\\")"'),
    ("secret-assignment", '"setx \\"API_TOKEN\\" \\"' + VALUE + '\\""'),
    ("authorization-header", '"{\\"Authorization\\": \\"Bearer ' + VALUE + '\\"}"'),
    ("cli-credential", 'bash -c "mysql --password=\\"' + VALUE + '\\" db"'),
    ("cli-credential", 'bash -c "curl -u \\"admin:' + VALUE + '\\" https://x.example.invalid/api"'),
    ("cli-credential", 'bash -c "sshpass -p \\"' + VALUE + '\\" ssh host"'),
)
ESCAPED_CLEAN = (
    '"{\\"password\\": \\"<password>\\"}"',
    '"{\\"password\\": \\"short1\\"}"',
    '"{\\"access_token\\": \\"' + "x" * 12 + '\\"}"',
    '"{\\"Authorization\\": \\"Bearer <token>\\"}"',
    "password = C:\\" + VALUE,
)
CLI_CREDENTIALS = (
    "mysql --password=" + VALUE + " db",
    "tool --db-password " + VALUE,
    "gh auth --token='" + VALUE + "'",
    "curl -u admin:" + VALUE + " https://x.example.invalid/api",
    "curl -s --user=admin:" + VALUE + " https://x.example.invalid/api",
    'curl -X POST -u "admin:' + VALUE + '" https://x.example.invalid/api',
    "sshpass -p '" + VALUE + "' ssh host",
    "sshpass -v -p" + VALUE + " ssh host",
)
CLI_CLEAN = (
    "mysql --password=$" + "DB_PASSWORD db",
    "tool --password <password>",
    "tool --password-file secrets1.txt",
    "tool --passphrase " + VALUE,
    'curl -u "$USER:$' + 'PASS" https://x.example.invalid',
    "curl -u admin https://x.example.invalid",
    "curl https://x.example.invalid | tool -u admin:" + VALUE,
    'sshpass -p "$' + 'SSHPASS" ssh host',
)
PNG_HEADER =b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"


ALGORITHM_OLD = [
    "#include <stdio.h>", "", "// Frobs foo heartily", "int frobnitz(int foo)", "{", "    int i;", "    for(i = 0; i < 10; i++)",
    "    {", '        printf("Your answer is: ");', '        printf("%d\\n", foo);', "    }", "}", "", "int fact(int n)", "{",
    "    if(n > 1)", "    {", "        return fact(n-1) * n;", "    }", "    return 1;", "}", "",
    "int main(int argc, char **argv)", "{", "    frobnitz(fact(10));", "}",
]
ALGORITHM_NEW = [
    "#include <stdio.h>", "", "int fib(int n)", "{", "    if(n > 2)", "    {", "        return fib(n-1) + fib(n-2);", "    }",
    "    return 1;", "}", "", "// Frobs foo heartily", "int frobnitz(int foo)", "{", "    int i;", "    for(i = 0; i < 10; i++)",
    "    {", '        printf("%d\\n", foo);', "    }", "}", "", "int main(int argc, char **argv)", "{", "    frobnitz(fib(10));", "}",
]


def utf16(text: str) -> bytes:
    return codecs.BOM_UTF16_LE + text.encode("utf-16-le")


def run(*arguments: str, stdin: str | bytes = "") -> tuple[int, str, str]:
    stdout, stderr = io.TextIOWrapper(io.BytesIO(), encoding="utf-8"), io.StringIO()
    source = io.TextIOWrapper(io.BytesIO(stdin if isinstance(stdin, bytes) else stdin.encode("utf-8")), encoding="utf-8")
    with mock.patch.object(sys, "stdin", source), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = scanner.main(list(arguments))
        except SystemExit as exit:
            code = exit.code
    stdout.flush()
    return code, stdout.buffer.getvalue().decode("utf-8"), stderr.getvalue()


def scan_seconds(unit: str, count: int) -> float:
    started = time.process_time()
    found = scanner.matches(unit * count)
    elapsed = time.process_time() - started
    if found:
        raise AssertionError(f"unexpected findings in {unit!r}: {found[:3]}")
    return elapsed


class RuleTests(unittest.TestCase):
    def assert_scan_stays_linear(self, unit: str, count: int) -> None:
        full = scan_seconds(unit, count)
        if full < 2:
            return
        part = min(scan_seconds(unit, count // 8) for _ in range(3))
        self.assertLess(min(full, scan_seconds(unit, count)), 24 * part, "8 times the text: 8 when linear, 64 when quadratic")

    def test_each_rule_finds_its_sample(self):
        for rule, line in SAMPLES.items():
            with self.subTest(rule):
                self.assertEqual([rule], sorted({found for found, _, _ in scanner.matches(line)}))

    def test_powershell_assignments_are_secret_assignments(self):
        for line in POWERSHELL:
            with self.subTest(line):
                self.assertEqual(["secret-assignment"], sorted({found for found, _, _ in scanner.matches(line)}))

    def test_each_provider_shape_finds_its_rule(self):
        for rule, line in PROVIDER_SAMPLES:
            with self.subTest(line):
                self.assertEqual([rule], sorted({found for found, _, _ in scanner.matches(line)}))

    def test_placeholders_and_code_are_not_findings(self):
        for line in CLEAN:
            with self.subTest(line):
                self.assertEqual([], scanner.matches(line))

    def test_an_at_sign_after_the_query_or_fragment_is_not_url_user_information(self):
        for line in (
            r'r"|ssh:' + r'//(?:git@)?(?:github\.com(?::22)?|ssh\.github\.com:443)/"',
            "https:" + "//example.invalid/a?user:abcd@x",
            "https:" + "//example.invalid#user:abcd@x",
        ):
            with self.subTest(line):
                self.assertEqual([], scanner.matches(line))

    def test_percent_encoded_values_are_found(self):
        for rule, line in PERCENT_ENCODED.items():
            with self.subTest(rule):
                self.assertEqual([rule], sorted({found for found, _, _ in scanner.matches(line)}))
                self.assertEqual({rule: 1}, dict(scanner.redact(line)[1]))

    def test_passwords_with_template_characters_are_found(self):
        for rule, lines in PUNCTUATED.items():
            for line in lines:
                with self.subTest(line):
                    self.assertEqual([rule], sorted({found for found, _, _ in scanner.matches(line)}))

    def test_assigned_passwords_with_symbols_or_non_ascii_letters_are_found(self):
        for line in (
            "PASSWORD=" + "P@ssw" + "0rd123",
            "DB_PASSWORD=" + "P@ssw" + "0rd!",
            "password: " + "Abc123" + "!@#xyz",
            "PASSWORD=" + "pässw" + "0rd123",
            "API_TOKEN=" + "ab#cd" + "ef-12",
        ):
            with self.subTest(line):
                self.assertEqual(["secret-assignment"], sorted({found for found, _, _ in scanner.matches(line)}))
                self.assertEqual({"secret-assignment": 1}, dict(scanner.redact(line)[1]))

    def test_symbol_values_that_are_placeholders_are_not_findings(self):
        for line in (
            "PASSWORD=$" + "{DB_PASSWORD_1}",
            "PASSWORD=<your" + "-password-1>",
            'PASSWORD="$' + '(get 12345678)"',
            "password: *db_pass" + "word_1",
            "password: &anchor" + "_db_1x",
        ):
            with self.subTest(line):
                self.assertEqual([], scanner.matches(line))

    def test_template_shapes_are_not_findings(self):
        for line in TEMPLATES:
            with self.subTest(line):
                self.assertEqual([], scanner.matches(line))

    def test_structured_and_mid_line_assignments_are_found(self):
        for line in STRUCTURED_ASSIGNMENTS:
            with self.subTest(line):
                self.assertEqual(["secret-assignment"], sorted({found for found, _, _ in scanner.matches(line)}))
                redacted, counts = scanner.redact(line)
                self.assertEqual({"secret-assignment": 1}, dict(counts))
                self.assertNotIn(VALUE, redacted)

    def test_structured_placeholders_and_other_keys_are_not_findings(self):
        for line in STRUCTURED_CLEAN:
            with self.subTest(line):
                self.assertEqual([], scanner.matches(line))

    def test_command_line_credentials_are_found(self):
        for line in CLI_CREDENTIALS:
            with self.subTest(line):
                self.assertEqual(["cli-credential"], sorted({found for found, _, _ in scanner.matches(line)}))
                redacted, counts = scanner.redact(line)
                self.assertEqual({"cli-credential": 1}, dict(counts))
                self.assertNotIn(VALUE, redacted)

    def test_command_line_placeholders_and_other_options_are_not_findings(self):
        for line in CLI_CLEAN:
            with self.subTest(line):
                self.assertEqual([], scanner.matches(line))

    def test_values_and_names_in_escaped_quotes_are_found(self):
        for rule, line in ESCAPED_QUOTES:
            with self.subTest(line):
                self.assertEqual([rule], sorted({found for found, _, _ in scanner.matches(line)}))
                redacted, counts = scanner.redact(line)
                self.assertEqual({rule: 1}, dict(counts))
                self.assertEqual(line.replace(VALUE, f"[REDACTED:{rule}]"), redacted)

    def test_placeholders_in_escaped_quotes_are_not_findings(self):
        for line in ESCAPED_CLEAN:
            with self.subTest(line):
                self.assertEqual([], scanner.matches(line))

    def test_long_runs_of_backslashes_stay_fast(self):
        for unit in ("\\", "TOKEN\\\\\\\\", "password: \\\\\\\\", "--token \\\\\\\\"):
            with self.subTest(unit=unit):
                self.assert_scan_stays_linear(unit, 20000)

    def test_a_value_that_two_rules_find_is_one_finding(self):
        line = "Password=" + VALUE + ";"
        self.assertEqual([("connection-string-password", 9, 9 + len(VALUE))], scanner.matches(line))

    def test_long_runs_of_command_words_stay_fast(self):
        for unit in ("curl -x ", "sshpass -x ", "--a-b-c-d-e-f ", "--a-b-c-d-"):
            with self.subTest(unit=unit):
                self.assert_scan_stays_linear(unit, 20000)

    def test_a_long_run_of_key_words_in_a_member_stays_fast(self):
        for unit in ("secret_", "x_api_key"):
            with self.subTest(unit=unit):
                self.assert_scan_stays_linear(unit, 20000)

    def test_long_runs_of_assignments_stay_fast(self):
        for unit in ("TOKEN=", "/SECRET=", "password: "):
            with self.subTest(unit=unit):
                self.assert_scan_stays_linear(unit, 10000)

    def test_a_value_longer_than_the_bound_is_still_found(self):
        self.assertEqual(["secret-assignment"], sorted({found for found, _, _ in scanner.matches("API_TOKEN=" + "a1" * 200)}))
    def test_a_value_longer_than_the_bound_is_redacted_whole(self):
        for length in (256, 257, 300, 600):
            with self.subTest(length=length):
                redacted, counts = scanner.redact("export API_TOKEN=" + "a1" * (length // 2) + "b" * (length % 2) + " end")
                self.assertEqual("export API_TOKEN=[REDACTED:secret-assignment] end", redacted)
                self.assertEqual(1, counts["secret-assignment"])
        self.assertEqual([], scanner.matches("API_TOKEN=" + "a1" * 200 + "(x)"))

    def test_a_long_run_of_keywords_stays_fast(self):
        self.assert_scan_stays_linear("TOKEN_", 20000)

    def test_quoted_diff_path_keeps_raw_and_escaped_characters(self):
        self.assertEqual('café "中".md', scanner._diff_path('+++ "b/café \\"\\344\\270\\255\\".md"'))
        self.assertEqual("a\tb\\c.md", scanner._diff_path('+++ "b/a\\tb\\\\c.md"'))
        self.assertEqual("plain name.md", scanner._diff_path("+++ b/plain name.md\t"))
        self.assertEqual("a8b.md", scanner._diff_path('+++ "b/a\\8b.md"'))
        self.assertIsNone(scanner._diff_path("+++ /dev/null"))

    def test_findings_never_carry_the_value(self):
        findings = scanner.scan_lines("notes.md", [(4, SAMPLES["secret-assignment"])])
        self.assertEqual([{"path": "notes.md", "line": 4, "rule": "secret-assignment"}], findings)
        self.assertNotIn(VALUE, json.dumps(findings))

    def test_the_scanner_and_its_tests_hold_no_finding(self):
        paths = [str(ROOT / "scripts/scan_sensitive_content.py"), str(Path(__file__).resolve())]
        self.assertEqual(([], 2), scanner.scan_paths(paths))


class RedactionTests(unittest.TestCase):
    def test_values_are_replaced_and_counted(self):
        text = f"curl -H 'Authorization: Bearer {VALUE}'\nexport API_TOKEN={VALUE}\nplain line\n"
        redacted, counts = scanner.redact(text)
        self.assertEqual(
            "curl -H 'Authorization: Bearer [REDACTED:authorization-header]'\nexport API_TOKEN=[REDACTED:secret-assignment]\nplain line\n",
            redacted,
        )
        self.assertEqual({"authorization-header": 1, "secret-assignment": 1}, dict(counts))

    def test_whole_private_key_block_is_replaced(self):
        text = f"before\n{PRIVATE_KEY_BEGIN}\nMIIEvQIBADANBgkq\n{PRIVATE_KEY_END}\nafter\n"
        redacted, counts = scanner.redact(text)
        self.assertEqual("before\n[REDACTED:private-key]\nafter\n", redacted)
        self.assertEqual({"private-key": 1}, dict(counts))

    def test_private_key_without_end_is_replaced_to_the_end(self):
        redacted, _ = scanner.redact(f"before\n{PRIVATE_KEY_BEGIN}\nMIIEvQIBADANBgkq\n")
        self.assertEqual("before\n[REDACTED:private-key]", redacted)

    def test_prefixed_tokens_keep_their_prefix(self):
        gitlab, webhook = "token glpat-" + BODY[:24], SLACK_HOOK_PATH + BODY[:24]
        redacted, counts = scanner.redact(f"{gitlab}\n{webhook}\n")
        self.assertEqual(f"token glpat-[REDACTED:gitlab-token]\n{SLACK_HOOK_PATH}[REDACTED:webhook-url]\n", redacted)
        self.assertEqual({"gitlab-token": 1, "webhook-url": 1}, dict(counts))
        findings = scanner.scan_lines("notes.md", [(1, gitlab)])
        self.assertEqual([{"path": "notes.md", "line": 1, "rule": "gitlab-token"}], findings)
        self.assertNotIn(BODY[:24], json.dumps(findings))


class GateDiffSettingsTests(unittest.TestCase):
    def test_the_scan_and_the_gate_pin_the_same_diff_settings(self):
        import review_approval

        self.assertEqual(scanner.DIFF_CONFIG, review_approval.DIFF_CONFIG)


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, relative: str, data: str | bytes) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
        return path

    def test_scan_paths(self):
        dirty = self.write("dirty.env", f"# settings\nexport API_TOKEN={VALUE}\n")
        clean = self.write("clean.md", "TOKEN=<token>\n")
        binary = self.write("image.bin", b"\0\x01" + VALUE.encode())
        code, output, _ = run("scan", str(dirty), str(clean), str(binary))
        report = json.loads(output)
        self.assertEqual(1, code)
        self.assertEqual((3, False), (report["scannedSources"], report["valid"]))
        self.assertEqual([{"path": str(dirty), "line": 2, "rule": "secret-assignment"}], report["findings"])
        self.assertNotIn(VALUE, output)
        self.assertEqual(0, run("scan", str(clean))[0])

    def test_scan_stdin(self):
        code, output, _ = run("scan", "--stdin", stdin="ok\n" + SAMPLES["authorization-header"] + "\n")
        self.assertEqual(1, code)
        self.assertEqual([{"path": "<stdin>", "line": 2, "rule": "authorization-header"}], json.loads(output)["findings"])

    def test_redact_writes_text_and_counts(self):
        path = self.write("output.log", f"export API_TOKEN={VALUE}\n")
        code, output, error = run("redact", str(path))
        self.assertEqual(0, code)
        self.assertEqual("export API_TOKEN=[REDACTED:secret-assignment]\n", output)
        self.assertEqual({"redactions": {"secret-assignment": 1}}, json.loads(error))
        self.assertEqual((0, "clean\n"), run("redact", stdin="clean\n")[:2])

    def test_scan_and_redact_read_wide_and_byte_order_marked_text(self):
        text = "# settings\r\n" + POWERSHELL[0] + "\r\n"
        encoded = {
            "bom-utf-16-le.ps1": utf16(text),
            "bom-utf-16-be.ps1": codecs.BOM_UTF16_BE + text.encode("utf-16-be"),
            "bom-utf-32-le.ps1": codecs.BOM_UTF32_LE + text.encode("utf-32-le"),
            "bom-utf-32-be.ps1": codecs.BOM_UTF32_BE + text.encode("utf-32-be"),
            "utf-16-le.ps1": text.encode("utf-16-le"),
            "utf-16-be.ps1": text.encode("utf-16-be"),
        }
        paths = [str(self.write(name, data)) for name, data in encoded.items()]
        marked = str(self.write("bom-utf-8.env", codecs.BOM_UTF8 + SAMPLES["secret-assignment"].encode() + b"\n"))
        code, output, _ = run("scan", *paths, marked)
        report = json.loads(output)
        self.assertEqual((1, 7), (code, report["scannedSources"]))
        expected = [{"path": path, "line": 2, "rule": "secret-assignment"} for path in paths]
        self.assertEqual([*expected, {"path": marked, "line": 1, "rule": "secret-assignment"}], report["findings"])
        self.assertNotIn(VALUE, output)
        self.assertEqual((0, "# settings\r\n$env:API_TOKEN = '[REDACTED:secret-assignment]'\r\n"), run("redact", paths[0])[:2])

    def mixed_files(self) -> dict[str, bytes]:
        assignment = SAMPLES["secret-assignment"].encode()
        listing = "Directory\r\n  notes.txt\r\n".encode("utf-16-le")
        return {
            "ascii-then-wide.log": assignment + b"\r\n" + listing,
            "ascii-then-wide-odd.log": assignment + b"!\r\n" + listing,
            "wide-then-ascii.log": listing + assignment + b"\r\n",
            "marked-then-ascii.log": utf16("Directory\r\n") + assignment + b"\r\n",
            "ascii-then-marked.log": assignment + b"\r\n" + utf16("Directory\r\n"),
            "marked-wide-then-odd-ascii.log": utf16("Directory\r\n") + b"!" + assignment + b"\r\n",
        }

    def test_ascii_glued_to_the_end_of_utf_16_text_is_scanned(self):
        assignment = SAMPLES["secret-assignment"].encode()
        wide = "done x".encode("utf-16-le")
        files = {"glued-marked.bin": codecs.BOM_UTF16_LE + wide + assignment + b"\r\n", "glued-unmarked.bin": wide + assignment + b"\r\n"}
        paths = [str(self.write(name, data)) for name, data in files.items()]
        code, output, _ = run("scan", *paths)
        self.assertEqual(1, code)
        self.assertEqual(set(paths), {finding["path"] for finding in json.loads(output)["findings"]})
        for name, data in files.items():
            with self.subTest(name):
                self.assertEqual(1, run("scan", "--stdin", stdin=data)[0])

    def test_a_keyword_glued_to_the_end_of_utf_16_big_endian_text_is_scanned(self):
        assignment = ("PASSWORD=" + VALUE).encode()
        wide = "done x".encode("utf-16-be")
        files = {
            "glued-be-marked.bin": codecs.BOM_UTF16_BE + wide + assignment,
            "glued-be-unmarked.bin": wide + assignment,
            "glued-be-odd-offset.bin": b"a" + wide + assignment,
        }
        paths = [str(self.write(name, data)) for name, data in files.items()]
        code, output, _ = run("scan", *paths)
        self.assertEqual(1, code)
        self.assertEqual(set(paths), {finding["path"] for finding in json.loads(output)["findings"]})
        self.assertEqual({"secret-assignment"}, {finding["rule"] for finding in json.loads(output)["findings"]})
        for name, data in files.items():
            with self.subTest(name):
                self.assertEqual(1, run("scan", "--stdin", stdin=data)[0])

    def test_a_placeholder_glued_to_the_end_of_utf_16_big_endian_text_is_not_a_finding(self):
        wide = "done x".encode("utf-16-be")
        files = {
            "placeholder-be-marked.bin": codecs.BOM_UTF16_BE + wide + b"PASSWORD=changeme",
            "placeholder-be-odd-offset.bin": b"a" + wide + b"PASSWORD=changeme",
        }
        paths = [str(self.write(name, data)) for name, data in files.items()]
        code, output, _ = run("scan", *paths)
        self.assertEqual((0, []), (code, json.loads(output)["findings"]))
        for name, data in files.items():
            with self.subTest(name):
                self.assertEqual(0, run("scan", "--stdin", stdin=data)[0])

    def test_files_that_mix_ascii_and_utf_16_are_scanned(self):
        paths = {name: str(self.write(name, data)) for name, data in self.mixed_files().items()}
        code, output, _ = run("scan", *paths.values())
        report = json.loads(output)
        self.assertEqual((1, len(paths)), (code, report["scannedSources"]))
        self.assertEqual(set(paths.values()), {finding["path"] for finding in report["findings"]})
        self.assertEqual({"secret-assignment"}, {finding["rule"] for finding in report["findings"]})
        for name, data in self.mixed_files().items():
            with self.subTest(name):
                self.assertEqual(1, run("scan", "--stdin", stdin=data)[0])

    def test_scan_base_reads_files_that_mix_ascii_and_utf_16(self):
        self.init_repository()
        self.write("log.txt", "one\n")
        base = self.commit_all("docs: base")
        for name, data in self.mixed_files().items():
            self.write(name, data)
        code, output, _ = run("scan", "--base", base, "--repository-root", str(self.root))
        self.assertEqual(1, code)
        self.assertEqual(set(self.mixed_files()), {finding["path"] for finding in json.loads(output)["findings"]})
        self.commit_all("docs: add logs")
        code, output, _ = run("scan", "--base", base, "--repository-root", str(self.root))
        self.assertEqual(1, code)
        self.assertEqual(set(self.mixed_files()), {finding["path"] for finding in json.loads(output)["findings"]})

    def test_scan_base_reads_a_nul_in_a_text_diff_that_starts_past_the_binary_check(self):
        self.init_repository()
        padding = b"filler line of plain text\n" * 400
        self.write("wide.log", padding)
        self.write("value.log", padding)
        base = self.commit_all("docs: base")
        assignment = SAMPLES["secret-assignment"]
        self.write("wide.log", padding + assignment.encode("utf-16-le") + b"\n\0")
        self.write("value.log", padding + assignment[:20].encode() + b"\0" + assignment[20:].encode() + b"\n")
        self.assertGreater(len(padding), 8000)
        for head in (None, "HEAD"):
            if head:
                self.commit_all("docs: add values")
            with self.subTest(head=head):
                code, output, _ = run("scan", "--base", base, "--repository-root", str(self.root))
                self.assertEqual(1, code)
                self.assertEqual(
                    [{"path": "value.log", "line": 401, "rule": "secret-assignment"}, {"path": "wide.log", "line": 401, "rule": "secret-assignment"}],
                    json.loads(output)["findings"],
                )

    def test_scan_stdin_reads_every_view_of_the_bytes(self):
        token = SAMPLES["github-token"]
        for name, data in (
            ("utf-16 mark and U+0000", codecs.BOM_UTF16_LE + ("\0" + token + "\n").encode("utf-16-le")),
            ("NUL inside a value", token[:12].encode() + b"\0" + token[12:].encode() + b"\n"),
            ("utf-32 without a mark", (token + "\n").encode("utf-32-le")),
        ):
            with self.subTest(name):
                code, output, _ = run("scan", "--stdin", stdin=data)
                self.assertEqual(1, code)
                self.assertEqual([{"path": "<stdin>", "line": 1, "rule": "github-token"}], json.loads(output)["findings"])

    def test_scan_stdin_reads_wide_text_and_utf8_with_a_stray_nul(self):
        text = "ok\n" + SAMPLES["authorization-header"] + "\n"
        for name, data in (("utf-16", utf16(text)), ("stray NUL", text.replace("ok", "ok\0").encode())):
            with self.subTest(name):
                code, output, _ = run("scan", "--stdin", stdin=data)
                self.assertEqual(1, code)
                self.assertEqual([{"path": "<stdin>", "line": 2, "rule": "authorization-header"}], json.loads(output)["findings"])

    def test_binary_bytes_are_scanned_with_their_nuls_dropped(self):
        sample = SAMPLES["secret-assignment"].encode()
        control = self.write("control.bin", b"\0\x01" + sample)
        image = self.write("image.png", PNG_HEADER + sample)
        clean = self.write("clean.png", PNG_HEADER + bytes(range(1, 64)))
        code, output, _ = run("scan", str(control), str(image), str(clean))
        report = json.loads(output)
        self.assertEqual((1, 3), (code, report["scannedSources"]))
        self.assertEqual([str(control), str(image)], [finding["path"] for finding in report["findings"]])
        self.assertEqual(2, run("redact", str(control))[0])

    def test_wide_text_holding_a_control_character_is_scanned(self):
        sample = SAMPLES["secret-assignment"]
        marks = {"utf-16-le": codecs.BOM_UTF16_LE, "utf-16-be": codecs.BOM_UTF16_BE, "utf-32-le": codecs.BOM_UTF32_LE}
        files = {}
        for control, name in (("\x07", "bel"), ("\x08", "backspace"), ("\0", "u0000"), ("\x1b]0;title\x07", "title")):
            text = "first\n" + control + sample + "\n"
            for encoding, mark in marks.items():
                files[f"{encoding}-{name}-bom.log"] = mark + text.encode(encoding)
            files[f"utf-16-le-{name}.log"] = text.encode("utf-16-le")
            files[f"utf-16-be-{name}.log"] = text.encode("utf-16-be")
        paths = [str(self.write(name, data)) for name, data in files.items()]
        code, output, _ = run("scan", *paths)
        report = json.loads(output)
        self.assertEqual((1, len(paths)), (code, report["scannedSources"]))
        self.assertEqual(
            [{"path": path, "line": 2, "rule": "secret-assignment"} for path in paths],
            sorted(report["findings"], key=lambda finding: paths.index(finding["path"])),
        )

    def test_a_nul_inside_a_value_does_not_split_it(self):
        path = self.write("split.log", f"API_TOKEN={VALUE[:6]}\0{VALUE[6:]}\n")
        code, output, _ = run("scan", str(path))
        self.assertEqual(1, code)
        self.assertEqual([{"path": str(path), "line": 1, "rule": "secret-assignment"}], json.loads(output)["findings"])

    def test_scan_base_reads_wide_text_that_holds_a_control_character(self):
        self.init_repository()
        self.write("log.txt", "one\n")
        base = self.commit_all("docs: base")
        self.write("title.log", codecs.BOM_UTF16_LE + ("one\n\x07" + SAMPLES["secret-assignment"] + "\n").encode("utf-16-le"))
        self.write("stray.bin", b"\0\x07" + SAMPLES["secret-assignment"].encode() + b"\n")
        code, output, _ = run("scan", "--base", base, "--repository-root", str(self.root))
        self.assertEqual(1, code)
        self.assertEqual(
            [{"path": "stray.bin", "line": 1, "rule": "secret-assignment"}, {"path": "title.log", "line": 2, "rule": "secret-assignment"}],
            json.loads(output)["findings"],
        )
        self.commit_all("docs: add logs")
        code, output, _ = run("scan", "--base", base, "--repository-root", str(self.root))
        self.assertEqual(1, code)
        self.assertEqual({"stray.bin", "title.log"}, {finding["path"] for finding in json.loads(output)["findings"]})

    def test_text_holding_a_nul_is_scanned(self):
        token = SAMPLES["github-token"].encode()
        files = {
            "trailing.log": token + b"\0\n",
            "stray.log": b"ok\0\n" + token + b"\n",
            "leading.log": b"\0" + SAMPLES["secret-assignment"].encode() + b"\n",
            "latin1.log": b"caf\xe9\0\n" + token + b"\n",
        }
        paths = [str(self.write(name, data)) for name, data in files.items()]
        code, output, _ = run("scan", *paths)
        report = json.loads(output)
        self.assertEqual((1, 4), (code, report["scannedSources"]))
        self.assertEqual({path: 1 for path in paths}, {path: sum(f["path"] == path for f in report["findings"]) for path in paths})
        self.assertEqual(0, run("redact", paths[1])[0])
        self.assertIn("[REDACTED:github-token]", run("redact", paths[1])[1])
        self.assertNotIn(SAMPLES["github-token"].split()[1], run("redact", paths[1])[1])

    def test_a_utf_16_mark_before_a_nul_is_read_as_utf_16_too(self):
        data = codecs.BOM_UTF16_LE + ("\0" + SAMPLES["github-token"] + "\n").encode("utf-16-le")
        self.assertTrue(data.startswith(codecs.BOM_UTF32_LE))
        path = self.write("nul-after-mark.log", data)
        code, output, _ = run("scan", str(path))
        self.assertEqual(1, code)
        self.assertEqual([{"path": str(path), "line": 1, "rule": "github-token"}], json.loads(output)["findings"])

    def test_unmarked_wide_text_with_a_stray_byte_is_scanned(self):
        odd = self.write("odd.ps1", ("x\n" + SAMPLES["secret-assignment"]).encode("utf-16-le") + b"\n")
        code, output, _ = run("scan", str(odd))
        self.assertEqual(1, code)
        self.assertEqual([{"path": str(odd), "line": 2, "rule": "secret-assignment"}], json.loads(output)["findings"])

    def test_a_byte_order_mark_before_any_line_does_not_hide_an_assignment(self):
        assignment = SAMPLES["secret-assignment"]
        marked = codecs.BOM_UTF8.decode("utf-8")
        path = self.write("marked.env", f"first\n{marked}{assignment}\nlast\n")
        code, output, _ = run("scan", str(path))
        self.assertEqual(1, code)
        self.assertEqual([{"path": str(path), "line": 2, "rule": "secret-assignment"}], json.loads(output)["findings"])
        self.assertEqual(1, run("scan", "--stdin", stdin=f"first\n{marked}{assignment}\n")[0])

    def test_scan_base_reads_text_that_holds_a_nul(self):
        self.init_repository()
        self.write("log.txt", "one\n")
        base = self.commit_all("docs: base")
        self.write("log.txt", b"one\n" + SAMPLES["github-token"].encode() + b"\0\n")
        code, output, _ = run("scan", "--base", base, "--repository-root", str(self.root))
        self.assertEqual(1, code)
        self.assertEqual([{"path": "log.txt", "line": 2, "rule": "github-token"}], json.loads(output)["findings"])
        self.commit_all("docs: add a token")
        self.assertEqual({"log.txt": [(2, SAMPLES["github-token"]), (2, SAMPLES["github-token"] + " ")]}, scanner.added_lines(self.root, base, "HEAD"))

    def init_repository(self) -> None:
        git(self.root, "init", "--quiet")
        for key, value in (("user.name", "WBLD4A"), ("user.email", "test@example.invalid"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
            git(self.root, "config", key, value)

    def commit_all(self, message: str) -> str:
        git(self.root, "add", "--all")
        git(self.root, "commit", "--quiet", "-m", message)
        return git(self.root, "rev-parse", "HEAD")

    def test_redact_and_stdin_use_utf8_whatever_the_console_encoding(self):
        path = self.write("vitest.log", "✓ passes\n" + f"export API_TOKEN={VALUE}\n")
        command = [sys.executable, "-B", str(ROOT / "scripts/scan_sensitive_content.py")]
        environment = {**os.environ, "PYTHONIOENCODING": "ascii"}
        redacted = subprocess.run([*command, "redact", str(path)], capture_output=True, env=environment, check=False)
        expected = "✓ passes\nexport API_TOKEN=[REDACTED:secret-assignment]\n".encode("utf-8")
        self.assertEqual((0, expected), (redacted.returncode, redacted.stdout), redacted.stderr)
        scanned = subprocess.run([*command, "scan", "--stdin"], input=path.read_bytes(), capture_output=True, env=environment, check=False)
        self.assertEqual(1, scanned.returncode, scanned.stderr)
        self.assertEqual([{"path": "<stdin>", "line": 2, "rule": "secret-assignment"}], json.loads(scanned.stdout)["findings"])

    def test_added_lines_split_on_newlines_and_read_git_headers_only(self):
        self.init_repository()
        git(self.root, "config", "diff.noprefix", "true")
        self.write("edited.txt", "one\n")
        base = self.commit_all("docs: base")
        self.write("dir with space/notes.txt", "++ counter\n" + SAMPLES["url-credentials"] + "\r\n")
        self.write("edited.txt", "one\npage\x0c" + SAMPLES["authorization-header"] + "\nprogress\r" + SAMPLES["aws-access-key"] + "\n")
        head = self.commit_all("docs: add notes")
        nested = self.root / "nested"
        nested.mkdir()
        git(nested, "init", "--quiet")
        self.write("nested/inner.txt", SAMPLES["signed-url"] + "\n")
        expected = {
            "dir with space/notes.txt": [(1, "++ counter"), (2, SAMPLES["url-credentials"])],
            "edited.txt": [(2, "page\x0c" + SAMPLES["authorization-header"]), (3, "progress\r" + SAMPLES["aws-access-key"])],
        }
        self.assertEqual(expected, scanner.added_lines(self.root, base, head))
        self.assertEqual(expected, scanner.added_lines(self.root, base))

    def test_commit_added_lines_ignore_the_user_diff_settings(self):
        self.init_repository()
        self.write("docs/notes.txt", "".join(f"line {number}\n" for number in range(10)))
        self.write("scripts/tool.py", "x = 1\n")
        self.write("indent.txt", "1\n2\na\n\nb\n3\n4\n")
        self.write("moved.txt", "a\nb\nc\n")
        self.write("docs/wide.ps1", utf16("first\r\n"))
        self.write("algorithm.c", "".join(f"{line}\n" for line in ALGORITHM_OLD))
        base = self.commit_all("docs: base")
        lines = [f"line {number}\n" for number in range(10)]
        lines[2] = SAMPLES["github-token"] + "\n"
        lines[5] = "changed\n"
        self.write("docs/notes.txt", "".join(lines))
        self.write("indent.txt", "1\n2\na\n\nb\na\n\nb\n3\n4\n")
        self.write("moved.txt", "c\na\nb\n")
        self.write("docs/wide.ps1", utf16("first\r\n" + SAMPLES["secret-assignment"] + "\r\n"))
        self.write("algorithm.c", "".join(f"{line}\n" for line in ALGORITHM_NEW))
        git(self.root, "add", "--all")
        git(self.root, "update-index", "--add", "--cacheinfo", f"160000,{base},vendor")
        git(self.root, "commit", "--quiet", "-m", "docs: change the notes")
        head = git(self.root, "rev-parse", "HEAD")
        expected = scanner.commit_added_lines(self.root, [base], head)
        self.assertEqual(
            {
                "docs/notes.txt": [(3, SAMPLES["github-token"]), (6, "changed")],
                "algorithm.c": [(3, "int fib(int n)"), (5, "    if(n > 2)"), (7, "        return fib(n-1) + fib(n-2);"), (9, "    return 1;"), (12, "// Frobs foo heartily"), (13, "int frobnitz(int foo)"), (15, "    int i;"), (16, "    for(i = 0; i < 10; i++)"), (18, "        printf(\"%d\\n\", foo);"), (24, "    frobnitz(fib(10));")],
                "docs/wide.ps1": [(2, SAMPLES["secret-assignment"])],
                "indent.txt": [(5, "b"), (6, "a"), (7, "")],
                "moved.txt": [(1, "c")],
                "vendor": [(1, f"Subproject commit {base}")],
            },
            expected,
        )
        attributes = self.root / ".git" / "user-attributes"
        attributes.write_text("* -diff\n", encoding="utf-8")
        for key, value in (
            ("core.attributesFile", str(attributes)),
            ("core.bigFileThreshold", "1"),
            ("diff.default.binary", "true"),
        ):
            git(self.root, "config", key, value)
            self.assertEqual(expected, scanner.commit_added_lines(self.root, [base], head), key)
            git(self.root, "config", "--unset", key)
        for key, value in (
            ("diff.relative", "true"),
            ("diff.interHunkContext", "10"),
            ("diff.algorithm", "patience"),
            ("diff.indentHeuristic", "false"),
            ("diff.submodule", "log"),
            ("diff.ignoreSubmodules", "all"),
            ("diff.orderFile", str(self.root / ".git" / "missing")),
        ):
            git(self.root, "config", key, value)
        self.assertEqual(expected, scanner.commit_added_lines(self.root / "scripts", [base], head))
        with mock.patch.dict(os.environ, {"GIT_DIFF_OPTS": "--unified=3"}):
            self.assertEqual(expected, scanner.commit_added_lines(self.root, [base], head))

    def test_commit_added_lines_read_a_bare_repository(self):
        self.init_repository()
        self.write("notes.txt", "one\n")
        base = self.commit_all("docs: base")
        self.write("notes.txt", "one\n" + SAMPLES["github-token"] + "\n")
        head = self.commit_all("docs: add a token")
        bare = self.root / "bare.git"
        git(self.root, "clone", "--quiet", "--bare", str(self.root), str(bare))
        self.assertEqual({"notes.txt": [(2, SAMPLES["github-token"])]}, scanner.commit_added_lines(bare, [base], head))

    def test_working_tree_added_lines_from_a_subdirectory_read_the_top_level(self):
        self.init_repository()
        self.write("sub/wide.ps1", utf16("first\r\n"))
        self.write("notes.txt", "one\n")
        base = self.commit_all("docs: base")
        self.write("sub/wide.ps1", utf16("first\r\n" + SAMPLES["secret-assignment"] + "\r\n"))
        self.write("notes.txt", "one\n" + SAMPLES["github-token"] + "\n")
        self.write("sub/untracked.txt", SAMPLES["signed-url"] + "\n")
        expected = {
            "notes.txt": [(2, SAMPLES["github-token"])],
            "sub/untracked.txt": [(1, SAMPLES["signed-url"])],
            "sub/wide.ps1": [(2, SAMPLES["secret-assignment"])],
        }
        self.assertEqual(expected, scanner.added_lines(self.root, base))
        git(self.root, "config", "diff.relative", "true")
        self.assertEqual(expected, scanner.added_lines(self.root / "sub", base))
        code, output, _ = run("scan", "--base", base, "--repository-root", str(self.root / "sub"))
        self.assertEqual(1, code)
        self.assertEqual({"notes.txt", "sub/untracked.txt", "sub/wide.ps1"}, {finding["path"] for finding in json.loads(output)["findings"]})

    def test_scan_base_reads_every_added_line(self):
        self.init_repository()
        self.write("committed.txt", f"export API_TOKEN={VALUE}\n")
        self.write("edited.txt", "one\n")
        base = self.commit_all("docs: base")
        self.write("edited.txt", "one\n" + SAMPLES["url-credentials"] + "\n")
        self.write("marked.env", codecs.BOM_UTF8 + SAMPLES["secret-assignment"].encode() + b"\n")
        self.commit_all("docs: add a remote")
        self.write("edited.txt", "one\n" + SAMPLES["url-credentials"] + "\n" + SAMPLES["authorization-header"] + "\n")
        self.write("new file.txt", "x\n" + SAMPLES["signed-url"] + "\n")
        code, output, _ = run("scan", "--base", base, "--repository-root", str(self.root))
        self.assertEqual(1, code)
        self.assertEqual(
            [
                {"path": "edited.txt", "line": 2, "rule": "url-credentials"},
                {"path": "edited.txt", "line": 3, "rule": "authorization-header"},
                {"path": "marked.env", "line": 1, "rule": "secret-assignment"},
                {"path": "new file.txt", "line": 2, "rule": "signed-url"},
            ],
            json.loads(output)["findings"],
        )
        committed = {"edited.txt": [(2, SAMPLES["url-credentials"])], "marked.env": [(1, SAMPLES["secret-assignment"])]}
        self.assertEqual(committed, scanner.added_lines(self.root, base, "HEAD"))

    def test_a_dash_prefixed_base_is_a_revision_error_and_writes_nothing(self):
        self.init_repository()
        self.write("a.txt", "one\n")
        self.commit_all("docs: base")
        self.write("a.txt", "one\n" + SAMPLES["url-credentials"] + "\n")
        code, output, error = run("scan", "--base=--output=injected.txt", "--repository-root", str(self.root))
        self.assertEqual((2, ""), (code, output), error)
        self.assertFalse((self.root / "injected.txt").exists())
        with self.assertRaises(scanner.ScanError):
            scanner.added_lines(self.root, "HEAD", "--output=head.txt")
        self.assertFalse((self.root / "head.txt").exists())

    def test_added_lines_compare_the_decoded_versions_of_wide_files(self):
        self.init_repository()
        self.write("edited.ps1", utf16("one\r\ntwo\r\nthree\r\n"))
        self.write("removed.ps1", utf16(SAMPLES["secret-assignment"] + "\r\n"))
        self.write("moved é.ps1", utf16("first\r\nsecond\r\n"))
        base = self.commit_all("docs: base")
        self.write("edited.ps1", utf16("one\r\n" + POWERSHELL[0] + "\r\ntwo\r\n" + SAMPLES["authorization-header"] + "\r\n"))
        self.write("moved é.ps1", utf16("second\r\nfirst\r\nsecond\r\n"))
        added = "x\r\n" + SAMPLES["secret-assignment"] + "\r\n"
        self.write("added.ps1", codecs.BOM_UTF16_BE + added.encode("utf-16-be"))
        self.write("image.png", PNG_HEADER + SAMPLES["secret-assignment"].encode())
        (self.root / "removed.ps1").unlink()
        head = self.commit_all("docs: edit wide files")
        committed = {
            "added.ps1": [(1, "x"), (2, SAMPLES["secret-assignment"])],
            "edited.ps1": [(2, POWERSHELL[0]), (4, SAMPLES["authorization-header"])],
            "image.png": [(1, "�PNG"), (2, "\x1a"), (3, "\rIHDR" + SAMPLES["secret-assignment"])],
            "moved é.ps1": [(3, "second")],
        }
        with mock.patch.object(subprocess, "Popen", wraps=subprocess.Popen) as popen:
            self.assertEqual(committed, scanner.added_lines(self.root, base, head))
        self.assertEqual(1, sum("cat-file" in call.args[0] for call in popen.call_args_list))
        self.write("added.ps1", codecs.BOM_UTF16_BE + (added + SAMPLES["url-credentials"] + "\r\n").encode("utf-16-be"))
        self.write("notes.ps1", ("y\r\n" + SAMPLES["signed-url"] + "\r\n").encode("utf-16-le"))
        working = {
            **committed,
            "added.ps1": [*committed["added.ps1"], (3, SAMPLES["url-credentials"])],
            "notes.ps1": [(1, "y"), (2, SAMPLES["signed-url"])],
        }
        self.assertEqual(working, scanner.added_lines(self.root, base))
        code, output, _ = run("scan", "--base", base, "--repository-root", str(self.root))
        self.assertEqual(1, code)
        self.assertEqual(
            [
                {"path": "added.ps1", "line": 2, "rule": "secret-assignment"},
                {"path": "added.ps1", "line": 3, "rule": "url-credentials"},
                {"path": "edited.ps1", "line": 2, "rule": "secret-assignment"},
                {"path": "edited.ps1", "line": 4, "rule": "authorization-header"},
                {"path": "image.png", "line": 3, "rule": "secret-assignment"},
                {"path": "notes.ps1", "line": 2, "rule": "signed-url"},
            ],
            json.loads(output)["findings"],
        )

    def fake_cat_file(self, script: str):
        popen = subprocess.Popen

        def start(arguments, **options):
            if "cat-file" not in arguments:
                return popen(arguments, **options)
            return popen([sys.executable, "-c", script], **options)

        return mock.patch.object(subprocess, "Popen", side_effect=start)

    def test_a_git_cat_file_that_stops_or_answers_short_fails_the_scan(self):
        self.init_repository()
        self.write("edited.ps1", utf16("one\r\n"))
        base = self.commit_all("docs: base")
        self.write("edited.ps1", utf16("one\r\ntwo\r\n"))
        head = self.commit_all("docs: edit a wide file")
        missing = "import sys\nfor line in sys.stdin.buffer:\n    sys.stdout.buffer.write(line.split()[0] + b' missing\\n')\n    sys.stdout.buffer.flush()\n"
        stopped = "import sys\nsys.stdin.buffer.readline()\n"
        short = stopped + "sys.stdout.buffer.write(b'x blob 9\\nshort')\n"
        cases = {
            "exited": ("", head, "^git cat-file --batch stopped$"),
            "missing": (missing, head, f"^cannot read edited\\.ps1 at {head}$"),
            "stopped at the head": (stopped, head, "^git cat-file --batch stopped$"),
            "short at the head": (short, head, "^git cat-file --batch stopped$"),
            "stopped in the working tree": (stopped, None, "^git cat-file --batch stopped$"),
            "short in the working tree": (short, None, "^git cat-file --batch stopped$"),
        }
        for name, (script, revision, message) in cases.items():
            with self.subTest(name), self.fake_cat_file(script):
                with self.assertRaises(scanner.ScanError) as raised:
                    scanner.added_lines(self.root, base, revision)
                self.assertRegex(str(raised.exception), message)
        with self.fake_cat_file(""):
            code, output, error = run("scan", "--base", base, "--repository-root", str(self.root))
        self.assertEqual((2, ""), (code, output))
        self.assertRegex(error, "^git cat-file --batch stopped")

    def test_binary_batch_timeout_fails_scan_without_partial_findings(self):
        self.init_repository()
        self.write("edited.ps1", utf16("one\r\n"))
        base = self.commit_all("docs: base")
        self.write("edited.ps1", utf16("one\r\ntwo\r\n"))
        original = scanner.run_bounded

        def stalled(command, **options):
            if "cat-file" in command:
                self.assertIsNotNone(options["stdout_file"])
                raise subprocess.TimeoutExpired(command, 120)
            return original(command, **options)

        with mock.patch.object(scanner, "run_bounded", side_effect=stalled):
            code, output, error = run("scan", "--base", base, "--repository-root", str(self.root))
        self.assertEqual((2, ""), (code, output))
        self.assertIn("git cat-file --batch unavailable: TimeoutExpired", error)

    def test_invalid_input_exits_2(self):
        self.assertEqual(2, run("scan", str(self.root / "missing.txt"))[0])
        self.assertEqual(2, run("scan", "--base", "HEAD", "--repository-root", str(self.root))[0])
        self.assertEqual(2, run("redact", str(self.write("image.bin", b"\x01\x02\0\x03\x04")))[0])
        self.assertEqual(2, run("scan")[0])


if __name__ == "__main__":
    unittest.main()
