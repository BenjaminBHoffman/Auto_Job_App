"""The voice window's server: only this Mac's pages with the launch token get in, and the page works end to end."""
from __future__ import annotations

import contextlib
import http.client
import json
import threading

import pytest

from jobagent import llm
from jobagent.voice.assistant import Assistant
from jobagent.voice.server import VoiceServer


class FakeTranscriber:
    def __init__(self, text="what needs my attention"):
        self.text, self.heard = text, []

    @staticmethod
    def installed():
        return True

    loaded = True

    def transcribe(self, audio: bytes, kind: str = "") -> str:
        self.heard.append(len(audio))
        self.kinds = getattr(self, "kinds", []) + [kind]
        return self.text


@contextlib.contextmanager
def running(cfg, monkeypatch):
    monkeypatch.setattr(llm, "structured", lambda *a, **k: None)
    srv = VoiceServer(cfg, Assistant(cfg), FakeTranscriber(), port=0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


def call(srv, method, path, body=None, host=None, token=True, origin=None, kind="application/json"):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{srv.port}", "Content-Type": kind}
    if token:
        headers["X-Jobagent-Token"] = srv.token
    if origin:
        headers["Origin"] = origin
    data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
    conn.request(method, path, body=data, headers=headers)
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    try:
        return response.status, json.loads(raw)
    except ValueError:
        return response.status, raw.decode()


def test_only_this_page_can_talk_to_it(cfg, monkeypatch):
    with running(cfg, monkeypatch) as server:
        _only_this_page(server)


def _only_this_page(server):
    assert call(server, "GET", "/", host="evil.example:80")[0] == 403              # DNS rebinding
    assert call(server, "POST", "/api/say", {"text": "help"}, token=False)[0] == 403
    assert call(server, "POST", "/api/say", {"text": "help"}, origin="https://evil.example")[0] == 403
    status, page = call(server, "GET", "/", token=False)
    assert status == 200 and server.token in page
    status, data = call(server, "POST", "/api/say", {"text": "help"}, origin=f"http://127.0.0.1:{server.port}")
    assert status == 200 and data["replies"][0].startswith("You can ask")


def test_speech_goes_in_and_finished_work_comes_back(cfg, monkeypatch):
    with running(cfg, monkeypatch) as server:
        _speech_round_trip(server)


def _speech_round_trip(server):
    status, data = call(server, "POST", "/api/audio", b"\x1aE\xdf\xa3 fake webm", kind="audio/webm")
    assert status == 200 and data["heard"] == "what needs my attention"
    assert data["replies"] == ["Your review queue is empty."]
    server.push("I found 3 new jobs worth applying to.")
    status, data = call(server, "GET", "/api/events?after=0")
    assert [e["text"] for e in data["events"]] == ["I found 3 new jobs worth applying to."]
    assert call(server, "GET", "/api/events?after=1")[1]["events"] == []
    assert call(server, "GET", "/health", token=False)[1] == {"app": "jobagent-voice"}


@pytest.mark.browser
def test_the_window_talks_and_listens(cfg, monkeypatch):
    with running(cfg, monkeypatch) as server:
        _window(server)


def _window(server):
    from playwright.sync_api import expect, sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        page = browser.new_page()
        page.goto(server.url)
        expect(page.locator(".msg.agent").first).to_contain_text("Click the microphone")

        page.fill("#text", "help")
        page.press("#text", "Enter")
        expect(page.locator(".msg.agent").last).to_contain_text("You can ask what needs your attention")

        page.click("#mic")                                         # the fake microphone plays a tone
        expect(page.locator("#mode")).to_have_text("Listening…")
        page.wait_for_timeout(1200)
        page.click("#mic")
        expect(page.locator(".msg.you").last).to_have_text("what needs my attention")
        expect(page.locator(".msg.agent").last).to_have_text("Your review queue is empty.")
        assert server.transcriber.heard and server.transcriber.heard[0] > 0    # real recorded audio arrived

        server.push("Done searching: 2 new jobs.")
        expect(page.locator(".msg.agent").last).to_have_text("Done searching: 2 new jobs.", timeout=6000)
        browser.close()
