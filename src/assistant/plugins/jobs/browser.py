"""The job applier's own browser profile (FR-G15), and the PDF renderer for structured mode (FR-G4).

Guarantees: applications run in a persistent Chromium profile under ``data/jobs/browser-profile``, apart from the
owner's own browser, so sign-ins to job sites are kept between runs and nothing touches the owner's tabs. The
default timeout comes from ``browser.timeout_seconds``. PDFs are rendered by a separate headless Chromium in its own
thread, since the application browser may be visible and Chromium makes PDFs only when headless.
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from playwright.sync_api import Page, sync_playwright

from .config import Browser, JobsPaths


@contextmanager
def open_browser(paths: JobsPaths, settings: Browser) -> Iterator[Page]:
    paths.browser_profile.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(str(paths.browser_profile), headless=settings.headless)
        context.set_default_timeout(settings.timeout_seconds * 1000)
        try:
            yield context.pages[0] if context.pages else context.new_page()
        finally:
            context.close()


def render_pdf(page_html: str) -> bytes:
    """A Letter-size PDF of ``page_html``, from headless Chromium."""
    def render() -> bytes:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.set_content(page_html, wait_until="load")
                return page.pdf(format="Letter", print_background=True,
                                margin={"top": "0.6in", "bottom": "0.6in", "left": "0.7in", "right": "0.7in"})
            finally:
                browser.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(render).result()
