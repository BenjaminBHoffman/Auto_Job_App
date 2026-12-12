"""The `jobagent` command."""
from __future__ import annotations

import argparse
import logging
import subprocess
import sys
from datetime import datetime
from importlib import resources
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import __version__, doctor, llm
from .config import ConfigError, Paths, init_home, load, load_dotenv, resolve_home
from .control import RunInProgress
from .history import History

log = logging.getLogger("jobagent")


def _setup_logging(paths: Paths, verbose: bool) -> None:
    paths.logs.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    to_file = RotatingFileHandler(paths.logs / "agent.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    to_file.setFormatter(fmt)
    to_screen = logging.StreamHandler()
    to_screen.setFormatter(logging.Formatter("%(message)s"))
    to_screen.setLevel(logging.DEBUG if verbose else logging.INFO)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.handlers[:] = [to_file, to_screen]
    for noisy in ("httpx", "httpcore", "anthropic", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jobagent", description="A personal job-application agent.")
    p.add_argument("--home", help="folder holding config/ and data/ (default: $JOBAGENT_HOME or the current folder)")
    p.add_argument("-v", "--verbose", action="store_true", help="show debug output")
    p.add_argument("--version", action="version", version=f"jobagent {__version__}")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create config/ from the examples, and data/")
    sub.add_parser("doctor", help="check configuration, models, browser, and permissions")
    sub.add_parser("discover", help="find and rank postings without applying; writes a digest to data/digests/")
    run = sub.add_parser("run", help="discover, rank, tailor, and apply")
    run.add_argument("--limit", type=int, help="stop after this many applications")
    run.add_argument("--attended", action="store_true",
                     help="you're at the computer: ignore active hours, allow the browser agent, confirm in the terminal")
    apply = sub.add_parser("apply", help="apply to one posting by its URL")
    apply.add_argument("url")
    apply.add_argument("--attended", action="store_true", help="allow the browser agent for sites with no adapter")
    apply.add_argument("--force", action="store_true", help="apply even if you've already applied to this posting")
    done = sub.add_parser("applied", help="list your applications, or record ones you made without the agent")
    done.add_argument("url", nargs="?", help="a posting you applied to yourself")
    done.add_argument("--company", help="record one by company and title, when there's no URL")
    done.add_argument("--title", default="", help="the role, with --company")
    done.add_argument("--csv", help="import past applications: a CSV with company and title columns, "
                                    "and optionally url and date")
    done.add_argument("--scan-email", action="store_true", help="check your inbox for confirmation emails now")
    done.add_argument("--days", type=int, default=30, help="how far back to list (default 30)")
    sub.add_parser("review", help="open the review screen in your browser")
    login = sub.add_parser("login", help="open the agent's browser to sign in to a site (Gmail, an ATS) yourself")
    login.add_argument("url")
    sub.add_parser("status", help="show application counts, adapter trust, and recent activity")
    voice = sub.add_parser("voice", help="talk to the agent: opens the voice window")
    voice.add_argument("--serve", action="store_true", help="run the voice server without opening a window")
    voice.add_argument("--text", action="store_true", help="talk by typing in this terminal, without a microphone")
    pause = sub.add_parser("pause", help="stop applying for a while; searching and your review queue keep working")
    pause.add_argument("--days", type=float, default=1, help="how long (default 1 day)")
    sub.add_parser("resume", help="start applying again after a pause")
    ev = sub.add_parser("evaluate", help="compare models on your own data before switching a step")
    ev.add_argument("--model", action="append", default=[],
                    help="a model to compare with your current ones, such as kev/default (repeat for more)")
    ev.add_argument("--step", choices=["mapping", "claims", "both"], default="both")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    paths = Paths(resolve_home(args.home))
    load_dotenv(paths.home / ".env")
    llm.configure_from_env()                 # server addresses and the claude path may come from .env
    if args.command == "init":
        created = init_home(paths)
        print("\n".join(f"created {p}" for p in created) or "config/ already exists; nothing overwritten")
        print("\nNext: fill in config/profile.yaml and config/master_resume.yaml, review config/settings.yaml, "
              "then run `jobagent doctor`.")
        return 0
    _setup_logging(paths, args.verbose)
    if args.command == "doctor":
        return doctor.run(paths)
    if args.command == "review":
        app = resources.files("jobagent") / "review_app.py"
        return subprocess.call([sys.executable, "-m", "streamlit", "run", str(app), "--theme.base=light",
                                "--theme.primaryColor=#1F5F8B", "--", "--home", str(paths.home)])
    try:
        cfg = load(paths)
    except ConfigError as e:
        print(f"Configuration problem: {e}")
        return 2
    if args.command == "login":
        return _login(cfg, args.url)
    if args.command == "voice":
        return _voice(cfg, args)
    if args.command == "evaluate":
        from . import evaluate
        steps = ("mapping", "claims") if args.step == "both" else (args.step,)
        print(evaluate.table(evaluate.run(cfg, args.model, steps), cfg))
        return 0
    if args.command in ("pause", "resume"):
        from . import control
        if args.command == "resume":
            control.resume(paths.data)
            print("Resumed: the next run applies again.")
        else:
            until = control.pause(paths.data, args.days)
            print(f"Paused until {datetime.fromtimestamp(until):%A %B %d, %H:%M}. Runs only search until then.")
        return 0
    history = History(paths.db)
    try:
        if args.command == "status":
            return _status(history)
        if args.command == "applied":
            return _applied(cfg, history, args)
        from .pipeline import Runner          # imported here so `init` and `doctor` work before setup is done
        runner = Runner(cfg, history)
        if args.command == "discover":
            ranked = runner.rank(runner.discover())
            path = runner.write_digest(ranked)
            for score, job, fit in ranked[:30]:
                print(f"{score:>3}  {job.company[:24]:<24}  {job.title[:52]:<52}  {job.ats}")
            print(f"\n{len(ranked)} postings. Digest: {path}")
            return 0
        if args.command == "run":
            try:
                decisions = runner.run(apply=True, limit=args.limit, attended=args.attended)
            except RunInProgress:
                print("Another run is in progress (perhaps the scheduled one). Try again when it finishes.")
                return 3
            counts = {a: sum(d.action == a for d in decisions) for a in ("submit", "review", "skip")}
            print(f"\nSubmitted {counts['submit']}, sent {counts['review']} to your review queue, "
                  f"skipped {counts['skip']}. Review with `jobagent review`.")
            return 0
        if args.command == "apply":
            try:
                decision = runner.apply_url(args.url, attended=args.attended, force=args.force)
            except RunInProgress:
                print("Another run is in progress (perhaps the scheduled one). Try again when it finishes.")
                return 3
            print(f"{decision.action}: {'; '.join(decision.reasons) or 'submitted'}")
            return 0
    finally:
        history.close()
    return 1


def _status(history: History) -> int:
    counts = history.counts()
    print("Applications: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none yet"))
    trust = history.trust()
    if trust:
        print("Clean reviews by adapter: " + ", ".join(f"{k} {v}" for k, v in sorted(trust.items())))
    print()
    for ts, status, adapter, company, title, url in history.recent():
        print(f"{datetime.fromtimestamp(ts):%Y-%m-%d %H:%M}  {status:<9}  {adapter:<13}  {company[:22]:<22}  "
              f"{title[:44]}")
    return 0


def _applied(cfg, history: History, args) -> int:
    from . import accounts, applied, discovery
    if args.csv:
        recorded, skipped = applied.import_csv(cfg.paths, history, Path(args.csv))
        print(f"Recorded {recorded} applications; skipped {skipped} (already recorded, or no company).")
    elif args.url or args.company:
        if args.url and not args.company:
            job = discovery.job_from_url(args.url, cfg.watchlist)   # reads the company and title from the posting
            company, title = job.company, job.title
        else:
            company, title = args.company, args.title
        done = applied.record_outside(cfg.paths, history, company, title, args.url or "", "you")
        print(f"Recorded: {done}" if done else f"Already recorded: {company}: {title}")
    elif args.scan_email:
        alerts = cfg.settings["sources"].get("email_alerts")
        password = accounts.imap_password(alerts["user"]) if alerts else None
        if password is None:
            print("Set up email_alerts in settings.yaml and its keychain password first (docs/SETUP.md step 7).")
            return 2
        found = applied.scan_confirmations(cfg, history, password)
        print("\n".join(f"  {line}" for line in found) or "No new applications found in your inbox.")
    rows = history.applied(args.days)
    print(f"\nApplications in the last {args.days} days: {len(rows)}")
    how = {"you": "by you", "email": "your inbox"}
    for ts, adapter, company, title, url in rows:
        print(f"  {datetime.fromtimestamp(ts):%Y-%m-%d}  {how.get(adapter, 'agent'):<10}  {company[:24]:<24}  "
              f"{title[:50]}")
    return 0


def _voice(cfg, args) -> int:
    from .voice import server as voice
    if args.text:
        return voice.text_chat(cfg)
    port = cfg.settings["voice"]["port"]
    url = f"http://127.0.0.1:{port}/"
    if voice.running(port):
        if not args.serve:
            print(f"The voice window is already running; opening it in {voice.open_window(url)}.")
        return 0
    if not voice.port_free(port):
        print(f"Port {port} is in use by something else. Set voice.port in settings.yaml to a free one.")
        return 2
    server = voice.build(cfg)
    if not server.transcriber.installed():
        print('Speech recognition isn\'t installed, so the window works by typing. To talk: pip install -e ".[voice]"')
    print(f"Voice window at {url}. Keep this running; press Ctrl+C to stop.")
    if not args.serve:
        print(f"Opening it in {voice.open_window(url)}.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
    return 0


def _login(cfg, url: str) -> int:
    from .browser import BrowserSession
    with BrowserSession(cfg.paths, cfg.settings) as session:
        session.page.goto(url)
        input("Sign in in the browser window, then press Enter here to save the session and close it. ")
    return 0
