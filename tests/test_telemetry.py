"""Telemetry: prices, timing, failures, tags, and the report (FR-I3, NFR-5)."""

from __future__ import annotations

import threading
import unittest
from unittest import mock

from assistant.core.actionlog import carry_context
from assistant.core.telemetry import Telemetry, Usage, estimate_cost, format_report
from tests.helpers import TempDirTestCase


class CostTests(unittest.TestCase):
    def test_gpt_6_2_sol(self) -> None:
        self.assertAlmostEqual(estimate_cost("openai/gpt-6.2-sol@medium", Usage(100_000, 100_000)), 0.2 + 1.0)

    def test_cached_input_uses_the_cached_rate(self) -> None:
        cost = estimate_cost("openai/gpt-6.2-sol", Usage(100_000, 0, cached_tokens=40_000))
        self.assertAlmostEqual(cost, (60_000 * 2.00 + 40_000 * 0.10) / 1_000_000)

    def test_input_over_272k_tokens_costs_double_cached_or_not(self) -> None:
        cost = estimate_cost("openai/gpt-6.2-sol", Usage(300_000, 0, cached_tokens=100_000))
        self.assertAlmostEqual(cost, (200_000 * 4.00 + 100_000 * 0.20) / 1_000_000)
        self.assertAlmostEqual(estimate_cost("openai/gpt-6.2-sol", Usage(272_000, 0)), 272_000 * 2.00 / 1_000_000)

    def test_gpt_6_luna(self) -> None:
        self.assertAlmostEqual(estimate_cost("openai/gpt-6-luna@low", Usage(2_000_000, 1_000_000)), 0.70)

    def test_local_models_and_plan_routes_cost_nothing_per_call(self) -> None:
        for model in ("local/qwen4", "ollama/qwen4", "codex/gpt-6.2-sol", "claude-code/opus"):
            with self.subTest(model=model):
                self.assertEqual(estimate_cost(model, Usage(10_000, 10_000)), 0.0)

    def test_unknown_prices_are_never_guessed(self) -> None:
        for model in ("claude-opus-5-5", "openai/gpt-9", "not a model string"):
            with self.subTest(model=model):
                self.assertIsNone(estimate_cost(model, Usage(1000, 1000)))


class RecordingTests(TempDirTestCase):
    def make(self, enabled: bool = True) -> Telemetry:
        return Telemetry(self.tmp / "data" / "telemetry.db", enabled=enabled)

    def test_nothing_is_stored_while_off(self) -> None:
        telemetry = self.make(enabled=False)
        with telemetry.timed("brain", "local/qwen4") as call:
            call.usage = Usage(10, 5)
        self.assertEqual(telemetry.report().steps, [])

    def test_calls_failures_and_the_cost_per_application(self) -> None:
        telemetry = self.make()
        jobs = (("job:acme-data-engineer", Usage(10_000, 2_000)), ("job:globex-analyst", Usage(20_000, 4_000)))
        for tag, usage in jobs:
            with Telemetry.tag(tag), telemetry.timed("tailor", "openai/gpt-6.2-sol@medium") as call:
                call.usage = usage
        with self.assertRaises(RuntimeError), telemetry.timed("brain", "local/qwen4"):
            raise RuntimeError("model crashed")
        report = telemetry.report()
        steps = {stat.step: stat for stat in report.steps}
        self.assertEqual((steps["tailor"].calls, steps["tailor"].failures), (2, 0))
        self.assertEqual((steps["brain"].calls, steps["brain"].failures, steps["brain"].unpriced_calls), (1, 1, 0))
        self.assertAlmostEqual(report.total_cost_usd, 0.12)
        self.assertEqual(report.applications, 2)
        self.assertAlmostEqual(report.cost_per_application_usd or 0.0, 0.06)
        text = format_report(report)
        self.assertIn("Average per job application: $0.0600 over 2 jobs", text)

    def test_calls_without_a_known_price_are_reported_as_such(self) -> None:
        telemetry = self.make()
        with telemetry.timed("tailor", "claude-opus-5-5@medium") as call:
            call.usage = Usage(1000, 1000)
        self.assertEqual(telemetry.report().steps[0].unpriced_calls, 1)
        self.assertIn("without a known price", format_report(telemetry.report()))

    def test_latency_percentiles_use_the_nearest_rank(self) -> None:
        telemetry = self.make()
        ticks = [value for index in range(1, 11) for value in (0.0, index / 100)]
        with mock.patch("assistant.core.telemetry.time.perf_counter", side_effect=ticks):
            for _ in range(10):
                with telemetry.timed("brain", "local/qwen4") as call:
                    call.usage = Usage(1, 1)
        stats = telemetry.report().steps[0]
        self.assertAlmostEqual(stats.p50_ms, 50.0)
        self.assertAlmostEqual(stats.p95_ms, 100.0)

    def test_the_tag_follows_work_into_another_thread_when_carried(self) -> None:
        telemetry = self.make()

        def work() -> None:
            with telemetry.timed("map_fields", "local/qwen4") as call:
                call.usage = Usage(5, 5)

        with Telemetry.tag("job:acme-data-engineer"):
            thread = threading.Thread(target=carry_context(work))
        thread.start()
        thread.join()
        self.assertEqual(telemetry.report().applications, 1)

    def test_an_empty_report_says_so(self) -> None:
        self.assertIn("No model calls", format_report(self.make().report()))
