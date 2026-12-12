"""OpenAI models: the Responses API with an API key (openai/...) and the Codex CLI with a ChatGPT plan (codex/...)."""
from __future__ import annotations

import contextlib
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pydantic import BaseModel

from jobagent import llm, openai_models


class Role(BaseModel):
    title: str                      # a property literally called "title" must survive the strict-schema rewrite
    years: int = 0                  # a default: strict mode still needs it listed as required


class FakeOpenAI(BaseHTTPRequestHandler):
    seen: list = []
    script: list = []               # queued (status, body) replies; empty means "answer normally"

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeOpenAI.seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        if FakeOpenAI.script:
            status, payload = FakeOpenAI.script.pop(0)
        elif "text" in body:
            status, payload = 200, {"status": "completed", "output": [
                {"type": "reasoning", "summary": []},
                {"type": "message", "content": [{"type": "output_text", "text": '{"title": "Data Engineer", "years": 2}'}]}]}
        else:
            last = body["input"][-1]["content"] if isinstance(body["input"], list) else body["input"]
            status, payload = 200, {"status": "completed", "output": [
                {"type": "web_search_call", "status": "completed"},
                {"type": "message", "content": [{"type": "output_text", "text": f"echo: {last}"}]}]}
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@contextlib.contextmanager
def openai_api(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOpenAI)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{server.server_address[1]}/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(openai_models.time, "sleep", lambda s: None)
    FakeOpenAI.seen, FakeOpenAI.script = [], []
    try:
        yield FakeOpenAI
    finally:
        server.shutdown()
        server.server_close()


def test_structured_steps_use_strict_json_schema(monkeypatch):
    with openai_api(monkeypatch) as api:
        assert llm.structured("openai/gpt-6.2-sol@medium", "RULES", "Who?", Role) == Role(title="Data Engineer",
                                                                                      years=2)
    call = api.seen[0]
    assert call["path"] == "/v1/responses" and call["auth"] == "Bearer sk-test"
    body = call["body"]
    assert body["model"] == "gpt-6.2-sol" and body["instructions"] == "RULES" and body["input"] == "Who?"
    assert body["reasoning"] == {"effort": "medium"} and body["store"] is False
    schema = body["text"]["format"]["schema"]
    assert body["text"]["format"]["strict"] is True
    assert set(schema["properties"]) == {"title", "years"} and schema["required"] == ["title", "years"]
    assert schema["additionalProperties"] is False and "default" not in schema["properties"]["years"]


def test_your_prompt_is_the_instructions_and_turns_stay_turns(monkeypatch):
    messages = [{"role": "user", "content": [{"type": "text", "text": "BASE"}, {"type": "text", "text": "POSTING"}]},
                {"role": "assistant", "content": "DRAFT"},
                {"role": "user", "content": "FIX THESE"}]
    with openai_api(monkeypatch) as api:
        reply = llm.chat("openai/gpt-6.2-sol@medium", [{"type": "text", "text": "MY EXACT PROMPT"}], messages,
                         tools=[{"type": "web_search", "max_uses": 5}])
    body = api.seen[0]["body"]
    assert reply == "echo: FIX THESE" and body["instructions"] == "MY EXACT PROMPT"
    assert [t["role"] for t in body["input"]] == ["user", "assistant", "user"]
    assert body["input"][0]["content"] == "BASE\n\nPOSTING" and body["tools"] == [{"type": "web_search"}]


def test_out_of_credit_stops_the_run_and_busy_moments_are_retried(monkeypatch):
    with openai_api(monkeypatch) as api:
        api.script = [(429, {"error": {"message": "Rate limit reached", "code": "rate_limit_exceeded"}})]
        assert llm.text("openai/gpt-6-luna@low", "RULES", "hi") == "echo: hi"     # retried once, then fine
        api.script = [(429, {"error": {"message": "You exceeded your quota", "code": "insufficient_quota"}})]
        with pytest.raises(llm.PlanLimitReached, match="credit"):
            llm.text("openai/gpt-6-luna@low", "RULES", "hi")
        api.script = [(401, {"error": {"message": "Incorrect API key"}})]
        with pytest.raises(RuntimeError, match="rejected the API key"):
            llm.text("openai/gpt-6-luna@low", "RULES", "hi")


