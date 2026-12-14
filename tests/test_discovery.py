"""Discovery from the public feeds, the self-growing watchlist, and failure isolation (FR-G1, NFR-7.2, NFR-1.3).

The feed payloads follow the shapes in each platform's public documentation (checked December 2026)."""

from __future__ import annotations

import unittest
from typing import Any

from assistant.plugins.jobs.discovery import (
    MAX_DESCRIPTION,
    Board,
    FeedError,
    Watchlist,
    board_from_url,
    discover,
    fetch_board,
    get_json,
    parse_ashby,
    parse_greenhouse,
    parse_lever,
    parse_simplify,
)
from tests.helpers import StandIn, TempDirTestCase

DEC_10 = 1796860800
GREENHOUSE = {"jobs": [{
    "id": 127817, "title": "Data Engineer", "updated_at": "2026-12-10T10:55:28-05:00",
    "location": {"name": "Remote - US"}, "absolute_url": "https://boards.greenhouse.io/acme/jobs/127817?gh_src=feed",
    "content": "&lt;p&gt;Build &lt;strong&gt;pipelines&lt;/strong&gt;.&lt;/p&gt;&lt;script&gt;steal()&lt;/script&gt;"
               "&lt;p&gt;Apply: https://example.com/apply?token=abc123&lt;/p&gt;",
}], "meta": {"total": 1}}
LEVER = [{"id": "ad208490", "text": "Analytics Engineer", "categories": {"location": "Boston, MA", "team": "Data"},
          "hostedUrl": "https://jobs.lever.co/initech/ad208490",
          "applyUrl": "https://jobs.lever.co/initech/ad208490/apply",
          "createdAt": DEC_10 * 1000, "descriptionPlain": "Model data in SQL.", "workplaceType": "hybrid"}]
ASHBY = {"apiVersion": "1", "jobs": [
    {"title": "Platform Engineer", "location": "New York", "isListed": True, "isRemote": False,
     "descriptionPlain": "Run Kubernetes.", "publishedAt": "2026-12-05T16:21:55.393+00:00",
     "jobUrl": "https://jobs.ashbyhq.com/hooli/8fb1615c"},
    {"title": "Hidden Role", "location": "Remote", "isListed": False,
     "jobUrl": "https://jobs.ashbyhq.com/hooli/hidden"},
]}
SIMPLIFY = [
    {"company_name": "Globex", "title": "Software Engineer, New Grad", "locations": ["Austin, TX", "Remote"],
     "url": "https://job-boards.greenhouse.io/globex/jobs/555",
     "date_posted": DEC_10, "active": True, "is_visible": True},
    {"company_name": "Lever Co", "title": "Data Analyst", "locations": ["Berlin"],
     "url": "https://jobs.eu.lever.co/leverco/abc",
     "date_posted": DEC_10, "active": True, "is_visible": True},
    {"company_name": "Old Co", "title": "Gone", "locations": [], "url": "https://example.com/gone",
     "date_posted": DEC_10,
     "active": False, "is_visible": True},
]


