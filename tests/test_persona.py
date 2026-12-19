"""Personas: swappable files naming who the assistant sounds and acts like, with a rights rule for recordings."""

from __future__ import annotations

import unittest

from assistant.cli import main
from assistant.core.settings import ConfigError, Home, init_home
from assistant.voice.persona import init_personas, list_personas, load_persona, personas_dir
from tests.helpers import TempDirTestCase


class PersonaTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.home = Home(self.tmp / "home")
        init_home(self.home)
        init_personas(self.home)
        self.folder = personas_dir(self.home)

    def write(self, text: str, name: str = "jarvis") -> None:
        (self.folder / f"{name}.yaml").write_text(text)

    def test_the_examples_load_with_their_presets(self) -> None:
        self.assertEqual(list_personas(self.home), ["jarvis", "ultron"])
        jarvis = load_persona(self.home, "jarvis")
        self.assertEqual((jarvis.name, jarvis.engine_voice, jarvis.recording), ("Jarvis", "NATM1", None))
        self.assertIn("British", jarvis.settings.role_prompt)
        self.assertEqual(load_persona(self.home, "ultron").settings.voice.handoff_voice, "am_onyx")
        self.assertEqual(init_personas(self.home), [], "existing personas are never overwritten")

    def test_a_recording_needs_a_rights_statement_and_must_be_inside_the_folder(self) -> None:
        (self.folder / "me.wav").write_bytes(b"RIFF....WAVE")
        base = "name: Jarvis\nrole_prompt: You are Jarvis.\nvoice:\n  recording: {recording}\n  rights: {rights}\n"
        self.write(base.format(recording="me.wav", rights='""'))
        with self.assertRaisesRegex(ConfigError, "voice.rights"):
            load_persona(self.home, "jarvis")
        self.write(base.format(recording="me.wav", rights="My own voice"))
        persona = load_persona(self.home, "jarvis")
        self.assertEqual((persona.engine_voice, persona.recording),
                         ("persona-jarvis", (self.folder / "me.wav").resolve()))
        for recording, problem in (("missing.wav", "doesn't exist"), ("../outside.wav", "must be a file in"),
                                   ("me.txt", "must be one of")):
            with self.subTest(recording=recording):
                self.write(base.format(recording=recording, rights="My own voice"))
                with self.assertRaisesRegex(ConfigError, problem):
                    load_persona(self.home, "jarvis")

    def test_mistakes_are_named_plainly(self) -> None:
        self.write("name: Jarvis\nrole_prompt: Hi\nvoices: {}\n")
        with self.assertRaisesRegex(ConfigError, "voices"):
            load_persona(self.home, "jarvis")
        with self.assertRaisesRegex(ConfigError, "available: jarvis, ultron"):
            load_persona(self.home, "friday")
        with self.assertRaisesRegex(ConfigError, "isn't a persona name"):
            load_persona(self.home, "../jarvis")


class PersonaCommandTests(TempDirTestCase):
    def run_cli(self, *args: str) -> tuple[int, str]:
        lines: list[str] = []
        code = main(["--home", str(self.tmp / "home"), *args], out=lines.append)
        return code, "\n".join(lines)

    def test_init_list_check_and_serve(self) -> None:
        code, text = self.run_cli("init")
        self.assertIn("jarvis.yaml", text)
        code, text = self.run_cli("persona")
        self.assertEqual(code, 0)
        self.assertIn("* jarvis: Jarvis, speaking with the built-in voice NATM1", text)
        self.assertIn("  ultron: Ultron", text)
        self.assertEqual(self.run_cli("persona", "check")[0], 0)
        code, text = self.run_cli("duplex", "serve")
        self.assertEqual(code, 1)
        self.assertIn("PersonaPlex Edge isn't set up", text)


if __name__ == "__main__":
    unittest.main()
