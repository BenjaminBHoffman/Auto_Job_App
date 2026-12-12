"""Shared fixtures. Tests never touch the network or a real model: HTTP, models, and sites are all stand-ins."""
from __future__ import annotations

from importlib import resources
from pathlib import Path

import pytest
import yaml

from jobagent import config
from jobagent.discovery import Job

FIXTURES = Path(__file__).parent / "fixtures"


def example(name: str):
    return yaml.safe_load((resources.files("jobagent") / "examples" / f"{name}.yaml").read_text(encoding="utf-8"))


def filled_profile() -> dict:
    """The example profile with the answers a test candidate would give."""
    profile = example("profile")
    profile["identity"].update(first_name="Jordan", last_name="Rivera")
    profile["contact"].update(email="jordan.rivera@example.com", phone="412-555-0188")
    profile["work_authorization"]["US"] = {"authorized": True, "needs_sponsorship_now": False,
                                           "needs_sponsorship_future": False}
    profile["consents"].update(privacy_notice=True, certify_accurate=True)
    return profile


@pytest.fixture
def profile() -> dict:
    return filled_profile()


@pytest.fixture
def master() -> dict:
    return example("master_resume")


@pytest.fixture
def bank() -> list:
    return example("answer_bank")


@pytest.fixture
def settings() -> dict:
    return config.Settings.model_validate(example("settings")).model_dump()


@pytest.fixture
def job() -> Job:
    return Job(company="Example Corp", title="Backend Engineer", locations=["Remote - US"],
               url="https://boards.greenhouse.io/examplecorp/jobs/1", source="github:SimplifyJobs/New-Grad-Positions",
               ats="greenhouse", description="We need Python, Kafka, and Kubernetes.", country="US")


@pytest.fixture
def home(tmp_path: Path) -> config.Paths:
    """A home folder made by `jobagent init`, with a filled-in profile and no email alerts."""
    paths = config.Paths(tmp_path)
    config.init_home(paths)
    paths.config_file("profile").write_text(yaml.safe_dump(filled_profile(), sort_keys=False), encoding="utf-8")
    settings = example("settings")
    settings["sources"].pop("email_alerts")
    paths.config_file("settings").write_text(yaml.safe_dump(settings, sort_keys=False), encoding="utf-8")
    return paths


@pytest.fixture
def cfg(home: config.Paths) -> config.Config:
    return config.load(home)
