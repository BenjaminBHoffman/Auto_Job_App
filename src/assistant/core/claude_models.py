"""Claude providers (spec §6.6; optional, supported, not used by default).

- Plain Claude model IDs go through the Anthropic Python SDK: the system prompt as a cached block, structured output
  and effort in ``output_config`` (sent through ``extra_body``, so an SDK that predates them still sends them), and
  Anthropic's server-side web search tool when a step asks for search.
- ``claude-code/<model>`` runs ``claude --print`` in an empty temporary folder: no built-in tools (only WebSearch
  when asked), no MCP servers, no saved session, no settings loaded, and the step's system prompt in place of Claude
  Code's own. The Anthropic API key is removed from its environment, so usage counts against the owner's Claude
  plan, never the API.

The flags and parameters follow current third-party references and the API notes in docs/DESIGN.md; check them with
``claude --help`` and the API documentation on the Mac before relying on these providers.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .llm import Completion, LLMError, ModelAuthError, ModelUnavailable, PlanLimitReached, Request
from .modelref import ModelRef
from .redact import scrub
from .telemetry import Usage

WEB_SEARCH = {"type": "web_search_20250305", "name": "web_search", "max_uses": 5}
_LIMITS = ("credit balance is too low", "usage limit", "limit reached", "spend limit", "quota")


class AnthropicMessages:
    sees_schema = True

    def __init__(self, *, api_key: str | None = None, sdk: Callable[[], Any] | None = None) -> None:
        self._api_key = api_key
        self._sdk = sdk

    def complete(self, ref: ModelRef, request: Request) -> Completion:
        module = self._module()
        key = (self._api_key or os.environ.get("ANTHROPIC_API_KEY") or "").strip()
        if not key:
            raise ModelAuthError("ANTHROPIC_API_KEY isn't set; add it to .env to use Claude models.")
        params: dict[str, Any] = {
            "model": ref.model, "max_tokens": request.max_output_tokens,
            "system": [{"type": "text", "text": request.system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": message.role, "content": message.content} for message in request.messages],
            "timeout": request.timeout,
        }
        output: dict[str, Any] = {}
        if request.json_schema is not None:
            output["format"] = {"type": "json_schema", "schema": request.json_schema}
        if ref.effort:
            output["effort"] = ref.effort
        if output:
            params["extra_body"] = {"output_config": output}
        if request.web_search:
            params["tools"] = [dict(WEB_SEARCH)]
        try:
            response = module.Anthropic(api_key=key).messages.create(**params)
        except Exception as exc:
            raise _translate(exc) from None
        if getattr(response, "stop_reason", "") == "refusal":
            raise ModelUnavailable(f"{ref} declined this request.")
        text = "".join(block.text for block in response.content if getattr(block, "type", "") == "text")
        usage = getattr(response, "usage", None)
        counted = Usage(int(getattr(usage, "input_tokens", 0) or 0), int(getattr(usage, "output_tokens", 0) or 0),
                        int(getattr(usage, "cache_read_input_tokens", 0) or 0)) if usage is not None else None
        return Completion(text, counted)

    def _module(self) -> Any:
        if self._sdk is not None:
            return self._sdk()
        try:
            import anthropic  # type: ignore[import-not-found]
        except ImportError:
            raise ModelUnavailable("Claude models need the Anthropic SDK: run `pip install anthropic`.") from None
        return anthropic


def _translate(exc: Exception) -> LLMError:
    kind = type(exc).__name__
    message = scrub(str(exc))
    if kind in ("AuthenticationError", "PermissionDeniedError"):
        return ModelAuthError(f"Anthropic refused the key ({message}); check ANTHROPIC_API_KEY.")
    if any(phrase in message.lower() for phrase in _LIMITS):
        return PlanLimitReached(f"The Anthropic account is out of credit or at a limit ({message}).")
    return ModelUnavailable(f"Anthropic couldn't answer ({kind}: {message}).")


class ClaudeCodeCLI:
    sees_schema = True

    def __init__(self, binary: str | None = None) -> None:
        self._binary = binary

    def complete(self, ref: ModelRef, request: Request) -> Completion:
        binary = self._binary or os.environ.get("ASSISTANT_CLAUDE_BIN") or "claude"
        handle, name = tempfile.mkstemp(prefix="assistant-claude-system-", suffix=".txt")
        system = Path(name)
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(request.system)
        with tempfile.TemporaryDirectory(prefix="assistant-claude-") as work:
            folder = Path(work)
            try:
                args = [binary, "--print", "--output-format", "json", "--model", ref.model, "--no-session-persistence",
                        "--setting-sources", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                        "--disable-slash-commands", "--tools", "WebSearch" if request.web_search else "",
                        "--system-prompt-file", str(system)]
                if ref.effort:
                    args += ["--effort", ref.effort]
                if request.json_schema is not None:
                    args += ["--json-schema", json.dumps(request.json_schema)]
                env = {name: value for name, value in os.environ.items() if name != "ANTHROPIC_API_KEY"}
                try:
                    done = subprocess.run(args, input=_conversation(request), capture_output=True, text=True,
                                          cwd=folder, env=env, timeout=request.timeout, check=False)
                except FileNotFoundError:
                    raise ModelUnavailable("Claude Code isn't installed; see docs/SETUP.md.") from None
                except subprocess.TimeoutExpired:
                    raise ModelUnavailable(f"Claude Code took longer than {request.timeout:.0f} s.") from None
            finally:
                system.unlink(missing_ok=True)
        return _parse(done.returncode, done.stdout, done.stderr)


def _conversation(request: Request) -> str:
    if len(request.messages) == 1:
        return request.messages[0].content
    return "\n\n".join(f"{message.role.capitalize()}: {message.content}" for message in request.messages)


def _parse(code: int, stdout: str, stderr: str) -> Completion:
    try:
        data = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else {}
    except (ValueError, IndexError):
        data = {}
    problem = str(data.get("result") or stderr or "").strip()
    if code != 0 or data.get("is_error"):
        if any(phrase in problem.lower() for phrase in _LIMITS):
            raise PlanLimitReached(f"The Claude plan is at its limit ({scrub(problem)[:200]}).")
        if "login" in problem.lower() or "authenticat" in problem.lower():
            raise ModelAuthError("Claude Code isn't signed in; run `claude` once and sign in.")
        raise ModelUnavailable(f"Claude Code failed: {scrub(problem)[:200] or f'exit code {code}'}")
    structured = data.get("structured_output")
    text = json.dumps(structured) if structured is not None else str(data.get("result") or "")
    usage = data.get("usage") or {}
    return Completion(text, Usage(int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0),
                                  int(usage.get("cache_read_input_tokens") or 0)))
