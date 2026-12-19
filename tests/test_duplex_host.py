"""The engine host: persona voices built once per recording, added to PersonaPlex Edge without changing it."""

from __future__ import annotations

import argparse
import subprocess
import sys
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np

from assistant.voice import duplex_host
from tests.helpers import TempDirTestCase


class HostTests(TempDirTestCase):
    def recording(self, seconds: float, name: str = "me.wav") -> Path:
        path = self.tmp / name
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                        f"sine=frequency=200:duration={seconds}:sample_rate=16000", "-filter:a", "volume=4",
                        str(path)], check=True)
        return path

    def test_recordings_are_read_capped_and_kept_from_clipping(self) -> None:
        pcm = duplex_host.recording_pcm(self.recording(4))
        self.assertEqual(len(pcm), 96_000)
        self.assertLessEqual(float(np.max(np.abs(pcm))), 0.9 + 1e-6)
        self.assertEqual(len(duplex_host.recording_pcm(self.recording(40, "long.wav"))), 30 * 24_000)
        with self.assertRaises(SystemExit):
            duplex_host.recording_pcm(self.recording(1, "short.wav"))

    def test_voice_names_and_the_cache_key(self) -> None:
        path = self.recording(4)
        self.assertEqual(duplex_host.parse_voice(f"persona-jarvis={path}"), ("persona-jarvis", path))
        for bad in ("jarvis=x.wav", f"persona-Jarvis={path}", "persona-jarvis=/nowhere.wav"):
            with self.subTest(bad=bad), self.assertRaises(argparse.ArgumentTypeError):
                duplex_host.parse_voice(bad)
        first = duplex_host.cached_voice(self.tmp, "persona-jarvis", path)
        self.assertEqual(first, duplex_host.cached_voice(self.tmp, "persona-jarvis", path))
        path.write_bytes(path.read_bytes() + b"\0")
        self.assertNotEqual(first, duplex_host.cached_voice(self.tmp, "persona-jarvis", path))

    def test_startup_adds_persona_voices_and_builds_each_only_once(self) -> None:
        recording = self.recording(4)
        bundled = types.SimpleNamespace(voice_path=lambda name: Path(f"/edge/voices/{name}.safetensors"), mimi_path="m")
        runtime = types.SimpleNamespace(artifact=bundled)
        server = types.ModuleType("personaplex_edge.server")
        server.VOICE_NAMES = ("NATF2", "NATM1")  # type: ignore[attr-defined]
        served: list[dict[str, Any]] = []
        server.DemoServer = lambda rt: types.SimpleNamespace(application=lambda: ("app", rt))  # type: ignore
        web = types.SimpleNamespace(run_app=lambda app, **options: served.append({"app": app, **options}))
        modules = {"aiohttp": types.SimpleNamespace(web=web), "aiohttp.web": web,
                   "personaplex_edge": types.SimpleNamespace(server=server), "personaplex_edge.server": server,
                   "personaplex_edge.runtime": types.SimpleNamespace(NativeRuntime=lambda path, verify: runtime)}
        built: list[Path] = []

        def build(rt: Any, pcm: np.ndarray, target: Path) -> None:
            built.append(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"state")

        argv = ["--artifact", str(self.tmp), "--cache", str(self.tmp / "voices"), "--voice",
                f"persona-jarvis={recording}"]
        with mock.patch.dict(sys.modules, modules), mock.patch.object(duplex_host, "build_voice", build):
            self.assertEqual(duplex_host.main(argv), 0)
            self.assertEqual(duplex_host.main(argv), 0)
        self.assertEqual(len(built), 1, "a cached voice isn't rebuilt")
        self.assertEqual(server.VOICE_NAMES[-1], "persona-jarvis")  # type: ignore[attr-defined]
        self.assertEqual((served[0]["host"], served[0]["port"]), ("127.0.0.1", 8998))
        self.assertEqual(runtime.artifact.voice_path("persona-jarvis"), built[0])
        self.assertEqual(runtime.artifact.voice_path("NATM1"), Path("/edge/voices/NATM1.safetensors"))
        self.assertEqual(runtime.artifact.mimi_path, "m")


if __name__ == "__main__":
    unittest.main()
