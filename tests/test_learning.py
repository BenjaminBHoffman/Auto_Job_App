"""Learning from experience (FR-C5): banks, recall, weekly suggestions, and nothing without consent."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from unittest import mock

from assistant.core.learning import Learning
from assistant.core.memory import Memory
from assistant.core.notify import Notifier
from assistant.core.services import start
from assistant.plugins.jobs.config import JobsPaths, init_jobs
from assistant.plugins.jobs.plugin import JobsPlugin
from assistant.voice.assistant import Assistant
from tests.fixtures import PROFILE
from tests.helpers import TempDirTestCase, make_home
from tests.test_assistant import FakeBrain

REFLECTION = ("Here is what stood out:\n- Remote roles replied more often.\n- Python-heavy postings led to interviews."
              "\n- Startups answered within a week.\n- A fourth idea that should be left out.")


@dataclass
class FakeHindsight:
    kept: list[tuple[str, str]] = field(default_factory=list)
    recalled: list[str] = field(default_factory=lambda: ["Prefers teams that ship weekly."])
    broken: bool = False

    def retain(self, *, bank_id: str, content: str, context: str = "") -> None:
        if self.broken:
            raise ConnectionError("down")
        self.kept.append((bank_id, content))

    def recall(self, *, bank_id: str, query: str) -> Any:
        if self.broken:
            raise ConnectionError("down")
        return {"results": [{"text": text} for text in self.recalled]}

    def reflect(self, *, bank_id: str, query: str) -> Any:
        if self.broken:
            raise ConnectionError("down")
        return {"text": REFLECTION}


class SuggestionTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.now = datetime(2026, 12, 14, 9, 0).astimezone()
        self.memory = Memory(self.tmp / "memory.db", self.tmp / "memory.md")
        self.client = FakeHindsight()
        self.learning = Learning(self.client, memory=self.memory, insights=self.tmp / "insights.json",
                                 clock=lambda: self.now)

    def test_up_to_three_suggestions_wait_for_consent(self) -> None:
        self.assertTrue(self.learning.due())
        events = self.learning.watch(self.now)
        self.assertEqual([(e.level, e.say) for e in events],
                         [("info", "I have 3 new suggestions from your job search.")])
        self.assertFalse(self.learning.due())
        self.assertEqual(self.learning.watch(self.now), [])
        self.assertEqual(self.learning.pending_texts(), ["1. Remote roles replied more often.",
                                                         "2. Python-heavy postings led to interviews.",
                                                         "3. Startups answered within a week."])
        self.assertEqual(self.memory.all(), [], "nothing changes without consent")
        self.assertEqual(self.learning.decide("accept", 2).say, "Okay, I'll use that from now on.")
        self.assertEqual([note.text for note in self.memory.all()], ["Python-heavy postings led to interviews."])
        self.assertEqual(self.learning.decide("dismiss", 1).say, "Okay, I've dropped that suggestion.")
        self.assertIn("no pending suggestion", self.learning.decide("accept", 1).say)
        self.assertIn("1 suggestion", self.learning.describe().say)
        self.now += timedelta(days=7)
        self.assertTrue(self.learning.due())
        self.learning.reflect()
        self.assertEqual([item["n"] for item in self.learning.pending()], [3, 4, 5, 6])

    def test_a_failing_hindsight_is_logged_never_raised(self) -> None:
        self.client.broken = True
        with self.assertLogs("assistant.core.learning", level="WARNING"):
            self.learning.retain("jobs", "x")
            self.assertEqual(self.learning.recall("x"), [])
            self.assertEqual(self.learning.reflect(), [])


class WiringTests(TempDirTestCase):
    SETTINGS = ("plugins: [jobs]\nbrain:\n  model: local/qwen4\nnotify:\n  desktop: false\n"
                "learning:\n  enabled: true\n")

    def test_without_the_client_installed_learning_is_a_plain_warning(self) -> None:
        home = make_home(self.tmp, self.SETTINGS)
        with mock.patch.dict(sys.modules, {"hindsight_client": None}):
            services = start(home, backends={}, builtin={}, notifier=Notifier(desktop=False))
        self.assertIsNone(services.learning)
        self.assertTrue(any("pip install hindsight-client" in w for w in services.warnings))

    def test_outcomes_notes_and_recall_flow_through_hindsight(self) -> None:
        home = make_home(self.tmp, self.SETTINGS)
        paths = JobsPaths(home.root)
        init_jobs(paths)
        paths.profile.write_text(PROFILE)
        paths.latest_matches.write_text(json.dumps([{"key": "acme:data-engineer", "company": "Acme", "score": 88,
                                                     "title": "Data Engineer", "url": "https://x.example/1"}]))
        client = FakeHindsight()
        brain = FakeBrain([{"action": "answer", "slots": [], "say": "Sure."}])
        services = start(home, backends={"local": brain}, builtin={"jobs": JobsPlugin},
                         notifier=Notifier(desktop=False), hindsight=lambda url: client)
        plugin = services.plugins[0]
        assert isinstance(plugin, JobsPlugin)
        plugin.history.record(company="Acme", title="Data Engineer", url="https://x.example/1", status="queued")
        plugin.history.record(company="Acme", title="Data Engineer", url="https://x.example/1", status="submitted",
                              adapter="greenhouse", auto=True)
        plugin.history.set_status("acme:data-engineer", "interview")
        plugin.history.record(company="Globex", title="Analyst", adapter="elsewhere", status="submitted")
        services.log.record("jobs", "review.save", job="initech:analyst", fields=3)
        jobs = [text for bank, text in client.kept if bank == "jobs"]
        self.assertEqual(jobs, ["Submitted an application to Acme's Data Engineer (fit 88), automatically.",
                                "Acme's Data Engineer led to an interview.",
                                "Recorded an application made elsewhere to Globex's Analyst.",
                                "Answered 3 application questions for initech:analyst."])
        for personal in ("Jordan", "jordan.rivera@example.com", "4477"):
            self.assertNotIn(personal, " ".join(jobs))
        assistant = Assistant(services)
        assistant.handle("remember that I like small teams")
        self.assertIn(("assistant", "I like small teams"), client.kept)
        assistant.handle("what kind of team would suit me")
        prompt = brain.requests[0].messages[0].content
        self.assertIn("- I like small teams", prompt)
        self.assertIn("- Prefers teams that ship weekly.", prompt)
        assert services.learning is not None
        self.assertEqual(len(services.learning.reflect()), 3)
        self.assertIn("## Suggestions\n- 1. Remote roles replied more often.", assistant.handle("good morning")[0].show)
        self.assertIn("I have 3 suggestions", assistant.handle("what have you learned")[0].say)
