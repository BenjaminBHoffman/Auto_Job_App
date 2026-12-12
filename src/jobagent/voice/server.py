"""The voice window: a small local web page you open as its own app window, and the server behind it.

The page records your voice while you hold the conversation (click the microphone or press Space; it stops when
you pause), sends the recording here to be transcribed on your Mac, and speaks the replies with your Mac's voices.

Safety: the server listens only on 127.0.0.1. Every request must name this server in its Host header (which stops
DNS-rebinding tricks), and every API request must carry the token embedded in the page at launch. Pages from other
websites can't read that token, so they can't send commands.
"""
from __future__ import annotations

import json
import logging
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ..notify import make_notifier
from .assistant import Assistant, wait
from .speech import SpeechUnavailable, Transcriber

log = logging.getLogger(__name__)
MAX_UPLOAD = 25 * 1024 * 1024

ICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128"><rect width="128" height="128" rx="28" '
        'fill="#1F5F8B"/><rect x="50" y="26" width="28" height="48" rx="14" fill="#fff"/><path d="M38 62a26 26 0 0 0 '
        '52 0" fill="none" stroke="#fff" stroke-width="8" stroke-linecap="round"/><path d="M64 88v14" stroke="#fff" '
        'stroke-width="8" stroke-linecap="round"/></svg>')


class VoiceServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, cfg, assistant: Assistant, transcriber: Transcriber, port: int):
        super().__init__(("127.0.0.1", port), _Handler)
        self.cfg, self.assistant, self.transcriber = cfg, assistant, transcriber
        self.token = secrets.token_urlsafe(24)
        self.port = self.server_address[1]
        self.hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.origins = {f"http://{h}" for h in self.hosts}
        self.events: list[dict] = []
        self._events_lock = threading.Lock()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def push(self, text: str) -> None:
        with self._events_lock:
            self.events.append({"id": len(self.events) + 1, "text": text, "at": time.time()})

    def events_after(self, after: int) -> list[dict]:
        with self._events_lock:
            return [e for e in self.events if e["id"] > after]

    def page(self) -> bytes:
        profile = self.cfg.profile.get("identity") or {}
        settings = {"speak": self.cfg.settings["voice"]["speak_replies"],
                    "voiceName": self.cfg.settings["voice"]["voice_name"],
                    "name": profile.get("preferred_name") or profile.get("first_name") or ""}
        html = resources.files("jobagent.voice").joinpath("page.html").read_text(encoding="utf-8")
        return (html.replace("{{TOKEN}}", self.token)
                .replace("{{SETTINGS}}", json.dumps(settings).replace("<", "\\u003c"))).encode()


