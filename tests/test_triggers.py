"""Triggers: deliver-once, per-source windows, and failure isolation (FR-E1, NFR-7.2; acceptance: notify once)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from assistant.core.actionlog import current_source
from assistant.core.fsutil import read_json
from assistant.core.plugin import Event
from assistant.core.triggers import Watcher
from tests.helpers import TempDirTestCase


class FakeSource:
    def __init__(self, events: list[Event] | None = None, error: Exception | None = None) -> None:
        self.events = events or []
        self.error = error
        self.calls: list[datetime] = []
        self.sources: list[str] = []

    def __call__(self, since: datetime) -> list[Event]:
        self.calls.append(since)
        self.sources.append(current_source())
        if self.error is not None:
            raise self.error
        return list(self.events)


class WatcherTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.now = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
        self.delivered: list[tuple[str, Event]] = []

    def watcher(
        self, *sources: tuple[str, FakeSource], deliver: Callable[[str, Event], None] | None = None, **options: int
    ) -> Watcher:
        return Watcher(list(sources), self.tmp / "data" / "watch.json",
                       deliver=deliver or (lambda name, event: self.delivered.append((name, event))),
                       clock=lambda: self.now, **options)

    def test_notify_events_are_delivered_once_even_after_a_restart(self) -> None:
        interview = Event("mail-1", "Globex wants to schedule an interview.", level="notify")
        jobs = FakeSource([interview])
        self.watcher(("jobs", jobs)).check()
        self.watcher(("jobs", jobs)).check()
        self.assertEqual(self.delivered, [("jobs", interview)])

    def test_info_events_are_marked_seen_but_not_delivered(self) -> None:
        rejection = Event("mail-2", "Initech went with someone else.", level="info")
        fresh = self.watcher(("jobs", FakeSource([rejection]))).check()
        self.assertEqual((self.delivered, [item.key for item in fresh]), ([], ["jobs:mail-2"]))
        self.assertEqual(self.watcher(("jobs", FakeSource([rejection]))).check(), [])

    def test_the_same_id_from_two_sources_is_two_events(self) -> None:
        same = Event("1", "News.", level="notify")
        self.watcher(("jobs", FakeSource([same])), ("research", FakeSource([same]))).check()
        self.assertEqual(sorted(name for name, _ in self.delivered), ["jobs", "research"])

    def test_the_first_look_is_a_day_back_then_each_check_follows_the_last(self) -> None:
        jobs = FakeSource()
        watcher = self.watcher(("jobs", jobs))
        first = self.now
        watcher.check()
        self.now += timedelta(minutes=15)
        watcher.check()
        self.assertEqual(jobs.calls, [first - timedelta(days=1), first])

    def test_a_failing_source_neither_stops_the_others_nor_loses_its_window(self) -> None:
        broken = FakeSource(error=TimeoutError("IMAP timed out"))
        fine = FakeSource([Event("n1", "News.", level="notify")])
        watcher = self.watcher(("inbox", broken), ("jobs", fine))
        start = self.now
        with self.assertLogs("assistant.core.triggers", level="ERROR"):
            watcher.check()
        self.assertEqual(len(self.delivered), 1)
        self.now += timedelta(minutes=15)
        broken.error = None
        watcher.check()
        self.assertEqual(broken.calls, [start - timedelta(days=1)] * 2)
        self.assertEqual(fine.calls, [start - timedelta(days=1), start])

    def test_a_failed_delivery_is_tried_again_from_the_same_point(self) -> None:
        attempts: list[str] = []

        def flaky(_name: str, event: Event) -> None:
            attempts.append(event.id)
            if len(attempts) == 1:
                raise OSError("the window closed")

        jobs = FakeSource([Event("e1", "News.", level="notify")])
        watcher = self.watcher(("jobs", jobs), deliver=flaky)
        with self.assertLogs("assistant.core.triggers", level="ERROR"):
            self.assertEqual(watcher.check(), [])
        self.now += timedelta(minutes=15)
        self.assertEqual([item.key for item in watcher.check()], ["jobs:e1"])
        self.assertEqual((attempts, jobs.calls[0] == jobs.calls[1]), (["e1", "e1"], True))

    def test_only_the_latest_keys_are_kept(self) -> None:
        self.watcher(("jobs", FakeSource([Event(str(i), "x") for i in range(5)])), max_keys=3).check()
        self.assertEqual(read_json(self.tmp / "data" / "watch.json", None)["seen"], ["jobs:2", "jobs:3", "jobs:4"])

    def test_checks_are_attributed_to_the_schedule(self) -> None:
        jobs = FakeSource()
        self.watcher(("jobs", jobs)).check()
        self.assertEqual(jobs.sources, ["schedule"])

    def test_sources_need_their_own_names(self) -> None:
        with self.assertRaises(ValueError):
            self.watcher(("jobs", FakeSource()), ("jobs", FakeSource()))

    def test_run_checks_until_stopped(self) -> None:
        stop = threading.Event()
        jobs = FakeSource([Event("e", "News.", level="notify")])
        watcher = self.watcher(("jobs", jobs), deliver=lambda _name, _event: stop.set())
        thread = threading.Thread(target=watcher.run, args=(60, stop))
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(jobs.calls), 1)
