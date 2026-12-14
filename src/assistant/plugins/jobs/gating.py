"""The submit gate: when a job may be submitted without the owner looking first (FR-G9).

Why: automatic submission saves the owner's time only if it never embarrasses them. A job is submitted on its own
only when every condition below holds; otherwise it waits in the review queue, where the owner sees the form and the
resume. (Approval happens only there, never by voice.)

Conditions, each tested alone at its boundary:
- fit at least ``fit_auto`` (80);
- every required field has a known answer, and no always-ask field is unanswered;
- drafted answers have been reviewed, unless ``auto_free_text`` is set;
- the site's adapter is trusted: ``trust_after`` (5) clean approvals, or listed in ``trusted_adapters``;
- the resume text check passed;
- fewer than ``daily_cap`` (15) automatic submissions today, and fewer than ``company_cap`` (2) applications to this
  company in the last ``company_window_days`` (30);
- the time is within the active hours (a window may run past midnight).

The owner's approval clears the reasons that are a matter of judgment: a low fit, unreviewed drafts, and an untrusted
adapter. The hard reasons stand even after approval: unanswered required or always-ask fields, a failed resume
check, the caps, and the active hours.

Security assumptions: every input is computed by code from the owner's data and the history database, never by a
model, and the gate is a pure function of them, so nothing a model says can talk it around.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time


@dataclass(frozen=True)
class GatePolicy:
    active_hours: tuple[time, time]
    fit_auto: int = 80
    daily_cap: int = 15
    company_cap: int = 2
    company_window_days: int = 30
    trust_after: int = 5
    trusted_adapters: frozenset[str] = frozenset()
    auto_free_text: bool = False


@dataclass(frozen=True)
class Candidate:
    company: str
    adapter: str
    fit: int
    required_unknown: tuple[str, ...] = ()
    always_ask_unanswered: tuple[str, ...] = ()
    drafts: int = 0
    drafts_reviewed: bool = False
    resume_check_passed: bool = False
    approved: bool = False


@dataclass(frozen=True)
class Counts:
    """From the history: automatic submissions today, applications to this company lately, the adapter's record."""

    submitted_today: int
    company_recent: int
    clean_approvals: int


@dataclass(frozen=True)
class Reason:
    code: str
    text: str
    hard: bool


@dataclass(frozen=True)
class Decision:
    submit: bool
    reasons: tuple[Reason, ...]

    def summary(self) -> str:
        return "Ready to submit." if self.submit else " ".join(reason.text for reason in self.reasons)


def decide(candidate: Candidate, policy: GatePolicy, counts: Counts, now: datetime) -> Decision:
    """Whether ``candidate`` may be submitted now, and every reason it may not."""
    reasons: list[Reason] = []
    if candidate.fit < policy.fit_auto:
        reasons.append(Reason("low_fit", f"Fit is {candidate.fit}, below {policy.fit_auto} for automatic submission.",
                              hard=False))
    if candidate.required_unknown:
        reasons.append(Reason("required_unknown", f"No known answer for: {', '.join(candidate.required_unknown)}.",
                              hard=True))
    if candidate.always_ask_unanswered:
        fields = ", ".join(candidate.always_ask_unanswered)
        reasons.append(Reason("always_ask", f"These always need your answer: {fields}.", hard=True))
    if candidate.drafts and not candidate.drafts_reviewed and not policy.auto_free_text:
        noun = "drafted answer still needs" if candidate.drafts == 1 else "drafted answers still need"
        reasons.append(Reason("drafts_unreviewed", f"{candidate.drafts} {noun} your review.", hard=False))
    if candidate.adapter not in policy.trusted_adapters and counts.clean_approvals < policy.trust_after:
        reasons.append(Reason(
            "untrusted_adapter",
            f"The {candidate.adapter} adapter isn't trusted yet ({counts.clean_approvals} of {policy.trust_after} "
            "clean approvals).",
            hard=False,
        ))
    if not candidate.resume_check_passed:
        reasons.append(Reason("resume_check", "The tailored resume didn't pass its text check.", hard=True))
    if counts.submitted_today >= policy.daily_cap:
        reasons.append(Reason(
            "daily_cap",
            f"{counts.submitted_today} automatic submissions today already; the limit is {policy.daily_cap}.",
            hard=True,
        ))
    if counts.company_recent >= policy.company_cap:
        reasons.append(Reason(
            "company_cap",
            f"{counts.company_recent} applications to {candidate.company} in the last "
            f"{policy.company_window_days} days already; the limit is {policy.company_cap}.",
            hard=True,
        ))
    start, end = policy.active_hours
    if not within_hours(now.time(), policy.active_hours):
        reasons.append(Reason("outside_hours", f"It's outside the active hours ({start:%H:%M} to {end:%H:%M}).",
                              hard=True))
    blocking = tuple(reason for reason in reasons if reason.hard or not candidate.approved)
    return Decision(not blocking, blocking)


def within_hours(moment: time, hours: tuple[time, time]) -> bool:
    """Whether ``moment`` is in the window; a window may run past midnight, and equal ends mean all day."""
    start, end = hours
    if start == end:
        return True
    if start < end:
        return start <= moment < end
    return moment >= start or moment < end
