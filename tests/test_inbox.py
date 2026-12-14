"""Inbox updates and applications found in confirmations (FR-G13, FR-G12, NFR-1.1)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from assistant.core.actionlog import ActionLog
from assistant.core.llm import LLM, Completion, ModelUnavailable, Request
from assistant.core.modelref import ModelRef
from assistant.core.notify import Notifier
from assistant.core.services import start
from assistant.plugins.jobs import inbox
from assistant.plugins.jobs.accounts import Accounts
from assistant.plugins.jobs.codes import Message
from assistant.plugins.jobs.config import JobsPaths, init_jobs
from assistant.plugins.jobs.history import History
from assistant.plugins.jobs.latex_tailor import Contact
from assistant.plugins.jobs.plugin import JobsPlugin
from tests.fixtures import PROFILE, RESUME
from tests.helpers import TempDirTestCase, make_home

WHO = Contact(name="Jordan Rivera", email="jordan.rivera@example.com", phone="+1 (555) 010-4477")
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)


def mail(subject: str, body: str, sender: str = "recruiting@acme.example", minutes: int = 0) -> Message:
    return Message(sender, subject, body, NOW + timedelta(minutes=minutes))


@dataclass
class Classifier:
    """Answers with the kinds given, in order, for each numbered email it's shown; records what it saw."""

    kinds: list[dict[str, str]]
    seen: list[str] = field(default_factory=list)
    down: bool = False
    sees_schema: bool = True

    def complete(self, ref: ModelRef, request: Request) -> Completion:
        if self.down:
            raise ModelUnavailable("down")
        prompt = request.messages[0].content
        self.seen.append(prompt)
        count = len(re.findall(r"^Email \d+:", prompt, re.MULTILINE))
        items = [{"number": n, **self.kinds.pop(0)} for n in range(1, count + 1)]
        return Completion(json.dumps({"emails": items}))


def kind(kind: str, company: str = "Acme", title: str = "Data Engineer", detail: str = "") -> dict[str, str]:
    return {"kind": kind, "company": company, "title": title, "detail": detail}


class PreparationTests(TempDirTestCase):
    def test_only_application_emails_pass_and_the_owner_becomes_stand_ins(self) -> None:
        kept = inbox.relevant([mail("Your application to Acme", "Thanks for applying."),
                               mail("Weekly deals", "Save 20% this week."),
                               mail("Interview invitation", "Can you meet Tuesday?")])
        self.assertEqual([m.subject for m in kept], ["Your application to Acme", "Interview invitation"])
        text = inbox.prepare(mail("Next steps for Jordan", "Hi Jordan Rivera, call +1 555-010-4477 or write to "
                                  "jordan.rivera@example.com. Code 482913. https://x.example/a?token=abc123",
                                  sender="Acme Talent <talent@greenhouse-mail.io>"), WHO)
        for secret in ("Jordan", "Rivera", "4477", "jordan.rivera@example.com", "482913", "abc123", "Acme Talent"):
            self.assertNotIn(secret, text)
        self.assertIn("From: greenhouse-mail.io", text)
        self.assertIn("[NAME]", text)
        self.assertIn("[PHONE]", text)


class ApplyTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.log = ActionLog(self.tmp / "actions.jsonl")
        self.history = History(self.tmp / "agent.db", log=self.log)
        self.history.record(company="Acme", title="Data Engineer", status="submitted", adapter="greenhouse")

    def run_inbox(self, messages: list[Message], kinds: list[dict[str, str]]) -> list[inbox.Update]:
        results = inbox.classify(LLM({"local": Classifier(kinds)}), "local/m", messages, WHO)
        return inbox.apply(self.history, self.log, results)

    def test_statuses_move_forward_once_per_email(self) -> None:
        interview = mail("Interview", "Let's schedule an interview next week.")
        updates = self.run_inbox([interview], [kind("interview", detail="Pick a time by Friday")])
        self.assertEqual([(u.kind, u.urgent, u.say()) for u in updates],
                         [("interview", True, "Acme wants to interview you for Data Engineer. Pick a time by Friday")])
        self.assertEqual(self.history.get("acme:data-engineer").status, "interview")
        self.assertEqual(self.run_inbox([interview], [kind("interview")]), [])
        late = mail("Application received", "We received your application.", minutes=5)
        self.run_inbox([late], [kind("applied")])
        self.assertEqual(self.history.get("acme:data-engineer").status, "interview")
        self.run_inbox([mail("Update", "Unfortunately we're not moving forward.", minutes=9)],
                       [kind("rejection", title="")])
        self.assertEqual(self.history.get("acme:data-engineer").status, "rejected")
        self.assertIn("jobs.inbox.interview", [f"{r.plugin}.{r.action}" for r in self.log.read()])

    def test_a_confirmation_from_elsewhere_is_recorded_and_other_mail_is_set_aside(self) -> None:
        updates = self.run_inbox([mail("Thank you for applying", "We received your application for Analyst."),
                                  mail("Thank you for your interest", "Our newsletter.", minutes=1)],
                                 [kind("applied", company="Globex", title="Analyst"), kind("other", company="")])
        self.assertEqual([u.kind for u in updates], ["applied"])
        self.assertTrue(self.history.already_handled(company="Globex", title="Analyst"))
        self.assertEqual(self.history.get("globex:analyst").adapter, "elsewhere")

    def test_emails_no_model_could_read_are_tried_again(self) -> None:
        message = mail("Interview", "Interview next week?")
        with self.assertLogs("assistant.core.llm", level="WARNING"):
            down = inbox.classify(LLM({"local": Classifier([], down=True)}), "local/m", [message], WHO)
        self.assertEqual(down, [])
        self.assertFalse(self.history.has_event(inbox.message_ref(message)))


class WatchTests(TempDirTestCase):
    def test_the_watcher_gets_urgent_news_at_once_and_the_rest_for_the_brief(self) -> None:
        home = make_home(self.tmp, "plugins: [jobs]\nbrain:\n  model: local/qwen4\nnotify:\n  desktop: false\n")
        paths = JobsPaths(home.root)
        init_jobs(paths)
        paths.profile.write_text(PROFILE)
        paths.master_tex.write_text(RESUME)
        paths.settings.write_text("sources:\n  email_alerts:\n    imap_host: imap.example.com\n"
                                  "    user: jordan.rivera@example.com\n")
        classifier = Classifier([kind("offer", detail="Reply by Monday"), kind("rejection", company="Initech")])
        services = start(home, backends={"local": classifier}, builtin={"jobs": JobsPlugin},
                         notifier=Notifier(desktop=False))
        plugin = services.plugins[0]
        assert isinstance(plugin, JobsPlugin)

        class Keychain:
            def get_password(self, service: str, username: str) -> str | None:
                return "app-password" if service == "jobagent:imap" else None

            def set_password(self, *args: Any) -> None:
                return None

        plugin.accounts = Accounts(Keychain())
        asked: list[dict[str, Any]] = []
        plugin.read_inbox = lambda **options: asked.append(options) or [
            mail("Your offer from Acme", "We're delighted to extend a job offer."),
            mail("Your application", "Unfortunately, we regret to say no.", minutes=2)]
        events = plugin.watch(NOW - timedelta(hours=1))
        self.assertEqual([(e.level, e.say) for e in events],
                         [("notify", "Acme made you an offer for Data Engineer. Reply by Monday"),
                          ("info", "Initech passed on Data Engineer.")])
        self.assertEqual((asked[0]["mailbox"], asked[0]["password"]), ("INBOX", "app-password"))
        self.assertEqual(plugin.watch(NOW - timedelta(hours=1)), [])
        self.assertNotIn("Jordan", "\n".join(classifier.seen))
        self.assertTrue(any(c.name == "IMAP password" and c.ok for c in plugin.doctor()))
