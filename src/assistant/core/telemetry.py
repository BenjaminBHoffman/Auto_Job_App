"""Telemetry: the latency, tokens, and estimated cost of every model call (FR-I3, NFR-5).

Why: cost discipline needs numbers. The report shows typical and slow-case latency per step, failures, total cost,
and the average cost of one job application, so a model change can be judged by measurement, not impression.

Guarantees:
- Off by default. When off, ``timed()`` still runs the block but stores nothing.
- A call that raises is stored as a failure with the error's class name, and the error is re-raised unchanged.
- Costs come only from published prices (``PRICES``, December 2026). A model without a known price gets no estimate
  (``None``), never a guess. Local providers and plan-billed routes (Codex, Claude Code) cost nothing per call.
- Above a model's long-context threshold (272K input tokens for GPT-6.2 Sol), all input, cached or not, is priced at
  double; if cached input isn't doubled, the estimate errs high, never low.
- The estimate leaves out OpenAI's cache-write premium, because the usage field that reports written tokens hasn't
  been confirmed yet (see docs/DESIGN.md), so it can be slightly low for prompts written to the cache.

Security assumptions: rows hold step names, model strings, numbers, and a tag such as ``job:<key>``; never prompts,
replies, or personal values.
"""

from __future__ import annotations

import contextvars
import math
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .modelref import PAID_PER_TOKEN, ModelRef, ModelStringError

_TAG: contextvars.ContextVar[str] = contextvars.ContextVar("assistant_telemetry_tag", default="")


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens."""

    input: float
    cached_input: float
    output: float
    long_context_over: int | None = None


PRICES: dict[str, Price] = {
    "gpt-6.2-sol": Price(input=2.00, cached_input=0.10, output=10.00, long_context_over=272_000),
    "gpt-6-luna": Price(input=0.10, cached_input=0.01, output=0.50),
}


def estimate_cost(model: str, usage: Usage) -> float | None:
    """Dollars for one call, or ``None`` when the price isn't known."""
    try:
        ref = ModelRef.parse(model)
    except ModelStringError:
        return None
    if ref.provider not in PAID_PER_TOKEN:
        return 0.0
    price = PRICES.get(ref.model)
    if price is None:
        return None
    input_rate, cached_rate = price.input, price.cached_input
    if price.long_context_over is not None and usage.input_tokens > price.long_context_over:
        input_rate, cached_rate = input_rate * 2, cached_rate * 2
    cached = min(usage.cached_tokens, usage.input_tokens)
    fresh = usage.input_tokens - cached
    return (fresh * input_rate + cached * cached_rate + usage.output_tokens * price.output) / 1_000_000


class Call:
    """Filled in by the caller inside ``timed()`` once the backend has answered."""

    def __init__(self) -> None:
        self.usage: Usage | None = None


@dataclass(frozen=True)
class StepStats:
    step: str
    calls: int
    failures: int
    p50_ms: float
    p95_ms: float
    input_tokens: int
    output_tokens: int
    cost_usd: float
    unpriced_calls: int


@dataclass(frozen=True)
class TelemetryReport:
    days: float
    steps: list[StepStats]
    total_cost_usd: float
    applications: int
    cost_per_application_usd: float | None


