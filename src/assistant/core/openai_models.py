"""OpenAI, through the Responses API, and the Codex CLI (spec §6.3).

Why: OpenAI is the only paid provider in the default setup: GPT-6.2 Sol tailors resumes and drafts answers, and
GPT-6 Luna backs up the brain. This is the only module that talks to it, so a change in its API is fixed here.

Guarantees:
- Requests use ``store: false`` (NFR-1.4). The key is read from ``OPENAI_API_KEY`` when a call is made and is sent
  only in the ``Authorization`` header to ``OPENAI_BASE_URL``. It never appears in a log or an error message, and
  provider messages are scrubbed before they're shown.
- Only the final answer is read: the ``output_text`` parts of ``message`` items whose ``phase`` is absent or
  ``final_answer`` (GPT-6 models can also send commentary messages). Refusals and incomplete responses are logged
  and count as nothing usable, so a truncated reply is never used (NFR-3.3).
- Billing problems raise ``PlanLimitReached`` at once, without a retry. OpenAI reports them on HTTP 429, like rate
  limits, with ``type: insufficient_quota`` and a specific ``code`` (``credit_balance_exhausted``, a spend limit, or
  a usage limit), so they are told apart before any retry. Other 429s, and 500, 502, 503, and 504, are retried with
  exponential backoff, at most 4 attempts in all, honoring ``Retry-After``. A request that timed out is not retried,
  because it may already have been processed and billed. A 401 names the key as the problem.
- The Codex route runs ``codex exec`` read-only and ephemeral, in an empty temporary folder, with the prompt on
  stdin. The child process gets no ``OPENAI_API_KEY``, so the route can only use the ChatGPT plan it was chosen
  for. Usage comes from the ``turn.completed`` events that ``--json`` prints.

Security assumptions: prompts arrive already scrubbed, with untrusted text marked as data. This module adds nothing
to them beyond each provider's own request format.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import net
from .llm import Completion, LLMError, Message, ModelAuthError, ModelUnavailable, PlanLimitReached, Request
from .modelref import ModelRef
from .redact import scrub
from .telemetry import Usage

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.openai.com/v1"
RETRYABLE = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER = 60.0
BILLING_CODES = frozenset(
    {
        "insufficient_quota",
        "credit_balance_exhausted",
        "organization_spend_limit_exceeded",
        "project_spend_limit_exceeded",
        "api_key_spend_limit_exceeded",
        "organization_usage_limit_exceeded",
    }
)
_CODEX_LIMIT = re.compile(r"usage limit|limit (?:has been )?reached|quota|exceeded your", re.IGNORECASE)
_CODEX_AUTH = re.compile(r"not (?:logged|signed) in|please (?:log|sign) in|unauthori[sz]ed|\b401\b", re.IGNORECASE)


class OpenAIResponses:
    """``openai/<model>[@effort]``: the Responses API, ``POST {base}/responses``."""

    sees_schema = True

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        max_attempts: int = 4,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._max_attempts = max_attempts
        self._sleep = sleep

    def complete(self, ref: ModelRef, request: Request) -> Completion:
        key = (self._api_key or os.environ.get("OPENAI_API_KEY") or "").strip()
        if not key:
            raise ModelAuthError(
                "OPENAI_API_KEY isn't set. Add it to ~/assistant-home/.env (chmod 600), or take OpenAI models out "
                "of the settings."
            )
        base = (self._base_url or os.environ.get("OPENAI_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        body = _body(ref, request)
        headers = {"Authorization": f"Bearer {key}"}
        attempt = 0
        while True:
            attempt += 1
            try:
                response = net.post_json(f"{base}/responses", body, headers=headers, timeout=request.timeout)
            except net.NetError as exc:
                if exc.timeout:
                    raise ModelUnavailable(
                        f"OpenAI didn't answer within {request.timeout:g} s. It wasn't retried, because the request "
                        "may already have been processed and billed."
                    ) from exc
                if attempt >= self._max_attempts:
                    raise ModelUnavailable(f"Couldn't reach OpenAI at {base} after {attempt} tries: {exc}") from exc
                self._sleep(_delay(attempt, None))
                continue
            if response.status == 200:
                return _read(response)
            error = _ErrorInfo.of(response)
            if response.status == 401:
                raise ModelAuthError(
                    "OpenAI rejected the API key (401). Check OPENAI_API_KEY in ~/assistant-home/.env, or create a "
                    "new key at https://platform.openai.com/api-keys."
                )
            if error.is_billing:
                raise PlanLimitReached(
                    f"OpenAI can't bill this account ({error.code or error.type}): {error.message} Add credit or "
                    "raise the limit at https://platform.openai.com/settings/organization/billing, then run it again."
                )
            if response.status in RETRYABLE and attempt < self._max_attempts:
                self._sleep(_delay(attempt, response.header("Retry-After")))
                continue
            raise LLMError(f"OpenAI returned {response.status}: {error.message}")


@dataclass(frozen=True)
class _ErrorInfo:
    type: str
    code: str
    message: str

    @classmethod
    def of(cls, response: net.HttpResponse) -> _ErrorInfo:
        try:
            data = response.json()
        except ValueError:
            data = None
        error = data.get("error") if isinstance(data, dict) else None
        if not isinstance(error, dict):
            text = response.body.decode("utf-8", errors="replace").strip()[:300]
            return cls("", "", scrub(text) or "(no details)")
        return cls(str(error.get("type") or ""), str(error.get("code") or ""), scrub(str(error.get("message") or "")))

    @property
    def is_billing(self) -> bool:
        return self.type == "insufficient_quota" or self.code in BILLING_CODES


def _body(ref: ModelRef, request: Request) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": ref.model,
        "instructions": request.system,
        "input": _input(request.messages),
        "max_output_tokens": request.max_output_tokens,
        "store": False,
    }
    if ref.effort:
        body["reasoning"] = {"effort": ref.effort}
    if request.json_schema is not None:
        body["text"] = {
            "format": {
                "type": "json_schema",
                "name": request.schema_name,
                "strict": True,
                "schema": request.json_schema,
            }
        }
    if request.web_search:
        body["tools"] = [{"type": "web_search"}]
    return body


def _input(messages: tuple[Message, ...]) -> str | list[dict[str, str]]:
    if len(messages) == 1 and messages[0].role == "user":
        return messages[0].content
    return [{"role": message.role, "content": message.content} for message in messages]


def _read(response: net.HttpResponse) -> Completion:
    try:
        data = response.json()
    except ValueError as exc:
        raise LLMError("OpenAI sent a reply this assistant can't read.") from exc
    if not isinstance(data, dict):
        raise LLMError("OpenAI sent a reply this assistant can't read.")
    parts: list[str] = []
    for item in data.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        if item.get("phase") not in (None, "final_answer"):
            continue
        for part in item.get("content") or []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "output_text":
                parts.append(str(part.get("text") or ""))
            elif part.get("type") == "refusal":
                log.warning("OpenAI refused: %s", scrub(str(part.get("refusal") or ""))[:300])
    if data.get("status") == "incomplete":
        reason = (data.get("incomplete_details") or {}).get("reason") or "no reason given"
        log.warning("OpenAI's response was incomplete (%s), so it wasn't used.", reason)
        parts = []
    raw = data.get("usage")
    usage = None
    if isinstance(raw, dict):
        details = raw.get("input_tokens_details") or {}
        usage = Usage(
            int(raw.get("input_tokens") or 0),
            int(raw.get("output_tokens") or 0),
            int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0,
        )
    return Completion("".join(parts), usage)


def _delay(attempt: int, retry_after: str | None) -> float:
    if retry_after:
        try:
            return min(max(float(retry_after), 0.0), MAX_RETRY_AFTER)
        except ValueError:
            pass
    return float(2 ** (attempt - 1))


class CodexCLI:
    """``codex/<model>[@effort]``: the Codex CLI, on the owner's ChatGPT plan instead of the API key."""

    sees_schema = True

    def __init__(self, *, binary: str | None = None) -> None:
        self._binary = binary

    def complete(self, ref: ModelRef, request: Request) -> Completion:
        binary = self._binary or os.environ.get("ASSISTANT_CODEX_BIN") or "codex"
        with tempfile.TemporaryDirectory(prefix="assistant-codex-") as tmp:
            folder = Path(tmp)
            work = folder / "work"
            work.mkdir()
            reply = folder / "reply.txt"
            command = [binary, *(["--search"] if request.web_search else []), "exec", "--model", ref.model,
                       "--sandbox", "read-only", "--ephemeral", "--skip-git-repo-check", "--json", "-o", str(reply)]
            if ref.effort:
                command += ["-c", f"model_reasoning_effort={ref.effort}"]
            if request.json_schema is not None:
                schema_file = folder / "schema.json"
                schema_file.write_text(json.dumps(request.json_schema), encoding="utf-8")
                command += ["--output-schema", str(schema_file)]
            command.append("-")
            env = {name: value for name, value in os.environ.items() if name != "OPENAI_API_KEY"}
            try:
                done = subprocess.run(
                    command, input=_codex_prompt(request), cwd=work, env=env, capture_output=True, text=True,
                    timeout=request.timeout, check=False,
                )
            except FileNotFoundError as exc:
                raise ModelUnavailable(
                    f"The Codex CLI isn't installed (looked for '{binary}'). Install it with "
                    "`npm install -g @openai/codex`, or set ASSISTANT_CODEX_BIN in ~/assistant-home/.env."
                ) from exc
            except subprocess.TimeoutExpired as exc:
                raise ModelUnavailable(f"Codex didn't finish within {request.timeout:g} s.") from exc
            if done.returncode != 0:
                said = _last_line(done.stderr) or _last_line(done.stdout) or "(no message)"
                if _CODEX_LIMIT.search(done.stderr) or _CODEX_LIMIT.search(done.stdout):
                    raise PlanLimitReached(f"Codex says the ChatGPT plan's limit is used up: {said}")
                if _CODEX_AUTH.search(done.stderr) or _CODEX_AUTH.search(done.stdout):
                    raise ModelAuthError("Codex isn't signed in. Run `codex login`, then `assistant doctor`.")
                raise LLMError(f"Codex failed (exit {done.returncode}): {said}")
            text = reply.read_text(encoding="utf-8") if reply.exists() else ""
            return Completion(text, _codex_usage(done.stdout))


def _codex_prompt(request: Request) -> str:
    """Codex keeps its own agent instructions, so the step's system prompt opens the task rather than replacing them."""
    if len(request.messages) == 1:
        conversation = request.messages[0].content
    else:
        conversation = "\n\n".join(
            f"{'User' if message.role == 'user' else 'Assistant'}: {message.content}" for message in request.messages
        )
    return f"{request.system.strip()}\n\n{conversation}" if request.system.strip() else conversation


def _codex_usage(stdout: str) -> Usage | None:
    totals = [0, 0, 0]
    found = False
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "turn.completed" and isinstance(event.get("usage"), dict):
            usage = event["usage"]
            totals[0] += int(usage.get("input_tokens") or 0)
            totals[1] += int(usage.get("output_tokens") or 0)
            totals[2] += int(usage.get("cached_input_tokens") or 0)
            found = True
    return Usage(totals[0], totals[1], totals[2]) if found else None


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return scrub(lines[-1])[:300] if lines else ""
