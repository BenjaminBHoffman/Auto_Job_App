"""The LaunchAgents that start the assistant's services at login (spec §3.2, FR-I5, NFR-7.3).

Why: the local model, the voice server, the learning server, the job runs, and the morning brief must start by
themselves and come back if they crash. On a Mac that means one LaunchAgent per service. Generating them in code means
every one is a well-formed plist by construction, and the tests can check each, rather than trusting hand-typed XML.

Guarantees:
- ``com.assistant.llama``, ``com.assistant.voice``, and (with learning on) ``com.assistant.hindsight`` start at login
  and are kept alive; ``com.assistant.jobs`` runs at 10:00, 14:00, and 18:00, and ``com.assistant.brief`` at 08:30.
- Every program path is absolute (launchd doesn't expand ``~`` or search a shell's PATH), and every service gets a
  PATH that includes Homebrew and TeX, plus ``ASSISTANT_HOME``. Output goes to ``$ASSISTANT_HOME/logs``.
- Every server listens on 127.0.0.1 only (NFR-2.1). llama-server gets ``--host 127.0.0.1`` and the flags that keep
  Qwen4's Engram table on the SSD; Hindsight, which listens on every interface by default, gets
  ``HINDSIGHT_API_HOST=127.0.0.1``.
- ``check_plist`` re-reads a written file and lists anything wrong with it.

Security assumptions: the agents run as the owner, from the owner's own files. None holds a secret; keys stay in
``.env`` (chmod 600), which the assistant reads itself.
"""

from __future__ import annotations

import plistlib
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PATH = "/opt/homebrew/bin:/usr/local/bin:/Library/TeX/texbin:/usr/bin:/bin:/usr/sbin:/sbin"
MODEL = "unsloth/Qwen4-35B-A3B-GGUF:UD-IQ4_XS"
SLEEP_IDLE_SECONDS = 600
# --sleep-idle-seconds frees the model's memory after 10 minutes without requests and reloads it on the next one,
# so an idle server costs nearly nothing; health checks don't count as activity. Don't combine it with MTP
# (--spec-type draft-mtp): llama.cpp can fail to reload an MTP model after sleeping.
LLAMA_FLAGS = (
    "-hf", MODEL, "--jinja", "-c", "32768", "-np", "2", "--reasoning-budget", "0",
    "--load-mode", "mmap", "--lazy-mode", "on", "-ot", "per_layer_token_embd=CPU",
    "--sleep-idle-seconds", str(SLEEP_IDLE_SECONDS),
    "--host", "127.0.0.1", "--port", "8080",
)


class LaunchdError(RuntimeError):
    """A program the agents need can't be found. The message says how to install it."""


@dataclass(frozen=True)
class Programs:
    home: Path
    assistant: Path
    llama_server: Path
    hindsight: Path | None = None


def find_programs(home: Path) -> Programs:
    """The programs on this Mac: ``assistant`` next to this Python, the rest from Homebrew or the PATH."""
    assistant = Path(sys.executable).parent / "assistant"
    if not assistant.exists():
        raise LaunchdError(f"`assistant` isn't installed next to {sys.executable}; run `pip install -e .` in the repo.")
    llama = shutil.which("llama-server", path=PATH)
    if llama is None:
        raise LaunchdError("llama-server isn't installed; run `brew install llama.cpp`.")
    hindsight = shutil.which("hindsight-api", path=f"{Path(sys.executable).parent}:{PATH}")
    return Programs(Path(home), assistant, Path(llama), Path(hindsight) if hindsight else None)


