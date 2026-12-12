"""Ashby: jobs.ashbyhq.com/<board>/<id>. The form is the posting's /application tab. Yes/No questions are pairs of
buttons rather than inputs; forms.py reads those as 'button_choice' fields."""
from __future__ import annotations

from .base import BaseAdapter


class AshbyAdapter(BaseAdapter):
    name = "ashby"

    def apply_url(self, job) -> str:
        url = job.url.split("?")[0].rstrip("/")
        return url if url.endswith("/application") else url + "/application"
