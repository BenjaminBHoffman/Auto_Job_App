"""The job applier's paths, settings, and profile (spec §7.2, §7.3).

Guarantees:
- ``JobsSettings`` holds the spec's defaults and rejects unknown keys, like the core settings. Scoring and tailoring
  refuse decision models (``kev/``), which can't write text; every model string is checked.
- Active hours default to 08:00-21:00, so the scheduled runs at 10:00, 14:00, and 18:00 all fall inside them.
- ``init_jobs`` copies the example files into ``config/jobs/``, never overwriting one that exists.
- The profile is the owner's YAML as written; ``contact()`` takes the contact details from it for the placeholders.

Security assumptions: the profile holds personal values. Only its field *names* ever reach a model (NFR-1.1).
"""

from __future__ import annotations

import re
import shutil
from datetime import time
from importlib import resources
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ...core.modelref import ModelRef, ModelStringError, candidates
from ...core.settings import ConfigError, describe
from .gating import GatePolicy
from .latex_tailor import Contact

EXAMPLES = ("profile.yaml", "master_resume.tex", "tailor_prompt.txt", "master_resume.yaml", "answer_bank.yaml",
            "settings.yaml")


class JobsPaths:
    def __init__(self, home: Path) -> None:
        config, data = Path(home) / "config" / "jobs", Path(home) / "data" / "jobs"
        self.config, self.data = config, data
        self.profile, self.master_tex = config / "profile.yaml", config / "master_resume.tex"
        self.tailor_prompt, self.master_yaml = config / "tailor_prompt.txt", config / "master_resume.yaml"
        self.answer_bank, self.settings = config / "answer_bank.yaml", config / "settings.yaml"
        self.agent_db, self.queue, self.digests = data / "agent.db", data / "queue", data / "digests"
        self.browser_profile = data / "browser-profile"
        self.latex_cache, self.ats_cache = data / "latex-cache", data / "ats-cache"
        self.latest_matches, self.label_cache = data / "latest_matches.json", data / "label_cache.json"
        self.watchlist, self.inbox = data / "watchlist.json", data / "inbox.json"
        self.confirmations, self.pause = data / "confirmations.json", data / "pause.json"
        self.last_run, self.run_lock, self.logs = data / "last_run.json", data / "run.lock", data / "logs"


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Search(Section):
    titles_include: list[str] = Field(default_factory=list)
    titles_exclude: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    max_age_days: int = Field(30, ge=1)
    exclude_companies: list[str] = Field(default_factory=list)


class EmailAlerts(Section):
    imap_host: str = ""
    user: str = ""
    mailbox: str = "Job Alerts"


class Sources(Section):
    ats_watchlist: list[str] = Field(default_factory=list)
    github_lists: bool = True
    hn_whos_hiring: bool = False
    email_alerts: EmailAlerts = Field(default_factory=EmailAlerts)
    confirmation_mailbox: str = "INBOX"
    confirmation_lookback_days: int = Field(30, ge=1)


class Verification(Section):
    sources: list[Literal["imap", "webmail", "sms"]] = Field(default_factory=lambda: ["imap"])
    sender_domains: list[str] = Field(default_factory=lambda: ["greenhouse.io", "lever.co", "ashbyhq.com",
                                                               "myworkday.com", "myworkdayjobs.com", "workday.com"])


class Models(Section):
    score: str | list[str] = "local/qwen4"
    map_fields: str | list[str] = "local/qwen4"
    verify: str | list[str] = "local/qwen4"
    tailor: str | list[str] = "openai/gpt-6.2-sol@medium"


