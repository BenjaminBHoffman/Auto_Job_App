from __future__ import annotations

from jobagent.history import History


def test_status_lifecycle(tmp_path, job):
    h = History(tmp_path / "agent.db")
    assert h.status(job.key) is None and not h.seen(job.key)
    h.record_job(job, "greenhouse", "queued")
    assert h.seen(job.key)
    h.set_status(job.key, "retry")
    assert not h.seen(job.key) and h.pending() == [job.key]
    h.set_status(job.key, "approved")
    assert h.pending() == [job.key]
    h.record_job(job, "greenhouse", "submitted", auto=True)
    assert h.auto_submits_today() == 1 and h.company_applications_30d("example corp") == 1
    assert h.counts() == {"submitted": 1}


def test_trust_counts_only_clean_reviews(tmp_path):
    h = History(tmp_path / "agent.db")
    for clean in (True, True, False):
        h.record_review("workday", clean)
    assert h.clean_reviews("workday") == 2 and h.trust() == {"workday": 2}
