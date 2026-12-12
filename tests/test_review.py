from __future__ import annotations

import yaml

from jobagent import config, forms, review, review_queue
from jobagent.forms import Field, Fill
from jobagent.history import History
from jobagent.matching import FitScore
from jobagent.tailor import Bullet, Entry, Tailored


def _item(cfg, job):
    fills = [
        Fill(Field("f0", "email", "Email *", True, []), "jordan.rivera@example.com", "profile", source="profile",
             key="contact.email"),
        Fill(Field("f1", "text", "Are you open to travel? *", True, []), None, "unresolved", note="no confident mapping"),
        Fill(Field("f2", "textarea", "Why Example Corp?", False, []), "I build pipelines.", "generated",
             source="free_text"),
    ]
    tailored = Tailored(summary="", gaps=[], skills=[], entries=[
        Entry(entry_id="acme", bullets=[Bullet(text="Built a Kafka pipeline.", source_ids=["acme-1"])])])
    fit = FitScore(score=84, country_code="US", matched=[], missing=[], dealbreaker="", summary="Good match.")
    item = review_queue.save(cfg.paths, job=job, fit=fit, adapter="greenhouse", reasons=["needs your answer"],
                             notes=[], tailored=tailored, fills=fills,
                             drafts={forms.cache_key(fills[2].field): "I build pipelines."}, screenshot=False)
    return item, fills


def test_answers_are_saved_learned_and_retried(cfg, job):
    history = History(cfg.paths.db)
    item, fills = _item(cfg, job)
    history.record_job(job, "greenhouse", "queued")
    travel = forms.cache_key(fills[1].field)
    review.save_answers(cfg, history, item, {travel: "Yes, up to 20%"}, remember={travel})
    assert history.status(job.key) == "retry" and history.clean_reviews("greenhouse") == 1
    bank = yaml.safe_load(cfg.paths.config_file("answer_bank").read_text())
    assert bank[-1]["answer"] == "Yes, up to 20%"
    cache = config._read_json(cfg.paths.label_cache, {})
    assert cache[travel]["source"] == "answer_bank"
    learned = cache[forms.cache_key(fills[0].field)]
    assert {k: learned[k] for k in ("source", "key", "flag")} == {"source": "profile", "key": "contact.email",
                                                                  "flag": "none"}
    assert learned["label"] == fills[0].field.label          # kept so `jobagent evaluate` can replay it
    saved = review_queue.load(cfg.paths, job.key)
    assert saved["state"] == "resolved" and saved["overrides"][travel] == "Yes, up to 20%"
    assert review_queue.list_open(cfg.paths) == []


def test_approval_turns_drafts_into_your_answers(cfg, job):
    history = History(cfg.paths.db)
    item, fills = _item(cfg, job)
    history.record_job(job, "greenhouse", "queued")
    travel = forms.cache_key(fills[1].field)
    assert review.missing_required(item, {}) == ["Are you open to travel? *"]
    assert review.missing_required(item, {travel: "Yes"}) == []
    review.approve(cfg, history, item, {travel: "Yes"})
    saved = review_queue.load(cfg.paths, job.key)
    assert saved["overrides"][forms.cache_key(fills[2].field)] == "I build pipelines."
    assert history.status(job.key) == "approved"


def test_manual_items_and_dismissals(cfg, job):
    history = History(cfg.paths.db)
    item, _ = _item(cfg, job)
    item["adapter"] = "manual"
    assert not review.approvable(item)
    review.mark_applied(cfg, history, item)
    assert history.status(job.key) == "submitted"
    review.dismiss(cfg, history, item)
    assert history.status(job.key) == "skipped"


def test_bullets_are_shown_next_to_their_sources(cfg, job, master):
    item, _ = _item(cfg, job)
    heading, rows = review.bullet_sources(item, master)[0]
    assert heading == "Software Engineer, Acme Corp"
    assert rows[0] == ("Built a Kafka pipeline.", [master["experience"][0]["bullets"][0]["text"]])
