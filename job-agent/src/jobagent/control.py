"""Coordination between the ways a run can start (the schedule, the terminal, the voice window).

    run_lock      one run at a time: two runs would share one browser profile and could apply to the same job
    pause/resume  stop applying for a while; discovery and your review queue keep working
    last run      when the last run finished and what it did, for `jobagent status` and the voice window
"""
from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path

LOCK_FILE, PAUSE_FILE, LAST_RUN_FILE = "run.lock", "pause.json", "last_run.json"


class RunInProgress(RuntimeError):
    """Another run, often the scheduled one, holds the lock."""


@contextlib.contextmanager
def run_lock(data: Path):
    data.mkdir(parents=True, exist_ok=True)
    handle = open(data / LOCK_FILE, "a+")
    try:
        try:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:                       # Windows
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as e:
                raise RunInProgress("another run is in progress") from e
        except OSError as e:
            raise RunInProgress("another run is in progress") from e
        yield
    finally:
        handle.close()                            # closing releases the lock, even after a crash


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def paused_until(data: Path) -> float | None:
    until = _read(data / PAUSE_FILE).get("until")
    return until if until and until > time.time() else None


def pause(data: Path, days: float) -> float:
    until = time.time() + days * 86400
    data.mkdir(parents=True, exist_ok=True)
    (data / PAUSE_FILE).write_text(json.dumps({"until": until}), encoding="utf-8")
    return until


def resume(data: Path) -> None:
    (data / PAUSE_FILE).unlink(missing_ok=True)


def record_run(data: Path, counts: dict[str, int]) -> None:
    data.mkdir(parents=True, exist_ok=True)
    (data / LAST_RUN_FILE).write_text(json.dumps({"finished": time.time(), **counts}), encoding="utf-8")


def last_run(data: Path) -> dict | None:
    return _read(data / LAST_RUN_FILE) or None
