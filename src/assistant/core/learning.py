"""Learning from experience (FR-C5, optional): Hindsight banks, recall, weekly suggestions, and consent.

Verified against Hindsight's client documentation: ``Hindsight(base_url=…)``, with ``retain(bank_id=…,
content=…, context=…)``, ``recall(bank_id=…, query=…)``, and ``reflect(bank_id=…, query=…)``.

Guarantees:
- Outcomes go to a ``jobs`` bank and notes to an ``assistant`` bank. A failing Hindsight is logged and never
  stops the caller (NFR-7.2). Hindsight runs on the Mac with the local model (NFR-1.6).
- Every ``reflect_every_days`` (7), Hindsight is asked what separated applications that led somewhere from the
  rest; up to 3 suggestions are kept as pending in ``data/insights.json``.
- Nothing changes without consent: accepting a suggestion makes it a memory (and so part of fit scoring);
  dismissing drops it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .fsutil import read_json, write_json
from .memory import Memory
from .plugin import Event, Reply

log = logging.getLogger(__name__)
REFLECT = ("Looking at these job application outcomes, what separated the applications that led somewhere "
           "(interviews, assessments, offers) from the rest? Give at most three short, concrete suggestions about "
           "which jobs to apply to, as a list.")
LIMIT = 3


class LearningError(RuntimeError):
    """Learning couldn't start; the message says how to fix it."""


class Learning:
    def __init__(self, client: Any, *, memory: Memory | None, insights: Path, every_days: float = 7,
                 clock: Callable[[], datetime] = lambda: datetime.now().astimezone()) -> None:
        self.client = client
        self.memory = memory
        self.insights = Path(insights)
        self.every = timedelta(days=every_days)
        self.clock = clock

    @staticmethod
    def connect(url: str, **options: Any) -> Learning:
        try:
            from hindsight_client import Hindsight  # type: ignore[import-not-found]
        except ImportError:
            raise LearningError("Learning is on, but the Hindsight client isn't installed: run "
                                "`pip install hindsight-client`.") from None
        return Learning(Hindsight(base_url=url), **options)

    def retain(self, bank: str, text: str, *, context: str = "") -> None:
        try:
            self.client.retain(bank_id=bank, content=text, context=context)
        except Exception as exc:
            log.warning("Hindsight didn't keep an experience: %s", exc)

    def recall(self, query: str, k: int = 3) -> list[str]:
        try:
            found = self.client.recall(bank_id="assistant", query=query)
        except Exception as exc:
            log.warning("Hindsight's recall failed: %s", exc)
            return []
        return _texts(found)[:k]

    def due(self) -> bool:
        last = read_json(self.insights, {}).get("reflected")
        return last is None or self.clock() - datetime.fromisoformat(last) >= self.every

    def reflect(self) -> list[str]:
        """Ask Hindsight for suggestions, keep up to 3 as pending, and return their texts."""
        try:
            answer = self.client.reflect(bank_id="jobs", query=REFLECT)
        except Exception as exc:
            log.warning("Hindsight's reflection failed: %s", exc)
            return []
        texts = _suggestions(_text(answer))
        data = read_json(self.insights, {"suggestions": []})
        known = data.setdefault("suggestions", [])
        number = max((item["n"] for item in known), default=0)
        created = self.clock().isoformat(timespec="seconds")
        for text in texts:
            number += 1
            known.append({"n": number, "text": text, "status": "pending", "created": created})
        data["reflected"] = created
        write_json(self.insights, data)
        return texts

    def watch(self, since: datetime) -> list[Event]:
        if not self.due():
            return []
        found = self.reflect()
        if not found:
            return []
        return [Event(f"learning:{self.clock().date().isoformat()}",
                      f"I have {len(found)} new suggestion{'s' if len(found) != 1 else ''} from your job search.")]

    def pending(self) -> list[dict[str, Any]]:
        return [item for item in read_json(self.insights, {}).get("suggestions", []) if item["status"] == "pending"]

    def pending_texts(self) -> list[str]:
        return [f"{item['n']}. {item['text']}" for item in self.pending()]

    def describe(self) -> Reply:
        waiting = self.pending()
        if not waiting:
            return Reply("I don't have any suggestions yet. They come once a week, after enough applications.")
        return Reply(f"I have {len(waiting)} suggestion{'s' if len(waiting) != 1 else ''}. Say \"accept suggestion "
                     "1\" to make one part of how I score jobs, or \"dismiss\" it.", "\n".join(self.pending_texts()))

    def decide(self, verb: str, number: int | None) -> Reply:
        data = read_json(self.insights, {"suggestions": []})
        item = next((s for s in data.get("suggestions", []) if s["n"] == number and s["status"] == "pending"), None)
        if item is None:
            return Reply("There's no pending suggestion with that number. Say \"what have you learned\" for the list.")
        accept = verb.strip().lower() == "accept"
        item["status"] = "accepted" if accept else "dismissed"
        write_json(self.insights, data)
        if accept and self.memory is not None:
            self.memory.add(item["text"])
        return Reply("Okay, I'll use that from now on." if accept else "Okay, I've dropped that suggestion.")


def _text(answer: Any) -> str:
    if isinstance(answer, str):
        return answer
    for name in ("text", "answer", "content"):
        value = answer.get(name) if isinstance(answer, dict) else getattr(answer, name, None)
        if isinstance(value, str):
            return value
    return str(answer or "")


def _texts(found: Any) -> list[str]:
    items = found.get("results") if isinstance(found, dict) else getattr(found, "results", found)
    texts = []
    for item in items or []:
        text = item if isinstance(item, str) else _text(item)
        if text.strip():
            texts.append(" ".join(text.split()))
    return texts


def _suggestions(text: str) -> list[str]:
    lines = [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip() for line in text.splitlines()]
    listed = [line for line, raw in zip(lines, text.splitlines(), strict=False)
              if line and re.match(r"^\s*(?:[-*•]|\d+[.)])\s+", raw)]
    chosen = listed or [part.strip() for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()]
    return [line[:300] for line in chosen[:LIMIT]]
