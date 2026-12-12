"""Where things live, and loading and validating your configuration.

Everything sits under one home folder: --home, else $JOBAGENT_HOME, else the current folder.

    config/   your files: profile.yaml, master_resume.yaml, answer_bank.yaml, settings.yaml
    data/     what the agent writes: agent.db, queue/, browser-profile/, watchlist.json, label_cache.json,
              digests/, logs/
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, ValidationError

CONFIG_NAMES = ("profile", "master_resume", "answer_bank", "settings")


class ConfigError(Exception):
    """A problem in your configuration, explained in plain words."""


@dataclass(frozen=True)
class Paths:
    home: Path

    @property
    def config(self) -> Path:
        return self.home / "config"

    @property
    def data(self) -> Path:
        return self.home / "data"

    @property
    def db(self) -> Path:
        return self.data / "agent.db"

    @property
    def queue(self) -> Path:
        return self.data / "queue"

    @property
    def browser_profile(self) -> Path:
        return self.data / "browser-profile"

    @property
    def watchlist(self) -> Path:
        return self.data / "watchlist.json"

    @property
    def label_cache(self) -> Path:
        return self.data / "label_cache.json"

    @property
    def digests(self) -> Path:
        return self.data / "digests"

    @property
    def logs(self) -> Path:
        return self.data / "logs"

    def config_file(self, name: str) -> Path:
        return self.config / f"{name}.yaml"

    def ensure(self) -> None:
        for folder in (self.data, self.queue, self.digests, self.logs):
            folder.mkdir(parents=True, exist_ok=True)


def resolve_home(home: str | None = None) -> Path:
    return Path(home or os.environ.get("JOBAGENT_HOME") or Path.cwd()).expanduser().resolve()


def load_dotenv(path: Path) -> None:
    """Read KEY=value lines from a .env file into the environment. Variables you've already set win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.split(" #", 1)[0].strip().strip("'\"")
        if key.strip() and value:
            os.environ.setdefault(key.strip(), value)


# ---------- settings.yaml, validated ----------

class Search(BaseModel):
    titles_include: list[str]
    titles_exclude: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    max_age_days: int = 14
    exclude_companies: list[str] = Field(default_factory=list)


class WatchEntry(BaseModel):
    ats: Literal["greenhouse", "lever", "ashby"]
    token: str
    name: str | None = None


class GithubList(BaseModel):
    repo: str
    branch: str = "dev"
    path: str = ".github/scripts/listings.json"


class EmailAlerts(BaseModel):
    imap_host: str
    user: str
    mailbox: str = "INBOX"


class Sources(BaseModel):
    ats_watchlist: list[WatchEntry] = Field(default_factory=list)
    github_lists: list[GithubList] = Field(default_factory=list)
    email_alerts: EmailAlerts | None = None
    hn_whos_hiring: bool = False
    confirmation_emails: bool = True      # record applications your inbox shows you made (uses the email_alerts login)
    confirmation_mailbox: str = "INBOX"
    confirmation_lookback_days: int = 60  # how far back the first scan reads


class Verification(BaseModel):
    sources: list[Literal["imap", "webmail", "sms"]] = Field(default_factory=list)
    wait_seconds: int = 120
    imap_mailbox: str = "INBOX"


class Models(BaseModel):           # used only for steps settings.yaml leaves out
    score: str = "openai/gpt-6-luna@low"
    map_fields: str = "openai/gpt-6-luna@low"
    verify: str = "openai/gpt-6-luna@low"
    tailor: str = "openai/gpt-6.2-sol@medium"


class Policy(BaseModel):
    fit_auto: int = 80
    fit_review: int = 60
    max_auto_per_day: int = 15
    max_per_company_30d: int = 2
    trusted_adapters: list[str] = Field(default_factory=list)
    trust_after_clean_reviews: int = 5
    auto_free_text: bool = False
    always_ask: list[str] = Field(default_factory=lambda: ["government_id", "date_of_birth", "background_check",
                                                           "references", "assessment", "other_sensitive"])
    active_hours: tuple[str, str] = ("09:00", "21:00")


class BrowserSettings(BaseModel):
    channel: str | None = None        # "chrome" uses your installed Google Chrome instead of Playwright's Chromium
    headless: bool = False
    slow_mo_ms: int = 0


class BrowserAgentSettings(BaseModel):
    enabled: bool = False
    model: str = "claude-sonnet-5-5@medium"
    max_turns: int = 40


