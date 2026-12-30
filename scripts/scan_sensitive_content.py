#!/usr/bin/env python3
"""Find or redact credentials and secret values in text.

The privacy rules forbid storing credentials, tokens, private keys,
authorization headers, signed URLs, and secret values in Agent Context, and
forbid quoting them from logs. This script applies one high-precision rule set:

- `private-key`: a PEM private-key block;
- provider token shapes, recognized by their prefix: `github-token`,
  `aws-access-key` (also `ABIA`, `ACCA`, and Bedrock `ABSK`), `slack-token`
  (also `xoxc-` and `xapp-`), `provider-api-key` (`sk-`, `gsk_`, `xai-`,
  `pplx-`, `r8_`, `hf_`, `api_org_`), `atlassian-token` (also `ATCTT` and
  `ATBB`), `google-api-key`, `jwt`, `gitlab-token`, `npm-token`, `pypi-token`,
  `docker-token`, `google-oauth-token`, `azure-client-secret` (Microsoft Entra
  ID), `stripe-key`, `sendgrid-key`, `hashicorp-token` (Vault and Terraform),
  `onepassword-token`, and `age-secret-key`;
- `webhook-url`: a Slack, Microsoft Teams, or Discord incoming webhook;
- `authorization-header`: a Bearer, Basic, or token credential;
- `url-credentials`: a password in a URL's user information;
- `connection-string-password`: `Password=...;` or `Pwd=...;`;
- `signed-url`: a signature query parameter;
- `cli-credential`: a literal given to a long option that ends in password,
  passwd, pass, token, secret, or api-key (`--password=...`, `--db-token ...`),
  the password of `curl -u user:...`, or the password of `sshpass -p ...`;
- `secret-assignment`: an upper-case environment name containing SECRET,
  TOKEN, PASSWORD, PASSWD, API_KEY, ACCESS_KEY, or PRIVATE_KEY assigned, at
  the start of a line or after other text, a literal of at least 8 characters
  that contains a digit and a letter and is not a call or subscript; also a
  key of any case that ends in secret, password, passwd, api key, access key,
  private key, account key, or an access, refresh, auth, id, or bearer token,
  such as `"password": "..."`, `client_secret = ...`, `x-api-key: ...`,
  `"access_token": "..."`, or `AccountKey=...`, followed by a colon or `=`,
  including the `.npmrc` keys `_authToken`, `_auth`, and `_password`; also such a name, in any case,
  given such a literal by PowerShell `$env:NAME = ...` or `${env:NAME} = ...`,
  by `setx NAME ...`, or by `SetEnvironmentVariable('NAME', ...)`.

Values that are placeholders (`<password>`, `${TOKEN}`, `%TOKEN%`, `****`,
`changeme`, and similar) are not findings. Findings name the path, line, and
rule, never the value; a value that several rules find is reported once, under
the rule the script checks first. Lines are split on `\\n` only.

Text is UTF-8, or UTF-16 or UTF-32 after a byte-order mark. Bytes holding a
NUL read as UTF-16 without a byte-order mark, as some Windows tools write text,
when NULs fill at least half of the even or of the odd offsets and none of the
others; otherwise they are UTF-8 text whose NULs read as spaces. Every `scan`
source, standard input included, also reads bytes with a NUL with their NULs
dropped, and bytes after a UTF-16 or UTF-32 mark as UTF-8 too, so that a NUL
inside a value, ASCII text mixed with UTF-16 in one file, or a control
character in wide text, such as a terminal title or a backspace, hides no ASCII
value, and it skips no file as binary. A NUL that Git's text diff holds in an
added line gives that line a second reading without its NULs. A byte-order mark
that starts a line hides no assignment.

Usage:
  python scripts/scan_sensitive_content.py scan <path>...
  python scripts/scan_sensitive_content.py scan --base origin/main
  python scripts/scan_sensitive_content.py scan --stdin < output.log
  python scripts/scan_sensitive_content.py redact [<path>] > redacted.log

`scan --base <rev>` reads only the lines added since `<rev>`: committed,
staged, unstaged, and untracked changes. For a file that Git diffs as binary
but that is text, a line is added when the new version holds it more often than
the base version. `redact` writes the text, as UTF-8, with each value replaced
by `[REDACTED:<rule>]` and reports the counts on stderr.

Exit status: `scan` returns 0 without findings and 1 with findings; `redact`
returns 0. Both return 2 on invalid arguments, an unreadable file, or a Git
failure.
"""

from __future__ import annotations

import argparse
import codecs
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import BinaryIO

from script_helpers import run_bounded

