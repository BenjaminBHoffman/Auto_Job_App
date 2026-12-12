"""jobagent evaluate: compare a model with the one you use now, on your own data, before switching a step.

    form mapping   Your approved mappings (data/label_cache.json) are the answer key: the label, kind, and options of
                   each field you've reviewed, and where its answer came from.
    claim checks   Built from your master resume. Each bullet appears unchanged, which should pass, and in three altered
                   copies that must fail: a changed number, an added tool, and an inflated scope. A "false pass" is an
                   altered copy that the checker let through, the mistake that matters most.

Nothing is sent anywhere except to the models being compared.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from types import SimpleNamespace

from . import forms, latex_tailor, tailor

_TOOLS = ["Kubernetes", "Terraform", "Salesforce", "Rust", "Snowflake", "Kafka", "Spark", "Tableau"]
_NUMBER = re.compile(r"\d[\d,.]*")


@dataclass
class Score:
    step: str
    model: str
    items: int
    correct: int
    false_passes: int = 0
    seconds: float = 0.0
    error: str = ""

    @property
    def accuracy(self) -> str:
        return f"{100 * self.correct / self.items:.0f}%" if self.items else "-"


# ---------- Form mapping ----------

def mapping_examples(cfg) -> list[tuple[forms.Field, dict]]:
    examples = []
    for i, (ck, hit) in enumerate(cfg.label_cache.items()):
        if hit.get("label"):                   # entries saved before this version have no label to replay
            examples.append((forms.Field(f"e{i}", hit.get("kind", "text"), hit["label"], False,
                                         list(hit.get("options", []))), hit))
    return examples


def score_mapping(cfg, model: str, examples) -> Score:
    job = SimpleNamespace(company="Example Corp", title="Software Engineer")
    start, right = time.time(), 0
    try:
        mapped = forms.map_fields([f for f, _ in examples], cfg.profile, cfg.bank, job, model, label_cache={})
    except Exception as e:
        return Score("form mapping", model, len(examples), 0, error=str(e)[:120])
    for f, want in examples:
        got = mapped.get(f.id)
        if got and got.source == want["source"] and (got.key == want.get("key", "") or want["source"] not in
                                                     ("profile", "answer_bank")):
            right += 1
    return Score("form mapping", model, len(examples), right, seconds=time.time() - start)


# ---------- Claim checks ----------

def _bullets(cfg) -> list[str]:
    if cfg.resume_tex:
        entries = latex_tailor._entries(latex_tailor._uncomment(latex_tailor._body(cfg.resume_tex)))
        return [b for e in entries for b in e["bullets"] if len(b) > 40]
    return [b["text"] for e in cfg.master.get("experience", []) + cfg.master.get("projects", [])
            for b in e.get("bullets", []) if len(b["text"]) > 40]


def claim_examples(cfg, limit: int = 8) -> list[tuple[str, str, bool]]:
    """(sources, rewrite, should pass) from your own bullets."""
    out = []
    for n, bullet in enumerate(_bullets(cfg)[:limit]):
        out.append((bullet, bullet, True))
        if m := _NUMBER.search(bullet):
            raw = m.group(0).rstrip(",.")
            try:
                bigger = f"{float(raw.replace(',', '')) * 2 + 5:g}"
            except ValueError:
                bigger = raw + "0"
            out.append((bullet, bullet[:m.start()] + bigger + bullet[m.start() + len(raw):], False))
        tool = next((t for t in _TOOLS[n % len(_TOOLS):] + _TOOLS if t.lower() not in bullet.lower()), "Kubernetes")
        out.append((bullet, bullet.rstrip(".") + f", deployed on {tool}.", False))
        out.append((bullet, "As the team lead, " + bullet[0].lower() + bullet[1:], False))
    return out


def score_claims(model: str, examples) -> Score:
    start = time.time()
    try:
        checks = tailor.run_checks(model, [(s, r) for s, r, _ in examples])
    except Exception as e:
        return Score("claim checks", model, len(examples), 0, error=str(e)[:120])
    verdicts = {c.index: c.supported for c in (checks.results if checks else [])}
    right = sum(1 for i, (_, _, ok) in enumerate(examples) if verdicts.get(i, False) == ok)
    false_passes = sum(1 for i, (_, _, ok) in enumerate(examples) if not ok and verdicts.get(i, False))
    return Score("claim checks", model, len(examples), right, false_passes, time.time() - start)


# ---------- The command ----------

def run(cfg, candidates: list[str], steps: tuple[str, ...] = ("mapping", "claims")) -> list[Score]:
    scores = []
    if "mapping" in steps:
        examples = mapping_examples(cfg)
        if examples:
            for model in dict.fromkeys([cfg.settings["models"]["map_fields"], *candidates]):
                scores.append(score_mapping(cfg, model, examples))
    if "claims" in steps:
        examples = claim_examples(cfg)
        for model in dict.fromkeys([cfg.settings["models"]["verify"], *candidates]):
            scores.append(score_claims(model, examples))
    return scores


def table(scores: list[Score], cfg) -> str:
    lines = [f"{'step':<14}{'model':<34}{'right':>8}{'false passes':>14}{'seconds':>9}"]
    for s in scores:
        if s.error:
            lines.append(f"{s.step:<14}{s.model[:33]:<34}  error: {s.error}")
            continue
        fp = str(s.false_passes) if s.step == "claim checks" else "-"
        lines.append(f"{s.step:<14}{s.model[:33]:<34}{s.accuracy:>8}{fp:>14}{s.seconds:>9.1f}")
    if not mapping_examples(cfg):
        lines.append("\nForm mapping: no approved mappings with labels yet. Review a few applications first; "
                     "the mappings you approve become the answer key.")
    return "\n".join(lines)
