"""Personas: who the assistant sounds and acts like, one swappable file each (``config/personas/<name>.yaml``).

A persona gives the live conversation model its role, gives the assistant's own replies their style, and names the
voice: a recording the owner has the rights to (turned into a PersonaPlex voice by ``assistant duplex serve``), or a
built-in preset. ``voice.persona`` in ``assistant.yaml`` chooses one.

Guarantees:
- Persona files are validated like every other setting: unknown keys and missing fields are named plainly.
- A recording is used only with a written statement of the right to use it (``voice.rights``), and only if it exists
  and is a known audio type. Voices of real people the owner hasn't got consent from aren't a supported use.
- Paths are relative to the persona's own folder and can't point outside the home folder's personas.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..core.settings import ConfigError, Home, describe

AUDIO = (".wav", ".m4a", ".mp3", ".aiff", ".aif", ".flac")
EXAMPLES = ("jarvis.yaml", "ultron.yaml")
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PersonaVoice(Section):
    recording: str = ""
    rights: str = ""
    preset: str = "NATM1"
    handoff_voice: str = "bm_george"


class PersonaFile(Section):
    name: str = Field(min_length=1)
    role_prompt: str = Field(min_length=1)
    reply_style: str = ""
    voice: PersonaVoice = Field(default_factory=PersonaVoice)


@dataclass(frozen=True)
class Persona:
    slug: str
    settings: PersonaFile
    recording: Path | None

    @property
    def name(self) -> str:
        return self.settings.name

    @property
    def engine_voice(self) -> str:
        """The voice the engine is asked for: this persona's own when it has a recording, else the preset."""
        return f"persona-{self.slug}" if self.recording is not None else self.settings.voice.preset


def personas_dir(home: Home) -> Path:
    return home.config / "personas"


def list_personas(home: Home) -> list[str]:
    folder = personas_dir(home)
    return sorted(path.stem for path in folder.glob("*.yaml")) if folder.is_dir() else []


def load_persona(home: Home, slug: str) -> Persona:
    folder = personas_dir(home)
    if not _NAME.fullmatch(slug):
        raise ConfigError(f"voice.persona: {slug!r} isn't a persona name (lower case letters, digits, - and _).")
    path = folder / f"{slug}.yaml"
    if not path.is_file():
        known = ", ".join(list_personas(home)) or "none yet; run `assistant init`"
        raise ConfigError(f"There's no persona called {slug!r} in {folder} (available: {known}).")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        persona = PersonaFile.model_validate(data)
    except yaml.YAMLError:
        raise ConfigError(f"{path} isn't valid YAML. Fix it and try again.") from None
    except ValidationError as exc:
        raise ConfigError(describe(path, exc)) from None
    recording = None
    if persona.voice.recording.strip():
        recording = (folder / persona.voice.recording.strip()).resolve()
        if not recording.is_relative_to(folder.resolve()):
            raise ConfigError(f"{path}: voice.recording must be a file in {folder}.")
        if recording.suffix.lower() not in AUDIO:
            raise ConfigError(f"{path}: voice.recording must be one of {', '.join(AUDIO)}.")
        if not recording.is_file():
            raise ConfigError(f"{path}: voice.recording {recording.name} doesn't exist in {folder}.")
        if not persona.voice.rights.strip():
            raise ConfigError(f"{path}: voice.rights must say who is speaking and why you may use their voice "
                              "(for example, \"My own voice\").")
    return Persona(slug, persona, recording)


def init_personas(home: Home) -> list[Path]:
    folder = personas_dir(home)
    folder.mkdir(parents=True, exist_ok=True)
    created = []
    for name in EXAMPLES:
        target = folder / name
        if not target.exists():
            with resources.as_file(resources.files(__package__).joinpath("personas", name)) as source:
                shutil.copyfile(source, target)
            created.append(target)
    return created
