"""Triggers: poll every capability for news and deliver each event once (FR-E1, NFR-7.2).

Why: the owner should hear about an interview request or a strong new match soon after it happens, but never twice,
and a hiccup in one source (an inbox timeout) must not silence the others.

Guarantees:
- Sources are named ``watch(since)`` functions: every capability's ``watch``, plus extra checks such as the weekly
  reflection. ``since`` is the time of that source's last successful check, or a day back on its first.
- An event's key is ``<source>:<event.id>`` and is delivered once: seen keys are kept in ``data/watch.json`` (the
  latest 2,000), so a restart doesn't repeat them.
- ``notify`` events go to ``deliver``, which speaks them in the window and sends them as notifications. ``info``
  events are only marked seen; they reach the owner in their capability's section of the morning brief.
- One failing source never stops the others: its error is logged and its ``since`` stays put, so nothing in its
  window is skipped. A delivery that raises isn't marked seen, and the source is asked again from the same point.
- Sources run in parallel (at most 4 at once, NFR-4.5), and whatever they record in the action log is attributed to
  ``schedule``.

Security assumptions: event text comes from capabilities, built from scrubbed data; the window escapes it.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .actionlog import carry_context, source
from .fsutil import read_json, write_json
from .plugin import Event

log = logging.getLogger(__name__)

WatchFn = Callable[[datetime], Sequence[Event]]


@dataclass(frozen=True)
class Delivered:
    key: str
    source: str
    event: Event


class Watcher:
    def __init__(
        self,
        sources: Sequence[tuple[str, WatchFn]],
        state_path: Path,
        *,
        deliver: Callable[[str, Event], None],
        clock: Callable[[], datetime] | None = None,
        max_keys: int = 2000,
        workers: int = 4,
        first_look: timedelta = timedelta(days=1),
    ) -> None:
        names = [name for name, _watch in sources]
        if len(set(names)) != len(names):
            raise ValueError("Each watched source needs its own name.")
        self._sources = list(sources)
        self.state_path = Path(state_path)
        self._deliver = deliver
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._max_keys = max_keys
        self._workers = workers
        self._first_look = first_look
        self._lock = threading.Lock()

    def check(self) -> list[Delivered]:
        """One pass over every source. Returns the events seen for the first time (delivered, or info)."""
        with self._lock:
            now = self._clock()
            state = read_json(self.state_path, {"since": {}, "seen": []})
            since_by: dict[str, str] = dict(state.get("since") or {})
            seen: list[str] = list(state.get("seen") or [])
            known = set(seen)
            starts = {
                name: datetime.fromisoformat(since_by[name]) if since_by.get(name) else now - self._first_look
                for name, _watch in self._sources
            }
            fresh: list[Delivered] = []
            for name, events in self._gather(starts).items():
                complete = events is not None
                for event in events or []:
                    key = f"{name}:{event.id}"
                    if key in known:
                        continue
                    if event.level == "notify":
                        try:
                            self._deliver(name, event)
                        except Exception:
                            log.exception("Delivering %s failed; the next check will try it again.", key)
                            complete = False
                            continue
                    known.add(key)
                    seen.append(key)
                    fresh.append(Delivered(key, name, event))
                since_by[name] = (now if complete else starts[name]).isoformat()
            write_json(self.state_path, {"since": since_by, "seen": seen[-self._max_keys :]})
            return fresh

    def run(self, interval_minutes: float, stop: threading.Event) -> None:
        """Check every ``interval_minutes`` until ``stop`` is set. A failed pass is logged and retried."""
        while not stop.is_set():
            try:
                self.check()
            except Exception:
                log.exception("The watcher's check failed; it will try again in %g minutes.", interval_minutes)
            stop.wait(interval_minutes * 60)

    def _gather(self, starts: dict[str, datetime]) -> dict[str, list[Event] | None]:
        def look(watch: WatchFn, since: datetime) -> list[Event]:
            with source("schedule"):
                return list(watch(since))

        results: dict[str, list[Event] | None] = {}
        with ThreadPoolExecutor(max_workers=max(1, min(self._workers, len(self._sources)))) as pool:
            futures = {name: pool.submit(carry_context(look), watch, starts[name]) for name, watch in self._sources}
            for name, future in futures.items():
                try:
                    results[name] = future.result()
                except Exception:
                    log.exception("The %s check failed; next time it will look again from the same point.", name)
                    results[name] = None
        return results