class ResumeSettings(BaseModel):
    format: Literal["structured", "latex"] = "structured"
    latex_master: str = "master_resume.tex"       # in config/
    prompt_file: str = "tailor_prompt.txt"        # in config/
    engine: Literal["pdflatex", "latexmk"] = "pdflatex"
    web_research: bool = True
    web_searches: int = 5
    fix_rounds: int = 2
    ats_target: int = 0                    # 0: report the ATS keyword score; 1-100: ask the tailoring model to reach it honestly


class VoiceSettings(BaseModel):
    enabled: bool = False
    model: str = "openai/gpt-6-luna@low"   # understands what you say; local/qwen4 keeps it on your Mac
    speech_engine: Literal["auto", "parakeet", "whisper"] = "auto"   # auto: Parakeet on Apple Silicon, else Whisper
    parakeet_model: str = "mlx-community/parakeet-tdt-0.6b-v3"
    speech_model: str = "base.en"          # local Whisper model: tiny.en, base.en, small.en (slower, more accurate)
    port: int = 8765
    speak_replies: bool = True
    voice_name: str = ""                   # a macOS voice such as "Samantha"; "" uses your default voice
    confirm_runs: bool = True              # say yes before anything that can submit applications


class NotifySettings(BaseModel):
    desktop: bool = True
    ntfy_topic: str | None = None


class Settings(BaseModel):
    search: Search
    sources: Sources = Field(default_factory=Sources)
    verification: Verification = Field(default_factory=Verification)
    models: Models = Field(default_factory=Models)
    policy: Policy = Field(default_factory=Policy)
    browser: BrowserSettings = Field(default_factory=BrowserSettings)
    browser_agent: BrowserAgentSettings = Field(default_factory=BrowserAgentSettings)
    notify: NotifySettings = Field(default_factory=NotifySettings)
    resume: ResumeSettings = Field(default_factory=ResumeSettings)
    voice: VoiceSettings = Field(default_factory=VoiceSettings)


# ---------- Loading ----------

@dataclass
class Config:
    paths: Paths
    profile: dict
    master: dict
    bank: list[dict]
    settings: dict
    label_cache: dict[str, dict]
    watchlist_extra: list[dict]
    resume_tex: str | None = None        # latex mode: config/master_resume.tex
    tailor_prompt: str | None = None     # latex mode: config/tailor_prompt.txt, used word for word

    @property
    def watchlist(self) -> list[dict]:
        return self.settings["sources"]["ats_watchlist"] + self.watchlist_extra


def load(paths: Paths) -> Config:
    missing = [n for n in CONFIG_NAMES if not paths.config_file(n).exists()]
    if missing:
        names = ", ".join(f"config/{n}.yaml" for n in missing)
        raise ConfigError(f"missing {names}. Run `jobagent init` to create them from the examples.")
    profile, master = _read(paths, "profile"), _read(paths, "master_resume")
    bank, raw_settings = _read(paths, "answer_bank") or [], _read(paths, "settings")
    try:
        settings = Settings.model_validate(raw_settings or {}).model_dump()
    except ValidationError as e:
        raise ConfigError(f"config/settings.yaml: {_explain(e)}") from e
    for step in ("score", "tailor"):
        if str(settings["models"][step]).startswith("kev/"):
            raise ConfigError(f"models.{step} can't be a decision model (kev/...): decision models answer only "
                              "pick-one and yes-or-no questions, so use them for map_fields and verify")
    check_profile(profile)
    check_master(master)
    check_bank(bank)
    resume_tex = tailor_prompt = None
    if settings["resume"]["format"] == "latex":
        resume_tex, tailor_prompt = _read_latex(paths, settings["resume"])
    paths.ensure()
    return Config(paths, profile, master, bank, settings, _read_json(paths.label_cache, {}),
                  _read_json(paths.watchlist, []), resume_tex, tailor_prompt)


def _read_latex(paths: Paths, opts: dict) -> tuple[str, str]:
    tex_path, prompt_path = paths.config / opts["latex_master"], paths.config / opts["prompt_file"]
    for path, what in ((tex_path, "your LaTeX resume"), (prompt_path, "your tailoring prompt")):
        if not path.exists():
            raise ConfigError(f"resume.format is latex, so put {what} at config/{path.name}")
    tex = tex_path.read_text(encoding="utf-8")
    prompt = prompt_path.read_text(encoding="utf-8").strip()
    if "\\documentclass" not in tex or "\\end{document}" not in tex:
        raise ConfigError(f"config/{tex_path.name} should be a whole LaTeX document, "
                          "from \\documentclass to \\end{document}")
    if not prompt:
        raise ConfigError(f"config/{prompt_path.name} is empty")
    return tex, prompt


