"""Notifications: macOS banners, and ntfy.sh on the owner's phone when a topic is set (FR-E5).

Guarantees:
- Banners go through ``osascript`` with the title and message passed as arguments, never spliced into the script, so
  no text can break out of it.
- ntfy messages are posted to ``https://ntfy.sh/<topic>`` with a 10 s timeout; anyone who knows the topic can read
  it, so the topic should be long and private.
- ``send`` never raises: it returns the problems it met, so a failing channel never stops the work that called it.

Security assumptions: callers pass text meant for the owner's eyes (replies, summaries), never secrets or codes.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from . import net

NTFY_URL = "https://ntfy.sh"
_SCRIPT = ["-e", "on run argv", "-e", "display notification (item 1 of argv) with title (item 2 of argv)", "-e",
           "end run"]


class Notifier:
    def __init__(
        self,
        *,
        desktop: bool = True,
        ntfy_topic: str | None = None,
        ntfy_url: str = NTFY_URL,
        osascript: str = "osascript",
        run: Callable[..., Any] = subprocess.run,
        request: Callable[..., net.HttpResponse] = net.request,
    ) -> None:
        self.desktop = desktop
        self.ntfy_topic = ntfy_topic
        self._ntfy_url = ntfy_url.rstrip("/")
        self._osascript = osascript
        self._run = run
        self._request = request

    def send(self, title: str, message: str, *, link: str = "", urgent: bool = False) -> list[str]:
        problems = []
        if self.desktop:
            try:
                done = self._run([self._osascript, *_SCRIPT, message[:400], title[:80]], capture_output=True,
                                 text=True, timeout=10, check=False)
                if done.returncode != 0:
                    problems.append("macOS didn't show the notification; check System Settings > Notifications.")
            except (OSError, subprocess.TimeoutExpired):
                problems.append("macOS notifications aren't available here (osascript didn't run).")
        if self.ntfy_topic:
            headers = {"Title": title[:80], "Priority": "high" if urgent else "default"}
            if link:
                headers["Click"] = link
            try:
                response = self._request("POST", f"{self._ntfy_url}/{quote(self.ntfy_topic, safe='')}", timeout=10,
                                         body=message[:2000].encode("utf-8"), headers=headers)
                if response.status != 200:
                    problems.append(f"ntfy.sh answered {response.status}; check notify.ntfy_topic.")
            except net.NetError as exc:
                problems.append(f"ntfy.sh couldn't be reached: {exc}")
        return problems