class Policy(Section):
    fit_auto: int = Field(80, ge=0, le=100)
    fit_min: int = Field(60, ge=0, le=100)
    daily_cap: int = Field(15, ge=0)
    company_cap: int = Field(2, ge=0)
    company_window_days: int = Field(30, ge=1)
    active_hours: list[str] = Field(default_factory=lambda: ["08:00", "21:00"])
    trusted_adapters: list[str] = Field(default_factory=list)
    auto_free_text: bool = False

    def gate_policy(self) -> GatePolicy:
        start, end = (time.fromisoformat(value) for value in self.active_hours)
        return GatePolicy(active_hours=(start, end), fit_auto=self.fit_auto, daily_cap=self.daily_cap,
                          company_cap=self.company_cap, company_window_days=self.company_window_days,
                          trusted_adapters=frozenset(self.trusted_adapters), auto_free_text=self.auto_free_text)


class Browser(Section):
    headless: bool = False
    timeout_seconds: float = Field(30, gt=0)


class BrowserAgent(Section):
    enabled: bool = False
    model: str = ""


class Resume(Section):
    format: Literal["latex", "structured"] = "latex"
    ats_target: int = Field(90, ge=0, le=100)
    web_research: bool = False
    web_searches: int = Field(3, ge=0)
    fix_rounds: int = Field(2, ge=0, le=5)


class JobsSettings(Section):
    search: Search = Field(default_factory=Search)
    sources: Sources = Field(default_factory=Sources)
    verification: Verification = Field(default_factory=Verification)
    models: Models = Field(default_factory=Models)
    policy: Policy = Field(default_factory=Policy)
    browser: Browser = Field(default_factory=Browser)
    browser_agent: BrowserAgent = Field(default_factory=BrowserAgent)
    resume: Resume = Field(default_factory=Resume)


def load_jobs_settings(paths: JobsPaths) -> JobsSettings:
    path = paths.settings
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {} if path.exists() else {}
    except yaml.YAMLError:
        raise ConfigError(f"{path} isn't valid YAML. Fix it and try again.") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must hold settings (name: value lines) at the top level.")
    try:
        settings = JobsSettings.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(describe(path, exc)) from None
    for step in ("score", "map_fields", "verify", "tailor"):
        try:
            names = candidates(getattr(settings.models, step))
        except ModelStringError as exc:
            raise ConfigError(f"{path}: models.{step}: {exc}") from None
        if step in ("score", "tailor") and any(ModelRef.parse(name).is_decision_model for name in names):
            raise ConfigError(f"{path}: models.{step} can't use a decision model (kev/); they don't write text.")
    hours = settings.policy.active_hours
    if len(hours) != 2 or not all(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value) for value in hours):
        raise ConfigError(f"{path}: policy.active_hours must be two 24-hour times, such as [\"08:00\", \"21:00\"].")
    return settings


def load_profile(paths: JobsPaths) -> dict[str, Any]:
    if not paths.profile.exists():
        raise ConfigError(f"{paths.profile} doesn't exist. Run `assistant jobs init`, then fill it in.")
    try:
        data = yaml.safe_load(paths.profile.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        raise ConfigError(f"{paths.profile} isn't valid YAML. Fix it and try again.") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{paths.profile} must hold fields (name: value lines) at the top level.")
    return data


def contact(profile: dict[str, Any]) -> Contact:
    """The contact details the resume's placeholders stand in for."""
    def text(key: str) -> str:
        value = profile.get(key)
        return str(value).strip() if value is not None else ""

    name = text("name") or " ".join(part for part in (text("first_name"), text("last_name")) if part)
    return Contact(name=name, email=text("email"), phone=text("phone"), location=text("location"),
                   linkedin=text("linkedin"), github=text("github"), website=text("website"))


def init_jobs(paths: JobsPaths) -> list[Path]:
    """Copy the example files into ``config/jobs/``; returns those created. Existing files are left alone."""
    paths.config.mkdir(parents=True, exist_ok=True)
    for folder in (paths.data, paths.queue, paths.digests, paths.logs):
        folder.mkdir(parents=True, exist_ok=True)
    created = []
    for name in EXAMPLES:
        target = paths.config / name
        if not target.exists():
            with resources.as_file(resources.files(__package__).joinpath("examples", name)) as source:
                shutil.copyfile(source, target)
            created.append(target)
    return created
