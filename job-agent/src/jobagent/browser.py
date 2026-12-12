"""The browsers a run uses.

    page          the dedicated, persistent profile (data/browser-profile), in a visible window. It keeps your ATS
                  logins and, if you enable it, your Gmail session for verification codes.
    pdf_browser   headless Chromium, only for rendering resumes.
    fresh_context a separate browser with no logins, for the optional browser agent.
"""
from __future__ import annotations

from playwright.sync_api import sync_playwright

from .config import Paths

VIEWPORT = {"width": 1280, "height": 900}


class BrowserSession:
    def __init__(self, paths: Paths, settings: dict):
        self.paths, self.cfg = paths, settings.get("browser") or {}
        self._pw = self.pdf_browser = self.context = self.page = self._agent_browser = None

    def __enter__(self) -> "BrowserSession":
        self._pw = sync_playwright().start()
        self.pdf_browser = self._pw.chromium.launch()
        self.context = self._pw.chromium.launch_persistent_context(
            str(self.paths.browser_profile), headless=bool(self.cfg.get("headless")),
            channel=self.cfg.get("channel") or None, slow_mo=self.cfg.get("slow_mo_ms") or 0, viewport=VIEWPORT,
            accept_downloads=False)
        self.context.set_default_timeout(15000)
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        return self

    def fresh_context(self):
        """A new context in a separate visible browser: no cookies, no logins, nothing shared with `page`."""
        if self._agent_browser is None:
            self._agent_browser = self._pw.chromium.launch(headless=False)
        context = self._agent_browser.new_context(viewport=VIEWPORT, accept_downloads=False)
        context.set_default_timeout(15000)
        return context

    def __exit__(self, *exc) -> None:
        for thing in (self.context, self._agent_browser, self.pdf_browser):
            try:
                if thing is not None:
                    thing.close()
            except Exception:
                pass
        if self._pw is not None:
            self._pw.stop()
