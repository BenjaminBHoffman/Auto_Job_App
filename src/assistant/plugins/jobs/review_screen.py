"""Starting the review screen (FR-G10): Streamlit, on 127.0.0.1 only (NFR-2.1).

Guarantees: the server binds 127.0.0.1:8501 and never another address; ``open_screen`` starts it in the background
when nothing is listening there yet, then opens it in the Mac's browser. Usage statistics are off.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

PORT = 8501
URL = f"http://127.0.0.1:{PORT}/"
APP = Path(__file__).with_name("review_app.py")


def command(home: Path) -> list[str]:
    return [sys.executable, "-m", "streamlit", "run", str(APP), "--server.address", "127.0.0.1", "--server.port",
            str(PORT), "--server.headless", "true", "--browser.gatherUsageStats", "false", "--", "--home", str(home)]


def listening(port: int = PORT) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def open_screen(home: Path, *, start: Callable[[Sequence[str]], Any] | None = None,
                open_url: Callable[[Sequence[str]], Any] | None = None, wait: float = 10) -> str:
    """Start the screen if needed, open it, and return its link."""
    launch = start or (lambda args: subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                     start_new_session=True))
    show = open_url or (lambda args: subprocess.run(args, check=False, timeout=10))
    if not listening():
        launch(command(home))
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and not listening():
            time.sleep(0.2)
    show(["open", URL])
    return URL
