"""Live, back-and-forth conversation: the bridge to PersonaPlex, and the handoff to the assistant for actions.

The window streams the owner's microphone (24 kHz, 80 ms frames) over ``/api/duplex``; the bridge relays it to the
local PersonaPlex engine (``assistant duplex serve``) and relays the engine's speech and words back. Conversation is
the engine's: it listens while it talks, so the owner can interrupt it, or it them, naturally.

Actions go through the handoff. A copy of the owner's audio is cut into utterances by loudness; each one is
transcribed on the Mac and given to the assistant, which replies only when it's an action (an instant command, a
brain choice of an action, or an answer to a confirmation in progress). Then the bridge takes the floor: PersonaPlex
hears silence and isn't heard, the assistant's replies are spoken and shown, and the floor goes back once nothing
is waiting for the owner's answer.

Guarantees: audio never leaves the Mac; the handoff runs utterances in order on one thread; a failing transcription
or action is logged and the conversation continues.
"""

from __future__ import annotations

import io
import json
import logging
import re
import threading
import wave
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np

from ..core.plugin import Reply
from . import wsproto
from .engines import wav_bytes
from .persona import Persona

log = logging.getLogger(__name__)
RATE = 24_000
FRAME = 1920
SPEECH_RMS = 0.02
END_SILENCE = 0.7
MIN_UTTERANCE = 0.35
MAX_UTTERANCE = 15.0
SEED = 299_792_458


class Utterances:
    """Cuts a stream of 24 kHz samples into utterances: loud enough to be speech, ended by a short silence."""

    def __init__(self, emit: Callable[[np.ndarray], None], *, rate: int = RATE, threshold: float = SPEECH_RMS,
                 end: float = END_SILENCE, minimum: float = MIN_UTTERANCE, maximum: float = MAX_UTTERANCE) -> None:
        self.emit, self.rate, self.threshold = emit, rate, threshold
        self.end, self.minimum, self.maximum = end, minimum, maximum
        self._pending = np.empty(0, dtype=np.float32)
        self._speech: list[np.ndarray] = []
        self._quiet = 0.0
        self._spoken = 0.0

    def feed(self, samples: np.ndarray) -> None:
        self._pending = np.concatenate((self._pending, np.asarray(samples, dtype=np.float32)))
        size = int(self.rate * 0.08)
        while len(self._pending) >= size:
            frame, self._pending = self._pending[:size], self._pending[size:]
            loud = float(np.sqrt(np.mean(np.square(frame)))) >= self.threshold
            if loud:
                self._speech.append(frame)
                self._spoken += 0.08
                self._quiet = 0.0
            elif self._speech:
                self._speech.append(frame)
                self._quiet += 0.08
            if self._speech and (self._quiet >= self.end or len(self._speech) * 0.08 >= self.maximum):
                spoken, audio = self._spoken, np.concatenate(self._speech)
                self._speech, self._quiet, self._spoken = [], 0.0, 0.0
                if spoken >= self.minimum:
                    self.emit(audio)


class Handoff:
    def __init__(self, *, transcribe: Callable[[bytes, str], str] | None, act: Callable[[str], list[Reply] | None],
                 speak: Callable[[str], bytes | None] | None, send_json: Callable[[dict[str, Any]], None],
                 send_audio: Callable[[bytes], None]) -> None:
        self.transcribe, self.act, self.speak = transcribe, act, speak
        self.send_json, self.send_audio = send_json, send_audio
        self.holding = threading.Event()
        self._jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix="handoff")

    def utterance(self, samples: np.ndarray) -> None:
        if self.transcribe is not None:
            self._jobs.submit(self._consider, samples)

    def close(self) -> None:
        self._jobs.shutdown(wait=False, cancel_futures=True)

    def _consider(self, samples: np.ndarray) -> None:
        try:
            assert self.transcribe is not None
            heard = self.transcribe(wav_bytes(_resample(samples, RATE, 16_000).tolist(), rate=16_000), "audio/wav")
            replies = self.act(heard) if heard.strip() else None
        except Exception:
            log.exception("The handoff couldn't hear or act on an utterance")
            return
        if replies is None:
            return
        self.holding.set()
        self.send_json({"type": "hold"})
        voiced = self.speak is not None
        self.send_json({"type": "handoff", "heard": heard, "voiced": voiced,
                        "replies": [{"say": r.say, "show": r.show, "follow_up": r.follow_up} for r in replies]})
        for reply in replies:
            for sentence in _sentences(reply.say) if voiced else []:
                audio = self.speak(sentence) if self.speak is not None else None
                for frame in _frames(audio) if audio else []:
                    self.send_audio(frame)
        if not (replies and replies[-1].follow_up):
            self.holding.clear()
            self.send_json({"type": "resume"})


