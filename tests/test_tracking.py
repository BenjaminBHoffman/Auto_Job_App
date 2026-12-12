"""Applications are never repeated: by job, by URL, and for ones you made without the agent."""
from __future__ import annotations

import dataclasses
import json
from datetime import datetime

from jobagent import applied, cli, llm, matching, review_queue
from jobagent.applied import Confirmation, Confirmations
from jobagent.history import History, normalize_url
from jobagent.matching import FitScore

FIT = FitScore(score=90, country_code="US", matched=[], missing=[], dealbreaker="", summary="")


def test_one_spelling_per_posting():
    same = {normalize_url(u) for u in (
        "https://boards.greenhouse.io/acme/jobs/123?gh_src=abc&utm_source=linkedin",
        "http://www.boards.greenhouse.io/acme/jobs/123/",
        "https://boards.greenhouse.io/acme/jobs/123")}
    assert len(same) == 1
    assert normalize_url("https://jobs.lever.co/acme/7f3e/apply") == normalize_url("https://jobs.lever.co/acme/7f3e")
    assert normalize_url("https://jobs.ashbyhq.com/acme/9b1/application?src=x").endswith("/acme/9b1")
    assert "gh_jid=55" in normalize_url("https://acme.com/careers?utm_medium=x&gh_jid=55")   # the job id stays


def test_ranking_skips_a_posting_you_applied_to_under_another_name(cfg, job, monkeypatch):
    history = History(cfg.paths.db)
    history.record("other-key", "Example Corporation", "Software Engineer I", job.url + "?utm_source=x", "you",
                   "submitted")
    monkeypatch.setattr(matching, "score_fit", lambda *a: FIT)
    from jobagent.pipeline import Runner
    runner = Runner(cfg, history, notifier=lambda *a: None)
    fresh = dataclasses.replace(job, url="https://boards.greenhouse.io/examplecorp/jobs/2")
    ranked = runner.rank([job, fresh])
    assert [j.url for _, j, _ in ranked] == [fresh.url]


def test_recording_your_own_application_takes_it_out_of_the_queue(cfg, job):
    history = History(cfg.paths.db)
    review_queue.save(cfg.paths, job=job, fit=FIT, adapter="greenhouse", reasons=["needs your answer"], notes=[],
                      tailored=None, fills=[], drafts={}, screenshot=False)
    history.record_job(job, "greenhouse", "approved")              # approved, but you applied first
    assert applied.record_outside(cfg.paths, history, job.company, job.title, job.url) == \
        f"{job.company}: {job.title}"
    assert history.status(job.key) == "submitted" and history.pending() == []
    assert review_queue.load(cfg.paths, job.key)["state"] == "resolved"
    assert applied.record_outside(cfg.paths, history, "Example Corp Inc.", job.title) == ""    # same job, recorded


def test_importing_past_applications_from_a_csv(cfg, tmp_path):
    history = History(cfg.paths.db)
    path = tmp_path / "past.csv"
    path.write_text("Company,Title,URL,Date\nAcme,Data Engineer,https://jobs.lever.co/acme/1,2026-11-20\n"
                    "Acme,Data Engineer,,\nGlobex,,,\n,Orphan Role,,\n", encoding="utf-8")
    assert applied.import_csv(cfg.paths, history, path) == (2, 2)
    when = {company: ts for ts, _, company, _, _ in history.applied(days=365)}
    assert datetime.fromtimestamp(when["Acme"]).date().isoformat() == "2026-11-20"
    assert history.company_applications_30d("Globex") == 1         # a company-level record still counts


def _inbox():
    return [
        {"id": "<1@x>", "date": 1_765_000_000, "from": "Acme <no-reply@greenhouse.io>",
         "subject": "Thank you for applying to Acme", "body": "We received your application for Data Engineer."},
        {"id": "<2@x>", "date": 1_765_000_100, "from": "LinkedIn <jobalerts-noreply@linkedin.com>",
         "subject": "30 new jobs for software engineer", "body": "Jobs you may be interested in."},
        {"id": "<3@x>", "date": 1_765_000_200, "from": "Globex Careers <careers@globex.com>",
         "subject": "Update on your application", "body": "Regarding your application for ML Engineer: we've decided"
                                                          " to move forward with other candidates."},
        {"id": "<4@x>", "date": 1_765_000_300, "from": "Initech <talent@initech.com>",
         "subject": "Thanks for your interest in Initech!", "body": "Thanks for your interest in Initech. Our team "
                                                                    "is reviewing your application."},
    ]


def test_confirmation_emails_record_what_you_applied_to(cfg, monkeypatch):
    history = History(cfg.paths.db)
    cfg.settings["sources"]["email_alerts"] = {"imap_host": "imap.example.com", "user": "me@example.com",
                                               "mailbox": "Job Alerts"}
    read = []

    def model(model, system, user, output, max_tokens=0):
        read.append(user)
        names = {"Acme": ("Acme", "Data Engineer"), "Globex": ("Globex", "ML Engineer"), "Initech": ("Initech", "")}
        results = []
        for i, block in enumerate(user.split("\n\n[")):
            company = next((c for c in names if c in block), None)
            results.append(Confirmation(index=i, applied=company is not None,
                                        company=names[company][0] if company else "",
                                        title=names[company][1] if company else ""))
        return Confirmations(results=results)
    monkeypatch.setattr(llm, "structured", model)

    found = applied.scan_confirmations(cfg, history, "pw", fetch=lambda *a: _inbox())
    assert sorted(found) == ["Acme: Data Engineer", "Globex: ML Engineer", "Initech: (role not named)"]
    assert "30 new jobs" not in read[0]                          # the alert never reached the model
    state = json.loads((cfg.paths.data / applied.STATE_FILE).read_text())
    assert state["last_scan"] and "<1@x>" in state["seen"]
    assert applied.scan_confirmations(cfg, history, "pw", fetch=lambda *a: _inbox()) == []
    assert len(read) == 1                                         # already-read emails aren't read again


def test_a_failed_read_is_retried(cfg, monkeypatch):
    history = History(cfg.paths.db)
    cfg.settings["sources"]["email_alerts"] = {"imap_host": "imap.example.com", "user": "me@example.com",
                                               "mailbox": "Job Alerts"}
    monkeypatch.setattr(llm, "structured", lambda *a, **k: None)
    assert applied.scan_confirmations(cfg, history, "pw", fetch=lambda *a: _inbox()) == []
    state = json.loads((cfg.paths.data / applied.STATE_FILE).read_text())
    assert state["last_scan"] is None and "<1@x>" not in state["seen"]


def test_apply_by_url_refuses_a_job_you_applied_to(cfg, job, monkeypatch):
    from jobagent import discovery
    from jobagent.pipeline import Runner
    history = History(cfg.paths.db)
    history.record_job(job, "greenhouse", "submitted")
    monkeypatch.setattr(discovery, "job_from_url", lambda url, watchlist: job)
    decision = Runner(cfg, history, notifier=lambda *a: None).apply_url(job.url)
    assert decision.action == "skip" and "already applied" in decision.reasons[0]


def test_the_applied_command_records_and_lists(cfg):
    import contextlib
    import io
    home, buffer = str(cfg.paths.home), io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert cli.main(["--home", home, "applied", "--company", "Acme", "--title", "Data Engineer"]) == 0
        assert cli.main(["--home", home, "applied", "--company", "Acme", "--title", "Data Engineer"]) == 0
    out = buffer.getvalue()
    assert "Recorded: Acme: Data Engineer" in out and "Already recorded" in out
    assert "by you" in out and "Applications in the last 30 days: 1" in out
