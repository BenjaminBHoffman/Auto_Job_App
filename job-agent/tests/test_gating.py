from __future__ import annotations

from jobagent import gating
from jobagent.forms import Field, Fill
from jobagent.matching import FitScore


class FakeHistory:
    def __init__(self, clean=0, company=0, today=0):
        self.clean, self.company, self.today = clean, company, today

    def clean_reviews(self, adapter):
        return self.clean

    def company_applications_30d(self, company):
        return self.company

    def auto_submits_today(self):
        return self.today


def fit(score=88, dealbreaker=""):
    return FitScore(score=score, country_code="US", matched=[], missing=[], dealbreaker=dealbreaker, summary="")


def fill(tier="profile", required=True, flag="none", label="Email"):
    return Fill(Field("f0", "text", label, required, []), "x" if tier != "unresolved" else None, tier, flag)


def test_clean_trusted_application_submits(job, settings):
    policy = dict(settings["policy"], trusted_adapters=["greenhouse"])
    d = gating.decide(job, fit(), [fill()], "greenhouse", FakeHistory(), policy, [])
    assert d.action == "submit" and not d.reasons


def test_new_adapter_and_drafts_go_to_review(job, settings):
    d = gating.decide(job, fit(), [fill(), fill("generated", label="Why us?")], "workday", FakeHistory(),
                      settings["policy"], [])
    assert d.action == "review"
    assert any("hasn't earned auto-submit" in r for r in d.reasons)
    assert any("drafted answer" in r for r in d.reasons)


def test_trust_is_earned(job, settings):
    d = gating.decide(job, fit(), [fill()], "workday", FakeHistory(clean=5), settings["policy"], [])
    assert d.action == "submit"


def test_low_fit_is_skipped_and_dealbreakers_too(job, settings):
    assert gating.decide(job, fit(40), [], "greenhouse", FakeHistory(), settings["policy"], []).action == "skip"
    assert gating.decide(job, fit(95, "needs a clearance"), [], "greenhouse", FakeHistory(),
                         settings["policy"], []).action == "skip"


def test_approval_skips_soft_checks_but_not_hard_ones(job, settings):
    soft_only = [fill(), fill("generated", label="Why us?")]
    approved = gating.decide(job, fit(70), soft_only, "workday", FakeHistory(today=99), settings["policy"], [],
                             approved=True)
    assert approved.action == "submit"
    hard = [fill("unresolved", label="Salary")]
    still = gating.decide(job, fit(70), hard, "workday", FakeHistory(), settings["policy"], [], approved=True)
    assert still.action == "review" and "needs your answer" in still.reasons[0]


def test_always_ask_unless_you_answered(job, settings):
    policy = dict(settings["policy"], trusted_adapters=["greenhouse"])
    flagged = fill("bank", flag="references", label="References")
    assert gating.decide(job, fit(), [flagged], "greenhouse", FakeHistory(), policy, []).action == "review"
    yours = fill("human", flag="references", label="References")
    assert gating.decide(job, fit(), [yours], "greenhouse", FakeHistory(), policy, []).action == "submit"


def test_unreadable_resume_blocks(job, settings):
    policy = dict(settings["policy"], trusted_adapters=["greenhouse"])
    d = gating.decide(job, fit(), [fill()], "greenhouse", FakeHistory(), policy, ["text not extractable: 'x'"])
    assert d.action == "review"
