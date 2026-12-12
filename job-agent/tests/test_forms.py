from __future__ import annotations

import pytest

from jobagent import forms
from jobagent.forms import Field, Mapping

RACE = ["Hispanic or Latino", "White (Not Hispanic or Latino)", "Black or African American (Not Hispanic or Latino)",
        "Two or More Races (Not Hispanic or Latino)", "I don't wish to answer"]
VETERAN = ["I identify as one or more of the classifications of protected veteran", "I am not a protected veteran",
           "I don't wish to answer"]
DISABILITY = ["Yes, I have a disability (or previously had a disability)", "No, I do not have a disability",
              "I do not want to answer"]


@pytest.mark.parametrize("value,options,expected", [
    ("female", ["Male", "Female", "Decline to self-identify"], "Female"),
    ("male", ["Male", "Female", "Decline to self-identify"], "Male"),
    ("male", ["Man", "Woman", "Non-binary", "Prefer not to say"], "Man"),
    ("decline", ["Man", "Woman", "Non-binary", "Prefer not to say"], "Prefer not to say"),
    (True, ["Yes", "No"], "Yes"),
    (False, ["Yes", "No"], "No"),
    ("white", RACE, RACE[1]),
    ("hispanic", RACE, RACE[0]),
    ("two_or_more", RACE, RACE[3]),
    ("not_protected_veteran", VETERAN, VETERAN[1]),
    ("protected_veteran", VETERAN, VETERAN[0]),
    ("yes", DISABILITY, DISABILITY[0]),
    ("no", DISABILITY, DISABILITY[1]),
    ("decline", DISABILITY, DISABILITY[2]),
    ("gay", ["Heterosexual", "Gay or Lesbian", "Bisexual"], "Gay or Lesbian"),
    ("United States", ["Canada", "United States"], "United States"),
    ("Bachelor of Science", ["High school", "Bachelor's degree"], None),     # unclear: the question comes to you
])
def test_match_option(value, options, expected):
    assert forms.match_option(value, options) == expected


def test_profile_keys_are_names_only(profile):
    keys = forms.profile_keys(profile)
    assert {"contact.address.city", "education.0.school", "self_identification.gender",
            "consents.privacy_notice"} <= set(keys)
    assert not any(k.startswith("work_authorization") for k in keys)
    assert profile["contact"]["email"] not in keys


def test_lookup_applies_the_jobs_country(profile, job):
    assert forms.lookup(profile, "work_auth.authorized", job) is True
    assert forms.lookup(profile, "work_auth.needs_sponsorship_now_or_future", job) is False
    job.country = "CA"
    assert forms.lookup(profile, "work_auth.authorized", job) is None        # unlisted country: ask
    assert forms.lookup(profile, "identity.full_name", job) == "Jordan Rivera"


def _resolve(field, mapping, profile, bank, job, overrides=None):
    return forms.resolve(field, mapping, profile, bank, job, "/tmp/resume.pdf",
                         lambda f: "I build data pipelines.", overrides or {})


def M(source, key="", flag="none", confidence=0.95):
    return Mapping(field_id="f0", source=source, key=key, flag=flag, confidence=confidence)


def F(kind, label, options=(), required=True):
    return Field("f0", kind, label, required, list(options))


def test_resolve_profile_bank_file_and_drafts(profile, bank, job):
    radio = _resolve(F("radio", "Authorized?", ["Yes", "No"]), M("profile", "work_auth.authorized"), profile, bank, job)
    assert (radio.value, radio.tier) == ("Yes", "profile")
    heard = _resolve(F("text", "How did you hear about us?"), M("answer_bank", "how_heard"), profile, bank, job)
    assert (heard.value, heard.tier) == ("GitHub", "bank")
    resume = _resolve(F("file", "Resume"), M("resume_file"), profile, bank, job)
    assert (resume.value, resume.tier) == ("/tmp/resume.pdf", "file")
    why = _resolve(F("textarea", "Why us?"), M("free_text"), profile, bank, job)
    assert why.tier == "generated"


def test_resolve_refuses_to_guess(profile, bank, job):
    salary = _resolve(F("text", "Salary"), M("answer_bank", "salary_expectation", "salary"), profile, bank, job)
    assert salary.tier == "unresolved"                                          # null in the bank means ask
    low = _resolve(F("text", "Anything"), M("profile", "contact.email", confidence=0.3), profile, bank, job)
    assert low.tier == "unresolved"
    ssn = _resolve(F("text", "SSN"), M("ask", flag="government_id"), profile, bank, job)
    assert ssn.tier == "unresolved" and ssn.flag == "government_id"
    consent = dict(profile, consents={"privacy_notice": None})
    unset = _resolve(F("checkbox", "I agree to the privacy notice"), M("profile", "consents.privacy_notice"),
                     consent, bank, job)
    assert unset.tier == "unresolved"


def test_folds_hispanic_into_race_lists(profile, bank, job):
    profile["self_identification"].update(race="white", hispanic_or_latino="yes")
    fill = _resolve(F("select", "Race", RACE), M("profile", "self_identification.race"), profile, bank, job)
    assert fill.value == "Hispanic or Latino"


def test_your_answers_win(profile, bank, job):
    field = F("listbox", "How did you hear?", ["LinkedIn", "Company website", "Referral"])
    fill = _resolve(field, M("answer_bank", "how_heard"), profile, bank, job,
                    overrides={forms.cache_key(field): "Referral"})
    assert (fill.value, fill.tier) == ("Referral", "human")


def test_cache_key_is_stable_across_cosmetic_changes():
    a = F("select", "Gender *", ["Male", "Female"])
    b = F("select", "gender  *", ["male", "female"])
    assert forms.cache_key(a) == forms.cache_key(b)
