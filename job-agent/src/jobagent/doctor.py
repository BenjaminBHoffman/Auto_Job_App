"""`jobagent doctor`: check everything a run depends on, and say how to fix what's missing."""
from __future__ import annotations

import os
import platform
import re
import urllib.request
from pathlib import Path

from . import accounts, codes, decisions, llm
from .config import Config, ConfigError, Paths, load


def _ok(label: str, detail: str = "") -> tuple[bool, str]:
    return True, f"  ok    {label}" + (f": {detail}" if detail else "")


def _bad(label: str, fix: str) -> tuple[bool, str]:
    return False, f"  FIX   {label}: {fix}"


def _reachable(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            return response.status < 500
    except Exception:
        return False


def _claude_code_checks(models: list[str]) -> list[tuple[bool, str]]:
    import json
    import shutil
    import subprocess
    from pydantic import BaseModel
    if shutil.which(llm._claude_bin()) is None:
        return [_bad("Claude Code", "install the claude command (code.claude.com/docs), then sign in with "
                                    "`claude auth login`")]
    try:
        proc = subprocess.run([llm._claude_bin(), "auth", "status"], capture_output=True, text=True, timeout=60)
        method = json.loads(proc.stdout or "{}").get("authMethod", "none") if proc.returncode == 0 else "none"
    except (OSError, ValueError, subprocess.TimeoutExpired):
        method = "none"
    if method == "none":
        return [_bad("Claude Code sign-in", "run `claude auth login` and sign in with your Claude account")]
    results = [_ok("Claude Code", f"signed in ({method})")]
    if method in ("api_key", "api_key_helper"):
        results.append((True, "  note  Claude Code is using an API key, so claude-code/ steps bill the API, "
                              "not your plan"))

    class Ping(BaseModel):
        prime: bool
    try:                                           # one tiny request, to prove the whole path works
        answer = llm.structured(models[0], "Answer the question.", "Is 7 a prime number?", Ping)
        results.append(_ok("Claude Code request", models[0]) if answer is not None and answer.prime else
                       _bad("Claude Code request", "the test request came back without a usable answer"))
    except RuntimeError as e:
        results.append(_bad("Claude Code request", str(e)))
    return results


def _request_check(label: str, model: str) -> tuple[bool, str]:
    """One tiny structured request (a fraction of a cent), to prove the whole path works."""
    from pydantic import BaseModel

    class Ping(BaseModel):
        prime: bool
    try:
        answer = llm.structured(model, "Answer the question.", "Is 7 a prime number?", Ping, max_tokens=2000)
    except Exception as e:
        return _bad(label, str(e)[:200])
    return _ok(label, model) if answer is not None and answer.prime else \
        _bad(label, f"{model} answered without valid JSON for the agent's schema")


def _openai_checks(models: list[str]) -> list[tuple[bool, str]]:
    if not os.environ.get("OPENAI_API_KEY"):
        return [_bad("OpenAI API key", "put OPENAI_API_KEY=sk-... in ~/job-search/.env (SETUP.md steps 2.3 and 4)")]
    return [_ok("OpenAI API key")] + [_request_check("OpenAI request", m) for m in dict.fromkeys(models)]


def _codex_checks(models: list[str]) -> list[tuple[bool, str]]:
    import shutil
    import subprocess
    from . import openai_models
    if shutil.which(openai_models.codex_bin()) is None:
        return [_bad("Codex CLI", "install it with `npm install --global @openai/codex`, then run `codex login`")]
    try:
        proc = subprocess.run([openai_models.codex_bin(), "login", "status"], capture_output=True, text=True,
                              timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        proc = None
    if proc is None or proc.returncode != 0:
        return [_bad("Codex sign-in", "run `codex login` and choose Sign in with ChatGPT")]
    status = (proc.stdout or proc.stderr).strip().splitlines()
    results = [_ok("Codex", status[0][:80] if status else "signed in")]
    if "api key" in (proc.stdout + proc.stderr).lower():
        results.append((True, "  note  Codex is signed in with an API key, so codex/ steps bill the API, "
                              "not your ChatGPT plan"))
    return results + [_request_check("Codex request", m) for m in dict.fromkeys(models)]


def _structured_checks(models: list[str]) -> list[tuple[bool, str]]:
    """Each local model must return JSON that matches the agent's schemas; some servers ignore the schema."""
    from pydantic import BaseModel

    class Ping(BaseModel):
        prime: bool
    results = []
    for model in dict.fromkeys(models):
        try:
            answer = llm.structured(model, "Answer the question.", "Is 7 a prime number?", Ping, max_tokens=200)
        except Exception:
            continue                           # unreachable: the server check above already says so
        results.append(_ok("structured output", model) if answer is not None and answer.prime else
                       _bad("structured output", f"{model} didn't return valid JSON for a schema; use another model "
                                                 "or server (the agent's local steps rely on it)"))
    return results


def _decision_checks(models: list[str]) -> list[tuple[bool, str]]:
    results = []
    for model in dict.fromkeys(models):
        try:
            answers = decisions.decide(model, "The sky in the photo is blue.",
                                       {"q": {"type": "noul", "instructions": "Is the sky described as blue?"}},
                                       timeout=60)
            ok = isinstance((answers.get("q") or {}).get("noul"), (int, float))
        except RuntimeError:
            ok = False
        results.append(_ok("decision model", f"{model} at {decisions.base_url()}") if ok else
                       _bad("decision model", f"{model} isn't answering at {decisions.base_url()}; start it with: "
                                              "llama serve -hf ggml-org/Kev-4B-GGUF (or set KEV_URL)"))
    return results


def _magnitude_note() -> list[tuple[bool, str]]:
    """If Magnitude is installed, show what it recommends for this machine."""
    import shutil
    import subprocess
    if shutil.which("magnitude") is None:
        return []
    try:
        out = subprocess.run(["magnitude", "models", "recommend", "--limit", "3"], capture_output=True, text=True,
                             timeout=60).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return []
    lines = [line for line in out.splitlines() if line.strip()][:8]
    return [(True, "  note  Magnitude recommends for this machine:")] + [(True, f"          {line}") for line in lines]


def _voice_checks(cfg) -> list[tuple[bool, str]]:
    from .voice import server as voice
    from .voice.speech import Transcriber
    v = cfg.settings["voice"]
    speech = Transcriber(v["speech_model"], v["speech_engine"], v["parakeet_model"])
    if speech.installed():
        results = [_ok("speech recognition", speech.describe())]
    elif speech.engine == "parakeet":
        results = [_bad("speech recognition", 'Parakeet needs an Apple Silicon Mac, ffmpeg (brew install ffmpeg), '
                                              'and pip install -e ".[voice]"')]
    else:
        results = [_bad("speech recognition", 'not installed: pip install -e ".[voice]" (typing works without it)')]
    port = cfg.settings["voice"]["port"]
    if not voice.running(port) and not voice.port_free(port):
        results.append(_bad("voice window", f"port {port} is taken by another program; change voice.port"))
    browsers = [a for a in ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium")
                if Path(f"/Applications/{a}.app").exists()]
    results.append((True, f"  note  voice window opens in {browsers[0] if browsers else 'your default browser'}"))
    return results


def _latex_checks(cfg) -> list[tuple[bool, str]]:
    import shutil
    import tempfile
    from pathlib import Path
    from . import latex_tailor
    engine = cfg.settings["resume"]["engine"]
    if shutil.which(engine) is None:
        return [_bad("LaTeX", f"{engine} isn't installed: install MacTeX (macOS), TeX Live (Linux), or MiKTeX "
                              "(Windows), then open a new terminal")]
    with tempfile.TemporaryDirectory() as tmp:
        built = latex_tailor.compile_tex(cfg.resume_tex, Path(tmp) / "check.pdf", engine)
    if built.error:
        missing = re.search(r"File `([^']+)\.sty' not found", built.error)
        hint = f" (install it: `tlmgr install {missing.group(1)}`, or use the full MacTeX/TeX Live)" if missing else ""
        return [_bad("LaTeX resume", f"config/master_resume.tex doesn't compile: {built.error}{hint}")]
    pages = f"{built.pages} pages; fine for a master, and each tailored version must fit on one" \
        if built.pages > 1 else "1 page"
    return [_ok("LaTeX resume", f"compiles with {engine} ({pages})")]


def run(paths: Paths) -> int:
    results: list[tuple[bool, str]] = []
    try:
        cfg: Config | None = load(paths)
        results.append(_ok("configuration", str(paths.config)))
    except ConfigError as e:
        cfg = None
        results.append(_bad("configuration", str(e)))

    if cfg is not None:
        models = list(cfg.settings["models"].values())
        if cfg.settings["voice"]["enabled"]:
            models.append(cfg.settings["voice"]["model"])
        if cfg.settings["browser_agent"]["enabled"]:
            models.append(cfg.settings["browser_agent"]["model"])
        names = [llm._split(m)[0] for m in models]
        if any(n.startswith(llm.CLAUDE_CODE) for n in names):
            results += _claude_code_checks([m for m in models if llm._split(m)[0].startswith(llm.CLAUDE_CODE)])
        if cfg.settings["browser_agent"]["enabled"] and llm.provider(cfg.settings["browser_agent"]["model"]) != "anthropic":
            results.append(_bad("browser agent", "it uses Claude's browser tool through the API, so give "
                                                 "browser_agent.model an API model such as claude-sonnet-5-5@medium"))
        if any(n.startswith("magnitude/") for n in names):
            url = llm.MAGNITUDE_URL.rstrip("/") + "/models"
            results.append(_ok("Magnitude", url) if _reachable(url) else
                           _bad("Magnitude", f"not reachable at {url}; open the Magnitude app or run: magnitude serve"))
        results += _structured_checks([m for m in models if llm._local_backend(llm._split(m)[0])])
        if decision := [m for m in models if decisions.is_decision(m)]:
            results += _decision_checks(decision)
        results += _magnitude_note()
        if openai := [m for m in models if llm.provider(m) == "openai"]:
            results += _openai_checks(openai)
        if codex := [m for m in models if llm.provider(m) == "codex"]:
            results += _codex_checks(codex)
        if any(llm.provider(m) == "anthropic" for m in models):
            results.append(_ok("Anthropic API key") if os.environ.get("ANTHROPIC_API_KEY") else
                           _bad("Anthropic API key", "set ANTHROPIC_API_KEY (see .env.example)"))
        if any(n.startswith("ollama/") for n in names):
            url = llm.OLLAMA_CHAT_URL.removesuffix("/api/chat") + "/api/tags"
            results.append(_ok("Ollama", url) if _reachable(url) else
                           _bad("Ollama", f"not reachable at {url}; start the Ollama app or `ollama serve`"))
        if any(n.startswith("local/") for n in names):
            url = llm.LOCAL_SERVER_URL.rstrip("/") + "/models"
            results.append(_ok("local model server", url) if _reachable(url) else
                           _bad("local model server", f"not reachable at {url}; start llama-server or LM Studio"))
        if cfg.settings["resume"]["format"] == "latex":
            results += _latex_checks(cfg)
        if cfg.settings["voice"]["enabled"]:
            results += _voice_checks(cfg)
        alerts = cfg.settings["sources"].get("email_alerts")
        if alerts:
            results.append(_ok("IMAP password in keychain") if accounts.imap_password(alerts["user"]) else
                           _bad("IMAP password", f"run: keyring set {accounts.IMAP_SERVICE} {alerts['user']}"))
        if "sms" in cfg.settings["verification"]["sources"]:
            if platform.system() != "Darwin":
                results.append(_bad("texts", "reading texts needs macOS Messages; remove 'sms' from "
                                             "verification.sources"))
            elif codes.MESSAGES_DB.exists() and os.access(codes.MESSAGES_DB, os.R_OK):
                results.append(_ok("Messages database"))
            else:
                results.append(_bad("Messages database", "give the app running the agent Full Disk Access in "
                                                        "System Settings > Privacy & Security"))
        for key, value in (("work_authorization", cfg.profile.get("work_authorization")),
                           ("consents", cfg.profile.get("consents"))):
            unset = [k for k, v in (value or {}).items() if v is None or (isinstance(v, dict) and None in v.values())]
            if unset:
                results.append((True, f"  note  profile {key}: {', '.join(unset)} still null, so those questions "
                                      "will always come to you"))
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            pw.chromium.launch().close()
        results.append(_ok("Playwright Chromium"))
    except Exception as e:
        results.append(_bad("Playwright Chromium", f"run `playwright install chromium` ({type(e).__name__})"))

    print("jobagent doctor\n" + "\n".join(line for _, line in results))
    problems = sum(1 for ok, _ in results if not ok)
    print(f"\n{'Everything looks ready.' if not problems else f'{problems} thing(s) to fix.'}")
    return 1 if problems else 0

