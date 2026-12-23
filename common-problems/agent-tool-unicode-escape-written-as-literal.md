# Agent tool writes a Unicode escape as a literal character

- Last verified: 2026-09-28
- Context: source files written through an agent's file edit or write tools, notably Claude Code `Edit` and `Write`
- Occurrences: 1
- Last occurred: 2026-09-28

## Problem
Code that should contain a four-hex-digit Unicode escape (backslash, `u`, four hex digits) for an invisible character, such as the byte-order mark U+FEFF, is saved with the literal character instead of the escape text. Other backslash escapes such as `\n` in the same content stay as text. The file still runs, but the diff shows an apparently empty string (`startswith("")`), reviewers cannot see the character, and a literal byte-order mark inside a file is easy to strip or corrupt later.

## Cause
The tool content is decoded before it is written, and four-hex-digit Unicode escapes are turned into the characters they denote. The exact decoding layer was not isolated.

## Solution
1. After writing source that should contain such an escape, check the saved bytes: count the UTF-8 sequence of the invisible character (for U+FEFF, `EF BB BF`) and search for the expected escape text.
2. Repair with a small script that builds both the needle and the replacement from byte values rather than escapes, for example `bytes([0xEF, 0xBB, 0xBF])` replaced by `bytes([0x5C]) + b"ufeff"`. Assert the expected occurrence count and surrounding quotes, rewrite the file in binary mode so line endings are preserved, and reread it.
3. Do not repair it with another edit or write through the same tool, which reintroduces the literal character.

## Validation
A validator edit and a new test module each received one literal U+FEFF inside a string literal. The byte-level repair left zero `EF BB BF` sequences and one escape per file, `git diff` showed the escape text, and the unit tests exercising the byte-order-mark case passed.

## Scope and limits
Applies to escapes of any character the tool decodes, not only U+FEFF. Byte-order marks at the start of a file are a different problem; keep them only where the file format requires one. When writing documentation about such an escape through the same tools, describe it in words instead of typing the escape.
