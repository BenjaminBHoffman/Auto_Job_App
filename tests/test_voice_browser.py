"""The voice window in real Chromium with fake media devices (NFR-9.2; acceptance: the voice window).

Under pytest these tests are marked ``browser`` (see conftest.py). The microphone is a WAV file fed through
Chromium's ``--use-file-for-fake-audio-capture``. Its "speech" is synthetic but speech-like: a voiced tone whose
loudness rises and falls about 4.5 times a second, with dips between syllables, because Chromium's default fake beep
is too short to count as talking. The page's Content-Security-Policy stays on, so waiting is done by polling
``page.evaluate`` from Python: Playwright's own in-page polling would need ``unsafe-eval``.
"""

from __future__ import annotations

import math
import time
import wave
from array import array
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

from assistant.core.artifacts import Artifacts
from assistant.core.plugin import Reply
from assistant.core.remote import Devices
from assistant.voice.server import VoiceServer, VoiceSettings
from tests.helpers import TempDirTestCase
from tests.voice_fakes import FakeConversation, FakeSpeaker, FakeTranscriber, FakeWake

RATE = 48_000
RECORD_STATES = """
window.__states = [];
document.addEventListener("DOMContentLoaded", () => {
  const record = () => window.__states.push([document.body.dataset.state, performance.now()]);
  record();
  new MutationObserver(record).observe(document.body, { attributes: true, attributeFilter: ["data-state"] });
});
"""
SPOKE_THEN_LISTENED = """() => {
  const states = window.__states.map((entry) => entry[0]);
  const spoke = states.indexOf("speaking");
  return spoke >= 0 && states.slice(spoke + 1).includes("listening");
}"""


def write_mic(path: Path, pattern: list[tuple[str, float]]) -> Path:
    """A 48 kHz WAV for the fake microphone, from ("silence" | "speech" | "clicks", seconds) parts."""
    samples = array("h")
    click_every = int(1.6 * RATE)
    for kind, seconds in pattern:
        for index in range(int(seconds * RATE)):
            t = index / RATE
            if kind == "speech":
                envelope = 0.05 + 0.95 * abs(math.sin(math.pi * 4.5 * t)) ** 1.5
                value = 0.22 * envelope * sum(math.sin(2 * math.pi * 140 * h * t) / h for h in range(1, 7))
            elif kind == "clicks":
                value = 0.6 * math.sin(2 * math.pi * 1000 * t) if index % click_every < int(0.03 * RATE) else 0.0
            else:
                value = 0.0
            samples.append(int(max(-1.0, min(1.0, value)) * 32767))
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(samples.tobytes())
    return path


def states(page: Page) -> list[str]:
    """The window's states in order, with repeats collapsed."""
    seen: list[str] = []
    for state, _ in page.evaluate("window.__states"):
        if not seen or seen[-1] != state:
            seen.append(state)
    return seen


class WindowTestCase(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.conversation = FakeConversation()
        self.transcriber, self.speaker, self.wake = FakeTranscriber(), FakeSpeaker(0.3), FakeWake()
        self.server = VoiceServer(
            self.conversation, settings=VoiceSettings(port=0, hands_free=True, follow_up_seconds=3),
            devices=Devices(self.tmp / "devices.json", self.tmp / "pairing.json"),
            artifacts=Artifacts(self.tmp / "artifacts"), transcriber=self.transcriber, speaker=self.speaker,
            wake=self.wake,
        )
        self.server.start()
        self.addCleanup(self.server.stop)

    def open(self, mic: Path | None = None) -> Page:
        args = ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                "--autoplay-policy=no-user-gesture-required"]
        if mic is not None:
            args.append(f"--use-file-for-fake-audio-capture={mic}")
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(args=args)
        self.addCleanup(browser.close)
        page = browser.new_page()
        page.add_init_script(RECORD_STATES)
        page.goto(f"http://127.0.0.1:{self.server.port}/")
        self.wait(page, "document.body.dataset.state === 'idle'")
        return page

    def type(self, page: Page, text: str) -> None:
        page.fill("#typed", text)
        page.press("#typed", "Enter")

    def wait(self, page: Page, expression: str, seconds: float = 15) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if page.evaluate(expression):
                return
            page.wait_for_timeout(50)
        self.fail(f"Waited {seconds:g} s for {expression!r}; the window went through {states(page)}")


class RenderingTests(WindowTestCase):
    def test_screen_text_renders_lists_bold_and_safe_links_but_never_markup(self) -> None:
        self.conversation.script["show me"] = [Reply("Here it is.", (
            "Plain <script>window.hacked = 1</script> and **bold**\n- [report](/artifacts/2026-12-13-notes.md)\n"
            "- [bad](javascript:window.hacked=2)\n- https://example.com/page."
        ))]
        page = self.open()
        self.type(page, "show me")
        page.wait_for_selector(".transcript .assistant .show")
        found = page.evaluate("""() => {
          const show = document.querySelector(".transcript .assistant .show");
          return { scripts: show.querySelectorAll("script").length, hacked: window.hacked === undefined,
                   bold: show.querySelector("strong").textContent, items: show.querySelectorAll("li").length,
                   links: [...show.querySelectorAll("a")].map((a) => a.getAttribute("href")), text: show.textContent };
        }""")
        self.assertEqual((found["scripts"], found["hacked"], found["bold"], found["items"]), (0, True, "bold", 3))
        self.assertEqual(found["links"], ["/artifacts/2026-12-13-notes.md", "https://example.com/page"])
        self.assertIn("<script>window.hacked = 1</script>", found["text"])
        self.assertIn("[bad](javascript:window.hacked=2)", found["text"])


