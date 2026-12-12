from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from jobagent import llm


class Fit:
    """Stands in for a Pydantic model: the two methods llm.structured relies on."""

    @classmethod
    def model_json_schema(cls):
        return {"$defs": {"R": {"type": "object", "properties": {"text": {"type": "string"}}}}, "type": "object",
                "properties": {"score": {"type": "integer"}, "reasons": {"type": "array",
                                                                         "items": {"$ref": "#/$defs/R"}}}}

    @classmethod
    def model_validate_json(cls, raw):
        data = json.loads(raw)
        if "score" not in data:
            raise ValueError("missing score")
        obj = cls()
        obj.__dict__.update(data)
        return obj


def _server(replies: list, seen: list):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, body))
            content = replies.pop(0)
            payload = ({"message": {"content": content}} if self.path == "/api/chat"
                       else {"choices": [{"message": {"content": content}}]})
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def log_message(self, *a):
            pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_ollama_backend(monkeypatch):
    replies, seen = ['{"score": 87, "reasons": []}', "not json"], []
    server = _server(replies, seen)
    monkeypatch.setattr(llm, "OLLAMA_CHAT_URL", f"http://127.0.0.1:{server.server_port}/api/chat")
    out = llm.structured("ollama/qwen4@low", [{"type": "text", "text": "RULES"}], "<posting/>", Fit, max_tokens=900)
    path, body = seen[-1]
    assert out.score == 87 and path == "/api/chat" and body["model"] == "qwen4"
    assert body["options"] == {"temperature": 0, "num_ctx": 16384, "num_predict": 900}
    assert "$ref" not in json.dumps(body["format"])
    assert llm.structured("ollama/qwen4", "RULES", "x", Fit) is None          # malformed output: fail safe
    server.shutdown()
    server.server_close()


def test_openai_compatible_backend(monkeypatch):
    replies, seen = ['{"score": 91, "reasons": []}', " Plain answer. "], []
    server = _server(replies, seen)
    monkeypatch.setattr(llm, "LOCAL_SERVER_URL", f"http://127.0.0.1:{server.server_port}/v1")
    assert llm.structured("local/qwen4", "RULES", "x", Fit).score == 91
    assert seen[-1][1]["response_format"]["json_schema"]["strict"] is True
    assert llm.text("local/qwen4", "RULES", "q") == "Plain answer."
    server.shutdown()
    server.server_close()                        # nothing listens on the port any more
    with pytest.raises(RuntimeError, match="Can't reach"):
        llm.text("local/qwen4", "RULES", "q")


def test_claude_effort_goes_in_output_config(monkeypatch):
    calls = []

    class Messages:
        def create(self, **kw):
            calls.append(("create", kw))
            body = '{"score": 77}' if "format" in kw.get("output_config", {}) else "Drafted."
            return SimpleNamespace(content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text=body)])

        def parse(self, **kw):
            calls.append(("parse", kw))
            return SimpleNamespace(parsed_output="PARSED")

    monkeypatch.setattr(llm, "_claude_client", SimpleNamespace(messages=Messages()))
    assert llm.structured("claude-opus-5-5@medium", "RULES", "x", Fit).score == 77
    kind, kw = calls[-1]
    assert kind == "create" and kw["model"] == "claude-opus-5-5" and kw["output_config"]["effort"] == "medium"
    assert llm.structured("claude-haiku-5-5", "RULES", "x", Fit) == "PARSED"
    assert llm.text("claude-opus-5-5@low", "RULES", "q") == "Drafted."
    assert calls[-1][1]["output_config"] == {"effort": "low"}
