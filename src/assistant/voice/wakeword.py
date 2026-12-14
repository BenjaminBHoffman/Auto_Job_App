"""Hands-free wake word (FR-A7): openWakeWord, on the Mac.

Verified against openWakeWord's documentation: ``Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")``
after a one-time ``openwakeword.utils.download_models()``; ``predict(frame)`` takes 16 kHz 16-bit audio (80 ms frames,
1,280 samples) and returns a score per model.

Guarantees: each window session gets its own detector state (at most 4 kept), fed in 80 ms frames; a score at or
above the threshold wakes it, and that session's state is reset so one "hey Jarvis" can't wake it twice. A failing
model scores 0 and is logged, never crashing the server. openWakeWord's pre-trained models are for personal,
non-commercial use (NFR-11.3).
"""

from __future__ import annotations

import importlib.util
import logging
import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from .speech import _Background

log = logging.getLogger(__name__)
FRAME = 1280
SESSIONS = 4


class WakeWord(_Background):
    name = "openWakeWord"

    def __init__(self, phrase: str, *, threshold: float = 0.5, factory: Callable[[], Any] | None = None) -> None:
        self.phrase = phrase.strip().lower().replace(" ", "_")
        self.threshold = threshold

        def make() -> Any:
            if factory is not None:
                return factory()
            import openwakeword  # type: ignore[import-not-found]
            from openwakeword.model import Model  # type: ignore[import-not-found]

            openwakeword.utils.download_models()
            return Model(wakeword_models=[self.phrase], inference_framework="onnx")

        self._make = make
        super().__init__(make)
        self._sessions: OrderedDict[str, Any] = OrderedDict()
        self._lock = threading.Lock()

    def feed(self, session: str, pcm16: bytes) -> tuple[float, bool]:
        try:
            import numpy as np

            detector = self._detector(session)
            samples = np.frombuffer(pcm16[: len(pcm16) // 2 * 2], dtype=np.int16)
            best = 0.0
            for start in range(0, len(samples) - FRAME + 1, FRAME):
                scores = detector.predict(samples[start : start + FRAME])
                best = max(best, max((float(v) for v in dict(scores).values()), default=0.0))
        except Exception:
            log.exception("The wake word detector failed")
            return 0.0, False
        woke = best >= self.threshold
        if woke:
            with self._lock:
                self._sessions.pop(session, None)
        return best, woke

    def _detector(self, session: str) -> Any:
        self.model(wait=0)
        with self._lock:
            if session in self._sessions:
                self._sessions.move_to_end(session)
                return self._sessions[session]
            detector = self._make()
            self._sessions[session] = detector
            while len(self._sessions) > SESSIONS:
                self._sessions.popitem(last=False)
            return detector


def choose(phrase: str | None, *, threshold: float, installed: Callable[[str], bool] | None = None) -> WakeWord | None:
    have = installed or (lambda module: importlib.util.find_spec(module) is not None)
    if phrase and have("openwakeword"):
        return WakeWord(phrase, threshold=threshold)
    return None
