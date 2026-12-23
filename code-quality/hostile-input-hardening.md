# Hardening against every form of an input class

- Category: reliability
- Last observed: 2026-11-12
- Observation count: 37
- Distinct review targets: 11
- Scope: scripts, parsers, validators, and handlers that read paths, files, JSON or text, command-line options, remote responses, or client-supplied identity and query parameters

## Principle
Handle each input class as a whole, not one example at a time: every spelling of a path, every encoding of a file, every failure shape of a remote call, and every way an option can alias its own output must reach a defined result.

## Review signals
- Paths compared as typed, so a backslash, `./`, empty or `..` segment, trailing or leading separator, or different case passes or fails silently.
- A file loader that catches a parse error but not a decoding error, or assumes one encoding or line ending.
- A not-found answer from a remote service read as one specific meaning (deleted, absent) when it can also mean unreadable or unauthorized.
- An output option equal to an input option, overwriting the source in place.
- Quoted, indented, emphasized, or list-formatted lines a text parser does not expect.
- Several scripts each re-implement the same loader or normalization.
- Caller identity or authority is read from a client-supplied header or body field instead of the verified token.
- A database parameter is passed without an explicit type, or a value is concatenated into dynamic SQL instead of being bound.

## Preferred direction
List the input class's forms before writing the handler, normalize once at the boundary through a shared helper, refuse ambiguous or self-overwriting combinations explicitly, and map every failure shape to an explicit result. When a defect of one form is found, check all other forms and all sibling handlers in the same change.

## Validation
Negative-control tests for each form of the class, including encoding and path variants and each distinct remote failure answer; the same tests exercise every handler that shares the input.

## Limits
Handle only the forms the contract can actually receive; document a deliberately unsupported form instead of guessing it.
