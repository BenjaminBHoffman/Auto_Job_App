"""The Greenhouse adapter against an imitation Greenhouse site, in real Chromium (FR-G6, FR-G15)."""

from __future__ import annotations

from dataclasses import replace

from playwright.sync_api import sync_playwright

from assistant.plugins.jobs.adapters.greenhouse import GreenhouseAdapter
from assistant.plugins.jobs.forms import cache_key
from tests.helpers import TempDirTestCase
from tests.sites import ImitationGreenhouse

WHY = "Why do you want to work at Acme?"
YEARS = "Years of experience with Python"
AUTHORIZED = "Are you legally authorized to work in the United States?"
PRIVACY = "I have read the privacy notice"
ANSWERS: dict[str, str | bool] = {
    "First Name": "Jordan", "Last Name": "Rivera", "Email": "jordan.rivera@example.com", "Phone": "+1 555 010 4477",
    "LinkedIn Profile": "https://www.linkedin.com/in/jordan-rivera-example", WHY: "I build data pipelines.",
    YEARS: "6", AUTHORIZED: "Yes, I am authorized", "Country": "United States", PRIVACY: True,
}


class GreenhouseTestCase(TempDirTestCase):
    confirm = True

    def setUp(self) -> None:
        super().setUp()
        self.site = self.enterContext(ImitationGreenhouse(confirm=self.confirm))
        browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(browser.close)
        self.page = browser.new_page()
        self.adapter = GreenhouseAdapter()
        self.adapter.open(self.page, self.site.url)
        self.resume = self.tmp / "resume.pdf"
        self.resume.write_bytes(b"%PDF-1.4 imitation resume\n")
        self.fields = {field.label: field for field in self.adapter.fields(self.page)}

    def answers(self, **changes: str | bool | None) -> dict[str, str | bool]:
        chosen = {**ANSWERS, **changes}
        return {self.fields[label].key: value for label, value in chosen.items() if value is not None}


class GreenhouseTests(GreenhouseTestCase):
    def test_every_field_is_read_with_its_label_kind_requirement_and_options(self) -> None:
        self.assertEqual({label: (field.kind, field.required) for label, field in self.fields.items()}, {
            "First Name": ("text", True), "Last Name": ("text", True), "Email": ("email", True),
            "Phone": ("tel", False), "Resume/CV": ("file", True), "LinkedIn Profile": ("url", False),
            WHY: ("textarea", True), YEARS: ("select", True), AUTHORIZED: ("radio", True),
            "Country": ("combobox", True), PRIVACY: ("checkbox", True),
        })
        self.assertEqual(self.fields[YEARS].options, ("Less than 2 years", "2-4 years", "5 to 7 years", "8+ years"))
        self.assertEqual(self.fields[AUTHORIZED].options, ("Yes", "No"))
        self.assertEqual(self.fields["Country"].options, ("United Kingdom", "United States of America", "Canada"))

    def test_a_complete_application_is_filled_submitted_and_confirmed(self) -> None:
        self.assertEqual(self.adapter.fill(self.page, self.answers(), self.resume), [])
        self.assertEqual(self.site.posts, [], "filling alone must never submit")
        result = self.adapter.submit(self.page)
        self.assertTrue(result.confirmed, result.errors)
        ((fields, files),) = self.site.submissions
        names = ("job_application[first_name]", "authorized", "country", "privacy",
                 "job_application[answers_attributes][2][text_value]")
        self.assertEqual({name: fields[name] for name in names},
                         {"job_application[first_name]": "Jordan", "authorized": "yes",
                          "country": "United States of America", "privacy": "on",
                          "job_application[answers_attributes][2][text_value]": "5 to 7 years"})
        self.assertEqual(files["job_application[resume]"], ("resume.pdf", b"%PDF-1.4 imitation resume\n"))

    def test_missing_answers_are_named_before_submitting_and_the_site_refuses_too(self) -> None:
        problems = self.adapter.fill(self.page, self.answers(**{WHY: None, PRIVACY: None}), self.resume)
        self.assertEqual(sorted(problems), [f'"{PRIVACY}" is required and has no answer yet.',
                                            f'"{WHY}" is required and has no answer yet.'])
        result = self.adapter.submit(self.page)
        self.assertFalse(result.confirmed)
        self.assertEqual(result.errors, ("Why Acme is required.", "The privacy notice is required."))
        self.assertEqual((len(self.site.posts), self.site.submissions), (1, []))

    def test_an_answer_no_option_fits_is_left_empty_without_revealing_it(self) -> None:
        problems = self.adapter.fill(self.page, self.answers(Country="Atlantis", **{YEARS: "a lot"}), self.resume)
        self.assertEqual(len(problems), 2)
        self.assertFalse(any("Atlantis" in problem or "a lot" in problem for problem in problems))
        self.assertEqual(self.page.input_value(self.fields["Country"].key), "")
        self.assertEqual(self.page.input_value(self.fields[YEARS].key), "")

    def test_cache_keys_ignore_case_spacing_and_option_order(self) -> None:
        country = self.fields["Country"]
        self.assertEqual(cache_key(country), cache_key(replace(country, label="  COUNTRY ",
                                                              options=tuple(reversed(country.options)))))
        self.assertNotEqual(cache_key(country), cache_key(replace(country, options=("Canada",))))
        self.assertTrue(self.adapter.matches("https://job-boards.greenhouse.io/acme/jobs/1"))
        self.assertFalse(self.adapter.matches("https://jobs.lever.co/acme/1"))


class UnconfirmedTests(GreenhouseTestCase):
    confirm = False

    def test_without_a_confirmation_page_it_does_not_count_as_submitted(self) -> None:
        self.assertEqual(self.adapter.fill(self.page, self.answers(), self.resume), [])
        result = self.adapter.submit(self.page, timeout=1.5)
        self.assertFalse(result.confirmed)
        self.assertIn("doesn't count as submitted", result.errors[0])
        self.assertEqual(len(self.site.submissions), 1)
