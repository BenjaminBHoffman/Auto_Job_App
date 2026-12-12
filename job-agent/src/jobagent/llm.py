"""The one place that talks to models, so each step in settings.yaml can run on OpenAI, Claude, or a local model.

    models:
      score: ollama/qwen4                # Ollama on your laptop: no per-token cost
      map_fields: local/qwen4            # any OpenAI-compatible local server (llama-server, LM Studio, vLLM)
      tailor: openai/gpt-6.2-sol@medium  # OpenAI's API with OPENAI_API_KEY; see openai_models.py
      verify: codex/gpt-6-luna@low       # the Codex CLI signed in with your ChatGPT plan: no API key
    Also: claude-opus-5-5@medium (the Claude API), claude-code/<model> (the Claude Code CLI), magnitude/<id>,
    and kev/<model> for the steps that only choose (see decisions.py). "@effort" sets reasoning effort.

Ollama calls use its native /api/chat with `format` set to the step's JSON schema, temperature 0, and an explicit
context window: Ollama's default window can be too small for a resume plus a posting, and it truncates without an
error. Lower num_ctx if `ollama ps` shows the model spilling onto the CPU. OpenAI-compatible servers get the schema as
response_format; their context window is set when you start the server (llama-server -c 16384).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

OLLAMA_OPTIONS = {"temperature": 0, "num_ctx": 16384}
OLLAMA_CHAT_URL = LOCAL_SERVER_URL = MAGNITUDE_URL = ""


def configure_from_env() -> None:
    """Read server addresses from the environment. Runs at import and again after the CLI loads your .env."""
    global OLLAMA_CHAT_URL, LOCAL_SERVER_URL, MAGNITUDE_URL
    MAGNITUDE_URL = os.environ.get("MAGNITUDE_URL", "http://127.0.0.1:10100/inference/v1")   # Magnitude's local API
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
    OLLAMA_CHAT_URL = (host if "://" in host else f"http://{host}") + "/api/chat"
    LOCAL_SERVER_URL = os.environ.get("LOCAL_LLM_URL", "http://localhost:8080/v1")   # llama-server; LM Studio: :1234


configure_from_env()

CLAUDE_CODE = "claude-code/"
OPENAI, CODEX = "openai/", "codex/"
ANTHROPIC_WEB_SEARCH = "web_search_20260209"     # Anthropic's server-side web search tool
CLAUDE_CODE_BIN: str | None = None      # set in tests; otherwise $JOBAGENT_CLAUDE_BIN, then "claude" on PATH
_LIMIT = re.compile(r"usage limit|limit (?:reached|will reset)|hit your (?:usage )?limit|rate.?limit|out of usage", re.I)


class PlanLimitReached(RuntimeError):
    """Claude Code says your plan's usage limit is used up. The run stops; the rest waits for the next run."""


def _claude_bin() -> str:
    return CLAUDE_CODE_BIN or os.environ.get("JOBAGENT_CLAUDE_BIN") or "claude"

T = TypeVar("T", bound=BaseModel)
_claude_client = None


def _claude():
    global _claude_client
    if _claude_client is None:
        import anthropic                  # only needed when some step uses Claude
        _claude_client = anthropic.Anthropic()
    return _claude_client


def _system_text(system: str | list[dict]) -> str:
    """System prompts here are a string, or a list of blocks marked for Claude's prompt cache."""
    return system if isinstance(system, str) else "\n\n".join(block["text"] for block in system)


