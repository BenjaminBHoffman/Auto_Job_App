"""The background task queue (FR-B5, NFR-7.4; acceptance: two tasks run in parallel and a third queues)."""

from __future__ import annotations

import threading
import unittest

from assistant.core.actionlog import current_source, source
from assistant.core.llm import PlanLimitReached
from assistant.core.plugin import Reply, Task
from assistant.core.tasks import TaskRunner


class Gate:
    """A task body that says when it has started, then waits until the test releases it."""

    def __init__(self, result: str = "Done.") -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.result = result
        self.source: str | None = None

    def __call__(self) -> str:
        self.source = current_source()
        self.started.set()
        if not self.release.wait(5):
            raise TimeoutError("the test never released this task")
        return self.result


def _released(result: str = "Done.") -> Gate:
    gate = Gate(result)
    gate.release.set()
    return gate


class TaskRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.done: list[tuple[str, Reply]] = []
        self.runner = TaskRunner(max_parallel=2, on_done=lambda name, reply: self.done.append((name, reply)))

    def three(self) -> tuple[Gate, Gate, Gate]:
        gates = (Gate("Found 4 jobs."), Gate(), Gate())
        self.assertEqual(self.runner.submit(Task("looking for jobs", gates[0], "I'll look for jobs.")),
                         "I'll look for jobs.")
        self.assertEqual(self.runner.submit(Task("researching Rust", gates[1], "I'll research Rust.")),
                         "I'll research Rust.")
        self.assertEqual(self.runner.submit(Task("writing the brief", gates[2], "I'll write it.")),
                         "I'll start writing the brief as soon as I finish looking for jobs or researching Rust.")
        return gates

    def test_two_run_in_parallel_and_a_third_queues(self) -> None:
        a, b, c = self.three()
        self.assertTrue(a.started.wait(5) and b.started.wait(5))
        self.assertFalse(c.started.is_set())
        running, waiting, _ = self.runner.snapshot()
        self.assertEqual(([s.name for s in running], [s.name for s in waiting]),
                         (["looking for jobs", "researching Rust"], ["writing the brief"]))
        a.release.set()
        self.assertTrue(c.started.wait(5))
        b.release.set()
        c.release.set()
        self.assertTrue(self.runner.wait(5))
        self.assertEqual(sorted(name for name, _ in self.done),
                         ["looking for jobs", "researching Rust", "writing the brief"])
        self.assertEqual(dict(self.done)["looking for jobs"], Reply("Found 4 jobs."))

    def test_a_task_behind_the_queue_says_what_it_waits_for(self) -> None:
        gates = self.three()
        late = Gate()
        said = self.runner.submit(Task("tidying up", late, "ok"))
        self.assertEqual(said, "I'll start tidying up after writing the brief.")
        for gate in (*gates, late):
            gate.release.set()
        self.assertTrue(self.runner.wait(5))

    def test_duplicates_are_refused_while_running_or_waiting_and_allowed_after(self) -> None:
        a, b, c = self.three()
        for name in ("looking for jobs", "writing the brief"):
            with self.subTest(name=name):
                self.assertEqual(self.runner.submit(Task(name, Gate(), "ok")), f"I'm already {name}.")
        for gate in (a, b, c):
            gate.release.set()
        self.assertTrue(self.runner.wait(5))
        self.assertEqual(self.runner.submit(Task("looking for jobs", _released(), "Again.")), "Again.")
        self.assertTrue(self.runner.wait(5))

    def test_each_task_keeps_the_source_it_was_submitted_with(self) -> None:
        runner = TaskRunner(max_parallel=1)
        first, second = Gate(), Gate()
        with source("voice"):
            runner.submit(Task("first", first, "ok"))
        with source("device:iPhone"):
            runner.submit(Task("second", second, "ok"))
        self.assertTrue(first.started.wait(5))
        first.release.set()
        self.assertTrue(second.started.wait(5))
        second.release.set()
        self.assertTrue(runner.wait(5))
        self.assertEqual((first.source, second.source), ("voice", "device:iPhone"))

    def test_failures_are_reported_plainly_and_the_queue_carries_on(self) -> None:
        runner = TaskRunner(max_parallel=1, on_done=lambda name, reply: self.done.append((name, reply)))

        def out_of_credit() -> str:
            raise PlanLimitReached("OpenAI can't bill this account (credit_balance_exhausted).")

        def broken() -> str:
            raise RuntimeError("https://example.com/feed?token=abc123 sent garbage")

        with self.assertLogs("assistant.core.tasks", level="ERROR"):
            runner.submit(Task("tailoring a resume", out_of_credit, "ok"))
            runner.submit(Task("reading feeds", broken, "ok"))
            runner.submit(Task("afterwards", _released(), "ok"))
            self.assertTrue(runner.wait(5))
        replies = dict(self.done)
        self.assertIn("out of credit", replies["tailoring a resume"].say)
        self.assertIn("credit_balance_exhausted", replies["tailoring a resume"].show)
        self.assertEqual(replies["reading feeds"].say, "Something went wrong while reading feeds.")
        self.assertIn("token=REDACTED", replies["reading feeds"].show)
        self.assertEqual(replies["afterwards"], Reply("Done."))
        states = {status.name: status.state for status in runner.snapshot()[2]}
        self.assertEqual(states, {"tailoring a resume": "failed", "reading feeds": "failed", "afterwards": "done"})

    def test_a_failing_reporter_never_stops_the_queue(self) -> None:
        def report(_name: str, _reply: Reply) -> None:
            raise OSError("notifications unavailable")

        runner = TaskRunner(max_parallel=1, on_done=report)
        second = _released()
        with self.assertLogs("assistant.core.tasks", level="ERROR"):
            runner.submit(Task("first", _released(), "ok"))
            runner.submit(Task("second", second, "ok"))
            self.assertTrue(runner.wait(5))
        self.assertTrue(second.started.is_set())

    def test_what_are_you_working_on(self) -> None:
        self.assertEqual(self.runner.describe().say, "I'm not working on anything right now.")
        gates = self.three()
        busy = self.runner.describe()
        self.assertEqual(busy.say, "I'm looking for jobs and researching Rust. One more task is waiting.")
        self.assertIn("- **Running:** looking for jobs, since ", busy.show)
        self.assertIn("- **Waiting:** writing the brief", busy.show)
        for gate in gates:
            gate.release.set()
        self.assertTrue(self.runner.wait(5))
        idle = self.runner.describe()
        self.assertEqual(idle.say, "I'm not working on anything right now.")
        self.assertIn("- **Finished:** looking for jobs: Found 4 jobs.", idle.show)

    def test_the_finished_list_is_capped_and_waiting_can_time_out(self) -> None:
        runner = TaskRunner(max_parallel=1, keep_finished=2)
        for index in range(3):
            runner.submit(Task(f"task {index}", _released(), "ok"))
            self.assertTrue(runner.wait(5))
        self.assertEqual([status.name for status in runner.snapshot()[2]], ["task 2", "task 1"])
        blocked = Gate()
        runner.submit(Task("blocked", blocked, "ok"))
        self.assertFalse(runner.wait(0.05))
        blocked.release.set()
        self.assertTrue(runner.wait(5))

    def test_the_parallel_limit_must_be_positive(self) -> None:
        with self.assertRaises(ValueError):
            TaskRunner(max_parallel=0)
