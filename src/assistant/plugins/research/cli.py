"""``assistant research …`` (spec §7.8): setup, ask, and report."""

from __future__ import annotations

import argparse
import secrets
from collections.abc import Callable

from ...core.fsutil import write_atomic
from ...core.services import start
from ...core.settings import ConfigError, Home
from .config import init_research, load_research_settings
from .plugin import ResearchPlugin

Out = Callable[[str], None]
SEARXNG = """\
# SearXNG settings written by `assistant research setup`.
use_default_settings: true
server:
  secret_key: "{secret}"
  limiter: false
search:
  formats:
    - html
    - json
"""


def register(commands: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    research = commands.add_parser("research", help="Research on the web.", description="Research on the web.")
    sub = research.add_subparsers(dest="research_command", required=True)
    setup = sub.add_parser("setup", help="Write SearXNG's settings and print how to start it.")
    setup.set_defaults(handler=_setup)
    setup.add_argument("--force", action="store_true", help="replace an existing settings.yml")
    ask = sub.add_parser("ask", help="Answer a question from the web, with sources.")
    ask.set_defaults(handler=_ask)
    ask.add_argument("question", nargs="+")
    report = sub.add_parser("deep", aliases=["report"], help="Research a topic in depth and save a report.")
    report.set_defaults(handler=_report)
    report.add_argument("topic", nargs="+")


def _setup(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    init_research(home.root)
    path = home.root / "searxng" / "settings.yml"
    if path.exists() and not args.force:
        out(f"{path} already exists; use --force to replace it.")
    else:
        write_atomic(path, SEARXNG.format(secret=secrets.token_hex(32)))
        out(f"Wrote {path} (JSON on, the limiter off, a new secret).")
    port = load_research_settings(home.root).searxng_url.rsplit(":", 1)[-1].strip("/") or "8090"
    out("Start SearXNG with:")
    out(f"  docker run -d --name searxng --restart unless-stopped -p 127.0.0.1:{port}:8080 "
        f"-v \"{path.parent}:/etc/searxng\" searxng/searxng")
    out("If it's already running, restart it: docker restart searxng")
    return 0


def _plugin(home: Home) -> ResearchPlugin:
    services = start(home)
    plugin = next((p for p in services.plugins if isinstance(p, ResearchPlugin)), None)
    if plugin is None:
        raise ConfigError(f"{home.assistant_yaml}: the research capability isn't loaded; add research to plugins:.")
    return plugin


def _ask(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    reply = _plugin(home).actions()[0].run({"question": " ".join(args.question)})
    if hasattr(reply, "say"):
        out(reply.say)
        if reply.show:
            out(reply.show)
    return 0


def _report(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    reply = _plugin(home).report(" ".join(args.topic))
    out(reply.say)
    if reply.show:
        out(reply.show)
    return 0
