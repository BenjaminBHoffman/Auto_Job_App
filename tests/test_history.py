"""The job applier's history: keys, URLs, statuses, gate counts, events, and imports (FR-G2, FR-G9, FR-G12)."""

from __future__ import annotations

import stat
import unittest
from datetime import UTC, datetime, timedelta

from assistant.core.actionlog import ActionLog
from assistant.plugins.jobs.gating import Counts
from assistant.plugins.jobs.history import History, job_key, normalize_company, normalize_url
from tests.helpers import TempDirTestCase


class NormalizingTests(unittest.TestCase):
    def test_urls_lose_www_tracking_apply_pages_and_trailing_slashes(self) -> None:
        cases = {
            "https://www.boards.greenhouse.io/acme/jobs/4012345/apply?gh_src=abc&utm_source=x&gh_jid=7#top":
                "https://boards.greenhouse.io/acme/jobs/4012345?gh_jid=7",
            "https://jobs.lever.co/acme/3f2b8c1e-9a4d-4e7f-b2c1-8d9e0f1a2b3c/application/":
                "https://jobs.lever.co/acme/3f2b8c1e-9a4d-4e7f-b2c1-8d9e0f1a2b3c",
            "HTTPS://Jobs.Example.com/role/?ref=feed&b=2&a=1": "https://jobs.example.com/role?a=1&b=2",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(normalize_url(url), expected)

    def test_keys_come_from_the_normalized_company_and_title(self) -> None:
        self.assertEqual(job_key("Globex, Inc.", "Senior Data Engineer"), "globex:senior-data-engineer")
        self.assertEqual(job_key("GLOBEX LLC", "senior data engineer"), "globex:senior-data-engineer")
        self.assertEqual(normalize_company("Société Générale S.A."), "societe generale s a")


class HistoryTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.now = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
        self.log = ActionLog(self.tmp / "actions.jsonl")
        self.history = History(self.tmp / "data" / "jobs" / "agent.db", log=self.log, clock=lambda: self.now)

    def submit(self, company: str, title: str, *, auto: bool = True) -> None:
        self.history.record(company=company, title=title, url=f"https://example.com/{title}", adapter="greenhouse",
                            status="submitted", auto=auto)

    def test_applied_or_skipped_jobs_are_recognized_by_key_or_url(self) -> None:
        self.history.record(company="Globex", title="Data Engineer", url="https://www.example.com/j/1?utm_source=a",
                            status="submitted")
        self.history.record(company="Initech", title="Analyst", status="skipped")
        self.history.record(company="Hooli", title="Engineer", status="queued")
        self.assertTrue(self.history.already_handled(company="Globex Inc", title="data engineer"))
        self.assertTrue(self.history.already_handled(company="Other", title="Other", url="https://example.com/j/1/"))
        self.assertTrue(self.history.already_handled(company="Initech", title="Analyst"))
        self.assertFalse(self.history.already_handled(company="Hooli", title="Engineer"))

    def test_an_applied_job_never_goes_back_to_the_queue(self) -> None:
        self.submit("Globex", "Data Engineer")
        again = self.history.record(company="Globex", title="Data Engineer", status="queued")
        self.assertEqual(again.status, "submitted")
        self.assertEqual(self.history.set_status(again.job_key, "interview").status, "interview")
        with self.assertRaises(ValueError):
            self.history.record(company="Globex", title="Data Engineer", status="hired")

    def test_todays_automatic_submissions_count_by_when_they_were_submitted(self) -> None:
        self.now -= timedelta(days=1)
        self.submit("Globex", "Yesterday Role")
        self.now += timedelta(days=1)
        self.history.set_status(job_key("Globex", "Yesterday Role"), "interview")
        self.submit("Initech", "Today Role")
        self.submit("Hooli", "Manual Role", auto=False)
        self.assertEqual(self.history.submitted_today(), 1)
        self.assertEqual(self.history.submitted_today(auto_only=False), 2)

    def test_applications_to_a_company_count_over_thirty_days(self) -> None:
        self.now -= timedelta(days=31)
        self.submit("Globex", "Old Role")
        self.now += timedelta(days=31)
        self.submit("Globex, Inc.", "Role A")
        self.submit("GLOBEX", "Role B", auto=False)
        self.assertEqual(self.history.company_recent("Globex"), 2)

    def test_trust_counts_clean_approvals_since_the_last_edited_one(self) -> None:
        for clean in (True, True, False, True, True, True):
            self.history.record_review("greenhouse", clean=clean)
        self.history.record_review("workday", clean=True)
        self.assertEqual(self.history.clean_streak("greenhouse"), 3)
        self.submit("Globex", "Role")
        self.assertEqual(self.history.counts(company="Globex", adapter="greenhouse"), Counts(1, 1, 3))

    def test_each_inbox_event_is_recorded_once(self) -> None:
        self.assertTrue(self.history.record_event("msg-1", "interview", "Globex", "Data Engineer", "Thursday 2 pm"))
        self.assertFalse(self.history.record_event("msg-1", "interview", "Globex", "Data Engineer"))
        self.assertEqual([(e.ref, e.kind) for e in self.history.events()], [("msg-1", "interview")])

    def test_applications_made_elsewhere_import_from_csv_and_stay_applied(self) -> None:
        recorded, skipped = self.history.import_csv(
            "Company,Title,URL\nGlobex,Data Engineer,https://example.com/a\n,Missing Company,\nInitech,Analyst,\n")
        self.assertEqual((recorded, skipped), (2, 1))
        self.assertTrue(self.history.already_handled(company="Globex", title="Data Engineer"))
        self.assertEqual(self.history.record(company="Initech", title="Analyst", status="queued").status, "submitted")

    def test_the_database_is_private_and_changes_are_logged_by_key(self) -> None:
        self.submit("Globex", "Data Engineer")
        self.assertEqual(stat.S_IMODE(self.history.path.stat().st_mode), 0o600)
        self.assertEqual([r.details for r in self.log.read()],
                         [{"job": "globex:data-engineer", "status": "submitted"}])