class _Handler(BaseHTTPRequestHandler):
    server: VoiceServer

    def log_message(self, fmt, *args) -> None:
        log.debug("voice: " + fmt, *args)

    def _send(self, code: int, body, kind: str = "application/json") -> None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if kind.startswith("text/html"):
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; "
                                                        "style-src 'unsafe-inline'; img-src 'self' data:; "
                                                        "media-src 'self' blob:; connect-src 'self'")
        self.end_headers()
        self.wfile.write(data)

    def _allowed(self, api: bool) -> bool:
        if self.headers.get("Host", "") not in self.server.hosts:
            return False
        if not api:
            return True
        origin = self.headers.get("Origin")
        return (secrets.compare_digest(self.headers.get("X-Jobagent-Token", ""), self.server.token)
                and (origin is None or origin in self.server.origins))

    def _state(self) -> dict:
        state = self.server.assistant.state()
        state["speech"] = "ready" if self.server.transcriber.loaded else (
            "loading" if self.server.transcriber.installed() else "missing")
        return state

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        api = url.path.startswith("/api/")
        if not self._allowed(api):
            return self._send(403, {"error": "forbidden"})
        if url.path == "/":
            return self._send(200, self.server.page(), "text/html; charset=utf-8")
        if url.path == "/health":
            return self._send(200, {"app": "jobagent-voice"})
        if url.path == "/manifest.webmanifest":
            return self._send(200, {"name": "Job Agent", "short_name": "Job Agent", "start_url": "/",
                                    "display": "standalone", "background_color": "#ffffff",
                                    "theme_color": "#1F5F8B",
                                    "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]},
                              "application/manifest+json")
        if url.path == "/icon.svg":
            return self._send(200, ICON.encode(), "image/svg+xml")
        if url.path == "/api/events":
            after = int((parse_qs(url.query).get("after") or ["0"])[0] or 0)
            return self._send(200, {"events": self.server.events_after(after), "state": self._state()})
        if url.path == "/api/state":
            return self._send(200, self._state())
        return self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        url = urlsplit(self.path)
        if not self._allowed(api=True):
            return self._send(403, {"error": "forbidden"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD:
            return self._send(413, {"error": "that recording is too long"})
        body = self.rfile.read(length)
        if url.path == "/api/say":
            try:
                text = str(json.loads(body or b"{}").get("text", ""))
            except ValueError:
                return self._send(400, {"error": "expected JSON"})
            return self._send(200, {"heard": "", "replies": self.server.assistant.handle(text), "state": self._state()})
        if url.path == "/api/audio":
            try:
                heard = self.server.transcriber.transcribe(body, self.headers.get("Content-Type", ""))
            except SpeechUnavailable as e:
                return self._send(503, {"error": f"{e}. You can type instead."})
            except Exception as e:
                log.exception("transcription")
                return self._send(500, {"error": f"couldn't transcribe that: {e}"})
            replies = self.server.assistant.handle(heard) if heard else ["I didn't hear anything. Try again?"]
            return self._send(200, {"heard": heard, "replies": replies, "state": self._state()})
        return self._send(404, {"error": "not found"})


def running(port: int) -> bool:
    """Whether a voice server already answers on this port."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
            return json.load(r).get("app") == "jobagent-voice"
    except Exception:
        return False


def port_free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def build(cfg, port: int | None = None) -> VoiceServer:
    desktop = make_notifier(cfg.settings)
    holder: dict = {}

    def notify(text: str) -> None:            # a finished task: into the window, and as a notification
        holder["server"].push(text)
        desktop("Job Agent", text)

    assistant = Assistant(cfg, notify=notify)
    v = cfg.settings["voice"]
    transcriber = Transcriber(v["speech_model"], v["speech_engine"], v["parakeet_model"])
    server = VoiceServer(cfg, assistant, transcriber, cfg.settings["voice"]["port"] if port is None else port)
    holder["server"] = server
    if transcriber.installed():                # load the speech model in the background, so the first reply is quick
        threading.Thread(target=_warm, args=(transcriber,), daemon=True).start()
    return server


def _warm(transcriber: Transcriber) -> None:
    try:
        transcriber.load()
    except Exception as e:
        log.warning("speech model: %s", e)


def open_window(url: str) -> str:
    """Open the page as its own app window (Chrome-family browsers), or else in your default browser."""
    if sys.platform == "darwin":
        for app in ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium"):
            if Path(f"/Applications/{app}.app").exists():
                subprocess.Popen(["open", "-na", app, "--args", f"--app={url}", "--window-size=420,700"])
                return app
    webbrowser.open(url)
    return "your browser"


def text_chat(cfg) -> int:
    """jobagent voice --text: the same conversation, typed in the terminal."""
    assistant = Assistant(cfg, notify=lambda text: print(f"\nagent> {text}\nyou> ", end="", flush=True))
    print("Type to the agent. Say help for ideas; quit to leave.")
    while True:
        try:
            said = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if said.lower() in ("quit", "exit"):
            break
        for reply in assistant.handle(said):
            print(f"agent> {reply}")
    wait(assistant, timeout=0)
    return 0
