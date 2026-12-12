"""LaTeX mode: placeholders for contact details, layout and claim checks, and the fix-and-retry loop.

Tests that compile need pdflatex (TeX Live, MacTeX, or MiKTeX) and skip without it."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from jobagent import config, gating, latex_tailor as lt, llm
from jobagent.matching import FitScore
from jobagent.tailor import Check, Checks

BASE = (Path(__file__).parent / "fixtures" / "latex_base.tex").read_text()
PROFILE = {"identity": {"first_name": "Ada", "last_name": "Lovelace"},
           "contact": {"email": "ada@example.com", "phone": "(555) 201-0147"},
           "links": {"github": "https://github.com/ada-example"}}


class FakeHistory:
    def clean_reviews(self, adapter):
        return 99

    def company_applications_30d(self, company):
        return 0

    def auto_submits_today(self):
        return 0


def fit(score=95):
    return FitScore(score=score, country_code="US", matched=[], missing=[], dealbreaker="", summary="")


def needs_pdflatex():
    if shutil.which("pdflatex") is None:
        pytest.skip("pdflatex isn't installed")


def all_supported(model, system, user, output, max_tokens=0):
    return Checks(results=[Check(index=i, supported=True, issue="") for i in range(user.count("REWRITE:"))])


def latex_settings(settings: dict, **resume) -> dict:
    settings = dict(settings)
    settings["resume"] = {**config.ResumeSettings().model_dump(), "format": "latex", "web_research": False, **resume}
    return settings


def test_contact_details_never_leave_and_come_back():
    redacted, mapping = lt.redact(BASE, PROFILE)
    for secret in ("Ada Lovelace", "ada@example.com", "555-201-0147", "github.com/ada-example"):
        assert secret not in redacted
    assert "JOBAGENTPHONE0" in redacted          # matched even though profile.yaml formats the number differently
    assert lt.restore(redacted, mapping) == (BASE, [])
    assert lt.restore(redacted.replace("JOBAGENTEMAIL0", ""), mapping)[1] == ["email"]


def test_layout_log_lines_point_at_the_source():
    log = ("Overfull \\hbox (14.2pt too wide) in paragraph at lines 3--3\n"
           "Overfull \\hbox (0.3pt too wide) in paragraph at lines 4--4\n"
           "Underfull \\hbox (badness 10000) in paragraph at lines 5--5\n")
    problems = lt._layout_problems(log, "a\nb\nfirst long line\ntiny\nshort tail\n")
    assert problems == ["line 3 runs 14.2pt past the margin: first long line",
                        "line 5 leaves a mostly empty line: short tail"]


def test_claims_that_your_base_resume_supports_pass(tmp_path, monkeypatch):
    needs_pdflatex()
    monkeypatch.setattr(llm, "structured", all_supported)
    facts = lt.base_facts(BASE, "pdflatex", tmp_path)
    tailored = (BASE.replace("{Software Engineer Intern - Payments}", "{Software Engineer Intern}")
                .replace("Python, SQL, Java}", "Python, SQL, Java, Go}")            # a commented substitution
                .replace("used by 40 club members", "for 40 club members, deployed with Docker"))
    compiled = lt.compile_tex(tailored, tmp_path / "t.pdf")
    assert lt.check_claims(tailored, BASE, facts, compiled.text, "ollama/qwen4") == []


def test_invented_claims_are_caught(tmp_path, monkeypatch):
    needs_pdflatex()
    def checker(model, system, user, output, max_tokens=0):
        blocks = user.split("\n\n")
        return Checks(results=[Check(index=i, supported="Kafka" not in b, issue="Kafka isn't in the sources")
                               for i, b in enumerate(blocks)])
    monkeypatch.setattr(llm, "structured", checker)
    facts = lt.base_facts(BASE, "pdflatex", tmp_path)
    tailored = (BASE.replace("by 35\\%", "by 45\\%")
                .replace("{Example Bank}", "{Example Capital}")
                .replace("Python, SQL, Java}", "Python, SQL, Java, Rust}")
                .replace("\\emph{Python, Flask, PostgreSQL}", "\\emph{Python, Flask, PostgreSQL, Kubernetes}")
                .replace("in Jira.", "in Jira, streaming events through Kafka.")
                .replace("used by 40 club members", "used by 40 club members across [N] chapters"))
    compiled = lt.compile_tex(tailored, tmp_path / "t.pdf")
    problems = "\n".join(lt.check_claims(tailored, BASE, facts, compiled.text, "ollama/qwen4"))
    for expected in ("45%", "Example Capital", "'Rust'", "'Kubernetes'", "placeholder [N]"):
        assert expected in problems
    assert "Kafka" in problems                    # left to the checking model: Jira is real, the Kafka part isn't


def test_problems_go_back_to_claude_until_fixed(tmp_path, monkeypatch, job, settings):
    needs_pdflatex()
    monkeypatch.setattr(llm, "structured", all_supported)
    calls = []

    def fake_chat(model, system, messages, max_tokens=0, tools=None):
        calls.append(messages)
        sent = messages[0]["content"][0]["text"]
        base = sent.split("<base_resume>\n", 1)[1].split("\n</base_resume>", 1)[0]
        if len(calls) == 1:                         # an invented number and a heading far too long for the line
            reply = base.replace("by 35\\%", "by 45\\%").replace(
                "\\emph{Python, Flask, PostgreSQL}", "\\emph{" + ", ".join(["Python, Flask, PostgreSQL"] * 6) + "}")
            return f"Here is your tailored resume:\n```latex\n{reply}\n```"
        return base.replace("used by 40 club members", "for 40 club members")
    monkeypatch.setattr(llm, "chat", fake_chat)

    out = tmp_path / "resume.pdf"
    made = lt.tailor_latex(job, BASE, "MY PROMPT", PROFILE, latex_settings(settings), out, tmp_path / "cache")
    assert len(calls) == 2
    first = calls[0][0]["content"]
    assert "ada@example.com" not in str(first) and "JOBAGENTEMAIL0" in first[0]["text"]
    feedback = calls[1][-1]["content"]
    assert "45%" in feedback and "past the margin" in feedback
    assert made.problems == [] and out.exists()
    assert "for 40 club members" in made.tex and "ada@example.com" in made.tex
    assert "ada@example.com" in made.text


def test_whatever_is_left_after_the_rounds_comes_to_you(tmp_path, monkeypatch, job, settings):
    needs_pdflatex()
    monkeypatch.setattr(llm, "structured", all_supported)
    def stubborn(model, system, messages, max_tokens=0, tools=None):
        base = messages[0]["content"][0]["text"].split("<base_resume>\n", 1)[1].split("\n</base_resume>", 1)[0]
        return base.replace("by 35\\%", "by 45\\%").replace("JOBAGENTPHONE0", "")
    monkeypatch.setattr(llm, "chat", stubborn)
    made = lt.tailor_latex(job, BASE, "MY PROMPT", PROFILE, latex_settings(settings, fix_rounds=1),
                           tmp_path / "resume.pdf", tmp_path / "cache")
    assert any(p.startswith("unsupported claim") and "45%" in p for p in made.problems)
    assert any(p.startswith("contact details missing") for p in made.problems)
    decision = gating.decide(job, fit(95), [], "greenhouse", FakeHistory(), settings["policy"],
                             made.problems, approved=True)
    assert decision.action == "review"            # approval doesn't lift these


def test_an_approved_resume_is_reused_without_asking_claude(tmp_path, monkeypatch, job, settings):
    needs_pdflatex()
    monkeypatch.setattr(llm, "chat", lambda *a, **k: pytest.fail("Claude was called"))
    made = lt.tailor_latex(job, BASE, "MY PROMPT", PROFILE, latex_settings(settings), tmp_path / "r.pdf",
                           tmp_path / "cache", reuse_tex=BASE)
    assert made.tex == BASE and made.problems == [] and (tmp_path / "r.pdf").exists()


def test_layout_problems_are_soft(job, settings):
    problems = ["layout: the resume runs to 2 pages instead of one"]
    assert gating.decide(job, fit(95), [], "greenhouse", FakeHistory(), settings["policy"],
                         problems).action == "review"
    assert gating.decide(job, fit(95), [], "greenhouse", FakeHistory(), settings["policy"],
                         problems, approved=True).action == "submit"


def test_latex_mode_needs_its_two_files(home):
    path = home.config_file("settings")
    path.write_text(path.read_text().replace("format: structured", "format: latex"))
    with pytest.raises(config.ConfigError, match="master_resume.tex"):
        config.load(home)
    (home.config / "master_resume.tex").write_text(BASE)
    (home.config / "tailor_prompt.txt").write_text("You are an expert resume tailor.")
    cfg = config.load(home)
    assert cfg.resume_tex == BASE and cfg.tailor_prompt.startswith("You are")
