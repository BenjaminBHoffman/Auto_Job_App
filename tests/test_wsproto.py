"""The WebSocket layer (RFC 6455) used for live conversation."""

from __future__ import annotations

import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from assistant.voice.wsproto import BINARY, TEXT, WebSocket, WebSocketError, accept_key, connect, upgrade


class EchoServer:
    """A standard-library HTTP server that upgrades /echo and echoes every message back."""

    def __enter__(self) -> EchoServer:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                try:
                    ws = upgrade(self, protocol="assistant" if self.headers.get("Sec-WebSocket-Protocol") else "")
                except WebSocketError:
                    self.send_error(400)
                    return
                while (message := ws.receive()) is not None:
                    kind, payload = message
                    if kind == TEXT and payload == b"bye":
                        ws.close()
                        return
                    (ws.send_text if kind == TEXT else ws.send_bytes)(
                        payload.decode() if kind == TEXT else payload)  # type: ignore[operator]

            def log_message(self, format: str, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.server.server_address[1]}/echo"


class HandshakeTests(unittest.TestCase):
    def test_the_accept_key_matches_the_rfc_example(self) -> None:
        self.assertEqual(accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_a_plain_http_request_is_not_upgraded(self) -> None:
        with EchoServer() as server, self.assertRaises(WebSocketError):
            connect(server.url.replace("/echo", "/echo?x=1").replace("ws://", "http://"))


class RoundTripTests(unittest.TestCase):
    def test_text_binary_large_and_protocol_round_trip(self) -> None:
        with EchoServer() as server:
            ws = connect(server.url, protocols=("assistant", "token-abc"))
            self.assertEqual(ws.protocol, "assistant")
            ws.send_text("héllo")
            self.assertEqual(ws.receive(), (TEXT, "héllo".encode()))
            for size in (0, 125, 126, 70_000):
                data = bytes(range(256)) * (size // 256) + bytes(size % 256)
                ws.send_bytes(data)
                self.assertEqual(ws.receive(), (BINARY, data))
            ws.send_json({"type": "stop"})
            self.assertEqual(ws.receive_json(), {"type": "stop"})
            ws.send_text("bye")
            self.assertIsNone(ws.receive())
            self.assertTrue(ws.closed)

    def test_fragments_are_reassembled_and_pings_answered(self) -> None:
        left, right = socket.socketpair()
        client = WebSocket(left.makefile("rb"), left.sendall, client=True)
        server = WebSocket(right.makefile("rb"), right.sendall, client=False)
        mask = b"\x01\x02\x03\x04"

        def frame(fin: bool, opcode: int, payload: bytes) -> bytes:
            masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            return bytes([(0x80 if fin else 0) | opcode, 0x80 | len(payload)]) + mask + masked

        left.sendall(frame(False, TEXT, b"hel") + frame(True, 0x9, b"ping!") + frame(True, 0x0, b"lo"))
        self.assertEqual(server.receive(), (TEXT, b"hello"))
        self.assertEqual(client._frame(), (True, 0xA, b"ping!"))
        left.close()
        right.close()

    def test_masking_rules_and_size_limits_are_enforced(self) -> None:
        left, right = socket.socketpair()
        server = WebSocket(right.makefile("rb"), right.sendall, client=False, max_message=10)
        left.sendall(bytes([0x82, 0x03]) + b"abc")
        self.assertIsNone(server.receive(), "an unmasked client frame is refused")
        left.close()
        right.close()
        left, right = socket.socketpair()
        server = WebSocket(right.makefile("rb"), right.sendall, client=False, max_message=10)
        client = WebSocket(left.makefile("rb"), left.sendall, client=True)
        client.send_bytes(b"x" * 11)
        self.assertIsNone(server.receive(), "an oversized message ends the connection")
        left.close()
        right.close()
