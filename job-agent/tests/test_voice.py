"""The voice assistant: what you say becomes fixed actions, answers stay local, and runs wait for a yes."""
from __future__ import annotations

import pytest

from jobagent import config, control, forms, llm, review_queue
from jobagent.forms import Field, Fill
from jobagent.history import History
from jobagent.matching import FitScore
from jobagent.voice import assistant as va
from jobagent.voice.assistant import Assistant, Intent

FIT = FitScore(score=90, country_code="US", matched=[], missing=[], dealbreaker="", summary="")


def intent(action, **kw):
    return Intent(action=action, company=kw.get("company", ""), title=kw.get("title", ""),
                  limit=kw.get("limit", 0), days=kw.get("days", 0), say=kw.get("say", ""))


def understands(monkeypatch, table):
    """A stand-in for the voice model: the last thing said decides the intent."""
    seen = []

    def model(model, system, user, output, max_tokens=0):
        said = user.rsplit("The candidate just said: ", 1)[1].strip("'\"")
        seen.append(said)
        return table.get(said)
    monkeypatch.setattr(llm, "structured", model)
    return seen


def queued(cfg, job, history):
    fills = [Fill(Field("r", "select", "Are you willing to relocate? *", True, ["Yes", "No"]), None, "unresolved",
                  source="answer_bank", key="willing_to_relocate"),
             Fill(Field("s", "text", "When can you start?", True, []), None, "unresolved",
                  source="answer_bank", key="earliest_start"),
             Fill(Field("g", "text", "Social Security number", True, []), None, "unresolved", "government_id"),
             Fill(Field("w", "textarea", "Why Example Corp?", False, []), "Because.", "generated", source="free_text")]
    item = review_queue.save(cfg.paths, job=job, fit=FIT, adapter="greenhouse", reasons=["needs your answers"],
                             notes=[], tailored=None, fills=fills, drafts={}, screenshot=False)
    history.record_job(job, "greenhouse", "queued")
    return item, fills


def test_quick_commands_need_no_model(cfg, monkeypatch):
    monkeypatch.setattr(llm, "structured", lambda *a, **k: pytest.fail("the model was asked"))
    bot = Assistant(cfg)
    assert bot.handle("help")[0].startswith("You can ask")
    assert bot.handle("status")[0].startswith("In the last 7 days you've applied to 0 jobs")
    assert bot.handle("what needs my attention?") == ["Your review queue is empty."]


def test_answers_by_voice_are_saved_and_remembered(cfg, job, monkeypatch):
    history = History(cfg.paths.db)
    item, fills = queued(cfg, job, history)
    seen = understands(monkeypatch, {"let's answer some questions": intent("next_question")})
    bot = Assistant(cfg)
    first = bot.handle("let's answer some questions")
    assert first[0].startswith("Example Corp, Backend Engineer, has 2 questions")      # not the SSN or the essay
    assert first[1] == "Are you willing to relocate? It's required. The choices are Yes, No."
    assert bot.handle("yeah") == ["Got it: Yes. When can you start? It's required."]
    assert bot.handle("undo")[0].startswith("Okay, again: Are you willing to relocate?")
    assert bot.handle("Maybe") == ["That doesn't match the choices: Yes, No. Which one?"]
    assert bot.handle("no")[0].startswith("Got it: No.")
    done = bot.handle("May 2027.")
    assert done[0] == "Got it: May 2027." and done[1].startswith("Saved your answers for Example Corp")
    assert "remember 2 answers" in done[1] and "drafted answer" in done[1]
    assert seen == ["let's answer some questions"]                 # the answers themselves never reached a model
    bank = {b["key"]: b["answer"] for b in config.load(cfg.paths).bank}
    assert bank["willing_to_relocate"] == "No" and bank["earliest_start"] == "May 2027"
    assert history.status(job.key) == "retry" and review_queue.list_open(cfg.paths) == []
    overrides = review_queue.load(cfg.paths, job.key)["overrides"]
    assert overrides[forms.cache_key(fills[1].field)] == "May 2027"


def test_a_run_waits_for_yes(cfg, monkeypatch):
    understands(monkeypatch, {"apply to three jobs now": intent("run", limit=3),
                              "go ahead and apply": intent("run")})
    told = []
    bot = Assistant(cfg, notify=told.append)
    monkeypatch.setattr(bot, "_run", lambda limit: f"Done. I submitted {limit} applications.")
    assert bot.handle("apply to three jobs now") == [
        "That starts a run that can submit up to 3 applications. Should I go ahead?"]
    assert bot.state()["confirming"] and not bot.busy
    assert bot.handle("no") == ["Okay, I won't."] and not bot.busy
    bot.handle("go ahead and apply")                              # no number said: five at most
    assert bot.handle("yes")[0].startswith("Starting a run with up to 5 applications")
    va.wait(bot)
    assert told == ["Done. I submitted 5 applications."]


