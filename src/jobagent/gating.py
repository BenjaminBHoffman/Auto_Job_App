"""What "confident" means.

A model's self-reported confidence is only a minor input. An application auto-submits when every answer came from
your own data, the form type has earned trust, and nothing on it is the kind of thing you always want to see.

Two kinds of reasons send an application to you:
    hard  something is unanswered, sensitive, or broken; even your approval can't skip these
    soft  the fit is borderline, the adapter is new, a draft is unreviewed, or a volume cap is reached;
          approving the job in the review screen means you've looked, so these no longer apply
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Decision:
    action: str                                   # "submit" | "review" | "skip"
    reasons: list[str] = field(default_factory=list)


# From LaTeX tailoring: a resume that didn't compile, dropped your contact details, or claims something your base
# resume doesn't support always comes to you. Layout problems (a second page, a line past the margin) are soft.
LATEX_HARD = ("latex error", "unsupported claim", "claim check failed", "contact details missing")


def decide(job, fit, fills, adapter: str, history, policy: dict, resume_problems: list[str],
           approved: bool = False) -> Decision:
    if not approved and (fit.score < policy["fit_review"] or fit.dealbreaker):
        return Decision("skip", [f"fit {fit.score}" + (f"; dealbreaker: {fit.dealbreaker}" if fit.dealbreaker else "")])

    hard: list[str] = []
    soft: list[str] = []
    for f in fills:
        label = f.field.label or f.field.id
        if f.tier == "unresolved" and f.field.required:
            hard.append(f"needs your answer: {label!r}" + (f" ({f.note})" if f.note else ""))
        if f.flag in policy["always_ask"] and f.tier != "human":
            hard.append(f"always ask ({f.flag}): {label!r}")
        if f.tier == "generated" and not policy["auto_free_text"]:
            soft.append(f"check the drafted answer for {label!r}")
    if any(p.startswith("text not extractable") for p in resume_problems):
        hard.append("the rendered resume failed the text-extraction check")
    hard += [f"resume: {p}" for p in resume_problems if p.startswith(LATEX_HARD)]   # survive your approval
    if adapter == "browser_agent":
        hard.append("no dedicated adapter for this site, so you confirm the submit")

    soft += [f"resume {p}" for p in resume_problems if p.startswith("layout:")]
    if fit.score < policy["fit_auto"]:
        soft.append(f"fit {fit.score} is under the auto threshold of {policy['fit_auto']}")
    if not job.description:
        soft.append("scored without the full posting")
    trusted = adapter in policy["trusted_adapters"] or \
        history.clean_reviews(adapter) >= policy["trust_after_clean_reviews"]
    if adapter != "browser_agent" and not trusted:
        soft.append(f"the {adapter} adapter hasn't earned auto-submit yet "
                    f"({history.clean_reviews(adapter)}/{policy['trust_after_clean_reviews']} clean reviews)")
    if history.company_applications_30d(job.company) >= policy["max_per_company_30d"]:
        soft.append(f"already {policy['max_per_company_30d']}+ applications to {job.company} in the last 30 days")
    if history.auto_submits_today() >= policy["max_auto_per_day"]:
        soft.append("today's auto-submit cap is used up")

    reasons = hard if approved else hard + soft
    return Decision("review" if reasons else "submit", reasons)
