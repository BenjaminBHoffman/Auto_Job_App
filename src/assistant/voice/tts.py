"""Spoken replies in a natural voice (FR-A3): Kokoro (MLX), one sentence at a time.

Verified against mlx-audio's documentation: ``load_model("mlx-community/Kokoro-82M-bf16")``, then
``model.generate(text=…, voice=…, speed=…, lang_code=…)`` yields results whose ``audio`` is the waveform, at
24 kHz.

Guarantees: the model loads in the background when the server starts and warms up by saying "Ready." (NFR-4.4),
on the engine's own worker thread, where every sentence is voiced too (MLX models only work on the thread that made
them);
until then ``available`` is false and the window uses the Mac's own voices. A sentence that fails to voice returns
nothing, so the window falls back for it.
"""

from __future__ import annotations

import importlib.util
import logging
from collections.abc import Callable
from typing import Any

from .engines import wav_bytes
from .speech import _Background

log = logging.getLogger(__name__)
RATE = 24_000


class KokoroSpeaker(_Background):
    name = "Kokoro"

    def __init__(self, model_name: str, *, voice: str = "af_heart", speed: float = 1.0,
                 loader: Callable[[str], Any] | None = None) -> None:
        def load() -> Any:
            if loader is not None:
                return loader(model_name)
            from mlx_audio.tts.utils import load_model  # type: ignore[import-not-found]

            return load_model(model_name)

        super().__init__(load)
        self.voice = voice
        self.speed = speed

    def warm_up(self) -> None:
        self._voice(self._model, "Ready.")

    def wav(self, text: str) -> bytes | None:
        if not self.available:
            return None
        try:
            return bytes(self.call(self._voice, self._model, text, timeout=60))
        except Exception:
            log.exception("Kokoro couldn't voice a sentence")
            return None

    def _voice(self, model: Any, text: str) -> bytes:
        samples: list[float] = []
        for result in model.generate(text=text, voice=self.voice, speed=self.speed, lang_code=self.voice[:1] or "a"):
            audio = result.audio
            samples.extend(float(value) for value in (audio.tolist() if hasattr(audio, "tolist") else audio))
        if not samples:
            raise RuntimeError("Kokoro returned no audio")
        return wav_bytes(samples, rate=RATE)


def choose(tts: str, *, model_name: str, voice: str, speed: float,
           installed: Callable[[str], bool] | None = None) -> KokoroSpeaker | None:
    have = installed or (lambda module: importlib.util.find_spec(module) is not None)
    if tts in ("auto", "kokoro") and have("mlx_audio"):
        return KokoroSpeaker(model_name, voice=voice, speed=speed)
    return None
