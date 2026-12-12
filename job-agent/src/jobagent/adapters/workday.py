"""Workday: <tenant>.wd<N>.myworkdayjobs.com. The hardest ATS here, so it starts untrusted and earns auto-submit
through clean reviews like any other adapter.

Flow: the job page's Apply button, then "Apply Manually", then sign in, or create an account (a unique password in
your keychain; Workday then emails a verification link, which codes.py opens). Then a wizard of pages, each ending in
"Save and Continue", until the Review page's "Submit". Buttons are found by data-automation-id first and by their
visible names second, because tenants differ.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

from .. import accounts
from .base import BaseAdapter, NeedsHuman

SELECTORS = {
    "apply": '[data-automation-id="adventureButton"]',
    "apply_manually": '[data-automation-id="applyManually"]',
    "email": 'input[data-automation-id="email"]',
    "password": 'input[data-automation-id="password"]',
    "verify_password": 'input[data-automation-id="verifyPassword"]',
    "sign_in": '[data-automation-id="signInSubmitButton"]',
    "sign_in_link": '[data-automation-id="signInLink"]',
    "create_link": '[data-automation-id="createAccountLink"]',
    "create_checkbox": '[data-automation-id="createAccountCheckbox"]',
    "create_submit": '[data-automation-id="createAccountSubmitButton"]',
    "next": '[data-automation-id="bottom-navigation-next-button"]',
}


class WorkdayAdapter(BaseAdapter):
    name = "workday"
    submit_names = (r"submit",)

    def _find(self, page, key: str, names: tuple[str, ...] = ()):
        loc = page.locator(SELECTORS[key])
        for i in range(loc.count()):
            if loc.nth(i).is_visible():
                return loc.nth(i)
        return self.button(page, names) if names else None

    def _click(self, page, key: str, names: tuple[str, ...] = ()) -> bool:
        target = self._find(page, key, names)
        if target is None:
            return False
        target.click(force=True)       # Workday lays a click-filter element over its buttons
        self.settle(page)
        return True

    def open(self, page, job) -> None:
        page.goto(job.url, wait_until="domcontentloaded")
        self.settle(page)
        self._click(page, "apply", (r"apply",))
        self._click(page, "apply_manually", (r"apply manually",))
        self._sign_in_or_register(page)
        if job.verify_company:
            self.check_company(page, job)

    def _sign_in_or_register(self, page) -> None:
        if self._find(page, "email") is None and self._find(page, "create_link", (r"create account",)) is None:
            return                                                # already signed in on this tenant
        site, email = urlparse(page.url).hostname or "", self.profile["contact"]["email"]
        if accounts.has_account(site, email):
            if self._find(page, "email") is None:
                self._click(page, "sign_in_link", (r"sign in",))
            self._find(page, "email").fill(email)
            self._find(page, "password").fill(accounts.password_for(site, email))
            self._click(page, "sign_in", (r"sign in",))
            if self._find(page, "password") is not None and self.page_errors(page):
                raise NeedsHuman(f"Workday sign-in failed on {site}: {self.page_errors(page)}. Sign in yourself once "
                                 f"with `jobagent login https://{site}`")
            return
        if (self.profile.get("consents") or {}).get("privacy_notice") is not True:
            raise NeedsHuman("creating a Workday account means accepting its terms; set consents.privacy_notice "
                             "to true in config/profile.yaml if you're happy for the agent to do that")
        self._click(page, "create_link", (r"create account",))
        self._find(page, "email").fill(email)
        password = accounts.password_for(site, email, create=True)
        self._find(page, "password").fill(password)
        if (confirm := self._find(page, "verify_password")) is not None:
            confirm.fill(password)
        if (checkbox := self._find(page, "create_checkbox")) is not None:
            checkbox.check(force=True)
        if not self._click(page, "create_submit", (r"create account",)):
            raise NeedsHuman(f"couldn't find Workday's Create Account button on {site}")

    def _next_button(self, page):
        return self._find(page, "next")

    def on_last_page(self, page) -> bool:
        target = self._next_button(page)
        if target is not None:
            return re.fullmatch(r"\s*submit\s*", target.inner_text(), re.I) is not None
        return super().on_last_page(page)

    def next_page(self, page) -> None:
        target = self._next_button(page)
        if target is None:
            return super().next_page(page)
        self._advance(page, lambda: target.click(force=True))

    def click_submit(self, page) -> bool:
        target = self._next_button(page)
        if target is not None and re.fullmatch(r"\s*submit\s*", target.inner_text(), re.I):
            target.click(force=True)
            return True
        return super().click_submit(page)
