"""The Greenhouse adapter (FR-G15).

Greenhouse hosts job boards at ``boards.greenhouse.io`` and ``job-boards.greenhouse.io``; companies can also embed the
same form on their own careers pages. The application form, its submit button, and the confirmation wording are the
only Greenhouse-specific parts. The confirmation wording is matched loosely and needs checking against a live
application before the adapter is trusted (every adapter starts untrusted, FR-G9).
"""

from __future__ import annotations

from .base import Adapter


class GreenhouseAdapter(Adapter):
    name = "greenhouse"
    hosts = ("boards.greenhouse.io", "job-boards.greenhouse.io")
    form = "#application_form, #application-form, form"
    submit_button = "#submit_app, button[type=submit], input[type=submit]"
    confirmations = ("Thank you for applying", "Your application has been submitted", "Application submitted")
