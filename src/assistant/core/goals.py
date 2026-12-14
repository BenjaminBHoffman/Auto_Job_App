"""Goals: "get three interviews by February", counted by a capability's metric (FR-E2).

Why: a goal turns the assistant from reactive to purposeful. It appears in the brain's context, in "what are my
goals?", and in the morning brief, so the owner hears when one is falling behind.

Guarantees:
- The metric is inferred by matching the goal's words to each metric's name and description, ignoring plural
  endings; no match, or a tie, raises ``GoalError`` asking which to count, rather than guessing.
- The target comes from digits or number words ("three", "twenty-one", "a couple"). Vague amounts ("a few") don't
  count as numbers, so the owner is asked.
- Due dates read plain language: "February" (the last day of the next February), "March 15", "15 March",
  "in 3 weeks", "in a couple of months", "end of April", and ISO dates. A date already past is refused.
- Progress counts from when the goal was set ("2 of 3, 41 days left"). A metric that fails or has gone away gives
  an unknown count instead of breaking the list (NFR-7.2).
- Goals live in ``data/goals.json``, written atomically; adding and closing are recorded in the action log by ID.

Security assumptions: goal text is the owner's own; it is shown to the brain as data. Counts come from capability
code, never from a model.
"""

from __future__ import annotations

import calendar
import logging
import re
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from .actionlog import ActionLog
from .fsutil import read_json, write_json
from .memory import tokens
from .plugin import Metric, Reply, number

log = logging.getLogger(__name__)

