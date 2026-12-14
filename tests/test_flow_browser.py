"""End to end on the imitation Greenhouse site (acceptance §11): a Greenhouse application goes to review, is approved,
and submits on the next run. Real Chromium and real pdflatex; the models are fakes that record every prompt."""

from __future__ import annotations

import json
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

from assistant.core.notify import Notifier
from assistant.core.services import start
from assistant.plugins.jobs.adapters.greenhouse import GreenhouseAdapter
from assistant.plugins.jobs.config import JobsPaths, init_jobs
from assistant.plugins.jobs.plugin import JobsPlugin
from assistant.plugins.jobs.review_queue import ReviewQueue
from tests.fixtures import PROFILE, RESUME, FakeModels
from tests.helpers import TempDirTestCase, make_home
from tests.sites import ImitationGreenhouse

LABEL_MAP = {
    "First Name": ("profile", "first_name"), "Last Name": ("profile", "last_name"), "Email": ("profile", "email"),
    "Phone": ("profile", "phone"), "LinkedIn Profile": ("profile", "linkedin"),
    "Why do you want to work at Acme?": ("draft", ""),
    "Years of experience with Python": ("bank", "Years of experience with Python"),
    "Are you legally authorized to work in the United States?": ("profile", "work_authorization"),
    "Country": ("profile", "country"), "I have read the privacy notice": ("unknown", ""),
}
DRAFT = "I build reliable data pipelines in Python, and Acme's data platform is the kind of work I do best."


class LocalGreenhouse(GreenhouseAdapter):
    hosts = ("127.0.0.1",)


class FlowTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.site = self.enterContext(ImitationGreenhouse())
        self.browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(self.browser.close)
        self.home = make_home(self.tmp, "plugins: [jobs]\nbrain:\n  model: local/qwen4\nnotify:\n  desktop: false\n")
        self.paths = JobsPaths(self.home.root)
        init_jobs(self.paths)
        self.paths.profile.write_text(PROFILE)
        self.paths.master_tex.write_text(RESUME)
        self.paths.answer_bank.write_text("answers:\n  Years of experience with Python: \"6\"\nby_company: {}\n")
        self.models = FakeModels(self.paths.tailor_prompt.read_text(), LABEL_MAP, DRAFT)
        services = start(self.home, backends={"local": self.models, "openai": self.models},
                         builtin={"jobs": JobsPlugin}, notifier=Notifier(desktop=False))
        self.plugin = services.plugins[0]
        assert isinstance(self.plugin, JobsPlugin)
        self.plugin.adapters = (LocalGreenhouse(),)
        self.plugin.clock = lambda: datetime(2026, 12, 14, 10, 0).astimezone()
        self.plugin.open_page = lambda _settings: self._page()
        self.key = "acme:data-engineer"
        self.paths.latest_matches.write_text(json.dumps([{
            "key": self.key, "company": "Acme", "title": "Data Engineer", "url": self.site.url,
            "location": "Boston, MA",
            "score": 88, "summary": "A strong fit.", "country": "US", "description": "Python and Airflow pipelines.",
        }]))
        self.plugin.history.record(company="Acme", title="Data Engineer", url=self.site.url, status="queued")

    @contextmanager
    def _page(self) -> Iterator[Page]:
        page = self.browser.new_page()
        try:
            yield page
        finally:
            page.close()

    def test_an_application_goes_to_review_is_approved_and_submits_on_the_next_run(self) -> None:
        first = self.plugin.run_once(limit=5, search=False)
        self.assertEqual(first.say, "Done: 1 waiting for your review.")
        self.assertEqual(self.site.posts, [], "nothing may be submitted before approval")
        queue = ReviewQueue(self.paths.queue, history=self.plugin.history)
        (item,) = queue.items("waiting")
        tiers = {fill["label"]: (fill["tier"], fill["source"]) for fill in item.fills}
        self.assertEqual(tiers["First Name"], ("data", "profile:first_name"))
        self.assertEqual(tiers["Years of experience with Python"], ("data", "bank:Years of experience with Python"))
        self.assertEqual(tiers["Are you legally authorized to work in the United States?"],
                         ("data", "profile:work_authorization.US"))
        self.assertEqual(tiers["Why do you want to work at Acme?"], ("generated", "draft"))
        self.assertEqual(tiers["I have read the privacy notice"], ("always_ask", "consent not recorded"))
        self.assertIn("I have read the privacy notice", " ".join(item.reasons))
        self.assertTrue(item.resume_ok)
        for path in (Path(item.resume_pdf), Path(item.screenshot), queue._path(self.key)):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        privacy_key = next(fill["key"] for fill in item.fills if fill["label"] == "I have read the privacy notice")

        queue.approve(self.key, {privacy_key: True})
        self.assertEqual(self.plugin.history.get(self.key).status, "approved")
        self.assertEqual(self.plugin.history.clean_streak("greenhouse"), 1)

        second = self.plugin.run_once(limit=5, search=False)
        self.assertEqual(second.say, "Done: 1 submitted.")
        ((fields, files),) = self.site.submissions
        self.assertEqual({name: fields[name] for name in ("job_application[first_name]", "job_application[email]",
                                                          "authorized", "country", "privacy")},
                         {"job_application[first_name]": "Jordan",
                          "job_application[email]": "jordan.rivera@example.com",
                          "authorized": "yes", "country": "United States of America", "privacy": "on"})
        self.assertEqual(fields["job_application[answers_attributes][2][text_value]"], "5 to 7 years")
        self.assertEqual(fields["job_application[answers_attributes][1][text_value]"], DRAFT)
        self.assertTrue(files["job_application[resume]"][1].startswith(b"%PDF"))
        self.assertEqual(self.plugin.history.get(self.key).status, "submitted")
        self.assertEqual(queue.get(self.key).status if queue.get(self.key) else "", "applied")
        self.assertEqual(self.plugin.run_once(limit=5, search=False).say, "There was nothing to apply to.")

        shown = "\n".join(self.models.seen)
        self.assertIn("PLACEHOLDERNAME", shown)
        for value in ("Jordan", "Rivera", "jordan.rivera@example.com", "4477", "jordan-rivera-example"):
            with self.subTest(value=value):
                self.assertNotIn(value, shown)

    def test_filling_alone_never_reaches_the_site_and_nothing_is_guessed(self) -> None:
        self.paths.answer_bank.write_text("answers: {}\nby_company: {}\n")
        outcome = self.plugin.run_once(limit=5, search=False)
        self.assertEqual((outcome.say, self.site.posts), ("Done: 1 waiting for your review.", []))
        (item,) = ReviewQueue(self.paths.queue, history=self.plugin.history).items("waiting")
        years = next(fill for fill in item.fills if fill["label"] == "Years of experience with Python")
        self.assertEqual((years["tier"], years["value"]), ("unresolved", None))
        self.assertTrue(any("Years of experience with Python" in reason for reason in item.reasons))
