from __future__ import annotations

import pytest

from jobagent import llm, tailor
from jobagent.tailor import Bullet, Check, Checks, Entry, Tailored


def test_mechanical_checks_revert_and_drop(master):
    t = Tailored(summary="Backend engineer.", gaps=["Rust"], skills=["Python", "Rust", "kafka"], entries=[
        Entry(entry_id="acme", bullets=[
            Bullet(text="Built a Kafka event pipeline handling 2M events/day for reporting.", source_ids=["acme-1"]),
            Bullet(text="Cut infrastructure cost 40% by moving 14 services to Kubernetes.", source_ids=["acme-2"]),
            Bullet(text="Owned on-call for payments.", source_ids=["zzz-9"])]),
        Entry(entry_id="made-up-job", bullets=[])])
    fixed, log = tailor.mechanical_checks(t, master)
    texts = [b.text for b in fixed.entries[0].bullets]
    assert len(fixed.entries) == 1 and len(texts) == 2
    assert texts[1] == master["experience"][0]["bullets"][1]["text"]        # invented "40%" reverted
    assert fixed.skills == ["Python", "Kafka"]
    assert any("dropped unknown entry" in line for line in log)


def test_model_checks_revert_unsupported_rewrites(master, monkeypatch):
    t = Tailored(summary="", gaps=[], skills=[], entries=[Entry(entry_id="acme", bullets=[
        Bullet(text="Architected the company's entire event platform on Kafka.", source_ids=["acme-1"])])])
    monkeypatch.setattr(llm, "structured", lambda *a, **k: Checks(results=[Check(index=0, supported=False,
                                                                                 issue="larger scope")]))
    fixed, log = tailor.model_checks(t, master, "local/qwen4")
    assert fixed.entries[0].bullets[0].text == master["experience"][0]["bullets"][0]["text"]
    assert "larger scope" in log[0]


def test_unchecked_rewrites_count_as_failures(master, monkeypatch):
    t = Tailored(summary="", gaps=[], skills=[], entries=[Entry(entry_id="acme", bullets=[
        Bullet(text="Built event pipelines on Kafka.", source_ids=["acme-1"])])])
    monkeypatch.setattr(llm, "structured", lambda *a, **k: None)              # the checker failed
    fixed, _ = tailor.model_checks(t, master, "local/qwen4")
    assert fixed.entries[0].bullets[0].text == master["experience"][0]["bullets"][0]["text"]


@pytest.mark.browser
def test_render_pdf_round_trip(master, profile, tmp_path):
    from playwright.sync_api import sync_playwright
    t = Tailored(summary=master["summary"].strip(), gaps=[], skills=["Python", "Kafka"], entries=[
        Entry(entry_id="acme", bullets=[Bullet(text=b["text"], source_ids=[b["id"]])
                                        for b in master["experience"][0]["bullets"]])])
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        problems = tailor.render_pdf(t, master, profile, tmp_path / "r.pdf", browser)
        browser.close()
    assert problems == [] and (tmp_path / "r.pdf").stat().st_size > 1000
