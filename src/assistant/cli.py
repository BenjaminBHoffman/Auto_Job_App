"""The ``assistant`` command (spec §7.8).

Every command handles a configuration problem by printing it and exiting with code 2, never with a traceback. The
global options are ``--home`` and ``-v``. Changes made here are attributed to ``terminal`` in the action log.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
import threading
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from urllib.parse import urlsplit

from .core.actionlog import ActionLog, format_records
from .core.doctor import run_doctor
from .core.fsutil import PRIVATE
from .core.goals import GoalError, Goals
from .core.memory import Memory, NoteError
from .core.remote import RemoteError, tailscale_hostname
from .core.services import Services, start
from .core.settings import ConfigError, Home, init_home, load_settings, resolve_home
from .core.telemetry import Telemetry, format_report
from .core.yamledit import YamlEditError, set_scalar

Out = Callable[[str], None]


def main(argv: Sequence[str] | None = None, *, out: Out = print, ask: Callable[[str], str] = input) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING, format="%(message)s")
    home = resolve_home(args.home)
    try:
        return int(args.handler(home, args, out, ask) or 0)
    except (ConfigError, YamlEditError) as exc:
        print(f"Configuration problem: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="assistant", description="A personal, local-first assistant.")
    parser.add_argument("--home", help="the home folder (default: $ASSISTANT_HOME, else ~/assistant-home)")
    parser.add_argument("-v", "--verbose", action="store_true", help="show details while working")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, handler: Callable[..., int | None], text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=text, description=text)
        sub.set_defaults(handler=handler)
        return sub

    command("init", _init, "Create the home folder and its starter files.").add_argument(
        "--launch-agents", action="store_true", help="also write the LaunchAgents to ~/Library/LaunchAgents")
    command("doctor", lambda home, args, out, ask: run_doctor(home, out=out), "Check that everything works.")
    voice = command("voice", _voice, "Open the voice window's server, or chat in Terminal.")
    mode = voice.add_mutually_exclusive_group(required=True)
    mode.add_argument("--serve", action="store_true", help="run the voice server (as the LaunchAgent does)")
    mode.add_argument("--text", action="store_true", help="the same conversation, typed in Terminal")
    command("brief", _brief, "Give the morning brief.").add_argument("--print", action="store_true",
                                                                       help="print it without delivering it")
    memory = command("memory", _memory, "List, add, forget, or edit memories.")
    memory.add_argument("action", nargs="?", default="list", choices=["list", "add", "forget", "edit"])
    memory.add_argument("text", nargs="*")
    memory.add_argument("--yes", action="store_true", help="forget without asking")
    log = command("log", _log, "Show the action log.")
    log.add_argument("--days", type=float)
    log.add_argument("--plugin")
    command("telemetry", _telemetry, "Turn telemetry on or off, or show its report.").add_argument(
        "action", choices=["on", "off", "report"])
    command("plugins", _plugins, "List the capabilities and any that failed to load.")
    command("migrate", _migrate, "Copy an old job-agent home into this one.").add_argument("old_home")
    command("remote", _remote, "Set up or show remote access.").add_argument("action", choices=["setup", "status"])
    devices = command("devices", _devices, "List, pair, add, or remove devices.")
    devices.add_argument("action", nargs="?", default="list", choices=["list", "pair", "add", "remove"])
    devices.add_argument("name", nargs="*")
    persona = command("persona", _persona, "List personas, check one, or list the engine's built-in voices.")
    persona.add_argument("action", nargs="?", default="list", choices=["list", "check", "voices"])
    persona.add_argument("name", nargs="?")
    command("duplex", _duplex, "Run the live conversation engine (PersonaPlex) on this Mac.").add_argument(
        "action", choices=["serve"])
    goals = command("goals", _goals, "List, add, or close goals.")
    goals.add_argument("action", nargs="?", default="list", choices=["list", "add", "done", "drop"])
    goals.add_argument("text", nargs="*")
    goals.add_argument("--target", type=int)
    goals.add_argument("--metric")
    goals.add_argument("--due")
    command("watch", _watch, "Check every capability for news.").add_argument("--once", action="store_true")
    learn = command("learn", _learn, "Show, accept, or dismiss learning suggestions.")
    learn.add_argument("--accept", type=int)
    learn.add_argument("--dismiss", type=int)
    command("artifacts", _artifacts, "List the reports.")
    try:
        from .plugins.jobs import cli as jobs_cli
    except ImportError as exc:
        logging.getLogger(__name__).debug("The jobs commands aren't available: %s", exc)
    else:
        jobs_cli.register(commands)
    try:
        from .plugins.research import cli as research_cli
    except ImportError as exc:
        logging.getLogger(__name__).debug("The research commands aren't available: %s", exc)
    else:
        research_cli.register(commands)
    return parser


def _init(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    from .voice.persona import init_personas

    created = init_home(home)
    created += init_personas(home)
    Memory(home.memory_db, home.memory_md)
    for path in created:
        out(f"Created {path}")
    if not created:
        out(f"Everything was already in {home.root}; nothing was changed.")
    if args.launch_agents:
        from .core.launchd import LaunchdError, find_programs, write_agents

        try:
            settings = load_settings(home)
            written = write_agents(find_programs(home.root), Path.home() / "Library" / "LaunchAgents",
                                   learning=settings.learning.enabled, duplex=settings.voice.duplex)
        except LaunchdError as exc:
            out(str(exc))
            return 1
        out("Wrote these LaunchAgents (each checked to be a valid plist). Load them with:")
        for path in written:
            out(f"  launchctl bootstrap gui/$(id -u) {path}")
        return 0
    out(f"Next: put your OpenAI key in {home.env}, then run `assistant doctor`.")
    return 0


def _voice(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    from .voice.app import serve, text_chat

    services = start(home)
    if args.serve:
        serve(services, say=out)
    else:
        text_chat(services, read=ask, write=out)
    return 0


def _brief(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    from .core import brief as brief_module

    services = start(home)
    made = brief_module.compose(plugins=services.plugins, goals=services.goals, metrics=services.metrics(),
                                artifacts=services.artifacts, state_path=home.brief, name=services.settings.user_name)
    if args.print:
        out(made.show)
        return 0
    where = brief_module.deliver(made, briefs=home.briefs, state_path=home.brief,
                                 push=lambda say, show: brief_module.push_to_window(home.voice, say, show),
                                 notify=lambda title, text: services.notifier.send(title, text))
    out("The brief was spoken in the open window." if where == "window" else
        "No window was open, so the brief went out as a notification.")
    return 0


def _memory(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    memory = Memory(home.memory_db, home.memory_md, log=ActionLog(home.actions))
    text = " ".join(args.text).strip()
    try:
        if args.action == "add":
            note = memory.add(text)
            out(f"Remembered ({note.id}): {note.text}")
        elif args.action == "forget":
            note = memory.get(int(text)) if text.isdigit() else memory.best_match(text)
            if note is None:
                out("No note matches that.")
                return 1
            if not args.yes and ask(f"Forget \"{note.text}\"? [y/N] ").strip().lower() not in ("y", "yes"):
                out("Kept it.")
                return 0
            memory.forget(note.id)
            out("Forgotten.")
        elif args.action == "edit":
            number, _, new_text = text.partition(" ")
            if not number.isdigit() or not new_text.strip():
                out("Usage: assistant memory edit ID NEW TEXT")
                return 1
            out(f"Changed: {memory.edit(int(number), new_text).text}")
        else:
            notes = memory.all()
            out("\n".join(f"{note.id}. {note.text}" for note in notes) if notes else "No memories yet.")
    except NoteError as exc:
        out(str(exc))
        return 1
    return 0


def _log(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    out(format_records(ActionLog(home.actions).read(days=args.days, plugin=args.plugin)))
    return 0


def _telemetry(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    settings = load_settings(home)
    if args.action == "report":
        out(format_report(Telemetry(home.telemetry, enabled=settings.telemetry.enabled).report()))
        return 0
    set_scalar(home.assistant_yaml, ["telemetry", "enabled"], args.action == "on")
    ActionLog(home.actions).record("core", "tracking", enabled=args.action == "on")
    out(f"Telemetry is {args.action}. The voice server picks it up when it restarts.")
    return 0


def _plugins(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    services = start(home)
    for plugin in services.plugins:
        out(f"{plugin.name}: {plugin.title}")
    for warning in services.warnings:
        out(f"Not loaded: {warning}")
    return 1 if services.warnings else 0


def _migrate(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    old = Path(args.old_home).expanduser()
    if not old.is_dir():
        raise ConfigError(f"{old} isn't a folder; give the old job-agent's home.")
    copied = 0
    for part in ("config", "data"):
        for source in sorted((old / part).rglob("*")) if (old / part).exists() else []:
            target = home.root / part / source.relative_to(old / part)
            if source.is_file() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                copied += 1
    if (old / ".env").exists() and not home.env.exists():
        shutil.copy2(old / ".env", home.env)
        home.env.chmod(PRIVATE)
        copied += 1
    out(f"Copied {copied} file{'s' if copied != 1 else ''}; files that already existed were left as they were.")
    return 0


def _remote(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    settings = load_settings(home)
    if args.action == "status":
        state = "on" if settings.remote.enabled else "off"
        out(f"Remote access is {state}{' at https://' + settings.remote.hostname if settings.remote.hostname else ''}.")
        logins = ", ".join(settings.remote.allowed_logins) or "any tailnet member with a device key"
        out(f"Allowed: {logins}.")
        return 0
    try:
        hostname = tailscale_hostname()
    except RemoteError as exc:
        out(str(exc))
        return 1
    set_scalar(home.assistant_yaml, ["remote", "hostname"], hostname)
    set_scalar(home.assistant_yaml, ["remote", "enabled"], True)
    ActionLog(home.actions).record("remote", "setup", hostname=hostname)
    out(f"Remote access is on for https://{hostname}/.")
    out(f"Next: run `tailscale serve --bg {settings.voice.port}`, then pair each device with `assistant devices pair`.")
    return 0


def _devices(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    services = start(home)
    name = " ".join(args.name).strip()
    try:
        if args.action == "pair":
            out(f"Pairing code: {services.devices.start_pairing()} (it works once, for 10 minutes).")
        elif args.action == "add":
            out(f"Key for {name} (shown only now): {services.devices.add(name)}")
        elif args.action == "remove":
            out(f"Removed {name}." if services.devices.remove(name) else f"There's no device called {name}.")
        else:
            devices = services.devices.list()
            out("\n".join(f"{d.name} ({d.kind}), last seen {d.last_seen or 'never'}" for d in devices) or "No devices.")
    except RemoteError as exc:
        out(str(exc))
        return 1
    return 0


def _goals(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    services = start(home)
    goals: Goals = services.goals
    text = " ".join(args.text).strip()
    try:
        if args.action == "add":
            goal = goals.add(text, metrics=services.metrics(), target=args.target, metric=args.metric, due=args.due)
            out(f"Goal {goal.id}: {goal.text}")
        elif args.action in ("done", "drop"):
            goal = goals.close(int(text), "done" if args.action == "done" else "dropped")
            out(f"Goal {goal.id} is {goal.status}.")
        else:
            out(goals.summary(services.metrics()) or "No goals yet.")
    except (GoalError, ValueError) as exc:
        out(str(exc))
        return 1
    return 0


def _watch(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    from .voice.app import watcher

    services: Services = start(home)
    watch = watcher(services)
    if args.once:
        found = watch.check()
        out(f"{len(found)} new event{'s' if len(found) != 1 else ''}.")
        return 0
    stopping = threading.Event()
    try:
        watch.run(services.settings.triggers.interval_minutes, stopping)
    except KeyboardInterrupt:
        stopping.set()
    return 0


def _learn(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    services = start(home)
    if services.learning is None:
        out("Learning is off. Turn it on with learning.enabled in assistant.yaml.")
        return 0
    reply = services.learning.decide("accept" if args.accept else "dismiss", args.accept or args.dismiss) \
        if (args.accept or args.dismiss) else services.learning.describe()
    out(reply.show or reply.say)
    return 0


def _artifacts(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    services = start(home)
    reply = services.artifacts.describe(limit=20)
    out(reply.show or reply.say)
    return 0


def main_entry() -> None:
    """The console script: exit with ``main``'s status."""
    raise SystemExit(main())