Status = Literal["open", "done", "dropped"]

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4, "may": 5,
    "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MONTH = r"(?P<month>" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_LEAD = r"(?:\b(?:by|before|until|till|on|in)\s+)?"
_YEAR = r"(?:,?\s+(?P<year>\d{4}))?"
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("iso", re.compile(_LEAD + r"\b(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})\b", re.IGNORECASE)),
    ("relative", re.compile(
        r"\bin\s+(?P<n>(?:[a-z0-9-]+\s+){0,2}?[a-z0-9-]+)\s+(?P<unit>days?|weeks?|months?)\b", re.IGNORECASE)),
    ("month_day", re.compile(
        _LEAD + r"\b" + _MONTH + r"\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?\b" + _YEAR, re.IGNORECASE)),
    ("day_month", re.compile(
        _LEAD + r"\b(?P<day>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MONTH + r"\b" + _YEAR, re.IGNORECASE)),
    ("end_of", re.compile(
        r"\b(?:(?:by|before|until|till)\s+)?(?:the\s+)?end\s+of\s+" + _MONTH + r"\b" + _YEAR, re.IGNORECASE)),
    ("month", re.compile(
        r"\b(?:by|before|until|till|in|during)\s+" + _MONTH + r"\b" + _YEAR, re.IGNORECASE)),
)
_COMMAND = re.compile(
    r"^\s*(?:please\s+)?(?:set|add|make|create)\s+(?:me\s+)?(?:a\s+|my\s+|the\s+)?(?:new\s+)?"
    r"goal\s*(?:to|of|:|that)?\s*",
    re.IGNORECASE,
)
_NOT_ONE = frozenset({"few", "lot", "lots", "bunch", "number", "handful", "goal", "little"})


class GoalError(ValueError):
    """A goal that can't be set or changed as asked. The message is a question or a fix for the owner."""


@dataclass(frozen=True)
class Goal:
    id: int
    text: str
    metric: str
    target: int
    due: date | None
    created: datetime
    status: Status = "open"
    closed: datetime | None = None


@dataclass(frozen=True)
class Progress:
    count: int | None
    target: int
    days_left: int | None

    def text(self) -> str:
        if self.count is None:
            return f"unknown of {self.target} (its count isn't available right now)"
        done = f"{self.count} of {self.target}"
        if self.count >= self.target:
            return f"{done}, reached"
        if self.days_left is None:
            return done
        if self.days_left > 1:
            return f"{done}, {self.days_left} days left"
        if self.days_left == 1:
            return f"{done}, 1 day left"
        if self.days_left == 0:
            return f"{done}, due today"
        late = -self.days_left
        return f"{done}, {late} day{'s' if late != 1 else ''} overdue"


def find_due(text: str, today: date) -> tuple[date, int, int] | None:
    """The first due date written in ``text``, with where it was found; ``None`` when there's none."""
    for kind, pattern in _PATTERNS:
        found = pattern.search(text)
        if found:
            return _resolve(kind, found, today), found.start(), found.end()
    return None


def parse_due(when: str, today: date) -> date:
    """A due date given on its own, such as ``--due February``. Raises ``GoalError`` when it can't be read."""
    clean = " ".join(when.split())
    for candidate in (clean, f"by {clean}"):
        found = find_due(candidate, today)
        if found and found[1] == 0 and found[2] == len(candidate):
            return found[0]
    raise GoalError(
        f"I couldn't read the date '{when}'. Try \"February\", \"March 15\", \"in 3 weeks\", or 2027-02-28."
    )


def infer_metric(text: str, metrics: Sequence[Metric]) -> Metric | None:
    """The metric whose name and description share the most words with ``text``; ``None`` for no match or a tie."""
    words = set(tokens(text))
    scored = sorted(
        ((len(words & set(tokens(f"{metric.name} {metric.description}"))), metric) for metric in metrics),
        key=lambda item: item[0],
        reverse=True,
    )
    if not scored or scored[0][0] == 0 or (len(scored) > 1 and scored[1][0] == scored[0][0]):
        return None
    return scored[0][1]


def target_in(text: str) -> int | None:
    """The first count written in ``text`` ("three interviews" gives 3); ``None`` when there's none."""
    words = re.findall(r"[a-z0-9]+(?:[-,][a-z0-9]+)*", text.lower())
    for start in range(len(words)):
        for size in (4, 3, 2, 1):
            span = words[start : start + size]
            if len(span) < size:
                continue
            if span in (["a"], ["an"]) and start + 1 < len(words) and words[start + 1] in _NOT_ONE:
                continue
            value = number(" ".join(span))
            if value is not None:
                return value
    return None


class Goals:
    def __init__(
        self, path: Path, *, log: ActionLog | None = None, clock: Callable[[], datetime] | None = None
    ) -> None:
        self.path = Path(path)
        self._log = log
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._lock = threading.Lock()

    def add(
        self,
        text: str,
        *,
        metrics: Sequence[Metric],
        target: int | None = None,
        metric: str | None = None,
        due: str | date | None = None,
    ) -> Goal:
        """Set a goal from the owner's words; explicit ``target``, ``metric``, and ``due`` override what's read."""
        clean = " ".join(_COMMAND.sub("", text).split()).rstrip(".")
        if not clean:
            raise GoalError('What\'s the goal? For example, "get three interviews by February".')
        today = self._clock().date()
        remainder = clean
        due_date: date | None
        if isinstance(due, date):
            due_date = due
        elif isinstance(due, str):
            due_date = parse_due(due, today)
        else:
            found = find_due(clean, today)
            due_date = found[0] if found else None
            if found:
                remainder = f"{clean[: found[1]]} {clean[found[2] :]}"
        if due_date is not None and due_date < today:
            raise GoalError(f"{due_date:%B} {due_date.day}, {due_date.year} has already passed; pick a later date.")
        count = target if target is not None else target_in(remainder)
        if count is None or count < 1:
            raise GoalError('How many should I count toward it? For example, "get three interviews by February".')
        names = {item.name: item for item in metrics}
        if not names:
            raise GoalError("None of the loaded capabilities offers anything to count yet.")
        if metric is None:
            inferred = infer_metric(remainder, metrics)
            if inferred is None:
                raise GoalError(f"Which should I count: {_join(sorted(names))}?")
            metric = inferred.name
        elif metric not in names:
            raise GoalError(f"There's nothing called '{metric}' to count. Choose {_join(sorted(names))}.")
        with self._lock:
            data = self._load()
            goal = Goal(int(data["next_id"]), clean, metric, count, due_date, self._clock())
            data["next_id"] = goal.id + 1
            data["goals"].append(_dump(goal))
            write_json(self.path, data)
        self._record("add", id=goal.id, metric=metric, target=count)
        return goal

    def list(self, *, include_closed: bool = False) -> list[Goal]:
        with self._lock:
            goals = [_load_goal(raw) for raw in self._load()["goals"]]
        return goals if include_closed else [goal for goal in goals if goal.status == "open"]

    def get(self, goal_id: int) -> Goal:
        found = next((goal for goal in self.list(include_closed=True) if goal.id == goal_id), None)
        if found is None:
            raise GoalError(f"There's no goal number {goal_id}; `assistant goals` lists them.")
        return found

    def close(self, goal_id: int, status: Literal["done", "dropped"]) -> Goal:
        with self._lock:
            data = self._load()
            for index, raw in enumerate(data["goals"]):
                goal = _load_goal(raw)
                if goal.id != goal_id:
                    continue
                if goal.status != "open":
                    raise GoalError(f"Goal {goal_id} is already {goal.status}.")
                closed = replace(goal, status=status, closed=self._clock())
                data["goals"][index] = _dump(closed)
                write_json(self.path, data)
                break
            else:
                raise GoalError(f"There's no goal number {goal_id}; `assistant goals` lists them.")
        self._record(status, id=goal_id)
        return closed

    def progress(self, goal: Goal, metrics: Sequence[Metric]) -> Progress:
        metric = next((item for item in metrics if item.name == goal.metric), None)
        count: int | None = None
        if metric is not None:
            try:
                count = int(metric.count(goal.created))
            except Exception:
                log.exception("Counting %s for goal %d failed", goal.metric, goal.id)
        days_left = (goal.due - self._clock().date()).days if goal.due else None
        return Progress(count, goal.target, days_left)

    def summary(self, metrics: Sequence[Metric]) -> str:
        """One line per open goal, for the brain's context, the window, and the brief."""
        return "\n".join(f"- {goal.text}: {self.progress(goal, metrics).text()}" for goal in self.list())

    def describe(self, metrics: Sequence[Metric]) -> Reply:
        """The answer to "what are my goals?"."""
        goals = self.list()
        if not goals:
            return Reply("You don't have any goals yet.")
        first = f"{goals[0].text}: {self.progress(goals[0], metrics).text()}."
        say = first if len(goals) == 1 else f"You have {len(goals)} goals. The first is {first}"
        return Reply(say, self.summary(metrics))

    def _load(self) -> dict[str, Any]:
        data = read_json(self.path, {"next_id": 1, "goals": []})
        data.setdefault("next_id", 1)
        data.setdefault("goals", [])
        return data

    def _record(self, action: str, **details: object) -> None:
        if self._log is not None:
            self._log.record("goals", action, **details)


def _resolve(kind: str, found: re.Match[str], today: date) -> date:
    if kind == "iso":
        return _date(int(found["y"]), int(found["m"]), int(found["d"]))
    if kind == "relative":
        amount = number(found["n"])
        if amount is None or amount < 1:
            raise GoalError(f"I couldn't read how long '{found.group(0)}' is; try \"in 3 weeks\".")
        unit = found["unit"].lower().rstrip("s")
        if unit == "day":
            return today + timedelta(days=amount)
        if unit == "week":
            return today + timedelta(weeks=amount)
        return _add_months(today, amount)
    month = _MONTHS[found["month"].lower().rstrip(".")]
    year = int(found["year"]) if found["year"] else None
    if kind in ("month_day", "day_month"):
        day = int(found["day"])
        if year is not None:
            return _date(year, month, day)
        candidate = _date(today.year, month, day)
        return candidate if candidate >= today else _date(today.year + 1, month, day)
    if year is not None:
        return _last_day(year, month)
    candidate = _last_day(today.year, month)
    return candidate if candidate >= today else _last_day(today.year + 1, month)


def _date(year: int, month: int, day: int) -> date:
    try:
        return date(year, month, day)
    except ValueError as exc:
        if not 1 <= month <= 12:
            raise GoalError(f"There's no month {month}; months run from 1 to 12.") from exc
        raise GoalError(f"There's no day {day} in {calendar.month_name[month]} {year}.") from exc


def _last_day(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _add_months(start: date, months: int) -> date:
    years, index = divmod(start.month - 1 + months, 12)
    year, month = start.year + years, index + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def _join(items: Sequence[str]) -> str:
    if len(items) <= 2:
        return " or ".join(items)
    return f"{', '.join(items[:-1])}, or {items[-1]}"


def _dump(goal: Goal) -> dict[str, Any]:
    return {
        "id": goal.id, "text": goal.text, "metric": goal.metric, "target": goal.target,
        "due": goal.due.isoformat() if goal.due else None, "created": goal.created.isoformat(timespec="seconds"),
        "status": goal.status, "closed": goal.closed.isoformat(timespec="seconds") if goal.closed else None,
    }


def _load_goal(raw: dict[str, Any]) -> Goal:
    return Goal(
        id=int(raw["id"]), text=str(raw["text"]), metric=str(raw["metric"]), target=int(raw["target"]),
        due=date.fromisoformat(raw["due"]) if raw.get("due") else None,
        created=datetime.fromisoformat(raw["created"]), status=raw.get("status", "open"),
        closed=datetime.fromisoformat(raw["closed"]) if raw.get("closed") else None,
    )