class SpeakingTests(WindowTestCase):
    def test_the_natural_voice_is_asked_for_one_sentence_at_a_time_with_the_next_fetched_early(self) -> None:
        self.conversation.script["read"] = [Reply("First sentence. Second one! Third, and last?")]
        self.speaker.seconds = 0.6
        page = self.open()
        self.type(page, "read")
        self.wait(page, "window.__states.some((entry) => entry[0] === 'speaking')")
        self.wait(page, "document.body.dataset.state === 'idle'")
        asked = [text for text, _ in self.speaker.calls]
        self.assertEqual(asked, ["First sentence.", "Second one!", "Third, and last?"])
        self.assertLess(self.speaker.calls[1][1] - self.speaker.calls[0][1], 0.5)

    def test_after_a_spoken_question_it_listens_again_but_not_after_a_typed_one(self) -> None:
        self.conversation.script["typed question"] = [Reply("Should I?", follow_up=True)]
        self.conversation.script["submit them"] = [Reply("Submit 3 applications. Should I go ahead?", follow_up=True)]
        self.transcriber.text = "submit them"
        page = self.open(write_mic(self.tmp / "mic.wav", [("silence", 0.8), ("speech", 1.5), ("silence", 3.0)]))
        self.type(page, "typed question")
        self.wait(page, "window.__states.some((entry) => entry[0] === 'speaking')")
        self.wait(page, "document.body.dataset.state === 'idle'")
        self.assertNotIn("listening", states(page))
        page.evaluate("window.__states.length = 0")
        page.click("#dial")
        self.wait(page, "window.__states.filter((entry) => entry[0] === 'listening').length >= 2", seconds=20)
        self.assertEqual(states(page)[:4], ["listening", "thinking", "speaking", "listening"])
        self.assertTrue(self.transcriber.calls[0][1].startswith("audio/"))


class BargeInTests(WindowTestCase):
    def test_talking_over_a_reply_stops_it_and_listens(self) -> None:
        self.conversation.script["tell me a story"] = [Reply("Once upon a time. There was a long reply. It went on.")]
        self.transcriber.text = "tell me a story"
        self.speaker.seconds = 4.0
        page = self.open(write_mic(self.tmp / "mic.wav", [("silence", 1.0), ("speech", 2.0), ("silence", 2.0)]))
        page.click("#dial")
        self.wait(page, SPOKE_THEN_LISTENED, seconds=25)
        timeline = page.evaluate("window.__states")
        spoke = next(at for state, at in timeline if state == "speaking")
        listened = next(at for state, at in timeline if state == "listening" and at > spoke)
        self.assertLess(listened - spoke, 9000, "the whole reply would take 12 s; it should be cut short")
        self.assertTrue(page.evaluate("document.getElementById('voice').paused"))

    def test_clicks_and_short_sounds_do_not_interrupt(self) -> None:
        self.conversation.script["hello"] = [Reply("Hello. This reply should finish. Nothing stops it.")]
        self.transcriber.text = "hello"
        self.speaker.seconds = 1.5
        page = self.open(write_mic(self.tmp / "clicks.wav", [("clicks", 9.6)]))
        page.click("#dial")
        self.wait(page, "window.__states.some((entry) => entry[0] === 'speaking')", seconds=20)
        self.wait(page, "document.body.dataset.state === 'idle'", seconds=20)
        sequence = states(page)
        self.assertEqual(sequence[sequence.index("speaking") + 1], "idle")
        self.assertEqual(len(self.speaker.calls), 3)


class HandsFreeTests(WindowTestCase):
    def test_the_wake_word_starts_listening(self) -> None:
        page = self.open(write_mic(self.tmp / "quiet.wav", [("silence", 3.0)]))
        page.check("#handsfree")
        self.wait(page, "window.__states.some((entry) => entry[0] === 'listening')")
        self.assertGreaterEqual(len(self.wake.calls), 2)
        self.assertEqual(len({session for session, _ in self.wake.calls}), 1)
        self.assertTrue(all(size == 16_000 for _, size in self.wake.calls))
        self.assertEqual(page.evaluate("document.body.dataset.mic"), "on")


class FailureMessageTests(WindowTestCase):
    def test_a_failed_recording_shows_the_macs_reason_not_a_connection_problem(self) -> None:
        def failing(audio: bytes, content_type: str) -> str:
            raise RuntimeError("There is no Stream(gpu, 0) in current thread.")

        self.transcriber.transcribe = failing  # type: ignore[method-assign]
        page = self.open(write_mic(self.tmp / "mic.wav", [("silence", 0.8), ("speech", 1.5), ("silence", 3.0)]))
        with self.assertLogs("assistant.voice.server", level="ERROR"):
            page.click("#dial")
            self.wait(page, "document.body.innerText.includes('Speech recognition failed')", seconds=20)
        text = page.inner_text("body")
        self.assertIn("(RuntimeError: There is no Stream(gpu, 0) in current thread.)", text)
        self.assertNotIn("reach the Mac", text)
