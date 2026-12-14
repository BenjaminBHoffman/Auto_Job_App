"""The Ollama backend (spec §6.4): ``POST /api/chat`` with ``format`` set to the step's schema.

Guarantees: one non-streaming request per call; the schema goes in ``format`` (Ollama constrains the output to it);
token counts come from ``prompt_eval_count`` and ``eval_count``. A missing model says to pull it; an unreachable
server says to start Ollama. The server is ``OLLAMA_URL`` (default ``http://127.0.0.1:11434``), on the Mac.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from . import net
from .llm import Completion, ModelUnavailable, Request
from .modelref import ModelRef
from .telemetry import Usage

DEFAULT_URL = "http://127.0.0.1:11434"


class OllamaChat:
    sees_schema = True

    def __init__(self, base_url: str | None = None, *, post: Callable[..., net.HttpResponse] = net.post_json) -> None:
        self._base_url = base_url
        self._post = post

    @property
    def base_url(self) -> str:
        return (self._base_url or os.environ.get("OLLAMA_URL") or DEFAULT_URL).rstrip("/")

    def complete(self, ref: ModelRef, request: Request) -> Completion:
        messages = [{"role": "system", "content": request.system}] if request.system else []
        messages += [{"role": message.role, "content": message.content} for message in request.messages]
        body: dict[str, Any] = {"model": ref.model, "messages": messages, "stream": False,
                                "options": {"num_predict": request.max_output_tokens}}
        if request.json_schema is not None:
            body["format"] = request.json_schema
        try:
            response = self._post(f"{self.base_url}/api/chat", body, timeout=request.timeout)
        except net.NetError as exc:
            raise ModelUnavailable(f"Ollama isn't reachable at {self.base_url} ({exc}); "
                                   "start the Ollama app.") from None
        if response.status == 404:
            raise ModelUnavailable(f"Ollama doesn't have {ref.model}; run `ollama pull {ref.model}`.")
        if response.status != 200:
            raise ModelUnavailable(f"Ollama answered {response.status}.")
        try:
            data = response.json()
            text = str(data["message"]["content"])
        except (ValueError, KeyError, TypeError):
            raise ModelUnavailable("Ollama's reply had no message.") from None
        usage = Usage(int(data.get("prompt_eval_count") or 0), int(data.get("eval_count") or 0), 0)
        return Completion(text, usage)
