"""The claude-code/ model option: calls go through `claude -p` (a stand-in script here) instead of the API."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import Environment
from pydantic import BaseModel

from jobagent import llm, tailor

FAKE = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
system = open(args[args.index("--system-prompt-file") + 1], encoding="utf-8").read()
record = {"args": args, "stdin": sys.stdin.read(), "system": system}
open(os.environ["FAKE_CLAUDE_RECORD"], "w", encoding="utf-8").write(json.dumps(record))
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
if mode == "limit":
    print(json.dumps({"type": "result", "subtype": "success", "is_error": True,
                      "result": "Claude usage limit reached. Your limit will reset at 3pm."}))
    sys.exit(1)
if mode == "error":
    print(json.dumps({"type": "result", "subtype": "success", "is_error": True,
                      "result": "Not logged in. Please run /login"}))
    sys.exit(1)
out = {"type": "result", "subtype": "success", "is_error": False, "result": "plain answer", "session_id": "s1"}
if "--json-schema" in args:
    if mode == "text_json":
        out["result"] = 'Here you go: {"prime": true}'
    else:
        out["structured_output"] = {"prime": True}
print(json.dumps(out))
'''


class Ping(BaseModel):
    prime: bool


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("the stand-in CLI is a shebang script")
    script = tmp_path / "claude"
    script.write_text(FAKE)
    script.chmod(0o755)
    record = tmp_path / "record.json"
    monkeypatch.setattr(llm, "CLAUDE_CODE_BIN", str(script))
    monkeypatch.setenv("FAKE_CLAUDE_RECORD", str(record))
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "ok")
    return lambda: json.loads(record.read_text())


def flag(args, name):
    return args[args.index(name) + 1]


def test_structured_calls_go_through_claude_p_with_no_tools(fake_claude):
    answer = llm.structured("claude-code/opus@medium", "RULES", "Is 7 prime?", Ping)
    assert answer == Ping(prime=True)
    seen = fake_claude()
    args = seen["args"]
    assert args[:3] == ["-p", "--output-format", "json"]
    assert flag(args, "--model") == "opus" and flag(args, "--effort") == "medium"
    assert flag(args, "--tools") == "" and "--no-session-persistence" in args and "--strict-mcp-config" in args
    assert json.loads(flag(args, "--json-schema"))["properties"]["prime"]["type"] == "boolean"
    assert seen["stdin"] == "Is 7 prime?" and seen["system"].startswith("RULES")


def test_json_in_the_reply_text_still_counts(fake_claude, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "text_json")
    assert llm.structured("claude-code/sonnet", "RULES", "Is 7 prime?", Ping) == Ping(prime=True)


def test_your_prompt_is_the_whole_system_prompt_and_web_search_is_the_only_tool(fake_claude):
    messages = [{"role": "user", "content": [{"type": "text", "text": "BASE RESUME"}, {"type": "text", "text": "POSTING"}]},
                {"role": "assistant", "content": "FIRST DRAFT"},
                {"role": "user", "content": "FIX THESE"}]
    reply = llm.chat("claude-code/opus@medium", [{"type": "text", "text": "MY EXACT PROMPT"}], messages,
                     tools=[{"type": "web_search_20260209", "name": "web_search", "max_uses": 5}])
    assert reply == "plain answer"
    seen = fake_claude()
    assert seen["system"] == "MY EXACT PROMPT"
    assert flag(seen["args"], "--tools") == "WebSearch" and flag(seen["args"], "--allowedTools") == "WebSearch"
    for part in ("[user]", "BASE RESUME", "POSTING", "[assistant]", "FIRST DRAFT", "FIX THESE"):
        assert part in seen["stdin"]


def test_a_failed_run_raises_claude_codes_own_message(fake_claude, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "error")
    with pytest.raises(RuntimeError, match="Not logged in"):
        llm.text("claude-code/sonnet", "RULES", "hello")


def test_a_missing_cli_explains_itself(monkeypatch):
    monkeypatch.setattr(llm, "CLAUDE_CODE_BIN", "/nonexistent/claude")
    with pytest.raises(RuntimeError, match="isn't installed"):
        llm.text("claude-code/sonnet", "RULES", "hello")


def test_the_html_resume_shows_gpa_minor_honors_and_coursework():
    profile = {"identity": {"first_name": "A", "last_name": "B"},
               "education": [{"school": "University of Pittsburgh", "degree": "Bachelor of Science",
                              "field_of_study": "Computer Science & Data Science", "graduation": "04/2027",
                              "minor": "Applied Statistics", "gpa": "3.67", "honors": "Dean's List",
                              "coursework": ["Machine Learning", "Cloud Computing"]}]}
    html = Environment(autoescape=True).from_string(tailor._template()).render(
        p=profile, t=SimpleNamespace(summary="", skills=[]), sections=[], contact=[])
    for text in ("Minor in Applied Statistics", "GPA: 3.67", "Dean&#39;s List",
                 "Relevant coursework: Machine Learning, Cloud Computing"):
        assert text in html


def test_the_plan_limit_is_its_own_error(fake_claude, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "limit")
    with pytest.raises(llm.PlanLimitReached, match="usage limit"):
        llm.structured("claude-code/haiku", "RULES", "Is 7 prime?", Ping)


def test_ranking_stops_at_the_plan_limit_and_tells_you(cfg, job, monkeypatch):
    import dataclasses
    from jobagent import matching
    from jobagent.history import History
    from jobagent.pipeline import Runner
    calls, pings = [], []

    def score(j, resume, prefs, model):
        calls.append(j.title)
        if len(calls) == 2:
            raise llm.PlanLimitReached("Claude usage limit reached")
        return matching.FitScore(score=90, country_code="US", matched=[], missing=[], dealbreaker="", summary="")
    monkeypatch.setattr(matching, "score_fit", score)
    runner = Runner(cfg, History(cfg.paths.db), notifier=lambda title, message: pings.append(title))
    jobs = [dataclasses.replace(job, title=f"Backend Engineer {i}", url=f"{job.url}{i}") for i in range(4)]
    ranked = runner.rank(jobs)
    assert len(calls) == 2 and len(ranked) == 1           # no more requests once the limit is hit
    assert pings == ["Claude plan limit reached"]


def test_the_claude_path_can_come_from_dot_env(monkeypatch):
    monkeypatch.setattr(llm, "CLAUDE_CODE_BIN", None)
    monkeypatch.setenv("JOBAGENT_CLAUDE_BIN", "/Users/me/.local/bin/claude")
    assert llm._claude_bin() == "/Users/me/.local/bin/claude"
