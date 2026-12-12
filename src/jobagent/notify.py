"""Getting your attention when the agent needs you: a desktop notification, and optionally your phone via ntfy.sh."""
from __future__ import annotations

import logging
import platform
import shutil
import subprocess
from typing import Callable

import httpx

log = logging.getLogger(__name__)


def make_notifier(settings: dict) -> Callable[[str, str], None]:
    cfg = settings.get("notify") or {}

    def notify(title: str, message: str) -> None:
        log.warning("%s: %s", title, message)
        print("\a", end="", flush=True)                   # terminal bell
        if cfg.get("desktop", True):
            _desktop(title, message)
        if topic := cfg.get("ntfy_topic"):
            try:
                httpx.post(f"https://ntfy.sh/{topic}", content=message.encode(), headers={"Title": title}, timeout=10)
            except httpx.HTTPError as e:
                log.debug("ntfy failed: %s", e)

    return notify


def _desktop(title: str, message: str) -> None:
    system = platform.system()
    try:
        if system == "Darwin":
            def quoted(s: str) -> str:
                return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'
            subprocess.run(["osascript", "-e", f"display notification {quoted(message)} with title {quoted(title)}"],
                           timeout=5, check=False, capture_output=True)
        elif system == "Linux" and shutil.which("notify-send"):
            subprocess.run(["notify-send", title, message], timeout=5, check=False, capture_output=True)
        elif system == "Windows":
            script = ("[void][System.Reflection.Assembly]::LoadWithPartialName('System.Windows.Forms');"
                      "$n=New-Object System.Windows.Forms.NotifyIcon;$n.Icon=[System.Drawing.SystemIcons]::Information;"
                      f"$n.Visible=$true;$n.ShowBalloonTip(10000,'{title.replace(chr(39), '')}',"
                      f"'{message.replace(chr(39), '')}','Info');Start-Sleep -s 10;$n.Dispose()")
            subprocess.Popen(["powershell", "-NoProfile", "-Command", script],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        log.debug("desktop notification failed: %s", e)
