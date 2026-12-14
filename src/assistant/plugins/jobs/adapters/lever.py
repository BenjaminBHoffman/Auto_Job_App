"""The Lever adapter (FR-G15).

Lever hosts application forms at ``jobs.lever.co/<company>/<id>/apply``. After a successful submission Lever shows its
own confirmation page, unless the company sends applicants to its own success page instead; then no confirmation is
recognized, and the job goes to the owner rather than counting as submitted.
"""

from __future__ import annotations

from playwright.sync_api import Page

from .base import Adapter


class LeverAdapter(Adapter):
    name = "lever"
    hosts = ("jobs.lever.co", "jobs.eu.lever.co")
    form = "#application-form, form[action*='apply'], form"
    submit_button = "#btn-submit, button[type=submit]"
    confirmations = ("Application submitted", "Thank you for applying", "Thanks for applying")
    confirmation_urls = (r"/thanks(?:[/?#]|$)",)

    def open(self, page: Page, url: str) -> None:
        trimmed = url.split("?")[0].rstrip("/")
        super().open(page, trimmed if trimmed.endswith("/apply") else f"{trimmed}/apply")
