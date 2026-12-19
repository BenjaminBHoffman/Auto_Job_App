"""Live conversation: utterances, the handoff to the assistant, and the bridge through the real voice server."""

from __future__ import annotations

import http.client
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import numpy as np

from assistant.core.artifacts import Artifacts
from assistant.core.plugin import Reply
from assistant.core.remote import Devices
from assistant.voice.duplex import FRAME, DuplexBridge, Handoff, Utterances
from assistant.voice.engines import wav_bytes
from assistant.voice.persona import Persona, PersonaFile
from assistant.voice.server import VoiceServer, VoiceSettings
from assistant.voice.wsproto import BINARY, TEXT, WebSocket, connect, upgrade
from tests.helpers import TempDirTestCase
from tests.voice_fakes import FakeConversation

JARVIS = Persona("jarvis", PersonaFile(name="Jarvis", role_prompt="You are Jarvis, a calm British assistant."), None)


def tone(seconds: float, amplitude: float = 0.3) -> np.ndarray:
    t = np.arange(int(24_000 * seconds)) / 24_000
    return (amplitude * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


class UtteranceTests(unittest.TestCase):
    def test_speech_is_cut_at_a_short_silence_and_blips_are_ignored(self) -> None:
        heard: list[float] = []
        cutter = Utterances(lambda audio: heard.append(len(audio) / 24_000))
        cutter.feed(np.concatenate((tone(1.0), np.zeros(24_000, np.float32))))
        self.assertEqual(len(heard), 1)
        self.assertAlmostEqual(heard[0], 1.7, delta=0.1)
        cutter.feed(np.concatenate((tone(0.16), np.zeros(24_000, np.float32))))
        self.assertEqual(len(heard), 1, "a click isn't an utterance")
        cutter.feed(tone(15.5))
        self.assertEqual(len(heard), 2, "very long speech is cut at 15 seconds")


class HandoffTests(unittest.TestCase):
    def make(self, replies: list[Reply] | None) -> tuple[Handoff, list[Any], list[bytes]]:
        messages: list[Any] = []
        audio: list[bytes] = []
        handoff = Handoff(transcribe=lambda wav, kind: "find data jobs", act=lambda text: replies,
                          speak=lambda text: wav_bytes([0.25] * 2400, rate=24_000), send_json=messages.append,
                          send_audio=audio.append)
        return handoff, messages, audio

    def test_conversation_is_left_alone_and_actions_take_the_floor(self) -> None:
        handoff, messages, audio = self.make(None)
        handoff._consider(tone(1.0))
        self.assertEqual((messages, audio), ([], []))
        handoff, messages, audio = self.make([Reply("Found three. Saved them.")])
        handoff._consider(tone(1.0))
        self.assertEqual([m["type"] for m in messages], ["hold", "handoff", "resume"])
        self.assertEqual((messages[1]["heard"], messages[1]["voiced"]), ("find data jobs", True))
        self.assertEqual((len(audio), {len(frame) for frame in audio}), (4, {FRAME * 4}),
                         "two sentences, two frames each")
        self.assertFalse(handoff.holding.is_set())

    def test_a_question_keeps_the_floor_until_answered(self) -> None:
        handoff, messages, _ = self.make([Reply("Should I go ahead?", follow_up=True)])
        handoff._consider(tone(1.0))
        self.assertEqual([m["type"] for m in messages], ["hold", "handoff"])
        self.assertTrue(handoff.holding.is_set())


class FakeEngine:
    """PersonaPlex Edge's WebSocket protocol: offers a session, answers each frame, and says " hi" now and then."""

    def __enter__(self) -> FakeEngine:
        engine = self
        self.starts: list[dict[str, Any]] = []
        self.frames: list[np.ndarray] = []
        self.stopped = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                ws = upgrade(self)
                ws.send_json({"type": "ready_for_config", "session_id": "s1"})
                engine.starts.append(ws.receive_json())
                ws.send_json({"type": "loading_session"})
                ws.send_json({"type": "started", "sample_rate": 24_000, "frame_size": FRAME})
                while (message := ws.receive()) is not None:
                    kind, payload = message
                    if kind == BINARY:
                        engine.frames.append(np.frombuffer(payload, dtype="<f4").copy())
                        ws.send_bytes(np.full(FRAME, 0.5, dtype="<f4").tobytes())
                        if len(engine.frames) % 5 == 0:
                            ws.send_json({"type": "text", "delta": " hi"})
                    elif json.loads(payload).get("type") == "stop":
                        engine.stopped.set()
                        ws.send_json({"type": "summary", "value": {}})
                        ws.close()
                        return

            def log_message(self, format: str, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.server.server_address[1]}/api/stream"


class Window:
    """The window's side of /api/duplex, collecting what the Mac sends."""

    def __init__(self, ws: WebSocket) -> None:
        self.ws, self.messages, self.audio = ws, [], []
        self.changed = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        while (message := self.ws.receive()) is not None:
            with self.changed:
                if message[0] == TEXT:
                    self.messages.append(json.loads(message[1]))
                else:
                    self.audio.append(np.frombuffer(message[1], dtype="<f4"))
                self.changed.notify_all()

    def wait(self, kind: str, count: int = 1) -> dict[str, Any]:
        with self.changed:
            ok = self.changed.wait_for(lambda: sum(m["type"] == kind for m in self.messages) >= count, timeout=10)
        assert ok, f"no {kind!r} message; got {[m['type'] for m in self.messages]}"
        return [m for m in self.messages if m["type"] == kind][count - 1]

    def say(self, samples: np.ndarray) -> None:
        padded = np.concatenate((samples, np.zeros(-len(samples) % FRAME, np.float32)))
        for start in range(0, len(padded), FRAME):
            self.ws.send_bytes(padded[start : start + FRAME].astype("<f4").tobytes())


class BridgeTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.engine = self.enterContext(FakeEngine())
        self.heard = ["find data jobs", "yes"]
        self.acted: list[str] = []

        def act(text: str) -> list[Reply] | None:
            self.acted.append(text)
            if text == "find data jobs":
                return [Reply("I found three matches. Should I apply?", follow_up=True)]
            return [Reply("Applying now.")] if text == "yes" else None

        def duplex(browser: WebSocket, _device: Any) -> None:
            DuplexBridge(browser=browser, engine_url=self.engine_url, persona=JARVIS,
                         transcribe=lambda wav, kind: self.heard.pop(0), act=act,
                         speak=lambda text: wav_bytes([0.25] * 2400, rate=24_000)).run()

        self.engine_url = self.engine.url
        self.server = self.start(duplex)

    def start(self, duplex: Any) -> VoiceServer:
        server = VoiceServer(FakeConversation(), settings=VoiceSettings(port=0, persona="Jarvis"),
                             devices=Devices(self.tmp / "devices.json", self.tmp / "pairing.json"),
                             artifacts=Artifacts(self.tmp / "artifacts"), duplex=duplex)
        server.start()
        self.addCleanup(server.stop)
        return server

    def open(self, server: VoiceServer | None = None) -> Window:
        target = server or self.server
        ws = connect(f"ws://127.0.0.1:{target.port}/api/duplex", protocols=("assistant", target.token),
                     headers={"Origin": f"http://127.0.0.1:{target.port}"})
        self.assertEqual(ws.protocol, "assistant")
        return Window(ws)

    def wait_frames(self, count: int) -> list[np.ndarray]:
        deadline = time.monotonic() + 10
        while len(self.engine.frames) < count and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.engine.frames[:count]

    def test_a_conversation_hands_off_an_action_and_takes_the_floor_back(self) -> None:
        window = self.open()
        self.assertEqual(window.wait("loading")["persona"], "Jarvis")
        window.wait("started")
        self.assertEqual(self.engine.starts[0]["voice"], "NATM1")
        self.assertIn("Jarvis", self.engine.starts[0]["role_prompt"])
        window.say(np.concatenate((tone(1.0), np.zeros(int(24_000 * 0.9), np.float32))))
        window.wait("text")
        handoff = window.wait("handoff")
        self.assertEqual(handoff["heard"], "find data jobs")
        self.assertEqual(handoff["replies"][0]["say"], "I found three matches. Should I apply?")
        window.wait("hold")
        sent = len(self.wait_frames(25))
        with window.changed:
            heard_before = len(window.audio)
        window.say(tone(0.24))
        held = self.wait_frames(sent + 3)[sent:]
        self.assertTrue(all(not frame.any() for frame in held), "PersonaPlex hears silence while holding")
        time.sleep(0.3)
        with window.changed:
            self.assertEqual(len(window.audio), heard_before, "and isn't heard either")
        window.say(np.concatenate((tone(1.0), np.zeros(int(24_000 * 0.9), np.float32))))
        window.wait("resume")
        self.assertEqual(self.acted, ["find data jobs", "yes"])
        sent = len(self.engine.frames)
        window.say(tone(0.16))
        self.assertTrue(all(frame.any() for frame in self.wait_frames(sent + 2)[sent:]), "the floor is back")
        window.ws.send_json({"type": "stop"})
        self.assertTrue(self.engine.stopped.wait(5))
        window.wait("ended")

    def test_the_endpoint_checks_origin_token_and_upgrade(self) -> None:
        port = self.server.port

        def get(headers: dict[str, str], server: VoiceServer | None = None) -> int:
            connection = http.client.HTTPConnection("127.0.0.1", (server or self.server).port, timeout=5)
            connection.request("GET", "/api/duplex", headers={"Host": f"127.0.0.1:{port}", **headers})
            status = connection.getresponse().status
            connection.close()
            return status

        origin = {"Origin": f"http://127.0.0.1:{port}"}
        self.assertEqual(get({}), 403)
        self.assertEqual(get({**origin, "Sec-WebSocket-Protocol": "assistant, wrong"}), 401)
        self.assertEqual(get({**origin, "Sec-WebSocket-Protocol": f"assistant, {self.server.token}"}), 400)
        off = self.start(None)
        self.assertEqual(get({"Host": f"127.0.0.1:{off.port}"}, server=off), 404)

    def test_a_missing_engine_is_explained(self) -> None:
        self.engine_url = "ws://127.0.0.1:1/api/stream"
        window = self.open()
        self.assertIn("isn't running", window.wait("error")["message"])


if __name__ == "__main__":
    unittest.main()
