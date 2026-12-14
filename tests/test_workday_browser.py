"""End to end on the imitation Workday tenant (acceptance §11): account creation and submission, signing in again
with the saved password, a sign-up that stops when consent isn't recorded, and a wizard step that waits for review."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from playwright.sync_api import Page, sync_playwright

from assistant.core.notify import Notifier
from assistant.core.services import start
from assistant.plugins.jobs.accounts import Accounts
from assistant.plugins.jobs.adapters.workday import WorkdayAdapter
from assistant.plugins.jobs.config import JobsPaths, init_jobs
from assistant.plugins.jobs.plugin import JobsPlugin
from assistant.plugins.jobs.review_queue import ReviewQueue
from tests.fixtures import PROFILE, RESUME, FakeModels
from tests.helpers import TempDirTestCase, make_home
from tests.sites import WORKDAY_JOBS, ImitationWorkday

LABELS = {"First Name": ("profile", "first_name"), "Last Name": ("profile", "last_name"),
          "Phone": ("profile", "phone"),
          "Are you legally authorized to work in the United States?": ("profile", "work_authorization")}
CONSENT = "consents:\n  privacy_notice: true\n"


class LocalWorkday(WorkdayAdapter):
    hosts = ("127.0.0.1",)


class Keychain:
    def __init__(self) -> None:
        self.saved: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.saved.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.saved[(service, username)] = password


class WorkdayTestCase(TempDirTestCase):
    profile = PROFILE + CONSENT
    trusted = True

    def setUp(self) -> None:
        super().setUp()
        self.site = self.enterContext(ImitationWorkday())
        self.browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(self.browser.close)
        self.context = self.browser.new_context()
        self.home = make_home(self.tmp, "plugins: [jobs]\nbrain:\n  model: local/qwen4\nnotify:\n  desktop: false\n")
        self.paths = JobsPaths(self.home.root)
        init_jobs(self.paths)
        self.paths.profile.write_text(self.profile)
        self.paths.master_tex.write_text(RESUME)
        if self.trusted:
            self.paths.settings.write_text("policy:\n  trusted_adapters: [workday]\n")
        self.models = FakeModels(self.paths.tailor_prompt.read_text(), LABELS)
        services = start(self.home, backends={"local": self.models, "openai": self.models},
                         builtin={"jobs": JobsPlugin}, notifier=Notifier(desktop=False))
        self.plugin = services.plugins[0]
        assert isinstance(self.plugin, JobsPlugin)
        self.keychain = Keychain()
        self.plugin.accounts = Accounts(self.keychain)
        self.plugin.code_sources = lambda _settings, _page: [lambda _since: self.site.latest_code()]
        self.plugin.adapters = (LocalWorkday(),)
        self.plugin.clock = lambda: datetime(2026, 12, 14, 10, 0).astimezone()
        self.plugin.open_page = lambda _settings: self._page()
        matches = [{"key": f"acme:{title.lower().replace(' ', '-')}", "company": "Acme", "title": title,
                    "url": self.site.url(job), "location": "Boston, MA", "score": 90, "summary": "", "country": "US",
                    "description": "Python and Airflow."} for job, title in WORKDAY_JOBS.items()]
        self.paths.latest_matches.write_text(json.dumps(matches))
        for match in matches:
            self.plugin.history.record(company="Acme", title=match["title"], url=match["url"], status="queued")

    @contextmanager
    def _page(self) -> Iterator[Page]:
        page = self.context.new_page()
        try:
            yield page
        finally:
            page.close()


class AccountTests(WorkdayTestCase):
    def test_an_account_is_created_with_a_code_and_the_application_submitted(self) -> None:
        reply = self.plugin.run_once(limit=1, only="acme:data-engineer", search=False)
        self.assertEqual(reply.say, "Done: 1 submitted.", reply.show)
        ((service, account), password), = self.keychain.saved.items()
        self.assertEqual((service, account, len(password)), ("jobagent:127.0.0.1", "jordan.rivera@example.com", 20))
        self.assertEqual((self.site.accounts, self.site.created), ({"jordan.rivera@example.com": password}, 1))
        (submission,) = self.site.submissions
        self.assertEqual({k: submission["fields"][k] for k in ("firstName", "lastName", "authorized")},
                         {"firstName": "Jordan", "lastName": "Rivera", "authorized": "Yes"})
        self.assertTrue(submission["fields"]["file:resume"][1].startswith(b"%PDF"))
        shown = "\n".join(self.models.seen)
        for secret in (password, self.site.latest_code() or "?"):
            self.assertNotIn(secret, shown)

        self.context.clear_cookies()
        again = self.plugin.run_once(limit=1, only="acme:analytics-engineer", search=False)
        self.assertEqual(again.say, "Done: 1 submitted.", again.show)
        self.assertEqual((self.site.created, self.site.sign_ins, len(self.site.submissions)), (1, 1, 2))


class NoConsentTests(WorkdayTestCase):
    profile = PROFILE

    def test_a_sign_up_stops_when_consent_isnt_recorded(self) -> None:
        reply = self.plugin.run_once(limit=1, only="acme:data-engineer", search=False)
        self.assertEqual(reply.say, "Done: 1 failed.")
        self.assertIn("consents.privacy_notice: true", reply.show)
        self.assertEqual((self.site.accounts, self.keychain.saved, self.site.submissions), ({}, {}, []))
        self.assertEqual(self.plugin.history.get("acme:data-engineer").status, "queued")


class StepReviewTests(WorkdayTestCase):
    profile = PROFILE.replace("work_authorization:\n  US: \"Yes\"\n", "") + CONSENT
    trusted = False

    def test_a_step_with_a_missing_answer_waits_for_review_then_finishes_after_approval(self) -> None:
        first = self.plugin.run_once(limit=1, only="acme:data-engineer", search=False)
        self.assertEqual(first.say, "Done: 1 waiting for your review.")
        queue = ReviewQueue(self.paths.queue, history=self.plugin.history)
        (item,) = queue.items("waiting")
        self.assertTrue(any("more steps" in reason for reason in item.reasons))
        authorized = next(f for f in item.fills if f["label"].startswith("Are you legally authorized"))
        self.assertEqual(authorized["tier"], "unresolved")
        self.assertEqual(self.site.submissions, [])
        queue.approve(item.key, {authorized["key"]: "Yes"})
        second = self.plugin.run_once(limit=1, only="acme:data-engineer", search=False)
        self.assertEqual(second.say, "Done: 1 submitted.", second.show)
        self.assertEqual(self.site.submissions[0]["fields"]["authorized"], "Yes")