# Git's empty tree, the parent side of a root commit.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
PLACEHOLDERS = {
    "changeme", "example", "pass", "passwd", "password", "placeholder", "redacted", "secret", "token",
    "user", "username", "value", "your-password", "your-token",
}
# Template shapes that stand for the secret only as the whole value: `<name>`,
# `${name}`, `$(name)`, `{name}`, and `{{ name }}`. A `<` or `{` group inside a
# longer value is an ordinary password character.
PLACEHOLDER_SHAPE = re.compile(r"<[^<>]+>|\$\([^()]+\)|\$?\{\{?[^{}]*\}\}?")
# A run of masking asterisks marks a masked value wherever it sits, as in `ab****`.
MASK_RUN = re.compile(r"\*{3,}")
# Shapes that stand for the secret only as the whole value: `%NAME%`, a shell
# or PowerShell variable such as `$1`, `$TOKEN`, or `$env:TOKEN`, and `[name]`.
PLACEHOLDER_VALUE = re.compile(r"%[A-Za-z_][A-Za-z0-9_]*%|\$[A-Za-z0-9_][A-Za-z0-9_:.]*|\[[^\[\]]+\]")
PRIVATE_KEY_BLOCK = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.S,
)
SECRET_KEYWORDS = r"(?:SECRET|TOKEN|PASSWORD|PASSWD|API_KEY|ACCESS_KEY|PRIVATE_KEY)"
# Bounded segments keep a long run of keywords linear.
SECRET_NAME = r"[A-Z0-9_]{0,64}" + SECRET_KEYWORDS + r"[A-Z0-9_]{0,64}"
# Windows environment names ignore case, so the PowerShell and setx forms match
# the name in any case.
WINDOWS_SECRET_NAME = r"(?i:[A-Z0-9_]{0,64}" + SECRET_KEYWORDS + r"[A-Z0-9_]{0,64})"
# A key of any case that ends in a secret word; unlike `SECRET_NAME`, `secret_name` or `password_hash` is no key.
SECRET_KEY_NAME = r"[A-Za-z0-9_.-]{0,64}(?i:secret|password|passwd|(?:api|access|private|account)[_-]?key)"
# A token key word starts the key, follows `_`, `.` or `-`, or starts a camelCase word, so that
# `oauthAccessToken` and `id_token` are keys but `valid_token` and a bare `token` are not.
TOKEN_KEY_NAME = r"(?:[A-Za-z0-9_.-]{0,63}[_.-]|[A-Za-z0-9_.-]{0,63}[a-z0-9](?=[A-Z]))?(?i:(?:access|refresh|auth|id|bearer)[_-]?token)"
# A long option that ends in a secret word, such as `--password` or `--db-token`.
CLI_SECRET_OPTION = r"--(?:[A-Za-z0-9]+-){0,4}(?:password|passwd|pass|token|secret|api-key)"
# The lookaheads and the possessive value stop at 256 characters, so that a long run of
# assignments that no digit or letter ends does not cost a rescan of the run per start;
# a longer value is reported by its first 256 characters.
# A value holds word characters, Unicode letters included, and the symbols of a typical password; it
# stops at whitespace, quotes, brackets, `$`, `;`, `,`, `:` and `\`, which end or quote a literal, and
# never starts with `*` or `&`, a YAML alias or anchor.
SECRET_VALUE = r"((?![*&])(?=[\w./+=@!#%^&*~?|-]{0,256}\d)(?=[\d_./+=@!#%^&*~?|-]{0,256}[^\W\d_])[\w./+=@!#%^&*~?|-]{8,256}+[\w./+=@!#%^&*~?|-]*+)(?![(\[])"


def random_token(separators: str) -> str:
    """Return the lookaheads that a generated token passes and a placeholder fails.

    A generated token holds a digit, or an upper-case and a lower-case letter,
    among its first 33 characters, unlike a placeholder made of lower-case
    words, such as `glpat-your-personal-access-token`, or of capitals, such as
    `glpat-YOUR_PERSONAL_ACCESS_TOKEN`. `separators` are the token characters
    other than letters and digits that the lookaheads cross, `-` last. The
    lookaheads cross only token characters, at most 32, so they never read past
    the token or rescan a long run.
    """
    return f"(?=[a-z{separators}]{{0,32}}[0-9A-Z])(?=[A-Z{separators}]{{0,32}}[0-9a-z])"