def _persona(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str]) -> int:
    from .voice.persona import list_personas, load_persona

    current = load_settings(home).voice.persona
    if args.action == "voices":
        url = urlsplit(load_settings(home).voice.duplex_url)
        try:
            with urllib.request.urlopen(f"http://{url.hostname}:{url.port or 8998}/api/status", timeout=5) as reply:
                voices = json.load(reply).get("voices") or []
        except (OSError, ValueError):
            out("The conversation engine isn't running; start it with `assistant duplex serve`.")
            return 1
        out("Built-in voices: " + ", ".join(str(voice) for voice in voices))
        return 0
    names = [args.name or current] if args.action == "check" else list_personas(home)
    if not names:
        out("There are no personas yet; run `assistant init`.")
        return 1
    failed = False
    for slug in names:
        try:
            persona = load_persona(home, slug)
        except ConfigError as exc:
            out(f"✗ {slug}: {exc}")
            failed = True
            continue
        source = "your recording" if persona.recording is not None else f"the built-in voice {persona.engine_voice}"
        mark = "*" if slug == current else " "
        out(f"{mark} {slug}: {persona.name}, speaking with {source}")
    return 1 if failed else 0


def _duplex(home: Home, args: argparse.Namespace, out: Out, ask: Callable[[str], str],
            run: Callable[[list[str]], None] | None = None) -> int:
    """Start the PersonaPlex engine in its own environment, with each persona recording offered as a voice."""
    from .voice.persona import list_personas, load_persona

    settings = load_settings(home)
    artifact = Path(settings.voice.duplex_artifact).expanduser()
    python = artifact / ".venv" / "bin" / "python"
    if not python.exists():
        out(f"PersonaPlex Edge isn't set up in {artifact}; follow \"Live conversation\" in docs/SETUP.md.")
        return 1
    host = Path(__file__).resolve().parent / "voice" / "duplex_host.py"
    command = [str(python), str(host), "--artifact", str(artifact), "--cache", str(home.data / "voices"),
               "--port", str(urlsplit(settings.voice.duplex_url).port or 8998)]
    for slug in list_personas(home):
        try:
            persona = load_persona(home, slug)
        except ConfigError as exc:
            out(f"Skipping the persona {slug}: {exc}")
            continue
        if persona.recording is not None:
            command += ["--voice", f"{persona.engine_voice}={persona.recording}"]
    (run or (lambda argv: os.execv(argv[0], argv)))(command)
    return 0
