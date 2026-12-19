"""The voice server: the window, its API, and every security check in front of them.

Why (FR-A, FR-D1 to FR-D5, NFR-2.1, NFR-2.2): the window is how the owner talks to the assistant from the Mac, the
iPhone, and the PC. It must be easy to reach from the owner's devices and unusable from anywhere else, including other
websites open in the owner's own browser.

Guarantees:
- It listens only on 127.0.0.1 and refuses to start on any other address; other devices reach it only through
  Tailscale Serve.
- The Host header must be 127.0.0.1 or localhost with this server's port, or the configured tailnet name. Any other
  Host, as in a DNS-rebinding trick, is refused.
- A request counts as remote when its Host is the tailnet name or it carries proxy or Tailscale identity headers
  (``X-Forwarded-For``, ``Forwarded``, ``Tailscale-User-Login``, ...). Serve adds them; a local browser never sends
  them. Whether Serve keeps the original Host isn't documented, so the decision never rests on Host alone. A remote
  request needs a valid device key and, when ``remote.allowed_logins`` is set, an allowed login. Without a key, the
  window is replaced by the pairing page.
- API calls need the per-launch token from the page, compared in constant time. A browser's Origin, when sent, must be
  this server's own, and POSTs from a browser must send one. ``/api/ask`` also takes a device key as a bearer token,
  for Siri Shortcuts. ``/api/push`` is refused for remote requests.
- Every response carries ``X-Content-Type-Options: nosniff``, ``Cache-Control: no-store``,
  ``Referrer-Policy: no-referrer``, and a Content-Security-Policy based on ``default-src 'self'``. The window's code and
  styles are separate files, so no inline script or style is allowed at all; audio may also play from ``blob:`` URLs,
  and no page may be framed.
- Uploads over 25 MB are refused before they're read.
- Reports and the pairing page are rendered with all text escaped; links go only to https:// pages and /artifacts/
  reports.
- ``data/voice.json`` (the port and token, for ``assistant brief``) is chmod 600 and removed when the server stops.
- Requests are attributed in the action log to ``voice`` or ``device:NAME`` (FR-D5).

Security assumptions: the token is readable only by pages from this origin, and must travel in a custom header, so
another website can neither read nor send it. Programs running as the owner on the Mac are trusted as far as the local
window goes, as with any local app; remote use always needs a device key.
"""

from __future__ import annotations

import hmac
import html
import json
import logging
import re
import secrets
import threading
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qs, unquote, urlsplit

from ..core.actionlog import source
from ..core.artifacts import ArtifactNotFound, Artifacts
from ..core.fsutil import PRIVATE, write_json
from ..core.plugin import Reply
from ..core.redact import scrub
from ..core.remote import (
    Device,
    Devices,
    RemoteError,
    device_cookie,
    key_from_authorization,
    key_from_cookie,
    login_allowed,
)
from .engines import Speaker, Transcriber, WakeDetector
from .speech import SpeechError
from .wsproto import WebSocket, WebSocketError, upgrade

log = logging.getLogger(__name__)

MAX_UPLOAD = 25 * 1024 * 1024
CSP = "default-src 'self'; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
_HOST = re.compile(r"[A-Za-z0-9.-]+(?::\d{1,5})?")


def _csp(host: str) -> str:
    """The policy, with this server's own WebSocket address allowed by name (older Safari doesn't count it as
    ``'self'``). ``host`` has already passed the host allow-list; anything unusual just leaves it out."""
    if not _HOST.fullmatch(host):
        return CSP
    return f"{CSP}; connect-src 'self' ws://{host} wss://{host}"


