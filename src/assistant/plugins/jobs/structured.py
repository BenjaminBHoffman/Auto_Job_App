"""Tailoring, structured mode (FR-G4): bullets picked and reworded from ``master_resume.yaml``, each citing its sources.

Guarantees, in order:
- The model sees the master file's entries and bullets (never contact details, which come from the profile) and the
  posting, marked as data; the owner's tailoring prompt is the system prompt, word for word.
- Code checks: unknown entries and IDs are dropped; every number must appear in the cited lines; skills must come
  from the master list; titles, dates, and employers come from the file, not the model; dropping a qualifier
  ("about", "helped", "up to", and the like) is forbidden. A rewrite that fails a check reverts to the owner's
  wording.
- A separate model (``models.verify``) checks each remaining rewrite; unsupported ones revert to the owner's wording.
- The page is rendered to PDF in headless Chromium, read back with pypdf, and must fit one page: bullets are
  trimmed from the longest entry until it does.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel

from ...core.decisions import Decisions
from ...core.llm import LLM, LLMError, PlanLimitReached
from ...core.modelref import ModelSetting
from ...core.settings import ConfigError
from .latex_tailor import Contact, Tailored, check_claims

QUALIFIERS = re.compile(r"\b(?:about|approximately|around|roughly|nearly|almost|over|more than|up to|helped|assisted|"
                        r"contributed|supported|co-\w+|part of)\b", re.IGNORECASE)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*%?")


class Cited(BaseModel):
    text: str
    cites: list[str]


class Pick(BaseModel):
    entry: str
    bullets: list[Cited]


class Selection(BaseModel):
    experience: list[Pick]
    skills: list[str]


@dataclass
class Entry:
    id: str
    employer: str
    title: str
    dates: str
    bullets: dict[str, str]
    chosen: list[str] = field(default_factory=list)


@dataclass
class Master:
    entries: list[Entry]
    skills: list[str]

    def bullet(self, bullet_id: str) -> str | None:
        return next((entry.bullets[bullet_id] for entry in self.entries if bullet_id in entry.bullets), None)


def load_master(path: Path) -> Master:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        entries = [Entry(f"x{n}", str(item["employer"]), str(item["title"]), str(item.get("dates", "")),
                         {str(b["id"]): str(b["text"]) for b in item.get("bullets") or []})
                   for n, item in enumerate(data.get("experience") or [], start=1)]
    except FileNotFoundError:
        raise ConfigError(f"{path} doesn't exist; structured mode needs it.") from None
    except (yaml.YAMLError, KeyError, TypeError) as exc:
        raise ConfigError(f"{path} isn't a master resume: every entry needs employer, title, and bullets with id "
                          f"and text ({exc}).") from None
    return Master(entries, [str(skill) for skill in data.get("skills") or []])


def problem(text: str, sources: Sequence[str]) -> str | None:
    """Why a rewrite can't be kept, by the code checks, or ``None``."""
    joined = " ".join(sources)
    for number in _NUMBER.findall(text):
        if number not in joined:
            return f"the number {number} isn't in its sources"
    for qualifier in {found.group().lower() for found in QUALIFIERS.finditer(joined)}:
        if qualifier not in text.lower():
            return f"it drops the qualifier \"{qualifier}\""
    return None


def tailor_structured(
    llm: LLM,
    *,
    tailor_models: ModelSetting,
    verify_models: ModelSetting,
    prompt: str,
    master: Master,
    contact: Contact,
    posting: str,
    render_pdf: Callable[[str], bytes],
    decisions: Decisions | None = None,
) -> Tailored:
    notes: list[str] = []
    selection = _select(llm, tailor_models, prompt, master, posting)
    rewrites: dict[str, list[tuple[str, str]]] = {entry.id: [] for entry in master.entries}
    if selection is None:
        notes.append("The tailoring model returned nothing usable, so your own bullets are used.")
        for entry in master.entries:
            rewrites[entry.id] = [(text, text) for text in entry.bullets.values()]
    else:
        known = {entry.id for entry in master.entries}
        for pick in selection.experience:
            if pick.entry not in known:
                continue
            for bullet in pick.bullets:
                sources = [s for s in (master.bullet(c) for c in bullet.cites) if s is not None]
                if not sources:
                    continue
                why = problem(bullet.text, sources)
                if why:
                    notes.append(f"Kept your wording, because {why}: {sources[0][:120]}")
                rewrites[pick.entry].append((sources[0] if why else bullet.text.strip(), sources[0]))
    changed = [text for pairs in rewrites.values() for text, source in pairs if text != source]
    base = "\n".join(text for entry in master.entries for text in entry.bullets.values())
    flagged = check_claims(llm, verify_models, base=base, lines=changed, decisions=decisions)
    bad = {changed[int(m.group(1)) - 1] for p in (flagged or []) if (m := re.match(r"Line (\d+) ", p))}
    if flagged is None and changed:
        bad = set(changed)
        notes.append("No model could check the rewritten bullets, so your own wording is used.")
    for entry in master.entries:
        entry.chosen = [source if text in bad else text for text, source in rewrites[entry.id]]
    skills = [s for s in (selection.skills if selection else master.skills)
              if s.casefold() in {m.casefold() for m in master.skills}] or master.skills
    pdf, pages = _fit(master, skills, contact, render_pdf)
    return Tailored(render_html(master, skills, contact), pdf, pages, None, tuple(notes), selection is None)


