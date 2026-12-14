"""The ATS score: literal whole-term matching, double weight, and the honest ceiling (FR-G5, NFR-3.2)."""

from __future__ import annotations

import unittest

from assistant.plugins.jobs.ats import Term, TermCache, clean_terms, score
from tests.helpers import TempDirTestCase


class MatchingTests(unittest.TestCase):
    def test_terms_with_symbols_match_whole(self) -> None:
        text = "Built C++ and C# services on .NET, Node.js APIs, and CI/CD pipelines."
        for term in ("C++", "C#", ".NET", "Node.js", "CI/CD", "APIs"):
            with self.subTest(term=term):
                self.assertEqual(score(text, text, [Term(term)]).score, 100)

    def test_near_misses_do_not_count(self) -> None:
        for term, text in (("Java", "JavaScript and TypeScript"), ("C", "C++ and C#"), ("Node", "Node.js"),
                           (".NET", "ASP.NET Core"), ("SQL", "MySQL and PostgreSQL"), ("Go", "Google Cloud")):
            with self.subTest(term=term):
                self.assertEqual(score(text, text, [Term(term)]).score, 0)

    def test_multi_word_terms_match_across_lines_and_case(self) -> None:
        self.assertEqual(score("Machine\n  LEARNING models", "Machine learning", [Term("machine learning")]).score, 100)

    def test_required_terms_count_double(self) -> None:
        terms = [Term("Python", required=True), Term("Docker"), Term("Kubernetes")]
        self.assertEqual(score("Python and Docker", "Python and Docker", terms).score, 75)

    def test_percentages_round_half_up(self) -> None:
        terms = [Term(f"skill{index}") for index in range(8)]
        self.assertEqual(score("skill0", "skill0", terms).score, 13)


class CeilingTests(unittest.TestCase):
    def test_the_ceiling_is_what_the_base_resume_supports(self) -> None:
        result = score("Python.", "Python, Docker, and Go.", [Term("Python", True), Term("Docker"), Term("Rust")])
        self.assertEqual((result.score, result.ceiling, result.matched, result.missing_supported, result.unsupported,
                          result.added_unsupported), (50, 75, ("Python",), ("Docker",), ("Rust",), ()))
        self.assertEqual(result.describe(90), "ATS score 50 of a possible 75 (target 90). The base resume doesn't "
                                              "support enough of the posting's terms to reach the target honestly.")

    def test_terms_beyond_the_base_resume_are_flagged_for_checking(self) -> None:
        result = score("Python and Rust", "Python", [Term("Python"), Term("Rust")])
        self.assertEqual((result.score, result.ceiling, result.added_unsupported), (100, 50, ("Rust",)))
        self.assertIn("Not in the base resume, so to be checked: Rust.", result.describe(90))

    def test_no_terms_is_an_error(self) -> None:
        for terms in ([], [Term("   ")]):
            with self.subTest(terms=terms), self.assertRaises(ValueError):
                score("x", "x", terms)


class CleaningTests(unittest.TestCase):
    def test_repeats_merge_with_required_winning_and_junk_dropped(self) -> None:
        cleaned = clean_terms([Term("Python"), Term("python", True), Term(""), Term("x" * 41), Term("Docker")])
        self.assertEqual(cleaned, [Term("Python", True), Term("Docker")])

    def test_at_most_sixty_terms(self) -> None:
        self.assertEqual(len(clean_terms([Term(f"skill{index}") for index in range(70)])), 60)


class CacheTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.cache = TermCache(self.tmp / "data" / "jobs" / "ats-cache")
        self.calls: list[str] = []

    def extract(self, text: str) -> list[Term]:
        self.calls.append(text)
        return [Term("Python", True)]

    def test_each_posting_is_read_once(self) -> None:
        first = self.cache.terms_for("Senior Python role", self.extract)
        second = self.cache.terms_for("Senior  Python\nrole", self.extract)
        self.assertEqual((first, second, self.calls), ([Term("Python", True)],) * 2 + (["Senior Python role"],))

    def test_empty_extractions_are_not_cached(self) -> None:
        def nothing(text: str) -> list[Term]:
            self.calls.append(text)
            return []

        self.assertEqual(self.cache.terms_for("posting", nothing), [])
        self.cache.terms_for("posting", nothing)
        self.assertEqual(len(self.calls), 2)

    def test_a_damaged_entry_counts_as_missing(self) -> None:
        self.cache.terms_for("posting", self.extract)
        (entry,) = list(self.cache.folder.glob("*.json"))
        entry.write_text("{broken")
        self.assertEqual(self.cache.terms_for("posting", self.extract), [Term("Python", True)])
        self.assertEqual(len(self.calls), 2)
