"""Greenhouse: boards.greenhouse.io and job-boards.greenhouse.io. The form sits on the job page; company career sites
often embed it in an iframe, which the adapter opens directly. Some boards email a security code at submit time,
which BaseAdapter.submit clears through the verification flow."""
from __future__ import annotations

from .base import BaseAdapter


class GreenhouseAdapter(BaseAdapter):
    name = "greenhouse"

    def open(self, page, job) -> None:
        page.goto(job.url, wait_until="domcontentloaded")
        self.settle(page)
        embed = page.locator('iframe#grnhse_iframe, iframe[src*="greenhouse.io/embed"]').first
        if embed.count() and embed.get_attribute("src"):
            page.goto(embed.get_attribute("src"), wait_until="domcontentloaded")
            self.settle(page)
        if not self.has_form(page) and self.click_named(page, self.apply_names):
            self.settle(page)
        if job.verify_company:
            self.check_company(page, job)

    def confirmed(self, page) -> bool:
        return "/confirmation" in page.url or super().confirmed(page)