REMOTE_HEADERS = (
    "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded",
    "tailscale-user-login", "tailscale-user-name", "tailscale-user-profile-pic",
)
_SESSION = re.compile(r"[A-Za-z0-9-]{1,64}")
_REPORT_LINK = re.compile(r"/artifacts/[A-Za-z0-9_][A-Za-z0-9_.-]*\.md")
_INLINE = re.compile(
    r"\[(?P<label>[^\]]+)\]\((?P<url>[^)\s]+)\)|\*\*(?P<bold>.+?)\*\*|`(?P<code>[^`]+)`|(?P<bare>https://[^\s<>()]+)"
)
ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><rect width="512" height="512" rx="112" '
    'fill="#16212B"/><circle cx="256" cy="256" r="150" fill="none" stroke="#86B6E6" stroke-width="28"/>'
    '<circle cx="256" cy="256" r="64" fill="#F07196"/></svg>'
)


class Conversation(Protocol):
    """The assistant as the server sees it: requests in, replies out, and its state for the quick replies."""

    def handle(self, text: str, *, spoken: bool) -> list[Reply]: ...

    def status(self) -> Mapping[str, bool]: ...


@dataclass(frozen=True)
class VoiceSettings:
    name: str = "Assistant"
    port: int = 8765
    speak_replies: bool = True
    speech_rate: float = 1.0
    voice_name: str = ""
    follow_up: bool = True
    follow_up_seconds: float = 8
    barge_in: bool = True
    hands_free: bool = False
    tailnet_host: str = ""
    allowed_logins: tuple[str, ...] = ()
    persona: str = ""


@dataclass(frozen=True)
class PushedEvent:
    id: int
    at: str
    say: str
    show: str
    follow_up: bool


class EventFeed:
    """Events for the window to pick up (finished tasks, notifications, the brief), the latest 200."""

    def __init__(self, keep: int = 200) -> None:
        self._lock = threading.Lock()
        self._events: deque[PushedEvent] = deque(maxlen=keep)
        self._last = 0

    def push(self, say: str, show: str = "", follow_up: bool = False) -> PushedEvent:
        with self._lock:
            self._last += 1
            event = PushedEvent(self._last, datetime.now().astimezone().isoformat(timespec="seconds"), say, show,
                                follow_up)
            self._events.append(event)
            return event

    def after(self, event_id: int) -> list[PushedEvent]:
        with self._lock:
            return [event for event in self._events if event.id > event_id]

    @property
    def last_id(self) -> int:
        with self._lock:
            return self._last


