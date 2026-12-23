# Agent Context manifest indentation parser mismatch

- Last verified: 2026-08-28
- Context: `.agents/manifest.yaml` edits validated by `scripts/verify_skill_sync.py`
- Occurrences: 1
- Last occurred: 2026-08-28

## Problem

Skill-sync verification can report `Manifest contains no skills` even though a general YAML parser loads a non-empty `skills` list successfully.

## Cause

`verify_skill_sync.py` intentionally parses a small repository-specific YAML subset and recognizes skill entries only when they remain indented beneath the top-level `skills:` key. A generic YAML reserializer can legally rewrite list items at column zero and fold scalar formatting, producing valid YAML that no longer matches this narrower parser contract.

## Solution

Preserve the manifest's existing textual layout when making targeted edits. Insert or replace only the required lines instead of round-tripping the complete file through a generic YAML serializer. Then run the repository's own skill-sync verifier before persistence.

## Validation

The failure was reproduced after a generic YAML serialization. Restoring the original manifest bytes, inserting the new development-group member and skill entry without reformatting the rest of the file, then running `python scripts/verify_skill_sync.py --repository-root <candidate> --write-lock` and the normal verification command succeeded. Targeted runtime-to-mirror comparison for the new skill also reported `match`.

## Scope and limits

This applies to manifest changes governed by the current custom parser in `verify_skill_sync.py`. If that parser is later replaced with a full YAML parser or its accepted indentation rules change, revalidate this guidance against the current script before applying it.
