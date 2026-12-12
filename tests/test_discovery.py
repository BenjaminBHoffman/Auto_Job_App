from __future__ import annotations

import pytest

from jobagent import discovery
from jobagent.discovery import Job

from helpers import FakeHTTP


@pytest.mark.parametrize("url,expected", [
    ("https://boards.greenhouse.io/examplecorp/jobs/123", ("greenhouse", "examplecorp")),
    ("https://job-boards.greenhouse.io/examplecorp/jobs/123", ("greenhouse", "examplecorp")),
    ("https://boards.greenhouse.io/embed/job_app?for=examplecorp&token=123", ("greenhouse", "examplecorp")),
    ("https://jobs.lever.co/examplestartup/0a1b", ("lever", "examplestartup")),
    ("https://jobs.ashbyhq.com/exampleai/5f6e/application", ("ashby", "exampleai")),
    ("https://acme.wd5.myworkdayjobs.com/Careers/job/123", ("workday", "acme")),
    ("https://www.linkedin.com/comm/jobs/view/3912345678?trackingId=x", ("linkedin", "3912345678")),
    ("https://www.indeed.com/viewjob?jk=abc123", ("indeed", "abc123")),
    ("https://example.com/careers", ("unknown", "")),
])
def test_detect_ats(url, expected):
    assert discovery.detect_ats(url) == expected


def test_same_role_from_two_sources_has_one_key():
    a = Job("Example Corp, Inc.", "Software Engineer", [], "", "")
    b = Job("Example Corp", "Software Engineer!", ["NYC"], "", "")
    assert a.key == b.key


def test_feeds_parse(monkeypatch):
    http = FakeHTTP({
        "boards-api.greenhouse.io": {"jobs": [{"title": "Backend Engineer", "location": {"name": "Remote"},
                                               "absolute_url": "https://boards.greenhouse.io/examplecorp/jobs/1",
                                               "content": "&lt;p&gt;Python&lt;/p&gt;",
                                               "updated_at": "2026-12-01T10:00:00Z"}]},
        "api.lever.co": [{"text": "Platform Engineer", "categories": {"location": "Austin"},
                          "hostedUrl": "https://jobs.lever.co/startup/abc", "descriptionPlain": "Go",
                          "createdAt": 1764000000000, "workplaceType": "remote"}],
        "api.ashbyhq.com": {"jobs": [{"title": "Data Engineer", "location": "New York", "isListed": True,
                                      "jobUrl": "https://jobs.ashbyhq.com/exampleai/1", "descriptionPlain": "SQL",
                                      "publishedAt": "2026-12-02T00:00:00Z", "isRemote": False}]},
    })
    monkeypatch.setattr(discovery, "HTTP", http)
    gh = discovery.greenhouse("examplecorp", "Example Corp")[0]
    assert (gh.company, gh.ats, gh.description) == ("Example Corp", "greenhouse", "Python")
    lv = discovery.lever("startup")[0]
    assert lv.remote is True and lv.posted_at == 1764000000
    ab = discovery.ashby("exampleai")[0]
    assert ab.locations == ["New York"] and ab.posted_at


def test_github_lists_read_the_listings_file(monkeypatch):
    http = FakeHTTP({"raw.githubusercontent.com": [
        {"company_name": "Acme", "title": "New Grad SWE", "locations": ["Remote"], "active": True,
         "is_visible": True, "url": "https://acme.wd5.myworkdayjobs.com/Careers/job/1", "date_posted": 1764000000,
         "sponsorship": "No sponsorship"},
        {"company_name": "Gone", "title": "Closed", "locations": [], "active": False, "is_visible": True,
         "url": "https://x.example"}]})
    monkeypatch.setattr(discovery, "HTTP", http)
    jobs = discovery.github_list("SimplifyJobs/New-Grad-Positions")
    assert len(jobs) == 1 and jobs[0].ats == "workday" and jobs[0].sponsorship_note == "No sponsorship"


def test_snowball_adds_new_boards_once():
    watch = [{"ats": "greenhouse", "token": "examplecorp"}]
    jobs = [Job("Initech", "SWE", [], "https://jobs.lever.co/initech/1", "x"),
            Job("Initech", "SWE 2", [], "https://jobs.lever.co/initech/2", "x"),
            Job("Example", "SWE", [], "https://boards.greenhouse.io/examplecorp/jobs/3", "x")]
    discovery.snowball(jobs, watch)
    assert watch[1:] == [{"ats": "lever", "token": "initech", "name": "Initech"}]


def test_find_on_ats_flags_guessed_boards(monkeypatch):
    monkeypatch.setattr(discovery, "_feed_cache", {})
    http = FakeHTTP({"boards-api.greenhouse.io/v1/boards/initech/": {"jobs": [
        {"title": "Backend Engineer", "location": {"name": "Remote"},
         "absolute_url": "https://boards.greenhouse.io/initech/jobs/9", "content": "", "updated_at": None}]}})
    monkeypatch.setattr(discovery, "HTTP", http)
    alert = Job("Initech", "Backend Engineer", ["Remote"], "https://www.linkedin.com/jobs/view/1", "email:linkedin",
                ats="linkedin")
    found = discovery.find_on_ats(alert, watchlist=[])
    assert found.ats == "greenhouse" and found.verify_company and found.source == "email:linkedin"


def test_job_from_url_prefers_the_feed(monkeypatch):
    monkeypatch.setattr(discovery, "_feed_cache", {})
    http = FakeHTTP({"api.lever.co/v0/postings/startup": [
        {"text": "Platform Engineer", "categories": {"location": "Austin"},
         "hostedUrl": "https://jobs.lever.co/startup/abc", "descriptionPlain": "Go and Kubernetes",
         "createdAt": 1764000000000}]})
    monkeypatch.setattr(discovery, "HTTP", http)
    job = discovery.job_from_url("https://jobs.lever.co/startup/abc/apply", [])
    assert job.title == "Platform Engineer" and job.description.startswith("Go")
