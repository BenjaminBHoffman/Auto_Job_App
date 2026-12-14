"""Redaction before any model reads text (NFR-1.3; acceptance checklist: privacy)."""

from __future__ import annotations

import unittest

from assistant.core.redact import CARD, CODE, ID_NUMBER, REDACTED, SECRET, luhn_ok, scrub, scrub_url


class CodeTests(unittest.TestCase):
    def test_codes_near_trigger_words_are_removed(self) -> None:
        cases = {
            "Your verification code is 482913.": f"Your verification code is {CODE}.",
            "482913 is your Acme sign-in code": f"{CODE} is your Acme sign-in code",
            "Use G-482913 to verify your email.": f"Use {CODE} to verify your email.",
            "Your code: 123 456": f"Your code: {CODE}",
            "OTP AB12CD for your login": f"OTP {CODE} for your login",
            "Enter PIN 9921 now": f"Enter PIN {CODE} now",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(scrub(text), expected)

    def test_a_code_in_one_sentence_does_not_reach_numbers_in_the_next(self) -> None:
        text = "Your code is 482913. We received 25000 applications."
        self.assertEqual(scrub(text), f"Your code is {CODE}. We received 25000 applications.")

    def test_dates_salaries_phones_and_job_ids_are_kept(self) -> None:
        text = (
            "Verification code 482913 sent on 2026-12-13 and 12/13/2026 for Job ID 4012345 and Req #12345 "
            "(salary $150,000 - $180,000, or $165000). Call 415-555-0134 or +1 415 555 0134."
        )
        self.assertEqual(scrub(text), text.replace("482913", CODE))

    def test_phone_numbers_with_spaces_survive_trigger_words(self) -> None:
        text = "Call 415 555 0134 about your verification code."
        self.assertEqual(scrub(text), text)

    def test_numbers_far_from_trigger_words_are_kept(self) -> None:
        text = "Order 48291307 shipped on Tuesday; tracking follows."
        self.assertEqual(scrub(text), text)


class NumberTests(unittest.TestCase):
    def test_card_numbers_that_pass_luhn_are_removed(self) -> None:
        self.assertEqual(scrub("Card 4111 1111 1111 1111 on file"), f"Card {CARD} on file")
        self.assertEqual(scrub("4111-1111-1111-1111"), CARD)
        self.assertEqual(scrub("4111111111111111"), CARD)
        self.assertEqual(scrub("Amex 3782-822463-10005"), f"Amex {CARD}")

    def test_numbers_that_fail_luhn_or_are_dates_are_kept(self) -> None:
        self.assertFalse(luhn_ok("1234567890123"))
        for text in ("4111 1111 1111 1112", "dates 2026-12-13 2026-12-14", "order 1234567890123"):
            with self.subTest(text=text):
                self.assertEqual(scrub(text), text)

    def test_ssn_format_numbers_are_removed(self) -> None:
        self.assertEqual(scrub("SSN 123-45-6789 or 123 45 6789"), f"SSN {ID_NUMBER} or {ID_NUMBER}")


class UrlTests(unittest.TestCase):
    def test_secret_query_values_go_and_everything_else_stays_as_written(self) -> None:
        self.assertEqual(
            scrub_url("https://example.com/reset?token=abc123&utm_source=mail&q=data+engineer"),
            f"https://example.com/reset?token={REDACTED}&utm_source=mail&q=data+engineer",
        )

    def test_secret_parameter_names_in_any_style(self) -> None:
        url = "https://example.com/x?accessToken=a&X-Amz-Signature=b&api_key=c&sessionId=d&keywords=python"
        expected = (
            f"https://example.com/x?accessToken={REDACTED}&X-Amz-Signature={REDACTED}&api_key={REDACTED}"
            f"&sessionId={REDACTED}&keywords=python"
        )
        self.assertEqual(scrub_url(url), expected)

    def test_opaque_values_and_path_segments_go_whatever_their_names(self) -> None:
        token = "aB3dE5fG7hJ9kL1mN3pQ5rS7"
        self.assertEqual(scrub_url(f"https://example.com/r?t={token}"), f"https://example.com/r?t={REDACTED}")
        self.assertEqual(
            scrub_url(f"https://example.com/magic/{token}/done"), f"https://example.com/magic/{REDACTED}/done"
        )

    def test_public_job_links_are_kept(self) -> None:
        for url in (
            "https://jobs.lever.co/acme/3f2b8c1e-9a4d-4e7f-b2c1-8d9e0f1a2b3c",
            "https://jobs.ashbyhq.com/acme/0d7c2a9e-51b3-4c3e-9f0a-6b2e1c4d8f77/application",
            "https://boards.greenhouse.io/acme/jobs/4012345",
            "https://acme.wd5.myworkdayjobs.com/en-US/External/job/San-Francisco-CA/Senior-Data-Engineer_R12345",
        ):
            with self.subTest(url=url):
                self.assertEqual(scrub(url), url)

    def test_passwords_in_links_and_fragments_go(self) -> None:
        self.assertEqual(scrub_url("https://user:hunter2@example.com/x"), f"https://{REDACTED}@example.com/x")
        callback = "https://example.com/cb#access_token="
        self.assertEqual(scrub_url(callback + "zzz"), callback + REDACTED)

    def test_links_inside_prose_keep_their_trailing_punctuation(self) -> None:
        link = "https://example.com/reset?token="
        self.assertEqual(scrub(f"See {link}abc."), f"See {link}{REDACTED}.")


class SecretTests(unittest.TestCase):
    def test_api_keys_go(self) -> None:
        text = "key sk-proj-abcdefghijklmnop1234567890 and AKIAABCDEFGHIJKLMNOP"
        self.assertEqual(scrub(text), f"key {SECRET} and {SECRET}")

    def test_passwords_go_but_the_word_password_alone_is_harmless(self) -> None:
        self.assertEqual(scrub("Your temporary password is Xy7!pq9Z."), f"Your temporary password is {SECRET}.")
        self.assertEqual(scrub("Password: hunter2"), f"Password: {SECRET}")
        for text in ("A password-protected file.", "Your password must be strong."):
            with self.subTest(text=text):
                self.assertEqual(scrub(text), text)

    def test_standalone_tokens_go_but_readable_slugs_stay(self) -> None:
        self.assertEqual(scrub("Token: eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9xyzABC123"), f"Token: {SECRET}")
        slug = "senior-data-engineer-remote-united-states-2026"
        self.assertEqual(scrub(slug), slug)


class PropertyTests(unittest.TestCase):
    def test_scrubbing_is_idempotent(self) -> None:
        samples = [
            "Your verification code is 482913.",
            "Card 4111 1111 1111 1111, SSN 123-45-6789, password: Xy7!pq9Z",
            "https://user:pw@example.com/a/aB3dE5fG7hJ9kL1mN3pQ5rS7?token=x#access_token=y",
            "key sk-proj-abcdefghijklmnop1234567890",
        ]
        for text in samples:
            with self.subTest(text=text):
                once = scrub(text)
                self.assertEqual(scrub(once), once)

    def test_empty_text(self) -> None:
        self.assertEqual(scrub(""), "")
