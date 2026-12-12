"""End to end on stand-in sites: real browser, real pipeline, stand-in models."""
from __future__ import annotations

import pytest

from jobagent import accounts, review, review_queue
from jobagent.discovery import Job
from jobagent.history import History
from jobagent.matching import FitScore
from jobagent.pipeline import Runner

from helpers import fake_models, fixture, keyword_mapper, serve, session_for

RULES = [(r"first name", "profile", "identity.first_name"), (r"last name", "profile", "identity.last_name"),
         (r"email", "profile", "contact.email"), (r"phone", "profile", "contact.phone"),
         (r"resume", "resume_file", ""), (r"gender", "profile", "self_identification.gender"),
         (r"authorized", "profile", "work_auth.authorized"), (r"why", "free_text", "")]
FIT = FitScore(score=90, country_code="US", matched=["Python"], missing=[], dealbreaker="", summary="Strong match.")


@pytest.mark.browser
def test_greenhouse_review_then_approval_then_submit(cfg, job, monkeypatch):
    from playwright.sync_api import sync_playwright
    fake_models(monkeypatch, cfg.master, keyword_mapper(RULES))
    history = History(cfg.paths.db)
    runner = Runner(cfg, history, notifier=lambda title, message: None)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        session = session_for(browser)
        serve(session.context, "https://boards.greenhouse.io/", {
            "/examplecorp/jobs/1": fixture("greenhouse_job.html"),
            "/examplecorp/jobs/1/confirmation": fixture("greenhouse_confirmation.html")})

        first = runner.apply_one(session, job, FIT)                # new adapter, drafted answer: to your queue
        assert first.action == "review"
        item = review_queue.load(cfg.paths, job.key)
        by_label = {f["label"]: f for f in item["fields"]}
        assert by_label["Email *"]["value"] == "jordan.rivera@example.com"
        assert by_label["Gender"]["value"] == "Decline to self-identify"
        assert by_label["Why do you want to work at Example Corp?"]["tier"] == "generated"
        assert history.status(job.key) == "queued" and item["screenshot"]

        review.approve(cfg, history, item)                          # you approve it as shown
        job_again, fit_again, _ = runner.pending_items()[0]
        second = runner.apply_one(session, job_again, fit_again)
        assert second.action == "submit"
        assert history.status(job.key) == "submitted" and history.auto_submits_today() == 0
        assert session.page.url.endswith("/confirmation")
        browser.close()


@pytest.mark.browser
def test_workday_account_wizard_and_submit(cfg, monkeypatch):
    from playwright.sync_api import sync_playwright
    fake_models(monkeypatch, cfg.master, keyword_mapper(RULES))
    cfg.settings["policy"]["trusted_adapters"] = ["workday"]
    history = History(cfg.paths.db)
    runner = Runner(cfg, history, notifier=lambda title, message: None)
    job = Job(company="Acme", title="Data Engineer", locations=["Remote"], ats="workday", source="github:x",
              url="https://acme.wd5.myworkdayjobs.com/en-US/careers/job/123", description="SQL", country="US")
    base = "/en-US/careers/job/123"
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        session = session_for(browser)
        serve(session.context, "https://acme.wd5.myworkdayjobs.com/", {
            base: fixture("workday_job.html"), f"{base}/apply": fixture("workday_apply.html"),
            f"{base}/apply/account": fixture("workday_account.html"),
            f"{base}/apply/my-information": fixture("workday_my_information.html"),
            f"{base}/apply/review": fixture("workday_review.html"), f"{base}/apply/done": fixture("workday_done.html")})
        decision = runner.apply_one(session, job, FIT)
        assert decision.action == "submit", decision.reasons
        assert session.page.url.endswith("/apply/done")
        assert accounts.has_account("acme.wd5.myworkdayjobs.com", cfg.profile["contact"]["email"])
        browser.close()


@pytest.mark.browser
def test_workday_account_needs_your_consent(cfg, monkeypatch):
    from playwright.sync_api import sync_playwright
    fake_models(monkeypatch, cfg.master, keyword_mapper(RULES))
    cfg.profile["consents"]["privacy_notice"] = None
    history = History(cfg.paths.db)
    runner = Runner(cfg, history, notifier=lambda title, message: None)
    job = Job(company="Globex", title="Data Engineer", locations=[], ats="workday", source="x",
              url="https://globex.wd1.myworkdayjobs.com/en-US/careers/job/123", description="SQL", country="US")
    base = "/en-US/careers/job/123"
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        session = session_for(browser)
        serve(session.context, "https://globex.wd1.myworkdayjobs.com/", {
            base: fixture("workday_job.html"), f"{base}/apply": fixture("workday_apply.html"),
            f"{base}/apply/account": fixture("workday_account.html")})
        decision = runner.apply_one(session, job, FIT)
        assert decision.action == "review" and "privacy_notice" in decision.reasons[0]
        browser.close()


@pytest.mark.browser
def test_latex_mode_uses_your_tex_and_reuses_what_you_approved(cfg, job, monkeypatch):
    import shutil
    from pathlib import Path
    from playwright.sync_api import sync_playwright
    from jobagent import llm
    if shutil.which("pdflatex") is None:
        pytest.skip("pdflatex isn't installed")
    fake_models(monkeypatch, cfg.master, keyword_mapper(RULES))
    ident, contact = cfg.profile["identity"], cfg.profile["contact"]
    base = (Path(__file__).parent / "fixtures" / "latex_base.tex").read_text()
    cfg.resume_tex = (base.replace("Ada Lovelace", f"{ident['first_name']} {ident['last_name']}")
                      .replace("ada@example.com", contact["email"]).replace("555-201-0147", contact["phone"]))
    cfg.tailor_prompt = "You are an expert resume tailor."
    cfg.settings["resume"].update(format="latex", web_research=False)
    replies = []

    def chat(model, system, messages, max_tokens=0, tools=None):
        assert system[0]["text"] == cfg.tailor_prompt                # your prompt, word for word
        sent = messages[0]["content"][0]["text"]
        assert contact["email"] not in sent
        replies.append(sent)
        return sent.split("<base_resume>\n", 1)[1].split("\n</base_resume>", 1)[0]
    monkeypatch.setattr(llm, "chat", chat)

    history = History(cfg.paths.db)
    runner = Runner(cfg, history, notifier=lambda title, message: None)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        session = session_for(browser)
        serve(session.context, "https://boards.greenhouse.io/", {
            "/examplecorp/jobs/1": fixture("greenhouse_job.html"),
            "/examplecorp/jobs/1/confirmation": fixture("greenhouse_confirmation.html")})
        first = runner.apply_one(session, job, FIT)
        assert first.action == "review"
        item = review_queue.load(cfg.paths, job.key)
        assert contact["email"] in item["tex"] and item["tailored"] is None
        assert Path(item["resume_pdf"]).exists()
        review.approve(cfg, history, item)
        job_again, fit_again, _ = runner.pending_items()[0]
        assert runner.apply_one(session, job_again, fit_again).action == "submit"
        assert len(replies) == 1                                       # the approved .tex was reused
        browser.close()
