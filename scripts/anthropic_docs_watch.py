#!/usr/bin/env python3
"""Snapshot the watched Anthropic documentation pages and report which ones changed.

The weekly ``agent-context-anthropic-docs-watch`` task runs ``snapshot`` so that
the hosted agent, which has no web tool, reads only the diff of each changed
page. For every page of ``PAGES`` the command fetches the page over HTTPS from
an allow-listed host, normalizes it to text (Markdown as served, or the text of
the ``<article>`` or ``<main>`` element of an HTML page), and compares it with
``<root>/logs/Research/anthropic-docs-watch/pages/<id>.md``:

- ``baseline``: no earlier snapshot; the snapshot is written and no diff is made,
  so that a first sighting never asks for an analysis of a whole page;
- ``unchanged``: the normalized text is identical; nothing is written;
- ``changed``: the snapshot is replaced and a unified diff is written to
  ``<diff-dir>/<id>.diff``, cut at ``--max-diff-chars``;
- ``failed``: the fetch failed or was refused; the earlier snapshot is kept, and
  an HTTP error adds its ``httpStatus``.

It prints one JSON object: ``pages`` (one entry per page), ``changed``,
``failed``, and ``written`` (the evidence paths to publish, relative to the root).
"""
from __future__ import annotations

import argparse
import difflib
import http.client
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

STATE_DIRECTORY = "logs/Research/anthropic-docs-watch"
ALLOWED_HOSTS = frozenset({"code.claude.com", "platform.claude.com", "www.anthropic.com"})
MAX_BYTES = 4 * 1024 * 1024
TIMEOUT_SECONDS = 30
USER_AGENT = "agent-context-docs-watch/1"
CLAUDE_CODE = "https://code.claude.com/docs/en/"
ENGINEERING = "https://www.anthropic.com/engineering/"

# Release notes and changelogs are left out on purpose: agent-context-agent-release-watch owns them.
PAGES = (
    ("claude-code-skills", CLAUDE_CODE + "skills.md"),
    ("claude-code-sub-agents", CLAUDE_CODE + "sub-agents.md"),
    ("claude-code-memory", CLAUDE_CODE + "memory.md"),
    ("claude-code-best-practices", CLAUDE_CODE + "best-practices.md"),
    ("claude-code-hooks-guide", CLAUDE_CODE + "hooks-guide.md"),
    ("claude-code-hooks", CLAUDE_CODE + "hooks.md"),
    ("claude-code-permissions", CLAUDE_CODE + "permissions.md"),
    ("claude-code-settings", CLAUDE_CODE + "settings.md"),
    ("claude-code-plugins", CLAUDE_CODE + "plugins.md"),
    ("claude-code-github-actions", CLAUDE_CODE + "github-actions.md"),
    ("agent-skills-best-practices", "https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices.md"),
    ("engineering-context-engineering", ENGINEERING + "effective-context-engineering-for-ai-agents"),
    ("engineering-building-effective-agents", ENGINEERING + "building-effective-agents"),
    ("engineering-writing-tools", ENGINEERING + "writing-tools-for-agents"),
    ("engineering-long-running-harnesses", ENGINEERING + "effective-harnesses-for-long-running-agents"),
    ("engineering-multi-agent-research", ENGINEERING + "multi-agent-research-system"),
)

SKIPPED_TAGS = frozenset({"script", "style", "noscript", "svg", "nav", "header", "footer", "form", "template", "aside"})
BLOCK_TAGS = frozenset({
    "p", "div", "section", "article", "main", "li", "ul", "ol", "pre", "blockquote", "table", "tr",
    "h1", "h2", "h3", "h4", "h5", "h6", "br", "hr", "dt", "dd",
})


class FetchRefused(Exception):
    """A URL or response that the watch does not accept."""