def _read(paths: Paths, name: str):
    try:
        return yaml.safe_load(paths.config_file(name).read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"config/{name}.yaml isn't valid YAML: {e}") from e


def _read_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ConfigError(f"{path} is corrupted ({e}); delete it and the agent will rebuild it") from e


def _explain(error: ValidationError) -> str:
    parts = []
    for err in error.errors():
        where = ".".join(str(p) for p in err.get("loc", ()) if p != "__root__")
        parts.append(f"{where}: {err.get('msg', 'invalid value')}" if where else err.get("msg", "invalid value"))
    return "; ".join(parts)


def check_profile(profile) -> None:
    if not isinstance(profile, dict):
        raise ConfigError("config/profile.yaml must be a mapping (see the example)")
    for dotted in ("identity.first_name", "identity.last_name", "contact.email", "contact.phone"):
        node = profile
        for part in dotted.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        if not node:
            raise ConfigError(f"config/profile.yaml: {dotted} is required")


def check_master(master) -> None:
    if not isinstance(master, dict) or not master.get("experience"):
        raise ConfigError("config/master_resume.yaml: add at least one experience entry")
    ids: list[str] = []
    for section in ("experience", "projects"):
        for entry in master.get(section) or []:
            if "id" not in entry:
                raise ConfigError(f"config/master_resume.yaml: every {section} entry needs an id")
            ids.append(entry["id"])
            for bullet in entry.get("bullets") or []:
                if "id" not in bullet or "text" not in bullet:
                    raise ConfigError(f"config/master_resume.yaml: every bullet in {entry['id']!r} needs an id and text")
                ids.append(bullet["id"])
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise ConfigError(f"config/master_resume.yaml: ids must be unique; repeated: {', '.join(repeated)}")


def check_bank(bank) -> None:
    if not isinstance(bank, list):
        raise ConfigError("config/answer_bank.yaml must be a list of entries")
    keys = [entry.get("key") for entry in bank if isinstance(entry, dict)]
    if len(keys) != len(bank) or None in keys:
        raise ConfigError("config/answer_bank.yaml: every entry needs a key")
    repeated = sorted({k for k in keys if keys.count(k) > 1})
    if repeated:
        raise ConfigError(f"config/answer_bank.yaml: keys must be unique; repeated: {', '.join(repeated)}")
    for entry in bank:
        if "by_company" in entry and not isinstance(entry["by_company"], dict):
            raise ConfigError(f"config/answer_bank.yaml: by_company in {entry['key']!r} should map company names to "
                              "answers, one per line")


# ---------- Writing back ----------

def init_home(paths: Paths) -> list[Path]:
    """Copy the example configuration into config/ (never overwriting) and create data/. Returns new files."""
    paths.config.mkdir(parents=True, exist_ok=True)
    paths.ensure()
    created = []
    for name in CONFIG_NAMES:
        target = paths.config_file(name)
        if not target.exists():
            example = resources.files("jobagent") / "examples" / f"{name}.yaml"
            target.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
            created.append(target)
    return created


def _scalar(value) -> str:
    """A value as YAML text: JSON strings and lists are valid YAML, and keep quotes and colons safe."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def _split_comment(rest: str) -> tuple[str, str]:
    """'"a # b"  # note' -> ('"a # b"', '  # note'): the first # outside quotes starts the comment."""
    quote = None
    for i, c in enumerate(rest):
        if quote:
            quote = None if c == quote else quote
        elif c in "\"'":
            quote = c
        elif c == "#" and (i == 0 or rest[i - 1] in " \t"):
            j = i
            while j > 0 and rest[j - 1] in " \t":
                j -= 1
            return rest[:j], rest[j:]
    return rest.rstrip(), ""


_KEY_LINE = re.compile(r"^(\s*)(?:(- )\s*)?([A-Za-z0-9_]+):(.*)$")