def agents(programs: Programs, *, learning: bool = False, duplex: bool = False) -> dict[str, dict[str, Any]]:
    """Every LaunchAgent, by label. Hindsight's is included only when learning is on, and the live conversation
    engine's only when ``voice.duplex`` is on."""
    home, assistant = programs.home, str(programs.assistant)
    found = {
        "com.assistant.llama": _agent("llama", [str(programs.llama_server), *LLAMA_FLAGS], home, keep_alive=True),
        "com.assistant.voice": _agent("voice", [assistant, "voice", "--serve"], home, keep_alive=True),
        "com.assistant.jobs": _agent("jobs", [assistant, "jobs", "run", "--limit", "10"], home,
                                     calendar=[{"Hour": hour, "Minute": 0} for hour in (10, 14, 18)]),
        "com.assistant.brief": _agent("brief", [assistant, "brief"], home, calendar=[{"Hour": 8, "Minute": 30}]),
    }
    if learning:
        if programs.hindsight is None:
            raise LaunchdError("Learning is on, but hindsight-api isn't installed; see docs/SETUP.md.")
        found["com.assistant.hindsight"] = _agent("hindsight", [str(programs.hindsight)], home, keep_alive=True,
                                                  env={"HINDSIGHT_API_HOST": "127.0.0.1"})
    if duplex:
        found["com.assistant.duplex"] = _agent("duplex", [assistant, "duplex", "serve"], home, keep_alive=True)
    return found


def write_agents(programs: Programs, folder: Path, *, learning: bool = False, duplex: bool = False) -> list[Path]:
    """Write each agent to ``folder`` (normally ``~/Library/LaunchAgents``), checking each file as it's written."""
    folder.mkdir(parents=True, exist_ok=True)
    (programs.home / "logs").mkdir(parents=True, exist_ok=True)
    written = []
    for label, plist in agents(programs, learning=learning, duplex=duplex).items():
        path = folder / f"{label}.plist"
        path.write_bytes(plistlib.dumps(plist, fmt=plistlib.FMT_XML))
        path.chmod(0o644)
        problems = check_plist(path.read_bytes(), label)
        if problems:
            raise LaunchdError(f"{path} came out wrong: {'; '.join(problems)}")
        written.append(path)
    return written


def check_plist(data: bytes, label: str) -> list[str]:
    """Everything wrong with a LaunchAgent file; empty when it's well formed and safe to load."""
    try:
        plist = plistlib.loads(data)
    except Exception as exc:
        return [f"it isn't a valid plist ({type(exc).__name__})"]
    if not isinstance(plist, dict):
        return ["it doesn't hold a dictionary"]
    problems = []
    if plist.get("Label") != label:
        problems.append(f"its Label is {plist.get('Label')!r}, not {label!r}")
    arguments = plist.get("ProgramArguments")
    if not isinstance(arguments, list) or not arguments or not all(isinstance(part, str) for part in arguments):
        problems.append("ProgramArguments must be a list of strings")
    elif not arguments[0].startswith("/"):
        problems.append(f"the program {arguments[0]!r} must be an absolute path")
    if "~" in plistlib.dumps(plist).decode("utf-8"):
        problems.append("it contains ~, which launchd doesn't expand")
    for key in ("StandardOutPath", "StandardErrorPath", "WorkingDirectory"):
        value = plist.get(key)
        if not isinstance(value, str) or not value.startswith("/"):
            problems.append(f"{key} must be an absolute path")
    if not plist.get("KeepAlive") and "StartCalendarInterval" not in plist:
        problems.append("it neither stays alive nor has a schedule, so it would never run")
    return problems


def _agent(
    name: str,
    arguments: list[str],
    home: Path,
    *,
    keep_alive: bool = False,
    calendar: list[dict[str, int]] | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    plist: dict[str, Any] = {
        "Label": f"com.assistant.{name}",
        "ProgramArguments": arguments,
        "WorkingDirectory": str(home),
        "EnvironmentVariables": {"PATH": PATH, "ASSISTANT_HOME": str(home), **(env or {})},
        "StandardOutPath": str(home / "logs" / f"{name}.log"),
        "StandardErrorPath": str(home / "logs" / f"{name}.err.log"),
        "RunAtLoad": keep_alive,
    }
    if keep_alive:
        plist["KeepAlive"] = True
        plist["ProcessType"] = "Interactive"
    if calendar:
        plist["StartCalendarInterval"] = calendar
    return plist
