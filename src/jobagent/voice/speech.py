"""Speech to text on your Mac. Nothing you say leaves the laptop for transcription.

Two engines, chosen by voice.speech_engine:
    parakeet   NVIDIA's Parakeet model on Apple's MLX framework: much faster than Whisper on Apple Silicon.
               Needs an Apple Silicon Mac, `pip install -e ".[voice]"`, and ffmpeg (`brew install ffmpeg`).
    whisper    faster-whisper on the CPU: works everywhere `pip install -e ".[voice]"` does.
    auto       Parakeet when it's available, otherwise Whisper.

The first use downloads the chosen model (a few hundred MB at most) and keeps it cached.
"""
from __future__ import annotations

import io
import logging
import os
import platform
import shutil
import sys
import tempfile
import threading

log = logging.getLogger(__name__)
PARAKEET_DEFAULT = "mlx-community/parakeet-tdt-0.6b-v3"
_SUFFIX = {"webm": ".webm", "mp4": ".mp4", "m4a": ".mp4", "ogg": ".ogg", "wav": ".wav", "mpeg": ".mp3"}


class SpeechUnavailable(RuntimeError):
    pass


def parakeet_available() -> bool:
    if sys.platform != "darwin" or platform.machine() != "arm64" or shutil.which("ffmpeg") is None:
        return False
    try:
        import parakeet_mlx  # noqa: F401
        return True
    except ImportError:
        return False


def whisper_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
        return True
    except ImportError:
        return False


class Transcriber:
    def __init__(self, model_name: str = "base.en", engine: str = "auto", parakeet_model: str = PARAKEET_DEFAULT):
        self.model_name, self.parakeet_model = model_name, parakeet_model
        self.engine = "parakeet" if engine == "parakeet" or (engine == "auto" and parakeet_available()) else "whisper"
        self._model = None
        self._lock = threading.Lock()

    def installed(self) -> bool:
        return parakeet_available() if self.engine == "parakeet" else whisper_available()

    def describe(self) -> str:
        return f"Parakeet ({self.parakeet_model})" if self.engine == "parakeet" else f"Whisper ({self.model_name})"

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            if self.engine == "parakeet":
                if not parakeet_available():
                    raise SpeechUnavailable("Parakeet needs an Apple Silicon Mac, ffmpeg (brew install ffmpeg), "
                                            'and pip install -e ".[voice]"')
                from parakeet_mlx import from_pretrained
                log.info("loading %s (the first time, this downloads it)", self.parakeet_model)
                self._model = from_pretrained(self.parakeet_model)
                return
            try:
                from faster_whisper import WhisperModel
            except ImportError as e:
                raise SpeechUnavailable('speech recognition isn\'t installed: run pip install -e ".[voice]"') from e
            log.info("loading the %s speech model (the first time, this downloads it)", self.model_name)
            self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8")

    def transcribe(self, audio: bytes, kind: str = "") -> str:
        """Audio as the browser recorded it: WebM/Opus from Chrome, MP4/AAC from Safari, or WAV."""
        self.load()
        if self.engine == "parakeet":
            suffix = next((v for k, v in _SUFFIX.items() if k in kind.lower()), ".webm")
            handle, path = tempfile.mkstemp(suffix=suffix)
            try:
                with os.fdopen(handle, "wb") as f:
                    f.write(audio)
                result = self._model.transcribe(path)
            finally:
                os.unlink(path)
            text = getattr(result, "text", "") or " ".join(s.text for s in getattr(result, "sentences", []))
            return text.strip()
        language = "en" if self.model_name.endswith(".en") else None
        segments, _ = self._model.transcribe(io.BytesIO(audio), language=language, beam_size=1, vad_filter=True)
        return " ".join(s.text.strip() for s in segments).strip()