def test_named_jobs_skipping_and_recording(cfg, job, monkeypatch):
    history = History(cfg.paths.db)
    queued(cfg, job, history)
    understands(monkeypatch, {
        "apply to the stripe job": intent("apply_job", company="Stripe"),
        "skip the example job": intent("skip_job", company="Example"),
        "I applied to Globex's data engineer role": intent("record_applied", company="Globex", title="Data Engineer"),
    })
    bot = Assistant(cfg)
    assert "I don't have a job from Stripe" in bot.handle("apply to the stripe job")[0]
    assert bot.handle("skip the example job") == [
        "Skip Backend Engineer at Example Corp? It won't come back. Should I go ahead?"]
    assert bot.handle("yes") == ["Skipped Backend Engineer at Example Corp. It won't come back."]
    assert history.status(job.key) == "skipped"
    assert bot.handle("I applied to Globex's data engineer role") == [
        "Recorded: you applied to Data Engineer at Globex. I won't apply to it again."]
    assert history.applied(1)[0][2:4] == ("Globex", "Data Engineer")


def test_pausing_stops_runs_but_not_conversation(cfg, monkeypatch):
    understands(monkeypatch, {"take a break for two days": intent("pause", days=2), "apply now": intent("run"),
                              "start again": intent("resume")})
    bot = Assistant(cfg)
    assert bot.handle("take a break for two days")[0].startswith("Paused. I won't apply to anything until")
    assert control.paused_until(cfg.paths.data)
    assert bot.handle("apply now")[0].startswith("Applications are paused until")
    assert "paused" in bot.handle("status")[0]
    assert bot.handle("start again") == ["Resumed. The next run will apply again."]
    assert control.paused_until(cfg.paths.data) is None


def test_when_the_model_cant_help(cfg, monkeypatch):
    bot = Assistant(cfg)
    monkeypatch.setattr(llm, "structured", lambda *a, **k: None)
    assert bot.handle("frobnicate the thing") == ["Sorry, I didn't understand that. Could you say it another way?"]

    def limited(*a, **k):
        raise llm.PlanLimitReached("Claude usage limit reached")
    monkeypatch.setattr(llm, "structured", limited)
    assert "usage limit or API credit is reached" in bot.handle("find me jobs at startups")[0]


def test_one_run_at_a_time(tmp_path):
    with control.run_lock(tmp_path):
        with pytest.raises(control.RunInProgress):
            with control.run_lock(tmp_path):
                pass
    with control.run_lock(tmp_path):                             # released afterwards
        pass


def test_a_paused_run_only_searches(cfg, monkeypatch):
    from jobagent import pipeline
    control.pause(cfg.paths.data, 1)
    runner = pipeline.Runner(cfg, History(cfg.paths.db), notifier=lambda *a: None)
    monkeypatch.setattr(runner, "discover", lambda: [])
    monkeypatch.setattr(pipeline, "BrowserSession", lambda *a, **k: pytest.fail("a browser was opened"))
    assert runner.run(apply=True) == []
    assert control.last_run(cfg.paths.data)["submit"] == 0


def test_typing_to_it_in_the_terminal(cfg, monkeypatch):
    import builtins
    import contextlib
    import io
    from jobagent.voice import server
    said = iter(["help", "what's waiting", "quit"])
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(said))
    monkeypatch.setattr(llm, "structured", lambda *a, **k: pytest.fail("the model was asked"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert server.text_chat(cfg) == 0
    assert "agent> You can ask" in out.getvalue() and "agent> Your review queue is empty." in out.getvalue()


def test_pause_and_resume_commands(cfg):
    import contextlib
    import io
    from jobagent import cli
    home = str(cfg.paths.home)
    with contextlib.redirect_stdout(io.StringIO()) as out:
        assert cli.main(["--home", home, "pause", "--days", "2"]) == 0
        assert control.paused_until(cfg.paths.data)
        assert cli.main(["--home", home, "resume"]) == 0
    assert control.paused_until(cfg.paths.data) is None and "Paused until" in out.getvalue()
