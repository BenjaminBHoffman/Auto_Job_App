"""``assistant jobs …`` (spec §7.8)."""

from __future__ import annotations

import os
from unittest import mock

from assistant.cli import main
from assistant.core.settings import Home
from assistant.plugins.jobs.config import JobsPaths
from assistant.plugins.jobs.history import History
from tests.fixtures import PROFILE, RESUME
from tests.helpers import TempDirTestCase, free_port, make_home


class JobsCliTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        settings = "plugins: [jobs]\nbrain:\n  model: local/qwen4\nnotify:\n  desktop: false\n"
        self.home: Home = make_home(self.tmp, settings)
        self.enterContext(mock.patch.dict(os.environ, {"LOCAL_LLM_URL": f"http://127.0.0.1:{free_port()}/v1",
                                                       "OPENAI_API_KEY": ""}))
        self.paths = JobsPaths(self.home.root)

    def run_cli(self, *args: str) -> tuple[int, str]:
        lines: list[str] = []
        code = main(["--home", str(self.home.root), "jobs", *args], out=lines.append, ask=lambda _p: "")
        return code, "\n".join(lines)

    def set_up_jobs(self) -> None:
        self.run_cli("init")
        self.paths.profile.write_text(PROFILE)
        self.paths.master_tex.write_text(RESUME)
        self.paths.settings.write_text("sources:\n  github_lists: false\n")

    def test_init_status_pause_and_resume(self) -> None:
        code, text = self.run_cli("init")
        self.assertEqual((code, text.count("Created")), (0, 6))
        self.assertIn("0 applications submitted today", self.run_cli("status")[1])
        code, text = self.run_cli("pause", "--days", "3")
        self.assertEqual((code, "paused until" in text), (0, True))
        self.assertIn("Applying is paused", self.run_cli("status")[1])
        self.assertIn("jobs.pause", self.run_cli("status")[1])
        self.assertEqual(self.run_cli("resume")[1], "Applying is back on.")

    def test_a_run_with_nothing_to_do_says_so_without_touching_the_network(self) -> None:
        self.set_up_jobs()
        code, text = self.run_cli("run", "--limit", "3")
        self.assertEqual(code, 0)
        self.assertIn("There was nothing to apply to.", text)

    def test_applications_made_elsewhere_and_links_that_cant_be_read(self) -> None:
        self.set_up_jobs()
        csv = self.tmp / "applied.csv"
        csv.write_text("company,title,url\nGlobex,Data Engineer,https://example.com/jobs/1\n")
        self.assertIn("Recorded 1 application", self.run_cli("applied", "--csv", str(csv))[1])
        self.assertTrue(History(self.paths.agent_db).already_handled(company="Globex", title="Data Engineer"))
        code, text = self.run_cli("apply", "https://example.com/careers/42")
        self.assertEqual((code, "couldn't find that job" in text), (0, True))
        self.assertEqual(self.run_cli("applied")[0], 1)

    def test_without_the_capability_loaded_it_is_a_configuration_problem(self) -> None:
        self.home.assistant_yaml.write_text("plugins: []\nnotify:\n  desktop: false\n")
        self.assertEqual(self.run_cli("status")[0], 2)
