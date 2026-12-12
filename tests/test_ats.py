"""The ATS keyword score: whole-term matching, an honest ceiling, and the LaTeX loop asking only for real terms."""
from __future__ import annotations

import shutil
import sys
import types
from pathlib import Path

import pytest

from jobagent import ats, config, latex_tailor as lt, llm
from jobagent.ats import Terms
from jobagent.tailor import Check, Checks

BASE = (Path(__file__).parent / "fixtures" / "latex_base.tex").read_text()
PROFILE = {"identity": {"first_name": "Ada", "last_name": "Lovelace"},
           "contact": {"email": "ada@example.com", "phone": "(555) 201-0147"},
           "links": {"github": "https://github.com/ada-example"}}


def test_terms_match_whole():
    text = "Built services in C++ and Node.js on .NET, with CI/CD and REST APIs. Some Java."
    for term in ("C++", "Node.js", ".NET", "CI/CD", "API", "java"):
        assert ats.contains(text, term), term
    assert not ats.contains(text, "C")                # C++ is not C
    assert not ats.contains("JavaScript only", "Java")
    assert not ats.contains("Built services", "")


def test_the_score_and_its_honest_ceiling():
    found = Terms(required=["Python", "Kubernetes", "SQL"], preferred=["Terraform"], title=["data engineer"])
    m = ats.match(found, resume_text="Data Engineer. Python and SQL.", base_text="Python, SQL, Terraform")
    assert m.matched == ["Python", "SQL", "data engineer"]
    assert m.missing_have == ["Terraform"] and m.gaps == ["Kubernetes"]
    assert (m.score, m.ceiling) == (round(100 * 5 / 8), round(100 * 6 / 8))
    assert "Terraform" in m.summary() and "not in your resume: Kubernetes" in m.summary()
    assert ats.match(Terms(required=[], preferred=[], title=[]), "x", "y") is None


def test_terms_are_cached_per_posting(job, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(llm, "structured", lambda *a, **k: calls.append(1) or Terms(required=["Go"], preferred=[],
                                                                                     title=[]))
    assert ats.terms(job, "local/qwen4", tmp_path).required == ["Go"]
    assert ats.terms(job, "local/qwen4", tmp_path).required == ["Go"] and len(calls) == 1


def test_latex_mode_asks_for_terms_your_resume_has_until_the_target(tmp_path, monkeypatch, job, settings):
    if shutil.which("pdflatex") is None:
        pytest.skip("pdflatex isn't installed")

    def models(model, system, user, output, max_tokens=0):
        if output is Terms:                           # Docker is only in the base resume's comments; Kafka nowhere
            return Terms(required=["Python", "Flask", "Docker", "Kafka"], preferred=[], title=[])
        return Checks(results=[Check(index=i, supported=True, issue="") for i in range(user.count("REWRITE:"))])
    monkeypatch.setattr(llm, "structured", models)
    replies = []

    def chat(model, system, messages, max_tokens=0, tools=None):
        base = messages[0]["content"][0]["text"].split("<base_resume>\n", 1)[1].split("\n</base_resume>", 1)[0]
        replies.append(messages[-1]["content"] if len(messages) > 1 else "")
        if len(replies) == 1:
            return base
        return base.replace("used by 40 club members", "used by 40 club members, packaged with Docker")
    monkeypatch.setattr(llm, "chat", chat)
    s = dict(settings)
    s["resume"] = {**config.ResumeSettings().model_dump(), "format": "latex", "web_research": False,
                   "ats_target": 90}
    made = lt.tailor_latex(job, BASE, "MY PROMPT", PROFILE, s, tmp_path / "r.pdf", tmp_path / "latex-cache")
    assert len(replies) == 2 and "Docker" in replies[1] and "Kafka" not in replies[1]
    assert made.problems == [] and "packaged with Docker" in made.tex
    assert any(n.startswith("ATS keyword match 75%") and "not in your resume: Kafka" in n for n in made.notes)


def test_parakeet_is_used_on_apple_silicon_when_installed(monkeypatch, tmp_path):
    from jobagent.voice import speech
    calls = {}

    class FakeResult:
        text = " hello there "

    class FakeModel:
        def transcribe(self, path):
            calls["path"] = path
            calls["bytes"] = Path(path).read_bytes()
            return FakeResult()
    fake = types.ModuleType("parakeet_mlx")
    fake.from_pretrained = lambda name: calls.setdefault("model", name) and FakeModel()
    previous = sys.modules.get("parakeet_mlx")
    sys.modules["parakeet_mlx"] = fake
    try:
        _parakeet_round_trip(speech, calls, monkeypatch)
    finally:
        sys.modules.pop("parakeet_mlx", None)
        if previous is not None:
            sys.modules["parakeet_mlx"] = previous


def _parakeet_round_trip(speech, calls, monkeypatch):
    monkeypatch.setattr(speech.sys, "platform", "darwin")
    monkeypatch.setattr(speech.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(speech.shutil, "which", lambda name: "/opt/homebrew/bin/ffmpeg")
    t = speech.Transcriber("base.en", "auto")
    assert t.engine == "parakeet" and t.installed() and "Parakeet" in t.describe()
    assert t.transcribe(b"webm-bytes", "audio/webm;codecs=opus") == "hello there"
    assert calls["path"].endswith(".webm") and calls["bytes"] == b"webm-bytes" and not Path(calls["path"]).exists()


def test_whisper_elsewhere(monkeypatch):
    from jobagent.voice import speech
    monkeypatch.setattr(speech.sys, "platform", "linux")
    assert speech.Transcriber("base.en", "auto").engine == "whisper"
    assert speech.Transcriber("base.en", "parakeet").installed() is False
