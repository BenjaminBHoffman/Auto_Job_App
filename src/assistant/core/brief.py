"""The morning brief (FR-E4): each capability's section, goals, pending suggestions, and new reports.

Guarantees:
- ``compose`` gathers what happened since the last delivered brief (or the last day): every capability's section,
  goals with progress, pending learning suggestions, and new reports. A capability whose ``brief()`` fails is left
  out and logged; the rest still make the brief (NFR-7.2).
- ``deliver`` saves the brief to ``data/briefs/<date>.md``, speaks it in an open window through the token-protected
  local push, or else sends it as a notification, and marks itself delivered. Asking "good morning" composes a brief
  without marking it delivered.

Security assumptions: the push goes only to 127.0.0.1, with the per-launch token from ``data/voice.json``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import net
from .artifacts import Artifacts
from .fsutil import read_json, write_atomic, write_json
from .goals import Goals
from .plugin import BriefSection, Metric, Plugin

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Brief:
    date: str
    say: str
    show: str


def compose(
    *,
    plugins: Sequence[Plugin],
    goals: Goals,
    metrics: Sequence[Metric],
    artifacts: Artifacts,
    state_path: Path,
    suggestions: Sequence[str] = (),
    name: str = "",
    now: datetime | None = None,
) -> Brief:
    moment = now or datetime.now().astimezone()
    delivered = read_json(state_path, {}).get("delivered")
    since = datetime.fromisoformat(delivered) if delivered else moment - timedelta(days=1)
    sections: list[BriefSection] = []
    for plugin in plugins:
        try:
            section = plugin.brief(since)
        except Exception:
            log.exception("The %s capability's brief failed; it was left out.", plugin.name)
            continue
        if section is not None:
            sections.append(section)
    greeting = f"Good {_part_of_day(moment)}{', ' + name if name else ''}."
    spoken = [greeting, *(section.say for section in sections if section.say)]
    lines = [f"# Brief for {moment:%A, %B} {moment.day}", ""]
    for section in sections:
        lines += [f"## {section.title}", section.show or section.say, ""]
    summary = goals.summary(metrics)
    if summary:
        open_goals = goals.list()
        spoken.append(f"You have {len(open_goals)} goal{'s' if len(open_goals) != 1 else ''} open.")
        lines += ["## Goals", summary, ""]
    if suggestions:
        spoken.append(f"I have {len(suggestions)} suggestion{'s' if len(suggestions) != 1 else ''} for you.")
        lines += ["## Suggestions", *(f"- {text}" for text in suggestions), ""]
    reports = artifacts.since(since)
    if reports:
        lines += ["## New reports", *(f"- [{report.title}]({report.link})" for report in reports), ""]
    if len(spoken) == 1:
        spoken.append("Nothing needs your attention this morning.")
    return Brief(moment.date().isoformat(), " ".join(spoken), "\n".join(lines).rstrip() + "\n")


def deliver(
    brief: Brief,
    *,
    briefs: Path,
    state_path: Path,
    push: Callable[[str, str], bool],
    notify: Callable[[str, str], Any],
    now: datetime | None = None,
) -> str:
    """Save, speak or notify, and mark delivered. Returns where it went: ``window`` or ``notification``."""
    write_atomic(briefs / f"{brief.date}.md", brief.show)
    where = "window" if push(brief.say, brief.show) else "notification"
    if where == "notification":
        notify("Your brief", brief.say)
    moment = now or datetime.now().astimezone()
    write_json(state_path, {"delivered": moment.isoformat(timespec="seconds"), "date": brief.date})
    return where


def push_to_window(voice_state: Path, say: str, show: str = "", *, timeout: float = 5) -> bool:
    """Send a message to the open window through the local push; ``False`` when no window server is running."""
    state = read_json(voice_state, None)
    if not state:
        return False
    try:
        response = net.post_json(f"http://127.0.0.1:{int(state['port'])}/api/push", {"say": say, "show": show},
                                 headers={"X-Assistant-Token": str(state["token"])}, timeout=timeout)
    except (net.NetError, KeyError, ValueError):
        return False
    return response.status == 200


def _part_of_day(moment: datetime) -> str:
    return "morning" if moment.hour < 12 else "afternoon" if moment.hour < 18 else "evening"