def check_url(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
        raise FetchRefused(f"refused URL outside the allowed HTTPS hosts: {url}")


class _AllowListedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_text(url: str) -> tuple[str, str]:
    """Return the decoded body and the content type of one allow-listed URL; a redirect leaves the allow-list never."""
    check_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    opener = urllib.request.build_opener(_AllowListedRedirects)
    with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
        check_url(response.geturl())
        body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise FetchRefused(f"response larger than {MAX_BYTES} bytes")
        charset = response.headers.get_content_charset() or "utf-8"
        return body.decode(charset, errors="replace"), response.headers.get_content_type()


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: dict[str, list[str]] = {"article": [], "main": [], "body": []}
        self.open: dict[str, int] = {"article": 0, "main": 0, "body": 0}
        self.skipping = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in SKIPPED_TAGS:
            self.skipping += 1
        if tag in self.open:
            self.open[tag] += 1
        if tag in BLOCK_TAGS:
            self._add("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in BLOCK_TAGS:
            self._add("\n")
        if tag in self.open and self.open[tag]:
            self.open[tag] -= 1
        if tag in SKIPPED_TAGS and self.skipping:
            self.skipping -= 1

    def handle_data(self, data: str) -> None:
        if not self.skipping:
            self._add(data)

    def _add(self, text: str) -> None:
        for name, depth in self.open.items():
            if depth:
                self.parts[name].append(text)


def normalize(body: str, content_type: str) -> str:
    """Return stable text: HTML reduced to its main content, every line stripped, blank runs collapsed."""
    if content_type == "text/html" or body.lstrip()[:15].lower().startswith(("<!doctype html", "<html")):
        extractor = _TextExtractor()
        extractor.feed(body)
        extractor.close()
        chosen = next((extractor.parts[name] for name in ("article", "main", "body") if "".join(extractor.parts[name]).strip()), [])
        body = "".join(chosen)
        lines = [re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in body.splitlines()]
    else:
        lines = [line.rstrip() for line in body.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return text + "\n" if text else ""


def snapshot(root: Path, diff_dir: Path, max_diff_chars: int, pages=PAGES, fetch=fetch_text) -> dict:
    state = root / STATE_DIRECTORY / "pages"
    state.mkdir(parents=True, exist_ok=True)
    diff_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {"pages": [], "changed": [], "failed": [], "written": []}
    for page_id, url in pages:
        entry: dict = {"id": page_id, "url": url}
        report["pages"].append(entry)
        path = state / f"{page_id}.md"
        try:
            text = normalize(*fetch(url))
            if not text:
                raise FetchRefused("the page has no text after normalization")
        except (OSError, http.client.HTTPException, FetchRefused, ValueError, LookupError) as error:
            entry.update(status="failed", error=f"{type(error).__name__}: {error}")
            if isinstance(error, urllib.error.HTTPError):
                entry["httpStatus"] = error.code
            report["failed"].append(page_id)
            continue
        previous = path.read_text(encoding="utf-8") if path.is_file() else None
        if previous == text:
            entry["status"] = "unchanged"
            continue
        path.write_text(text, encoding="utf-8", newline="\n")
        report["written"].append(path.relative_to(root).as_posix())
        if previous is None:
            entry["status"] = "baseline"
            continue
        lines = list(difflib.unified_diff(previous.splitlines(), text.splitlines(), f"{page_id} (previous)", f"{page_id} (current)", lineterm=""))
        diff = "\n".join(lines) + "\n"
        if len(diff) > max_diff_chars:
            diff = diff[:max_diff_chars] + f"\n[diff cut at {max_diff_chars} characters; read the snapshot for the rest]\n"
        diff_path = diff_dir / f"{page_id}.diff"
        diff_path.write_text(diff, encoding="utf-8", newline="\n")
        entry.update(
            status="changed",
            diff=str(diff_path),
            addedLines=sum(1 for line in lines if line.startswith("+") and not line.startswith("+++")),
            removedLines=sum(1 for line in lines if line.startswith("-") and not line.startswith("---")),
        )
        report["changed"].append(page_id)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("snapshot", help="Fetch every page, update the snapshots and write the diffs")
    command.add_argument("--root", type=Path, required=True, help="Evidence root returned by evidence_store.py sync")
    command.add_argument("--diff-dir", type=Path, required=True, help="Folder outside the evidence root for the diffs")
    command.add_argument("--max-diff-chars", type=int, default=60000)
    arguments = parser.parse_args(argv)
    if arguments.max_diff_chars < 1000:
        parser.error("--max-diff-chars must be at least 1000")
    report = snapshot(arguments.root.resolve(), arguments.diff_dir.resolve(), arguments.max_diff_chars)
    json.dump(report, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
