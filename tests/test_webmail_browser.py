"""Reading codes from a Gmail tab in the applier's own browser (FR-G7), on an imitation inbox in real Chromium."""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import unquote

from playwright.sync_api import Route, sync_playwright

from assistant.plugins.jobs.codes import find_code, webmail_messages
from tests.helpers import TempDirTestCase

INBOX = """<!doctype html><html><body><table>
<tr class="zA"><td><span email="noreply@myworkday.com">Workday</span></td>
  <td><span class="bog">Verify your account</span><span class="y2"> - Your verification code is 739204</span></td></tr>
<tr class="zA"><td><span email="news@example.com">News</span></td>
  <td><span class="bog">Weekly digest</span><span class="y2"> - Use code 123456 for 10% off</span></td></tr>
</table></body></html>"""


class WebmailTests(TempDirTestCase):
    def test_the_search_asks_for_known_senders_after_the_request_and_codes_are_found(self) -> None:
        requested: list[str] = []
        browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page()

        def answer(route: Route) -> None:
            requested.append(route.request.url)
            route.fulfill(body=INBOX, content_type="text/html")

        page.route("**/*", answer)
        since = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
        found = webmail_messages(page, since=since, url="https://mail.example.test/mail/#search/", timeout=5)
        self.assertEqual(find_code(found, since=datetime(2026, 1, 1, tzinfo=UTC)), "739204")
        query = unquote(page.url.split("#search/", 1)[1])
        self.assertIn("from:(greenhouse.io OR lever.co", query)
        self.assertIn(f"after:{int(since.timestamp())}", query)
        self.assertEqual(len(requested), 1)
