# No secret echoed through diagnostics

- Category: security
- Last observed: 2026-09-30
- Observation count: 2
- Distinct review targets: 1
- Scope: validators, checkers, and reports that print findings, field names, values, or lines taken from user-supplied or stored content

## Principle
A diagnostic must never repeat content that may hold a credential. Name the problem by position or rule, not by echoing the offending text, through every output path.

## Review signals
- A finding message quotes the value, field name, heading, or line it rejects.
- Structured output (JSON, reports) copies input fields verbatim.
- A fix removed one echo path while another message still quotes input.

## Preferred direction
Report line numbers, field identifiers from a fixed vocabulary, and rule names; redact or omit free text. Test every output path with a canary secret placed in each field the tool reads.

## Validation
A canary-token test proves no output path prints the canary; the repository's sensitive-content scan passes on the change.

## Limits
Content known to be non-sensitive by contract, such as fixed enumerations, may be printed.
