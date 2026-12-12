from __future__ import annotations

import pytest
import yaml

from jobagent import config
from jobagent.config import ConfigError, Paths


def test_init_copies_examples_without_overwriting(tmp_path):
    paths = Paths(tmp_path)
    created = config.init_home(paths)
    assert {p.name for p in created} == {"profile.yaml", "master_resume.yaml", "answer_bank.yaml", "settings.yaml"}
    paths.config_file("profile").write_text("mine: true\n")
    assert config.init_home(paths) == []
    assert paths.config_file("profile").read_text() == "mine: true\n"
    assert paths.queue.is_dir() and paths.logs.is_dir()


def test_load_validates_and_fills_defaults(home):
    cfg = config.load(home)
    assert cfg.settings["policy"]["fit_auto"] == 80
    assert cfg.settings["browser_agent"]["enabled"] is False
    assert cfg.watchlist[0]["token"] == "examplecorp"


def test_missing_files_say_what_to_run(tmp_path):
    with pytest.raises(ConfigError, match="jobagent init"):
        config.load(Paths(tmp_path))


def test_bad_settings_are_explained(home):
    raw = yaml.safe_load(home.config_file("settings").read_text())
    raw["policy"]["fit_auto"] = "high"
    home.config_file("settings").write_text(yaml.safe_dump(raw))
    with pytest.raises(ConfigError, match="fit_auto"):
        config.load(home)


def test_repeated_resume_ids_are_rejected(home):
    master = yaml.safe_load(home.config_file("master_resume").read_text())
    master["experience"][0]["bullets"][1]["id"] = master["experience"][0]["bullets"][0]["id"]
    home.config_file("master_resume").write_text(yaml.safe_dump(master))
    with pytest.raises(ConfigError, match="unique"):
        config.load(home)


def test_remember_answer_keeps_your_comments(home):
    cfg = config.load(home)
    key = config.remember_answer(home, "Are you open to travel?", "Yes, up to 20%", cfg.bank)
    text = home.config_file("answer_bank").read_text()
    assert text.startswith("# answer_bank.yaml") and key == "are_you_open_to_travel"
    assert yaml.safe_load(text)[-1] == {"key": key, "examples": ["Are you open to travel?"], "answer": "Yes, up to 20%"}
    assert config.remember_answer(home, "Are you open to travel?", "No", cfg.bank) == f"{key}_2"


def test_remember_answer_into_an_empty_bank(home):
    home.config_file("answer_bank").write_text("# nothing yet\n[]\n")
    bank: list = []
    config.remember_answer(home, "Start date?", "January", bank)
    assert yaml.safe_load(home.config_file("answer_bank").read_text())[0]["answer"] == "January"


def test_dotenv_fills_only_missing_variables(tmp_path, monkeypatch):
    import os
    monkeypatch.setenv("JOBAGENT_TEST_KEEP", "mine")
    (tmp_path / ".env").write_text('# comment\nJOBAGENT_TEST_NEW="abc" # trailing note\nJOBAGENT_TEST_KEEP=theirs\n')
    config.load_dotenv(tmp_path / ".env")
    assert os.environ["JOBAGENT_TEST_NEW"] == "abc" and os.environ["JOBAGENT_TEST_KEEP"] == "mine"
    del os.environ["JOBAGENT_TEST_NEW"]
