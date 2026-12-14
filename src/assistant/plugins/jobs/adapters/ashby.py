"""The Ashby adapter (FR-G15).

Ashby hosts application forms at ``jobs.ashbyhq.com/<company>/<id>/application``. Its confirmation wording is matched
loosely and needs checking against a live application, as for every adapter (they all start untrusted, FR-G9).
"""

from __future__ import annotations

from playwright.sync_api import Page

from .base import Adapter


class AshbyAdapter(Adapter):
    name = "ashby"
    hosts = ("jobs.ashbyhq.com",)
    form = "form"
    submit_button = "button[type=submit]"
    confirmations = ("Thanks for applying", "Thank you for applying", "Application submitted", "successfully submitted")

    def open(self, page: Page, url: str) -> None:
        trimmed = url.split("?")[0].rstrip("/")
        super().open(page, trimmed if trimmed.endswith("/application") else f"{trimmed}/application")
