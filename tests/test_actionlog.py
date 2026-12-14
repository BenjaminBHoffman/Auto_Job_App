"""The action log: sources, threads, listeners, and reading back (FR-I2, FR-D5, NFR-7.4)."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta

from assistant.core.actionlog import ActionLog, Record, carry_context, current_source, format_records, source
from tests.helpers import TempDirTestCase


class ActionLogTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
        self.log = ActionLog(self.tmp / "data" / "actions.jsonl", clock=lambda: self.now)

    def lines(self) -> list[dict[str, object]]:
        return [json.loads(line) for line in self.log.path.read_text().splitlines()]

    def test_records_are_json_lines_attributed_to_the_terminal_by_default(self) -> None:
        self.log.record("memory", "add", id=3)
        self.assertEqual(
            self.lines(),
            [{"ts": "2026-12-13T12:00:00+00:00", "source": "terminal", "plugin": "memory", "action": "add",
              "details": {"id": 3}}],
        )

    def test_the_source_context_names_who_made_the_change(self) -> None:
        with source("voice"):
            self.log.record("jobs", "pause", days=3)
            with source("device:iPhone"):
                self.log.record("memory", "forget", id=1)
            self.assertEqual(current_source(), "voice")
        self.assertEqual([line["source"] for line in self.lines()], ["voice", "device:iPhone"])

    def test_unknown_sources_are_refused(self) -> None:
        for name in ("", "robot", "device:", "device:" + "x" * 65):
            with self.subTest(name=name), self.assertRaises(ValueError), source(name):
                pass

    def test_threads_keep_the_source_only_when_the_context_is_carried(self) -> None:
        def work() -> None:
            self.log.record("tasks", "done")

        with source("device:iPhone"):
            plain = threading.Thread(target=work)
            carried = threading.Thread(target=carry_context(work))
        for thread in (plain, carried):
            thread.start()
            thread.join()
        self.assertEqual(sorted(line["source"] for line in self.lines()), ["device:iPhone", "terminal"])

    def test_a_carried_function_can_run_in_two_threads_at_once(self) -> None:
        barrier = threading.Barrier(2, timeout=5)

        def work() -> str:
            barrier.wait()
            return current_source()

        with source("schedule"):
            wrapped = carry_context(work)
        results: list[str] = []
        threads = [threading.Thread(target=lambda: results.append(wrapped())) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results, ["schedule", "schedule"])

    def test_a_failing_listener_never_breaks_the_log_or_other_listeners(self) -> None:
        seen: list[Record] = []

        def broken(_record: Record) -> None:
            raise RuntimeError("listener bug")

        self.log.add_listener(broken)
        self.log.add_listener(seen.append)
        with self.assertLogs("assistant.core.actionlog", level="ERROR"):
            entry = self.log.record("jobs", "submitted", fit=91)
        self.assertEqual(seen, [entry])
        self.assertEqual(len(self.lines()), 1)

    def test_reading_by_days_capability_and_count(self) -> None:
        self.now -= timedelta(days=3)
        self.log.record("jobs", "old")
        self.now += timedelta(days=3)
        self.log.record("jobs", "new")
        self.log.record("memory", "add", id=1)
        self.assertEqual([r.action for r in self.log.read(days=1)], ["new", "add"])
        self.assertEqual([r.action for r in self.log.read(plugin="jobs")], ["old", "new"])
        self.assertEqual([r.action for r in self.log.read(limit=1)], ["add"])

    def test_a_damaged_line_is_skipped_with_a_warning(self) -> None:
        self.log.record("jobs", "ok")
        with self.log.path.open("a") as handle:
            handle.write('{"ts": "broken\n')
        with self.assertLogs("assistant.core.actionlog", level="WARNING"):
            records = self.log.read()
        self.assertEqual([r.action for r in records], ["ok"])

    def test_concurrent_writers_never_interleave(self) -> None:
        def write_many(worker: int) -> None:
            for index in range(50):
                self.log.record("load", "write", worker=worker, index=index, padding="x" * 200)

        threads = [threading.Thread(target=write_many, args=(worker,)) for worker in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(self.lines()), 400)

    def test_formatting_for_the_terminal(self) -> None:
        self.assertEqual(format_records([]), "Nothing has been logged in that period.")
        self.log.record("memory", "add", id=3)
        self.assertIn("memory.add  id=3", format_records(self.log.read()))
