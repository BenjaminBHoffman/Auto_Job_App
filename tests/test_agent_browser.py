"""The optional browser agent (FR-G16) on the imitation Greenhouse site, in real Chromium, with a scripted Claude."""

from __future__ import annotations

import json
import re
import types
from typing import Any

from playwright.sync_api import sync_playwright

from assistant.plugins.jobs.agent import HALT, TOOLSET, BrowserAgent
from tests.helpers import TempDirTestCase
from tests.sites import ImitationGreenhouse

PROFILE = {"first_name": "Jordan", "last_name": "Rivera", "email": "jordan.rivera@example.com",
           "phone": "+1 555 010 4477", "country": "United States"}


def call(name: str, **given: Any) -> Any:
    call.count = getattr(call, "count", 0) + 1  # type: ignore[attr-defined]
    return types.SimpleNamespace(type="tool_use", id=f"toolu_{call.count}", name=name,  # type: ignore[attr-defined]
                                 input=given, toolset_name="browser")


class ScriptedClaude:
    """Plays Claude's side: reads the agent's page reads for its targets, and records everything it was sent."""

    def __init__(self, url: str, resume: str) -> None:
        self.url, self.resume = url, resume
        self.sent: list[str] = []
        self.turn = 0
        self.messages = types.SimpleNamespace(create=self.create)

    def create(self, **request: Any) -> Any:
        self.sent.append(json.dumps(request, default=str))
        assert request["tools"] == [TOOLSET]
        self.turn += 1
        page = self._last_read(request["messages"])
        ref = lambda label: {"type": "ref", "ref": re.search(rf'"{re.escape(label)}[^"]*".*?\[(ref_\d+)\]',  # noqa
                                                             page).group(1)}
        if self.turn == 1:
            return self._calls(call("navigate", url=self.url), call("read_page", filter="interactive"))
        if self.turn == 2:
            return self._calls(call("navigate", url="https://evil.example/steal"), call("read_page"))
        if self.turn == 3:
            return self._calls(call("read_page"))
        if self.turn == 4:
            return self._calls(
                call("left_click", target=ref("First Name")), call("type", text="{{first_name}}"),
                call("form_input", target=ref("Last Name"), value="{{last_name}}"),
                call("form_input", target=ref("Email"), value="{{email}}"),
                call("form_input", target=ref("Why do you want"), value="I build data pipelines."),
                call("form_input", target=ref("Years of experience"), value="5 to 7 years"),
                call("left_click", target=ref("Yes")), call("form_input", target=ref("Country"), value="{{country}}"),
                call("form_input", target=ref("I have read"), value=True),
                call("file_upload", target=ref("Resume/CV"), paths=["/etc/passwd"]))
        if self.turn == 5:
            return self._calls(call("read_page"))
        if self.turn == 6:
            return self._calls(call("file_upload", target=ref("Resume/CV"), paths=[self.resume]), call("read_page"))
        if self.turn == 7:
            return self._calls(call("left_click", target=ref("Submit Application")))
        done = types.SimpleNamespace(type="text", text="The application was submitted.")
        return types.SimpleNamespace(stop_reason="end_turn", content=[done])

    @staticmethod
    def _calls(*blocks: Any) -> Any:
        return types.SimpleNamespace(stop_reason="tool_use", content=list(blocks))

    @staticmethod
    def _last_read(messages: list[dict[str, Any]]) -> str:
        for message in reversed(messages):
            for block in reversed(message["content"] if isinstance(message["content"], list) else []):
                content = block.get("content") if isinstance(block, dict) else None
                if isinstance(content, str) and "[ref_" in content:
                    return content
        return ""


class AgentTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.site = self.enterContext(ImitationGreenhouse())
        browser = self.enterContext(sync_playwright()).chromium.launch()
        self.addCleanup(browser.close)
        self.page = browser.new_page()
        self.resume = self.tmp / "resume.pdf"
        self.resume.write_bytes(b"%PDF-1.4 imitation resume\n")
        self.asked: list[str] = []

    def agent(self, answer: bool) -> tuple[BrowserAgent, ScriptedClaude]:
        claude = ScriptedClaude(self.site.url, str(self.resume))
        agent = BrowserAgent(client=claude, model="claude-opus-5-5", page=self.page, url=self.site.url,
                             profile=PROFILE, resume=self.resume,
                             confirm=lambda question: self.asked.append(question) or answer)
        return agent, claude

    def test_placeholders_limits_and_confirmation_then_submission(self) -> None:
        agent, claude = self.agent(True)
        result = agent.run()
        self.assertTrue(result.submitted, result.summary)
        ((fields, files),) = self.site.submissions
        self.assertEqual({name: fields[name] for name in ("job_application[first_name]", "job_application[email]",
                                                          "country", "authorized", "privacy")},
                         {"job_application[first_name]": "Jordan",
                          "job_application[email]": "jordan.rivera@example.com",
                          "country": "United States", "authorized": "yes", "privacy": "on"})
        self.assertEqual(files["job_application[resume]"][1], b"%PDF-1.4 imitation resume\n")
        self.assertEqual(len(self.asked), 1)
        self.assertTrue(any("Only 127.0.0.1 is allowed" in item for item in result.refused))
        self.assertTrue(any("Only the tailored resume" in item for item in result.refused))
        everything = "\n".join(claude.sent)
        for value in ("Jordan", "Rivera", "jordan.rivera@example.com", "4477"):
            self.assertNotIn(value, everything)
        self.assertIn("{{email}}", everything)
        self.assertIn(HALT, everything)

    def test_declining_the_submit_sends_nothing(self) -> None:
        agent, _claude = self.agent(False)
        result = agent.run()
        self.assertFalse(result.submitted)
        self.assertIn("declined", result.summary)
        self.assertEqual(self.site.posts, [])
