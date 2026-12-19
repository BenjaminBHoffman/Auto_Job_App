"""Running the voice window: the server, the event watcher, and the Terminal chat (FR-A8, FR-E1).

Guarantees:
- ``build`` connects the assistant, the speech engines given (none yet means the window offers typing), the devices,
  and the reports to one ``VoiceServer``, and makes every announcement reach open windows.
- ``serve`` runs until Ctrl-C or SIGTERM (which launchd sends), then stops the watcher and the server, which removes
  ``data/voice.json``.
- ``text_chat`` is the same conversation in Terminal, attributed to ``terminal`` in the action log.
"""

from __future__ import annotations

import logging
import signal
import threading
from collections.abc import Callable

from ..core.remote import Device
from ..core.services import Services
from ..core.settings import ConfigError
from ..core.triggers import Watcher
from . import speech, tts, wakeword
from .assistant import Assistant
from .duplex import DuplexBridge
from .engines import Speaker, Transcriber, WakeDetector
from .persona import Persona, load_persona
from .server import VoiceServer, VoiceSettings
from .wsproto import WebSocket

log = logging.getLogger(__name__)


def build(
    services: Services,
    *,
    transcriber: Transcriber | None = None,
    speaker: Speaker | None = None,
    wake: WakeDetector | None = None,
) -> VoiceServer:
    core = services.settings
    persona = current_persona(services)
    settings = VoiceSettings(
        name=core.name, port=core.voice.port, speak_replies=core.voice.speak_replies,
        speech_rate=core.voice.speech_rate, voice_name=core.voice.voice_name, follow_up=core.voice.follow_up,
        follow_up_seconds=core.voice.follow_up_seconds, barge_in=core.voice.barge_in,
        hands_free=core.voice.wake_phrase is not None and wake is not None,
        tailnet_host=core.remote.hostname if core.remote.enabled else "",
        allowed_logins=tuple(core.remote.allowed_logins), persona=persona.name if persona else "",
    )
    assistant = Assistant(services, style=persona.settings.reply_style if persona else "")
    duplex = None
    if core.voice.duplex and persona is not None:
        def duplex(browser: WebSocket, _device: Device | None) -> None:
            DuplexBridge(browser=browser, engine_url=core.voice.duplex_url, persona=persona,
                         transcribe=transcriber.transcribe if transcriber is not None else None,
                         act=assistant.handle_action, speak=speaker.wav if speaker is not None else None).run()

    server = VoiceServer(assistant, settings=settings, devices=services.devices,
                         artifacts=services.artifacts, state_path=services.home.voice, transcriber=transcriber,
                         speaker=speaker, wake=wake, duplex=duplex)
    services.listen(lambda say, show: server.push(say, show))
    return server


def current_persona(services: Services) -> Persona | None:
    """The persona ``voice.persona`` names, or ``None`` (logged) when it can't be loaded."""
    try:
        return load_persona(services.home, services.settings.voice.persona)
    except ConfigError as exc:
        log.warning("%s", exc)
        return None


def watcher(services: Services) -> Watcher:
    sources = [(plugin.name, plugin.watch) for plugin in services.plugins]
    if services.learning is not None:
        sources.append(("learning", services.learning.watch))
    return Watcher(sources, services.home.watch,
                   deliver=lambda _source, event: services.announce(event.say, event.show, urgent=True))


def engines(services: Services) -> tuple[Transcriber | None, Speaker | None, WakeDetector | None]:
    """The speech engines the settings ask for and that are installed, loading in the background (NFR-4.4)."""
    voice = services.settings.voice
    transcriber = speech.choose(voice.speech_engine, parakeet_model=voice.parakeet_model,
                                whisper_model=voice.speech_model)
    speaker = tts.choose(voice.tts, model_name=voice.kokoro_model, voice=_handoff_voice(services),
                         speed=voice.speech_rate) if voice.speak_replies else None
    wake = wakeword.choose(voice.wake_phrase, threshold=voice.wake_threshold)
    for engine in (transcriber, speaker, wake):
        if engine is not None:
            engine.start()
    return transcriber, speaker, wake


def serve(services: Services, *, stop: threading.Event | None = None, say: Callable[[str], None] = print) -> None:
    transcriber, speaker, wake = engines(services)
    server = build(services, transcriber=transcriber, speaker=speaker, wake=wake)
    server.start()
    stopping = stop or threading.Event()
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_args: stopping.set())
    if services.settings.triggers.enabled:
        threading.Thread(target=watcher(services).run, args=(services.settings.triggers.interval_minutes, stopping),
                         name="watcher", daemon=True).start()
    say(f"{services.settings.name} is listening at http://127.0.0.1:{server.port}/ (Ctrl-C stops it).")
    try:
        stopping.wait()
    except KeyboardInterrupt:
        pass
    finally:
        stopping.set()
        server.stop()


def text_chat(services: Services, *, read: Callable[[str], str] = input, write: Callable[[str], None] = print) -> None:
    assistant = Assistant(services)
    write(f"{services.settings.name} is ready. Type a request, or an empty line to stop.")
    while True:
        try:
            line = read("> ")
        except EOFError:
            break
        if not line.strip():
            break
        for reply in assistant.handle(line):
            write(reply.say)
            if reply.show.strip() and reply.show.strip() != reply.say.strip():
                write(reply.show)


def _handoff_voice(services: Services) -> str:
    persona = current_persona(services)
    return persona.settings.voice.handoff_voice if persona is not None else services.settings.voice.kokoro_voice
