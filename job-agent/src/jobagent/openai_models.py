"""OpenAI models, such as GPT-6.2 Sol for tailoring and GPT-6 Luna for quick steps.

    openai/<model>[@effort]   OpenAI's Responses API with an API key (OPENAI_API_KEY in ~/job-search/.env).
                              Your system prompt goes in as the instructions, word for word. Structured steps use
                              strict JSON Schema output, and LaTeX mode's company research uses OpenAI's web search
                              tool. Requests are sent with store=false, so OpenAI doesn't keep the responses for
                              later retrieval.
    codex/<model>[@effort]    The Codex CLI (`codex exec`) signed in with your ChatGPT plan: no API key, and usage
                              counts against the plan. Codex keeps its own agent instructions, so your system prompt
                              opens the task instead. Each call runs in an empty temporary folder with a read-only
                              sandbox and no saved session.

@effort is the reasoning effort: low, medium, high, xhigh, or max (and none, on GPT-6 Luna only).
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)

OPENAI, CODEX = "openai/", "codex/"
CODEX_BIN: str | None = None        # set in tests; otherwise $JOBAGENT_CODEX_BIN, then "codex" on PATH
RETRYABLE = {429, 500, 502, 503, 504}


def base_url() -> str:
    return os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")


def codex_bin() -> str:
    return CODEX_BIN or os.environ.get("JOBAGENT_CODEX_BIN") or "codex"


def strict(node):
    """A JSON Schema in the form OpenAI's strict mode accepts: every object lists all of its properties as
    required and allows no others, and annotations such as defaults are dropped. Property names are kept as they
    are, including ones called "title"."""
    if isinstance(node, list):
        return [strict(x) for x in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for key, value in node.items():
        if key == "properties" and isinstance(value, dict):
            out[key] = {name: strict(sub) for name, sub in value.items()}
        elif key in ("default", "title", "examples"):
            continue
        else:
            out[key] = strict(value)
    if out.get("type") == "object" or "properties" in out:
        out["required"] = list(out.get("properties", {}))
        out["additionalProperties"] = False
    return out


# ---------- The API ----------

def _key() -> str:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("OPENAI_API_KEY isn't set; put it in ~/job-search/.env (SETUP.md steps 2.3 and 4)")
    return key


def _error_message(detail: str) -> str:
    try:
        return json.loads(detail)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return detail[:300]


def _request(body: dict, timeout: float = 900, attempts: int = 4) -> dict:
    from .llm import PlanLimitReached
    data = json.dumps(body).encode()
    for attempt in range(attempts):
        request = urllib.request.Request(f"{base_url()}/responses", data=data, method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "Authorization": f"Bearer {_key()}"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:1000]
            if "insufficient_quota" in detail:     # out of credit: stop the run, like a plan's usage limit
                raise PlanLimitReached("your OpenAI API credit is used up; add more at platform.openai.com") from None
            if e.code in RETRYABLE and attempt + 1 < attempts:
                time.sleep(2 ** attempt)
                continue
            if e.code == 401:
                raise RuntimeError("OpenAI rejected the API key; check OPENAI_API_KEY in ~/job-search/.env") from None
            raise RuntimeError(f"OpenAI returned {e.code}: {_error_message(detail)}") from None
        except (urllib.error.URLError, OSError) as e:
            if attempt + 1 < attempts:
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError(f"Can't reach OpenAI at {base_url()}: {e}") from e
    raise RuntimeError("OpenAI didn't answer")


def _output_text(data: dict) -> str:
    parts = []
    for item in data.get("output") or []:
        if item.get("type") != "message":
            continue                              # reasoning summaries and web-search calls
        for content in item.get("content") or []:
            if content.get("type") == "output_text":
                parts.append(content.get("text", ""))
            elif content.get("type") == "refusal":
                log.warning("the model declined: %s", str(content.get("refusal", ""))[:200])
    if data.get("status") == "incomplete":       # usually max_output_tokens; reasoning counts toward it
        log.warning("OpenAI stopped early: %s", (data.get("incomplete_details") or {}).get("reason", "unknown"))
    return "".join(parts)


def respond(model: str, effort: str | None, instructions: str, input_, schema: dict | None = None,
            max_tokens: int = 4000, web_search: bool = False) -> str:
    """One Responses API call. input_ is the user's text, or a list of {"role", "content"} turns."""
    body: dict = {"model": model.removeprefix(OPENAI), "instructions": instructions, "input": input_,
                  "max_output_tokens": max_tokens, "store": False}
    if effort:
        body["reasoning"] = {"effort": effort}
    if schema is not None:
        body["text"] = {"format": {"type": "json_schema", "name": "output", "strict": True,
                                   "schema": strict(schema)}}
    if web_search:
        body["tools"] = [{"type": "web_search"}]
    return _output_text(_request(body))


# ---------- The Codex CLI ----------

def codex(model: str, effort: str | None, instructions: str, user: str, schema: dict | None = None,
          web_search: bool = False, timeout: int = 900) -> str:
    """One `codex exec` run. The reply is the final message Codex writes with -o."""
    from .llm import _LIMIT, PlanLimitReached
    prompt = f"{instructions}\n\n---\n\n{user}" if instructions else user
    with tempfile.TemporaryDirectory() as folder:
        reply_path = Path(folder) / "reply.txt"
        command = [codex_bin(), *(["--search"] if web_search else []), "exec", "--model",
                   model.removeprefix(CODEX), "--sandbox", "read-only", "--ephemeral", "--skip-git-repo-check",
                   "-o", str(reply_path)]
        if effort:
            command += ["-c", f"model_reasoning_effort={effort}"]
        if schema is not None:
            schema_path = Path(folder) / "schema.json"
            schema_path.write_text(json.dumps(strict(schema)), encoding="utf-8")
            command += ["--output-schema", str(schema_path)]
        command.append("-")                        # the prompt comes from stdin
        try:
            proc = subprocess.run(command, input=prompt, cwd=folder, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout)
        except FileNotFoundError as e:
            raise RuntimeError(f"{codex_bin()!r} isn't installed or isn't on PATH; see SETUP.md step 2.3") from e
        reply = reply_path.read_text(encoding="utf-8", errors="replace").strip() if reply_path.exists() else ""
    if proc.returncode != 0:
        message = (proc.stderr or proc.stdout).strip()[-400:] or f"exit code {proc.returncode}"
        if _LIMIT.search(message):
            raise PlanLimitReached(message)
        raise RuntimeError(f"Codex: {message}")
    return reply
