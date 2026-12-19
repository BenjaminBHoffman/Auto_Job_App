"""Speech recognition on the Mac (FR-A2): Parakeet (MLX), else Whisper (faster-whisper), with ffmpeg.

Verified against the libraries' documentation: parakeet-mlx's ``from_pretrained(model).transcribe(path).text``, and
faster-whisper's ``WhisperModel(name).transcribe(path)``, which yields segments with ``text``.

Guarantees:
- The browser's recording (WebM/Opus, MP4/AAC, or WAV) is converted by ffmpeg to 16 kHz mono 16-bit WAV in memory,
  then written to a private temporary file only for the engine to read, and removed at once.
- Models load in the background when the server starts (NFR-4.4); until then ``available`` is false and the window
  offers typing. A model that fails to load says why in the log, and typing keeps working.
- Every call into a model runs on that engine's own worker thread, the one it was loaded on. MLX ties its GPU streams
  to the thread that created them and fails with "There is no Stream(gpu, 0) in current thread" when a model is used
  from another, as every HTTP request thread would (found on the owner's Mac). The worker is a daemon thread, so a
  model still downloading never holds up shutdown.
- Nothing leaves the Mac.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import queue
import subprocess
import tempfile
import threading
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any

log = logging.getLogger(__name__)


class SpeechError(RuntimeError):
    """A recording couldn't be turned into text; the message says why."""


def to_wav16k(audio: bytes, *, ffmpeg: str = "ffmpeg", timeout: float = 60) -> bytes:
    """The recording as 16 kHz mono 16-bit WAV."""
    try:
        done = subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-i", "pipe:0", "-ar", "16000", "-ac", "1",
                               "-sample_fmt", "s16", "-f", "wav", "pipe:1"], input=audio, capture_output=True,
                              timeout=timeout, check=False)
    except FileNotFoundError:
        raise SpeechError("ffmpeg isn't installed: run `brew install ffmpeg`.") from None
    except subprocess.TimeoutExpired:
        raise SpeechError("ffmpeg took too long to read the recording.") from None
    if done.returncode != 0 or len(done.stdout) <= 44:
        raise SpeechError(f"ffmpeg couldn't read the recording: {done.stderr.decode('utf-8', 'replace')[:200]}")
    return done.stdout


class _Worker:
    """One daemon thread that runs every call it's given, in order, and hands back each result as a ``Future``."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._queue: queue.SimpleQueue[tuple[Future[Any], Callable[..., Any], tuple[Any, ...]]] = queue.SimpleQueue()
        self._lock = threading.Lock()
        self.thread: threading.Thread | None = None

    def submit(self, work: Callable[..., Any], *args: Any) -> Future[Any]:
        with self._lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self._loop, name=self._name, daemon=True)
                self.thread.start()
        future: Future[Any] = Future()
        self._queue.put((future, work, args))
        return future

    def _loop(self) -> None:
        while True:
            future, work, args = self._queue.get()
            if future.set_running_or_notify_cancel():
                try:
                    future.set_result(work(*args))
                except BaseException as exc:
                    future.set_exception(exc)


class _Background:
    """Loads a model on its own worker thread and runs every later call there too; ``available`` once it's ready."""

    name = "engine"

    def __init__(self, load: Callable[[], Any]) -> None:
        self._load = load
        self._model: Any = None
        self._ready = threading.Event()
        self._worker = _Worker(f"engine-{self.name}")
        self.problem = ""

    def start(self) -> None:
        self._worker.submit(self._run)

    def call(self, work: Callable[..., Any], *args: Any, timeout: float = 120) -> Any:
        """Run ``work`` on the engine's worker thread, where its model was loaded, and wait for the result."""
        try:
            return self._worker.submit(work, *args).result(timeout)
        except FutureTimeout:
            raise SpeechError(f"{self.name} took longer than {timeout:.0f} s.") from None

    def _run(self) -> None:
        try:
            self._model = self._load()
            self.warm_up()
        except Exception as exc:
            self.problem = f"{self.name} couldn't load: {exc}"
            log.warning("%s", self.problem)
        finally:
            self._ready.set()

    def warm_up(self) -> None:
        return None

    def model(self, wait: float = 30) -> Any:
        self._ready.wait(wait)
        if self._model is None:
            raise SpeechError(self.problem or f"{self.name} is still loading.")
        return self._model

    @property
    def available(self) -> bool:
        return self._ready.is_set() and self._model is not None


class _FileTranscriber(_Background):
    def __init__(self, load: Callable[[], Any], *, ffmpeg: str = "ffmpeg") -> None:
        super().__init__(load)
        self._ffmpeg = ffmpeg

    def transcribe(self, audio: bytes, content_type: str) -> str:
        wav = audio if audio[:4] == b"RIFF" and b"WAVE" in audio[:16] else to_wav16k(audio, ffmpeg=self._ffmpeg)
        model = self.model()
        handle, path = tempfile.mkstemp(suffix=".wav")
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(wav)
            return " ".join(str(self.call(self._text, model, path)).split())
        finally:
            os.unlink(path)

    def _text(self, model: Any, path: str) -> str:
        raise NotImplementedError


class ParakeetTranscriber(_FileTranscriber):
    name = "Parakeet"

    def __init__(self, model_name: str, **options: Any) -> None:
        def load() -> Any:
            from parakeet_mlx import from_pretrained  # type: ignore[import-not-found]

            return from_pretrained(model_name)

        super().__init__(load, **options)

    def _text(self, model: Any, path: str) -> str:
        return str(model.transcribe(path).text)


class WhisperTranscriber(_FileTranscriber):
    name = "Whisper"

    def __init__(self, model_name: str, **options: Any) -> None:
        self._english = model_name.endswith(".en")

        def load() -> Any:
            from faster_whisper import WhisperModel  # type: ignore[import-not-found]

            return WhisperModel(model_name, device="cpu", compute_type="int8")

        super().__init__(load, **options)

    def _text(self, model: Any, path: str) -> str:
        segments, _info = model.transcribe(path, language="en" if self._english else None, vad_filter=True)
        return " ".join(segment.text.strip() for segment in segments)


def choose(engine: str, *, parakeet_model: str, whisper_model: str,
           installed: Callable[[str], bool] | None = None) -> _FileTranscriber | None:
    """The transcriber the settings ask for, or ``None`` when its engine isn't installed (typing still works)."""
    have = installed or (lambda module: importlib.util.find_spec(module) is not None)
    if engine in ("auto", "parakeet") and have("parakeet_mlx"):
        return ParakeetTranscriber(parakeet_model)
    if engine in ("auto", "whisper") and have("faster_whisper"):
        return WhisperTranscriber(whisper_model)
    return None
