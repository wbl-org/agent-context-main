# CDP response envelope hides a native file input

- Last verified: 2026-10-08
- Context: A Python browser driver using Chrome DevTools Protocol for native conversation attachments
- Occurrences: 1
- Last occurred: 2026-10-08

## Problem

The driver reports `No owned native file input was available` before submitting the message even though the owned composer contains a document file input.

## Cause

The CDP helper returns the complete response envelope, including `id` and `result`. The selector reads `root`, `nodeIds` or `nodeId` from the envelope instead of its `result`, so it returns no input.

## Solution

Unwrap `result` from each DOM command response before reading its payload. Keep the composer selection within the driver-owned target and prefer the multiple document input without an `accept` filter over image-only inputs. Preserve the bounded missing-input failure before message submission.

## Validation

A regression with wrapped DOM responses selected the document input. A read-only probe on an owned Chrome tab found the real input. The corrected worker uploaded two synthetic files, returned their file-derived values and recalled them in the same conversation without receiving the files again.

## Scope and limits

Apply this fix only when the helper returns a complete CDP envelope. It does not resolve browser permissions, upload rejection, attachment readiness or a failed Agent Context bootstrap; those require their own observed evidence.