def render_html(master: Master, skills: Sequence[str], contact: Contact) -> str:
    def e(text: str) -> str:
        return html.escape(text, quote=True)

    header = " · ".join(e(part) for part in (contact.location, contact.phone, contact.email, contact.linkedin) if part)
    body = "".join(
        f"<section><h3>{e(entry.title)}, {e(entry.employer)}<span>{e(entry.dates)}</span></h3><ul>"
        + "".join(f"<li>{e(text)}</li>" for text in entry.chosen) + "</ul></section>"
        for entry in master.entries if entry.chosen)
    return (f"<!doctype html><html><head><meta charset=\"utf-8\"><style>{_CSS}</style></head><body>"
            f"<h1>{e(contact.name)}</h1><p class=\"contact\">{header}</p><h2>Experience</h2>{body}"
            f"<h2>Skills</h2><p>{e(', '.join(skills))}</p></body></html>")


def _select(llm: LLM, models: ModelSetting, prompt: str, master: Master, posting: str) -> Selection | None:
    lines = []
    for entry in master.entries:
        lines.append(f"Entry {entry.id}: {entry.title}, {entry.employer}")
        lines += [f"  [{bullet_id}] {text}" for bullet_id, text in entry.bullets.items()]
    request = ("Pick and reword bullets for each entry, citing the IDs of the lines each comes from, and pick the "
               "skills to show from the master list. Use only facts in the cited lines.\n\n<data>\nMaster resume:\n"
               + "\n".join(lines) + f"\nSkills: {', '.join(master.skills)}\n\nThe job posting:\n{posting}\n</data>")
    try:
        return llm.structured(models, system=prompt, prompt=request, schema=Selection.model_json_schema(),
                              parse=Selection.model_validate, step="tailor", max_output_tokens=4000, timeout=900)
    except PlanLimitReached:
        raise
    except LLMError:
        return None


def _fit(
    master: Master, skills: Sequence[str], contact: Contact, render_pdf: Callable[[str], bytes]
) -> tuple[bytes, int]:
    """Render, then find the fewest bullets to drop (from the longest entry first) for one page, by halving."""
    from io import BytesIO

    from pypdf import PdfReader

    original = {entry.id: list(entry.chosen) for entry in master.entries}

    def trim(steps: int) -> None:
        for entry in master.entries:
            entry.chosen = list(original[entry.id])
        for _ in range(steps):
            longest = max(master.entries, key=lambda entry: len(entry.chosen))
            if len(longest.chosen) <= 1:
                return
            longest.chosen.pop()

    def render() -> tuple[bytes, int]:
        pdf = render_pdf(render_html(master, skills, contact))
        return pdf, len(PdfReader(BytesIO(pdf)).pages)

    best = render()
    if best[1] <= 1:
        return best
    low, high = 1, sum(max(len(bullets) - 1, 0) for bullets in original.values())
    found: tuple[bytes, int] | None = None
    while low <= high:
        middle = (low + high) // 2
        trim(middle)
        attempt = render()
        if attempt[1] <= 1:
            found, high = attempt, middle - 1
        else:
            low = middle + 1
    if found is not None:
        trim(high + 1)
        return found
    trim(sum(len(bullets) for bullets in original.values()))
    return render()


_CSS = """body{font-family:Helvetica,Arial,sans-serif;font-size:10.5pt;line-height:1.35;margin:0;color:#111;
font-variant-ligatures:none;font-feature-settings:"liga" 0,"clig" 0}
h1{font-size:20pt;margin:0}h2{font-size:12pt;border-bottom:1px solid #999;margin:14px 0 6px}
h3{font-size:10.5pt;margin:8px 0 2px;display:flex;justify-content:space-between}.contact{margin:2px 0 8px}
ul{margin:2px 0 0 18px;padding:0}li{margin:1px 0}"""
