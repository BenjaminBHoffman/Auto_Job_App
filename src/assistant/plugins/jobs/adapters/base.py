"""What every site adapter does (FR-G15): open the form, read it, fill it, submit it, and confirm it.

Why: each applicant tracking system lays its forms out differently, but the steps are the same, and the rules that
protect the owner must hold on every site. They live here, once.

Guarantees:
- Filling never submits. ``fill`` enters the answers and attaches the resume, and returns every problem: an answer no
  option fits, an answer for a field the form doesn't have, and every required field left without an answer.
- A submission counts only when the confirmation page is seen. ``submit`` waits for the site's confirmation wording
  (or its confirmation address),
  or for the form's error messages, and otherwise reports that no confirmation appeared, which isn't a submission.
- Problems name fields, never answers, so they can be logged and shown safely.

Security assumptions: answers come from the owner's data, filled by code on the Mac; no model sees them (NFR-1.1). The
page is untrusted: only its fields are read, and nothing on it is followed as an instruction.
"""

from __future__ import annotations

import re
import time
from abc import ABC
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

from ..forms import Field, FillError, fill_field, read_fields

_RESUME = re.compile(r"\b(?:resume|résumé|cv)\b", re.IGNORECASE)


class AdapterError(RuntimeError):
    """The site couldn't be worked through; the message says why, in plain words."""


class SignupBlocked(AdapterError):
    """Creating an account would need a consent the owner hasn't recorded."""


@dataclass(frozen=True)
class Applicant:
    """What an adapter that signs in needs: the owner's email and profile, their Keychain, and a way to wait for a
    verification code sent after a given time."""

    email: str
    profile: Mapping[str, Any]
    accounts: Any
    wait_for_code: Callable[[datetime], str | None]
    clock: Callable[[], datetime]


@dataclass(frozen=True)
class Submission:
    confirmed: bool
    errors: tuple[str, ...] = ()
    url: str = ""


class Adapter(ABC):
    name: ClassVar[str]
    hosts: ClassVar[tuple[str, ...]]
    form: ClassVar[str] = "form"
    submit_button: ClassVar[str] = "button[type=submit]"
    confirmations: ClassVar[tuple[str, ...]] = ()
    confirmation_urls: ClassVar[tuple[str, ...]] = ()
    error_messages: ClassVar[str] = "[role=alert], .error, .field-error"
    multi_step: ClassVar[bool] = False
    applicant: Applicant | None = None

    def prepare(self, applicant: Applicant) -> None:
        """Called before ``open`` for each job; adapters that sign in keep what they need."""
        self.applicant = applicant

    def is_last_step(self, page: Page) -> bool:
        """Whether the page shows the form's last step (always, for single-page forms)."""
        return True

    def next_step(self, page: Page) -> list[str]:
        """Move a multi-step form on; returns the errors the site showed, if any."""
        return []

    def matches(self, url: str) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        return any(host == known or host.endswith(f".{known}") for known in self.hosts)

    def open(self, page: Page, url: str) -> None:
        page.goto(url, wait_until="domcontentloaded")
        page.locator(self.form).first.wait_for()

    def fields(self, page: Page) -> list[Field]:
        return read_fields(page, self.form)

    def fill(self, page: Page, answers: Mapping[str, str | bool], resume: Path) -> list[str]:
        """Enter ``answers`` (by field key) and attach ``resume``; returns every problem found. Never submits."""
        fields = {field.key: field for field in self.fields(page)}
        problems: list[str] = []
        uploads = (field for field in fields.values() if field.kind == "file" and _RESUME.search(field.label))
        resume_field = next(uploads, None)
        if resume_field is None:
            if not self.multi_step:
                problems.append("The form has no resume upload this adapter recognizes.")
        else:
            fill_field(page, resume_field, resume)
        for key, value in answers.items():
            field = fields.get(key)
            if field is None:
                problems.append(f"The form has no field {key}.")
                continue
            try:
                fill_field(page, field, value)
            except FillError as exc:
                problems.append(str(exc))
        for field in fields.values():
            if field.required and field is not resume_field and field.key not in answers:
                problems.append(f"\"{field.label}\" is required and has no answer yet.")
        return problems

    def submit(self, page: Page, *, timeout: float = 15) -> Submission:
        """Press the form's submit button, then wait for the confirmation page or the form's errors."""
        page.locator(self.submit_button).first.click()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                body = page.inner_text("body", timeout=2000).casefold()
                errors = tuple(text.strip() for text in page.locator(self.error_messages).all_inner_texts()
                               if text.strip())
            except PlaywrightError:
                page.wait_for_timeout(200)
                continue
            if any(marker.casefold() in body for marker in self.confirmations) or any(
                    re.search(pattern, page.url) for pattern in self.confirmation_urls):
                return Submission(True, (), page.url)
            if errors:
                return Submission(False, errors, page.url)
            page.wait_for_timeout(250)
        return Submission(False, ("No confirmation page appeared, so this doesn't count as submitted.",), page.url)

    def screenshot(self, page: Page) -> bytes:
        """The whole filled form, for the review screen."""
        return page.screenshot(full_page=True)
