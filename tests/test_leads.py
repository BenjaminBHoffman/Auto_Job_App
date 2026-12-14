"""Leads from job-alert emails and Hacker News, found on employers' own boards (FR-G1)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from assistant.core.llm import LLM, Completion, Request
from assistant.core.modelref import ModelRef
from assistant.plugins.jobs import leads
from assistant.plugins.jobs.codes import Message
from assistant.plugins.jobs.discovery import FeedError, Watchlist
from assistant.plugins.jobs.latex_tailor import Contact
from tests.helpers import TempDirTestCase

WHO = Contact(name="Jordan Rivera", email="jordan.rivera@example.com", phone="+1 (555) 010-4477")
BOARD = {"jobs": [
    {"title": "Senior Data Engineer, Platform", "location": {"name": "Remote"}, "updated_at": "2026-12-10T10:00:00Z",
     "absolute_url": "https://boards.greenhouse.io/acmerobotics/jobs/77", "content": "Python."},
    {"title": "Account Executive", "location": {"name": "Boston"}, "updated_at": "2026-12-10T10:00:00Z",
     "absolute_url": "https://boards.greenhouse.io/acmerobotics/jobs/78", "content": ""}]}
FEEDS: dict[str, Any] = {
    leads.HN_SEARCH: {"hits": [{"title": "Ask HN: Who wants to be hired? (December 2026)", "objectID": "1"},
                               {"title": "Ask HN: Who is hiring? (December 2026)", "objectID": "42"}]},
    leads.HN_ITEM.format("42"): {"children": [
        {"id": 501, "text": "Acme Robotics | Senior Data Engineer, Platform | Remote | apply on our site"},
        {"id": 502, "text": "Nowhere Inc | Wizard | Mars | email us"}]},
    "https://boards-api.greenhouse.io/v1/boards/acmerobotics/jobs?content=true": BOARD,
}


def fetch(url: str) -> Any:
    if url in FEEDS:
        return FEEDS[url]
    raise FeedError(f"Not found: {url}")


@dataclass
class Extractor:
    prompts: list[str] = field(default_factory=list)
    sees_schema: bool = True

    def complete(self, ref: ModelRef, request: Request) -> Completion:
        prompt = request.messages[0].content
        self.prompts.append(prompt)
        postings = []
        for text in re.split(r"\n\nText \d+:\n", "\n\n" + prompt.split("<data>\n", 1)[1]):
            if "Acme Robotics" in text:
                postings.append({"company": "Acme Robotics", "title": "Senior Data Engineer, Platform",
                                 "location": "Remote", "url": ""})
            if "Wizard" in text:
                postings.append({"company": "Nowhere Inc", "title": "Wizard", "location": "Mars", "url": ""})
            if "linkedin.com/jobs" in text:
                postings.append({"company": "Acme Robotics", "title": "Data Engineer Platform", "location": "",
                                 "url": "https://www.linkedin.com/jobs/view/123"})
        return Completion(json.dumps({"postings": postings}))


class LeadTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.model = Extractor()
        self.watchlist = Watchlist(self.tmp / "watchlist.json")
        self.state = self.tmp / "leads.json"

    def gather(self, *, hacker_news: bool, alerts: list[Message]) -> list[Any]:
        return leads.gather(llm=LLM({"local": self.model}), models="local/qwen4", who=WHO, fetch=fetch,
                            watchlist=self.watchlist, state=self.state, hacker_news=hacker_news, alerts=alerts)

    def test_hacker_news_postings_are_found_on_the_employers_board_and_read_once(self) -> None:
        jobs = self.gather(hacker_news=True, alerts=[])
        self.assertEqual([(job.company, job.title, job.url, job.source) for job in jobs],
                         [("Acme Robotics", "Senior Data Engineer, Platform",
                           "https://boards.greenhouse.io/acmerobotics/jobs/77", "hn")])
        self.assertEqual([board.id for board in self.watchlist.boards()], ["greenhouse:acmerobotics"])
        self.assertEqual(json.loads(self.state.read_text())["hn_seen"], ["501", "502"])
        self.assertEqual(self.gather(hacker_news=True, alerts=[]), [])
        self.assertEqual(len(self.model.prompts), 1)

    def test_alert_emails_count_only_from_alert_senders_and_hide_the_owner(self) -> None:
        when = datetime(2026, 12, 14, tzinfo=UTC)
        alerts = [Message("jobalerts-noreply@linkedin.com", "Jordan, new jobs for you",
                          "Hi Jordan Rivera: Data Engineer Platform at Acme Robotics "
                          "https://www.linkedin.com/jobs/view/123",
                          when),
                  Message("someone@example.com", "Jobs", "linkedin.com/jobs Acme Robotics Wizard", when)]
        jobs = self.gather(hacker_news=False, alerts=alerts)
        self.assertEqual([(job.url, job.source) for job in jobs],
                         [("https://boards.greenhouse.io/acmerobotics/jobs/77", "email")])
        prompt = self.model.prompts[0]
        self.assertNotIn("Jordan", prompt)
        self.assertEqual(prompt.count("Text "), 1)

    def test_board_guesses_come_from_the_link_or_the_company_name(self) -> None:
        linked = leads.candidate_boards(leads.Posting(company="X", title="Y", location="",
                                                      url="https://jobs.lever.co/globex/abc"))
        self.assertEqual([board.id for board in linked], ["lever:globex"])
        named = leads.candidate_boards(leads.Posting(company="Acme Robotics, Inc.", title="Y", location="", url=""))
        self.assertEqual([board.id for board in named][:3],
                         ["greenhouse:acmerobotics", "lever:acmerobotics", "ashby:acmerobotics"])
        self.assertIn("ashby:acme-robotics", [board.id for board in named])
