"""Research settings (``config/research/settings.yaml``; spec §7.3)."""

from __future__ import annotations

import shutil
from importlib import resources
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ...core.modelref import ModelStringError, candidates
from ...core.settings import ConfigError, describe


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Ldr(Section):
    iterations: int = Field(2, ge=1, le=10)
    questions_per_iteration: int = Field(3, ge=1, le=10)
    provider: str = ""
    settings_override: dict[str, Any] = Field(default_factory=dict)


class ResearchSettings(Section):
    searxng_url: str = "http://127.0.0.1:8090"
    model: str | list[str] = Field(default_factory=lambda: ["local/qwen4", "openai/gpt-6-luna@low"])
    results: int = Field(8, ge=1, le=30)
    pages: int = Field(3, ge=1, le=10)
    page_chars: int = Field(6000, ge=500, le=50000)
    deep_engine: Literal["builtin", "ldr"] = "builtin"
    deep_questions: int = Field(4, ge=1, le=8)
    ldr: Ldr = Field(default_factory=Ldr)


def settings_path(home: Path) -> Path:
    return Path(home) / "config" / "research" / "settings.yaml"


def load_research_settings(home: Path) -> ResearchSettings:
    path = settings_path(home)
    if not path.exists():
        return ResearchSettings()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        raise ConfigError(f"{path} isn't valid YAML. Fix it and try again.") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must hold settings (name: value lines) at the top level.")
    try:
        settings = ResearchSettings.model_validate(data)
        candidates(settings.model)
    except ValidationError as exc:
        raise ConfigError(describe(path, exc)) from None
    except ModelStringError as exc:
        raise ConfigError(f"{path}: model: {exc}") from None
    return settings


def init_research(home: Path) -> Path | None:
    path = settings_path(home)
    if path.exists():
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    with resources.as_file(resources.files(__package__).joinpath("examples", "settings.yaml")) as source:
        shutil.copyfile(source, path)
    return path
