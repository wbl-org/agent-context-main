# Browser Use blocks localhost despite an allowed site permission

- Last verified: 2026-09-01
- Context: ChatGPT/Codex desktop on Windows, built-in browser / Browser Use, local development URLs
- Occurrences: 1
- Last occurred: 2026-09-01

## Problem

Browser Use can reject a local development URL such as `http://localhost:<port>` with `A saved user permission setting blocks this action` even after the site is configured as allowed. Removing and recreating the site permission or restarting the desktop app may leave the automated Browser Use action blocked, while the same local page still opens manually in the built-in browser.

## Cause

OpenAI has open public bug reports for this failure pattern, including `openai/codex#37738` for `localhost:3000` and `openai/codex#37885` for an allowed site that remains blocked. The reports show that the permission shown in the desktop UI and the permission enforced by Browser Use can remain inconsistent. The exact internal implementation cause is not publicly exposed.

When the local page opens manually in the built-in browser, local server availability is not the cause of this specific Browser Use rejection.

## Solution

Use the built-in browser manually as the verified operational fallback:

1. Open the local development URL directly in the built-in browser and confirm the page loads.
2. If Browser Use still returns the saved-permission rejection after the site is allowed, treat automated access as blocked by the desktop Browser Use permission state rather than repeatedly changing the application server.
3. Continue the local inspection manually and provide browser comments, screenshots, or other visible page evidence to the agent until Browser Use is corrected upstream or another workaround is directly verified.

This fallback does not restore Browser Use automation; it preserves access to the local application so development and visual verification can continue.

## Validation

In the affected session, the local application at `http://localhost:3000` was open in the built-in browser while Browser Use rejected automated access with the saved-permission error. Adding the site to the allowed list did not remove that rejection. This directly verified that manual built-in-browser access remained usable independently of the blocked Browser Use action.

The matching public reports `openai/codex#37738` and `openai/codex#37885` also document the same rejection persisting after allow-list changes and desktop restarts.

## Scope and limits

This guidance applies to the stale saved-permission failure pattern, not to ordinary connection failures, a stopped local server, or Cloud Browser access to a machine-local service.

`127.0.0.1` is a distinct origin from `localhost` and can be tested separately, but it was not directly validated as a fix for this affected session. Do not record or rely on that origin change as the solution until Browser Use succeeds with it. If a later product release or directly verified workaround restores automated access, update this entry with the new validation evidence and replace the operational fallback as appropriate.
