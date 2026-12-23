#!/usr/bin/env python3
"""Check a human-executed manual test plan against its presentation format.

Applies the manual test-plan presentation rules of `docs/route-rules.md#manual-test-plan` and the
skeleton in `templates/testing/manual-test-plan.md`:

- the first line is the title `# Test Plan`, or the title given with `--title` when the user asked for
  another one, and nothing precedes it;
- each case is a `### <n>. <title>` heading numbered 1, 2, 3, ... without an identifier such as `TP-001`
  or `TP001` leading the title, in square brackets, or in parentheses at its end;
- each case holds only numbered steps, numbered 1, 2, 3, ... (an indented line continues a step), and
  ends with a step that states the outcome (a warning, since that is a judgment);
- no `Preconditions`, `Expected Result`, or `Success Criteria` section, no other heading, no notes,
  evidence, handoff, or closing text around the cases, and no bold heading unless `--allow-bold-headings`;
- template placeholders such as `<Test case title>` are gone.

It warns when the text reads as another language than English; `--language` names a language the user
asked for and turns the warning off.

`--keywords <path>` also checks the plan's keyword companion:

- the first line is the title `# <title> Keywords`, and nothing precedes it;
- its `### <n>. <title>` headings are the plan's cases, with the same titles in the same order;
- each case holds at least one keyword line, no numbered step, no `Verify` line, and no other heading;
- template placeholders are gone, and a line that ends with a period reads as a sentence (a warning).

Exit codes: 0 without errors, 1 with errors, 2 when a file cannot be read.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

CASE = re.compile(r"^### (?P<number>\d+)\. (?P<title>\S.*)$")
STEP = re.compile(r"^(?P<number>\d+)\. (?P<text>\S.*)$")
HEADING = re.compile(r"^#{1,6}\s")
# Standard, algorithm and encoding names such as SHA256, ISO-8601, UTF-16 or ES2015 are not case identifiers.
TECHNICAL_NAME = (
    r"(?:SHA-?(?:224|256|384|512)|AES-?(?:128|192|256)|RSA-?\d{4}|CRC-?(?:16|32|64)|ISO-?\d{3,5}|IEC-?\d{3,5}"
    r"|RFC-?\d{3,4}|ECMA-?\d{3}|IEEE-?\d{3,4}|UTF-?(?:8|16|32)|UCS-?[24]|CP-?125\d|ES20\d\d|HTTP-?[123]|TLS-?1|IPV-?[46])(?!\d)"
)
CASE_ID = rf"(?!{TECHNICAL_NAME})[A-Z]{{2,}}(?:-\d+|\d{{3,}})"
IDENTIFIER = re.compile(rf"^(?:\*\*|[\[(])*{CASE_ID}\b|\[{CASE_ID}\]|\({CASE_ID}\)(?:\*\*)?\s*$")
FORBIDDEN_SECTION = re.compile(r"(?i)^\s*(?:#{1,6}\s*|\*\*|- )?(?:preconditions?|expected results?|success criteria)\b")
PLACEHOLDER = re.compile(r"<[A-Za-z][^<>]*\s[^<>]*>")
CONTINUATION = re.compile(r"^(?:\t| {2,})\S")
OUTCOME = re.compile(r"(?i)\b(?:verify|confirm|check|ensure|observe|expect)\w*\b|\b(?:should|must|is|are|shows?|displays?|appears?|remains?)\b")
NON_ENGLISH = {
    "le", "la", "les", "des", "une", "est", "pour", "avec", "dans", "sur", "qui", "que", "pas", "sont", "et",
    "du", "au", "aux", "ce", "cette", "ces", "vérifier", "cliquer", "ouvrir", "entrer", "sélectionner",
}
WORD = re.compile(r"[^\W\d_]+")
LITERAL = re.compile(r"`[^`]*`|\"[^\"]*\"|https?://\S+")
VERIFICATION = re.compile(r"(?i)^\W*verif(?:y|ies|ied|ication)\b")


def validate(text: str, title: str = "Test Plan", allow_bold_headings: bool = False, language: str | None = None) -> tuple[list[str], list[str], int]:
    errors: list[str] = []
    warnings: list[str] = []
    lines = text.replace("\r\n", "\n").split("\n")
    content = [(number, line.rstrip()) for number, line in enumerate(lines, start=1) if line.strip()]
    if not content:
        return ["the plan is empty"], warnings, 0
    first_number, first = content[0]
    if first != f"# {title}":
        errors.append(f"line {first_number} must be the title '# {title}' with nothing before it")

    cases: list[tuple[int, int, list[tuple[int, int, str]]]] = []
    for number, line in content[1:]:
        case = CASE.match(line)
        step = STEP.match(line)
        if FORBIDDEN_SECTION.match(line):
            errors.append(f"line {number} adds a separate preconditions, expected-result, or success-criteria section; fold it into the steps")
        elif case:
            if "**" in line and not allow_bold_headings:
                errors.append(f"line {number} bolds a heading")
            if IDENTIFIER.search(case.group("title")):
                errors.append(f"line {number} carries an identifier such as TP-001; number cases 1, 2, 3")
            cases.append((number, int(case.group("number")), []))
        elif HEADING.match(line):
            errors.append(f"line {number} is a heading other than a '### <n>. <title>' case")
        elif step and cases:
            cases[-1][2].append((number, int(step.group("number")), step.group("text")))
        elif CONTINUATION.match(line) and cases and cases[-1][2]:
            pass
        elif not cases:
            errors.append(f"line {number} comes before the first case; the plan holds only its title and cases")
        else:
            errors.append(f"line {number} is not a numbered step; notes, evidence, and closing text do not belong in the plan")
        if PLACEHOLDER.search(LITERAL.sub(" ", line)):
            errors.append(f"line {number} still holds a template placeholder")

    if not cases:
        errors.append("the plan has no '### 1. <title>' case")
    for expected, (number, actual, steps) in enumerate(cases, start=1):
        if actual != expected:
            errors.append(f"line {number} is case {actual}, expected case {expected}")
        if not steps:
            errors.append(f"case {actual} on line {number} has no numbered step")
            continue
        for position, (step_line, step_number, _) in enumerate(steps, start=1):
            if step_number != position:
                errors.append(f"line {step_line} is step {step_number}, expected step {position}")
        if not OUTCOME.search(steps[-1][2]):
            warnings.append(f"the last step of case {actual} does not seem to state the desired outcome")

    words = [word.lower() for word in WORD.findall(LITERAL.sub(" ", text))]
    foreign = [word for word in words if word in NON_ENGLISH]
    if language is None and len(set(foreign)) >= 3 and len(foreign) * 10 >= len(words):
        warnings.append("the plan reads as another language than English; write it in English unless the user asked for another language")
    return errors, warnings, len(cases)


def case_titles(text: str) -> list[str]:
    return [case.group("title") for case in map(CASE.match, text.replace("\r\n", "\n").split("\n")) if case]


def validate_keywords(text: str, plan_titles: list[str], title: str = "Test Plan") -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    lines = text.replace("\r\n", "\n").split("\n")
    content = [(number, line.rstrip()) for number, line in enumerate(lines, start=1) if line.strip()]
    if not content:
        return ["the keywords file is empty"], warnings
    first_number, first = content[0]
    if first != f"# {title} Keywords":
        errors.append(f"line {first_number} must be the title '# {title} Keywords' with nothing before it")

    cases: list[tuple[int, str, int]] = []
    for number, line in content[1:]:
        case = CASE.match(line)
        if case:
            cases.append((number, case.group("title"), 0))
        elif HEADING.match(line):
            errors.append(f"line {number} is a heading other than a '### <n>. <title>' case")
        elif not cases:
            errors.append(f"line {number} comes before the first case; the keywords file holds only its title and cases")
        elif STEP.match(line):
            errors.append(f"line {number} is a numbered step; write keywords, not steps")
        elif VERIFICATION.match(line):
            errors.append(f"line {number} is a verification; keep only the actions")
        else:
            cases[-1] = (cases[-1][0], cases[-1][1], cases[-1][2] + 1)
            if line.endswith("."):
                warnings.append(f"line {number} reads as a sentence; keep only keywords")
        if PLACEHOLDER.search(LITERAL.sub(" ", line)):
            errors.append(f"line {number} still holds a template placeholder")

    titles = [case_title for _, case_title, _ in cases]
    if titles != plan_titles:
        errors.append(f"the case titles {titles} differ from the plan's {plan_titles}; use the same titles in the same order")
    for number, case_title, keyword_lines in cases:
        if not keyword_lines:
            errors.append(f"case '{case_title}' on line {number} has no keyword line")
    return errors, warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("plan", type=Path, help="the manual test plan in Markdown")
    parser.add_argument("--title", default="Test Plan", help="the title the user asked for (default: Test Plan)")
    parser.add_argument("--allow-bold-headings", action="store_true", help="the plan bolds materially important heading text")
    parser.add_argument("--language", help="the language the user asked for, instead of English")
    parser.add_argument("--keywords", type=Path, help="the plan's keyword companion to check against it")
    args = parser.parse_args(argv)
    try:
        text = args.plan.read_text(encoding="utf-8-sig")
        keywords = args.keywords.read_text(encoding="utf-8-sig") if args.keywords else None
    except (OSError, UnicodeDecodeError) as exc:
        print(json.dumps({"plan": str(args.plan), "error": str(exc)}, indent=2))
        return 2
    errors, warnings, cases = validate(text, args.title, args.allow_bold_headings, args.language)
    result = {"plan": str(args.plan), "cases": cases, "errors": errors, "warnings": warnings}
    if keywords is not None:
        keyword_errors, keyword_warnings = validate_keywords(keywords, case_titles(text), args.title)
        result["keywords"] = {"path": str(args.keywords), "errors": keyword_errors, "warnings": keyword_warnings}
        errors = errors + keyword_errors
    print(json.dumps(result, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
