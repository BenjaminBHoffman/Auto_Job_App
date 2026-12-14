"""Comparing models (FR-G17): approved mappings as the answer key, altered bullets for claim checks."""

from __future__ import annotations

import json
import re

from assistant.core.llm import LLM, Completion, Request
from assistant.core.modelref import ModelRef
from assistant.plugins.jobs import evaluate
from assistant.plugins.jobs.forms import MAP_RULES, Field, LabelCache
from assistant.plugins.jobs.latex_tailor import CLAIM_RULES
from tests.helpers import TempDirTestCase

BASE = ("\\begin{itemize}\n\\item Built pipelines that load 40 million rows a day.\n"
        "\\item Wrote data-quality checks.\n\\end{itemize}\n")


class TwoModels:
    """``local/good`` maps by the answer key and accepts only lines the resume states; ``local/bad`` maps everything
    to email and accepts everything."""

    sees_schema = True

    def __init__(self, key: dict[str, tuple[str, str]]) -> None:
        self.key = key

    def complete(self, ref: ModelRef, request: Request) -> Completion:
        prompt = request.messages[0].content
        good = ref.model == "good"
        if request.system == MAP_RULES:
            fields = re.findall(r"^- key (\S+): (.+?) \(", prompt, re.MULTILINE)
            return Completion(json.dumps({"fields": [
                {"key": key, "source": self.key[label][0] if good else "profile",
                 "name": self.key[label][1] if good else "email"} for key, label in fields]}))
        if request.system == CLAIM_RULES:
            base = prompt.split("Original resume:\n", 1)[1].split("\n\nTailored lines:", 1)[0]
            lines = re.findall(r"^(\d+)\. (.*)$", prompt.split("Tailored lines:", 1)[1], re.MULTILINE)
            return Completion(json.dumps({"lines": [{"number": int(n), "supported": (not good) or line in base,
                                                     "problem": ""} for n, line in lines]}))
        raise AssertionError(request.system[:40])


class EvaluateTests(TempDirTestCase):
    def test_false_passes_decide_and_the_report_says_so(self) -> None:
        cache = LabelCache(self.tmp / "label_cache.json")
        approved = {"Email": ("profile", "email"), "Phone number": ("profile", "phone"),
                    "Authorized to work here?": ("profile", "work_authorization.US")}
        for label, (source, name) in approved.items():
            cache.put(Field("#x", label, "text", True, ("Yes", "No") if "Authorized" in label else ()), source, name)
        key = cache.entries()
        self.assertEqual([(field.label, field.options) for field, _s, _n in key][2],
                         ("Authorized to work here?", ("Yes", "No")))
        llm = LLM({"local": TwoModels({**approved, "Authorized to work here?": ("profile", "work_authorization")})})
        names = ["email", "phone", "work_authorization.US"]
        mapping = [evaluate.mapping_trial(llm, model, key, profile_names=names, bank_questions=[])
                   for model in ("local/good", "local/bad")]
        self.assertEqual([(r.right, r.wrong, r.left) for r in mapping], [(3, 0, 0), (1, 2, 0)])
        lines = evaluate.bullets(BASE)
        self.assertEqual(len([copy for line in lines for copy in evaluate.altered(line)]), 5)
        claims = [evaluate.claims_trial(llm, model, base=BASE, lines=lines) for model in ("local/good", "local/bad")]
        self.assertEqual([(r.false_passes, r.false_fails) for r in claims], [(0, 0), (5, 0)])
        text = evaluate.report(mapping, claims)
        self.assertIn("local/bad: 1 of 3 right, 2 wrong (false passes)", text)
        self.assertIn("For mapping, local/bad shouldn't replace local/good.", text)
        self.assertIn("For claim checks, local/bad shouldn't replace local/good.", text)
        better = evaluate.report(list(reversed(mapping)), list(reversed(claims)))
        self.assertIn("For mapping, local/good can replace local/bad.", better)

    def test_alterations_each_add_one_unsupported_fact(self) -> None:
        self.assertEqual(evaluate.altered("Cut the batch from 6 hours to 90 minutes."),
                         ["Cut the batch from 60 hours to 90 minutes.",
                          "Cut the batch from 6 hours to 90 minutes, using Kubernetes.",
                          "Led a team of 12 engineers. Cut the batch from 6 hours to 90 minutes."])
        self.assertEqual(evaluate.report([], []), "There was nothing to compare: approve a few applications first.")
