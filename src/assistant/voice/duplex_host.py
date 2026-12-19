"""The live conversation engine's host: PersonaPlex Edge, with each persona's own voice.

This file runs inside PersonaPlex Edge's own environment (its pinned MLX, moshi-mlx, rustymimi, and aiohttp), never
the assistant's, so their versions can't conflict; ``assistant duplex serve`` starts it with that environment's
Python. It imports nothing from the assistant.

It runs Edge's server unchanged, on 127.0.0.1 only, and adds a voice for each persona recording: the recording is
encoded with the model's own codec and replayed on the assistant's audio channel with the text channel padded (how
PersonaPlex voice prompts are made), then saved in the runtime's voice format (``embeddings`` and ``cache``). Voices
are cached by the recording's SHA-256 and rebuilt only when it changes.

Written against PersonaPlex Edge revision 9ef3ef7. Building a voice uses the generator's internal steps, so check
it again after updating Edge (docs/HANDOFF.md).
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np

RATE = 24_000
FRAME = 1920
MIN_SECONDS = 3.0
MAX_SECONDS = 30.0
NAME = re.compile(r"persona-[a-z0-9][a-z0-9_-]{0,31}")


def recording_pcm(path: Path, *, ffmpeg: str = "ffmpeg") -> np.ndarray:
    """The recording as 24 kHz mono float samples, at most 30 seconds, lowered if it would clip."""
    done = subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-i", str(path), "-ac", "1", "-ar", str(RATE),
                           "-t", str(MAX_SECONDS), "-f", "f32le", "-"], capture_output=True, check=False, timeout=120)
    if done.returncode != 0:
        raise SystemExit(f"ffmpeg couldn't read {path}: {done.stderr.decode(errors='replace').strip()[:200]}")
    pcm = np.frombuffer(done.stdout, dtype="<f4")
    if len(pcm) < MIN_SECONDS * RATE:
        raise SystemExit(f"{path} is shorter than {MIN_SECONDS:g} seconds; record 10 to 30 seconds of clear speech.")
    peak = float(np.max(np.abs(pcm))) or 1.0
    return (pcm * min(1.0, 0.9 / peak)).astype(np.float32)


def cached_voice(cache: Path, name: str, recording: Path) -> Path:
    digest = hashlib.sha256(recording.read_bytes()).hexdigest()[:16]
    return cache / f"{name}-{digest}.safetensors"


def parse_voice(value: str) -> tuple[str, Path]:
    name, _, path = value.partition("=")
    if not NAME.fullmatch(name) or not path:
        raise argparse.ArgumentTypeError(f"--voice takes persona-NAME=PATH, not {value!r}")
    recording = Path(path).expanduser()
    if not recording.is_file():
        raise argparse.ArgumentTypeError(f"There's no recording at {recording}")
    return name, recording


class VoicesArtifact:
    """The Edge artifact with persona voices added by name; everything else is the artifact's own."""

    def __init__(self, artifact: Any, voices: dict[str, Path]) -> None:
        self._artifact = artifact
        self._voices = dict(voices)

    def voice_path(self, voice: str) -> Path:
        return self._voices[voice] if voice in self._voices else Path(self._artifact.voice_path(voice))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._artifact, name)


def build_voice(runtime: Any, pcm: np.ndarray, target: Path) -> None:
    """Replay the recording on the assistant's channel, as PersonaPlex's voice prompts are made, and save the state."""
    import rustymimi
    from personaplex_edge.constants import SINE_TOKENS, TEXT_PADDING_TOKEN

    mx, generator, model = runtime.mx, runtime.generator, runtime.model
    codec = rustymimi.StreamTokenizer(str(runtime.artifact.mimi_path), num_codebooks=8)
    sine = mx.array(SINE_TOKENS, dtype=mx.int32).reshape(1, 8, 1)
    generator.reset()
    embeddings = []
    for start in range(0, len(pcm) - FRAME + 1, FRAME):
        codec.encode(np.ascontiguousarray(pcm[start : start + FRAME]))
        voice = mx.array(_wait(codec.get_encoded)).transpose(1, 0)[:, :8]
        prepared = generator._prepare(user_tokens=sine, agent_tokens=voice, text_token=TEXT_PADDING_TOKEN)
        if prepared is None:
            continue
        tokens, provided, wanted, input_position, target_position = prepared
        embedding = model.text_emb(tokens[:, 0, :])
        for index, layer in enumerate(model.audio_embs, start=1):
            embedding = embedding + layer(tokens[:, index, :])
        embeddings.append(embedding)
        text, audio, _ = generator._sample_embedding(embedding, provided, wanted)
        generator._process(text, audio, provided, wanted, input_position, target_position)
    state = {"embeddings": mx.stack(embeddings), "cache": generator.cache}
    mx.eval(state["embeddings"], state["cache"])
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.stem + ".partial.safetensors")
    mx.save_safetensors(str(partial), state)
    partial.replace(target)
    generator.reset()


def _wait(fetch: Callable[[], Any], timeout: float = 5.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = fetch()
        if value is not None:
            return value
        time.sleep(0.0005)
    raise TimeoutError("The Mimi codec didn't return a frame in time.")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run PersonaPlex Edge with persona voices, on 127.0.0.1 only.")
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8998)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--voice", type=parse_voice, action="append", default=[])
    parser.add_argument("--ffmpeg", default="ffmpeg")
    args = parser.parse_args(argv)
    from aiohttp import web
    from personaplex_edge import server as edge
    from personaplex_edge.runtime import NativeRuntime

    runtime = NativeRuntime(args.artifact, verify=True)
    voices: dict[str, Path] = {}
    for name, recording in args.voice:
        path = cached_voice(args.cache, name, recording)
        if not path.exists():
            print(f"Building the voice {name} from {recording.name}…", flush=True)
            build_voice(runtime, recording_pcm(recording, ffmpeg=args.ffmpeg), path)
        voices[name] = path
    runtime.artifact = VoicesArtifact(runtime.artifact, voices)
    edge.VOICE_NAMES = (*edge.VOICE_NAMES, *voices)
    web.run_app(edge.DemoServer(runtime).application(), host="127.0.0.1", port=args.port,
                print=lambda line: print(line, flush=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