class VoiceServer:
    def __init__(
        self,
        conversation: Conversation,
        *,
        settings: VoiceSettings,
        devices: Devices,
        artifacts: Artifacts,
        state_path: Path | None = None,
        transcriber: Transcriber | None = None,
        speaker: Speaker | None = None,
        wake: WakeDetector | None = None,
        duplex: Callable[[WebSocket, Device | None], None] | None = None,
        host: str = "127.0.0.1",
    ) -> None:
        if host != "127.0.0.1":
            raise ValueError(
                "The voice server listens only on 127.0.0.1; other devices reach it through Tailscale Serve."
            )
        self.conversation = conversation
        self.settings = settings
        self.devices = devices
        self.artifacts = artifacts
        self.state_path = state_path
        self.transcriber = transcriber
        self.speaker = speaker
        self.wake = wake
        self.duplex = duplex
        self.token = secrets.token_urlsafe(32)
        self.events = EventFeed()
        self._static = {name: _resource(name) for name in ("page.html", "page.css", "page.js", "wake-worklet.js",
                                                             "duplex-worklet.js", "icon.png")}
        self._httpd = _Server(("127.0.0.1", settings.port), self)
        self._thread: threading.Thread | None = None
        self._stopped = False

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    def start(self) -> None:
        if self.state_path is not None:
            write_json(self.state_path, {"port": self.port, "token": self.token}, mode=PRIVATE)
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.1},
                                        name="voice server", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop serving and remove voice.json. Safe to call more than once."""
        if self._stopped:
            return
        self._stopped = True
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(5)
        if self.state_path is not None:
            self.state_path.unlink(missing_ok=True)

    def push(self, say: str, show: str = "", follow_up: bool = False) -> PushedEvent:
        """Tell the window something: a finished task, a notification, the brief."""
        return self.events.push(say, show, follow_up)

    @property
    def speech_ready(self) -> bool:
        return self.transcriber is not None and bool(getattr(self.transcriber, "available", False))

    @property
    def voice_ready(self) -> bool:
        return self.speaker is not None and bool(getattr(self.speaker, "available", False))

    @property
    def wake_ready(self) -> bool:
        return self.settings.hands_free and self.wake is not None

    def host_allowed(self, host: str) -> bool:
        local = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        tailnet = self.settings.tailnet_host.lower()
        return host in local or (bool(tailnet) and host in (tailnet, f"{tailnet}:443"))

    def is_remote(self, host: str, headers: Message) -> bool:
        tailnet = self.settings.tailnet_host.lower()
        if tailnet and host in (tailnet, f"{tailnet}:443"):
            return True
        return any(headers.get(name) is not None for name in REMOTE_HEADERS)

    def expected_origin(self, host: str, remote: bool) -> str:
        return f"https://{self.settings.tailnet_host.lower()}" if remote else f"http://{host}"

    def state(self) -> dict[str, bool]:
        try:
            status = dict(self.conversation.status())
        except Exception:
            log.exception("Reading the conversation's state failed")
            status = {}
        return {
            "busy": bool(status.get("busy")), "confirming": bool(status.get("confirming")),
            "answering": bool(status.get("answering")), "speech": self.speech_ready, "tts": self.voice_ready,
            "wake": self.wake_ready,
        }

    def converse(self, text: str, *, spoken: bool, device: Device | None) -> dict[str, Any]:
        try:
            with source(f"device:{device.name}" if device else "voice"):
                replies = list(self.conversation.handle(text, spoken=spoken))
        except Exception:
            log.exception("The conversation failed on a request")
            replies = [Reply("Sorry, something went wrong on the Mac.", "The details are in the assistant's log.")]
        return {
            "heard": text,
            "replies": [{"say": r.say, "show": r.show, "follow_up": r.follow_up} for r in replies],
            "state": self.state(),
        }

    def window_page(self) -> str:
        config = {
            "token": self.token, "name": self.settings.name, "speak": self.settings.speak_replies,
            "speech_rate": self.settings.speech_rate, "voice_name": self.settings.voice_name,
            "follow_up": self.settings.follow_up, "follow_up_seconds": self.settings.follow_up_seconds,
            "barge_in": self.settings.barge_in, "after": self.events.last_id, "state": self.state(),
            "duplex": self.duplex is not None, "persona": self.settings.persona,
        }
        page = self._static["page.html"].decode("utf-8")
        return page.replace("{{title}}", html.escape(self.settings.name)).replace("{{config}}", _script_json(config))

    def pairing_page(self, error: str = "") -> str:
        problem = f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ""
        body = (
            "<h1>Pair this device</h1><p>On the Mac, run <code>assistant devices pair</code> and enter the code it "
            f"shows.</p>{problem}<form method=\"post\" action=\"/pair\"><label>Code <input name=\"code\" "
            "autocomplete=\"one-time-code\" autocapitalize=\"characters\" required maxlength=\"9\" "
            "placeholder=\"ABCD-EFGH\"></label><label>Name for this device "
            "<input name=\"name\" required maxlength=\"40\" "
            "placeholder=\"iPhone\"></label><button type=\"submit\">Pair</button></form>"
        )
        return _shell("Pair this device", body)

    def document_page(self, name: str, markdown: str) -> str:
        title = next((line[2:].strip() for line in markdown.splitlines() if line.startswith("# ")), name)
        return _shell(title, f'<p><a href="/">Back to {html.escape(self.settings.name)}</a></p>'
                             f"<article>{render_markdown(markdown)}</article>")

    def static(self, name: str) -> bytes:
        return self._static[name]

    def manifest(self) -> bytes:
        return json.dumps({
            "name": self.settings.name, "short_name": self.settings.name, "start_url": "/", "scope": "/",
            "display": "standalone", "background_color": "#16212B", "theme_color": "#16212B",
            "icons": [{"src": "/icon.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                      {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}],
        }).encode("utf-8")


def render_markdown(markdown: str) -> str:
    """The small Markdown subset reports use, as HTML with every piece of text escaped.

    Headings (#, ##, ###), "- " lists, paragraphs, code blocks, **bold**, `code`, and links. A link is kept only when
    it goes to an https:// page or an /artifacts/ report; anything else stays as plain, escaped text.
    """
    out: list[str] = []
    paragraph: list[str] = []
    in_list = in_code = False

    def close() -> None:
        nonlocal in_list
        if paragraph:
            out.append(f"<p>{'<br>'.join(paragraph)}</p>")
            paragraph.clear()
        if in_list:
            out.append("</ul>")
            in_list = False

    for line in markdown.splitlines():
        if line.startswith("```"):
            if in_code:
                out.append("</code></pre>")
            else:
                close()
                out.append("<pre><code>")
            in_code = not in_code
            continue
        if in_code:
            out.append(html.escape(line) + "\n")
            continue
        heading = re.match(r"(#{1,3})\s+(.*)", line)
        if heading:
            close()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
        elif line.startswith(("- ", "* ")):
            if paragraph:
                out.append(f"<p>{'<br>'.join(paragraph)}</p>")
                paragraph.clear()
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(line[2:])}</li>")
        elif not line.strip():
            close()
        else:
            if in_list:
                out.append("</ul>")
                in_list = False
            paragraph.append(_inline(line.strip()))
    if in_code:
        out.append("</code></pre>")
    close()
    return "".join(out)


def _inline(text: str) -> str:
    parts: list[str] = []
    position = 0
    for found in _INLINE.finditer(text):
        parts.append(html.escape(text[position : found.start()]))
        if found["label"] is not None:
            url = found["url"]
            parts.append(_link(found["label"], url) if _safe_url(url) else html.escape(found.group(0)))
        elif found["bold"] is not None:
            parts.append(f"<strong>{html.escape(found['bold'])}</strong>")
        elif found["code"] is not None:
            parts.append(f"<code>{html.escape(found['code'])}</code>")
        else:
            url = found["bare"]
            trailing = ""
            while url and url[-1] in ".,;:!?":
                url, trailing = url[:-1], url[-1] + trailing
            parts.append(_link(url, url) + html.escape(trailing))
        position = found.end()
    parts.append(html.escape(text[position:]))
    return "".join(parts)


def _safe_url(url: str) -> bool:
    return url.startswith("https://") or bool(_REPORT_LINK.fullmatch(url))


def _link(label: str, url: str) -> str:
    outside = ' rel="noopener noreferrer" target="_blank"' if url.startswith("https://") else ""
    return f'<a href="{html.escape(url)}"{outside}>{html.escape(label)}</a>'


def _shell(title: str, body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
        'content="width=device-width, initial-scale=1"><title>' + html.escape(title) + '</title><link rel="icon" '
        'href="/icon.svg" type="image/svg+xml"><link rel="stylesheet" href="/page.css"></head><body><main '
        'class="plain">' + body + "</main></body></html>"
    )


def _script_json(value: Any) -> str:
    """JSON that is safe inside a <script> element: no character can end the element early."""
    return json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _same(given: str, expected: str) -> bool:
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


def _resource(name: str) -> bytes:
    return resources.files(__package__).joinpath(name).read_bytes()


class _HttpError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], app: VoiceServer) -> None:
        self.app = app
        super().__init__(address, _Handler)

    def handle_error(self, request: Any, client_address: Any) -> None:
        log.debug("A connection to the voice server ended with an error", exc_info=True)


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"
    server_version = "assistant"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:
        log.debug("%s %s", self.command, urlsplit(self.path).path)

    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    @property
    def app(self) -> VoiceServer:
        return self.server.app

    def _dispatch(self) -> None:
        self.route = urlsplit(self.path).path
        try:
            self.host = (self.headers.get("Host") or "").strip().lower()
            if not self.app.host_allowed(self.host):
                raise _HttpError(403, "This address isn't allowed here.")
            self.remote = self.app.is_remote(self.host, self.headers)
            handler = _ROUTES.get((self.command, self.route))
            if handler is not None:
                handler(self)
            elif self.command == "GET" and self.route.startswith("/artifacts/"):
                self._artifact()
            else:
                raise _HttpError(404, "There's nothing here.")
        except _HttpError as exc:
            self.close_connection = True
            self._error(exc.status, str(exc))
        except Exception:
            log.exception("The voice server failed on %s %s", self.command, self.route)
            self.close_connection = True
            self._error(500, "Something went wrong on the Mac; the details are in the assistant's log.")

    def _allowed_login(self) -> None:
        if not login_allowed(self.headers.get("Tailscale-User-Login"), self.app.settings.allowed_logins):
            raise _HttpError(403, "This Tailscale account isn't allowed to use the assistant.")

    def _paired_device(self) -> Device | None:
        """For a remote request, the device its cookie belongs to (after the allow-list); ``None`` when local."""
        if not self.remote:
            return None
        self._allowed_login()
        device = self.app.devices.check(key_from_cookie(self.headers.get("Cookie")))
        if device is None:
            raise _HttpError(401, "Pair this device first: open the assistant's address and enter a pairing code.")
        return device

    def _origin(self, *, required: bool) -> None:
        origin = self.headers.get("Origin")
        if not origin:
            if required:
                raise _HttpError(403, "Requests from a browser must say which page they come from.")
            return
        if origin.lower() != self.app.expected_origin(self.host, self.remote):
            raise _HttpError(403, "Requests from other sites aren't allowed.")

    def _api(self, *, post: bool) -> Device | None:
        self._origin(required=post)
        if not _same(self.headers.get("X-Assistant-Token") or "", self.app.token):
            raise _HttpError(401, "This page is out of date; reload it.")
        return self._paired_device()

    def _read(self, limit: int) -> bytes:
        raw = self.headers.get("Content-Length")
        if raw is None:
            raise _HttpError(411, "Send a Content-Length header.")
        try:
            length = int(raw)
        except ValueError:
            raise _HttpError(400, "The Content-Length header isn't a number.") from None
        if length < 0:
            raise _HttpError(400, "The Content-Length header can't be negative.")
        if length > limit:
            raise _HttpError(413, f"That's larger than the limit of {limit} bytes.")
        return self.rfile.read(length)

    def _json(self, limit: int = 65_536) -> dict[str, Any]:
        try:
            value = json.loads(self._read(limit) or b"{}")
        except ValueError:
            raise _HttpError(400, "That isn't valid JSON.") from None
        if not isinstance(value, dict):
            raise _HttpError(400, "Send a JSON object.")
        return value

    def _send(self, status: int, body: bytes, content_type: str, headers: Mapping[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", _csp(self.headers.get("Host", "")))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, value: Any) -> None:
        self._send(status, json.dumps(value).encode("utf-8"), "application/json")

    def _send_page(self, status: int, page: str) -> None:
        self._send(status, page.encode("utf-8"), "text/html; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        if getattr(self, "route", "").startswith("/api/"):
            self._send_json(status, {"error": message})
        else:
            self._send_page(status, _shell("Assistant", f"<h1>{status}</h1><p>{html.escape(message)}</p>"))

    def _window(self) -> None:
        if self.remote:
            self._allowed_login()
            if self.app.devices.check(key_from_cookie(self.headers.get("Cookie"))) is None:
                self._send_page(200, self.app.pairing_page())
                return
        self._send_page(200, self.app.window_page())

    def _file(self, name: str, content_type: str, *, public: bool) -> None:
        if not public:
            self._paired_device()
        self._send(200, self.app.static(name), content_type)

    def _pair(self) -> None:
        if not self.remote:
            raise _HttpError(404, "Pairing is for other devices; this Mac doesn't need it.")
        self._allowed_login()
        self._origin(required=True)
        form = parse_qs(self._read(4096).decode("utf-8", "replace"))
        try:
            key = self.app.devices.redeem((form.get("code") or [""])[0], (form.get("name") or [""])[0])
        except RemoteError as exc:
            self._send_page(400, self.app.pairing_page(str(exc)))
            return
        self._send(303, b"", "text/plain; charset=utf-8", {"Location": "/", "Set-Cookie": device_cookie(key)})

    def _events(self) -> None:
        self._api(post=False)
        try:
            after = int((parse_qs(urlsplit(self.path).query).get("after") or ["0"])[0])
        except ValueError:
            after = 0
        events = self.app.events.after(after)
        self._send_json(200, {"events": [asdict(event) for event in events], "last": self.app.events.last_id})

    def _state(self) -> None:
        self._api(post=False)
        self._send_json(200, self.app.state())

    def _say(self) -> None:
        device = self._api(post=True)
        text = str(self._json().get("text") or "").strip()[:2000]
        if not text:
            raise _HttpError(400, "There's nothing to say.")
        self._send_json(200, self.app.converse(text, spoken=False, device=device))

    def _audio(self) -> None:
        device = self._api(post=True)
        if not self.app.speech_ready:
            raise _HttpError(
                503, "Speech recognition isn't set up on the Mac; type instead, or run `assistant doctor`."
            )
        audio = self._read(MAX_UPLOAD)
        transcriber = self.app.transcriber
        assert transcriber is not None
        try:
            kind = self.headers.get("Content-Type") or "application/octet-stream"
            heard = transcriber.transcribe(audio, kind).strip()
        except Exception as exc:
            log.exception("Transcribing a recording failed")
            detail = " ".join(str(exc).split())[:160]
            why = detail if isinstance(exc, SpeechError) else f"{type(exc).__name__}: {detail}"
            raise _HttpError(502, f"Speech recognition failed on that recording ({scrub(why)}); please try "
                                  "again.") from None
        if not heard:
            self._send_json(200, {"heard": "", "replies": [{"say": "I didn't catch that.", "show": "",
                                                              "follow_up": False}], "state": self.app.state()})
            return
        self._send_json(200, self.app.converse(heard, spoken=True, device=device))

    def _duplex(self) -> None:
        """Live conversation: the same origin, token, and device checks as every API, then a WebSocket."""
        if self.app.duplex is None:
            raise _HttpError(404, "Live conversation is off; set voice.duplex: true in assistant.yaml.")
        self._origin(required=True)
        offered = [part.strip() for part in (self.headers.get("Sec-WebSocket-Protocol") or "").split(",")]
        if len(offered) != 2 or offered[0] != "assistant" or not _same(offered[1], self.app.token):
            raise _HttpError(401, "This page is out of date; reload it.")
        device = self._paired_device()
        try:
            socket = upgrade(self, protocol="assistant")
        except WebSocketError:
            raise _HttpError(400, "Live conversation needs a WebSocket connection.") from None
        try:
            self.app.duplex(socket, device)
        except Exception:
            log.exception("The live conversation failed")
            socket.close(1011)

    def _tts(self) -> None:
        self._api(post=True)
        text = str(self._json().get("text") or "").strip()[:600]
        audio = None
        if text and self.app.voice_ready:
            speaker = self.app.speaker
            assert speaker is not None
            try:
                audio = speaker.wav(text)
            except Exception:
                log.exception("Voicing a sentence failed")
        if not audio:
            raise _HttpError(503, "The natural voice isn't available for that; the window will use the system voice.")
        self._send(200, audio, "audio/wav")

    def _wake(self) -> None:
        self._api(post=True)
        if not self.app.wake_ready:
            raise _HttpError(404, "Hands-free listening is off.")
        session = self.headers.get("X-Session") or ""
        if not _SESSION.fullmatch(session):
            raise _HttpError(400, "Send an X-Session header with the window's session ID.")
        pcm = self._read(1_048_576)
        detector = self.app.wake
        assert detector is not None
        score, woke = detector.feed(session, pcm)
        self._send_json(200, {"score": round(float(score), 3), "wake": bool(woke)})

    def _ask(self) -> None:
        self._origin(required=False)
        key = key_from_authorization(self.headers.get("Authorization"))
        device = self.app.devices.check(key) if key else None
        if self.remote:
            self._allowed_login()
            if device is None:
                raise _HttpError(401, "Send a device key from `assistant devices add` as Authorization: Bearer <key>.")
        elif device is None and not _same(self.headers.get("X-Assistant-Token") or "", self.app.token):
            raise _HttpError(401, "Send a device key as a bearer token, or the local token.")
        text = str(self._json().get("text") or "").strip()[:2000]
        if not text:
            raise _HttpError(400, "There's nothing to ask.")
        replies = self.app.converse(text, spoken=False, device=device)["replies"]
        self._send_json(200, {
            "say": " ".join(reply["say"] for reply in replies if reply["say"]).strip(),
            "show": "\n\n".join(reply["show"] or reply["say"] for reply in replies).strip(),
        })

    def _push(self) -> None:
        if self.remote:
            raise _HttpError(403, "Pushing to the window works only on the Mac itself.")
        self._origin(required=False)
        if not _same(self.headers.get("X-Assistant-Token") or "", self.app.token):
            raise _HttpError(401, "The token doesn't match the running voice server.")
        body = self._json()
        event = self.app.push(str(body.get("say") or ""), str(body.get("show") or ""), bool(body.get("follow_up")))
        self._send_json(200, {"id": event.id})

    def _artifact(self) -> None:
        self._paired_device()
        name = unquote(self.route[len("/artifacts/") :])
        try:
            markdown = self.app.artifacts.load(name)
        except ArtifactNotFound:
            raise _HttpError(404, "There's no report by that name.") from None
        self._send_page(200, self.app.document_page(name, markdown))


_ROUTES: dict[tuple[str, str], Callable[[_Handler], None]] = {
    ("GET", "/"): _Handler._window,
    ("GET", "/health"): lambda handler: handler._send_json(200, {"ok": True}),
    ("GET", "/manifest.webmanifest"): lambda handler: handler._send(200, handler.app.manifest(),
                                                                     "application/manifest+json"),
    ("GET", "/icon.svg"): lambda handler: handler._send(200, ICON_SVG.encode("utf-8"), "image/svg+xml"),
    ("GET", "/icon.png"): lambda handler: handler._file("icon.png", "image/png", public=True),
    ("GET", "/page.css"): lambda handler: handler._file("page.css", "text/css; charset=utf-8", public=True),
    ("GET", "/page.js"): lambda handler: handler._file("page.js", "text/javascript; charset=utf-8", public=False),
    ("GET", "/wake-worklet.js"): lambda handler: handler._file("wake-worklet.js", "text/javascript; charset=utf-8",
                                                                public=False),
    ("POST", "/pair"): _Handler._pair,
    ("GET", "/duplex-worklet.js"): lambda handler: handler._file("duplex-worklet.js", "text/javascript; charset=utf-8",
                                                                  public=False),
    ("GET", "/api/duplex"): _Handler._duplex,
    ("GET", "/api/events"): _Handler._events,
    ("GET", "/api/state"): _Handler._state,
    ("POST", "/api/say"): _Handler._say,
    ("POST", "/api/audio"): _Handler._audio,
    ("POST", "/api/tts"): _Handler._tts,
    ("POST", "/api/wake"): _Handler._wake,
    ("POST", "/api/ask"): _Handler._ask,
    ("POST", "/api/push"): _Handler._push,
}

