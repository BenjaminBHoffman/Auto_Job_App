"""Live conversation in the real window (Chromium, fake microphone): worklets, the token, words, and stopping."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright

from assistant.core.artifacts import Artifacts
from assistant.core.remote import Devices
from assistant.voice.duplex import FRAME, DuplexBridge
from assistant.voice.server import VoiceServer, VoiceSettings
from assistant.voice.wsproto import WebSocket
from tests.helpers import TempDirTestCase
from tests.test_duplex import JARVIS, FakeEngine
from tests.test_voice_browser import write_mic
from tests.voice_fakes import FakeConversation


class ConverseTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.engine = self.enterContext(FakeEngine())

        def duplex(browser: WebSocket, _device: Any) -> None:
            DuplexBridge(browser=browser, engine_url=self.engine.url, persona=JARVIS,
                         transcribe=lambda wav, kind: "", act=lambda text: None, speak=None).run()

        self.server = VoiceServer(FakeConversation(), settings=VoiceSettings(port=0, persona="Jarvis"),
                                  devices=Devices(self.tmp / "devices.json", self.tmp / "pairing.json"),
                                  artifacts=Artifacts(self.tmp / "artifacts"), duplex=duplex)
        self.server.start()
        self.addCleanup(self.server.stop)

    def open(self, mic: Path) -> Page:
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(args=[
            "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            "--autoplay-policy=no-user-gesture-required", f"--use-file-for-fake-audio-capture={mic}"])
        self.addCleanup(browser.close)
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{self.server.port}/")
        return page

    def until(self, check: Any, what: str, seconds: float = 20) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(0.05)
        self.fail(f"Waited {seconds:g} s for {what}")

    def test_converse_streams_the_microphone_and_shows_the_words(self) -> None:
        page = self.open(write_mic(self.tmp / "mic.wav", [("speech", 2.0), ("silence", 6.0)]))
        self.assertTrue(page.is_visible("#converselabel"))
        page.check("#converse")
        self.until(lambda: len(self.engine.frames) >= 12, "microphone frames at the engine")
        self.assertEqual(self.engine.starts[0]["voice"], "NATM1")
        self.assertEqual({len(frame) for frame in self.engine.frames}, {FRAME})
        self.until(lambda: "hi" in page.inner_text("#transcript"), "PersonaPlex's words in the transcript")
        page.uncheck("#converse")
        self.assertTrue(self.engine.stopped.wait(10), "unticking Converse stops the engine")
        self.until(lambda: page.evaluate("document.body.dataset.state") == "idle", "the window going idle")
