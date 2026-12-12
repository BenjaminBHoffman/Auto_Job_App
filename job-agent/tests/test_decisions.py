"""Decision models (Kev) for form mapping and claim checks, Magnitude as a local backend, and jobagent evaluate."""
from __future__ import annotations

import contextlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from jobagent import decisions, evaluate, forms, llm, tailor
from jobagent.forms import Field


def _words(text):
    return set(re.sub(r"[^a-z0-9]+", " ", str(text).lower().replace("_", " ")).split())


class FakeKev(BaseHTTPRequestHandler):
    """Answers /v1/systemone like a decision model: choices by word overlap, rewrites by whether they add words."""
    seen: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeKev.seen.append(body)
        state = body["state"]
        answers = {}
        for name, q in body["questions"].items():
            if q["type"] == "noul":
                sources, _, rewrite = str(state).partition("REWRITE:")
                added = _words(rewrite) - _words(sources) - {"sources"}
                answers[name] = {"type": "noul", "noul": 0.97 if not added else 0.08}
            else:
                label = _words(state["field"]["label"]) if isinstance(state, dict) else set()
                scores = {k: len(label & _words(f"{k} {d}")) + (0.1 if k == "none" else 0)
                          for k, d in q["criteria"].items()}
                best = max(scores, key=scores.get)
                total = sum(scores.values()) or 1
                answers[name] = {"type": "choice", "choice": best, "confidence": 0.9,
                                 "probabilities": {k: v / total for k, v in scores.items()}}
        data = json.dumps({"answers": answers}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@contextlib.contextmanager
def serving(handler, monkeypatch, env):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv(env, f"http://127.0.0.1:{server.server_address[1]}")
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def test_claim_checks_through_a_decision_model(monkeypatch):
    monkeypatch.setattr(llm, "structured", lambda *a, **k: pytest.fail("a language model was asked"))
    with serving(FakeKev, monkeypatch, "KEV_URL"):
        checks = tailor.run_checks("kev/default", [
            ("Built a Flask app used by 40 members.", "Built a Flask app used by 40 members."),
            ("Built a Flask app used by 40 members.", "Built a Flask app on Kubernetes used by 40 members.")])
    assert [c.supported for c in checks.results] == [True, False]
    assert "sure it adds nothing" in checks.results[1].issue
    assert "model" not in FakeKev.seen[-1]                     # kev/default: whatever the server loaded


def test_form_fields_through_a_decision_model(cfg, job, monkeypatch):
    fields = [Field("f1", "text", "Email address", True, []),
              Field("f2", "text", "Social Security Number", True, [])]
    with serving(FakeKev, monkeypatch, "KEV_URL"):
        mapped = forms.map_fields(fields, cfg.profile, cfg.bank, job, "kev/ggml-org/Kev-4B-GGUF", {})
    assert (mapped["f1"].source, mapped["f1"].key) == ("profile", "contact.email")
    assert 0 < mapped["f1"].confidence <= 1
    assert mapped["f2"].flag == "government_id"
    assert FakeKev.seen[-1]["model"] == "ggml-org/Kev-4B-GGUF"


def test_the_shortlist_keeps_close_keys_and_the_fixed_choices():
    keys = [f"profile.extra_{i}" for i in range(80)] + ["contact.email", "work_auth.authorized"]
    options = decisions.options_for(Field("x", "text", "Your email", True, []), keys, [], limit=20)
    assert len(options) <= 20 and "profile:contact.email" in options
    assert "profile:work_auth.authorized" in options and "ask" in options and "skip" in options


def test_a_silent_decision_server_fails_safe(cfg, job, monkeypatch):
    monkeypatch.setenv("KEV_URL", "http://127.0.0.1:9")            # nothing listens there
    assert forms.map_fields([Field("f1", "text", "Email", True, [])], cfg.profile, cfg.bank, job, "kev/x", {}) == {}
    assert tailor.run_checks("kev/x", [("a", "b")]) is None        # unchecked counts as a failure


def test_magnitude_is_an_openai_compatible_local_backend(monkeypatch):
    seen = {}

    class FakeMagnitude(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen["path"] = self.path
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            data = json.dumps({"choices": [{"message": {"content": '{"prime": true}'}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    from pydantic import BaseModel

    class Ping(BaseModel):
        prime: bool
    with serving(FakeMagnitude, monkeypatch, "MAGNITUDE_URL") as server:
        monkeypatch.setenv("MAGNITUDE_URL", f"http://127.0.0.1:{server.server_address[1]}/inference/v1")
        llm.configure_from_env()
        assert llm.structured("magnitude/qwen4-35b-a3b", "rules", "Is 7 prime?", Ping) == Ping(prime=True)
    llm.configure_from_env()
    assert seen["path"] == "/inference/v1/chat/completions"
    assert seen["body"]["model"] == "qwen4-35b-a3b" and seen["body"]["response_format"]["type"] == "json_schema"


def test_decision_models_only_go_where_they_fit(home):
    from jobagent import config
    path = home.config_file("settings")
    path.write_text(path.read_text().replace("score: local/qwen4", "score: kev/default"))
    with pytest.raises(config.ConfigError, match="decision model"):
        config.load(home)


def test_evaluate_compares_models_on_your_own_data(cfg, monkeypatch):
    cfg.label_cache = {"k1": {"source": "profile", "key": "contact.email", "flag": "none", "label": "Email address",
                              "kind": "text", "options": []},
                       "old": {"source": "profile", "key": "contact.phone", "flag": "none"}}   # no label: skipped
    examples = evaluate.claim_examples(cfg)
    assert examples and sum(1 for *_, ok in examples if ok) * 4 >= len(examples) - 3   # 1 good, up to 3 bad each

    def lenient(model, system, user, output, max_tokens=0):     # passes everything: the dangerous kind of checker
        if output is tailor.Checks:
            return tailor.Checks(results=[tailor.Check(index=i, supported=True, issue="")
                                          for i in range(user.count("REWRITE:"))])
        return forms.Mappings(mappings=[forms.Mapping(field_id=f["id"], source="ask", key="", flag="none",
                                                      confidence=0.5) for f in json.loads(user)["fields"]])
    monkeypatch.setattr(llm, "structured", lenient)
    with serving(FakeKev, monkeypatch, "KEV_URL"):
        scores = evaluate.run(cfg, ["kev/default"])
    by = {(s.step, s.model): s for s in scores}
    current = by[("claim checks", cfg.settings["models"]["verify"])]
    kev = by[("claim checks", "kev/default")]
    assert current.false_passes > 0 and kev.false_passes == 0 and kev.correct > current.correct
    assert by[("form mapping", "kev/default")].correct == 1 and by[("form mapping", "kev/default")].items == 1
    text = evaluate.table(scores, cfg)
    assert "false passes" in text and "kev/default" in text


def test_doctor_runs_with_every_option_on(home, monkeypatch):
    import contextlib
    import io
    from jobagent import doctor
    path = home.config_file("settings")
    text = path.read_text().replace("map_fields: local/qwen4", "map_fields: kev/default") \
        .replace("score: local/qwen4", "score: magnitude/qwen4-35b-a3b")
    voice_off = "enabled: false\n  model: openai/gpt-6-luna@low"
    assert voice_off in text
    path.write_text(text.replace(voice_off, "enabled: true\n  model: openai/gpt-6-luna@low"))
    monkeypatch.setenv("KEV_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("MAGNITUDE_URL", "http://127.0.0.1:9/inference/v1")
    llm.configure_from_env()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert doctor.run(home) > 0                 # things to fix, and no crash
    llm.configure_from_env()
    for line in ("decision model", "Magnitude", "speech recognition"):
        assert line in out.getvalue()
