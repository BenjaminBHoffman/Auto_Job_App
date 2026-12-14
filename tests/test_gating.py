"""The submit gate (FR-G9; acceptance: it blocks every condition, and hard reasons stand after approval)."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime, time

from assistant.plugins.jobs.gating import Candidate, Counts, GatePolicy, decide, within_hours

POLICY = GatePolicy(active_hours=(time(8, 0), time(20, 0)))
READY = Candidate(company="Globex", adapter="greenhouse", fit=92, resume_check_passed=True)
COUNTS = Counts(submitted_today=0, company_recent=0, clean_approvals=5)
NOON = datetime(2026, 12, 14, 12, 0)
SOFT = {
    "low_fit": (replace(READY, fit=79), COUNTS, NOON),
    "drafts_unreviewed": (replace(READY, drafts=2), COUNTS, NOON),
    "untrusted_adapter": (READY, replace(COUNTS, clean_approvals=4), NOON),
}
HARD = {
    "required_unknown": (replace(READY, required_unknown=("Desired salary",)), COUNTS, NOON),
    "always_ask": (replace(READY, always_ask_unanswered=("Government ID",)), COUNTS, NOON),
    "resume_check": (replace(READY, resume_check_passed=False), COUNTS, NOON),
    "daily_cap": (READY, replace(COUNTS, submitted_today=15), NOON),
    "company_cap": (READY, replace(COUNTS, company_recent=2), NOON),
    "outside_hours": (READY, COUNTS, datetime(2026, 12, 14, 20, 0)),
}


class GateTests(unittest.TestCase):
    def test_a_job_meeting_every_condition_is_submitted(self) -> None:
        decision = decide(READY, POLICY, COUNTS, NOON)
        self.assertEqual((decision.submit, decision.reasons, decision.summary()), (True, (), "Ready to submit."))

    def test_each_condition_alone_blocks(self) -> None:
        for code, (candidate, counts, now) in {**SOFT, **HARD}.items():
            with self.subTest(code=code):
                decision = decide(candidate, POLICY, counts, now)
                self.assertFalse(decision.submit)
                self.assertEqual([reason.code for reason in decision.reasons], [code])

    def test_just_inside_every_boundary_passes(self) -> None:
        for candidate, counts, now in ((replace(READY, fit=80), COUNTS, NOON),
                                       (READY, replace(COUNTS, submitted_today=14, company_recent=1), NOON),
                                       (READY, COUNTS, datetime(2026, 12, 14, 8, 0)),
                                       (READY, COUNTS, datetime(2026, 12, 14, 19, 59))):
            with self.subTest(candidate=candidate.fit, counts=counts, now=now):
                self.assertTrue(decide(candidate, POLICY, counts, now).submit)

    def test_trusted_adapters_and_free_text_settings(self) -> None:
        listed = replace(POLICY, trusted_adapters=frozenset({"greenhouse"}))
        self.assertTrue(decide(READY, listed, replace(COUNTS, clean_approvals=0), NOON).submit)
        free_text = replace(POLICY, auto_free_text=True)
        self.assertTrue(decide(replace(READY, drafts=3), free_text, COUNTS, NOON).submit)
        self.assertTrue(decide(replace(READY, drafts=3, drafts_reviewed=True), POLICY, COUNTS, NOON).submit)

    def test_approval_clears_judgment_calls(self) -> None:
        judged = replace(READY, fit=65, drafts=2, approved=True)
        self.assertTrue(decide(judged, POLICY, replace(COUNTS, clean_approvals=0), NOON).submit)

    def test_hard_reasons_stand_after_approval(self) -> None:
        for code, (candidate, counts, now) in HARD.items():
            with self.subTest(code=code):
                decision = decide(replace(candidate, approved=True), POLICY, counts, now)
                self.assertFalse(decision.submit)
                self.assertEqual([(reason.code, reason.hard) for reason in decision.reasons], [(code, True)])

    def test_windows_past_midnight_and_all_day(self) -> None:
        night = (time(22, 0), time(6, 0))
        for moment, inside in ((time(23, 0), True), (time(5, 59), True), (time(6, 0), False), (time(12, 0), False)):
            with self.subTest(moment=moment):
                self.assertEqual(within_hours(moment, night), inside)
        self.assertTrue(within_hours(time(3, 0), (time(0, 0), time(0, 0))))

    def test_the_summary_lists_every_reason(self) -> None:
        decision = decide(replace(READY, fit=70, resume_check_passed=False), POLICY, COUNTS, NOON)
        self.assertEqual(decision.summary(), "Fit is 70, below 80 for automatic submission. "
                                             "The tailored resume didn't pass its text check.")
