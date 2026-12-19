"""``assistant doctor`` (FR-I1): every check once, and every failure with its fix.

Guarantees:
- Each model is checked once, however many fallback lists name it: a tiny structured request must come back as
  valid JSON (a few output tokens, so a paid model's check costs a fraction of a cent). A Claude model only needs its
  key to be present, and a decision model's server must answer.
- The home folder, ``.env``'s permissions, the settings, the voice port, and every capability's own checks follow.
  A broken setting is reported, never raised, so the doctor itself can't crash on bad configuration.
- The exit status is 0 when everything passed and 1 otherwise.

Security assumptions: no check prints a key or a secret; only whether it exists.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from . import net
from .decisions import DEFAULT_URL
from .fsutil import read_json
from .llm import Backend, LLMError
from .modelref import ModelRef, candidates
from .plugin import Check
from .services import Services, start
from .settings import ConfigError, Home

_PROBE = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
          "additionalProperties": False}
_FIXES = {
    "local": "Start the local model: `launchctl kickstart -k gui/$(id -u)/com.assistant.llama`.",
    "openai": "Check OPENAI_API_KEY in .env, and the account's credit.",
    "codex": "Install the Codex CLI and run `codex login`.",
}


def run_doctor(home: Home, *, out: Callable[[str], None] = print,
               backends: Mapping[str, Backend] | None = None) -> int:
    checks = [_home(home)]
    services: Services | None = None
    try:
        services = start(home, backends=backends)
        checks.append(Check("settings", True, str(home.assistant_yaml)))
    except ConfigError as exc:
        fix = "Fix the setting it names, then run `assistant doctor` again."
        checks.append(Check("settings", False, str(exc), fix))
    checks.extend(_env(home))
    if services is not None:
        checks.extend(_models(services))
        checks.append(_port(services))
        checks.extend(_speech(services))
        if services.settings.voice.duplex:
            checks.extend(_duplex(services))
        if services.settings.learning.enabled:
            checks.append(_hindsight(services.settings.learning.url))
        checks.extend(Check("capabilities", False, warning, "Check `plugins:` in assistant.yaml.")
                      for warning in services.warnings)
        for plugin in services.plugins:
            try:
                checks.extend(plugin.doctor())
            except Exception as exc:
                checks.append(Check(plugin.name, False, f"Its checks failed: {exc}", "Run with -v for details."))
    for check in checks:
        out(f"{'✓' if check.ok else '✗'} {check.name}: {check.detail}")
        if not check.ok and check.fix:
            out(f"    Fix: {check.fix}")
    failures = sum(1 for check in checks if not check.ok)
    out("Everything checks out." if not failures else f"{failures} check{'s' if failures != 1 else ''} failed.")
    return 0 if not failures else 1


def _home(home: Home) -> Check:
    if not home.root.exists():
        return Check("home", False, f"{home.root} doesn't exist.", "Run `assistant init`.")
    return Check("home", True, str(home.root))


def _env(home: Home) -> list[Check]:
    if not home.env.exists():
        return [Check(".env", False, f"{home.env} doesn't exist.", "Run `assistant init`, then add OPENAI_API_KEY.")]
    mode = stat.S_IMODE(home.env.stat().st_mode)
    if mode & 0o077:
        return [Check(".env", False, f"{home.env} can be read by other users.", f"Run `chmod 600 '{home.env}'`.")]
    return [Check(".env", True, "chmod 600")]


def _models(services: Services) -> list[Check]:
    names: list[str] = list(candidates(services.settings.brain.model))
    for plugin in services.plugins:
        try:
            names += plugin.models()
        except Exception:
            continue
    checks = []
    for name in dict.fromkeys(names):
        ref = ModelRef.parse(name)
        if ref.provider == "anthropic":
            present = bool(os.environ.get("ANTHROPIC_API_KEY"))
            checks.append(Check(name, present, "ANTHROPIC_API_KEY is set" if present else "no ANTHROPIC_API_KEY",
                                "Add ANTHROPIC_API_KEY to .env, or take the Claude model out of the settings."))
            continue
        if ref.is_decision_model:
            checks.append(_decision_server())
            continue
        try:
            answer = services.llm.structured(name, system="Reply with ok set to true.", prompt="Health check.",
                                             schema=_PROBE, parse=_ok, step="doctor", max_output_tokens=16, timeout=60)
        except LLMError as exc:
            checks.append(Check(name, False, str(exc), _FIXES.get(ref.provider, "See docs/SETUP.md.")))
            continue
        checks.append(Check(name, answer is not None, "answered with valid JSON" if answer else
                            "answered, but not with the JSON it was asked for", _FIXES.get(ref.provider, "")))
    return checks


def _ok(data: dict[str, Any]) -> dict[str, Any]:
    if data.get("ok") is not True:
        raise ValueError("ok wasn't true")
    return data


def _decision_server() -> Check:
    url = os.environ.get("KEV_URL") or DEFAULT_URL
    try:
        response = net.request("GET", f"{url.rstrip('/')}/health", timeout=5)
    except net.NetError as exc:
        return Check("decision models", False, str(exc),
                     "Start Kev: `llama serve -hf ggml-org/Kev-4B-GGUF --port 9931`, or set KEV_URL.")
    return Check("decision models", response.status == 200, f"{url} answered {response.status}",
                 "Start the Kev server; see docs/SETUP.md.")


def _speech(services: Services) -> list[Check]:
    """Speech recognition, the voice, and the wake word if it's on (FR-I1), by what's installed."""
    import importlib.util
    import shutil

    voice = services.settings.voice

    def have(module: str) -> bool:
        return importlib.util.find_spec(module) is not None

    engine = ("Parakeet" if voice.speech_engine in ("auto", "parakeet") and have("parakeet_mlx") else
              "Whisper" if voice.speech_engine in ("auto", "whisper") and have("faster_whisper") else "")
    checks = [Check("speech recognition", bool(engine) and shutil.which("ffmpeg") is not None,
                    f"{engine}, with ffmpeg" if engine and shutil.which("ffmpeg") else
                    "ffmpeg isn't installed" if engine else "no engine is installed; typing still works",
                    "Run `brew install ffmpeg` and `pip install parakeet-mlx` (or faster-whisper).")]
    natural = voice.tts in ("auto", "kokoro") and have("mlx_audio")
    checks.append(Check("voice", natural or voice.tts == "system",
                        "Kokoro" if natural else "the Mac's own voices" if voice.tts == "system" else
                        "Kokoro isn't installed; the window uses the Mac's own voices",
                        "Run `pip install mlx-audio` for the natural voice."))
    if voice.wake_phrase:
        checks.append(Check("wake word", have("openwakeword"), voice.wake_phrase if have("openwakeword") else
                            "openWakeWord isn't installed", "Run `pip install openwakeword`."))
    return checks


def _hindsight(url: str) -> Check:
    try:
        net.request("GET", url, timeout=5)
    except net.NetError as exc:
        return Check("learning", False, f"Hindsight isn't reachable at {url} ({exc}).",
                     "Start it: `launchctl kickstart -k gui/$(id -u)/com.assistant.hindsight`.")
    return Check("learning", True, f"Hindsight answers at {url}")


def _port(services: Services) -> Check:
    port = services.settings.voice.port
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            state = read_json(services.home.voice, None)
            if state and int(state.get("port", 0)) == port:
                return Check("voice port", True, f"{port} is in use by the assistant's own voice server")
            return Check("voice port", False, f"Port {port} is in use by another program.",
                         "Stop that program, or choose another voice.port in assistant.yaml.")
    return Check("voice port", True, f"{port} is free")


def _duplex(services: Services, fetch: Callable[[str], Any] | None = None) -> list[Check]:
    """Live conversation: the persona loads, the engine answers, and it offers the persona's voice."""
    from ..voice.persona import load_persona

    voice = services.settings.voice
    try:
        persona = load_persona(services.home, voice.persona)
    except ConfigError as exc:
        return [Check("persona", False, str(exc), "Fix the persona file, or set voice.persona to another one.")]
    checks = [Check("persona", True, f"{persona.name}, speaking with "
                    f"{'your recording' if persona.recording else 'the built-in voice ' + persona.engine_voice}")]
    url = urlsplit(voice.duplex_url)
    status = f"http://{url.hostname}:{url.port or 8998}/api/status"
    try:
        if fetch is not None:
            data = fetch(status)
        else:
            with urllib.request.urlopen(status, timeout=5) as reply:
                data = json.load(reply)
    except (OSError, ValueError):
        return [*checks, Check("conversation engine", False, f"nothing answered at {status}",
                               "Start it with `assistant duplex serve`, or load com.assistant.duplex.")]
    offered = [str(name) for name in data.get("voices") or []]
    if persona.engine_voice not in offered:
        return [*checks, Check("conversation engine", False, f"it doesn't offer the voice {persona.engine_voice}",
                               "Restart the engine so it builds the persona's voice, or pick a voice from "
                               "`assistant persona voices`.")]
    return [*checks, Check("conversation engine", True, f"running, with {len(offered)} voices")]
