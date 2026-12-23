#!/usr/bin/env python3
"""Call the GitHub REST API of one repository through ``gh api``.

The release and archive artifact scripts share this
client, so their logic runs, and is tested, outside the workflow YAML. It uses
the credentials of ``gh``: ``GH_TOKEN`` in a workflow, the signed-in account
locally. A failed call raises ``ApiError`` with the HTTP status that ``gh``
reports; tests replace the command runner.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from script_helpers import GIT_TIMEOUT_SECONDS, run_bounded

HTTP_STATUS = re.compile(r"\(HTTP (\d{3})\)")
# Match whole values with ``fullmatch``: ``match`` with ``$`` would accept a trailing line break.
VERSION_TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
FULL_SHA = re.compile(r"[0-9a-f]{40}")

Runner = Callable[[list[str], "bytes | None"], bytes]


class ApiError(RuntimeError):
    """A GitHub call that failed; ``status`` is its HTTP status when ``gh`` reported one."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def gh_process(
    arguments: list[str],
    data: bytes | None = None,
    *,
    cwd: str | Path | None = None,
    timeout: float | None = GIT_TIMEOUT_SECONDS,
    text: bool = False,
) -> subprocess.CompletedProcess:
    """Run ``gh`` with `arguments` and return the completed process whatever its exit code.

    With `text`, its output is decoded as UTF-8 with replacement. ``gh`` that cannot
    start raises ``ApiError``; an expired `timeout` raises ``subprocess.TimeoutExpired``.
    """
    try:
        return run_bounded(
            ["gh", *arguments], input_data=data, cwd=cwd,
            timeout=GIT_TIMEOUT_SECONDS if timeout is None else timeout, binary=not text,
        )
    except OSError as exc:
        raise ApiError(f"gh cannot run: {exc}") from None


def run_gh(arguments: list[str], data: bytes | None = None, *, cwd: str | Path | None = None) -> bytes:
    """Run ``gh`` with `arguments` and return its standard output; a failure raises ``ApiError``."""
    try:
        completed = gh_process(arguments, data, cwd=cwd)
    except subprocess.TimeoutExpired as exc:
        raise ApiError(f"gh timed out after {exc.timeout} seconds") from None
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", "replace").strip()
        status = HTTP_STATUS.search(message)
        raise ApiError(f"gh {' '.join(arguments[:4])} failed: {message}", int(status.group(1)) if status else None)
    return completed.stdout