class DuplexBridge:
    def __init__(self, *, browser: wsproto.WebSocket, engine_url: str, persona: Persona,
                 transcribe: Callable[[bytes, str], str] | None, act: Callable[[str], list[Reply] | None],
                 speak: Callable[[str], bytes | None] | None,
                 connect: Callable[..., wsproto.WebSocket] = wsproto.connect) -> None:
        self.browser, self.engine_url, self.persona, self.connect = browser, engine_url, persona, connect
        self.handoff = Handoff(transcribe=transcribe, act=act, speak=speak, send_json=browser.send_json,
                               send_audio=browser.send_bytes)

    def run(self) -> None:
        try:
            engine = self.connect(self.engine_url, timeout=10)
        except (OSError, wsproto.WebSocketError):
            self.browser.send_json({"type": "error", "message": "The conversation engine isn't running; start it "
                                                                "with `assistant duplex serve`."})
            self.browser.close()
            return
        try:
            hello = engine.receive_json()
            if hello.get("type") != "ready_for_config":
                raise wsproto.WebSocketError(str(hello.get("message") or "The engine didn't offer a session."))
            engine.send_json({"type": "start", "voice": self.persona.engine_voice,
                              "role_prompt": self.persona.settings.role_prompt, "seed": SEED})
            self.browser.send_json({"type": "loading", "persona": self.persona.name})
            if self.handoff.transcribe is None:
                self.browser.send_json({"type": "notice", "message": "Actions by voice need speech recognition on "
                                                                     "the Mac; run `assistant doctor`."})
            pump = threading.Thread(target=self._engine_to_browser, args=(engine,), name="duplex-pump", daemon=True)
            pump.start()
            self._browser_to_engine(engine)
            pump.join(timeout=5)
        except (wsproto.WebSocketError, OSError, ValueError) as exc:
            self.browser.send_json({"type": "error", "message": f"The conversation stopped: {exc}"})
        finally:
            self.handoff.close()
            engine.close()
            self.browser.close()

    def _browser_to_engine(self, engine: wsproto.WebSocket) -> None:
        utterances = Utterances(self.handoff.utterance)
        while (message := self.browser.receive()) is not None:
            kind, payload = message
            if kind == wsproto.BINARY:
                samples = np.frombuffer(payload[: len(payload) // 4 * 4], dtype="<f4")
                utterances.feed(samples)
                engine.send_bytes(np.zeros_like(samples).tobytes() if self.handoff.holding.is_set() else payload)
            elif json.loads(payload or b"{}").get("type") == "stop":
                break
        if not engine.closed:
            engine.send_json({"type": "stop"})

    def _engine_to_browser(self, engine: wsproto.WebSocket) -> None:
        while (message := engine.receive()) is not None:
            kind, payload = message
            holding = self.handoff.holding.is_set()
            if kind == wsproto.BINARY:
                if not holding:
                    self.browser.send_bytes(payload)
                continue
            data = json.loads(payload)
            if data.get("type") == "started":
                self.browser.send_json({"type": "started", "sample_rate": data.get("sample_rate", RATE),
                                        "frame_size": data.get("frame_size", FRAME)})
            elif data.get("type") == "text" and not holding:
                self.browser.send_json({"type": "text", "delta": str(data.get("delta", ""))})
            elif data.get("type") == "error":
                self.browser.send_json({"type": "error", "message": f"The conversation engine: {data.get('message')}"})
            elif data.get("type") == "summary":
                break
        self.browser.send_json({"type": "ended"}) if not self.browser.closed else None
        self.browser.close()


def _resample(samples: np.ndarray, source: int, target: int) -> np.ndarray:
    if source == target or not len(samples):
        return np.asarray(samples, dtype=np.float32)
    positions = np.arange(int(len(samples) * target / source)) * (source / target)
    return np.interp(positions, np.arange(len(samples)), samples).astype(np.float32)


def _frames(wav: bytes) -> list[bytes]:
    """A WAV file as float32 frames of 80 ms at 24 kHz, the engine's own format."""
    with wave.open(io.BytesIO(wav)) as reader:
        rate, width, channels = reader.getframerate(), reader.getsampwidth(), reader.getnchannels()
        raw = reader.readframes(reader.getnframes())
    if width != 2:
        return []
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    samples = _resample(samples, rate, RATE)
    padded = np.concatenate((samples, np.zeros(-len(samples) % FRAME, dtype=np.float32)))
    return [padded[start : start + FRAME].astype("<f4").tobytes() for start in range(0, len(padded), FRAME)]


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in re.findall(r"[^.!?]+(?:[.!?]+|$)", text) if part.strip()]
