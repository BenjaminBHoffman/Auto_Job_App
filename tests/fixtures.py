"""Shared test data: an imitation owner, their profile, and a resume that compiles."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from assistant.core.llm import Completion, Request
from assistant.core.modelref import ModelRef
from assistant.plugins.jobs.ats import TERM_RULES
from assistant.plugins.jobs.forms import DRAFT_RULES, MAP_RULES
from assistant.plugins.jobs.latex_tailor import CLAIM_RULES

PROFILE = """\
name: Jordan Rivera
first_name: Jordan
last_name: Rivera
email: jordan.rivera@example.com
phone: "+1 (555) 010-4477"
location: Boston, MA
linkedin: https://www.linkedin.com/in/jordan-rivera-example
country: United States
work_authorization:
  US: "Yes"
"""
RESUME = r"""\documentclass[11pt]{article}
\usepackage[margin=0.8in]{geometry}
\begin{document}
\begin{center}{\Large\bfseries Jordan Rivera}\\
Boston, MA \textbullet{} +1~(555)~010-4477 \textbullet{} jordan.rivera@example.com\end{center}
\section*{Experience}
\textbf{Data Engineer}, Northwind Analytics \hfill 2022--2026
\begin{itemize}
\item Built Python pipelines on Airflow that load 40 million rows a day into the warehouse.
\item Cut the nightly batch from six hours to ninety minutes by partitioning the largest tables.
\item Wrote the data-quality checks that every team now runs before publishing a dashboard.
\end{itemize}
\section*{Skills}
Python, SQL, Airflow, dbt, PostgreSQL, Docker.
\end{document}
"""


@dataclass
class FakeModels:
    """Every model the run uses, told apart by its instructions; records everything it is shown."""

    tailor_prompt: str
    labels: dict[str, tuple[str, str]]
    draft: str = ""
    seen: list[str] = field(default_factory=list)
    sees_schema: bool = True

    def complete(self, ref: ModelRef, request: Request) -> Completion:
        shown = "\n".join([request.system, *(message.content for message in request.messages)])
        self.seen.append(shown)
        last = request.messages[-1].content
        if request.system == self.tailor_prompt:
            resume = last.split("The resume (LaTeX):\n", 1)[1].split("\n\nThe job posting:", 1)[0]
            return Completion(resume.replace("Built Python pipelines", "Designed and built Python pipelines"))
        if request.system == CLAIM_RULES:
            count = len(re.findall(r"^\d+\. ", last.split("Tailored lines:", 1)[1], re.MULTILINE))
            return Completion(json.dumps({"lines": [{"number": n, "supported": True, "problem": ""}
                                                    for n in range(1, count + 1)]}))
        if request.system == MAP_RULES:
            fields = re.findall(r"^- key (\S+): (.+?) \(", last, re.MULTILINE)
            return Completion(json.dumps({"fields": [
                {"key": key, "source": self.labels.get(label, ("unknown", ""))[0],
                 "name": self.labels.get(label, ("unknown", ""))[1]} for key, label in fields
            ]}))
        if request.system == DRAFT_RULES:
            return Completion(self.draft)
        if request.system == TERM_RULES:
            return Completion(json.dumps({"terms": [{"text": "Python", "required": True},
                                                    {"text": "Airflow", "required": False}]}))
        raise AssertionError(f"An unexpected model call: {request.system[:60]}")