class Telemetry:
    def __init__(self, path: Path, *, enabled: bool = False) -> None:
        self.path = Path(path)
        self.enabled = enabled
        self._lock = threading.Lock()

    @contextmanager
    def timed(self, step: str, model: str) -> Iterator[Call]:
        call = Call()
        started = time.perf_counter()
        try:
            yield call
        except BaseException as exc:
            self._store(step, model, started, call.usage, error=type(exc).__name__)
            raise
        self._store(step, model, started, call.usage, error=None)

    @staticmethod
    @contextmanager
    def tag(value: str) -> Iterator[None]:
        """Label the calls made inside the block, for example ``with Telemetry.tag("job:acme-data-engineer"):``."""
        token = _TAG.set(value)
        try:
            yield
        finally:
            _TAG.reset(token)

    def report(self, days: float = 30) -> TelemetryReport:
        since = time.time() - days * 86_400
        with self._lock, self._db() as db:
            rows = db.execute(
                "SELECT step, latency_ms, input_tokens, output_tokens, cost_usd, ok, tag FROM calls WHERE ts >= ?",
                (since,),
            ).fetchall()
        steps = []
        for step in sorted({row[0] for row in rows}):
            items = [row for row in rows if row[0] == step]
            latencies = sorted(row[1] for row in items)
            steps.append(
                StepStats(
                    step=step,
                    calls=len(items),
                    failures=sum(1 for row in items if not row[5]),
                    p50_ms=_percentile(latencies, 50),
                    p95_ms=_percentile(latencies, 95),
                    input_tokens=sum(row[2] or 0 for row in items),
                    output_tokens=sum(row[3] or 0 for row in items),
                    cost_usd=sum(row[4] or 0.0 for row in items),
                    unpriced_calls=sum(1 for row in items if row[5] and row[2] is not None and row[4] is None),
                )
            )
        job_costs: dict[str, float] = {}
        for row in rows:
            if row[6].startswith("job:"):
                job_costs[row[6]] = job_costs.get(row[6], 0.0) + (row[4] or 0.0)
        total = sum(stat.cost_usd for stat in steps)
        per_application = sum(job_costs.values()) / len(job_costs) if job_costs else None
        return TelemetryReport(days, steps, total, len(job_costs), per_application)

    def _store(self, step: str, model: str, started: float, usage: Usage | None, *, error: str | None) -> None:
        if not self.enabled:
            return
        latency_ms = (time.perf_counter() - started) * 1000
        cost = estimate_cost(model, usage) if usage is not None else None
        values = (
            time.time(),
            step,
            model,
            latency_ms,
            usage.input_tokens if usage else None,
            usage.output_tokens if usage else None,
            usage.cached_tokens if usage else None,
            cost,
            0 if error else 1,
            error,
            _TAG.get(),
        )
        with self._lock, self._db() as db:
            db.execute(
                "INSERT INTO calls (ts, step, model, latency_ms, input_tokens, output_tokens, cached_tokens, "
                "cost_usd, ok, error, tag) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        """A connection that commits on success, rolls back on error, and is always closed."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.execute(
                "CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, ts REAL NOT NULL, step TEXT NOT NULL, "
                "model TEXT NOT NULL, latency_ms REAL NOT NULL, input_tokens INTEGER, output_tokens INTEGER, "
                "cached_tokens INTEGER, cost_usd REAL, ok INTEGER NOT NULL, error TEXT, tag TEXT NOT NULL DEFAULT '')"
            )
            db.execute("CREATE INDEX IF NOT EXISTS calls_ts ON calls (ts)")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()


def format_report(report: TelemetryReport) -> str:
    """Plain text for ``assistant telemetry report``."""
    if not report.steps:
        return f"No model calls were recorded in the last {report.days:g} days. Is telemetry on?"
    lines = [f"Model calls in the last {report.days:g} days:"]
    for stat in report.steps:
        unpriced = f", {stat.unpriced_calls} without a known price" if stat.unpriced_calls else ""
        lines.append(
            f"- {stat.step}: {stat.calls} calls, {stat.failures} failed, typical {stat.p50_ms:.0f} ms, "
            f"slow {stat.p95_ms:.0f} ms, {stat.input_tokens} in / {stat.output_tokens} out tokens, "
            f"${stat.cost_usd:.4f}{unpriced}"
        )
    lines.append(f"Total estimated cost: ${report.total_cost_usd:.4f}")
    if report.cost_per_application_usd is not None:
        lines.append(
            f"Average per job application: ${report.cost_per_application_usd:.4f} over {report.applications} jobs"
        )
    return "\n".join(lines)


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    rank = max(1, math.ceil(pct / 100 * len(sorted_values)))
    return sorted_values[min(rank, len(sorted_values)) - 1]
