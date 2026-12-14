"""Control of job runs: one at a time, pausing and resuming, and the last run's summary (FR-G14).

Why: two runs at once could submit the same application twice, and the owner must be able to say "pause applying for
three days" and have it hold, while searching goes on.

Guarantees:
- ``RunLock`` takes an exclusive, non-blocking lock on ``data/jobs/run.lock``. The operating system releases it if
  the run crashes, so a dead run never blocks the next one. A second run is refused with the time the first started.
- ``Pause`` stores the end of a pause in ``pause.json``; a pause that has ended counts as no pause.
- The last run's summary is written atomically to ``last_run.json``.
"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from ...core.fsutil import read_json, write_json


class AlreadyRunning(RuntimeError):
    """Another job run holds the lock. The message says when it started."""


class RunLock:
    def __init__(self, path: Path, *, clock: Callable[[], datetime] | None = None) -> None:
        self.path = Path(path)
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._fd: int | None = None

    def __enter__(self) -> Self:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            started = os.pread(fd, 200, 0).decode("utf-8", "replace").strip() or "an unknown time"
            os.close(fd)
            message = f"A job run is already going (it started {started}). Wait for it to finish."
            raise AlreadyRunning(message) from None
        os.ftruncate(fd, 0)
        os.pwrite(fd, self._clock().isoformat(timespec="seconds").encode("utf-8"), 0)
        self._fd = fd
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        if self._fd is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None


class Pause:
    def __init__(self, path: Path, *, clock: Callable[[], datetime] | None = None) -> None:
        self.path = Path(path)
        self._clock = clock or (lambda: datetime.now().astimezone())

    def pause(self, days: float) -> datetime:
        if days <= 0:
            raise ValueError("Pause for at least part of a day, such as 1 or 0.5.")
        until = self._clock() + timedelta(days=days)
        write_json(self.path, {"until": until.isoformat(timespec="seconds")})
        return until

    def resume(self) -> None:
        self.path.unlink(missing_ok=True)

    def paused_until(self) -> datetime | None:
        """When applying resumes, or ``None`` when it isn't paused."""
        stored = read_json(self.path, {}).get("until")
        if not stored:
            return None
        until = datetime.fromisoformat(stored)
        return until if until > self._clock() else None


def save_last_run(path: Path, summary: Mapping[str, Any]) -> None:
    write_json(path, dict(summary))


def last_run(path: Path) -> dict[str, Any] | None:
    found = read_json(path, None)
    return found if isinstance(found, dict) else None
