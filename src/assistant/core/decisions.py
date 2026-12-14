"""The decision-model client: ``POST /v1/systemone`` (spec §6.5).

A decision model answers typed questions about a state with probabilities, in one forward pass, without generating
text. Verified against llama.cpp's announcement of the endpoint (PR 29818): a request holds a ``state`` and named
``questions`` (``choice`` with ``criteria`` mapping each option to an optional description; ``noul`` for yes or
no); the response holds ``answers`` by question name (``choice``, ``probabilities``, and ``confidence``; or
``noul``, the probability of yes).

Guarantees:
- Questions go in batches of at most 32 per request, and every question must come back answered, or the call raises
  ``DecisionError``, so a caller can fall back to a language model (spec §6.4).
- The server is ``KEV_URL`` (default ``http://127.0.0.1:9931``), on the Mac, so nothing here leaves it.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from . import net
from .telemetry import Telemetry

DEFAULT_URL = "http://127.0.0.1:9931"
BATCH = 32


class DecisionError(RuntimeError):
    """The decision model couldn't answer; the message says why."""


@dataclass(frozen=True)
class Choice:
    choice: str
    confidence: float
    probabilities: dict[str, float]


class Decisions:
    def __init__(self, url: str | None = None, *, post: Callable[..., net.HttpResponse] = net.post_json,
                 telemetry: Telemetry | None = None, timeout: float = 60) -> None:
        self.url = (url or os.environ.get("KEV_URL") or DEFAULT_URL).rstrip("/")
        self._post = post
        self._telemetry = telemetry
        self._timeout = timeout

    def ask(self, state: str, questions: Mapping[str, Mapping[str, Any]], *, model: str = "default",
            step: str = "decision") -> dict[str, dict[str, Any]]:
        """Every question's answer, by name."""
        names = list(questions)
        answers: dict[str, dict[str, Any]] = {}
        for start in range(0, len(names), BATCH):
            batch = {name: dict(questions[name]) for name in names[start : start + BATCH]}
            body: dict[str, Any] = {"state": state, "questions": batch}
            if model and model != "default":
                body["model"] = model
            answers.update(self._call(body, step=step, model=model))
        missing = [name for name in names if name not in answers]
        if missing:
            raise DecisionError(f"The decision model left {len(missing)} question(s) unanswered.")
        return answers

    def choice(self, state: str, instructions: str, options: Mapping[str, str | None], *,
               model: str = "default", step: str = "decision") -> Choice:
        answer = self.ask(state, {"q": {"type": "choice", "instructions": instructions, "criteria": dict(options)}},
                          model=model, step=step)["q"]
        return _choice(answer)

    def _call(self, body: dict[str, Any], *, step: str, model: str) -> dict[str, dict[str, Any]]:
        def send() -> net.HttpResponse:
            return self._post(f"{self.url}/v1/systemone", body, timeout=self._timeout)

        try:
            if self._telemetry is not None:
                with self._telemetry.timed(step, f"kev/{model}"):
                    response = send()
            else:
                response = send()
        except net.NetError as exc:
            raise DecisionError(f"The decision model at {self.url} couldn't be reached ({exc}).") from None
        if response.status != 200:
            raise DecisionError(f"The decision model answered {response.status}.")
        try:
            answers = response.json()["answers"]
        except (ValueError, KeyError, TypeError):
            raise DecisionError("The decision model's reply had no answers.") from None
        if not isinstance(answers, dict):
            raise DecisionError("The decision model's reply had no answers.")
        return {str(name): answer for name, answer in answers.items() if isinstance(answer, dict)}


def _choice(answer: Mapping[str, Any]) -> Choice:
    try:
        return Choice(str(answer["choice"]), float(answer.get("confidence", 0.0)),
                      {str(k): float(v) for k, v in dict(answer.get("probabilities") or {}).items()})
    except (KeyError, TypeError, ValueError):
        raise DecisionError("The decision model's choice answer was malformed.") from None


def noul(answer: Mapping[str, Any]) -> float:
    """The probability of yes in a yes-or-no answer."""
    try:
        return float(answer["noul"])
    except (KeyError, TypeError, ValueError):
        raise DecisionError("The decision model's yes-or-no answer was malformed.") from None


def choice_of(answer: Mapping[str, Any]) -> Choice:
    return _choice(answer)
