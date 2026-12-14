"""The plug-in interface: actions, quick patterns, loading, and number words (FR-F1, FR-F2, FR-B1)."""

from __future__ import annotations

import unittest
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from assistant.core.actionlog import ActionLog
from assistant.core.plugin import Action, Plugin, PluginContext, Reply, load_plugins, normalize, number
from tests.helpers import TempDirTestCase


def _reply(_slots: Mapping[str, str]) -> Reply:
    return Reply("Done.")


class NotesPlugin(Plugin):
    name = "notes"
    title = "Notes"

    def actions(self) -> list[Action]:
        return [Action("add", "Add a note", run=_reply, slots=("text",), quick=(r"note (?P<text>.+)",))]


class SecondPlugin(Plugin):
    name = "second"
    title = "Second"

    def actions(self) -> list[Action]:
        return [Action("go", "Go", run=_reply)]


class ThirdPlugin(SecondPlugin):
    name = "third"
    title = "Third"


class BrokenStart(Plugin):
    name = "broken"
    title = "Broken"

    def __init__(self, ctx: PluginContext) -> None:
        raise RuntimeError("it needs a service that isn't there")

    def actions(self) -> list[Action]:
        return []


class DuplicateIds(Plugin):
    name = "dupes"
    title = "Dupes"

    def actions(self) -> list[Action]:
        action = Action("go", "Go", run=_reply)
        return [action, action]


class WrongName(SecondPlugin):
    name = "other"


@dataclass
class FakeEntryPoint:
    name: str
    target: Any

    def load(self) -> Any:
        if isinstance(self.target, Exception):
            raise self.target
        return self.target


class LoadingTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.ctx = PluginContext(home=self.tmp, log=ActionLog(self.tmp / "actions.jsonl"))

    def test_built_ins_by_class_or_name_and_entry_points_load_in_order(self) -> None:
        loaded = load_plugins(
            ["notes", "second", "third"],
            self.ctx,
            builtin={"notes": NotesPlugin, "second": "tests.test_plugin:SecondPlugin"},
            entry_points=lambda: [FakeEntryPoint("third", ThirdPlugin)],
        )
        self.assertEqual([plugin.name for plugin in loaded.plugins], ["notes", "second", "third"])
        self.assertEqual(loaded.warnings, [])

    def test_each_kind_of_failure_is_a_warning_and_the_rest_still_load(self) -> None:
        loaded = load_plugins(
            ["broken", "notes", "missing", "dupes", "wrong_name", "bad_import", "bad_entry", "not_a_plugin",
             "Bad-Name"],
            self.ctx,
            builtin={"broken": BrokenStart, "notes": NotesPlugin, "dupes": DuplicateIds, "wrong_name": WrongName,
                     "bad_import": "tests.no_such_module:Nope", "not_a_plugin": dict, "Bad-Name": NotesPlugin},
            entry_points=lambda: [FakeEntryPoint("bad_entry", ImportError("no module named fancy"))],
        )
        self.assertEqual([plugin.name for plugin in loaded.plugins], ["notes"])
        self.assertEqual(len(loaded.warnings), 8)
        joined = "\n".join(loaded.warnings)
        for name in ("broken", "missing", "dupes", "wrong_name", "bad_import", "bad_entry", "not_a_plugin", "Bad-Name"):
            self.assertIn(f"'{name}'", joined)
        self.assertIn("available:", joined)

    def test_a_capability_listed_twice_loads_once(self) -> None:
        loaded = load_plugins(["notes", "notes"], self.ctx, builtin={"notes": NotesPlugin}, entry_points=list)
        self.assertEqual(len(loaded.plugins), 1)
        self.assertIn("listed twice", loaded.warnings[0])

    def test_optional_methods_default_to_nothing(self) -> None:
        plugin = NotesPlugin(self.ctx)
        self.assertEqual((plugin.help(), plugin.state(), plugin.metrics(), plugin.models(), plugin.doctor()),
                         ("", "", [], [], []))


class ActionTests(unittest.TestCase):
    def test_quick_patterns_fill_slots(self) -> None:
        action = Action("remember", "Remember a note", run=_reply, slots=("text",),
                        quick=(r"(?:please )?remember (?:that )?(?P<text>.+)",))
        self.assertEqual(action.match("Remember that I only want remote roles."), {"text": "I only want remote roles"})
        self.assertEqual(action.match("  please   REMEMBER   cats  "), {"text": "cats"})
        self.assertIsNone(action.match("what do you remember"))

    def test_apostrophes_and_punctuation_are_normalized(self) -> None:
        action = Action("tasks", "List tasks", run=_reply, quick=(r"what's on (?:my|the) queue",))
        self.assertEqual(action.match("What\u2019s on my queue?"), {})
        self.assertEqual(normalize("  Hi!!  "), "Hi")

    def test_bad_ids_bad_regexes_and_undeclared_slots_fail_when_declared(self) -> None:
        with self.assertRaises(ValueError):
            Action("Bad Id", "x", run=_reply)
        with self.assertRaises(ValueError):
            Action("ok", "x", run=_reply, quick=(r"(unclosed",))
        with self.assertRaises(ValueError):
            Action("ok", "x", run=_reply, quick=(r"go (?P<where>.+)",))


class NumberTests(unittest.TestCase):
    def test_digits_and_words(self) -> None:
        cases = {"3": 3, "three": 3, "Twenty-one": 21, "a couple of": 2, "a": 1, "a dozen": 12, "1,000": 1000,
                 "one hundred and five": 105, "zero": 0, "two thousand five hundred": 2500}
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(number(text), expected)

    def test_vague_or_unknown_amounts_give_none_so_the_caller_asks(self) -> None:
        for text in ("a few", "some", "three jobs", "", "lots"):
            with self.subTest(text=text):
                self.assertIsNone(number(text))
