from __future__ import annotations

from jobagent.cli import main


def test_init_then_status(tmp_path):
    assert main(["--home", str(tmp_path), "init"]) == 0
    assert (tmp_path / "config" / "settings.yaml").exists()
    assert main(["--home", str(tmp_path), "init"]) == 0             # running it again changes nothing
    assert main(["--home", str(tmp_path), "status"]) == 0


def test_bad_config_is_reported_not_raised(tmp_path):
    main(["--home", str(tmp_path), "init"])
    (tmp_path / "config" / "settings.yaml").write_text("search: {titles_include: 5}\n")
    assert main(["--home", str(tmp_path), "status"]) == 2