def test_a_missing_key_says_where_to_put_it(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")          # empty counts as missing
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        llm.text("openai/gpt-6.2-sol", "RULES", "hi")


FAKE_CODEX = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
record = {"args": args, "stdin": sys.stdin.read()}
if "--output-schema" in args:
    record["schema"] = json.load(open(args[args.index("--output-schema") + 1]))
open(os.environ["FAKE_CODEX_RECORD"], "w").write(json.dumps(record))
if os.environ.get("FAKE_CODEX_MODE") == "limit":
    print("ERROR: You've hit your usage limit. Try again later.", file=sys.stderr)
    sys.exit(1)
reply = '{"title": "Data Engineer", "years": 3}' if "--output-schema" in args else "plain reply"
open(args[args.index("-o") + 1], "w").write(reply)
'''


@pytest.fixture
def fake_codex(tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("the stand-in CLI is a shebang script")
    script = tmp_path / "codex"
    script.write_text(FAKE_CODEX)
    script.chmod(0o755)
    monkeypatch.setattr(openai_models, "CODEX_BIN", str(script))
    monkeypatch.setenv("FAKE_CODEX_RECORD", str(tmp_path / "record.json"))
    monkeypatch.setenv("FAKE_CODEX_MODE", "ok")
    return lambda: json.loads((tmp_path / "record.json").read_text())


def test_codex_runs_read_only_with_a_schema(fake_codex):
    assert llm.structured("codex/gpt-6.2-sol@medium", "RULES", "Who?", Role) == Role(title="Data Engineer", years=3)
    seen = fake_codex()
    args = seen["args"]
    assert args[0] == "exec" and args[-1] == "-"
    assert args[args.index("--model") + 1] == "gpt-6.2-sol" and args[args.index("--sandbox") + 1] == "read-only"
    assert "--ephemeral" in args and "--skip-git-repo-check" in args
    assert "model_reasoning_effort=medium" in args
    assert seen["schema"]["required"] == ["title", "years"] and seen["schema"]["additionalProperties"] is False
    assert seen["stdin"].startswith("RULES") and seen["stdin"].rstrip().endswith("Who?")


def test_codex_web_search_and_plan_limits(fake_codex, monkeypatch):
    messages = [{"role": "user", "content": "BASE"}, {"role": "assistant", "content": "DRAFT"},
                {"role": "user", "content": "FIX"}]
    assert llm.chat("codex/gpt-6.2-sol", "MY PROMPT", messages, tools=[{"type": "web_search"}]) == "plain reply"
    args = fake_codex()["args"]
    assert args[:2] == ["--search", "exec"] and "[assistant]" in fake_codex()["stdin"]
    monkeypatch.setenv("FAKE_CODEX_MODE", "limit")
    with pytest.raises(llm.PlanLimitReached, match="usage limit"):
        llm.text("codex/gpt-6-luna", "RULES", "hi")


def test_who_answers_each_model_string():
    cases = {"openai/gpt-6.2-sol@medium": "openai", "codex/gpt-6-luna": "codex", "claude-code/opus": "claude-code",
             "kev/default": "decision", "local/qwen4": "local", "ollama/qwen4": "local", "magnitude/x": "local",
             "claude-opus-5-5@medium": "anthropic"}
    assert {m: llm.provider(m) for m in cases} == cases


def test_claude_still_gets_its_own_web_search_tool(monkeypatch):
    seen = {}

    class Stream:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get_final_message(self):
            block = type("B", (), {"type": "text", "text": "done"})()
            return type("M", (), {"content": [block], "stop_reason": "end_turn"})()
    client = type("C", (), {"messages": type("Msgs", (), {"stream": staticmethod(lambda **k: Stream(**k))})()})()
    monkeypatch.setattr(llm, "_claude", lambda: client)
    assert llm.chat("claude-opus-5-5", "P", [{"role": "user", "content": "x"}],
                    tools=[{"type": "web_search", "max_uses": 3}]) == "done"
    assert seen["tools"] == [{"type": llm.ANTHROPIC_WEB_SEARCH, "name": "web_search", "max_uses": 3}]


def test_doctor_explains_what_openai_needs(home, monkeypatch):
    import io
    from jobagent import doctor
    path = home.config_file("settings")
    path.write_text(path.read_text().replace("verify: local/qwen4", "verify: codex/gpt-6-luna@low"))
    monkeypatch.setenv("OPENAI_API_KEY", "")          # empty counts as missing
    monkeypatch.setattr(openai_models, "CODEX_BIN", "/nonexistent/codex")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert doctor.run(home) > 0
    text = out.getvalue()
    assert "OPENAI_API_KEY" in text and "npm install --global @openai/codex" in text
    assert "Anthropic API key" not in text            # nothing in this config uses the Claude API