def set_profile_value(paths: Paths, dotted: str, value) -> bool:
    """Write one value into profile.yaml in place, keeping your comments and layout. Only an existing line with a
    plain value (such as `line1: null`) is changed; returns False when the key isn't written out in the file."""
    path = paths.config_file("profile")
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    target = dotted.split(".")
    stack: list[tuple[int, str]] = []           # (indent, name) of the mappings and list items we're inside
    counters: dict[tuple, int] = {}
    for n, line in enumerate(lines):
        m = _KEY_LINE.match(line.rstrip("\n"))
        if not m or line.lstrip().startswith("#"):
            continue
        indent, dash, key, rest = len(m.group(1)), m.group(2), m.group(3), m.group(4)
        if dash:                                # "- key: ..." starts a list item one level in
            while stack and stack[-1][0] >= indent:
                stack.pop()
            parent = tuple(name for _, name in stack)
            index = counters.get(parent, 0)
            counters[parent] = index + 1
            stack.append((indent, str(index)))
            indent += 2
        while stack and stack[-1][0] >= indent:
            stack.pop()
        here = [name for _, name in stack] + [key]
        value_text, comment = _split_comment(rest.strip())
        if here == target and value_text.strip():
            prefix = line[:line.index(key + ":") + len(key) + 1]
            lines[n] = f"{prefix} {_scalar(value)}{comment}\n"
            path.write_text("".join(lines), encoding="utf-8")
            return True
        if not value_text.strip():
            stack.append((indent, key))
    return False


def _bank_block(lines: list[str], key: str) -> tuple[int, int] | None:
    """Line range of the entry `- key: <key>` in answer_bank.yaml."""
    start = next((i for i, l in enumerate(lines)
                  if re.match(rf"^- key:\s*[\"']?{re.escape(key)}[\"']?\s*(#.*)?$", l.rstrip("\n"))), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("- ")), len(lines))
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return start, end


def set_bank_answer(paths: Paths, key: str, value, bank: list[dict], company: str | None = None) -> bool:
    """Set an existing entry's answer in place, or with company, its answer for that one employer (by_company)."""
    path = paths.config_file("answer_bank")
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    found = _bank_block(lines, key)
    entry = next((b for b in bank if b.get("key") == key), None)
    if found is None or entry is None:
        return False
    start, end = found
    if company is None:
        for i in range(start, end):
            m = re.match(r"^(\s+answer:)(.*)$", lines[i].rstrip("\n"))
            if m:
                lines[i] = f"{m.group(1)} {_scalar(value)}{_split_comment(m.group(2).strip())[1]}\n"
                break
        else:
            lines.insert(end, f"  answer: {_scalar(value)}\n")
        entry["answer"] = value
    else:
        row = f"    {_scalar(company)}: {_scalar(value)}\n"
        header = next((i for i in range(start, end) if re.match(r"^\s+by_company:\s*$", lines[i].rstrip("\n"))), None)
        if header is None:
            lines[end:end] = ["  by_company:\n", row]
        else:
            existing = next((i for i in range(header + 1, end) if lines[i].startswith("    ")
                             and _same_company(yaml.safe_load(lines[i].split(":", 1)[0]) or "", company)), None)
            if existing is None:
                lines.insert(header + 1, row)
            else:
                lines[existing] = row
        entry.setdefault("by_company", {})[company] = value
    path.write_text("".join(lines), encoding="utf-8")
    return True


_COMPANY_NOISE = re.compile(r"\b(inc|llc|ltd|corp|corporation|co|company|technologies|holdings|group)\b")


def company_slug(name: str) -> str:
    """'Nettology LLC' and 'nettology' compare equal: the same rule the job key uses."""
    return _COMPANY_NOISE.sub(" ", re.sub(r"[^a-z0-9]+", " ", (name or "").lower())).replace(" ", "")


def _same_company(a: str, b: str) -> bool:
    return company_slug(str(a)) == company_slug(str(b))


def remember_answer(paths: Paths, question: str, answer, bank: list[dict], company: str | None = None) -> str:
    """Add an answer-bank entry by appending to the file, so your comments in it survive. Returns the new key.
    With company, the answer applies to that employer only, and other employers' versions of the question come to
    you (write the question with {company} where the employer's name goes)."""
    base = re.sub(r"[^a-z0-9]+", "_", question.replace("{company}", "company").lower()).strip("_")[:40] or "answer"
    existing = {entry.get("key") for entry in bank}
    key, n = base, 2
    while key in existing:
        key, n = f"{base}_{n}", n + 1
    entry = {"key": key, "examples": [question], "answer": None if company else answer}
    if company:
        entry["by_company"] = {company: answer}
    path = paths.config_file("answer_bank")
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    text = re.sub(r"^\s*\[\s*\]\s*$", "", text, flags=re.M)      # an empty "[]" can't be appended to
    block = yaml.safe_dump([entry], sort_keys=False, allow_unicode=True)
    path.write_text(text.rstrip() + ("\n\n" if text.strip() else "") + block, encoding="utf-8")
    bank.append(entry)
    return key


def save_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)                     # atomic, so a crash never leaves half a file
