"""The conversation behind the voice window: what you say becomes one action from a fixed list.

Nothing you say runs as a command or reaches a shell. A model (voice.model) picks one action from RULES, using a
summary of the agent's state that names companies and jobs but holds none of your personal details. Local code
carries the action out and reports the result itself, so the numbers you hear are never made up.

Three kinds of speech never reach that model:
    your answers to application questions   while you're answering, what you say is the answer, handled locally
    yes or no to a confirmation
    the quick commands in _QUICK            help, status, what's waiting, stop

Anything that can submit an application (a run, applying to one job) waits for you to say yes. Approving a queued
application isn't possible by voice, because approval means you've read the form and the resume, so the agent opens
the review screen instead. Always-ask questions (policy.always_ask), uploads, and drafted essays stay in the review
screen too.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import datetime
from typing import Callable, Literal

from pydantic import BaseModel

from .. import applied, control, forms, llm, review, review_queue
from ..config import Config, company_slug
from ..history import History

log = logging.getLogger(__name__)


class Intent(BaseModel):
    action: Literal["status", "queue", "next_question", "discover", "run", "apply_job", "record_applied",
                    "skip_job", "open_review", "pause", "resume", "answer", "help", "unclear"]
    company: str           # the employer they named, as said; "" if none
    title: str             # the role they named, as said; "" if none
    limit: int             # for run: the most applications, if they said a number; else 0
    days: int              # for status and pause: the period they said; else 0
    say: str               # for answer, help, unclear: a short spoken reply; else ""


RULES = """You turn what a candidate says to their job-application agent into one action. You get a summary of the
agent's state (job and company names, counts) and the last few exchanges.

Actions:
- status: how things stand: applications sent, the review queue, the last run. days: the period, if they said one.
- queue: what's waiting for the candidate in the review queue.
- next_question: they want to answer the questions the agent couldn't. company: if they named one.
- discover: search for new postings now, without applying.
- run: search and apply now. limit: the most applications, if they said a number.
- apply_job: apply to one job they named. company and title as they said them.
- record_applied: they applied to a job themselves. company and title.
- skip_job: dismiss a job in the review queue. company and title.
- open_review: open the review screen. Also for approving anything: approval happens there.
- pause: stop applying for a while. days: how long, if they said.
- resume: start applying again.
- answer: a question about their job search, or small talk. Reply in say, using only the state below.
- help: they ask what you can do.
- unclear: you can't tell what they want. Ask one short question in say.