class GitHubApi:
    """The REST endpoints of one repository; a relative endpoint is read under ``repos/<repository>/``."""

    def __init__(self, repository: str, runner: Runner = run_gh):
        self.repository = repository
        self.runner = runner

    def _url(self, endpoint: str) -> str:
        return endpoint if "://" in endpoint else f"repos/{self.repository}/{endpoint}"

    def _call(self, endpoint: str, method: str = "GET", headers: tuple[str, ...] = (), data: bytes | None = None, paginate: bool = False) -> bytes:
        arguments = ["api", "--method", method, self._url(endpoint)]
        if paginate:
            arguments.append("--paginate")
        for header in headers:
            arguments += ["-H", header]
        if data is not None:
            arguments += ["--input", "-"]
        return self.runner(arguments, data)

    @staticmethod
    def _json(raw: bytes, endpoint: str) -> Any:
        if not raw.strip():
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            raise ApiError(f"{endpoint} returned invalid JSON: {exc}") from None

    @staticmethod
    def _pages(raw: bytes, endpoint: str) -> list[Any]:
        """Split the one or more JSON documents that `gh api --paginate` writes back to back."""
        try:
            text = raw.decode("utf-8")
        except ValueError as exc:
            raise ApiError(f"{endpoint} returned invalid JSON: {exc}") from None
        decoder = json.JSONDecoder()
        pages: list[Any] = []
        position = 0
        while True:
            while position < len(text) and text[position].isspace():
                position += 1
            if position == len(text):
                return pages
            try:
                page, position = decoder.raw_decode(text, position)
            except ValueError as exc:
                raise ApiError(f"{endpoint} returned invalid JSON: {exc}") from None
            pages.append(page)

    def get(self, endpoint: str) -> Any:
        return self._json(self._call(endpoint), endpoint)

    def find(self, endpoint: str) -> Any:
        """Return the JSON of `endpoint`, or ``None`` when GitHub answers 404."""
        try:
            return self.get(endpoint)
        except ApiError as exc:
            if exc.status == 404:
                return None
            raise

    def list(self, endpoint: str, key: str | None = None) -> list[Any]:
        """Return the items of every page, read 100 at a time; `key` names the list inside each page's object."""
        paged = f"{endpoint}{'&' if '?' in endpoint else '?'}per_page=100"
        pages = self._pages(self._call(paged, paginate=True), endpoint)
        items: list[Any] = []
        for page in pages:
            batch = page.get(key) if key is not None and isinstance(page, dict) else page
            if not isinstance(batch, list):
                raise ApiError(f"{endpoint} did not return a list" + (f" under {key!r}" if key else ""))
            items.extend(batch)
        return items

    def send(self, method: str, endpoint: str, body: dict[str, Any] | None = None) -> Any:
        """Send `body` as JSON with `method`; return the JSON answer, or ``None`` for an empty one."""
        if body is None:
            return self._json(self._call(endpoint, method), endpoint)
        data = json.dumps(body).encode("utf-8")
        return self._json(self._call(endpoint, method, ("Content-Type: application/json",), data), endpoint)

    def download(self, endpoint: str) -> bytes:
        """Return the binary content of `endpoint`, such as a release asset."""
        return self._call(endpoint, headers=("Accept: application/octet-stream",))

    def upload(self, upload_url: str, name: str, data: bytes, content_type: str) -> Any:
        """Upload `data` as the asset `name` to a release's ``upload_url``.

        The endpoint requires ``Content-Length``; without that header ``gh`` sends
        a body read from standard input in chunks, with no length.
        """
        base = upload_url.split("{", 1)[0]
        headers = (f"Content-Type: {content_type}", f"Content-Length: {len(data)}")
        return self._json(self._call(f"{base}?name={quote(name, safe='')}", "POST", headers, data), base)

    def tag_target(self, tag: str) -> tuple[str, str]:
        """Return the type and SHA that `tag` finally points to, through an annotated tag object."""
        target = self.get(f"git/ref/tags/{quote(tag, safe='')}")["object"]
        if target.get("type") == "tag":
            target = self.get(f"git/tags/{target['sha']}")["object"]
        return str(target.get("type")), str(target.get("sha"))


def write_outputs(path: str | None, outputs: dict[str, object]) -> None:
    """Append single-line step outputs to the ``GITHUB_OUTPUT`` file at `path`."""
    if not path:
        return
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        for key, value in outputs.items():
            text = "" if value is None else str(value).lower() if isinstance(value, bool) else str(value)
            if "\n" in text:
                raise ValueError(f"step output {key} holds a line break")
            handle.write(f"{key}={text}\n")


def annotation(kind: str, message: str, annotate: bool) -> None:
    """Report `message` on standard error, as a workflow `kind` annotation when `annotate` is set.

    A workflow command ends at a line break, so an annotation escapes ``%``,
    carriage returns, and line feeds the way the runner decodes them.
    """
    if annotate:
        escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        message = f"::{kind}::{escaped}"
    print(message, file=sys.stderr)


def notice(message: str, annotate: bool) -> None:
    """Report `message` on standard error, as a workflow notice when `annotate` is set."""
    annotation("notice", message, annotate)


def error(message: str, annotate: bool) -> None:
    """Report `message` on standard error, as a workflow error when `annotate` is set."""
    annotation("error", message, annotate)
