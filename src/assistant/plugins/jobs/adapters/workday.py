"""The Workday adapter (FR-G15, FR-G8, FR-G7).

Workday applications run "Apply", then "Apply Manually", then a sign-in or a new account, then a wizard of steps
whose last button reads "Submit". Elements are found by Workday's ``data-automation-id`` attributes, which need
checking against a live tenant before the adapter is trusted (it starts untrusted, like every adapter).

Guarantees:
- An account is signed into with the saved Keychain password; a new one is created only when the profile records
  ``consents.privacy_notice: true`` (otherwise ``SignupBlocked``, and nothing is sent to the site). Its password is
  generated and saved first, so it's never lost.
- A verification code is read from the owner's sources after the moment it was requested, and never reaches a model.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from playwright.sync_api import Page

from ..accounts import may_create_workday_account
from .base import Adapter, AdapterError, SignupBlocked

NEXT = "[data-automation-id='bottom-navigation-next-button']"


def _id(name: str) -> str:
    return f"[data-automation-id='{name}']"


class WorkdayAdapter(Adapter):
    name = "workday"
    hosts = ("myworkdayjobs.com", "myworkday.com")
    form = "form[data-automation-id='applyFlowPage']"
    submit_button = NEXT
    confirmations = ("Application Submitted", "Thank you for applying", "Your application has been submitted")
    error_messages = "[data-automation-id='errorMessage'], [role=alert]"
    multi_step = True

    def open(self, page: Page, url: str) -> None:
        page.goto(url, wait_until="domcontentloaded")
        for step in ("adventureButton", "applyManually"):
            target = page.locator(_id(step))
            if target.count():
                target.first.click()
                page.wait_for_load_state("domcontentloaded")
        if page.locator(f"{_id('createAccountSubmitButton')}, {_id('signInSubmitButton')}").count():
            self._account(page)
        page.locator(self.form).first.wait_for()

    def is_last_step(self, page: Page) -> bool:
        return "submit" in page.locator(NEXT).first.inner_text().casefold()

    def next_step(self, page: Page) -> list[str]:
        with page.expect_navigation():
            page.locator(NEXT).first.click()
        return [text.strip() for text in page.locator(self.error_messages).all_inner_texts() if text.strip()]

    def _account(self, page: Page) -> None:
        applicant = self.applicant
        if applicant is None or not applicant.email:
            raise AdapterError("Workday needs an account; sign in once with `assistant jobs login URL`.")
        site = urlsplit(page.url).hostname or ""
        saved = applicant.accounts.password(site, applicant.email)
        if saved:
            if not page.locator(_id("signInSubmitButton")).count():
                page.locator(_id("signInLink")).first.click()
                page.wait_for_load_state("domcontentloaded")
            page.fill(_id("email"), applicant.email)
            page.fill(_id("password"), saved)
            with page.expect_navigation():
                page.locator(_id("signInSubmitButton")).first.click()
            return
        if not may_create_workday_account(applicant.profile):
            raise SignupBlocked("Creating a Workday account needs your consent: set consents.privacy_notice: true "
                                "in profile.yaml, or sign in yourself with `assistant jobs login URL`.")
        password = applicant.accounts.password(site, applicant.email, create=True)
        requested = applicant.clock()
        page.fill(_id("email"), applicant.email)
        page.fill(_id("password"), password)
        page.fill(_id("verifyPassword"), password)
        page.check(_id("createAccountCheckbox"))
        with page.expect_navigation():
            page.locator(_id("createAccountSubmitButton")).first.click()
        if page.locator(_id("verificationCode")).count():
            code = applicant.wait_for_code(requested)
            if not code:
                raise AdapterError("Workday's verification code didn't arrive; check the code sources in settings.")
            page.fill(_id("verificationCode"), code)
            with page.expect_navigation():
                page.locator(_id("verifyButton")).first.click()
