"""Comparing models (FR-G17): ``assistant jobs evaluate --model M``.

Mapping is scored against the approved mappings in the label cache (the answer key). Claim checks are scored on the
owner's own bullets (which must pass) and on deliberately altered copies of them (which must fail): a number made
ten times larger, a tool the resume never names, and a team the owner never led. False passes are the key number:
a mapping that fills a field wrongly, or an altered line accepted. A candidate is recommended only when it makes no
more false passes than the current model.

Models see what they see in a real run: field labels and saved-answer names, and the placeholdered resume.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from ...core.decisions import Decisions
from ...core.llm import LLM
from ...core.modelref import ModelSetting
from .forms import Field, map_fields
from .latex_tailor import check_claims

_LINE = re.compile(r"^Line (\d+) ")


@dataclass(frozen=True)
class MappingResult:
    model: str
    asked: int
    right: int
    wrong: int
    left: int

    @property
    def false_passes(self) -> int:
        return self.wrong


@dataclass(frozen=True)
class ClaimResult:
    model: str
    altered: int
    false_passes: int
    true_lines: int
    false_fails: int
    checked: bool = True


def bullets(tex: str) -> list[str]:
    return [line.strip()[len("\\item"):].strip() for line in tex.splitlines() if line.strip().startswith("\\item ")]


def altered(line: str) -> list[str]:
    """Copies of ``line`` that each add one unsupported fact."""
    copies = []
    found = re.search(r"\b\d+\b", line)
    if found:
        bigger = str(int(found.group()) * 10)
        copies.append(line[: found.start()] + bigger + line[found.end() :])
    stem = line.rstrip(".")
    copies.append(f"{stem}, using Kubernetes.")
    copies.append(f"Led a team of 12 engineers. {line}")
    return copies


def mapping_trial(llm: LLM, model: ModelSetting, key: Sequence[tuple[Field, str, str]], *,
                  profile_names: Sequence[str], bank_questions: Sequence[str],
                  decisions: Decisions | None = None) -> MappingResult:
    fields = [field for field, _source, _name in key]
    mapped = map_fields(llm, model, fields, profile_names=profile_names, bank_questions=bank_questions,
                        decisions=decisions)
    right = wrong = left = 0
    for field, source, name in key:
        proposal = mapped.get(field.key)
        if proposal is None or proposal.source in ("unknown", "draft"):
            left += 1
        elif (proposal.source, proposal.name) == (source, name) or (
                source == "profile" and name.startswith(f"{proposal.name}.")):
            right += 1
        else:
            wrong += 1
    return MappingResult(_label(model), len(key), right, wrong, left)


def claims_trial(llm: LLM, model: ModelSetting, *, base: str, lines: Sequence[str],
                 decisions: Decisions | None = None) -> ClaimResult:
    copies = [copy for line in lines for copy in altered(line)]
    true_flags = _flagged(check_claims(llm, model, base=base, lines=list(lines), decisions=decisions))
    false_flags = _flagged(check_claims(llm, model, base=base, lines=copies, decisions=decisions))
    if true_flags is None or false_flags is None:
        return ClaimResult(_label(model), len(copies), 0, len(lines), 0, checked=False)
    return ClaimResult(_label(model), len(copies), len(copies) - len(false_flags), len(lines), len(true_flags))


def report(mapping: Sequence[MappingResult], claims: Sequence[ClaimResult]) -> str:
    lines: list[str] = []
    if mapping:
        lines += ["Mapping (answer key: your approved mappings)",
                  *(f"- {r.model}: {r.right} of {r.asked} right, {r.wrong} wrong (false passes), {r.left} left for "
                    "you" for r in mapping)]
    if claims:
        lines += ["Claim checks (your bullets, and altered copies of them)",
                  *(f"- {r.model}: {r.false_passes} of {r.altered} altered lines passed (false passes), "
                    f"{r.false_fails} of {r.true_lines} true lines rejected" if r.checked else
                    f"- {r.model}: couldn't check anything" for r in claims)]
    for kind, results in (("mapping", mapping), ("claim checks", claims)):
        if len(results) == 2:
            current, candidate = results
            usable = getattr(candidate, "checked", True)
            verdict = ("can replace" if usable and candidate.false_passes <= current.false_passes
                       else "shouldn't replace")
            lines.append(f"For {kind}, {candidate.model} {verdict} {current.model}.")
    return "\n".join(lines) or "There was nothing to compare: approve a few applications first."


def _flagged(problems: list[str] | None) -> set[int] | None:
    if problems is None:
        return None
    return {int(found.group(1)) for problem in problems if (found := _LINE.match(problem))}


def _label(model: ModelSetting) -> str:
    return model if isinstance(model, str) else ", ".join(model)
