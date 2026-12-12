"""What every ATS adapter does: open the form, move between pages, and submit only when a confirmation is seen.

Field-level work (reading, mapping, filling) is shared and lives in forms.py; adapters handle navigation, accounts,
and each ATS's quirks. Every failure raises an AdapterError whose message tells you, in the review queue, what to do.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Callable

from .. import forms

log = logging.getLogger(__name__)

CONFIRMATION = re.compile(
    r"thank(s| you) for (applying|your application|your interest)|application (has been |was )?"
    r"(submitted|received|complete)|we('ve| have) received your application|successfully (submitted|applied)|"
    r"your application is (in|on its way)", re.I)
ERROR_SELECTORS = ('[role="alert"]', '[aria-live="assertive"]', ".error", ".errors", '[class*="error" i]')


class AdapterError(Exception):
    """The adapter can't continue. The job goes to your review queue with this message."""


class NeedsHuman(AdapterError):
    """Something only you can provide or decide, such as a consent or a failed sign-in."""


class Stuck(AdapterError):
    """The page didn't advance, usually because it wants input the agent couldn't give."""


class BaseAdapter:
    name = "generic"
    apply_names: tuple[str, ...] = (r"apply( now| for this (job|position|role))?", r"i'?m interested")
    next_names: tuple[str, ...] = (r"save and continue", r"next", r"continue")
    submit_names: tuple[str, ...] = (r"submit( your| my)? application", r"submit", r"send( my)? application")
    confirm_url = re.compile(r"confirm|thank|success|submitted", re.I)

    def __init__(self, profile: dict, settings: dict):
        self.profile, self.settings = profile, settings

    # ---- opening ----
    def apply_url(self, job) -> str:
        return job.url

    def open(self, page, job) -> None:
        page.goto(self.apply_url(job), wait_until="domcontentloaded")
        self.settle(page)
        if not self.has_form(page) and self.click_named(page, self.apply_names):
            self.settle(page)
        if job.verify_company:
            self.check_company(page, job)

    def settle(self, page, extra_ms: int = 800) -> None:
        try:
            page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            pass
        page.wait_for_timeout(extra_ms)

    def has_form(self, page) -> bool:
        return page.locator("form input:visible, form textarea:visible, form select:visible").count() > 0

    def check_company(self, page, job) -> None:
        """When the board was guessed from a company name, make sure the page really is that company's."""
        name = re.sub(r"[^a-z0-9]+", " ", job.company.lower()).strip()
        body = re.sub(r"[^a-z0-9]+", " ", (page.title() + " " + page.locator("body").inner_text()[:20000]).lower())
        if name and name not in body:
            raise AdapterError(f"this {self.name} board doesn't mention {job.company}; it may be a different "
                               "company with the same name, so the agent didn't apply")

    # ---- buttons ----
    def button(self, page, patterns: tuple[str, ...]):
        """The first visible button whose whole name matches one of the patterns, in pattern order."""
        for pattern in patterns:
            name = re.compile(rf"^\s*{pattern}\s*$", re.I)
            for role in ("button", "link"):
                loc = page.get_by_role(role, name=name)
                for i in range(loc.count()):
                    if loc.nth(i).is_visible():
                        return loc.nth(i)
            inputs = page.locator('input[type="submit"]:visible, input[type="button"]:visible')
            for i in range(inputs.count()):
                if name.match(inputs.nth(i).get_attribute("value") or ""):
                    return inputs.nth(i)
        return None

    def click_named(self, page, patterns: tuple[str, ...]) -> bool:
        target = self.button(page, patterns)
        if target is None:
            return False
        target.click()
        return True

    # ---- pages ----
    def on_last_page(self, page) -> bool:
        return self.button(page, self.submit_names) is not None

    def signature(self, page) -> str:
        heading = page.locator("h1:visible, h2:visible, h3:visible").first
        heading_text = heading.inner_text() if heading.count() else ""
        fields = page.locator("input:visible, select:visible, textarea:visible").count()
        return f"{page.url}|{heading_text}|{fields}"

    def page_errors(self, page) -> str:
        messages = []
        for selector in ERROR_SELECTORS:
            for text in page.locator(f"{selector}:visible").all_inner_texts()[:3]:
                text = " ".join(text.split())
                if text and text not in messages:
                    messages.append(text[:200])
        return "; ".join(messages[:3])

    def next_page(self, page) -> None:
        target = self.button(page, self.next_names)
        if target is None:
            raise Stuck("couldn't find a Next or Continue button")
        self._advance(page, target.click)

    def _advance(self, page, click: Callable[[], None]) -> None:
        before = self.signature(page)
        click()
        self.settle(page)
        for _ in range(4):
            if self.signature(page) != before:
                return
            page.wait_for_timeout(1500)
        errors = self.page_errors(page)
        raise Stuck(f"the page didn't move on: {errors}" if errors else "the page didn't move on after Next")

    # ---- submitting ----
    def confirmed(self, page) -> bool:
        try:
            text = page.locator("body").inner_text(timeout=3000)[:8000]
        except Exception:
            text = ""
        return bool(CONFIRMATION.search(text) or self.confirm_url.search(page.url))

    def click_submit(self, page) -> bool:
        return self.click_named(page, self.submit_names)

    def submit(self, page, clear_blocker: Callable[[object], bool]) -> bool:
        """Click submit, clear anything that pops up (a CAPTCHA, an emailed security code), and return True only
        once a confirmation is on screen."""
        if not self.click_submit(page):
            return False
        deadline = time.time() + 45
        while time.time() < deadline:
            page.wait_for_timeout(1500)
            if self.confirmed(page):
                return True
            if forms.detect_blocker(page):
                if not clear_blocker(page):
                    return False
                self.click_submit(page)            # e.g. Greenhouse's security code: enter it, then submit again
                deadline = time.time() + 45
        return self.confirmed(page)
