from __future__ import annotations

import http.client
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import anthropic_docs_watch as watch

PAGE = (("page", "https://code.claude.com/docs/en/page.md"),)
HTML = """<!doctype html><html><head><script>var x = 1;</script></head><body>
<nav>Menu</nav><article><h1>Title</h1><p>First   paragraph.</p><aside>Related</aside></article>
<footer>Footer</footer></body></html>"""


class AnthropicDocsWatchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "root"
        self.diffs = Path(directory.name) / "diffs"
        self.snapshot_path = self.root / watch.STATE_DIRECTORY / "pages" / "page.md"

    def run_once(self, body, content_type="text/markdown"):
        return watch.snapshot(self.root, self.diffs, 5000, pages=PAGE, fetch=lambda url: (body, content_type))

    def test_first_sighting_writes_a_baseline_without_a_diff(self):
        report = self.run_once("# Page\n\nText\n")
        self.assertEqual(report["pages"][0]["status"], "baseline")
        self.assertEqual(report["changed"], [])
        self.assertEqual(report["written"], [f"{watch.STATE_DIRECTORY}/pages/page.md"])
        self.assertFalse(self.diffs.joinpath("page.diff").exists())

    def test_identical_text_writes_nothing(self):
        self.run_once("# Page\n\nText\n")
        report = self.run_once("# Page\r\n\r\nText   \r\n")
        self.assertEqual(report["pages"][0]["status"], "unchanged")
        self.assertEqual(report["written"], [])

    def test_changed_text_replaces_the_snapshot_and_writes_the_diff(self):
        self.run_once("# Page\n\nOld rule\n")
        report = self.run_once("# Page\n\nNew rule\n")
        entry = report["pages"][0]
        self.assertEqual((entry["status"], entry["addedLines"], entry["removedLines"]), ("changed", 1, 1))
        self.assertEqual(report["changed"], ["page"])
        self.assertIn("+New rule", Path(entry["diff"]).read_text(encoding="utf-8"))
        self.assertEqual(self.snapshot_path.read_text(encoding="utf-8"), "# Page\n\nNew rule\n")

    def test_long_diff_is_cut_with_a_notice(self):
        self.run_once("start\n")
        report = self.run_once("start\n" + "line\n" * 3000)
        diff = Path(report["pages"][0]["diff"]).read_text(encoding="utf-8")
        self.assertIn("[diff cut at 5000 characters", diff)

    def test_failed_fetch_keeps_the_earlier_snapshot(self):
        self.run_once("# Page\n")

        def fail(url):
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)

        report = watch.snapshot(self.root, self.diffs, 5000, pages=PAGE, fetch=fail)
        self.assertEqual(report["failed"], ["page"])
        self.assertEqual(report["pages"][0]["httpStatus"], 404)
        self.assertEqual(self.snapshot_path.read_text(encoding="utf-8"), "# Page\n")

    def test_unknown_charset_fails_only_that_page(self):
        def unknown_charset(url):
            "".encode("no-such-charset")

        pages = PAGE + (("other", "https://code.claude.com/docs/en/other.md"),)
        fetches = iter((unknown_charset, lambda url: ("# Other\n", "text/markdown")))
        report = watch.snapshot(self.root, self.diffs, 5000, pages=pages, fetch=lambda url: next(fetches)(url))
        self.assertEqual(report["failed"], ["page"])
        self.assertIn("LookupError", report["pages"][0]["error"])
        self.assertEqual(report["pages"][1]["status"], "baseline")

    def test_broken_http_response_fails_only_that_page(self):
        def incomplete(url):
            raise http.client.IncompleteRead(b"partial")

        report = watch.snapshot(self.root, self.diffs, 5000, pages=PAGE, fetch=incomplete)
        self.assertEqual(report["failed"], ["page"])
        self.assertIn("IncompleteRead", report["pages"][0]["error"])
        self.assertNotIn("httpStatus", report["pages"][0])

    def test_redirect_outside_the_allow_list_is_refused_before_it_is_followed(self):
        handler = watch._AllowListedRedirects()
        request = urllib.request.Request("https://code.claude.com/docs/en/page.md")
        with self.assertRaises(watch.FetchRefused):
            handler.redirect_request(request, None, 302, "Found", {}, "https://example.com/page")

    def test_html_keeps_only_the_article_text(self):
        self.assertEqual(watch.normalize(HTML, "text/html"), "Title\n\nFirst paragraph.\n")

    def test_refuses_hosts_outside_the_allow_list_and_plain_http(self):
        for url in ("https://example.com/page", "http://code.claude.com/docs/en/page.md"):
            with self.subTest(url=url), self.assertRaises(watch.FetchRefused):
                watch.check_url(url)

    def test_every_watched_page_is_allowed(self):
        for _, url in watch.PAGES:
            watch.check_url(url)


if __name__ == "__main__":
    unittest.main()