# Several entries can share a rule name. An entry with group 0 reports its
# whole match; for the others the group is the value alone, for a token the
# part after its prefix, so that `is_placeholder` filters
# `glpat-xxxxxxxxxxxxxxxxxxxx` and `redact` keeps the prefix readable.
# A quote around a name or a value may be escaped, once or more, as in JSON kept inside a JSON or shell string:
# each quote takes up to 16 backslashes before it, a bound that keeps a long run of them linear.
RULES = (
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"), 0),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})"), 0),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), 0),
    ("aws-access-key", re.compile(r"\b(?:ABIA|ACCA)([0-9A-Z]{16})\b"), 1),
    ("aws-access-key", re.compile(r"\bABSK([A-Za-z0-9+/]{60,}={0,2})"), 1),
    ("slack-token", re.compile(r"\bxox[abeprs]-[A-Za-z0-9-]{10,}"), 0),
    ("slack-token", re.compile(r"\b(?:xoxc-|xapp-\d+-)(" + random_token("-") + r"[A-Za-z0-9-]{10,})"), 1),
    ("provider-api-key", re.compile(r"\bsk-[A-Za-z0-9_-]{32,}"), 0),
    ("provider-api-key", re.compile(r"\b(?:gsk_|xai-|pplx-|r8_|hf_|api_org_)([A-Za-z0-9]{30,})"), 1),
    ("atlassian-token", re.compile(r"\bATATT[A-Za-z0-9_=-]{32,}"), 0),
    ("atlassian-token", re.compile(r"\b(?:ATCTT|ATBB)(" + random_token("_=-") + r"[A-Za-z0-9_=-]{32,})"), 1),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}"), 0),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), 0),
    ("gitlab-token", re.compile(r"\b(?:gl(?:pat|dt|rt|ptt|cbt|ft|imt|soat|ffct|oas|agent)-|GR1348941)(" + random_token("_-") + r"[0-9A-Za-z_-]{20,})"), 1),
    ("npm-token", re.compile(r"\bnpm_([A-Za-z0-9]{36})(?![A-Za-z0-9])"), 1),
    # A PyPI token is a macaroon whose encoded location is pypi.org or test.pypi.org.
    ("pypi-token", re.compile(r"\bpypi-(?:AgEIcHlwaS5vcmc|AgENdGVzdC5weXBpLm9yZw)([A-Za-z0-9_-]{50,})"), 1),
    ("docker-token", re.compile(r"\bdckr_(?:pat|oat)_(" + random_token("_-") + r"[A-Za-z0-9_-]{20,})"), 1),
    ("google-oauth-token", re.compile(r"\b(?:GOCSPX-|ya29\.)(" + random_token("_-") + r"[A-Za-z0-9_-]{20,})"), 1),
    # A Microsoft Entra ID client secret: three characters, a digit, `Q~`, then
    # 31 to 34 characters; a `.` that no secret character follows ends a sentence.
    (
        "azure-client-secret",
        re.compile(r"(?<![A-Za-z0-9_~.-])([A-Za-z0-9_~.]{3}\dQ~[A-Za-z0-9_~.-]{31,34})(?![A-Za-z0-9_~-]|\.[A-Za-z0-9_~.-])"),
        1,
    ),
    ("stripe-key", re.compile(r"\b(?:(?:sk|rk)_(?:live|test|prod)|whsec)_([A-Za-z0-9]{20,})"), 1),
    ("sendgrid-key", re.compile(r"\bSG\.[A-Za-z0-9_-]{22}\.([A-Za-z0-9_-]{43})(?![A-Za-z0-9_-])"), 1),
    ("hashicorp-token", re.compile(r"\b(?:hv[sbr]\.|[A-Za-z0-9]{14}\.atlasv1\.)(" + random_token("_=-") + r"[A-Za-z0-9_=-]{24,})"), 1),
    ("onepassword-token", re.compile(r"\bops_eyJ([A-Za-z0-9+/=_-]{100,})"), 1),
    # A 1Password secret key; requiring a digit leaves out the documented `A3-XXXXXX-...` placeholder.
    (
        "onepassword-token",
        re.compile(r"\bA3-((?=[A-Z-]*\d)[A-Z0-9]{6}-(?:[A-Z0-9]{11}|[A-Z0-9]{6}-[A-Z0-9]{5})-[A-Z0-9]{5}-[A-Z0-9]{5}-[A-Z0-9]{5})\b"),
        1,
    ),
    # The 58 characters of a Bech32 key exclude 1, B, I, and O.
    ("age-secret-key", re.compile(r"\bAGE-SECRET-KEY-1([02-9AC-HJ-NP-Z]{58})\b"), 1),
    # The secret is the last path segment of a Slack webhook, and the whole path of a Teams or Discord one.
    # Only the first segment of a Teams path tells a token from a placeholder: its fixed `IncomingWebhook` segment holds both cases.
    ("webhook-url", re.compile(r"\bhooks\.slack\.com/(?:services|workflows|triggers)/(?:[A-Za-z0-9_-]+/)+([A-Za-z0-9]{20,})"), 1),
    ("webhook-url", re.compile(r"\.webhook\.office\.com/webhookb2/(" + random_token("_-") + r"[A-Za-z0-9@/_-]{20,})"), 1),
    ("webhook-url", re.compile(r"\b(?:discord|discordapp)\.com/api/webhooks/\d+/(" + random_token("_-") + r"[A-Za-z0-9_-]{20,})"), 1),
    ("authorization-header", re.compile(r"(?i)\bauthorization(?:\\{0,16}[\"'])?\s*[:=]\s*(?:\\{0,16}[\"'])?(?:bearer|basic|token)\s+([A-Za-z0-9._~+/=-]{16,})"), 1),
    # A bounded scheme keeps a long run of scheme characters without `://` linear.
    # A `?` or `#` ends the authority, so an `@` after one is not user information.
    ("url-credentials", re.compile(r"\b[a-z][a-z0-9+.-]{0,31}://[^\s/:@?#]+:([^\s/@?#]{3,})@"), 1),
    ("connection-string-password", re.compile(r"(?i)(?:^|[;\s\"'])(?:password|pwd)\s*=\s*((?![/~])[^;\"'\s]{4,})\s*;"), 1),
    ("signed-url", re.compile(r"(?i)[?&](?:x-amz-signature|x-goog-signature|sig|signature)=([A-Za-z0-9%/+=_-]{16,})"), 1),
    ("cli-credential", re.compile(r"(?<![\w-])" + CLI_SECRET_OPTION + r"(?:=|\s+)(?:\\{0,16}[\"'])?" + SECRET_VALUE), 1),
    # The password of `curl -u user:password` or `--user=user:password`, within the same command.
    (
        "cli-credential",
        re.compile(r"(?<![\w.-])curl(?:\.exe)?\s(?:[^|;&\n]{0,512}?\s)?(?:-u|--user)(?:=|\s*)(?:\\{0,16}[\"'])?[^\s:\"']*:" + SECRET_VALUE),
        1,
    ),
    ("cli-credential", re.compile(r"(?<![\w.-])sshpass(?:\s+(?!-p)\S+){0,6}?\s+-p\s*(?:\\{0,16}[\"'])?" + SECRET_VALUE), 1),
    ("secret-assignment", re.compile(r"(?<![A-Za-z0-9_])" + SECRET_NAME + r"(?:\\{0,16}[\"'])?\s*[=:]\s*(?:\\{0,16}[\"'])?" + SECRET_VALUE), 1),
    # A JSON, YAML, ini, TOML or dotenv member, or an HTTP header, whose key ends in a secret or token word
    # in any case, such as `"password": "..."`, `client_secret = ...`, `x-api-key: ...`, or
    # `"access_token": "..."`; `--password=...` is the same value as its `cli-credential`, so `matches` reports it once.
    (
        "secret-assignment",
        re.compile(r"(?<![A-Za-z0-9_.-])(?:" + SECRET_KEY_NAME + "|" + TOKEN_KEY_NAME + r")(?:\\{0,16}[\"'])?\s*[:=]\s*(?:\\{0,16}[\"'])?" + SECRET_VALUE),
        1,
    ),
    # The `.npmrc` `_auth` key; `_authToken` and `_password` are keys of the entry above.
    ("secret-assignment", re.compile(r"(?<![A-Za-z0-9_.-])_auth\s*=\s*(?:\\{0,16}[\"'])?" + SECRET_VALUE), 1),
    (
        "secret-assignment",
        re.compile(r"\$(?:\{(?i:env):" + WINDOWS_SECRET_NAME + r"\}|(?i:env):" + WINDOWS_SECRET_NAME + r")\s*=\s*(?:\\{0,16}[\"'])?" + SECRET_VALUE),
        1,
    ),
    (
        "secret-assignment",
        re.compile(r"(?<![\w.-])(?i:setx(?:\.exe)?)(?:\s+/[Mm])?\s+(?:\\{0,16}[\"'])?" + WINDOWS_SECRET_NAME + r"(?:\\{0,16}[\"'])?\s+(?:\\{0,16}[\"'])?" + SECRET_VALUE),
        1,
    ),
    (
        "secret-assignment",
        re.compile(
            r"(?i:(?:\[(?:System\.)?Environment\]::|\b(?:System\.)?Environment\.)SetEnvironmentVariable)\(\s*\\{0,16}[\"']"
            + WINDOWS_SECRET_NAME
            + r"\\{0,16}[\"']\s*,\s*\\{0,16}[\"']"
            + SECRET_VALUE
        ),
        1,
    ),
)
# The letter escapes of a C-quoted Git path; `\\` and `\"` stand for themselves.
C_ESCAPES = {b"a": b"\a", b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v"}
# UTF-32 comes first: its little-endian mark starts with the UTF-16 one.
BYTE_ORDER_MARKS = (
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)
# Control characters that mark UTF-8 bytes holding a NUL as binary: every C0
# control but NUL, tab, line feed, vertical tab, form feed, carriage return,
# and ESC, then DEL and C1.
BINARY_CONTROLS = re.compile(r"[\x01-\x08\x0e-\x1a\x1c-\x1f\x7f-\x9f]")
# A NUL-led character of big-endian wide text that a byte other than NUL
# follows: the last wide character before ASCII text, which it would glue to.
BIG_ENDIAN_GLUE = re.compile(rb"\0([^\0\r\n])(?=[^\0])")


class ScanError(RuntimeError):
    """A scan that cannot run."""


def is_placeholder(value: str) -> bool:
    """Return whether `value` stands for a secret instead of holding one.

    A placeholder is a known word (`changeme`, `password`, ...), a value that
    is a whole template shape (`<...>`, `${...}`, `{...}`) or holds a masking run
    (`****`), a whole `%NAME%`, `$NAME`, or `[...]` value, or one repeated character. A
    `%`, `$`, `*`, or bracket elsewhere is an ordinary character, which real
    signatures and passwords carry.
    """
    bare = value.strip("\"'")
    lowered = bare.lower()
    return (
        lowered in PLACEHOLDERS
        or bool(PLACEHOLDER_SHAPE.fullmatch(bare))
        or bool(MASK_RUN.search(bare))
        or bool(PLACEHOLDER_VALUE.fullmatch(bare))
        or len(set(lowered)) == 1
    )


def matches(line: str) -> list[tuple[str, int, int]]:
    """Return (rule, start, end) for each value on `line`, the span covering only the value.

    A span that several rules find, such as the value of `Password=...;`, is reported once,
    under the rule that `RULES` lists first.
    """
    found = []
    spans = set()
    for rule, pattern, group in RULES:
        for match in pattern.finditer(line):
            if group and is_placeholder(match.group(group)):
                continue
            span = match.span(group)
            if span not in spans:
                spans.add(span)
                found.append((rule, *span))
    return found


def scan_lines(path: str, lines: list[tuple[int, str]]) -> list[dict[str, object]]:
    found = {(number, rule) for number, text in lines for rule, _, _ in matches(text)}
    return [{"path": path, "line": number, "rule": rule} for number, rule in sorted(found)]


def redact(text: str) -> tuple[str, Counter]:
    """Return `text` with each value replaced by `[REDACTED:<rule>]`, and the count per rule.

    A private key is replaced from its BEGIN line through its END line, or
    through the end of the text when the END line is missing.
    """
    counts: Counter = Counter()
    text, blocks = PRIVATE_KEY_BLOCK.subn("[REDACTED:private-key]", text)
    if blocks:
        counts["private-key"] = blocks
    output = []
    for line in text.split("\n"):
        spans = []
        for rule, start, end in sorted(matches(line), key=lambda item: (item[1], -item[2])):
            if spans and start < spans[-1][2]:
                continue
            spans.append((rule, start, end))
        for rule, start, end in reversed(spans):
            line = f"{line[:start]}[REDACTED:{rule}]{line[end:]}"
            counts[rule] += 1
        output.append(line)
    return "\n".join(output), counts


def numbered_lines(text: str) -> list[tuple[int, str]]:
    """Return the `\\n`-separated lines of `text` with their numbers, without a carriage return."""
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return [(number, line.removesuffix("\r")) for number, line in enumerate(lines, start=1)]


def decode_wide(data: bytes) -> str | None:
    """Return `data` as wide text when a byte-order mark or the layout says UTF-16 or UTF-32, else None."""
    for mark, encoding in BYTE_ORDER_MARKS:
        if data.startswith(mark):
            return data[len(mark):].decode(encoding, errors="replace")
    if b"\0" in data:
        for parity, encoding in ((0, "utf-16-be"), (1, "utf-16-le")):
            high = data[parity::2]
            if b"\0" not in data[1 - parity::2] and high.count(0) * 2 >= len(high):
                return data.decode(encoding, errors="replace")
    return None


def decode_text(data: bytes) -> str | None:
    """Return `data` as text, or None when it is binary.

    A UTF-16 or UTF-32 byte-order mark selects that encoding. Bytes without a
    NUL are UTF-8, without their UTF-8 byte-order mark. Bytes holding a NUL
    are UTF-16 only when they look like mostly ASCII text: NULs fill at least
    half of the high bytes, at even offsets in big endian and at odd ones in
    little endian, and no low byte, so that a stray NUL does not turn UTF-8
    text into wide text that hides its values. A byte-order mark or that
    layout is strong evidence of text, so wide text decodes leniently and is
    kept whatever control characters it holds, which a terminal title or a
    progress bar writes. Any other bytes with a NUL are UTF-8 text whose NULs
    read as spaces, unless they hold a control character other than
    whitespace and ESC: that is binary, which `decode_views` still reads.
    """
    if (wide := decode_wide(data)) is not None:
        return wide
    text = data.decode("utf-8-sig", errors="replace")
    if b"\0" not in data:
        return text
    return None if BINARY_CONTROLS.search(text) else text.replace("\0", " ")


def decode_views(data: bytes) -> list[str]:
    """Return every reading of `data` that a scan must cover, never an empty list.

    The decoded text comes first. Bytes holding a NUL add their NUL-stripped
    UTF-8 reading, wide text included, which keeps ASCII values readable
    whatever hides them: a NUL inside a value, ASCII text mixed with UTF-16 in
    one file, or binary data that `decode_text` returns None for. Bytes that
    start with a UTF-16 or UTF-32 mark add that reading too, without the mark,
    for ASCII text after the wide part. Wide text that holds a non-ASCII
    character, as the wide reading of mixed text does, adds a reading whose NULs
    are spaces, so that ASCII text glued to the wide part by a word character
    still starts a word. In big endian the NUL comes before each character, so
    that reading leaves the last wide character glued to ASCII text after it:
    bytes that hold a NUL and are not pure ASCII wide text, and where a byte
    other than NUL follows a NUL-led character, also add a reading whose NULs
    are spaces and that puts a space after each such character, wherever the
    big-endian text starts. A UTF-16 little-endian mark followed by a U+0000
    is also a UTF-32 mark, so the UTF-16 reading is added as well. A file is
    never skipped as binary.
    """
    views = []
    if (text := decode_text(data)) is not None:
        views.append(text)
    if data.startswith(codecs.BOM_UTF32_LE):
        views.append(data[len(codecs.BOM_UTF16_LE):].decode("utf-16-le", errors="replace"))
    body = next((data[len(mark):] for mark, _ in BYTE_ORDER_MARKS if data.startswith(mark)), data)
    if body is not data or b"\0" in data:
        views.append(body.replace(b"\0", b"").decode("utf-8-sig", errors="replace"))
    wide = decode_wide(data)
    if wide is not None and not wide.isascii():
        views.append(body.decode("utf-8", errors="replace").replace("\0", " "))
    if b"\0" in body and (wide is None or not wide.isascii()):
        spaced, glued = BIG_ENDIAN_GLUE.subn(rb"\0\1 ", body)
        if glued:
            views.append(spaced.decode("utf-8", errors="replace").replace("\0", " "))
    return views


def view_lines(views: list[str]) -> list[tuple[int, str]]:
    """Return the numbered lines of every view, each (number, line) pair once and in order."""
    return sorted({pair for view in views for pair in numbered_lines(view)})


def read_views(path: Path) -> list[str]:
    """Return the readings of `path` that `decode_views` gives."""
    try:
        data = path.read_bytes()
    except OSError as error:
        raise ScanError(f"cannot read {path}: {error}") from error
    return decode_views(data)


def read_text(path: Path) -> str | None:
    """Return the text of `path`, or None for a binary file."""
    try:
        data = path.read_bytes()
    except OSError as error:
        raise ScanError(f"cannot read {path}: {error}") from error
    return decode_text(data)


# The user's own attributes file, big-file threshold or default diff driver (of a path without a `diff` attribute)
# would mark text files binary, or binary files text, and change which lines count as added. A working-tree scan
# also loses the user's `text`, `eol` and `filter` attributes, so a CRLF file under a global `* text=auto` can show
# every line as added; that only adds findings, while keeping them would let a user filter or diff attribute hide
# added content. `review_approval.py` holds an equal copy, which a test keeps equal.
DIFF_CONFIG = ("-c", "core.attributesFile=", "-c", "core.bigFileThreshold=512m", "-c", "diff.default.binary=auto")


def _git_bytes(root: Path, *arguments: str) -> bytes:
    try:
        completed = run_bounded(
            ["git", "-C", str(root), "-c", "core.quotePath=false", *DIFF_CONFIG, *arguments], binary=True,
            env={name: value for name, value in os.environ.items() if name != "GIT_DIFF_OPTS"},
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ScanError(f"git {' '.join(arguments[:2])} unavailable: {error}") from error
    if completed.returncode != 0:
        raise ScanError(f"git {' '.join(arguments)} failed: {completed.stderr.decode('utf-8', 'replace').strip()}")
    return completed.stdout


def _git(root: Path, *arguments: str) -> str:
    """Return Git's output decoded from bytes, so a lone carriage return stays inside its line."""
    return _git_bytes(root, *arguments).decode("utf-8", "replace")


def repository_top(root: Path) -> Path:
    """The top level of the working tree that holds `root`."""
    return Path(_git(root, "rev-parse", "--show-toplevel").strip())


def _diff_path(header: str) -> str | None:
    """Return the path of a `+++ b/<path>` header, or None for `/dev/null`.

    Git appends a tab to a name that contains a space, and writes a name with
    a control or non-ASCII character as a C-quoted string whose octal escapes
    are UTF-8 bytes.
    """
    path = header[4:].removesuffix("\r").removesuffix("\t")
    if path == "/dev/null":
        return None
    if path.startswith('"'):
        path = _c_unquote(path[1:-1])
    return path[2:]


def _c_unquote(quoted: str) -> str:
    """Return the text of a C-quoted Git path, whose octal escapes are UTF-8 bytes.

    The escapes are decoded on the UTF-8 bytes of the whole name, because with
    `core.quotePath=false` a quoted name keeps its non-ASCII characters raw
    next to the escapes.
    """

    def unescape(match: re.Match[bytes]) -> bytes:
        escape = match.group(1)
        if escape[:1] in b"01234567":
            return bytes([int(escape, 8) & 0xFF])
        return C_ESCAPES.get(escape, escape)

    return re.sub(rb"\\([0-7]{1,3}|.)", unescape, quoted.encode("utf-8", "surrogateescape"), flags=re.S).decode("utf-8", "replace")


def _binary_added_lines(root: Path, base: str, head: str | None) -> dict[str, list[tuple[int, str]]]:
    """Return the added lines of the files that Git diffs as binary but that decode as text.

    Git shows no line of such a file, such as a UTF-16 one. A line of the
    decoded new version counts as added from its first occurrence past the
    number of times the decoded base version holds it, so a moved line is not
    added, and the comparison stays linear. A missing base version counts as
    empty, and every reading of `decode_views` is compared. A new version that cannot be read fails the scan instead
    of being skipped. One `git cat-file --batch` process reads the versions,
    one at a time, since a process per version costs tens of milliseconds on
    Windows.
    """
    revisions = [base, head] if head else [base]
    # The raw entries name the blobs of both versions; the numstat ones mark the binary files.
    fields = iter(
        _git(
            root,
            "diff",
            "--raw",
            "--numstat",
            "-z",
            "--no-abbrev",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            "--no-relative",
            "-O/dev/null",
            "--diff-filter=d",
            "--end-of-options",
            *revisions,
            "--",
        ).split("\0")
    )
    blobs: dict[str, list[str]] = {}
    binary = []
    for field in fields:
        if field.startswith(":"):
            blobs[next(fields, "")] = field.split(" ")[2:4]
        elif field.startswith("-\t-\t"):
            binary.append(field[4:])
    added: dict[str, list[tuple[int, str]]] = {}
    if not binary:
        return added
    # Collect the same ordered requests, but use file-backed input and output.
    # No pipe read or flush can wait past the subprocess deadline; the completed
    # response is parsed one blob at a time, without holding the batch in memory.
    selected = [
        path for path in binary
        if head or (not (root / path).is_symlink() and (root / path).is_file())
    ]
    names = [
        name for path in selected
        for name in (reversed(blobs[path]) if head else blobs[path][:1])
        if name.strip("0")
    ]
    try:
        with tempfile.TemporaryFile() as batch:
            completed = run_bounded(
                ["git", "-C", str(root), "cat-file", "--batch"],
                input_data="".join(f"{name}\n" for name in names),
                binary=True, stdout_file=batch,
            )
            if completed.returncode:
                raise ScanError(f"git cat-file --batch failed (exit {completed.returncode})")
            batch.seek(0)
            for path in selected:
                old_blob, new_blob = blobs[path]
                if head:
                    data = _read_blob(batch, new_blob)
                    if data is None:
                        raise ScanError(f"cannot read {path} at {head}")
                    new_views = decode_views(data)
                old_data = _read_blob(batch, old_blob) or b""
                if not head:
                    candidate = root / path
                    if candidate.is_symlink() or not candidate.is_file():
                        continue
                    new_views = read_views(candidate)
                base_counts: Counter = Counter()
                for view in decode_views(old_data):
                    base_counts |= Counter(line for _, line in numbered_lines(view))
                lines = set()
                for view in new_views:
                    remaining = Counter(base_counts)
                    for number, line in numbered_lines(view):
                        if remaining[line]:
                            remaining[line] -= 1
                        else:
                            lines.add((number, line))
                if lines:
                    added[path] = sorted(lines)
            if batch.read(1):
                raise ScanError("git cat-file --batch returned unexpected trailing data")
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ScanError(f"git cat-file --batch unavailable: {type(error).__name__}") from error
    return added


def _read_blob(batch: BinaryIO, name: str) -> bytes | None:
    """Read the next response for a non-null object name from a completed batch."""
    if not name.strip("0"):
        return None
    header = batch.readline().split()
    if header == [name.encode(), b"missing"]:
        return None
    if len(header) != 3 or header[0] != name.encode() or not header[2].isdigit():
        raise ScanError("git cat-file --batch stopped")
    size = int(header[2])
    data = batch.read(size + 1)
    if len(data) != size + 1 or data[-1:] != b"\n":
        raise ScanError("git cat-file --batch stopped")
    return data[:size] if header[1] == b"blob" else None


def added_lines(root: Path, base: str, head: str | None = None) -> dict[str, list[tuple[int, str]]]:
    """Return the lines added from `base` to `head`, or to the working tree and untracked files.

    A file that Git diffs as binary but that decodes as text, such as a UTF-16
    one, gets the lines its decoded versions add. Untracked entries that are
    not regular files, such as a nested repository or a symbolic link, are
    skipped. Paths are relative to the repository top level, from which the
    working tree is read, even when `root` is a subdirectory.
    """
    if head is None:
        root = repository_top(root)
    revisions = [base, head] if head else [base]
    # Explicit prefixes keep the `+++ b/<path>` header under `diff.noprefix` or `diff.mnemonicPrefix`;
    # `--no-relative` keeps the paths outside a subdirectory `root` under `diff.relative`; an empty order file keeps a
    # `diff.orderFile` that names a missing file from failing the scan; the hunk context, algorithm and heuristic keep
    # the added lines and their numbers whatever `diff.interHunkContext`, `diff.algorithm` and `diff.indentHeuristic`
    # say; `--submodule=short` keeps `diff.submodule=diff` from adding a submodule's own file diffs, and
    # `--ignore-submodules=none` keeps `diff.ignoreSubmodules` from dropping a gitlink change.
    diff = _git(
        root,
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--no-relative",
        "--ignore-submodules=none",
        "-O/dev/null",
        "--inter-hunk-context=0",
        "--diff-algorithm=myers",
        "--indent-heuristic",
        "--submodule=short",
        "--unified=0",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        "--end-of-options",
        *revisions,
        "--",
    )
    added: dict[str, list[tuple[int, str]]] = {}
    path, number, in_header = None, 0, False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            path, in_header = None, True
        elif in_header and line.startswith("+++ "):
            path = _diff_path(line)
        elif line.startswith("@@ "):
            number, in_header = int(re.match(r"@@ -\S+ \+(\d+)", line).group(1)), False
        elif not in_header and line.startswith("+") and path is not None:
            text = line[1:].removesuffix("\r")
            # Like `decode_text`, drop the UTF-8 byte-order mark that hides a value on line 1.
            entries = added.setdefault(path, [])
            entries.append((number, text.removeprefix("\ufeff") if number == 1 else text))
            if "\0" in text:
                entries.append((number, text.replace("\0", "")))
            number += 1
    added.update(_binary_added_lines(root, base, head))
    if head is None:
        for path in _git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
            candidate = root / path
            if not path or path.endswith("/") or candidate.is_symlink() or not candidate.is_file():
                continue
            added[path] = view_lines(read_views(candidate))
    return added


def commit_added_lines(root: Path, parents: list[str], commit: str) -> dict[str, list[tuple[int, str]]]:
    """Return the lines `commit` adds: to its parent, to the empty tree for a root commit, to every parent for a merge.

    Like Git's combined diff, a merge adds only the lines that none of its
    parents holds at that place, so a merge of `main` into a branch does not
    report the lines it takes from `main`, and a line written while resolving
    it still counts.
    """
    added = added_lines(root, parents[0] if parents else EMPTY_TREE, commit)
    for parent in parents[1:]:
        other = {path: set(lines) for path, lines in added_lines(root, parent, commit).items()}
        added = {path: kept for path, lines in added.items() if (kept := [line for line in lines if line in other.get(path, ())])}
    return added


def scan_paths(paths: list[str]) -> tuple[list[dict[str, object]], int]:
    findings = []
    for path in paths:
        findings += scan_lines(path, view_lines(read_views(Path(path))))
    return findings, len(paths)


def read_stdin() -> str:
    """Return standard input decoded like `read_text` whatever the console code page, as UTF-8 when it looks binary."""
    data = sys.stdin.buffer.read()
    text = decode_text(data)
    return data.decode("utf-8", errors="replace") if text is None else text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("scan", help="Report findings without their values")
    sources = scan.add_mutually_exclusive_group(required=True)
    sources.add_argument("paths", nargs="*", default=[], help="Files to scan")
    sources.add_argument("--base", help="Scan only the lines added since this revision")
    sources.add_argument("--stdin", action="store_true", help="Scan standard input")
    scan.add_argument("--repository-root", default=".", help="Checkout that --base reads")
    redaction = commands.add_parser("redact", help="Write the text with each value redacted")
    redaction.add_argument("path", nargs="?", help="File to redact; standard input when omitted")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "redact":
            text = read_stdin() if args.path is None else read_text(Path(args.path))
            if text is None:
                raise ScanError(f"{args.path} is a binary file")
            redacted, counts = redact(text)
            sys.stdout.flush()
            sys.stdout.buffer.write(redacted.encode("utf-8"))
            sys.stdout.buffer.flush()
            print(json.dumps({"redactions": dict(sorted(counts.items()))}), file=sys.stderr)
            return 0
        if args.stdin:
            findings, scanned = scan_lines("<stdin>", view_lines(decode_views(sys.stdin.buffer.read()))), 1
        elif args.base:
            lines = added_lines(Path(args.repository_root), args.base)
            findings = [finding for path, added in sorted(lines.items()) for finding in scan_lines(path, added)]
            scanned = len(lines)
        elif args.paths:
            findings, scanned = scan_paths(args.paths)
        else:
            parser.error("scan needs paths, --base, or --stdin")
    except ScanError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps({"scannedSources": scanned, "findings": findings, "valid": not findings}, indent=2))
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
