"""Lever: jobs.lever.co/<company>/<id>. The application form lives at .../apply, and a successful submission lands
on .../thanks. Lever asks for one "Full name" field, which maps to identity.full_name."""
from __future__ import annotations

from .base import BaseAdapter


class LeverAdapter(BaseAdapter):
    name = "lever"

    def apply_url(self, job) -> str:
        url = job.url.split("?")[0].rstrip("/")
        return url if url.endswith("/apply") else url + "/apply"

    def confirmed(self, page) -> bool:
        return page.url.split("?")[0].rstrip("/").endswith("/thanks") or super().confirmed(page)