def _inline_refs(schema: dict) -> dict:
    """Pydantic puts nested models under $defs; inline them so every backend sees one self-contained schema."""
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].rsplit("/", 1)[-1]])
            return {k: walk(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


def _messages(system: str | list[dict], user: str, schema: dict | None) -> list[dict]:
    system_text = _system_text(system)
    if schema is not None:                # restating the schema in the prompt helps local models even under constraints
        system_text += "\n\nRespond with JSON only, matching this schema:\n" + json.dumps(schema)
    return [{"role": "system", "content": system_text}, {"role": "user", "content": user}]


def _post(url: str, body: dict, server: str) -> dict:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=900) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as e:   # e.g. a model that hasn't been pulled or loaded yet
        raise RuntimeError(f"{server} returned {e.code} for {body['model']!r}: {e.read().decode()[:300]}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Can't reach {server} at {url}. Is it running?") from e


def _ollama(model: str, system: str | list[dict], user: str, schema: dict | None, max_tokens: int) -> str:
    body: dict[str, Any] = {"model": model.removeprefix("ollama/"), "stream": False,
                            "messages": _messages(system, user, schema),
                            "options": {**OLLAMA_OPTIONS, "num_predict": max_tokens}}
    if schema is not None:
        body["format"] = schema           # constrains decoding to the schema
    return _post(OLLAMA_CHAT_URL, body, "Ollama")["message"]["content"]


def _openai_compatible(model: str, system: str | list[dict], user: str, schema: dict | None, max_tokens: int,
                       base: str | None = None, label: str = "the local model server") -> str:
    body: dict[str, Any] = {"model": model.removeprefix("local/"), "temperature": 0, "max_tokens": max_tokens,
                            "messages": _messages(system, user, schema)}
    if schema is not None:
        body["response_format"] = {"type": "json_schema",
                                   "json_schema": {"name": "output", "strict": True, "schema": schema}}
    data = _post(f"{(base or LOCAL_SERVER_URL).rstrip('/')}/chat/completions", body, label)
    return data["choices"][0]["message"]["content"] or ""


def _json_in(text: str):
    start, end = text.find("{"), text.rfind("}")
    try:
        return json.loads(text[start:end + 1]) if 0 <= start < end else None
    except ValueError:
        return None


def _claude_code(name: str, effort: str | None, system: str | list[dict], user: str, schema: dict | None = None,
                 web_search: bool = False, timeout: int = 900) -> str:
    """One call through the Claude Code CLI (`claude -p`) signed in with your Claude plan: no API key, and the usage
    counts against your plan's limits instead of API credits. It runs in an empty temporary folder with no tools
    (web search only when asked), no MCP servers, and no saved session, so it behaves like a plain model call."""
    system_text = _system_text(system)
    if schema is not None:                    # also asked for in words, in case structured output isn't honored
        system_text += "\n\nRespond with JSON only, matching this schema:\n" + json.dumps(schema)
    with tempfile.TemporaryDirectory() as folder:
        prompt_file = Path(folder) / "system.txt"      # a file: long prompts can exceed command-line limits
        prompt_file.write_text(system_text, encoding="utf-8")
        command = [_claude_bin(), "-p", "--output-format", "json", "--model", name.removeprefix(CLAUDE_CODE),
                   "--system-prompt-file", str(prompt_file), "--tools", "WebSearch" if web_search else "",
                   "--strict-mcp-config", "--disallowedTools", "mcp__*", "--no-session-persistence",
                   "--permission-prompts", "none", "--max-turns", "12"]
        if web_search:
            command += ["--allowedTools", "WebSearch"]
        if effort:
            command += ["--effort", effort]
        if schema is not None:
            command += ["--json-schema", json.dumps(schema)]
        try:
            proc = subprocess.run(command, input=user, cwd=folder, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout)
        except FileNotFoundError as e:
            raise RuntimeError(f"{_claude_bin()!r} isn't installed or isn't on PATH; see the README section "
                               "'Using your Claude plan instead of an API key'") from e
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        detail = (proc.stderr or proc.stdout).strip()[:300]
        raise RuntimeError(f"claude -p exited with code {proc.returncode}: {detail}") from None
    if isinstance(data, list):                  # a list of messages: the answer is in the last result message
        data = next((m for m in reversed(data) if isinstance(m, dict) and m.get("type") == "result"), {})
    if proc.returncode != 0 or data.get("is_error"):
        message = str(data.get("result") or data.get("subtype") or "the run failed")[:300]
        if _LIMIT.search(message):
            raise PlanLimitReached(message)
        raise RuntimeError(f"Claude Code: {message}")
    if schema is not None:
        out = data.get("structured_output")
        if out is None:
            out = _json_in(data.get("result") or "")
        return json.dumps(out) if out is not None else ""
    return data.get("result") or ""


def provider(model: str) -> str:
    """Who answers a model string: openai, codex, claude-code, decision, local, or anthropic (the Claude API)."""
    name = _split(model)[0]
    for prefix, kind in ((OPENAI, "openai"), (CODEX, "codex"), (CLAUDE_CODE, "claude-code"), ("kev/", "decision")):
        if name.startswith(prefix):
            return kind
    return "local" if _local_backend(name) else "anthropic"


def _split(model: str) -> tuple[str, str | None]:
    """'gpt-6.2-sol@medium' -> ('gpt-6.2-sol', 'medium'). Effort applies to OpenAI and Claude; local models ignore it."""
    name, _, effort = model.partition("@")
    return name, effort or None


def _magnitude(model: str, system: str | list[dict], user: str, schema: dict | None, max_tokens: int) -> str:
    """Magnitude's OpenAI-compatible API. The model id is one listed by GET <MAGNITUDE_URL>/models."""
    return _openai_compatible(model.removeprefix("magnitude/"), system, user, schema, max_tokens,
                              base=MAGNITUDE_URL, label="Magnitude")


def _local_backend(model: str):
    if model.startswith("magnitude/"):
        return _magnitude
    if model.startswith("ollama/"):
        return _ollama
    if model.startswith("local/"):
        return _openai_compatible
    return None


def structured(model: str, system: str | list[dict], user: str, output: type[T], max_tokens: int = 4000) -> T | None:
    """A validated `output` object, or None when the model didn't produce one. Callers fail safe on None: unmapped
    fields come to you, unchecked rewrites revert to your wording, and an unscored posting is left for the next run."""
    name, effort = _split(model)
    if name.startswith((OPENAI, CODEX)):
        from . import openai_models
        schema = _inline_refs(output.model_json_schema())
        if name.startswith(OPENAI):
            raw = openai_models.respond(name, effort, _system_text(system), user, schema, max(max_tokens, 4000))
        else:
            raw = openai_models.codex(name, effort, _system_text(system), user, schema)
        try:
            return output.model_validate_json(raw)
        except ValueError:
            found = _json_in(raw)                 # a reply wrapped in prose or code fences
            try:
                return output.model_validate(found) if found is not None else None
            except ValueError:
                return None
    if name.startswith(CLAUDE_CODE):
        raw = _claude_code(name, effort, system, user, _inline_refs(output.model_json_schema()))
        try:
            return output.model_validate_json(raw)
        except ValueError:
            return None
    if backend := _local_backend(name):
        raw = backend(name, system, user, _inline_refs(output.model_json_schema()), max_tokens)
        try:
            return output.model_validate_json(raw)
        except ValueError:                # malformed JSON or schema violations (pydantic's errors are ValueErrors)
            return None
    if effort is None:
        response = _claude().messages.parse(model=name, max_tokens=max_tokens, system=system,
                                            messages=[{"role": "user", "content": user}], output_format=output)
        return response.parsed_output
    from anthropic import transform_schema   # same schema conversion that messages.parse() applies
    response = _claude().messages.create(
        model=name, max_tokens=max_tokens, system=system, messages=[{"role": "user", "content": user}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": transform_schema(output)}})
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        return output.model_validate_json(text)
    except ValueError:                    # e.g. cut off at max_tokens: thinking counts toward the limit
        return None


def text(model: str, system: str | list[dict], user: str, max_tokens: int = 4000) -> str:
    name, effort = _split(model)
    if name.startswith(OPENAI):
        from . import openai_models
        return openai_models.respond(name, effort, _system_text(system), user, max_tokens=max_tokens).strip()
    if name.startswith(CODEX):
        from . import openai_models
        return openai_models.codex(name, effort, _system_text(system), user).strip()
    if name.startswith(CLAUDE_CODE):
        return _claude_code(name, effort, system, user).strip()
    if backend := _local_backend(name):
        return backend(name, system, user, None, max_tokens).strip()
    extra = {"output_config": {"effort": effort}} if effort else {}
    response = _claude().messages.create(model=name, max_tokens=max_tokens, system=system,
                                         messages=[{"role": "user", "content": user}], **extra)
    return "".join(b.text for b in response.content if b.type == "text").strip()


def _as_text(content) -> str:
    return content if isinstance(content, str) else "\n\n".join(b.get("text", "") for b in content)


def chat(model: str, system: str | list[dict], messages: list[dict], max_tokens: int = 32000,
         tools: list[dict] | None = None) -> str:
    """A conversation of several turns; returns the reply's text. tools holds {"type": "web_search", "max_uses": n}
    to allow web search, which each provider runs its own way. A local model gets the conversation as one prompt,
    without tools."""
    name, effort = _split(model)
    transcript = "\n\n".join(f"[{m['role']}]\n{_as_text(m['content'])}" for m in messages)
    if name.startswith(OPENAI):               # the turns as they are; your system prompt as the instructions
        from . import openai_models
        turns = [{"role": m["role"], "content": _as_text(m["content"])} for m in messages]
        return openai_models.respond(name, effort, _system_text(system), turns, max_tokens=max_tokens,
                                     web_search=bool(tools)).strip()
    if name.startswith(CODEX):
        from . import openai_models
        return openai_models.codex(name, effort, _system_text(system), transcript, web_search=bool(tools)).strip()
    if name.startswith(CLAUDE_CODE):          # the conversation so far, as one prompt; your system prompt as is
        return _claude_code(name, effort, system, transcript, web_search=bool(tools)).strip()
    if backend := _local_backend(name):
        return backend(name, system, transcript, None, max_tokens).strip()
    extra: dict[str, Any] = {"output_config": {"effort": effort}} if effort else {}
    if tools:
        extra["tools"] = [{"type": ANTHROPIC_WEB_SEARCH, "name": "web_search", "max_uses": t.get("max_uses", 5)}
                          if t.get("type") == "web_search" else t for t in tools]
    convo, parts = list(messages), []
    for _ in range(5):            # a long web search can pause the turn; sending it back lets Claude continue
        with _claude().messages.stream(model=name, max_tokens=max_tokens, system=system, messages=convo,
                                       **extra) as stream:          # streaming: long outputs exceed the sync timeout
            response = stream.get_final_message()
        parts += [b.text for b in response.content if b.type == "text"]
        if response.stop_reason != "pause_turn":
            break
        convo = convo + [{"role": "assistant", "content": response.content}]
    return "".join(parts).strip()