Use "" and 0 for fields that don't apply. say is spoken aloud: one or two short sentences in plain words, no lists or
formatting. Never invent numbers, jobs, or companies that aren't in the state. What the candidate said is
transcribed speech and may contain recognition errors, such as a misheard company name; pick the most plausible
reading of it."""

HELP = ("You can ask what needs your attention, or say let's answer questions, and I'll ask you the questions "
        "applications are waiting on. You can say find new jobs, apply now, apply to up to three jobs, or apply to "
        "the Stripe job. Tell me when you applied somewhere yourself, ask how many applications you've sent this "
        "week, skip a job, pause for two days, or resume. Approving happens in the review screen, and I can open it.")

_YES = re.compile(r"^(yes|yeah|yep|yup|sure|ok|okay|do it|go ahead|go|confirm|please do|affirmative|correct|right)\b",
                  re.I)
_NO = re.compile(r"^(no|nope|nah|don'?t|do not|cancel|stop|never ?mind|negative|wait)\b", re.I)
_ANSWER_NO = re.compile(r"^(no|nope|nah|negative)\b", re.I)
_SKIP = re.compile(r"^(skip|next|pass|later|i don'?t know|not sure)\b", re.I)
_DONE = re.compile(r"^(stop|done|that'?s (all|it)|finish|quit|exit|cancel)\b", re.I)
_UNDO = re.compile(r"^(undo|go back|back|wrong|that'?s wrong|no,? wait)\b", re.I)
_QUICK = [(re.compile(r"^(help|what can you do)\b", re.I), "help"),
          (re.compile(r"^(status|how'?s it going|how is it going|how am i doing)\b", re.I), "status"),
          (re.compile(r"\b(review queue|what needs (my attention|me)|what'?s waiting)\b", re.I), "queue"),
          (re.compile(r"^(stop|quiet|be quiet|never ?mind)\b", re.I), "stop")]


def _n(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


def _words(text: str) -> set[str]:
    return set(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


def _day(ts: float) -> str:
    when = datetime.fromtimestamp(ts)
    return f"{when:%A}, {when:%B} {when.day}"


def voice_fields(cfg: Config, item: dict) -> list[dict]:
    """The queued questions you can answer by voice: not drafts, uploads, or always-ask fields."""
    return [f for f in item.get("fields", [])
            if f["tier"] == "unresolved" and f.get("flag") not in cfg.settings["policy"]["always_ask"]
            and f.get("source") != "free_text" and f.get("kind") != "file"]


class Assistant:
    def __init__(self, cfg: Config, notify: Callable[[str], None] | None = None,
                 open_review: Callable[[], None] | None = None):
        self.cfg, self.s = cfg, cfg.settings
        self.notify = notify or (lambda text: None)
        self.open_review = open_review or self._launch_review
        self.turns: list[tuple[str, str]] = []
        self.pending: dict | None = None          # a confirmation, or an offer to keep answering
        self.answering: dict | None = None        # the job whose questions you're answering
        self.last_ranked: list[tuple[int, object]] = []
        self.task: threading.Thread | None = None
        self.task_name = ""
        self._lock = threading.RLock()

    # ---------- talking ----------

    @property
    def busy(self) -> bool:
        return self.task is not None and self.task.is_alive()

    def handle(self, text: str) -> list[str]:
        text = (text or "").strip()
        if not text:
            return ["I didn't catch anything. Try again?"]
        with self._lock:
            self.turns.append(("you", text))
            if self.answering:
                replies = self._answer(text)
            elif self.pending:
                replies = self._settle(text)
            else:
                replies = self._act(self._understand(text))
            self.turns += [("agent", r) for r in replies]
            self.turns = self.turns[-12:]
            return replies

    def state(self) -> dict:
        return {"busy": self.task_name if self.busy else "",
                "confirming": bool(self.pending), "answering": bool(self.answering),
                "paused_until": control.paused_until(self.cfg.paths.data)}

    def _understand(self, text: str) -> Intent:
        for pattern, action in _QUICK:
            if pattern.search(text):
                if action == "stop":
                    return Intent(action="answer", company="", title="", limit=0, days=0, say="Okay.")
                return Intent(action=action, company="", title="", limit=0, days=0, say="")
        recent = "\n".join(f"{who}: {said}" for who, said in self.turns[-7:-1])
        prompt = f"{self._context()}\n\nRecent exchanges:\n{recent or '(none)'}\n\nThe candidate just said: {text!r}"
        try:
            intent = llm.structured(self.s["voice"]["model"], RULES, prompt, Intent, max_tokens=600)
        except llm.PlanLimitReached:
            return Intent(action="answer", company="", title="", limit=0, days=0,
                          say="Your plan's usage limit or API credit is reached, so for now I can only do status, "
                              "what's waiting, and help.")
        except Exception as e:                    # an unreachable model shouldn't crash the window
            log.warning("voice model: %s", e)
            intent = None
        return intent or Intent(action="unclear", company="", title="", limit=0, days=0,
                                say="Sorry, I didn't understand that. Could you say it another way?")

    def _context(self) -> str:
        history = History(self.cfg.paths.db)
        try:
            week, counts = history.applied(7), history.counts()
        finally:
            history.close()
        items = review_queue.list_open(self.cfg.paths)
        lines = [f"Applications sent in the last 7 days: {len(week)}. All jobs by status: {json.dumps(counts)}.",
                 "Waiting in the review queue: " + ("; ".join(f"{i['job']['company']} - {i['job']['title']}"
                                                              for i in items[:10]) or "nothing"),
                 "In this session's latest search: " + ("; ".join(f"{j.company} - {j.title} (fit {s})"
                                                                   for s, j in self.last_ranked[:10]) or "no search yet")]
        if until := control.paused_until(self.cfg.paths.data):
            lines.append(f"Applications are paused until {_day(until)}.")
        if self.busy:
            lines.append(f"Working right now: {self.task_name}.")
        return "\n".join(lines)

    # ---------- actions ----------

    def _act(self, intent: Intent) -> list[str]:
        a = intent.action
        if a == "help":
            return [HELP]
        if a == "status":
            return [self._status(intent.days or 7)]
        if a == "queue":
            return [self._queue()]
        if a == "next_question":
            return self._start_answering(intent.company)
        if a == "discover":
            return self._start("searching for new jobs", self._discover,
                               "Searching for new jobs now. I'll tell you what I find.")
        if a == "run":
            if until := control.paused_until(self.cfg.paths.data):
                return [f"Applications are paused until {_day(until)}. Say resume first if you want me to apply."]
            limit = intent.limit if intent.limit > 0 else 5
            return self._confirm(f"That starts a run that can submit up to {_n(limit, 'application')}.",
                                 {"kind": "run", "limit": limit})
        if a == "apply_job":
            return self._apply_job(intent.company, intent.title)
        if a == "record_applied":
            return [self._record(intent.company, intent.title)]
        if a == "skip_job":
            return self._skip_job(intent.company, intent.title)
        if a == "open_review":
            self.open_review()
            return ["Opening the review screen."]
        if a == "pause":
            until = control.pause(self.cfg.paths.data, intent.days or 1)
            return [f"Paused. I won't apply to anything until {_day(until)}. Say resume to start again sooner."]
        if a == "resume":
            control.resume(self.cfg.paths.data)
            return ["Resumed. The next run will apply again."]
        return [intent.say or "Sorry, I didn't understand that."]

    def _confirm(self, question: str, action: dict) -> list[str]:
        if not self.s["voice"]["confirm_runs"]:
            return self._execute(action)
        self.pending = {"kind": "confirm", **action}
        return [f"{question} Should I go ahead?"]

    def _settle(self, text: str) -> list[str]:
        pending, self.pending = self.pending, None
        if _YES.match(text):
            return self._start_answering(pending.get("company", "")) if pending["kind"] == "continue" \
                else self._execute(pending)
        if _NO.match(text):
            return ["Okay, I won't." if pending["kind"] != "continue" else "Okay."]
        return self._act(self._understand(text))     # something else entirely: a new request

    def _execute(self, action: dict) -> list[str]:
        kind = action["kind"]
        if kind == "run":
            return self._start("applying", lambda: self._run(action["limit"]),
                               f"Starting a run with up to {_n(action['limit'], 'application')}. "
                               "I'll tell you how it went.")
        if kind == "apply":
            return self._start(f"applying to {action['company']}", lambda: self._apply(action),
                               f"Applying to {action['title']} at {action['company']}. I'll tell you how it went.")
        if kind == "skip":
            history = History(self.cfg.paths.db)
            try:
                review.dismiss(self.cfg, history, action["item"])
            finally:
                history.close()
            return [f"Skipped {action['title']} at {action['company']}. It won't come back."]
        return ["Okay."]

    def _status(self, days: int) -> str:
        history = History(self.cfg.paths.db)
        try:
            rows = history.applied(days)
        finally:
            history.close()
        by_you = sum(1 for _, how, *_ in rows if how in ("you", "email"))
        parts = [f"In the last {_n(days, 'day')} you've applied to {_n(len(rows), 'job')}"
                 + (f": {len(rows) - by_you} sent by me and {by_you} by you." if rows else ".")]
        items = review_queue.list_open(self.cfg.paths)
        if items:
            questions = sum(len(voice_fields(self.cfg, i)) for i in items)
            parts.append(f"{_n(len(items), 'job')} {'is' if len(items) == 1 else 'are'} waiting for you"
                         + (f", with {_n(questions, 'question')} I can ask you now." if questions else "."))
        else:
            parts.append("Nothing is waiting for your review.")
        if last := control.last_run(self.cfg.paths.data):
            at = datetime.fromtimestamp(last["finished"]).strftime("%I:%M %p").lstrip("0")
            parts.append(f"The last run finished {_day(last['finished'])} at {at}"
                         f" and submitted {_n(last.get('submit', 0), 'application')}.")
        if until := control.paused_until(self.cfg.paths.data):
            parts.append(f"Applications are paused until {_day(until)}.")
        if self.busy:
            parts.append(f"Right now I'm {self.task_name}.")
        return " ".join(parts)

    def _queue(self) -> str:
        items = review_queue.list_open(self.cfg.paths)
        if not items:
            return "Your review queue is empty."
        lines = [f"{_n(len(items), 'job')} {'is' if len(items) == 1 else 'are'} waiting for you."]
        askable = 0
        for item in items[:5]:
            job, fields = item["job"], voice_fields(self.cfg, item)
            askable += len(fields)
            need = _n(len(fields), "question") if fields else (item.get("reasons") or ["a look"])[0]
            lines.append(f"{job['company']}, {job['title']}: {need}.")
        if askable:
            lines.append("Say let's answer questions to go through them.")
        return " ".join(lines)

    # ---------- jobs by name ----------

    def _named(self, company: str, title: str, queue_only: bool = False) -> list[dict]:
        pool = [] if queue_only else [{"company": j.company, "title": j.title, "url": j.url, "item": None}
                                      for _, j in self.last_ranked]
        pool += [{"company": i["job"]["company"], "title": i["job"]["title"], "url": i["job"]["url"], "item": i}
                 for i in review_queue.list_open(self.cfg.paths)]
        want = company_slug(company)
        hits = [p for p in pool if want and (want in company_slug(p["company"]) or company_slug(p["company"]) in want)]
        if title and hits:
            words = _words(title)
            best = max(len(words & _words(p["title"])) for p in hits)
            if best:
                hits = [p for p in hits if len(words & _words(p["title"])) == best]
        unique = {}
        for p in hits:
            unique.setdefault(p["url"] or p["title"], p)
        return list(unique.values())

    def _which(self, hits: list[dict]) -> list[str]:
        return [f"I have {_n(len(hits), 'job')} from {hits[0]['company']}: "
                + "; ".join(h["title"] for h in hits[:4]) + ". Which one?"]

    def _apply_job(self, company: str, title: str) -> list[str]:
        if not company:
            return ["Which company's job should I apply to?"]
        hits = self._named(company, title)
        if not hits:
            return [f"I don't have a job from {company} in this session's search or your review queue. "
                    "Say find new jobs first, or tell me if you applied there yourself."]
        if len(hits) > 1:
            return self._which(hits)
        job = hits[0]
        return self._confirm(f"Apply to {job['title']} at {job['company']}?",
                             {"kind": "apply", "url": job["url"], "company": job["company"], "title": job["title"]})

    def _skip_job(self, company: str, title: str) -> list[str]:
        hits = self._named(company, title, queue_only=True) if company else []
        if not hits:
            return [f"Nothing from {company} is in your review queue." if company else "Which job should I skip?"]
        if len(hits) > 1:
            return self._which(hits)
        job = hits[0]
        return self._confirm(f"Skip {job['title']} at {job['company']}? It won't come back.",
                             {"kind": "skip", "item": job["item"], "company": job["company"], "title": job["title"]})

    def _record(self, company: str, title: str) -> str:
        if not company:
            return "Which company did you apply to?"
        history = History(self.cfg.paths.db)
        try:
            done = applied.record_outside(self.cfg.paths, history, company, title)
        finally:
            history.close()
        what = f"{title} at {company}" if title else f"a job at {company}"
        return f"Recorded: you applied to {what}. I won't apply to it again." if done else \
            f"I already had {what} recorded."

    # ---------- answering queued questions ----------

    def _start_answering(self, company: str = "", exclude: str = "") -> list[str]:
        for item in review_queue.list_open(self.cfg.paths):
            job = item["job"]
            if job["key"] == exclude or (company and company_slug(company) not in company_slug(job["company"])):
                continue
            if fields := voice_fields(self.cfg, item):
                self.answering = {"item": item, "fields": fields, "i": 0, "answers": {}, "last": None}
                return [f"{job['company']}, {job['title']}, has {_n(len(fields), 'question')}. Say skip to leave "
                        "one for later, or stop to finish.", self._ask()]
        if company:
            return [f"Nothing from {company} needs an answer I can take by voice."]
        return ["There are no questions I can ask you right now."]

    def _ask(self) -> str:
        a = self.answering
        f = a["fields"][a["i"]]
        text = re.sub(r"\s*\*+\s*$", "", f["label"] or "This question has no label")
        if f["required"]:
            text += " It's required."
        if f["options"] and len(f["options"]) <= 6:
            text += " The choices are " + ", ".join(f["options"]) + "."
        return text

    def _fit(self, field: dict, text: str) -> tuple[object, str]:
        spoken = re.sub(r"[.!?]+$", "", text.strip())
        yes_no = "Yes" if _YES.match(spoken) else "No" if _ANSWER_NO.match(spoken) else None
        if field["kind"] == "checkbox":
            return (yes_no == "Yes", "") if yes_no else (None, "Should I tick that box? Say yes or no.")
        if field["options"]:
            choice = (forms.match_option(yes_no, field["options"]) if yes_no else None) or \
                forms.match_option(spoken, field["options"])
            if choice is None:
                return None, "That doesn't match the choices: " + ", ".join(field["options"][:6]) + ". Which one?"
            return choice, ""
        return (yes_no if yes_no and len(spoken.split()) <= 2 else spoken), ""

    def _answer(self, text: str) -> list[str]:
        a = self.answering
        if _UNDO.match(text) and a["last"] is not None:
            a["i"], a["last"] = a["last"], None
            a["answers"].pop(a["fields"][a["i"]]["cache_key"], None)
            return ["Okay, again: " + self._ask()]
        if _SKIP.match(text):
            return self._advance("Skipped.")
        if _DONE.match(text):
            return self._finish()
        value, problem = self._fit(a["fields"][a["i"]], text)
        if problem:
            return [problem]
        a["answers"][a["fields"][a["i"]]["cache_key"]] = value
        a["last"] = a["i"]
        shown = ("yes" if value else "no") if isinstance(value, bool) else value
        return self._advance(f"Got it: {shown}.")

    def _advance(self, ack: str) -> list[str]:
        a = self.answering
        a["i"] += 1
        if a["i"] < len(a["fields"]):
            return [f"{ack} {self._ask()}"]
        return [ack] + self._finish()

    def _finish(self) -> list[str]:
        a, self.answering = self.answering, None
        item, answers = a["item"], a["answers"]
        company = item["job"]["company"]
        if not answers:
            return [f"Okay. Nothing saved for {company}."]
        by_key = {f["cache_key"]: f for f in item["fields"]}
        remember = {ck for ck in answers if review.where_saved(self.cfg, item, by_key[ck]) is not None}
        scopes = {ck: "company" for ck in remember if review.names_company(by_key[ck]["label"], company)}
        history = History(self.cfg.paths.db)
        try:
            saved = review.save_answers(self.cfg, history, item, answers, remember, scopes)
        finally:
            history.close()
        reply = f"Saved your answers for {company}. I'll apply again on the next run."
        if saved:
            reply += f" I'll also remember {_n(len(saved), 'answer')} for other applications."
        if left := len(a["fields"]) - len(answers):
            reply += f" {_n(left, 'question')} still {'needs' if left == 1 else 'need'} you in the review screen."
        if any(f["tier"] == "generated" for f in item["fields"]):
            reply += " It also has a drafted answer to read in the review screen."
        more = [i for i in review_queue.list_open(self.cfg.paths)
                if i["job"]["key"] != item["job"]["key"] and voice_fields(self.cfg, i)]
        if more:
            self.pending = {"kind": "continue"}
            reply += f" {more[0]['job']['company']} has questions too. Want to do those now?"
        return [reply]

    # ---------- work that takes a while ----------

    def _start(self, name: str, work: Callable[[], str], ack: str) -> list[str]:
        if self.busy:
            return [f"I'm still {self.task_name}. I'll tell you when that's done."]

        def run() -> None:
            try:
                message = work()
            except control.RunInProgress:
                message = "Another run is already going, probably the scheduled one. Try again when it finishes."
            except llm.PlanLimitReached:
                message = "I stopped because your plan's usage limit or API credit is reached. The rest waits for later."
            except Exception as e:
                log.exception("voice task: %s", name)
                message = f"Something went wrong while {name}: {e}"
            self.task_name = ""
            self.notify(message)

        self.task_name = name
        self.task = threading.Thread(target=run, name=f"voice: {name}", daemon=True)
        self.task.start()
        return [ack]

    def _runner(self):
        from ..pipeline import Runner                # imported late: it pulls in the browser
        history = History(self.cfg.paths.db)
        return Runner(self.cfg, history), history

    def _discover(self) -> str:
        runner, history = self._runner()
        try:
            ranked = runner.rank(runner.discover())
            runner.write_digest(ranked)
        finally:
            history.close()
        self.last_ranked = [(score, job) for score, job, _ in ranked]
        if not ranked:
            return "I didn't find any new jobs worth applying to this time."
        best = "; ".join(f"{j.company}, {j.title}, fit {s}" for s, j in self.last_ranked[:3])
        return (f"I found {_n(len(ranked), 'new job')} worth applying to. The best: {best}. "
                "Say apply now to start, or apply to one by name.")

    def _run(self, limit: int) -> str:
        from ..pipeline import within
        runner, history = self._runner()
        try:
            decisions = runner.run(apply=True, limit=limit, attended=False)
        finally:
            history.close()
        counts = Counter(d.action for d in decisions)
        if not decisions:
            if not within(self.s["policy"]["active_hours"]):
                hours = " to ".join(self.s["policy"]["active_hours"])
                return f"It's outside your active hours, {hours}, so I didn't apply to anything."
            return "There was nothing new to apply to."
        return (f"Done. I submitted {_n(counts['submit'], 'application')}, sent {counts['review']} to your review "
                f"queue, and skipped {counts['skip']}.")

    def _apply(self, action: dict) -> str:
        runner, history = self._runner()
        try:
            decision = runner.apply_url(action["url"])
        finally:
            history.close()
        why = (decision.reasons or ["no reason given"])[0]
        if decision.action == "submit":
            return f"Submitted your application to {action['company']}."
        if decision.action == "review":
            return f"{action['company']} is in your review queue: {why}."
        return f"I didn't apply to {action['company']}: {why}."

    def _launch_review(self) -> None:
        subprocess.Popen([sys.executable, "-m", "jobagent", "--home", str(self.cfg.paths.home), "review"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait(assistant: Assistant, timeout: float = 30) -> None:
    """For tests and the text chat: until the background task finishes."""
    start = time.time()
    while assistant.busy and time.time() - start < timeout:
        time.sleep(0.05)
