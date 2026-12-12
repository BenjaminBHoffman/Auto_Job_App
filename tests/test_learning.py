"""Answers you give once are kept, in the right file, so the agent doesn't ask again."""
from __future__ import annotations

import yaml

from jobagent import config, forms, review, review_queue
from jobagent.forms import Field, Fill, Mapping
from jobagent.history import History
from jobagent.matching import FitScore

PROFILE = """# my profile
contact:
  email: "me@example.com"
  address:
    line1: null          # street
    city: null
education:
  - school: "University of Pittsburgh"
    start: null          # MM/YYYY
work_authorization:
  US:
    authorized: null     # true / false
"""


def test_profile_values_are_written_in_place(home):
    home.config_file("profile").write_text(PROFILE, encoding="utf-8")
    assert config.set_profile_value(home, "contact.address.line1", "4200 Fifth Ave")
    assert config.set_profile_value(home, "education.0.start", "08/2023")
    assert config.set_profile_value(home, "work_authorization.US.authorized", True)
    assert not config.set_profile_value(home, "contact.address.postal_code", "15213")     # not written out: no-op
    text = home.config_file("profile").read_text()
    assert 'line1: "4200 Fifth Ave"          # street' in text and "# my profile" in text
    loaded = yaml.safe_load(text)
    assert loaded["education"][0]["start"] == "08/2023" and loaded["work_authorization"]["US"]["authorized"] is True
    assert loaded["contact"]["address"]["city"] is None


def test_bank_answers_are_set_in_place_or_per_company(cfg):
    assert config.set_bank_answer(cfg.paths, "salary_expectation", "$95,000 to $110,000", cfg.bank)
    assert config.set_bank_answer(cfg.paths, "previously_employed", "Yes", cfg.bank, company="Freddie Mac")
    assert config.set_bank_answer(cfg.paths, "previously_employed", "Yes", cfg.bank, company="Nettology LLC")
    reloaded = config.load(cfg.paths).bank
    entry = {b["key"]: b for b in reloaded}
    assert entry["salary_expectation"]["answer"] == "$95,000 to $110,000"
    assert entry["previously_employed"]["answer"] == "No"
    assert entry["previously_employed"]["by_company"] == {"Nettology LLC": "Yes", "Freddie Mac": "Yes"}
    assert "# answer: null means" in cfg.paths.config_file("answer_bank").read_text()   # comments survive


def test_per_company_answers_win_for_that_employer(job):
    entry = {"key": "previously_employed", "answer": "No", "by_company": {"Nettology": "Yes"}}
    assert forms.bank_answer(entry, job) == "No"
    job.company = "Nettology LLC"
    assert forms.bank_answer(entry, job) == "Yes"


def _fill(fid, label, tier, source="", key="", flag="none", kind="text"):
    return Fill(Field(fid, kind, label, True, []), None, tier, flag, "", source, key)


def _queued(cfg, job, fills):
    fit = FitScore(score=88, country_code="US", matched=[], missing=[], dealbreaker="", summary="")
    return review_queue.save(cfg.paths, job=job, fit=fit, adapter="greenhouse", reasons=["needs your answers"],
                             notes=[], tailored=None, fills=fills, drafts={}, screenshot=False)


def test_answers_you_give_go_where_the_agent_looks_first(cfg, job):
    history = History(cfg.paths.db)
    fills = [
        _fill("a", "Street address", "unresolved", "profile", "contact.address.line1"),
        _fill("b", "Desired salary", "unresolved", "answer_bank", "salary_expectation", flag="salary"),
        _fill("c", "Do you have a valid driver's license?", "unresolved", "ask"),
        _fill("d", "Have you previously worked for Example Corp?", "unresolved", "answer_bank", "previously_employed"),
        _fill("e", "Social Security number", "unresolved", "ask", flag="government_id"),
        _fill("f", "Why Example Corp?", "generated", "free_text", kind="textarea"),
        _fill("g", "Are you legally authorized to work here?", "unresolved", "profile", "work_auth.authorized"),
    ]
    item = _queued(cfg, job, fills)
    history.record_job(job, "greenhouse", "queued")
    ck = {f.field.id: forms.cache_key(f.field) for f in fills}
    answers = {ck["a"]: "4200 Fifth Ave", ck["b"]: "$95,000", ck["c"]: "Yes", ck["d"]: "No",
               ck["e"]: "123-45-6789", ck["f"]: "Because.", ck["g"]: "Yes"}
    saved = review.save_answers(cfg, history, item, answers, remember=set(answers), scopes={ck["d"]: "company"})
    assert "profile.yaml contact.address.line1" in saved and "profile.yaml work_authorization.US.authorized" in saved
    assert "answer_bank.yaml salary_expectation" in saved
    assert "answer_bank.yaml previously_employed for Example Corp" in saved
    assert len(saved) == 5                                    # never the SSN or the drafted essay

    again = config.load(cfg.paths)
    assert again.profile["contact"]["address"]["line1"] == "4200 Fifth Ave"
    assert again.profile["work_authorization"]["US"]["authorized"] is True
    bank = {b["key"]: b for b in again.bank}
    assert bank["salary_expectation"]["answer"] == "$95,000"
    assert bank["previously_employed"]["by_company"]["Example Corp"] == "No"
    license_entry = next(b for b in again.bank if "license" in b["examples"][0])
    assert license_entry["answer"] == "Yes"
    assert "123-45-6789" not in cfg.paths.config_file("answer_bank").read_text()

    # next time, the same questions fill themselves
    m = Mapping(field_id="a", source="profile", key="contact.address.line1", flag="none", confidence=1.0)
    assert forms.resolve(fills[0].field, m, again.profile, again.bank, job, None, lambda f: "").value == \
        "4200 Fifth Ave"
    m = Mapping(field_id="c", source="answer_bank", key=license_entry["key"], flag="none", confidence=1.0)
    assert forms.resolve(fills[2].field, m, again.profile, again.bank, job, None, lambda f: "").value == "Yes"
    cached = again.label_cache[ck["c"]]
    assert (cached["source"], cached["key"], cached["label"]) == ("answer_bank", license_entry["key"],
                                                                  "Do you have a valid driver's license?")


def test_approving_remembers_too(cfg, job):
    history = History(cfg.paths.db)
    fills = [_fill("c", "Are you willing to travel up to 25%?", "unresolved", "ask")]
    item = _queued(cfg, job, fills)
    history.record_job(job, "greenhouse", "queued")
    key = forms.cache_key(fills[0].field)
    saved = review.approve(cfg, history, item, {key: "Yes"}, remember={key})
    assert saved and any("travel" in b["examples"][0] and b["answer"] == "Yes" for b in config.load(cfg.paths).bank)


def test_a_new_question_naming_the_employer_is_saved_generally():
    assert review.names_company("Have you previously worked for Freddie Mac?", "Freddie Mac")
    assert review.names_company("Why do you want to work at Example?", "Example Corp")
    assert not review.names_company("Are you willing to relocate?", "Example Corp")
    assert review._generalize("Have you worked at Example Corp before?", "Example Corp") == \
        "Have you worked at {company} before?"
