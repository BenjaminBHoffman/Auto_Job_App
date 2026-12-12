from __future__ import annotations

import dataclasses

from jobagent import matching


SEARCH = {"titles_include": ["software engineer", "engineer"], "titles_exclude": ["intern", "sr.", "senior"],
          "locations": [], "max_age_days": 14, "exclude_companies": []}


def passes(job, title):
    return matching.passes_filters(dataclasses.replace(job, title=title, posted_at=None), SEARCH, False)


def test_excluded_words_only_match_whole_words(job):
    assert not passes(job, "Software Engineer Intern")
    assert not passes(job, "Sr. Software Engineer")
    assert passes(job, "Internal Tools Engineer")              # "intern" is not "internal"
    assert passes(job, "International Payments Engineer")


def test_included_terms_still_match_inside_words(job):
    assert passes(job, "Software Engineering, New Grad")        # "engineer" finds "engineering"
    assert not passes(job, "Product Designer")
