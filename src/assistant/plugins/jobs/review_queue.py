"""The review queue (FR-G10; spec §7.6): one JSON per job that waits for the owner.

Guarantees:
- Each item holds the job, its adapter, the reasons it waits, notes, the resume used, every fill (field, value, tier,
  source), the owner's overrides, and a screenshot. Items are written atomically at chmod 600, since fills hold
  personal values.
- Approving records a review for the adapter's trust streak: clean when the owner corrected nothing the applier had
  filled from their data or drafted (FR-G9). Overrides that answer unresolved or always-ask fields aren't corrections.
- Skipping and marking applied update the history, so the job is never offered again (FR-G12).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ...core.actionlog import ActionLog
from ...core.fsutil import PRIVATE, read_json, write_json
from .history import History


@dataclass
class QueueItem:
    key: str
    job: dict[str, Any]
    adapter: str
    reasons: list[str]
    notes: list[str]
    resume_pdf: str
    resume_ok: bool
    fills: list[dict[str, Any]]
    screenshot: str = ""
    overrides: dict[str, Any] = field(default_factory=dict)
    status: str = "waiting"
    created: str = ""
    updated: str = ""


class ReviewQueue:
    def __init__(self, folder: Path, *, history: History, log: ActionLog | None = None) -> None:
        self.folder = Path(folder)
        self.history = history
        self.log = log

    def save(self, item: QueueItem) -> QueueItem:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        item.created = item.created or now
        item.updated = now
        write_json(self._path(item.key), asdict(item), mode=PRIVATE)
        return item

    def get(self, key: str) -> QueueItem | None:
        data = read_json(self._path(key), None)
        return QueueItem(**data) if data else None

    def items(self, status: str | None = None) -> list[QueueItem]:
        found = [QueueItem(**read_json(path, {})) for path in sorted(self.folder.glob("*.json"))]
        return sorted((item for item in found if status is None or item.status == status), key=lambda i: i.created)

    def approve(self, key: str, overrides: Mapping[str, Any] | None = None) -> QueueItem:
        item = self._require(key)
        changes = dict(overrides or {})
        edited = any(fill["key"] in changes and fill["tier"] in ("data", "generated") and changes[fill["key"]] !=
                     fill["value"] for fill in item.fills)
        item.overrides.update(changes)
        item.status = "approved"
        self.history.set_status(key, "approved")
        self.history.record_review(item.adapter, clean=not edited)
        self._record("approve", key, edited=edited)
        return self.save(item)

    def skip(self, key: str) -> QueueItem:
        item = self._require(key)
        item.status = "skipped"
        self.history.set_status(key, "skipped")
        self._record("skip", key)
        return self.save(item)

    def mark_applied(self, key: str) -> QueueItem:
        """The owner applied some other way."""
        item = self._require(key)
        item.status = "applied"
        self.history.set_status(key, "submitted")
        self._record("mark_applied", key)
        return self.save(item)

    def submitted(self, key: str) -> None:
        item = self.get(key)
        if item is not None:
            item.status = "applied"
            self.save(item)

    def _require(self, key: str) -> QueueItem:
        item = self.get(key)
        if item is None:
            raise KeyError(f"No application for {key!r} is waiting for review.")
        return item

    def _record(self, action: str, key: str, **details: Any) -> None:
        if self.log is not None:
            self.log.record("jobs", f"review.{action}", job=key, **details)

    def _path(self, key: str) -> Path:
        return self.folder / f"{key.replace(':', '__').replace('/', '_')}.json"
