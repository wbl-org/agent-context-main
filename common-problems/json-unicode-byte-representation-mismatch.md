# JSON Unicode byte representation mismatch

- Last verified: 2026-08-10
- Context: JSON files whose persisted bytes or Git blob identifiers are compared after connector or API writes
- Occurrences: 1
- Last occurred: 2026-08-10

## Problem
A JSON document can remain semantically identical after persistence while failing an exact byte or Git blob comparison. A common symptom is that the local candidate contains an escaped Unicode sequence such as `\u2014`, while the persisted file contains the equivalent literal UTF-8 character.

## Cause
JSON permits multiple equivalent textual representations for the same Unicode value. If the local serializer and the string sent to the persistence API use different Unicode escaping rules, the parsed JSON values match but the persisted bytes and Git blob identifiers differ.

## Solution
Choose one canonical JSON serialization before persistence and use those exact UTF-8 bytes for both the expected candidate and the connector payload. For UTF-8 repository files that permit literal Unicode, serialize with deterministic indentation, `ensure_ascii=False`, and one trailing newline. Compute the expected blob identifier from those exact bytes and compare it with the post-write repository blob. If a mismatch is detected, normalize the candidate or rewrite the persisted file to the chosen canonical representation, then repeat the exact byte or blob comparison.

## Validation
A failing run-record comparison was reproduced with an escaped em dash in the local candidate and a literal em dash in the persisted file. Re-serializing the same JSON object with `ensure_ascii=False` produced the exact Git blob identifier returned for the persisted file, confirming both the cause and the normalization fix.

## Scope and limits
This applies when exact serialized bytes, content hashes, or Git blob identifiers matter. Semantic JSON equality alone is insufficient for those checks. Preserve any repository-specific canonical JSON formatter or escaping convention when one exists instead of imposing this serialization rule globally.
