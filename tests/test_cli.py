"""The ``assistant`` command (spec §7.8; acceptance: init, then doctor, with no traceback)."""

from __future__ import annotations

import io
import os
import stat
from contextlib import redirect_stderr
from unittest import mock

from assistant.cli import main
from assistant.core.settings import Home
from tests.helpers import TempDirTestCase, free_port

QUIET = "plugins: []\nnotify:\n  desktop: false\nbrain:\n  model: local/qwen4\n"


class CliTestCase(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.home = Home(self.tmp / "home")
        self.enterContext(mock.patch.dict(os.environ, {"LOCAL_LLM_URL": f"http://127.0.0.1:{free_port()}/v1",
                                                       "OPENAI_API_KEY": ""}))

    def run_cli(self, *args: str, answers: tuple[str, ...] = ()) -> tuple[int, str]:
        lines: list[str] = []
        replies = iter(answers)
        code = main(["--home", str(self.home.root), *args], out=lines.append, ask=lambda _prompt: next(replies, ""))
        return code, "\n".join(lines)

    def quiet(self) -> None:
        self.run_cli("init")
        self.home.assistant_yaml.write_text(QUIET)


class InitAndDoctorTests(CliTestCase):
    def test_init_then_doctor_reports_without_a_traceback(self) -> None:
        code, text = self.run_cli("init")
        self.assertEqual(code, 0)
        self.assertIn("Created", text)
        self.assertEqual(stat.S_IMODE(self.home.env.stat().st_mode), 0o600)
        self.assertTrue(self.home.memory_md.exists())
        code, text = self.run_cli("doctor")
        self.assertEqual(code, 1)
        self.assertIn("✓ settings", text)
        self.assertIn("✗ local/qwen4", text)
        self.assertIn("✗ openai/gpt-6-luna@low", text)
        self.assertIn("Fix:", text)
        self.assertNotIn("Traceback", text)
        self.assertEqual(self.run_cli("init")[1].splitlines()[0][:10], "Everything")

    def test_a_configuration_problem_exits_with_code_2_and_one_plain_line(self) -> None:
        self.run_cli("init")
        self.home.assistant_yaml.write_text("voice:\n  prot: 1\n")
        errors = io.StringIO()
        with redirect_stderr(errors):
            code, _text = self.run_cli("plugins")
        self.assertEqual(code, 2)
        self.assertIn("voice.prot isn't a setting", errors.getvalue())
        self.assertNotIn("Traceback", errors.getvalue())
        code, text = self.run_cli("doctor")
        self.assertEqual(code, 1)
        self.assertIn("✗ settings", text)


class CommandTests(CliTestCase):
    def test_memory_commands(self) -> None:
        self.quiet()
        self.assertEqual(self.run_cli("memory", "add", "I", "like", "tea")[0], 0)
        self.assertIn("1. I like tea", self.run_cli("memory")[1])
        self.assertIn("Changed: I like green tea", self.run_cli("memory", "edit", "1", "I like green tea")[1])
        self.assertIn("Kept it.", self.run_cli("memory", "forget", "tea", answers=("n",))[1])
        self.assertIn("Forgotten.", self.run_cli("memory", "forget", "tea", answers=("y",))[1])
        self.assertIn("No memories yet.", self.run_cli("memory", "list")[1])
        self.assertIn("memory.forget", self.run_cli("log")[1])

    def test_telemetry_devices_goals_and_reports(self) -> None:
        self.quiet()
        self.assertEqual(self.run_cli("telemetry", "on")[0], 0)
        self.assertIn("  enabled: true", self.home.assistant_yaml.read_text())
        self.assertIn("No model calls", self.run_cli("telemetry", "report")[1])
        self.assertIn("Pairing code:", self.run_cli("devices", "pair")[1])
        self.assertIn("shown only now", self.run_cli("devices", "add", "Siri", "Shortcut")[1])
        self.assertIn("Siri Shortcut (bearer)", self.run_cli("devices")[1])
        self.assertIn("Removed Siri Shortcut.", self.run_cli("devices", "remove", "Siri", "Shortcut")[1])
        code, text = self.run_cli("goals", "add", "get", "three", "interviews")
        self.assertEqual((code, "offers anything to count" in text), (1, True))
        self.assertIn("No goals yet.", self.run_cli("goals")[1])
        self.assertIn("don't have any reports", self.run_cli("artifacts")[1])
        self.assertIn("Learning is off", self.run_cli("learn")[1])
        self.assertIn("0 new events", self.run_cli("watch", "--once")[1])
        self.assertIn("went out as a notification", self.run_cli("brief")[1])
        self.assertEqual(len(list(self.home.briefs.glob("*.md"))), 1)

    def test_terminal_chat_is_the_same_conversation(self) -> None:
        self.quiet()
        code, text = self.run_cli("voice", "--text", answers=("remember that I like tea", "what do you remember", ""))
        self.assertEqual(code, 0)
        self.assertIn("Okay, I'll remember that.", text)
        self.assertIn("I remember 1 thing.", text)

    def test_migrate_copies_without_overwriting_and_keeps_env_private(self) -> None:
        self.quiet()
        old = self.tmp / "old"
        (old / "config" / "jobs").mkdir(parents=True)
        (old / "config" / "jobs" / "profile.yaml").write_text("name: old\n")
        (old / "config" / "assistant.yaml").write_text("name: Old\n")
        (old / ".env").write_text("OPENAI_API_KEY=sk-test-old\n")
        self.home.env.unlink()
        code, text = self.run_cli("migrate", str(old))
        self.assertEqual((code, "Copied 2 files" in text), (0, True))
        self.assertEqual(self.home.assistant_yaml.read_text(), QUIET)
        self.assertEqual(stat.S_IMODE(self.home.env.stat().st_mode), 0o600)
