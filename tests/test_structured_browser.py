"""Tailoring in structured mode (FR-G4), rendered to PDF by real headless Chromium."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from io import BytesIO

from pypdf import PdfReader

from assistant.core.llm import LLM, Completion, Request
from assistant.core.modelref import ModelRef
from assistant.plugins.jobs.browser import render_pdf
from assistant.plugins.jobs.latex_tailor import CLAIM_RULES, Contact, pdf_text
from assistant.plugins.jobs.structured import load_master, problem, tailor_structured
from tests.helpers import TempDirTestCase

MASTER = """\
experience:
  - employer: Northwind Analytics
    title: Data Engineer
    dates: 2022-2026
    bullets:
      - {id: n1, text: "Built Python pipelines on Airflow that load about 40 million rows a day."}
      - {id: n2, text: "Helped cut the nightly batch from six hours to ninety minutes."}
      - {id: n3, text: "Wrote the data-quality checks every team runs before publishing."}
  - employer: Contoso
    title: Data Analyst
    dates: 2020-2022
    bullets:
      - {id: c1, text: "Built weekly revenue dashboards in SQL for the finance team."}
skills: [Python, SQL, Airflow, dbt]
"""
WHO = Contact(name="Jordan Rivera", email="jordan.rivera@example.com", phone="+1 (555) 010-4477", location="Boston, MA")


@dataclass
class Models:
    selection: dict[str, object]
    prompts: list[str] = field(default_factory=list)
    sees_schema: bool = True

    def complete(self, ref: ModelRef, request: Request) -> Completion:
        prompt = request.messages[0].content
        self.prompts.append(request.system + prompt)
        if request.system == CLAIM_RULES:
            lines = re.findall(r"^(\d+)\. (.*)$", prompt.split("Tailored lines:", 1)[1], re.MULTILINE)
            return Completion(json.dumps({"lines": [{"number": int(n), "supported": "Kubernetes" not in text,
                                                     "problem": ""} for n, text in lines]}))
        return Completion(json.dumps(self.selection))


class CheckTests(TempDirTestCase):
    def test_numbers_and_qualifiers_must_survive(self) -> None:
        source = ["Built pipelines that load about 40 million rows a day."]
        self.assertIsNone(problem("Designed pipelines loading about 40 million rows daily.", source))
        self.assertIn("400", problem("Built pipelines that load about 400 million rows a day.", source) or "")
        self.assertIn("\"about\"", problem("Built pipelines that load 40 million rows a day.", source) or "")


class StructuredTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        path = self.tmp / "master_resume.yaml"
        path.write_text(MASTER)
        self.master = load_master(path)

    def tailor(self, selection: dict[str, object]) -> tuple[object, Models]:
        models = Models(selection)
        made = tailor_structured(LLM({"local": models}), tailor_models="local/t", verify_models="local/v",
                                 prompt="Tailor this resume.", master=self.master, contact=WHO, posting="Python, dbt.",
                                 render_pdf=render_pdf)
        return made, models

    def test_every_check_applies_and_the_page_comes_from_the_file(self) -> None:
        made, models = self.tailor({"experience": [
            {"entry": "x1", "bullets": [
                {"text": "Designed Python pipelines on Airflow loading about 40 million rows daily.", "cites": ["n1"]},
                {"text": "Cut the nightly batch from six hours to ninety minutes.", "cites": ["n2"]},
                {"text": "Wrote data-quality checks in dbt and Kubernetes.", "cites": ["n3"]},
                {"text": "Invented a bullet.", "cites": ["zz9"]}]},
            {"entry": "x9", "bullets": [{"text": "A made-up job.", "cites": ["c1"]}]},
            {"entry": "x2", "bullets": [{"text": "Built weekly revenue dashboards in SQL.", "cites": ["c1"]}]}],
            "skills": ["Python", "dbt", "Kubernetes"]})
        text = " ".join(pdf_text(made.pdf).split())
        self.assertEqual((made.pages, len(PdfReader(BytesIO(made.pdf)).pages)), (1, 1))
        for kept in ("Jordan Rivera", "jordan.rivera@example.com", "Data Engineer, Northwind Analytics", "2022-2026",
                     "Designed Python pipelines on Airflow loading about 40 million rows daily.",
                     "Helped cut the nightly batch", "Wrote the data-quality checks every team runs",
                     "Built weekly revenue dashboards in SQL.", "Python, dbt"):
            with self.subTest(kept=kept):
                self.assertIn(kept, text)
        for dropped in ("Invented a bullet", "A made-up job", "Kubernetes"):
            with self.subTest(dropped=dropped):
                self.assertNotIn(dropped, text)
        self.assertTrue(any("drops the qualifier \"helped\"" in note for note in made.problems))
        self.assertNotIn("Jordan", "\n".join(models.prompts))
        self.assertNotIn("4477", "\n".join(models.prompts))

    def test_an_overlong_page_is_trimmed_to_fit(self) -> None:
        long = "Built and ran the Python pipelines on Airflow that load about 40 million rows a day for every team."
        made, _models = self.tailor({"experience": [{"entry": "x1", "bullets": [{"text": f"{long} ({n})",
                                                                                   "cites": ["n1"]}
                                                                                  for n in range(70)]}],
                                     "skills": ["Python"]})
        self.assertEqual(made.pages, 1)
        self.assertLess(pdf_text(made.pdf).count("Built and ran"), 70)

    def test_no_usable_selection_means_the_owners_bullets(self) -> None:
        made, _models = self.tailor({"nonsense": True})
        self.assertTrue(made.reverted)
        self.assertIn("Helped cut the nightly batch", " ".join(pdf_text(made.pdf).split()))


class LigatureTests(TempDirTestCase):
    def test_ligatures_read_back_as_plain_letters_and_structured_pages_avoid_them(self) -> None:
        from assistant.plugins.jobs import structured

        pdf = render_pdf("<html><body><p>Air\ufb02ow \ufb01les o\ufb00ice</p></body></html>")
        text = pdf_text(pdf)
        self.assertIn("Airflow files", " ".join(text.split()))
        self.assertFalse([c for c in text if "\ufb00" <= c <= "\ufb06"], "no ligature character survives")
        self.assertIn("font-variant-ligatures:none", structured._CSS)
