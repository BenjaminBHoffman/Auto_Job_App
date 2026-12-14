"""Goals: plain-language dates, targets, metrics, and progress (FR-E2; acceptance: goals parse dates and count)."""

from __future__ import annotations

import unittest
from datetime import UTC, date, datetime

from assistant.core.actionlog import ActionLog
from assistant.core.goals import GoalError, Goals, Progress, find_due, infer_metric, parse_due, target_in
from assistant.core.plugin import Metric
from tests.helpers import TempDirTestCase

TODAY = date(2026, 12, 13)


def _metric(name: str, description: str, count: int = 0) -> Metric:
    return Metric(name, description, lambda _since: count)


METRICS = [
    _metric("interviews", "interview requests from employers", 2),
    _metric("applications", "applications submitted"),
    _metric("offers", "job offers received"),
]


class DueDateTests(unittest.TestCase):
    def test_plain_language_dates(self) -> None:
        cases = {
            "February": date(2027, 2, 28), "by February": date(2027, 2, 28), "end of March": date(2027, 3, 31),
            "March 15": date(2027, 3, 15), "march 15th": date(2027, 3, 15), "15 March": date(2027, 3, 15),
            "December 20": date(2026, 12, 20), "December 1": date(2027, 12, 1), "in 3 weeks": date(2027, 1, 3),
            "in three weeks": date(2027, 1, 3), "in 10 days": date(2026, 12, 23),
            "in a couple of months": date(2027, 2, 13), "2027-01-31": date(2027, 1, 31), "Feb 2028": date(2028, 2, 29),
        }
        for when, expected in cases.items():
            with self.subTest(when=when):
                self.assertEqual(parse_due(when, TODAY), expected)

    def test_unreadable_and_impossible_dates_are_questions(self) -> None:
        for when in ("someday", "February 30", "in some weeks", "2027-13-01"):
            with self.subTest(when=when), self.assertRaises(GoalError):
                parse_due(when, TODAY)

    def test_finding_a_date_inside_a_sentence(self) -> None:
        text = "get three interviews by February please"
        found = find_due(text, TODAY)
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual((found[0], text[found[1] : found[2]]), (date(2027, 2, 28), "by February"))
        self.assertIsNone(find_due("get three interviews", TODAY))
        self.assertIsNone(find_due("I may get an offer", TODAY))


class TargetAndMetricTests(unittest.TestCase):
    def test_counts_from_digits_and_words(self) -> None:
        cases = {"get three interviews": 3, "send twenty-one applications": 21, "land an offer": 1,
                 "apply to 20 jobs": 20, "get a few interviews": None, "get interviews": None}
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(target_in(text), expected)

    def test_metrics_match_by_words_ignoring_plurals_and_ties_ask(self) -> None:
        for text, expected in (("get three interviews", "interviews"), ("land an offer", "offers"),
                               ("send 20 applications", "applications")):
            with self.subTest(text=text):
                found = infer_metric(text, METRICS)
                self.assertEqual(found.name if found else None, expected)
        self.assertIsNone(infer_metric("be happier", METRICS))
        self.assertIsNone(infer_metric("get job things", [_metric("a", "job leads"), _metric("b", "job offers")]))


class GoalsTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.now = datetime(2026, 12, 13, 9, 30, tzinfo=UTC)
        self.log = ActionLog(self.tmp / "data" / "actions.jsonl")
        self.goals = Goals(self.tmp / "data" / "goals.json", log=self.log, clock=lambda: self.now)

    def test_setting_a_goal_from_plain_words(self) -> None:
        goal = self.goals.add("Set a goal to get three interviews by February.", metrics=METRICS)
        self.assertEqual((goal.text, goal.metric, goal.target, goal.due),
                         ("get three interviews by February", "interviews", 3, date(2027, 2, 28)))

    def test_progress_counts_from_when_the_goal_was_set(self) -> None:
        asked: list[datetime] = []
        metrics = [Metric("interviews", "interview requests", lambda since: asked.append(since) or 2)]
        goal = self.goals.add("get three interviews by January 23", metrics=metrics)
        self.assertEqual(self.goals.progress(goal, metrics).text(), "2 of 3, 41 days left")
        self.assertEqual(asked, [goal.created])

    def test_progress_wording(self) -> None:
        cases = {(3, 3, 10): "3 of 3, reached", (1, 3, 1): "1 of 3, 1 day left", (1, 3, 0): "1 of 3, due today",
                 (1, 3, -1): "1 of 3, 1 day overdue", (1, 3, -4): "1 of 3, 4 days overdue", (1, 3, None): "1 of 3"}
        for (count, target, days), expected in cases.items():
            with self.subTest(expected=expected):
                self.assertEqual(Progress(count, target, days).text(), expected)
        self.assertTrue(Progress(None, 3, 5).text().startswith("unknown of 3"))

    def test_explicit_values_override_the_words(self) -> None:
        goal = self.goals.add("weekly push", metrics=METRICS, target=10, metric="applications", due="in 2 weeks")
        self.assertEqual((goal.target, goal.metric, goal.due), (10, "applications", date(2026, 12, 27)))

    def test_it_asks_instead_of_guessing(self) -> None:
        cases = [("", {}), ("get interviews by February", {}), ("get 3 hugs by March", {}),
                 ("get 3 interviews", {"metric": "hugs"}), ("get 3 interviews by 2026-01-01", {})]
        for text, options in cases:
            with self.subTest(text=text), self.assertRaises(GoalError):
                self.goals.add(text, metrics=METRICS, **options)  # type: ignore[arg-type]
        with self.assertRaises(GoalError):
            self.goals.add("get 3 interviews", metrics=[])

    def test_closing_and_listing(self) -> None:
        goal = self.goals.add("get 3 interviews", metrics=METRICS)
        self.assertEqual(self.goals.close(goal.id, "done").status, "done")
        self.assertEqual(self.goals.list(), [])
        self.assertEqual([g.status for g in self.goals.list(include_closed=True)], ["done"])
        for action in (lambda: self.goals.close(goal.id, "dropped"), lambda: self.goals.close(99, "done"),
                       lambda: self.goals.get(99)):
            with self.assertRaises(GoalError):
                action()

    def test_goals_survive_a_restart(self) -> None:
        goal = self.goals.add("get three interviews by February", metrics=METRICS)
        self.assertEqual(Goals(self.goals.path, clock=lambda: self.now).get(goal.id), goal)

    def test_a_broken_metric_gives_an_unknown_count(self) -> None:
        broken = [Metric("interviews", "interview requests", lambda _since: 1 // 0)]
        goal = self.goals.add("get 3 interviews", metrics=broken)
        with self.assertLogs("assistant.core.goals", level="ERROR"):
            self.assertIsNone(self.goals.progress(goal, broken).count)

    def test_the_spoken_answer_and_the_summary(self) -> None:
        self.assertEqual(self.goals.describe(METRICS).say, "You don't have any goals yet.")
        self.goals.add("get three interviews by February", metrics=METRICS)
        reply = self.goals.describe(METRICS)
        self.assertEqual(reply.say, "get three interviews by February: 2 of 3, 77 days left.")
        self.assertEqual(reply.show, "- get three interviews by February: 2 of 3, 77 days left")

    def test_changes_are_logged_by_id(self) -> None:
        goal = self.goals.add("get 3 interviews", metrics=METRICS)
        self.goals.close(goal.id, "dropped")
        self.assertEqual([(r.action, r.details) for r in self.log.read()],
                         [("add", {"id": 1, "metric": "interviews", "target": 3}), ("dropped", {"id": 1})])