class ParsingTests(unittest.TestCase):
    def test_greenhouse_postings(self) -> None:
        (job,) = parse_greenhouse(GREENHOUSE, Board("greenhouse", "acme", company="Acme"))
        self.assertEqual((job.company, job.title, job.url, job.location, job.remote, job.source),
                         ("Acme", "Data Engineer", "https://boards.greenhouse.io/acme/jobs/127817", "Remote - US", True,
                          "greenhouse:acme"))
        self.assertEqual(job.description, "Build pipelines.\nApply: https://example.com/apply?token=REDACTED")
        self.assertEqual(job.key, "acme:data-engineer")

    def test_lever_postings(self) -> None:
        (job,) = parse_lever(LEVER, Board("lever", "initech"))
        self.assertEqual((job.company, job.title, job.location, job.posted, job.remote),
                         ("Initech", "Analytics Engineer", "Boston, MA", "2026-12-10", False))
        with self.assertRaises(FeedError):
            parse_lever({"ok": False, "error": "Document not found"}, Board("lever", "nobody"))

    def test_ashby_skips_unlisted_roles(self) -> None:
        jobs = parse_ashby(ASHBY, Board("ashby", "hooli", company="Hooli"))
        self.assertEqual([(job.title, job.remote) for job in jobs], [("Platform Engineer", False)])

    def test_simplify_skips_inactive_listings(self) -> None:
        jobs = parse_simplify(SIMPLIFY)
        self.assertEqual([job.company for job in jobs], ["Globex", "Lever Co"])
        self.assertEqual((jobs[0].location, jobs[0].posted), ("Austin, TX; Remote", "2026-12-10"))

    def test_descriptions_are_capped_and_shapes_are_checked(self) -> None:
        posting = {"title": "T", "absolute_url": "https://boards.greenhouse.io/a/jobs/1", "content": "x" * 9000}
        long = {"jobs": [posting]}
        self.assertEqual(len(parse_greenhouse(long, Board("greenhouse", "a"))[0].description), MAX_DESCRIPTION)
        for bad in ({"jobs": "nope"}, None, "text"):
            with self.subTest(bad=bad), self.assertRaises(FeedError):
                parse_greenhouse(bad, Board("greenhouse", "a"))

    def test_board_links_are_recognized(self) -> None:
        cases = {
            "https://job-boards.greenhouse.io/globex/jobs/555": Board("greenhouse", "globex"),
            "https://boards.greenhouse.io/embed/job_board?for=acme": Board("greenhouse", "acme"),
            "https://jobs.eu.lever.co/leverco/abc": Board("lever", "leverco", region="eu"),
            "https://jobs.ashbyhq.com/ramp/34413f8d": Board("ashby", "ramp"),
            "https://example.com/jobs/1": None, "https://jobs.lever.co/": None,
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(board_from_url(url), expected)


class DiscoveryTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.watchlist = Watchlist(self.tmp / "data" / "jobs" / "watchlist.json")
        self.watchlist.merge([Board("greenhouse", "acme", company="Acme"), Board("lever", "initech"),
                              Board("ashby", "hooli", company="Hooli")])
        self.feeds: dict[str, Any] = {
            "gh/acme": GREENHOUSE, "lever/initech": LEVER, "ashby/hooli": ASHBY, "simplify": SIMPLIFY,
            "gh/globex": {"jobs": []}, "lever-eu/leverco": [],
        }
        self.api = {"greenhouse": "gh/{token}", "lever": "lever/{token}", "lever-eu": "lever-eu/{token}",
                    "ashby": "ashby/{token}"}

    def fetch(self, url: str) -> Any:
        if url not in self.feeds:
            raise FeedError(f"{url} says there's no such board (404).")
        return self.feeds[url]

    def test_every_source_is_read_and_linked_boards_join_the_watchlist(self) -> None:
        result = discover(self.watchlist, simplify_url="simplify", fetch=self.fetch, api=self.api)
        self.assertEqual(sorted(job.company for job in result.jobs), ["Acme", "Globex", "Hooli", "Initech", "Lever Co"])
        self.assertEqual((result.problems, result.boards_added), ([], 2))
        self.assertIn(Board("greenhouse", "globex", company="Globex"), self.watchlist.boards())
        self.assertIn(Board("lever", "leverco", company="Lever Co", region="eu"), self.watchlist.boards())
        again = discover(self.watchlist, simplify_url="simplify", fetch=self.fetch, api=self.api)
        self.assertEqual((again.boards_added, again.problems), (0, []))

    def test_a_failing_source_is_reported_and_the_rest_still_count(self) -> None:
        del self.feeds["lever/initech"]
        result = discover(self.watchlist, simplify_url=None, fetch=self.fetch, api=self.api)
        self.assertEqual(sorted(job.company for job in result.jobs), ["Acme", "Hooli"])
        self.assertEqual(len(result.problems), 1)
        self.assertTrue(result.problems[0].startswith("lever:initech: "))

    def test_the_same_job_from_two_sources_is_kept_once(self) -> None:
        self.feeds["simplify"] = [{**SIMPLIFY[0], "company_name": "Acme", "title": "Data Engineer"}]
        result = discover(self.watchlist, simplify_url="simplify", fetch=self.fetch, api=self.api)
        self.assertEqual([job.source for job in result.jobs if job.key == "acme:data-engineer"], ["greenhouse:acme"])


class HttpTests(unittest.TestCase):
    def test_feeds_are_read_over_http_and_a_missing_board_is_explained(self) -> None:
        with StandIn(lambda request: (200, {}, GREENHOUSE) if "/acme/" in request.path else
                     (404, {}, {"ok": False, "error": "Document not found"})) as server:
            api = {"greenhouse": server.url + "/v1/boards/{token}/jobs?content=true"}
            jobs = fetch_board(Board("greenhouse", "acme"), api=api)
            with self.assertRaises(FeedError) as caught:
                get_json(server.url + "/v1/boards/nobody/jobs")
        self.assertEqual([job.title for job in jobs], ["Data Engineer"])
        self.assertEqual(server.requests[0].path, "/v1/boards/acme/jobs?content=true")
        self.assertIn("no such board", str(caught.exception))
